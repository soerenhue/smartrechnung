"""Platzhalter in Rechnungsnummern, z. B. RE-{yy}{mm:02d}/{nn:04d}, und im
Speicherort, z. B. ~/Rechnungen/{year}"""

from __future__ import annotations

import re
from datetime import date
from pathlib import Path
from string import Formatter
from typing import Optional

DATUM = ("year", "yy", "month", "mm")
PLATZHALTER = (*DATUM, "nn")


def _zerlege(fmt: str, erlaubt: tuple[str, ...] = PLATZHALTER) -> tuple[list[tuple[str, Optional[str], str]], str]:
    """Zerlegt das Format in (Text, Platzhalter, Breite). Dazu ein Hinweis für
    den Benutzer, wenn es nicht stimmt, sonst ein leerer Text."""
    try:
        roh = list(Formatter().parse(fmt))
    except ValueError:
        return [], "Die geschweiften Klammern passen nicht zusammen."
    teile = []
    for text, feld, breite, umwandlung in roh:
        if feld is not None:
            if feld not in erlaubt or umwandlung:
                return [], (f"Unbekannter Platzhalter {{{feld}}}. Möglich sind "
                            + ", ".join(f"{{{p}}}" for p in erlaubt) + ".")
            if not re.fullmatch(r"(0?[1-9]?d?)", breite or ""):
                return [], (f"Unbekannte Angabe „{breite}“ bei {{{feld}}}. "
                            + ("Beispiel für vier Stellen: {nn:04d}" if "nn" in erlaubt
                               else "Beispiel für zwei Stellen: {mm:02d}"))
        teile.append((text, feld, breite or ""))
    if "nn" in erlaubt and not any(feld == "nn" for _, feld, _ in teile):
        return [], "Die laufende Nummer {nn} fehlt. Sonst bekäme jede Rechnung dieselbe Nummer."
    return teile, ""


def format_fehler(fmt: str) -> str:
    """Hinweis für den Benutzer oder leerer Text, wenn das Format stimmt."""
    return _zerlege(fmt)[1]


def _teile(fmt: str) -> list[tuple[str, Optional[str], str]]:
    teile, fehler = _zerlege(fmt)
    if fehler:
        raise ValueError(fehler)
    return teile


def formatiere(fmt: str, n: int, tag: Optional[date] = None) -> str:
    """Rechnungsnummer zum Zählerstand n. ValueError mit Erklärung, wenn das
    Format nicht stimmt."""
    return _einsetzen(_teile(fmt), tag or date.today(), nn=n)


def _einsetzen(teile, tag: date, **weitere: int) -> str:
    werte = {"year": tag.year, "yy": tag.year % 100, "month": tag.month, "mm": tag.month, **weitere}
    return "".join(text + (format(werte[feld], breite) if feld else "")
                   for text, feld, breite in teile)


def ordner(pfad: str, tag: Optional[date] = None) -> Path:
    """Speicherort zum Datum. ValueError mit Erklärung, wenn er nicht stimmt."""
    ziel, fehler = _ordner(pfad, tag)
    if fehler:
        raise ValueError(fehler)
    return ziel


def ordner_fehler(pfad: str) -> str:
    """Hinweis für den Benutzer oder leerer Text, wenn der Speicherort stimmt."""
    return _ordner(pfad, None)[1]


def _ordner(pfad: str, tag: Optional[date]) -> tuple[Path, str]:
    teile, fehler = _zerlege(pfad, DATUM)
    if fehler:
        return Path(), fehler
    try:
        ziel = Path(_einsetzen(teile, tag or date.today())).expanduser()
    except RuntimeError:
        ziel = Path()
    if not ziel.is_absolute():
        return ziel, "Bitte den vollständigen Pfad eintragen, z. B. ~/Documents/Rechnungen/{year}"
    return ziel, ""


def zaehler_aus(fmt: str, nummer: str) -> Optional[int]:
    """Zählerstand aus einer Rechnungsnummer oder None, wenn sie nicht zum
    Format passt (z. B. von Hand vergeben)."""
    stellen = {"year": r"\d{4}", "yy": r"\d{1,2}", "month": r"\d{1,2}", "mm": r"\d{1,2}"}
    muster, gesehen = "", False
    for text, feld, breite in _teile(fmt):
        muster += re.escape(text)
        if feld == "nn":
            muster += r"\s*(?P=nn)" if gesehen else r"\s*(?P<nn>\d+)"
            gesehen = True
        elif feld:
            weite = re.fullmatch(r"0?([1-9])d?", breite)
            muster += (rf"[\d ]{{{weite[1]},}}" if weite and feld != "year" else stellen[feld])
    m = re.fullmatch(muster, nummer)
    return int(m["nn"]) if m else None
