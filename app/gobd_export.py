"""GoBD-Export: alle Rechnungen einer Firma mit Protokollen in einer ZIP."""

from __future__ import annotations

import csv
import io
import zipfile
from pathlib import Path

from sqlalchemy.orm import Session

from .config import DATA_DIR, Company
from .hashing import file_sha256
from .models import AuditLog, IncomingInvoice, Invoice
from .service import verify_chain


def _zelle(wert) -> str:
    """Texte aus fremden Rechnungen darf Excel nicht als Formel ausführen."""
    s = "" if wert is None else str(wert)
    if s[:1] in {"=", "+", "-", "@", "\t", "\r"}:
        try:
            float(s)
        except ValueError:
            return "'" + s
    return s


def _csv(kopf: list[str], zeilen) -> str:
    """Mit Semikolon und BOM, damit Excel Spalten und Umlaute erkennt."""
    puffer = io.StringIO()
    schreiber = csv.writer(puffer, delimiter=";", lineterminator="\r\n")
    schreiber.writerow(kopf)
    schreiber.writerows([_zelle(w) for w in z] for z in zeilen)
    return "\ufeff" + puffer.getvalue()


def erstelle(db: Session, c: Company) -> tuple[bytes, list[str]]:
    """Inhalt der ZIP und die Pfade der Dateien, die auf der Festplatte fehlen."""
    ausgang = db.query(Invoice).filter(Invoice.company_slug == c.slug).order_by(Invoice.id).all()
    eingang = (db.query(IncomingInvoice).filter(IncomingInvoice.company_slug == c.slug)
               .order_by(IncomingInvoice.id).all())
    protokoll = [e for e in db.query(AuditLog).order_by(AuditLog.id)
                 if f"company={c.slug}" in e.detail.split()]
    fehlend: list[str] = []

    def pruefsumme(rel: str) -> str:
        pfad = Path(DATA_DIR) / rel
        return file_sha256(str(pfad)) if rel and pfad.is_file() else ""

    puffer = io.BytesIO()
    with zipfile.ZipFile(puffer, "w", zipfile.ZIP_DEFLATED) as zf:
        for r in [*ausgang, *eingang]:
            for rel in filter(None, (r.pdf_path, r.xml_path)):
                pfad = Path(DATA_DIR) / rel
                if pfad.is_file():
                    zf.write(pfad, arcname=rel)
                else:
                    fehlend.append(rel)
        zf.writestr("hash-protokoll.csv", _csv(
            ["invoice_number", "issue_date", "content_hash", "prev_hash", "chain_hash", "pdf_path", "xml_path"],
            [[i.invoice_number, i.issue_date.isoformat(), i.content_hash, i.prev_hash, i.chain_hash,
              i.pdf_path, i.xml_path] for i in ausgang]))
        zf.writestr("eingangsrechnungen.csv", _csv(
            ["received_at_utc", "seller_name", "invoice_number", "issue_date", "net_total", "tax_total",
             "gross_total", "currency", "original_filename", "pdf_path", "pdf_sha256", "xml_path", "xml_sha256"],
            [[e.received_at.isoformat(sep=" ", timespec="seconds"), e.seller_name, e.invoice_number,
              e.issue_date_str, e.net_total, e.tax_total, e.gross_total, e.currency, e.original_filename,
              e.pdf_path, pruefsumme(e.pdf_path), e.xml_path, pruefsumme(e.xml_path)] for e in eingang]))
        zf.writestr("aenderungsprotokoll.csv", _csv(
            ["at_utc", "event", "invoice_number", "detail"],
            [[e.at.isoformat(sep=" ", timespec="seconds"), e.event, e.invoice_number, e.detail]
             for e in protokoll]))
        zf.writestr("verfahrensdokumentation.md", verfahrensdoku(c))
        abweichungen = verify_chain(db, c)
        zf.writestr("chain-verification.txt", "\n".join(map(str, abweichungen))
                    if abweichungen else "OK - alle Hashes konsistent\n")
        if fehlend:
            zf.writestr("fehlende-dateien.txt", "\n".join(fehlend) + "\n")
    return puffer.getvalue(), fehlend


def verfahrensdoku(c: Company) -> str:
    return f"""# Verfahrensdokumentation (GoBD-Kurzform)

## System
Selbst betriebene Desktop-Anwendung "E-Rechnung". Rechnungen werden als
Hybrid-PDF (PDF/A-3 mit eingebettetem factur-x.xml) nach ZUGFeRD 2.x /
EN 16931 erzeugt.

## Erfassung
Erfassung über Web-Formular im lokalen Browserfenster. Pflichtangaben nach
UStG § 14 werden technisch vor dem Erzeugen geprüft; Rechnungsnummern sind
pro Firma eindeutig.

## Unveränderbarkeit
Jede Rechnung erhaelt einen SHA-256-Hash über ihren normalisierten Inhalt.
Dieser Hash wird mit dem Hash der vorherigen Rechnung derselben Firma
verkettet. Jede nachtraegliche Änderung bricht die Kette und wird in der
Oberflaeche rot hervorgehoben.

## Eingangsrechnungen
Empfangene Rechnungen werden mit dem Zeitpunkt des Eingangs unverändert
archiviert. Ihre Prüfsummen in eingangsrechnungen.csv entstehen beim Export.

## Aufbewahrung
Ausgang: companies/{c.slug}/invoices/<Jahr>/<Nummer>.*
Eingang: companies/{c.slug}/eingang/<Nummer>.*
Frist für Rechnungen: 8 Jahre ab dem Ende des Kalenderjahres, in dem sie
ausgestellt wurden (§ 14b UStG, § 147 AO). Sie läuft nicht ab, solange die
Unterlagen für Steuern von Bedeutung sind, deren Festsetzungsfrist noch läuft.

## Inhalt dieses Exports
- companies/: alle Ausgangs- und Eingangsrechnungen als PDF und XML
- hash-protokoll.csv: Hash-Kette der Ausgangsrechnungen
- eingangsrechnungen.csv: Liste der Eingangsrechnungen mit Prüfsummen
- aenderungsprotokoll.csv: protokollierte Ereignisse mit Zeitpunkt (UTC)
- chain-verification.txt: Ergebnis der Prüfung der Hash-Kette
- fehlende-dateien.txt: nur vorhanden, wenn Dateien nicht gefunden wurden

## Betreiber dieser Firma
Firma: {c.seller_name}
Anschrift: {c.seller_street}, {c.seller_postcode} {c.seller_city}
USt-IdNr: {c.seller_tax_id}
Steuernummer: {c.seller_tax_number}
Steuerregime: {c.tax_regime}
"""
