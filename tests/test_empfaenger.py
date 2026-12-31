"""Empfänger mit Adresszusatz und Postfach, gespeicherte Kunden."""

import os
import tempfile

os.environ.setdefault("ERECHNUNG_DATA_DIR", tempfile.mkdtemp())

import pytest

pytest.importorskip("httpx")
from fastapi.testclient import TestClient

from app import config, main, service
from app.adresse import adressfehler, postfach_nummer
from app.db import SessionLocal
from app.models import Customer, Invoice

POST = {
    "buyer_name": "Muster Direkt GmbH",
    "buyer_extra": "℅ Muster AG\r\n\r\nAbteilung Einkauf\r\nRechnungsstelle",
    "buyer_street": "", "buyer_pobox": "Postfach 12 34 56",
    "buyer_postcode": "12345", "buyer_city": "Musterstadt", "buyer_country": "DE",
}
RECHNUNG = {"issue_date": "2026-12-30", "delivery_date": "2026-12-30", "due_date": "2027-01-13",
            "desc_1": "Beratung", "qty_1": "80.5", "unit_1": "HUR", "price_1": "100", "tax_1": "19"}


@pytest.fixture
def client():
    c = config.create_company({
        "display_name": "Empf", "seller_name": "Empf GmbH", "seller_street": "S 1",
        "seller_postcode": "10115", "seller_city": "Berlin", "seller_email": "x@example.org",
        "seller_tax_id": "DE999999999", "seller_iban": "DE89370400440532013000"})
    t = TestClient(main.app, base_url="http://127.0.0.1:8765", follow_redirects=False)
    t.cookies.set("active_company", c.slug)
    t.slug = c.slug
    return t


def kunden(slug):
    with SessionLocal() as s:
        return s.query(Customer).filter(Customer.company_slug == slug).all()


def test_rechnung_mit_postfach(client):
    r = client.post("/neu", data={**POST, **RECHNUNG, "invoice_number": "P-1", "save_customer": "1"})
    assert r.status_code == 303, r.text
    with SessionLocal() as s:
        inv = s.query(Invoice).filter(Invoice.company_slug == client.slug).one()
        assert inv.buyer_address_lines == ["℅ Muster AG", "Abteilung Einkauf",
                                           "Rechnungsstelle", "Postfach 12 34 56"]
        xml = (config.DATA_DIR / inv.xml_path).read_text(encoding="utf-8")
        assert service.verify_chain(s, config.get_company(client.slug)) == []
        inv.buyer_pobox = "1"
        s.commit()
        assert service.verify_chain(s, config.get_company(client.slug))
    assert "<ram:LineOne>Postfach 12 34 56</ram:LineOne><ram:LineTwo>℅ Muster AG</ram:LineTwo>" in xml
    assert "<ram:LineThree>Abteilung Einkauf, Rechnungsstelle</ram:LineThree>" in xml

    # Gleicher Empfänger: kein zweiter Eintrag, sondern gezählt
    client.post("/neu", data={**POST, **RECHNUNG, "invoice_number": "P-2", "save_customer": "1"})
    [k] = kunden(client.slug)
    assert (k.pobox, k.use_count) == ("12 34 56", 2)


def test_ohne_haken_kein_kunde(client):
    client.post("/neu", data={**POST, **RECHNUNG, "invoice_number": "O-1"})
    assert kunden(client.slug) == []


def test_standard_empfaenger(client):
    assert client.post("/kunden/neu", data={**POST, "is_default": "1"}).status_code == 303
    client.post("/kunden/neu", data={**POST, "buyer_name": "Zweiter", "is_default": "1"})
    assert [k.name for k in kunden(client.slug) if k.is_default] == ["Zweiter"]
    zweiter = next(k for k in kunden(client.slug) if k.is_default)
    assert f'value="{zweiter.id}" selected' in client.get("/neu").text
    assert client.get(f"/kunden/{zweiter.id}.json").json()["pobox"] == "12 34 56"

    client.post(f"/kunden/{zweiter.id}/bearbeiten", data={**POST, "buyer_name": "Dritter"})
    assert {k.name for k in kunden(client.slug)} == {"Muster Direkt GmbH", "Dritter"}
    assert not any(k.is_default for k in kunden(client.slug))
    assert client.post("/kunden/neu", data={**POST, "buyer_pobox": ""}).status_code == 400


def test_adresse():
    assert postfach_nummer(" postfach: 12 34 56 ") == "12 34 56"
    assert not adressfehler("", "Weg 1", "") and not adressfehler("", "", "1")
    assert adressfehler("", "", "") and adressfehler("", "Weg 1", "1")
    assert adressfehler("a\nb\nc\nd\ne", "Weg 1", "")


def test_vorlagen(client, monkeypatch):
    import hashlib
    vorlagen = config.get_company(client.slug).templates_dir
    alt, eigen = vorlagen / "standard.html", vorlagen / "minimal.html"
    alt.write_bytes(b"alt\r\n")
    eigen.write_bytes(b"eigene Vorlage\n")
    monkeypatch.setattr(config, "_ALTE_VORLAGEN", {hashlib.sha256(b"alt\n").hexdigest()})
    config._vorlagen_aktualisieren()
    assert b"buyer_address_lines" in alt.read_bytes()
    assert eigen.read_bytes() == b"eigene Vorlage\n"


def test_dezimalkomma(client):
    from app.pdf import _fmt_qty
    from app.zahlen import zahl
    assert [_fmt_qty(v) for v in ("80.500", "3.000", "1234.125", "100")] == ["80,5", "3", "1.234,125", "100"]
    assert (zahl("8050"), zahl("0.12345", 4, 2), zahl("100.0000", 4, 2)) == ("8.050,00", "0,1234", "100,00")
    assert (zahl(""), zahl(None), zahl("k. A.")) == ("", "", "k. A.")

    r = client.post("/neu", data={**POST, **RECHNUNG, "invoice_number": "K-1"})
    detail = client.get(r.headers["location"]).text
    assert "80,5" in detail and "9.579,50" in detail and "80.5" not in detail
    assert "9.579,50" in client.get("/").text
