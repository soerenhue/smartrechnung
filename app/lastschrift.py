"""Erkennt E-Rechnungen, deren Betrag per Lastschrift eingezogen wird."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

from lxml import etree

_NS = {
    "ram": "urn:un:unece:uncefact:data:standard:ReusableAggregateBusinessInformationEntity:100",
    "udt": "urn:un:unece:uncefact:data:standard:UnqualifiedDataType:100",
    "cbc": "urn:oasis:names:specification:ubl:schema:xsd:CommonBasicComponents-2",
    "cac": "urn:oasis:names:specification:ubl:schema:xsd:CommonAggregateComponents-2",
}
_KOPF = "//ram:ApplicableHeaderTradeSettlement/"
_CII = {
    "art": _KOPF + "ram:SpecifiedTradeSettlementPaymentMeans/ram:TypeCode",
    "mandat": _KOPF + "ram:SpecifiedTradePaymentTerms/ram:DirectDebitMandateID",
    "faellig": _KOPF + "ram:SpecifiedTradePaymentTerms/ram:DueDateDateTime/udt:DateTimeString",
}
_UBL = {
    "art": "/*/cac:PaymentMeans/cbc:PaymentMeansCode",
    "mandat": "/*/cac:PaymentMeans/cac:PaymentMandate/cbc:ID",
    "faellig": "/*/cbc:DueDate",
}
# UNCL 4461
UEBERWEISUNG = {"30", "58"}
LASTSCHRIFT = {"49", "59"}


@dataclass
class Lastschrift:
    mandat: str = ""
    am: str = ""

    @property
    def text(self) -> str:
        teile = ["Lastschrift", f"Mandat {self.mandat}" if self.mandat else "",
                 f"Abbuchung am {self.am}" if self.am else ""]
        return ", ".join(t for t in teile if t)


def _werte(root, feld: str) -> list[str]:
    pfade = _UBL if etree.QName(root).localname == "Invoice" else _CII
    return [t for e in root.xpath(pfade[feld], namespaces=_NS) if (t := (e.text or "").strip())]


def zahlungsarten(root) -> set[str]:
    return set(_werte(root, "art"))


def lastschrift(root) -> Lastschrift | None:
    """None, wenn die Rechnung nicht (oder nicht nur) per Lastschrift bezahlt wird."""
    arten = zahlungsarten(root)
    if not arten or not arten <= LASTSCHRIFT:
        return None
    am = ""
    for wert in _werte(root, "faellig")[:1]:
        try:
            am = f"{datetime.strptime(wert[:10].replace('-', ''), '%Y%m%d'):%d.%m.%Y}"
        except ValueError:
            pass
    return Lastschrift(next(iter(_werte(root, "mandat")), ""), am)
