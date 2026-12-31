"""Platzhalter im Speicherort."""

from datetime import date
from pathlib import Path

import pytest

from app import config, main
from app.db import SessionLocal
from app.models import IncomingInvoice
from app.nummern import ordner
from test_empfaenger import POST, RECHNUNG, client  # noqa: F401 - Fixture
from test_gobd_export import empfangen, rechnung

TAG = date(2027, 3, 5)


def test_einsetzen(tmp_path):
    assert ordner(f"{tmp_path}/{{year}}/{{mm:02d}}", TAG) == tmp_path / "2027" / "03"
    assert ordner(f"{tmp_path}/R{{yy}}-{{month}}", TAG) == tmp_path / "R27-3"
    assert ordner(str(tmp_path)) == tmp_path
    assert ordner("~/R/{year}", TAG) == Path.home() / "R" / "2027"


@pytest.mark.parametrize("pfad, text", [
    ("/x/{jahr}", "{year}, {yy}, {month}, {mm}"), ("/x/{nn}", "Unbekannter Platzhalter"),
    ("/x/{year", "Klammern"), ("/x/{mm:zz}", "{mm:02d}"), ("Rechnungen/{year}", "vollständigen Pfad"),
    ("/x/{year!r}", "Unbekannter")])
def test_fehler(client, pfad, text):
    with pytest.raises(ValueError) as e:
        ordner(pfad)
    assert text in str(e.value)
    d = client.get("/speicherort-vorschau", params={"pfad": pfad}).json()
    assert not d["ok"] and text in d["fehler"]
    r = client.post(f"/firmen/{client.slug}", data={"save_folder": pfad, "number_format": "{nn}"})
    assert r.status_code == 400 and config.get_company(client.slug).save_folder == ""


def test_vorschau_legt_nichts_an(client, tmp_path):
    d = client.get("/speicherort-vorschau", params={"pfad": f"{tmp_path}/{{year}}"}).json()
    assert d == {"ok": True, "ordner": str(tmp_path / str(date.today().year))}
    assert list(tmp_path.iterdir()) == []
    assert client.get("/speicherort-vorschau").json() == {"ok": True, "ordner": ""}
    assert 'id="ordner_vorschau"' in client.get(f"/firmen/{client.slug}").text


def test_rechnungsdatum_zaehlt(client, tmp_path, monkeypatch):
    class Spaeter(date):
        @classmethod
        def today(cls):
            return cls(2027, 1, 4)
    gezeigt = []
    monkeypatch.setattr(main, "_reveal_in_system", gezeigt.append)
    config.get_company(client.slug).update({"save_folder": f"{tmp_path}/{{year}}/{{mm:02d}}"})
    ort = rechnung(client, "O-1")
    eingang = empfangen(client, "x.pdf", client.get(ort + "/pdf").content)
    monkeypatch.setattr(main, "date", Spaeter)
    monkeypatch.setattr("app.nummern.date", Spaeter)

    for basis, name in ((ort, "Rechnung_O-1.pdf"), (eingang, "Eingang_O-1.pdf")):
        d = client.post(basis + "/speichern?oeffnen=false").json()
        assert Path(d["folder"]) == tmp_path / "2026" / "12" and d["filename"] == name
        client.post(basis + "/ordner-oeffnen")
        assert gezeigt[-1] == tmp_path / "2026" / "12" / name
    assert Path(client.post("/export/gobd/speichern").json()["folder"]) == tmp_path / "2027" / "01"

    # Ohne lesbares Rechnungsdatum zählt der Eingang
    with SessionLocal() as s:
        rec = s.get(IncomingInvoice, int(eingang.rsplit("/", 1)[1]))
        rec.issue_date_str, rec.received_at = "?", rec.received_at.replace(year=2025, month=7, day=1)
        s.commit()
    assert Path(client.post(eingang + "/speichern?oeffnen=false").json()["folder"]) == tmp_path / "2025" / "07"


def test_belegdatum():
    assert main._belegdatum("20261231") == main._belegdatum("2026-12-31") == date(2026, 12, 31)
    assert main._belegdatum("") is None and main._belegdatum("31.12.2026") is None
