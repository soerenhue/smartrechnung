"""Pflichtangaben der Gesellschaft: Geschäftsführer, Sitz, Registergericht, Registernummer."""

import facturx
import fitz
import pytest

from app import config, service
from app.branding import save_branding
from app.db import SessionLocal
from app.einvoice_validator import validate_einvoice_xml
from app.models import Invoice
from test_empfaenger import POST, RECHNUNG, client  # noqa: F401 - Fixture

ANGABEN = {"seller_contact": "Erika Muster", "seller_phone": "+49 30 1234567", "seller_fax": "+49 30 1234568",
           "seller_tax_number": "12/345/67890",
           "seller_managers": "Erika Muster, Max Beispiel", "seller_seat": "Musterstadt",
           "seller_register_court": "Amtsgericht Musterstadt", "seller_register_number": "HRB 12345"}


@pytest.mark.parametrize("vorlage", ["standard.html", "minimal.html"])
def test_auf_pdf_und_im_xml(client, vorlage):
    c = config.get_company(client.slug)
    r = client.post(f"/firmen/{client.slug}", data={**{k: v for k, v in c._data.items() if isinstance(v, str)}, **ANGABEN})
    assert r.status_code == 303, r.text
    seite = client.get(f"/firmen/{client.slug}").text
    assert all(f'value="{v}"' in seite for v in ANGABEN.values())
    save_branding(c, {"template": vorlage})
    r = client.post("/neu", data={**POST, **RECHNUNG, "invoice_number": "G-1"})
    assert r.status_code == 303, r.text
    text = " ".join(fitz.open(stream=client.get(r.headers["location"] + "/pdf").content)[0].get_text().split())
    for soll in ("Sitz der Gesellschaft: Musterstadt", "Registergericht: Amtsgericht Musterstadt",
                 "Registernummer: HRB 12345", "Ansprechpartner: Erika Muster",
                 "Tel. +49 30 1234567", "Fax +49 30 1234568", "USt-IdNr. DE999999999", "Steuernummer 12/345/67890", "Geschäftsführer: Erika Muster, Max Beispiel"):
        assert soll in text
    with SessionLocal() as s:
        inv = s.query(Invoice).filter(Invoice.company_slug == client.slug).one()
        xml = (config.DATA_DIR / inv.xml_path).read_bytes()
        assert service.verify_chain(s, config.get_company(client.slug)) == []
        inv.seller_register_number = "HRB 1"
        s.commit()
        assert service.verify_chain(s, config.get_company(client.slug))
    facturx.xml_check_xsd(xml)
    rep = validate_einvoice_xml(xml)
    assert not rep.errors and any(p.rule == "Schematron-EN16931" for p in rep.passed)
    assert ("<ram:PersonName>Erika Muster</ram:PersonName><ram:TelephoneUniversalCommunication>"
            "<ram:CompleteNumber>+49 30 1234567<") in xml.decode()
    assert "<ram:SpecifiedLegalOrganization><ram:ID>HRB 12345</ram:ID>" in xml.decode()


def test_ohne_angaben_wie_bisher(client):
    client.post("/neu", data={**POST, **RECHNUNG, "invoice_number": "G-2"})
    with SessionLocal() as s:
        inv = s.query(Invoice).filter(Invoice.company_slug == client.slug).one()
        assert inv.seller_legal == []
        assert set(service._invoice_payload(inv)["seller"]) == {"name", "tax_id", "iban"}
        assert "DefinedTradeContact" not in (config.DATA_DIR / inv.xml_path).read_text(encoding="utf-8")
        assert "SpecifiedLegalOrganization" not in (config.DATA_DIR / inv.xml_path).read_text(encoding="utf-8")


def test_neue_firma_mit_angaben(client):
    r = client.post("/firmen/neu", data={"display_name": "Neu GmbH", "seller_name": "Neu GmbH", **ANGABEN})
    assert r.status_code == 303
    c = config.get_company(r.cookies["active_company"])
    assert all(getattr(c, k) == v for k, v in ANGABEN.items())
    assert "seller_register_court" in client.get("/einrichtung").text


@pytest.mark.parametrize("firma, titel", [("A GmbH", "Geschäftsführer"), ("B UG (haftungsbeschränkt)", "Geschäftsführer"),
                                          ("AG Bau GmbH", "Geschäftsführer"), ("C AG", "Vorstand"), ("Bank eG", "Vorstand")])
def test_bezeichnung(firma, titel):
    assert Invoice(seller_name=firma).seller_managers_label == titel
