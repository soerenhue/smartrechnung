"""Datenordner an einen anderen Ort kopieren.

Der alte Ordner bleibt unverändert stehen. Der neue gilt erst, wenn jede Datei
geprüft ist. Danach nimmt die App bis zum Neustart nichts mehr an, damit keine
Rechnung im alten Ordner landet.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import sqlite3
import tempfile
import time
from contextlib import closing
from pathlib import Path

from starlette.responses import HTMLResponse

from . import datenort

# Oben im Datenordner: Datenbank wird eigens kopiert, der Rest gehört zum laufenden Programm
_NICHT_KOPIEREN = {datenort.DATENBANK, *(datenort.DATENBANK + e for e in ("-wal", "-shm", "-journal")),
                   "smartrechnung.lock", "startup.log", "stderr.log"}
_NEBENSACHE = {".DS_Store", "Thumbs.db", "desktop.ini"}
_CLOUD = {"mobile documents": "iCloud", "iclouddrive": "iCloud", "dropbox": "Dropbox", "onedrive": "OneDrive",
          "google drive": "Google Drive", "googledrive": "Google Drive", "cloudstorage": "einem Cloud-Dienst",
          "nextcloud": "Nextcloud"}


class UmzugFehler(ValueError):
    pass


def cloud(ziel: Path) -> str:
    """Name des Cloud-Dienstes, in dessen Ordner das Ziel liegt, sonst leer."""
    for teil in ziel.parts:
        for muster, name in _CLOUD.items():
            if teil.lower().startswith(muster):
                return name
    return ""


def _inhalt(ordner: Path) -> list[Path]:
    return [p for p in ordner.iterdir() if p.name not in _NEBENSACHE]


def groesse(ordner: Path) -> int:
    return sum(p.stat().st_size for p in ordner.rglob("*") if p.is_file())


def pruefe(text: str, quelle: Path) -> tuple[Path, str]:
    """Neuer Ordner als vollständiger Pfad. Dazu eine Erklärung, wenn er nicht
    geht, sonst ein leerer Text. Greift auf das Dateisystem zu und darf deshalb
    nur aus schreibenden Anfragen aufgerufen werden: Ein Netzwerkpfad würde
    sonst schon beim Prüfen eine Verbindung aufbauen."""
    try:
        ziel = Path(text.strip()).expanduser()
        if not text.strip() or not ziel.is_absolute():
            return ziel, "Bitte den vollständigen Pfad eintragen, z. B. ~/Firma/SmartRechnung"
        ziel = ziel.resolve()
        return ziel, _hindernis(ziel, quelle.resolve())
    except (OSError, RuntimeError, ValueError, StopIteration):
        return Path(), "Dieser Ordner ist nicht erreichbar."


def _hindernis(ziel: Path, quelle: Path) -> str:
    if ziel == quelle or (ziel.exists() and ziel.samefile(quelle)):
        return "Dort liegen die Daten schon."
    if quelle in ziel.parents:
        return "Der neue Ordner darf nicht im jetzigen Datenordner liegen."
    if ziel.exists():
        if not ziel.is_dir():
            return "Dort liegt eine Datei mit diesem Namen."
        if (ziel / datenort.DATENBANK).exists():
            return ("Dort liegen schon Daten von SmartRechnung, vielleicht von einem früheren "
                    "Umzug. Benenne den Ordner um oder wähle einen anderen.")
        if _inhalt(ziel):
            return ("Der Ordner ist nicht leer. Bitte einen neuen oder leeren Ordner wählen, "
                    f"z. B. {ziel / 'SmartRechnung'}")
    vorhanden = next(p for p in (ziel, *ziel.parents) if p.exists())
    if not os.access(vorhanden, os.W_OK):
        return f"Im Ordner {vorhanden} fehlen die Schreibrechte."
    if shutil.disk_usage(vorhanden).free < groesse(quelle) * 1.2 + 20_000_000:
        return "Auf dem Laufwerk ist nicht genug Platz."
    return ""


def _summen(ordner: Path) -> dict[str, str]:
    summen = {}
    for p in ordner.rglob("*"):
        rel = p.relative_to(ordner)
        if p.is_file() and p.name not in _NEBENSACHE and str(rel) not in _NICHT_KOPIEREN:
            with open(p, "rb") as f:
                summen[rel.as_posix()] = hashlib.file_digest(f, "sha256").hexdigest()
    return summen


def _zeilen(con: sqlite3.Connection) -> dict[str, int]:
    tabellen = [z[0] for z in con.execute("SELECT name FROM sqlite_master WHERE type = 'table'")]
    return {t: con.execute(f'SELECT count(*) FROM "{t}"').fetchone()[0] for t in tabellen}


def _kopiere_datenbank(quelle: Path, ziel: Path) -> None:
    with closing(sqlite3.connect(quelle)) as alt, closing(sqlite3.connect(ziel)) as neu:
        alt.backup(neu)
        if neu.execute("PRAGMA integrity_check").fetchone()[0] != "ok" or _zeilen(alt) != _zeilen(neu):
            raise UmzugFehler("Die Kopie der Datenbank ist nicht in Ordnung.")


def _speicherorte_anpassen(kopie: Path, quelle: Path, ziel: Path) -> None:
    """Zeigt der Speicherort einer Firma in den alten Datenordner, zieht er mit um."""
    for datei in (kopie / "companies").glob("*/seller.json"):
        daten = json.loads(datei.read_text(encoding="utf-8"))
        try:
            rel = Path(daten.get("save_folder") or "/").expanduser().resolve().relative_to(quelle)
        except (ValueError, OSError, RuntimeError):
            continue
        daten["save_folder"] = str(ziel / rel)
        datei.write_text(json.dumps(daten, indent=2, ensure_ascii=False), encoding="utf-8")


def ziehe_um(quelle: Path, ziel: Path) -> None:
    """Kopiert, prüft und merkt den neuen Ort. Bei einem Fehler bleibt alles beim Alten."""
    fertig = False
    kopie = None
    try:
        ziel.parent.mkdir(parents=True, exist_ok=True)
        kopie = Path(tempfile.mkdtemp(prefix=f".{ziel.name}-", dir=ziel.parent))

        def auslassen(ordner, namen):
            oben = Path(ordner) == quelle
            return {n for n in namen if n in _NEBENSACHE or (oben and n in _NICHT_KOPIEREN)}

        shutil.copytree(quelle, kopie, ignore=auslassen, dirs_exist_ok=True)
        if _summen(quelle) != _summen(kopie):
            raise UmzugFehler("Die Kopie stimmt nicht mit dem Original überein.")
        _kopiere_datenbank(quelle / datenort.DATENBANK, kopie / datenort.DATENBANK)
        _speicherorte_anpassen(kopie, quelle, ziel)
        if ziel.exists():
            for p in ziel.iterdir():
                if p.name not in _NEBENSACHE:
                    raise UmzugFehler("Der Ordner ist nicht mehr leer.")
                p.unlink()
            ziel.rmdir()
        os.rename(kopie, ziel)
        kopie = ziel  # bis der Ort gemerkt ist, wird bei einem Fehler aufgeräumt
        datenort.merke(ziel)
        fertig = True
    finally:
        if kopie is not None and not fertig:
            shutil.rmtree(kopie, ignore_errors=True)


class Umzugssperre:
    """ASGI-Middleware: hält während und nach dem Umzug alle Anfragen an."""

    FREI = "/datenordner/beenden"
    zustand = ""   # "", "laeuft" oder "fertig"
    aktiv = 0
    ziel = ""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        cls = Umzugssperre
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        if cls.zustand and scope["path"] != cls.FREI:
            return await HTMLResponse(seite(cls.zustand, cls.ziel), status_code=503)(scope, receive, send)
        cls.aktiv += 1
        try:
            await self.app(scope, receive, send)
        finally:
            cls.aktiv -= 1

    @classmethod
    def umziehen(cls, quelle: Path, ziel: Path) -> None:
        if cls.zustand:
            raise UmzugFehler("Der Umzug läuft schon.")
        cls.zustand = "laeuft"
        try:
            ende = time.monotonic() + 15
            while cls.aktiv > 1:  # nur noch die Anfrage, die den Umzug auslöst
                if time.monotonic() > ende:
                    raise UmzugFehler("Die App ist noch beschäftigt. Bitte gleich noch einmal versuchen.")
                time.sleep(0.05)
            ziehe_um(quelle, ziel)
        except BaseException:
            cls.zustand = ""
            raise
        cls.zustand, cls.ziel = "fertig", str(ziel)


def seite(zustand: str, ziel: str) -> str:
    from html import escape
    if zustand == "laeuft":
        titel, text, knopf = "Daten werden kopiert", "Bitte einen Moment warten und das Fenster offen lassen.", ""
    else:
        titel = "Umzug abgeschlossen"
        text = (f"Alle Daten sind kopiert und geprüft. Ab dem nächsten Start arbeitet SmartRechnung mit<br>"
                f"<code>{escape(ziel)}</code></p><p>Bitte beende die App jetzt und starte sie neu. Der alte "
                "Ordner steht unverändert noch da. Lösche ihn erst, wenn nach dem Neustart alles stimmt.")
        knopf = (f'<form method="post" action="{Umzugssperre.FREI}"><button>SmartRechnung beenden</button></form>')
    return f"""<!doctype html><html lang="de"><head><meta charset="utf-8"><title>SmartRechnung</title>
<style>body{{font:16px/1.55 -apple-system,"Segoe UI",sans-serif;background:#f9fafb;color:#111827}}
main{{max-width:640px;margin:60px auto;background:#fff;border:1px solid #e5e7eb;border-radius:10px;padding:28px}}
code{{word-break:break-all}} button{{font:inherit;padding:10px 18px;border:0;border-radius:6px;background:#3b82f6;
color:#fff;cursor:pointer}}</style></head><body><main><h1>{titel}</h1><p>{text}</p>{knopf}</main></body></html>"""
