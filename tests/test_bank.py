"""IBAN-Prüfung bei der Eingabe, BIC und Bankname aus der Bankleitzahlendatei."""

import pytest

from app import config
from app.bank import _banken, bank_zu, iban_fehler, normalisiert
from test_empfaenger import POST, RECHNUNG, client  # noqa: F401 - Fixture

GUT = "DE89 3704 0044 0532 0130 00"


@pytest.mark.parametrize("iban", ["", GUT, GUT.lower(), "GB82WEST12345698765432", "AT611904300234573201",
                                  "CH9300762011623852957", "FR1420041010050500013M02606"])
def test_gueltig(iban):
    assert iban_fehler(iban) == ""


@pytest.mark.parametrize("iban, grund", [
    ("DE89 3704 0044 0532 0130 0", "22 Stellen"), ("DE89 3704 0044 0532 0130 000", "22 Stellen"),
    ("DE89 3704 0044 0532 0103 00", "Prüfsumme"), ("DE89-3704", "Buchstaben und Ziffern"),
    ("8937040044", "zwei Buchstaben"), ("DEX9370400440532013000", "Aufbau"), ("DE893704004405320130O0", "Aufbau"),
    ("DE", "22 Stellen"), ("ZZ12", "Aufbau")])
def test_ungueltig(client, iban, grund):
    assert grund in iban_fehler(iban)
    assert grund in client.get("/iban-pruefung", params={"iban": iban}).json()["fehler"]
    vorher = config.get_company(client.slug).seller_iban
    for ziel in (f"/firmen/{client.slug}", "/firmen/neu"):
        r = client.post(ziel, data={"display_name": "Falsch", "seller_name": "X", "seller_iban": iban})
        assert r.status_code == 400 and grund in r.text
    assert config.get_company(client.slug).seller_iban == vorher


def test_bank_wird_gefunden(client):
    assert client.get("/iban-pruefung", params={"iban": GUT}).json() == {
        "fehler": "", "hinweis": "", "bic": "COBADEFFXXX", "bank": "Commerzbank"}
    assert bank_zu("AT611904300234573201") is None
    assert len(_banken()) > 3000


def test_unbekannte_bankleitzahl_ist_nur_ein_hinweis(client):
    nr = next(f"DE{p:02d}999999990000000000" for p in range(2, 99) if not iban_fehler(f"DE{p:02d}999999990000000000"))
    d = client.get("/iban-pruefung", params={"iban": nr}).json()
    assert d["fehler"] == "" and "nicht bekannt" in d["hinweis"] and d["bic"] == ""


def test_schreibweise_beim_speichern(client):
    assert normalisiert("  de89 3704  0044 ") == "DE89 3704 0044"
    r = client.post("/firmen/neu", data={"display_name": "Bank", "seller_name": "X", "seller_iban": " " + GUT.lower()})
    assert config.get_company(r.cookies["active_company"]).seller_iban == GUT


def test_alte_firma_mit_falscher_iban(client):
    config.get_company(client.slug).update({"seller_iban": "DE00 1234"})
    r = client.post("/neu", data={**POST, **RECHNUNG, "invoice_number": "I-1"})
    assert r.status_code == 400 and "in den Firmendaten" in r.text
