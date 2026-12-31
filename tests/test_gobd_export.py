"""GoBD-Export und Speichern von Eingangsrechnungen im Speicherordner."""

import csv
import io
import zipfile

import pytest

from app import config, main
from app.db import SessionLocal
from app.models import IncomingInvoice
from test_empfaenger import POST, RECHNUNG, client  # noqa: F401 - Fixture


@pytest.fixture
def ordner(client, tmp_path, monkeypatch):
    config.get_company(client.slug).update({"save_folder": str(tmp_path)})
    client.gezeigt, client.geoeffnet = [], []
    monkeypatch.setattr(main, "_reveal_in_system", client.gezeigt.append)
    monkeypatch.setattr(main, "_open_file_in_system", client.geoeffnet.append)
    return tmp_path


def rechnung(client, nummer):
    r = client.post("/neu", data={**POST, **RECHNUNG, "invoice_number": nummer})
    assert r.status_code == 303, r.text
    return r.headers["location"]


def empfangen(client, name, inhalt):
    r = client.post("/eingang/neu", files={"file": (name, inhalt)})
    assert r.status_code == 303, r.text
    return r.headers["location"]


def tabelle(z, name):
    return list(csv.DictReader(io.StringIO(z.read(name).decode("utf-8-sig")), delimiter=";"))


def test_export_vollstaendig(client, ordner):
    ort = rechnung(client, "G-1")
    empfangen(client, "x.pdf", client.get(ort + "/pdf").content)
    slug = client.slug
    andere = config.create_company({**config.get_company(slug).to_dict(), "display_name": "Empf"})
    assert andere.slug.startswith(slug)
    client.cookies.set("active_company", andere.slug)
    rechnung(client, "FREMD-1")
    client.cookies.set("active_company", slug)

    d = client.post("/export/gobd/speichern").json()
    assert d["ok"] and d["fehlend"] == 0 and d["folder"] == str(ordner)
    with zipfile.ZipFile(ordner / d["filename"]) as z:
        namen = z.namelist()
        basis = f"companies/{slug}/"
        assert {basis + "invoices/2026/G-1.pdf", basis + "invoices/2026/G-1.xml",
                basis + "eingang/G-1.pdf", basis + "eingang/G-1.xml"} <= set(namen)
        assert len(namen) == len(set(namen)) and not any("FREMD" in n for n in namen)
        assert [h["invoice_number"] for h in tabelle(z, "hash-protokoll.csv")] == ["G-1"]
        [e] = tabelle(z, "eingangsrechnungen.csv")
        assert e["original_filename"] == "x.pdf" and len(e["pdf_sha256"]) == len(e["xml_sha256"]) == 64
        [p] = tabelle(z, "aenderungsprotokoll.csv")
        assert (p["event"], p["invoice_number"]) == ("created", "G-1")
        assert z.read("chain-verification.txt").startswith(b"OK")
        doku = z.read("verfahrensdokumentation.md").decode()
        assert "8 Jahre" in doku and "10 Jahre" not in doku
        assert "fehlende-dateien.txt" not in namen

    client.post("/export/gobd/ordner-oeffnen")
    assert client.gezeigt == [ordner / d["filename"]]
    r = client.get("/export/gobd")
    assert zipfile.ZipFile(io.BytesIO(r.content)).testzip() is None


def test_zweiter_export_ueberschreibt_nichts(client, ordner):
    erster = client.post("/export/gobd/speichern").json()["filename"]
    vorher = (ordner / erster).read_bytes()
    rechnung(client, "G-2")
    zweiter = client.post("/export/gobd/speichern").json()["filename"]
    assert zweiter != erster and (ordner / erster).read_bytes() == vorher


def test_fehlende_datei_und_formel(client, ordner):
    ort = rechnung(client, "G-3")
    eingang = empfangen(client, "x.xml", client.get(ort + "/xml").content)
    with SessionLocal() as s:
        s.get(IncomingInvoice, int(eingang.rsplit("/", 1)[1])).seller_name = "=1+1;A\nB"
        s.commit()
    (config.DATA_DIR / "companies" / client.slug / "invoices/2026/G-3.pdf").unlink()
    d = client.post("/export/gobd/speichern").json()
    assert d["ok"] and d["fehlend"] == 1
    with zipfile.ZipFile(ordner / d["filename"]) as z:
        assert "G-3.pdf" in z.read("fehlende-dateien.txt").decode()
        assert tabelle(z, "eingangsrechnungen.csv")[0]["seller_name"] == "'=1+1;A\nB"


def test_eingang_speichern(client, ordner):
    pdf = client.get(rechnung(client, "G-4") + "/pdf").content
    ort = empfangen(client, "x.pdf", pdf)
    seite = client.get(ort).text
    assert f"speichereDatei('{ort}', '?format=pdf'" in seite and "/datei?which" not in seite
    (ordner / "Eingang_G-4.pdf").write_bytes(b"andere Datei")
    for _ in range(2):
        d = client.post(ort + "/speichern?format=pdf").json()
        assert d["ok"] and d["filename"] == "Eingang_G-4-2.pdf"
    assert (ordner / "Eingang_G-4.pdf").read_bytes() == b"andere Datei"
    assert (ordner / "Eingang_G-4-2.pdf").read_bytes() == pdf
    client.post(ort + "/ordner-oeffnen?format=pdf")
    assert client.gezeigt == [ordner / "Eingang_G-4-2.pdf"] and len(client.geoeffnet) == 2
    assert client.post(ort + "/speichern?format=xml&oeffnen=false").json()["filename"] == "Eingang_G-4.xml"
    assert client.post("/eingang/999999/speichern").status_code == 404


def test_speicherfehler(client, ordner, monkeypatch):
    def voll(*_):
        raise OSError(28, "geheim")
    monkeypatch.setattr(main, "_ablegen", voll)
    r = client.post("/export/gobd/speichern")
    assert r.status_code == 500 and "Der Export" in r.json()["error"] and "geheim" not in r.text


def test_kachel(client):
    assert "speichereDatei('/export/gobd'" in client.get("/einstellungen").text
