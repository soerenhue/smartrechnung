"""Offizielle EN-16931-Regeln (Schematron) und XML-Schema für alle Arten von Rechnungen."""

import threading

import facturx
import pytest

from app import config
from app.db import SessionLocal
from app.einvoice_validator import validate_einvoice_xml
from app.models import Invoice
from test_empfaenger import POST, RECHNUNG, client  # noqa: F401 - Fixture

NULL = {"tax_1": "0"}
FAELLE = {
    "standard": ({}, {}, "S"),
    "ohne IBAN": ({"seller_iban": ""}, {}, "S"),
    "nur Steuernummer": ({"seller_tax_id": "", "seller_tax_number": "12/345/67890"}, {}, "S"),
    "Kleinunternehmer": ({"tax_regime": "small_business", "seller_tax_id": "",
                          "seller_tax_number": "12/345/67890"}, NULL, "E"),
    "befreit": ({"tax_regime": "vat_exempt"}, NULL, "E"),
    "Reverse Charge": ({}, {**NULL, "reverse_charge": "1", "buyer_tax_id": "ATU12345678"}, "AE"),
    "Nullsatz": ({}, NULL, "Z"),
    "19 und 7 und 0": ({}, {"desc_2": "B", "qty_2": "3", "unit_2": "C62", "price_2": "9.99", "tax_2": "7",
                            "desc_3": "C", "qty_3": "1", "unit_3": "DAY", "price_3": "5", "tax_3": "0"}, "S"),
    "Zeitraum": ({}, {"delivery_kind": "period", "delivery_date": "2026-11-01",
                      "delivery_end": "2026-11-30"}, "S"),
    "viele kleine Positionen": ({}, {f"{k}_{i}": v for i in range(1, 41) for k, v in
                                     dict(desc="x", qty="1", unit="C62", price="0.03", tax="19").items()}, "S"),
}


def erzeuge(client, firma, rechnung):
    config.get_company(client.slug).update(firma)
    r = client.post("/neu", data={**POST, **RECHNUNG, **rechnung, "invoice_number": "O-1"})
    assert r.status_code == 303, r.text
    with SessionLocal() as s:
        inv = s.query(Invoice).filter(Invoice.company_slug == client.slug).one()
        return inv, (config.DATA_DIR / inv.xml_path).read_bytes()


@pytest.mark.parametrize("name", FAELLE)
def test_rechnung_ist_gueltig(client, name):
    firma, rechnung, kategorie = FAELLE[name]
    inv, xml = erzeuge(client, firma, rechnung)
    facturx.xml_check_xsd(xml)
    rep = validate_einvoice_xml(xml)
    assert not rep.errors
    assert any(p.rule == "Schematron-EN16931" for p in rep.passed), "offizielle Regeln liefen nicht"
    assert f"<ram:CategoryCode>{kategorie}<" in xml.decode()
    if name.startswith("viele"):
        assert str(inv.tax_total) == "0.23"  # 19 % von 1,20 statt 40 x 0,01


def test_offizielle_regeln_finden_fehler(client):
    _, xml = erzeuge(client, {}, {})
    falsch = xml.replace(b"DE999999999", b"999999999")
    assert falsch != xml
    assert any(r.rule == "SCH-BR-CO-09" for r in validate_einvoice_xml(falsch).errors)


def test_ubl_regeln_laufen():
    rep = validate_einvoice_xml(b'<Invoice xmlns="urn:oasis:names:specification:ubl:schema:xsd:Invoice-2"/>')
    assert any(r.rule.startswith("SCH-BR") for r in rep.errors)
    assert not any(r.rule == "Schematron" for r in rep.warnings)


def test_fremdes_xml_laedt_keine_dateien(client, tmp_path):
    _, xml = erzeuge(client, {}, {})
    geheim = tmp_path / "geheim.txt"
    geheim.write_text("GEHEIMNIS")
    kopf, rumpf = xml.split(b"?>", 1)
    boese = (kopf + b'?><!DOCTYPE x [<!ENTITY e SYSTEM "' + geheim.as_uri().encode() + b'">]>'
             + rumpf.replace(b"Beratung", b"&e;"))
    rep = validate_einvoice_xml(boese)
    assert "GEHEIMNIS" not in repr([(r.title, r.detail) for r in rep.errors + rep.warnings + rep.passed])


def test_gleichzeitige_pruefungen(client):
    _, xml = erzeuge(client, {}, {})
    ergebnisse = []
    faeden = [threading.Thread(target=lambda: ergebnisse.append(validate_einvoice_xml(xml))) for _ in range(6)]
    for f in faeden:
        f.start()
    for f in faeden:
        f.join()
    assert len(ergebnisse) == 6
    assert all(any(p.rule == "Schematron-EN16931" for p in r.passed) for r in ergebnisse)
