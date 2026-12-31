"""Datenordner umziehen und beim Start wiederfinden."""

import json
import os
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest

from app import config, datenort, umzug
from test_empfaenger import client  # noqa: F401 - Fixture
from test_gobd_export import empfangen, rechnung

PROJEKT = Path(__file__).parent.parent


@pytest.fixture
def merkdatei(tmp_path, monkeypatch):
    p = tmp_path / "merk" / "datenordner.json"
    monkeypatch.setattr(datenort, "merkdatei", lambda: p)
    monkeypatch.setattr(umzug.Umzugssperre, "zustand", "")
    monkeypatch.setattr(datenort, "vorgabe", lambda: "")
    return p


def stand(ordner):
    return {str(p.relative_to(ordner)): p.read_bytes() for p in ordner.rglob("*") if p.is_file()}


def test_umzug(client, merkdatei, tmp_path):
    quelle = config.DATA_DIR
    config.get_company(client.slug).update({"save_folder": str(quelle / "ablage" / "{year}")})
    ort = rechnung(client, "U-1")
    empfangen(client, "x.pdf", client.get(ort + "/pdf").content)
    (quelle / "geloeschte-firmen").mkdir(exist_ok=True)
    (quelle / "geloeschte-firmen" / "alt.txt").write_text("bleibt")
    vorher = stand(quelle)
    ziel = tmp_path / "Neuer Ort Ü" / "SmartRechnung"

    r = client.post("/datenordner/pruefung", data={"ziel": str(ziel)}).json()
    assert r["ok"] and not r["hinweis"] and not ziel.parent.exists()
    assert client.post("/datenordner", data={"ziel": str(ziel)}).status_code == 303
    assert datenort.aktuell() == ziel.resolve()
    assert {k: v for k, v in stand(quelle).items() if not k.endswith(".log")} == \
           {k: v for k, v in vorher.items() if not k.endswith(".log")}
    neu = stand(ziel)
    for k, v in vorher.items():
        if k.startswith(("companies", "geloeschte")) and not k.endswith("seller.json"):
            assert neu[k] == v
    assert "startup.log" not in neu and [p.name for p in ziel.parent.iterdir()] == ["SmartRechnung"]
    seller = json.loads(neu[f"companies/{client.slug}/seller.json"])
    assert seller["save_folder"] == str(ziel.resolve() / "ablage" / "{year}")
    if os.name == "posix":
        assert (ziel / "companies" / client.slug / "seller.json").stat().st_mode & 0o77 == 0
    with sqlite3.connect(ziel / "erechnung.db") as con:
        assert con.execute("SELECT count(*) FROM invoices WHERE invoice_number='U-1'").fetchone() == (1,)

    # Bis zum Neustart nimmt die App nichts mehr an, auch keine fremden Anfragen
    for r in (client.get("/"), client.post("/neu", data={}), client.post("/export/gobd/speichern")):
        assert r.status_code == 503 and "neu" in r.text
    assert client.post("/datenordner/beenden").status_code == 200
    assert client.post("/datenordner/beenden", headers={"origin": "http://boese.example"}).status_code == 403

    # Mit dem neuen Ordner stimmen Pfade und Hash-Kette
    probe = ("from app import config, service, db, models, main\n"
             "s = db.SessionLocal()\n"
             "i = s.query(models.Invoice).filter_by(invoice_number='U-1').one()\n"
             "assert (config.DATA_DIR / i.pdf_path).is_file()\n"
             "assert service.verify_chain(s, config.get_company(i.company_slug)) == []\n"
             "print(config.DATA_DIR)")
    aus = subprocess.run([sys.executable, "-c", probe], cwd=PROJEKT, capture_output=True, text=True,
                         env={**os.environ, "ERECHNUNG_DATA_DIR": str(ziel)}, check=True).stdout
    assert aus.strip() == str(ziel.resolve())


