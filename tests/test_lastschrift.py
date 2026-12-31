"""Rechnungen, die per Lastschrift eingezogen werden."""

import re

import pytest
from lxml import etree

from app.einvoice_validator import validate_einvoice_xml
from app.lastschrift import lastschrift
from test_empfaenger import POST, RECHNUNG, client  # noqa: F401 - Fixture


@pytest.fixture
def xml(client):
    ort = client.post("/neu", data={**POST, **RECHNUNG, "invoice_number": "L-1"}).headers["location"]
    return client.get(ort + "/xml").content.decode()


def einzug(xml, mandat="M-123", art="59"):
    """Macht aus der Überweisung eine Lastschrift mit gekürztem Konto des Zahlers."""
    xml, n = re.subn(r"<ram:SpecifiedTradeSettlementPaymentMeans>.*?</ram:SpecifiedTradeSettlementPaymentMeans>",
                     f"<ram:SpecifiedTradeSettlementPaymentMeans><ram:TypeCode>{art}</ram:TypeCode>"
                     "<ram:PayerPartyDebtorFinancialAccount><ram:IBANID>DE8937040044053XXXXXXX</ram:IBANID>"
                     "</ram:PayerPartyDebtorFinancialAccount></ram:SpecifiedTradeSettlementPaymentMeans>",
                     xml, flags=re.S)
    assert n == 1
    if mandat:
        xml, n = re.subn(r"(</ram:DueDateDateTime>)",
                         rf"\1<ram:DirectDebitMandateID>{mandat}</ram:DirectDebitMandateID>", xml)
        assert n == 1
    return xml


def test_lastschrift(client, xml):
    rep = validate_einvoice_xml(einzug(xml).encode())
    assert rep.is_valid and rep.warnings == []
    assert "Lastschrift, Mandat M-123, Abbuchung am 13.01.2027" in [r.title for r in rep.passed]
    r = client.post("/eingang/neu", files={"file": ("x.xml", einzug(xml).encode())})
    seite = client.get(r.headers["location"]).text
    assert "Wird abgebucht" in seite and "Mandat M-123" in seite and "<th>IBAN</th>" not in seite


def test_ohne_mandat(xml):
    rep = validate_einvoice_xml(einzug(xml, mandat="").encode())
    assert [r.title for r in rep.warnings] == ["Lastschrift ohne Mandatsreferenz (BT-89)"]


def test_ueberweisung_bleibt(client, xml):
    assert lastschrift(etree.fromstring(xml.encode())) is None
    r = client.post("/eingang/neu", files={"file": ("x.xml", xml.encode())})
    seite = client.get(r.headers["location"]).text
    assert "Wird abgebucht" not in seite and "<th>IBAN</th>" in seite
    rep = validate_einvoice_xml(einzug(xml, mandat="", art="58").encode())
    assert "IBAN (BT-84) fehlt" in [r.title for r in rep.warnings]


def test_ubl():
    ns = "urn:oasis:names:specification:ubl:schema:xsd:"
    root = etree.fromstring(
        f'<Invoice xmlns="{ns}Invoice-2" xmlns:cac="{ns}CommonAggregateComponents-2" '
        f'xmlns:cbc="{ns}CommonBasicComponents-2"><cbc:DueDate>2026-12-08</cbc:DueDate><cac:PaymentMeans>'
        "<cbc:PaymentMeansCode>59</cbc:PaymentMeansCode><cac:PaymentMandate><cbc:ID>M-9</cbc:ID>"
        "</cac:PaymentMandate></cac:PaymentMeans></Invoice>")
    assert lastschrift(root).text == "Lastschrift, Mandat M-9, Abbuchung am 08.12.2026"
