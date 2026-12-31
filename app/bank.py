"""IBAN prüfen und BIC und Bankname dazu finden, alles ohne Internet."""

from __future__ import annotations

import csv
import re
from functools import lru_cache
from pathlib import Path
from typing import NamedTuple

_VERZEICHNIS = Path(__file__).parent / "bankleitzahlen.csv"

# Länge der IBAN je Land laut IBAN-Register (ISO 13616)
_LAENGEN = {land: int(laenge) for land, laenge in re.findall(r"([A-Z]{2})(\d\d)", """
    AD24 AE23 AL28 AT20 AZ28 BA20 BE16 BG22 BH22 BR29 BY28 CH21 CR22 CY28 CZ24 DE22 DK18 DO28
    EE20 EG29 ES24 FI18 FO18 FR27 GB22 GE22 GI23 GL18 GR27 GT28 HR21 HU28 IE22 IL23 IS26 IT27
    JO30 KW30 KZ20 LB28 LI21 LT20 LU20 LV21 MC27 MD24 ME22 MK19 MR27 MT31 MU30 NL18 NO15 PK24
    PL28 PS29 PT25 QA29 RO24 RS22 SA24 SE24 SI19 SK24 SM27 TN24 TR26 UA29 VA22 VG24 XK20""")}


class Bank(NamedTuple):
    bic: str
    name: str


def normalisiert(iban: str) -> str:
    """Großbuchstaben, höchstens einfache Leerzeichen. Die Gruppierung bleibt."""
    return " ".join((iban or "").upper().split())


def iban_fehler(iban: str) -> str:
    """Erklärung, was an der IBAN nicht stimmt, sonst ''. Leer ist erlaubt."""
    nr = normalisiert(iban).replace(" ", "")
    if not nr:
        return ""
    if not re.fullmatch(r"[A-Z0-9]+", nr, re.ASCII):
        return "Die IBAN darf nur Buchstaben und Ziffern enthalten."
    if not re.match(r"[A-Z]{2}", nr):
        return "Die IBAN beginnt mit zwei Buchstaben für das Land, z. B. DE."
    soll = _LAENGEN.get(nr[:2])
    if soll and len(nr) != soll:
        return f"Eine IBAN mit {nr[:2]} hat {soll} Stellen, eingegeben sind {len(nr)}."
    if not re.fullmatch(r"[A-Z]{2}\d{2}[A-Z0-9]{10,30}", nr) or (nr[:2] == "DE" and not nr[2:].isdigit()):
        return "Der Aufbau der IBAN stimmt nicht."
    if int("".join(str(int(z, 36)) for z in nr[4:] + nr[:4])) % 97 != 1:
        return "Die Prüfsumme der IBAN stimmt nicht. Bitte auf Zahlendreher prüfen."
    return ""


@lru_cache(maxsize=1)
def _banken() -> dict[str, Bank]:
    with open(_VERZEICHNIS, encoding="utf-8", newline="") as f:
        zeilen = csv.reader((z for z in f if not z.startswith("#")), delimiter=";")
        return {blz: Bank(bic, name) for blz, bic, name in zeilen}


def bank_zu(iban: str) -> Bank | None:
    """Bank zu einer gültigen deutschen IBAN laut Bankleitzahlendatei."""
    nr = normalisiert(iban).replace(" ", "")
    if not nr.startswith("DE") or iban_fehler(nr):
        return None
    return _banken().get(nr[4:12])