def test_ungeeignete_ziele(client, merkdatei, tmp_path):
    q = config.DATA_DIR
    (tmp_path / "voll").mkdir()
    (tmp_path / "voll" / "x").write_text("x")
    (tmp_path / "alt").mkdir()
    (tmp_path / "alt" / "erechnung.db").write_text("x")
    for ziel, text in (("", "vollständigen Pfad"), ("Firma", "vollständigen Pfad"), (str(q), "schon"),
                       (str(q / "neu"), "nicht im jetzigen"), (str(tmp_path / "voll"), "nicht leer"),
                       (str(tmp_path / "voll" / "x"), "Datei"), (str(tmp_path / "alt"), "schon Daten"),
                       (str(q.parent), "nicht leer"), ("/x\x00y", "nicht erreichbar")):
        d = client.post("/datenordner/pruefung", data={"ziel": ziel}).json()
        assert not d["ok"] and text in d["fehler"], (ziel, d)
        assert client.post("/datenordner", data={"ziel": ziel}).status_code == 400
    assert not merkdatei.exists() and umzug.Umzugssperre.zustand == ""


def test_zu_wenig_platz(client, merkdatei, tmp_path, monkeypatch):
    monkeypatch.setattr(umzug, "groesse", lambda _: 10 ** 18)
    assert "Platz" in client.post("/datenordner/pruefung", data={"ziel": str(tmp_path / "n")}).json()["fehler"]


def test_cloud_nur_mit_bestaetigung(client, merkdatei, tmp_path):
    ziel = tmp_path / "Dropbox" / "SR"
    assert "Dropbox" in client.post("/datenordner/pruefung", data={"ziel": str(ziel)}).json()["hinweis"]
    r = client.post("/datenordner", data={"ziel": str(ziel)})
    assert r.status_code == 400 and not ziel.exists()
    assert client.post("/datenordner", data={"ziel": str(ziel), "trotzdem": "1"}).status_code == 303
    assert ziel.is_dir()


@pytest.mark.parametrize("stelle", ["_summen", "_kopiere_datenbank", "merke"])
def test_fehler_laesst_alles_beim_alten(client, merkdatei, tmp_path, monkeypatch, stelle):
    def kaputt(*_):
        raise OSError(28, "geheim")
    monkeypatch.setattr(datenort if stelle == "merke" else umzug, stelle, kaputt)
    ziel = tmp_path / "n" / "SR"
    r = client.post("/datenordner", data={"ziel": str(ziel)})
    assert r.status_code == 400 and "weiter der bisherige Ordner" in r.text and "geheim" not in r.text
    assert list(ziel.parent.iterdir()) == [] and not merkdatei.exists()
    assert client.get("/einstellungen").status_code == 200


def test_leerer_ordner_mit_ds_store(client, merkdatei, tmp_path):
    ziel = tmp_path / "leer"
    ziel.mkdir()
    (ziel / ".DS_Store").write_text("x")
    assert client.post("/datenordner", data={"ziel": str(ziel)}).status_code == 303
    assert (ziel / "erechnung.db").is_file()


def test_fest_vorgegeben(client):
    assert "ERECHNUNG_DATA_DIR" in client.get("/datenordner").text
    assert client.post("/datenordner", data={"ziel": "/tmp/x"}).status_code == 400
    assert str(config.DATA_DIR) in client.get("/einstellungen").text


def test_auswahl_im_fenster(client, merkdatei, monkeypatch):
    class Fenster:
        def create_file_dialog(self, _):
            return ("/Volumes/Platte/Firma",)
    assert client.post("/datenordner/auswaehlen").json() == {"ordner": ""}
    monkeypatch.setitem(sys.modules, "webview", type("W", (), {"FOLDER_DIALOG": 20, "windows": [Fenster()]}))
    assert "Ordner auswählen" in client.get("/datenordner").text
    assert client.post("/datenordner/auswaehlen").json() == {"ordner": str(Path("/Volumes/Platte/Firma/SmartRechnung"))}


