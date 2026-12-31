"""Zahlen in deutscher Schreibweise: 1.234,5"""

from __future__ import annotations

from decimal import Decimal, InvalidOperation


def zahl(wert, stellen: int = 2, mindestens: int | None = None) -> str:
    """Zahl mit Dezimalkomma. `mindestens`: so viele Nachkommastellen bleiben,
    weitere Nullen am Ende fallen weg (Standard: alle `stellen` zeigen).
    Was keine Zahl ist, z. B. ein leeres Feld einer fremden E-Rechnung,
    bleibt unverändert."""
    try:
        d = Decimal(str(wert))
    except InvalidOperation:
        return "" if wert is None else str(wert)
    if not d.is_finite():
        return str(wert)
    ganz, _, rest = f"{d:,.{stellen}f}".partition(".")
    if mindestens is not None:
        rest = rest[:mindestens] + rest[mindestens:].rstrip("0")
    return ganz.replace(",", ".") + ("," + rest if rest else "")
