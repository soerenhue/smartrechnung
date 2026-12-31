"""Format der Rechnungsnummern: Vorschau, Prüfung und Weiterzählen."""

from datetime import date

import pytest

from app import config
from app.nummern import formatiere, zaehler_aus
from test_empfaenger import POST, RECHNUNG, client  # noqa: F401 - Fixture

TAG = date(2026, 3, 5)
GUT = {"{year}-{nn:03d}": "2026-007", "RE-{yy}{mm:02d}/{nn:04d}": "RE-2603/0007",
       "{nn}/{yy}": "7/26", "{year}/{nn}": "2026/7", "{mm}.{nn:3}": "3.  7",
       "R{nn:02d} Post (A)": "R07 Post (A)", "{{x}}{nn}": "{x}7"}


@pytest.mark.parametrize("fmt, soll", GUT.items())
def test_format_und_zaehler(fmt, soll):
    assert formatiere(fmt, 7, TAG) == soll
    assert zaehler_aus(fmt, soll) == 7


@pytest.mark.parametrize("fmt", ["{year}", "", "{nn", "{foo}{nn}", "{nn.real}", "{nn!r}", "{}{nn}",
                                 "{nn:0999999999d}", "{nn:x}", "{year.__class__}{nn}"])
def test_ungueltig(client, fmt):
    with pytest.raises(ValueError):
        formatiere(fmt, 1)
    if fmt:
        assert client.get("/rechnungsnummer-vorschau", params={"format": fmt}).json()["ok"] is False
        r = client.post(f"/firmen/{client.slug}", data={"seller_name": "X", "number_format": fmt})
        assert r.status_code == 400
        assert config.get_company(client.slug).number_format == "{year}-{nn:03d}"


def test_vorschau(client):
    d = client.get("/rechnungsnummer-vorschau", params={"format": "RE-{nn:04d}", "next": "9"}).json()
    assert d == {"ok": True, "beispiele": ["RE-0009", "RE-0010"]}
    assert client.get("/rechnungsnummer-vorschau", params={"format": "{nn}", "next": "x"}).json()["ok"]
    assert "nummer_vorschau" in client.get(f"/firmen/{client.slug}").text
    assert "nummer_vorschau" in client.get("/firmen/neu").text


def test_zaehler_nicht_am_ende(client):
    c = config.get_company(client.slug)
    c.update({"number_format": "{nn}/{yy}"})
    erste = c.format_next_number()
    assert client.post("/neu", data={**POST, **RECHNUNG, "invoice_number": erste}).status_code == 303
    assert config.get_company(client.slug).next_number == 2
    # Von Hand vergeben und nicht im Format: Zähler bleibt
    client.post("/neu", data={**POST, **RECHNUNG, "invoice_number": "SONDER-99"})
    assert config.get_company(client.slug).next_number == 2
