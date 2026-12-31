"""Service-Schicht: Rechnungserstellung, immer scoped auf eine aktive Firma.

Hash-Chain laeuft pro Firma. Nummernkreis ebenso. Dateien landen unter
data/companies/<firma>/invoices/<Jahr>/<Nummer>.*
"""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from pathlib import Path

from sqlalchemy.orm import Session

from .config import Company
from .hashing import chain_hash, content_hash, file_sha256
from .steuer import steuergruppen
from .models import AuditLog, Invoice, InvoiceItem
from .pdf import render_invoice_pdf
from .qrcode_gen import generate_payment_qr
from .schemas import InvoiceIn
from .sicherheit import freier_stamm, sicherer_dateiname
from .zugferd import build_xml, embed_xml_in_pdf


class InvoiceNumberTakenError(ValueError):
    pass


class SellerNotConfiguredError(RuntimeError):
    pass


def _fixed(value, places: int) -> str:
    """Zahl mit fester Stellenzahl, genau so, wie SQLAlchemy sie aus SQLite
    zurückliest. Sonst ergibt die Eingabe "3" einen anderen Hash als der
    gespeicherte Wert "3.000", und verify_chain meldet eine Manipulation."""
    return f"{float(value):.{places}f}"


def _invoice_payload(inv: Invoice) -> dict:
    # Zeitraum, Zusatz, Postfach, Kontakt und Register nur, wenn vorhanden: So bleiben
    # die Hashes von Rechnungen aus älteren Versionen gültig.
    recht = {k: v for k, v in (("contact", inv.seller_contact), ("phone", inv.seller_phone),
                               ("fax", inv.seller_fax), ("managers", inv.seller_managers), ("seat", inv.seller_seat),
                               ("register_court", inv.seller_register_court),
                               ("register_number", inv.seller_register_number)) if v}
    zeitraum = {"delivery_end": inv.delivery_end} if inv.delivery_end else {}
    adresse = {k: v for k, v in (("extra", inv.buyer_extra), ("pobox", inv.buyer_pobox)) if v}
    # Die Stellenzahlen entsprechen den Numeric-Spalten in models.py.
    return {
        "number": inv.invoice_number,
        "issue_date": inv.issue_date,
        "delivery_date": inv.delivery_date, **zeitraum,
        "due_date": inv.due_date,
        "currency": inv.currency,
        "seller": {"name": inv.seller_name, "tax_id": inv.seller_tax_id, "iban": inv.seller_iban, **recht},
        "buyer": {
            "name": inv.buyer_name, "street": inv.buyer_street,
            "postcode": inv.buyer_postcode, "city": inv.buyer_city,
            "country": inv.buyer_country, "tax_id": inv.buyer_tax_id,
            "reference": inv.buyer_reference, **adresse,
        },
        "items": [
            {"pos": it.position, "description": it.description, "quantity": _fixed(it.quantity, 3),
             "unit": it.unit, "unit_price": _fixed(it.unit_price, 4),
             "tax_rate": _fixed(it.tax_rate, 2)}
            for it in inv.items
        ],
        "net_total": _fixed(inv.net_total, 2),
        "tax_total": _fixed(inv.tax_total, 2),
        "gross_total": _fixed(inv.gross_total, 2),
    }


def _last_chain_hash_for(db: Session, company: Company) -> str:
    row = (
        db.query(Invoice)
        .filter(Invoice.company_slug == company.slug)
        .order_by(Invoice.id.desc())
        .first()
    )
    return row.chain_hash if row else ""


def _build_invoice_entity(data: InvoiceIn, company: Company) -> Invoice:
    if not company.is_configured():
        raise SellerNotConfiguredError(
            f"Firma '{company.display_name}' ist nicht vollständig eingerichtet."
        )

    inv = Invoice(
        company_slug=company.slug,
        invoice_number=data.invoice_number,
        issue_date=data.issue_date,
        delivery_date=data.delivery_date, delivery_end=data.delivery_end,
        due_date=data.due_date,
        currency=data.currency,
        seller_name=company.seller_name, seller_street=company.seller_street,
        seller_postcode=company.seller_postcode, seller_city=company.seller_city,
        seller_country=company.seller_country, seller_tax_id=company.seller_tax_id,
        seller_tax_number=company.seller_tax_number, seller_email=company.seller_email,
        seller_iban=company.seller_iban, seller_bic=company.seller_bic,
        seller_bank=company.seller_bank,
        seller_contact=(company.seller_contact or "").strip(),
        seller_phone=(company.seller_phone or "").strip(),
        seller_fax=(company.seller_fax or "").strip(),
        seller_managers=(company.seller_managers or "").strip(),
        seller_seat=(company.seller_seat or "").strip(),
        seller_register_court=(company.seller_register_court or "").strip(),
        seller_register_number=(company.seller_register_number or "").strip(),
        buyer_name=data.buyer_name, buyer_street=data.buyer_street,
        buyer_extra=data.buyer_extra, buyer_pobox=data.buyer_pobox,
        buyer_postcode=data.buyer_postcode, buyer_city=data.buyer_city,
        buyer_country=data.buyer_country, buyer_tax_id=data.buyer_tax_id,
        buyer_email=data.buyer_email, buyer_reference=data.buyer_reference,
        notes=data.notes, payment_terms=data.payment_terms,
        # Muss vor dem XML feststehen, davon hängt die Steuerkategorie ab
        tax_regime=company.tax_regime, reverse_charge=data.reverse_charge,
    )

    net_total = Decimal("0")
    for i, it in enumerate(data.items, start=1):
        line = InvoiceItem(
            position=i, description=it.description, quantity=it.quantity,
            unit=it.unit, unit_price=it.unit_price, tax_rate=it.tax_rate,
        )
        inv.items.append(line)
        net_total += line.net_amount
    inv.net_total = net_total.quantize(Decimal("0.01"))
    tax_total = sum((g.tax for g in steuergruppen(inv.items)), Decimal("0"))
    inv.tax_total = tax_total.quantize(Decimal("0.01"))
    inv.gross_total = (net_total + tax_total).quantize(Decimal("0.01"))
    return inv


