"""Leistungszeitraum statt Leistungsdatum."""

from datetime import date

import fitz
import pytest

from app import config, service
from app.db import SessionLocal
from app.models import Invoice
from test_empfaenger import POST, RECHNUNG, client  # noqa: F401 - Fixture

NOVEMBER = {"delivery_kind": "period", "delivery_date": "2026-11-01", "delivery_end": "2026-11-30"}


@pytest.mark.parametrize("vorlage", ["standard.html", "minimal.html"])
def test_zeitraum(client, vorlage):
    from app.branding import save_branding
    c = config.get_company(client.slug)
    save_branding(c, {"template": vorlage})
    r = client.post("/neu", data={**POST, **RECHNUNG, **NOVEMBER, "invoice_number": "Z-1"})
    assert r.status_code == 303, r.text
    ort = r.headers["location"]
    text = fitz.open(stream=client.get(ort + "/pdf").content)[0].get_text()
    assert "01.11.2026 – 30.11.2026" in text and "leistungszeitraum" in text.lower()
    assert "01.11.2026 – 30.11.2026" in client.get(ort).text
    assert "Leistungszeitraum: 01.11.2026 – 30.11.2026" in client.get(ort + "/verifizieren").text
    with SessionLocal() as s:
        inv = s.query(Invoice).filter(Invoice.company_slug == client.slug).one()
        xml = (config.DATA_DIR / inv.xml_path).read_text(encoding="utf-8")
        assert service.verify_chain(s, c) == []
        inv.delivery_end = date(2026, 11, 29)
        s.commit()
        assert service.verify_chain(s, c)
    assert "BillingSpecifiedPeriod" in xml and "20261101" in xml and "20261130" in xml
    assert "ActualDeliverySupplyChainEvent" not in xml


def test_datum_bleibt_wie_bisher(client):
    # Ein verstecktes Ende-Feld darf beim Leistungsdatum nicht wirken
    r = client.post("/neu", data={**POST, **RECHNUNG, "delivery_kind": "date",
                                  "delivery_end": "2026-12-31", "invoice_number": "D-1"})
    assert "Leistungsdatum:</strong> 30.12.2026" in client.get(r.headers["location"]).text
    with SessionLocal() as s:
        inv = s.query(Invoice).filter(Invoice.company_slug == client.slug).one()
        assert inv.delivery_end is None
        xml = (config.DATA_DIR / inv.xml_path).read_text(encoding="utf-8")
    assert "ActualDeliverySupplyChainEvent" in xml and "BillingSpecifiedPeriod" not in xml


@pytest.mark.parametrize("falsch", [{"delivery_end": "2026-10-31"}, {"delivery_end": ""}, {"delivery_date": ""}])
def test_ungueltiger_zeitraum(client, falsch):
    r = client.post("/neu", data={**POST, **RECHNUNG, **NOVEMBER, **falsch, "invoice_number": "F-1"})
    assert r.status_code == 400
