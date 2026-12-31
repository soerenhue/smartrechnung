"""Deutsche Zusatzregeln (BR-DE) gelten nur für XRechnung, nicht für ZUGFeRD."""

import re

import pytest

from app.einvoice_validator import validate_einvoice_xml
from test_empfaenger import POST, RECHNUNG, client  # noqa: F401 - Fixture

XRECHNUNG = "urn:cen.eu:en16931:2017#compliant#urn:xeinkauf.de:kosit:xrechnung_3.0"


@pytest.fixture
def xml(client):
    ort = client.post("/neu", data={**POST, **RECHNUNG, "invoice_number": "R-1"}).headers["location"]
    return client.get(ort + "/xml").content.decode()


def ohne(xml, muster):
    neu, n = re.subn(muster, "", xml, flags=re.S)
    assert n, muster
    return neu


def pruefe(xml):
    rep = validate_einvoice_xml(xml.encode())
    assert any(r.rule == "Schematron-EN16931" for r in rep.passed) or rep.errors
    return rep


def test_zugferd_ohne_kaeuferreferenz(xml):
    rep = pruefe(ohne(xml, r"<ram:BuyerReference>.*?</ram:BuyerReference>"))
    assert rep.is_valid and rep.warnings == []


def test_xrechnung_ohne_kaeuferreferenz(xml):
    xml = ohne(xml, r"<ram:BuyerReference>.*?</ram:BuyerReference>")
    rep = pruefe(xml.replace("urn:cen.eu:en16931:2017<", XRECHNUNG + "<"))
    assert [r.rule for r in rep.errors] == ["BR-DE-15"]


def test_einheit_pauschale_und_unbekannt(xml):
    rep = pruefe(xml.replace('unitCode="HUR"', 'unitCode="LS"'))
    assert rep.is_valid and rep.warnings == []
    rep = pruefe(xml.replace('unitCode="HUR"', 'unitCode="QQQQ"'))
    assert any("BR-CL-23" in r.rule for r in rep.errors)


def test_fehlender_ort(xml):
    xml = ohne(xml, r"<ram:CityName>Berlin</ram:CityName>")
    rep = pruefe(xml)
    assert rep.is_valid and [r.rule for r in rep.warnings] == ["§ 14 UStG"]
    rep = pruefe(xml.replace("urn:cen.eu:en16931:2017<", XRECHNUNG + "<"))
    assert "BR-DE-3" in [r.rule for r in rep.errors]
