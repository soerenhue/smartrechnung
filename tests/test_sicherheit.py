"""Schutz vor fremden Webseiten und vor Pfaden außerhalb des Datenordners.

Braucht zusätzlich httpx (nur für Tests).
"""

import os
import tempfile

os.environ.setdefault("ERECHNUNG_DATA_DIR", tempfile.mkdtemp())

import pytest

pytest.importorskip("httpx")
from fastapi.testclient import TestClient

from app import config, main
from app.sicherheit import freier_stamm, sicherer_dateiname

EIGEN = {"Origin": "http://127.0.0.1:8765"}
FREMD = {"Origin": "https://boese.example"}


@pytest.fixture
def client():
    return TestClient(main.app, base_url="http://127.0.0.1:8765", follow_redirects=False)


@pytest.fixture
def firma():
    return config.create_company({
        "display_name": "Schutz GmbH", "seller_iban": "DE89370400440532013000",
        "smtp_host": "mail.example", "smtp_pass": "geheim"})


def test_fremder_host(client):
    assert client.get("/ueber").status_code == 200
    assert client.get("/ueber", headers={"Host": "boese.example:8765"}).status_code == 403


@pytest.mark.parametrize("kopf", [FREMD, {"Origin": "null"}, {"Sec-Fetch-Site": "cross-site"},
                                  {"Origin": "http://127.0.0.1:9999"}])
def test_fremde_seite_schreibt_nicht(client, firma, kopf):
    r = client.post(f"/firmen/{firma.slug}", headers=kopf, data={"seller_iban": "XX"})
    assert r.status_code == 403
    assert config.get_company(firma.slug).seller_iban == "DE89370400440532013000"


def test_eigene_seite_behaelt_passwort(client, firma):
    r = client.post(f"/firmen/{firma.slug}", headers=EIGEN,
                    data={"seller_name": "Neu", "smtp_host": "mail.example", "smtp_pass": ""})
    assert r.status_code == 303
    c = config.get_company(firma.slug)
    assert (c.seller_name, c.smtp_pass) == ("Neu", "geheim")
    assert "geheim" not in client.get(f"/firmen/{firma.slug}").text


def test_firmendaten_nicht_abrufbar(client, firma):
    for pfad in ("seller.json", "branding/../seller.json", "branding/%2e%2e%5cseller.json"):
        assert client.get(f"/data/{firma.slug}/{pfad}").status_code == 404
    (firma.assets_dir / "logo.png").write_bytes(b"x")
    assert client.get(f"/data/{firma.slug}/branding/logo.png").status_code == 200


@pytest.mark.parametrize("slug", ["..", ".", "", "..\\..", "a/../..", "C:"])
def test_loeschen_bleibt_im_ordner(firma, slug):
    config.delete_company(slug)
    assert config.get_company(firma.slug) is not None


def test_loeschen_archiviert(firma):
    (firma.dir / "rechnung.pdf").write_bytes(b"x")
    config.delete_company(firma.slug)
    assert config.get_company(firma.slug) is None
    assert list((config.DATA_DIR / "geloeschte-firmen").glob(f"{firma.slug}-*/rechnung.pdf"))


def test_dateinamen(tmp_path):
    for boese in ("..\\..\\x", "../../x", "C:\\x", "/etc/x"):
        name = sicherer_dateiname(boese)
        assert not set(name) & set("/\\:") and not name.startswith(".")
    assert sicherer_dateiname("..") == "datei"
    assert sicherer_dateiname("RE-2027/001 a") == "RE-2027-001_a"
    (tmp_path / "R-1.xml").touch()
    assert freier_stamm(tmp_path, "R-1", (".pdf", ".xml")) == "R-1-2"


def test_firma_nur_aus_vorhandenen_ordnern(firma):
    import unicodedata
    for slug in ("..", ".", "", "a/b", f"../companies/{firma.slug}", f"{firma.slug}/", f"{firma.slug}\x00"):
        assert config.get_company(slug) is None
    c = config.create_company({"display_name": "Größe Übung GmbH"})
    for form in ("NFC", "NFD"):
        assert config.get_company(unicodedata.normalize(form, c.slug)).slug == c.slug


def test_firma_wechseln(client, firma):
    r = client.post("/firma/wechseln", data={"slug": firma.slug}, headers=EIGEN)
    assert r.headers["location"] == "/" and firma.slug in r.headers["set-cookie"]
    r = client.post("/firma/wechseln", data={"slug": "../x"}, headers=EIGEN)
    assert "set-cookie" not in r.headers


@pytest.mark.parametrize("fehler, text", [
    (PermissionError(13, "geheim", "/pfad/geheim"), "Keine Schreibrechte"),
    (OSError(28, "geheim"), "Datenträger ist voll"),
    (OSError(5, "geheim"), "startup.log")])
def test_speichern_ohne_technische_details(client, monkeypatch, tmp_path, fehler, text):
    import shutil
    from datetime import date

    from app.db import SessionLocal
    from app.models import Invoice

    c = config.create_company({
        "display_name": "Speichern", "seller_name": "Speichern GmbH", "seller_street": "S 1",
        "seller_postcode": "10115", "seller_city": "Berlin", "seller_email": "x@example.org",
        "seller_tax_id": "DE999999999", "seller_iban": "DE89370400440532013000", "save_folder": str(tmp_path)})
    client.cookies.set("active_company", c.slug)
    heute = date.today().isoformat()
    r = client.post("/neu", headers=EIGEN, data={
        "invoice_number": "S-1", "issue_date": heute, "delivery_date": heute, "due_date": heute,
        "buyer_name": "Muster GmbH", "buyer_street": "Weg 1", "buyer_postcode": "12345", "buyer_city": "Musterstadt",
        "buyer_country": "DE", "desc_1": "Beratung", "qty_1": "1", "unit_1": "HUR", "price_1": "100", "tax_1": "19"})
    assert r.status_code == 303, r.text
    with SessionLocal() as s:
        nr = s.query(Invoice).filter(Invoice.company_slug == c.slug).one().id

    def kopieren(*_):
        raise fehler
    monkeypatch.setattr(shutil, "copy2", kopieren)
    r = client.post(f"/rechnung/{nr}/speichern?oeffnen=false", headers=EIGEN)
    assert r.status_code == 500 and text in r.json()["error"] and "geheim" not in r.text
    assert "geheim" in (config.DATA_DIR / "startup.log").read_text(encoding="utf-8")
