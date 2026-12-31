"""Vergleicht das sichtbare PDF einer E-Rechnung mit den Daten im XML.

Gesucht wird jeder Wert aus dem XML im Text des PDFs, in den üblichen
Schreibweisen. Ein Treffer sagt nicht, dass der Wert an der richtigen Stelle
steht, und zusätzliche Angaben im PDF fallen nicht auf. Abweichungen sind
deshalb Hinweise und keine Fehler.
"""

from __future__ import annotations

import calendar
import re
import unicodedata
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from typing import Optional

import fitz
from lxml import etree

from .zahlen import zahl

_NS = {
    "rsm": "urn:un:unece:uncefact:data:standard:CrossIndustryInvoice:100",
    "ram": "urn:un:unece:uncefact:data:standard:ReusableAggregateBusinessInformationEntity:100",
    "udt": "urn:un:unece:uncefact:data:standard:UnqualifiedDataType:100",
    "cbc": "urn:oasis:names:specification:ubl:schema:xsd:CommonBasicComponents-2",
    "cac": "urn:oasis:names:specification:ubl:schema:xsd:CommonAggregateComponents-2",
}

_MONATE = ("Januar Februar März April Mai Juni Juli August September Oktober November Dezember").split()
_MONTHS = ("January February March April May June July August September October November December").split()


@dataclass
class Zeile:
    name: str
    wert: str
    gefunden: bool
    fehlt: str = ""  # bei Positionen: welche Teile fehlen


@dataclass
class Abgleich:
    lesbar: bool = True
    zeilen: list[Zeile] = field(default_factory=list)

    @property
    def abweichungen(self) -> list[Zeile]:
        return [z for z in self.zeilen if not z.gefunden]


# --- Suche im Text ---------------------------------------------------------
def _kern(text: str) -> str:
    """Nur Buchstaben und Ziffern: Umbrüche, Trennstriche und Leerzeichen zählen nicht."""
    return "".join(z for z in unicodedata.normalize("NFKC", text).casefold() if z.isalnum())


def _woerter(text: str) -> list[str]:
    return re.findall(r"[^\W_]+", unicodedata.normalize("NFKC", text).casefold())


class _Text:
    def __init__(self, text: str):
        self.zeilen = re.sub(r"\s+", " ", unicodedata.normalize("NFKC", text))
        self.kern = _kern(text)
        self.woerter = set(_woerter(text))

    def wort(self, wert: str) -> bool:
        return _kern(wert) in self.kern

    def fehlende_woerter(self, wert: str) -> list[str]:
        """Leer, wenn der Text am Stück vorkommt oder wenigstens jedes Wort. Im PDF können
        Teile einer Bezeichnung in verschiedenen Spalten stehen."""
        if self.wort(wert):
            return []
        # Lange Wörter dürfen im PDF getrennt sein, kurze müssen als eigenes Wort dastehen
        return [w for w in dict.fromkeys(_woerter(wert))
                if w not in self.woerter and (len(w) < 6 or w.isdigit() or w not in self.kern)]

    def nummer(self, wert: str) -> bool:
        """Rechnungsnummer: darf nicht Teil einer längeren Nummer sein."""
        teile = [re.escape(t) for t in unicodedata.normalize("NFKC", wert).split()]
        return bool(re.search(r"(?<![^\W_])" + r"\s*".join(teile) + r"(?![^\W_])", self.zeilen, re.I))

    def _zahl(self, schreibweisen: set[str]) -> bool:
        muster = "|".join(re.escape(s) for s in sorted(schreibweisen, key=len, reverse=True))
        return bool(re.search(rf"(?<!\d)(?<!\d[.,'’])(?:{muster})(?!\d)(?![.,'’]\d)", self.zeilen))

    def betrag(self, wert: Decimal, stellen: int = 2) -> bool:
        """Betrag mit `stellen` Nachkommastellen oder kaufmännisch auf Cent gerundet."""
        wert, formen = abs(wert), set()
        for n in range(2, stellen + 1):
            if n == 2 or wert == round(wert, n):
                formen |= _formen(wert, n)
        if wert == int(wert):
            formen |= {f + strich for f in _formen(wert, 0) for strich in (",-", ",--", ",–", ".-")}
        return self._zahl(formen)

    def menge(self, wert: Decimal) -> bool:
        wert = abs(wert)
        return self._zahl(set().union(*(_formen(wert, n) for n in range(5) if wert == round(wert, n))))

    def datum(self, d: date) -> bool:
        ziffern = {f"{d:%d.%m.%Y}", f"{d.day}.{d.month}.{d.year}", f"{d:%d.%m.%y}", f"{d:%Y-%m-%d}",
                   f"{d:%d/%m/%Y}", f"{d:%d-%m-%Y}", f"{d:%d. %m. %Y}"}
        if self._zahl(ziffern):
            return True
        for m in (_MONATE[d.month - 1], _MONTHS[d.month - 1]):
            kurz = rf"(?:{m}|{m[:3]}\.?)"
            if re.search(rf"(?<!\d)0?{d.day}\.? ?{kurz} ?{d.year}(?!\d)|{kurz} 0?{d.day},? {d.year}(?!\d)",
                         self.zeilen, re.I):
                return True
        return False

    def zahlungsziel(self) -> bool:
        return bool(re.search(r"\b(?:fällig|zahlbar|zahlungsziel|zahlungsfrist|zahlungsbeding|zahlung bis|sofort|"
                              r"überweis|begleich|ohne abzug|due|payable|payment terms)", self.zeilen, re.I))

    def zeitraum(self, von: date, bis: date) -> bool:
        if self.datum(von) and self.datum(bis):
            return True
        # Ein ganzer Monat steht oft nur als "November 2026" auf der Rechnung
        letzter = calendar.monthrange(von.year, von.month)[1]
        if von.day == 1 and bis == von.replace(day=letzter):
            namen = f"{_MONATE[von.month - 1]}|{_MONTHS[von.month - 1]}"
            return bool(re.search(rf"(?:{namen}) {von.year}(?!\d)|(?<![\d.])0?{von.month}[/.]{von.year}(?!\d)",
                                  self.zeilen, re.I))
        return False