def test_beenden_nur_nach_umzug(client, merkdatei, monkeypatch):
    zu = []

    class Fenster:
        def destroy(self):
            zu.append("Fenster")
    monkeypatch.setitem(sys.modules, "webview", type("W", (), {"windows": [Fenster()]}))
    client.post("/datenordner/beenden")
    assert zu == []
    monkeypatch.setattr(umzug.Umzugssperre, "zustand", "fertig")
    client.post("/datenordner/beenden")
    assert zu == ["Fenster"]


def test_fehlender_ordner_startet_nicht_leer(merkdatei, tmp_path):
    datenort.merke(tmp_path / "weg")
    with pytest.raises(datenort.DatenordnerFehlt, match="nicht erreichbar"):
        datenort.aktuell()
    assert not (tmp_path / "weg").exists()
    merkdatei.write_text("{kaputt")
    with pytest.raises(datenort.DatenordnerFehlt, match="nicht lesbar"):
        datenort.aktuell()


@pytest.mark.skipif(sys.platform.startswith("win"), reason="HOME gilt nur unter macOS und Linux")
def test_programmstart(tmp_path):
    env = {k: v for k, v in os.environ.items() if k not in ("ERECHNUNG_DATA_DIR", "XDG_CONFIG_HOME", "XDG_DATA_HOME")}
    env["HOME"] = str(tmp_path)
    probe = ("import sys, pathlib, launcher as l\n"
             "l._already_running = lambda *_: False\n"
             "l._zeige_datenfehler = lambda t: pathlib.Path(sys.argv[1]).write_text(t)\n"
             "if l._DATEN_FEHLER: sys.exit(l.main())\n"
             "pathlib.Path(sys.argv[1]).write_text('ok ' + str(l._DATEN))")

    def start():
        aus = tmp_path / "aus.txt"
        subprocess.run([sys.executable, "-c", probe, str(aus)], cwd=PROJEKT, env=env, timeout=60)
        return aus.read_text()
    assert start().startswith("ok ") and start().endswith("SmartRechnung")
    code = "from pathlib import Path; from app import datenort; datenort.merke(Path(r'%s'))" % (tmp_path / "weg")
    subprocess.run([sys.executable, "-c", code], cwd=PROJEKT, env=env, check=True)
    assert "nicht erreichbar" in start()
    assert not (tmp_path / "weg").exists()


def test_einstellungen_getrennt(client):
    firma, app = client.get("/einstellungen").text.split('id="bereich-app"')
    for ziel in ("/kunden", "/artikel", "/export/gobd", f"/firmen/{client.slug}#save-folder"):
        assert f'href="{ziel}"' in firma and f'href="{ziel}"' not in app
    for ziel in ("/firmen", "/datenordner", "/ueber"):
        assert f'class="settings-tile" href="{ziel}"' in app and f'class="settings-tile" href="{ziel}"' not in firma


def test_kopfleiste_nennt_firma_einmal(client, monkeypatch):
    def kopf():
        return client.get("/kunden").text.split("<header>")[1].split("</header>")[0]
    c = config.get_company(client.slug)
    monkeypatch.setattr("app.main.list_companies", lambda: [c])
    assert kopf().count(c.display_name) == 1 and "<select" not in kopf()
    andere = config.Company("zweite", {"display_name": "Zweite GmbH"})
    monkeypatch.setattr("app.main.list_companies", lambda: [c, andere])
    assert kopf().count(c.display_name) == 1 and "Zweite GmbH" in kopf()


def test_fremde_seite_loest_keine_pruefung_aus(client, merkdatei, monkeypatch):
    """Sonst könnte jede Webseite die App einen Netzwerkpfad öffnen lassen."""
    geprueft = []
    monkeypatch.setattr(umzug, "pruefe", lambda *a: geprueft.append(a) or (Path("/"), "x"))
    pfad = r"\\boese.example\freigabe"
    assert client.get("/datenordner/pruefung", params={"ziel": pfad}).status_code == 405
    fremd = {"origin": "http://boese.example"}
    for adresse in ("/datenordner/pruefung", "/datenordner"):
        assert client.post(adresse, data={"ziel": pfad}, headers=fremd).status_code == 403
    assert geprueft == []
