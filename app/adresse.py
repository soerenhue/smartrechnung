"""Empfängeradresse mit Zusatzzeilen und Postfach."""

from __future__ import annotations

import re

MAX_ZUSATZZEILEN = 4


def zusatzzeilen(text: str) -> list[str]:
    return [z.strip() for z in (text or "").splitlines() if z.strip()]


def postfach_nummer(text: str) -> str:
    """Nur die Nummer, auch wenn jemand "Postfach 12 34 56" eintippt."""
    return re.sub(r"^\s*postfach\b[\s:]*", "", text or "", flags=re.IGNORECASE).strip()


def zustellzeile(street: str, pobox: str) -> str:
    return f"Postfach {pobox}" if pobox else street


def adresszeilen(extra: str, street: str, pobox: str) -> list[str]:
    """Zeilen zwischen Name und PLZ/Ort, so wie sie auf dem Brief stehen."""
    return [*zusatzzeilen(extra), *[z for z in [zustellzeile(street, pobox)] if z]]


def adressfehler(extra: str, street: str, pobox: str) -> list[str]:
    fehler = []
    if not street and not pobox:
        fehler.append("BR-11: Straße oder Postfach des Empfängers fehlt (BT-50)")
    if street and pobox:
        fehler.append("Bitte beim Empfänger nur Straße oder Postfach eintragen, nicht beides: "
                      "Ein Postfach hat meist eine eigene PLZ.")
    if len(zusatzzeilen(extra)) > MAX_ZUSATZZEILEN:
        fehler.append(f"Der Adresszusatz darf höchstens {MAX_ZUSATZZEILEN} Zeilen haben.")
    return fehler
