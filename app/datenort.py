"""Wo die App ihre Daten ablegt.

Der gewählte Ordner steht in einer kleinen Merkdatei außerhalb der Daten. Fehlt
er beim Start, etwa weil ein Laufwerk nicht angeschlossen ist, darf die App
nicht stillschweigend mit einem leeren Ordner anfangen.
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from typing import Optional

DATENBANK = "erechnung.db"


class DatenordnerFehlt(RuntimeError):
    pass


def standard() -> Path:
    if sys.platform.startswith("win"):
        base = Path(os.environ.get("USERPROFILE") or Path.home()) / "Documents"
    elif sys.platform == "darwin":
        base = Path.home() / "Documents"
    else:
        base = Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local" / "share")
    return base / "SmartRechnung"


def merkdatei() -> Path:
    if sys.platform.startswith("win"):
        base = Path(os.environ.get("APPDATA") or Path.home() / "AppData" / "Roaming")
    elif sys.platform == "darwin":
        base = Path.home() / "Library" / "Application Support"
    else:
        base = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")
    return base / "SmartRechnung" / "datenordner.json"


def vorgabe() -> str:
    """Von außen fest vorgegebener Ordner (Umgebungsvariable)."""
    return os.environ.get("ERECHNUNG_DATA_DIR", "")


def gemerkt() -> Optional[Path]:
    datei = merkdatei()
    if not datei.exists():
        return None
    try:
        return Path(json.loads(datei.read_text(encoding="utf-8"))["datenordner"])
    except (OSError, ValueError, KeyError, TypeError) as e:
        raise DatenordnerFehlt(f"Die Datei {datei} ist nicht lesbar. Darin steht, wo deine Daten liegen.") from e


def merke(ordner: Path) -> None:
    datei = merkdatei()
    datei.parent.mkdir(parents=True, exist_ok=True)
    neu = datei.with_suffix(".neu")
    neu.write_text(json.dumps({"datenordner": str(ordner)}, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(neu, datei)


def aktuell() -> Path:
    if vorgabe():
        return Path(vorgabe()).expanduser().resolve()
    ordner = gemerkt()
    if ordner is None:
        return standard().resolve()
    if not (ordner / DATENBANK).is_file():
        raise DatenordnerFehlt(
            f"Der Datenordner {ordner} ist nicht erreichbar oder enthält keine Datenbank. "
            "Liegt er auf einem externen Laufwerk, schließe es an und starte SmartRechnung neu. "
            f"Der gemerkte Ort steht in der Datei {merkdatei()}.")
    return ordner.resolve()