def _formen(wert: Decimal, n: int) -> set[str]:
    """8050 mit zwei Stellen: 8.050,00 / 8050,00 / 8,050.00 / 8050.00 / 8 050,00 / 8'050.00"""
    # Kaufmännisch gerundet und wie Pythons Formatierung (zur geraden Ziffer)
    werte = {wert.quantize(Decimal(1).scaleb(-n), rounding=r) for r in ("ROUND_HALF_UP", "ROUND_HALF_EVEN")}
    formen = set()
    for w in werte:
        ganz, _, rest = f"{w:,.{n}f}".partition(".")
        for tausend, komma in ((".", ","), ("", ","), (",", "."), ("", "."), (" ", ","), ("'", "."), ("’", ".")):
            formen.add(ganz.replace(",", tausend) + (komma + rest if rest else ""))
    return formen


# --- Werte aus dem XML -----------------------------------------------------
def _dezimal(text: str) -> Optional[Decimal]:
    try:
        d = Decimal(text)
        return d if d.is_finite() and abs(d) < Decimal("1e15") else None
    except InvalidOperation:
        return None


def _datum(text: str) -> Optional[date]:
    for form in ("%Y%m%d", "%Y-%m-%d"):
        try:
            return datetime.strptime(text[:10], form).date()
        except ValueError:
            pass
    return None


