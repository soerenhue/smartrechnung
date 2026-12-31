"""Vergleich des sichtbaren PDFs mit dem XML der E-Rechnung."""

from datetime import date
from decimal import Decimal as D

import fitz
import pytest

from app import config
from app.branding import save_branding
from app.pdf_abgleich import _Text, vergleiche
from test_empfaenger import POST, RECHNUNG, client  # noqa: F401 - Fixture

GUT = """Empf GmbH, S 1, 10115 Berlin
Muster Direkt GmbH
Rechnung Nr. E-1 vom 30. Dezember 2026, Leistung am 30.12.2026
80,5 Stunden Beratung zu 100,00 EUR = 8.050,00 EUR
Netto 8.050,00 EUR, USt 19 % 1.529,50 EUR, Gesamt 9.579,50 EUR
Zahlbar bis 13.01.2027 auf DE89 3704 0044 0532 0130 00
USt-IdNr. DE999999999"""


def pdf(text):
    doc = fitz.open()
    doc.new_page().insert_text((50, 72), text)
    return doc.tobytes()


def hochladen(client, text, nummer="E-1"):
    r = client.post("/neu", data={**POST, **RECHNUNG, "invoice_number": nummer, "mode": "upload"},
                    files={"pdf_file": ("r.pdf", pdf(text), "application/pdf")})
    assert r.status_code == 303, r.text
    return r.headers["location"]


@pytest.mark.parametrize("vorlage", ["standard.html", "minimal.html"])
def test_eigene_rechnung_stimmt(client, vorlage):
    save_branding(config.get_company(client.slug), {"template": vorlage})
    zeile2 = {"desc_2": "Reise\nzweite Zeile", "qty_2": "3", "unit_2": "C62", "price_2": "12.3456", "tax_2": "7"}
    r = client.post("/neu", data={**POST, **RECHNUNG, **zeile2, "invoice_number": "A-1"})
    ort = r.headers["location"]
    a = vergleiche(client.get(ort + "/pdf").content, client.get(ort + "/xml").content)
    assert a.lesbar and a.abweichungen == []
    assert {"Rechnungsnummer", "IBAN", "Position 2", "Gesamt"} <= {z.name for z in a.zeilen}
    assert 'id="abgleich"' not in client.get(ort).text  # ohne Abweichung kein Hinweis


def test_hochgeladenes_pdf(client):
    ort = hochladen(client, GUT)
    assert 'id="abgleich"' not in client.get(ort).text

    falsch = GUT.replace("9.579,50", "9.597,50").replace("80,5 ", "85 ").replace("E-1", "E-12")
    seite = client.get(hochladen(client, falsch, "E-2")).text
    assert "Angaben aus der E-Rechnung" in seite and "Nicht im PDF: Menge 80,5" in seite
    assert "9.579,50 EUR" in seite

    leer = client.get(hochladen(client, "", "E-3")).text
    assert "Nicht prüfbar" in leer


def test_seiten_pruefen_und_eingang(client):
    ort = client.post("/neu", data={**POST, **RECHNUNG, "invoice_number": "V-1"}).headers["location"]
    pruefseite = [r.path for r in client.app.routes
                  if getattr(r, "endpoint", None) and r.path.startswith("/rechnung/{inv_id}/")
                  and "GET" in r.methods]
    seiten = [client.get(ort + p.removeprefix("/rechnung/{inv_id}")) for p in pruefseite]
    assert any("stimmen überein" in s.text for s in seiten if "html" in s.headers["content-type"])

    r = client.post("/eingang/neu", files={"file": ("x.pdf", client.get(ort + "/pdf").content)})
    assert "stimmen überein" in client.get(r.headers["location"]).text
    r = client.post("/eingang/neu", files={"file": ("x.xml", client.get(ort + "/xml").content)})
    assert 'id="abgleich"' not in client.get(r.headers["location"]).text


