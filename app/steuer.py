"""Umsatzsteuer je Steuersatz."""

from __future__ import annotations

from decimal import ROUND_HALF_UP, Decimal
from typing import NamedTuple


class Steuergruppe(NamedTuple):
    rate: Decimal
    basis: Decimal
    tax: Decimal


def steuergruppen(items) -> list[Steuergruppe]:
    """Fasst die Positionen je Steuersatz zusammen. EN 16931 (BR-CO-17)
    verlangt die Steuer aus der Summe je Satz. Einzeln gerundete Positionen
    ergäben bei vielen kleinen Beträgen eine andere Steuer."""
    basis: dict[Decimal, Decimal] = {}
    for it in items:
        satz = Decimal(it.tax_rate).quantize(Decimal("0.01"))
        basis[satz] = basis.get(satz, Decimal("0")) + it.net_amount
    return [Steuergruppe(satz, netto, (netto * satz / 100).quantize(Decimal("0.01"), ROUND_HALF_UP))
            for satz, netto in sorted(basis.items())]
