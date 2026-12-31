"""Seitenzahl "Seite x von y" auf allen Seiten, aber nur bei mehreren Seiten."""

import re

import fitz
import pytest

from app import config
from app.branding import save_branding
from test_empfaenger import POST, RECHNUNG, client  # noqa: F401 - Fixture


@pytest.mark.parametrize("vorlage", ["standard.html", "minimal.html"])
def test_seitenzahl(client, vorlage):
    save_branding(config.get_company(client.slug), {"template": vorlage})

    def seitenzahlen(nummer, positionen):
        zeilen = {f"{k}_{i}": v for i in range(1, positionen + 1) for k, v in
                  dict(desc="Beratung\nZeile 2\nZeile 3", qty="1", unit="HUR", price="100", tax="19").items()}
        r = client.post("/neu", data={**POST, **RECHNUNG, **zeilen, "invoice_number": nummer})
        assert r.status_code == 303, r.text
        pdf = fitz.open(stream=client.get(r.headers["location"] + "/pdf").content)
        return [re.findall(r"Seite \d+ von \d+", s.get_text()) for s in pdf]

    assert seitenzahlen("S-1", 1) == [[]]
    viele = seitenzahlen("S-2", 40)
    n = len(viele)
    assert n > 2
    assert viele == [[f"Seite {i} von {n}"] for i in range(1, n + 1)]