def _finalize(db: Session, inv: Invoice, company: Company, pdf_bytes: bytes) -> Invoice:
    existing = (
        db.query(Invoice)
        .filter(Invoice.company_slug == company.slug,
                Invoice.invoice_number == inv.invoice_number)
        .first()
    )
    if existing:
        raise InvoiceNumberTakenError(
            f"Rechnungsnummer {inv.invoice_number} bereits vergeben in '{company.display_name}'."
        )

    ch = content_hash(_invoice_payload(inv))
    prev = _last_chain_hash_for(db, company)
    inv.content_hash = ch
    inv.prev_hash = prev
    inv.chain_hash = chain_hash(prev, ch)
    inv.created_at = datetime.utcnow()

    db.add(inv)
    db.flush()

    year_dir = company.dir / "invoices" / str(inv.issue_date.year)
    year_dir.mkdir(parents=True, exist_ok=True)
    safe_number = freier_stamm(year_dir, sicherer_dateiname(inv.invoice_number), (".pdf", ".xml"))
    pdf_path = year_dir / f"{safe_number}.pdf"
    xml_path = year_dir / f"{safe_number}.xml"

    xml_bytes = build_xml(inv)

    # Post-Check: generierte XML gegen vollen EN-16931-Regelkatalog prüfen.
    # Falls ein echter Fehler drin ist, Rechnung NICHT speichern - sonst
    # bauen wir schadhafte E-Rechnungen die Buchhaltungssysteme ablehnen.
    try:
        from .einvoice_validator import validate_einvoice_xml
        report = validate_einvoice_xml(xml_bytes)
        if report.errors:
            msgs = [f"{r.rule}: {r.title}" for r in report.errors]
            raise ValueError(
                "Rechnung erfüllt nicht alle EN-16931-Pflichtfelder:\n- "
                + "\n- ".join(msgs))
    except ValueError:
        raise
    except Exception:
        pass  # Validator-Fehler soll Erzeugung nicht komplett blockieren

    embed_xml_in_pdf(pdf_bytes, xml_bytes, pdf_path)
    xml_path.write_bytes(xml_bytes)

    from .config import DATA_DIR
    inv.pdf_path = str(pdf_path.relative_to(DATA_DIR))
    inv.xml_path = str(xml_path.relative_to(DATA_DIR))

    db.add(AuditLog(
        event="created", invoice_number=inv.invoice_number,
        detail=f"company={company.slug} pdf_sha256={file_sha256(str(pdf_path))} "
               f"xml_sha256={file_sha256(str(xml_path))}",
    ))
    db.commit()
    db.refresh(inv)

    company.bump_number_after(inv.invoice_number)
    return inv


def _maybe_make_qr(inv: Invoice, company: Company) -> None:
    """QR-Code zum Bezahlen erzeugen, wenn Firma das aktiviert hat.
    Wird VOR dem PDF-Render aufgerufen, damit das Template den QR einbetten kann."""
    if not getattr(company, "qr_code_enabled", True):
        return
    filename = generate_payment_qr(inv, company.assets_dir)
    if filename:
        inv.qr_code_filename = filename


def create_invoice(db: Session, data: InvoiceIn, company: Company) -> Invoice:
    inv = _build_invoice_entity(data, company)
    _maybe_make_qr(inv, company)
    pdf_bytes = render_invoice_pdf(inv, company)
    return _finalize(db, inv, company, pdf_bytes)


def create_invoice_from_pdf(db: Session, data: InvoiceIn, company: Company, pdf_bytes: bytes) -> Invoice:
    if not pdf_bytes or pdf_bytes[:4] != b"%PDF":
        raise ValueError("Die hochgeladene Datei ist kein gültiges PDF.")
    inv = _build_invoice_entity(data, company)
    _maybe_make_qr(inv, company)
    return _finalize(db, inv, company, pdf_bytes)


def verify_chain(db: Session, company: Company) -> list[dict]:
    issues: list[dict] = []
    prev = ""
    rows = (
        db.query(Invoice)
        .filter(Invoice.company_slug == company.slug)
        .order_by(Invoice.id.asc())
        .all()
    )
    for inv in rows:
        ch = content_hash(_invoice_payload(inv))
        expected_chain = chain_hash(prev, ch)
        if inv.content_hash != ch:
            issues.append({"invoice": inv.invoice_number, "problem": "content_hash mismatch"})
        if inv.prev_hash != prev:
            issues.append({"invoice": inv.invoice_number, "problem": "prev_hash mismatch"})
        if inv.chain_hash != expected_chain:
            issues.append({"invoice": inv.invoice_number, "problem": "chain_hash mismatch"})
        prev = inv.chain_hash
    return issues
