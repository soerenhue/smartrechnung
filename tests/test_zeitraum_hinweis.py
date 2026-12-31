"""Hinweis auf Datumsangaben in Positionen, die nicht zum Leistungszeitraum passen."""

from datetime import date

import pytest
from lxml import etree

from app.zeitraum_hinweis import abweichende_daten, daten_im_text
from test_empfaenger import POST, RECHNUNG, client  # noqa: F401 - Fixture

ZEITRAUM = {"delivery_kind": "period", "delivery_date": "2026-09-01", "delivery_end": "2026-09-30"}


@pytest.mark.parametrize("text, daten", [
    ("07.05.26-21.05.26", [date(2026, 5, 7), date(2026, 5, 21)]),
    ("am 7. 5. 2026 und 2026-05-08.", [date(2026, 5, 7), date(2026, 5, 8)]),
    ("laut Angebot Nr. 12 vom 07.05.26", []),
    ("Arbeiten vom 07.05.26", [date(2026, 5, 7)]),
    ("Version 1.2.26.4, Artikel 99.99.26, IP 10.10.26.1", []),
])
def test_daten_im_text(text, daten):
    assert daten_im_text(text) == daten


def cii(text, zeitraum=True):
    ram = "urn:un:unece:uncefact:data:standard:ReusableAggregateBusinessInformationEntity:100"
    udt = "urn:un:unece:uncefact:data:standard:UnqualifiedDataType:100"
    p = ("<r:BillingSpecifiedPeriod><r:StartDateTime><u:DateTimeString>20260901</u:DateTimeString></r:StartDateTime>"
         "<r:EndDateTime><u:DateTimeString>20260930</u:DateTimeString></r:EndDateTime></r:BillingSpecifiedPeriod>")
    return etree.fromstring(
        f'<x xmlns:r="{ram}" xmlns:u="{udt}"><r:IncludedSupplyChainTradeLineItem><r:AssociatedDocumentLineDocument>'
        f"<r:IncludedNote><r:Content>{text}</r:Content></r:IncludedNote></r:AssociatedDocumentLineDocument>"
        f"</r:IncludedSupplyChainTradeLineItem><r:ApplicableHeaderTradeSettlement>{p if zeitraum else ''}"
        "</r:ApplicableHeaderTradeSettlement></x>")


def test_cii():
    assert abweichende_daten(cii("Wege gereinigt 07.05.26-21.05.26")) == [
        (1, "07.05.2026, 21.05.2026", "01.09.2026 – 30.09.2026")]
    assert abweichende_daten(cii("01.09.26-30.09.26")) == []
    assert abweichende_daten(cii("07.05.26", zeitraum=False)) == []


def test_ubl_eigener_zeitraum_der_position():
    ns = "urn:oasis:names:specification:ubl:schema:xsd:"
    def p(von, bis):
        return (f"<cac:InvoicePeriod><cbc:StartDate>{von}</cbc:StartDate><cbc:EndDate>{bis}</cbc:EndDate>"
                "</cac:InvoicePeriod>")
    zeile = "<cac:InvoiceLine>{}<cac:Item><cbc:Name>Arbeit 07.05.2026</cbc:Name></cac:Item></cac:InvoiceLine>"
    root = etree.fromstring(
        f'<Invoice xmlns="{ns}Invoice-2" xmlns:cac="{ns}CommonAggregateComponents-2" '
        f'xmlns:cbc="{ns}CommonBasicComponents-2">{p("2026-09-01", "2026-09-30")}'
        f'{zeile.format("")}{zeile.format(p("2026-05-01", "2026-05-31"))}</Invoice>')
    assert [nr for nr, *_ in abweichende_daten(root)] == [1]


def test_pruefseite(client):
    def seite(nummer, text):
        r = client.post("/neu", data={**POST, **RECHNUNG, **ZEITRAUM, "desc_1": text, "invoice_number": nummer})
        return client.get(r.headers["location"] + "/verifizieren").text

    falsch = seite("H-1", "Rasen\nWege gereinigt\n07.05.26-21.05.26")
    assert "Datum außerhalb des Leistungszeitraums (07.05.2026, 21.05.2026)" in falsch
    assert "Gültige E-Rechnung" in falsch  # nur ein Hinweis
    assert "außerhalb des Leistungszeitraums" not in seite("H-2", "Rasen\n07.09.26-21.09.26")