# Bezeichnung -> Pfad, je Format
_CII_A = "rsm:SupplyChainTradeTransaction/ram:ApplicableHeaderTradeAgreement/"
_CII_S = "rsm:SupplyChainTradeTransaction/ram:ApplicableHeaderTradeSettlement/"
_CII_M = _CII_S + "ram:SpecifiedTradeSettlementHeaderMonetarySummation/"
_CII = {
    "nummer": "rsm:ExchangedDocument/ram:ID",
    "datum": "rsm:ExchangedDocument/ram:IssueDateTime/udt:DateTimeString",
    "leistung": "rsm:SupplyChainTradeTransaction/ram:ApplicableHeaderTradeDelivery/"
                "ram:ActualDeliverySupplyChainEvent/ram:OccurrenceDateTime/udt:DateTimeString",
    "von": _CII_S + "ram:BillingSpecifiedPeriod/ram:StartDateTime/udt:DateTimeString",
    "bis": _CII_S + "ram:BillingSpecifiedPeriod/ram:EndDateTime/udt:DateTimeString",
    "faellig": _CII_S + "ram:SpecifiedTradePaymentTerms/ram:DueDateDateTime/udt:DateTimeString",
    "absender": _CII_A + "ram:SellerTradeParty/ram:Name",
    "empfaenger": _CII_A + "ram:BuyerTradeParty/ram:Name",
    "steuernummern": _CII_A + "ram:SellerTradeParty/ram:SpecifiedTaxRegistration/ram:ID",
    "iban": _CII_S + "ram:SpecifiedTradeSettlementPaymentMeans/ram:PayeePartyCreditorFinancialAccount/ram:IBANID",
    "waehrung": _CII_S + "ram:InvoiceCurrencyCode",
    "netto": _CII_M + "ram:TaxBasisTotalAmount",
    "steuer": _CII_M + "ram:TaxTotalAmount",
    "steuerteile": _CII_S + "ram:ApplicableTradeTax/ram:CalculatedAmount",
    "brutto": _CII_M + "ram:GrandTotalAmount",
    "positionen": "rsm:SupplyChainTradeTransaction/ram:IncludedSupplyChainTradeLineItem",
    "p_name": "ram:SpecifiedTradeProduct/ram:Name",
    "p_menge": "ram:SpecifiedLineTradeDelivery/ram:BilledQuantity",
    "p_preis": "ram:SpecifiedLineTradeAgreement/ram:NetPriceProductTradePrice/ram:ChargeAmount",
    "p_basis": "ram:SpecifiedLineTradeAgreement/ram:NetPriceProductTradePrice/ram:BasisQuantity",
    "p_summe": "ram:SpecifiedLineTradeSettlement/"
               "ram:SpecifiedTradeSettlementLineMonetarySummation/ram:LineTotalAmount",
}
_UBL_V, _UBL_K = "cac:AccountingSupplierParty/cac:Party/", "cac:AccountingCustomerParty/cac:Party/"
_UBL = {
    "nummer": "cbc:ID", "datum": "cbc:IssueDate", "leistung": "cac:Delivery/cbc:ActualDeliveryDate",
    "von": "cac:InvoicePeriod/cbc:StartDate", "bis": "cac:InvoicePeriod/cbc:EndDate", "faellig": "cbc:DueDate",
    "absender": f"({_UBL_V}cac:PartyLegalEntity/cbc:RegistrationName|{_UBL_V}cac:PartyName/cbc:Name)",
    "empfaenger": f"({_UBL_K}cac:PartyLegalEntity/cbc:RegistrationName|{_UBL_K}cac:PartyName/cbc:Name)",
    "steuernummern": _UBL_V + "cac:PartyTaxScheme/cbc:CompanyID",
    "iban": "cac:PaymentMeans/cac:PayeeFinancialAccount/cbc:ID", "waehrung": "cbc:DocumentCurrencyCode",
    "netto": "cac:LegalMonetaryTotal/cbc:TaxExclusiveAmount", "steuer": "cac:TaxTotal/cbc:TaxAmount",
    "steuerteile": "cac:TaxTotal/cac:TaxSubtotal/cbc:TaxAmount",
    "brutto": "cac:LegalMonetaryTotal/cbc:TaxInclusiveAmount", "positionen": "cac:InvoiceLine",
    "p_name": "cac:Item/cbc:Name", "p_menge": "cbc:InvoicedQuantity", "p_preis": "cac:Price/cbc:PriceAmount",
    "p_basis": "cac:Price/cbc:BaseQuantity", "p_summe": "cbc:LineExtensionAmount",
}


def _pdf_text(pdf_bytes: bytes) -> str:
    try:
        with fitz.open(stream=pdf_bytes, filetype="pdf") as doc:
            return "" if doc.needs_pass else "\n".join(seite.get_text() for seite in doc)
    except Exception:
        return ""