def test_ubl():
    ns = "urn:oasis:names:specification:ubl:schema:xsd:"
    xml = f"""<Invoice xmlns="{ns}Invoice-2" xmlns:cac="{ns}CommonAggregateComponents-2"
      xmlns:cbc="{ns}CommonBasicComponents-2"><cbc:ID>E-1</cbc:ID><cbc:IssueDate>2026-12-30</cbc:IssueDate>
      <cbc:DocumentCurrencyCode>EUR</cbc:DocumentCurrencyCode>
      <cac:LegalMonetaryTotal><cbc:TaxExclusiveAmount>8050</cbc:TaxExclusiveAmount>
      <cbc:TaxInclusiveAmount>9579.51</cbc:TaxInclusiveAmount></cac:LegalMonetaryTotal></Invoice>""".encode()
    a = vergleiche(pdf(GUT), xml)
    assert [z.name for z in a.zeilen] == ["Rechnungsnummer", "Rechnungsdatum", "Netto", "Gesamt"]
    assert [z.name for z in a.abweichungen] == ["Gesamt"]


def test_kein_xml():
    assert vergleiche(pdf(GUT), b"kaputt") is None
    assert vergleiche(pdf(GUT), b"<a/>") is None
    assert not vergleiche(b"kaputt", b'<Invoice xmlns="x"/>').lesbar


@pytest.mark.parametrize("text, wert, da", [
    ("8.050,00 €", "8050", True), ("8050,00", "8050", True), ("EUR 8,050.00", "8050", True),
    ("8 050,00", "8050", True), ("8\u202f050,00", "8050", True), ("8.050,-", "8050", True),
    ("18.050,00", "8050", False), ("8.050,001", "8050", False), ("8.050,00.", "8050", True),
    ("1.529,50", "8050", False), ("-20,00", "-20", True), ("8.050", "8050", False)])
def test_betrag(text, wert, da):
    assert _Text(text).betrag(D(wert)) is da


def test_datum_und_zeitraum():
    d = date(2026, 11, 1)
    for t in ("01.11.2026", "1.11.2026", "01.11.26", "2026-11-01", "1. November 2026", "1 Nov 2026", "Nov 1, 2026"):
        assert _Text(t).datum(d), t
    assert not _Text("11.11.2026 und 01.11.2025").datum(d)
    assert _Text("Leistungen im November 2026").zeitraum(d, date(2026, 11, 30))
    assert not _Text("Leistungen im November 2026").zeitraum(d, date(2026, 11, 15))


def test_rechnungsnummer_nicht_als_teil():
    assert _Text("Nr. RE-2612/22.").nummer("RE-2612/22")
    assert not _Text("Nr. RE-2612/221").nummer("RE-2612/22")


def test_faellig_am_rechnungstag():
    ns = "urn:oasis:names:specification:ubl:schema:xsd:"
    xml = (f'<Invoice xmlns="{ns}Invoice-2" xmlns:cbc="{ns}CommonBasicComponents-2">'
           "<cbc:IssueDate>2026-12-30</cbc:IssueDate><cbc:DueDate>2026-12-30</cbc:DueDate></Invoice>").encode()
    ohne = "Muster GmbH, Rechnung vom 30.12.2026, Leistung bis 30.12.2026"
    [z] = vergleiche(pdf(ohne), xml).abweichungen
    assert z.name == "Fällig am" and "Zahlungsziel" in z.fehlt
    assert vergleiche(pdf(ohne + ", sofort zahlbar"), xml).abweichungen == []


def test_bezeichnung_in_mehreren_spalten():
    t = _Text("Entgelte Telekommuni-\nkation\n19,00\n10,40\n§ 16 StBVV")
    assert t.fehlende_woerter("Entgelte Telekommunikation § 16 StBVV") == []
    assert t.fehlende_woerter("Entgelte Telekommunikation § 6 StBVV") == ["6"]
    assert t.fehlende_woerter("Entgelte Porto") == ["porto"]
    assert t.fehlende_woerter("") == []


def test_fehlende_bezeichnung_wird_genannt(client):
    seite = client.get(hochladen(client, GUT.replace("Beratung", "Schulung"), "E-1")).text
    assert "Bezeichnung („beratung“)" in seite
