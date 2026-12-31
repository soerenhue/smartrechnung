"""Findet in den Positionstexten Datumsangaben außerhalb des Leistungszeitraums.

Beispiel: Zeitraum September, in der Beschreibung steht noch "07.05.26-21.05.26".
Der Text ist frei geschrieben, ein Treffer ist deshalb nur ein Hinweis.
"""

from __future__ import annotations

import re
from datetime import date

from lxml import etree

_NS = {
    "ram": "urn:un:unece:uncefact:data:standard:ReusableAggregateBusinessInformationEntity:100",
    "udt": "urn:un:unece:uncefact:data:standard:UnqualifiedDataType:100",
    "cbc": "urn:oasis:names:specification:ubl:schema:xsd:CommonBasicComponents-2",
    "cac": "urn:oasis:names:specification:ubl:schema:xsd:CommonAggregateComponents-2",
}
_CII = {
    "von": "ram:BillingSpecifiedPeriod/ram:StartDateTime/udt:DateTimeString",
    "bis": "ram:BillingSpecifiedPeriod/ram:EndDateTime/udt:DateTimeString",
    "kopf": "//ram:ApplicableHeaderTradeSettlement",
    "positionen": "//ram:IncludedSupplyChainTradeLineItem",
    "zeile": "ram:SpecifiedLineTradeSettlement",
    "texte": "ram:SpecifiedTradeProduct/ram:Name|ram:SpecifiedTradeProduct/ram:Description"
             "|ram:AssociatedDocumentLineDocument/ram:IncludedNote/ram:Content",
}
_UBL = {
    "von": "cac:InvoicePeriod/cbc:StartDate", "bis": "cac:InvoicePeriod/cbc:EndDate",
    "kopf": "/*", "positionen": "/*/cac:InvoiceLine", "zeile": ".",
    "texte": "cac:Item/cbc:Name|cac:Item/cbc:Description|cbc:Note",
}

_DATUM = re.compile(r"(?<![\d.])(?:(\d{1,2})\.\s?(\d{1,2})\.\s?(\d{4}|\d{2})|(\d{4})-(\d{2})-(\d{2}))(?!\d|\.\d)")
# "Angebot Nr. 5 vom 07.05.26" nennt ein anderes Dokument, nicht die Leistung
_VERWEIS = re.compile(r"(?:angebot|auftrag|vertrag|vereinbarung|bestellung|rechnung|lieferschein|schreiben|mail|"
                      r"protokoll)[^\n]{0,40}\bvom\s*$", re.I)


def _xml_datum(knoten, pfad: str) -> date | None:
    for e in knoten.xpath(pfad, namespaces=_NS):
        try:
            return date.fromisoformat((e.text or "").strip()[:10])
        except ValueError:
            pass
    return None


def daten_im_text(text: str) -> list[date]:
    gefunden = []
    for m in _DATUM.finditer(text):
        if _VERWEIS.search(text[:m.start()]):
            continue
        t, mo, j, j2, mo2, t2 = m.groups()
        jahr = int(j2 or j)
        try:
            gefunden.append(date(jahr + 2000 if jahr < 100 else jahr, int(mo2 or mo), int(t2 or t)))
        except ValueError:
            pass
    return gefunden


def abweichende_daten(root) -> list[tuple[int, str, str]]:
    """Je betroffener Position: Nummer, Datumsangaben, Leistungszeitraum.
    Ohne Zeitraum im XML gibt es nichts zu vergleichen."""
    pfade = _UBL if etree.QName(root).localname == "Invoice" else _CII
    kopf = next(iter(root.xpath(pfade["kopf"], namespaces=_NS)), None)
    ergebnis = []
    for nr, pos in enumerate(root.xpath(pfade["positionen"], namespaces=_NS), start=1):
        # Ein eigener Zeitraum der Position geht vor
        zeile = next(iter(pos.xpath(pfade["zeile"], namespaces=_NS)), None)
        for ort in (zeile, kopf):
            von, bis = (_xml_datum(ort, pfade[k]) if ort is not None else None for k in ("von", "bis"))
            if von and bis:
                break
        else:
            continue
        texte = "\n".join(e.text or "" for e in pos.xpath(pfade["texte"], namespaces=_NS))
        fremd = sorted({d for d in daten_im_text(texte) if not von <= d <= bis})
        if fremd:
            ergebnis.append((nr, ", ".join(f"{d:%d.%m.%Y}" for d in fremd), f"{von:%d.%m.%Y} – {bis:%d.%m.%Y}"))
    return ergebnis