def vergleiche(pdf_bytes: bytes, xml_bytes: bytes) -> Optional[Abgleich]:
    """None, wenn das XML keine lesbare Rechnung ist (das meldet die XML-Prüfung)."""
    try:
        root = etree.fromstring(xml_bytes)
    except (etree.XMLSyntaxError, ValueError):
        return None
    pfade = {"CrossIndustryInvoice": _CII, "Invoice": _UBL}.get(etree.QName(root).localname)
    if pfade is None:
        return None

    def alle(feld: str, knoten=root) -> list[str]:
        return [t for e in knoten.xpath(pfade[feld], namespaces=_NS) if (t := (e.text or "").strip())]

    def eins(feld: str, knoten=root) -> str:
        return next(iter(alle(feld, knoten)), "")

    roh = _pdf_text(pdf_bytes)
    if len(_kern(roh)) < 20:  # eingescannt, geschützt oder beschädigt
        return Abgleich(lesbar=False)
    text, erg = _Text(roh), Abgleich()
    waehrung = eins("waehrung")

    def melde(name: str, wert: str, gefunden: bool, fehlt: str = "") -> None:
        erg.zeilen.append(Zeile(name, wert, gefunden, fehlt))

    if nr := eins("nummer"):
        melde("Rechnungsnummer", nr, text.nummer(nr))
    if d := _datum(eins("datum")):
        melde("Rechnungsdatum", f"{d:%d.%m.%Y}", text.datum(d))
    von, bis = _datum(eins("von")), _datum(eins("bis"))
    if von and bis:
        melde("Leistungszeitraum", f"{von:%d.%m.%Y} – {bis:%d.%m.%Y}", text.zeitraum(von, bis))
    elif d := _datum(eins("leistung")):
        melde("Leistungsdatum", f"{d:%d.%m.%Y}", text.datum(d))
    if d := _datum(eins("faellig")):
        # Fällig am Rechnungstag: Das Datum steht als Rechnungsdatum ohnehin im PDF
        nur_rechnungstag = d == _datum(eins("datum")) and text.datum(d) and not text.zahlungsziel()
        melde("Fällig am", f"{d:%d.%m.%Y}", text.datum(d) and not nur_rechnungstag,
              "Zahlungsziel, das Datum steht dort nur als Rechnungsdatum" if nur_rechnungstag else "")

    for feld, name in (("absender", "Absender"), ("empfaenger", "Empfänger")):
        if namen := alle(feld):
            melde(name, namen[0], any(text.wort(n) for n in namen))
    if nummern := alle("steuernummern"):
        # Eine von beiden genügt nach § 14 UStG
        melde("USt-IdNr. oder Steuernummer", " / ".join(nummern), any(text.wort(n) for n in nummern))
    if iban := eins("iban"):
        melde("IBAN", iban, text.wort(iban))

    for i, pos in enumerate(root.xpath(pfade["positionen"], namespaces=_NS), start=1):
        fehlt = []
        name = eins("p_name", pos)
        if woerter := text.fehlende_woerter(name):
            fehlt.append("Bezeichnung („" + "“, „".join(woerter[:5]) + "“" + (" …" if len(woerter) > 5 else "") + ")")
        menge = _dezimal(eins("p_menge", pos))
        if menge is not None and not text.menge(menge):
            fehlt.append(f"Menge {zahl(menge, 4, 0)}")
        preis = _dezimal(eins("p_preis", pos))
        if preis is not None and _dezimal(eins("p_basis", pos) or "1") == 1 and not text.betrag(preis, 4):
            fehlt.append(f"Einzelpreis {zahl(preis, 4, 2)}")
        summe = _dezimal(eins("p_summe", pos))
        if summe is not None and not text.betrag(summe):
            fehlt.append(f"Betrag {zahl(summe)}")
        melde(f"Position {i}", name or "ohne Bezeichnung", not fehlt, ", ".join(fehlt))

    if (netto := _dezimal(eins("netto"))) is not None:
        melde("Netto", f"{zahl(netto)} {waehrung}", text.betrag(netto))
    steuer = _dezimal(eins("steuer"))
    if steuer:  # 0,00 wird meist nicht gedruckt, z. B. bei Kleinunternehmern
        teile = [t for t in map(_dezimal, alle("steuerteile")) if t]
        melde("Umsatzsteuer", f"{zahl(steuer)} {waehrung}",
              text.betrag(steuer) or (len(teile) > 1 and all(text.betrag(t) for t in teile)))
    if (brutto := _dezimal(eins("brutto"))) is not None:
        melde("Gesamt", f"{zahl(brutto)} {waehrung}", text.betrag(brutto))
    return erg
