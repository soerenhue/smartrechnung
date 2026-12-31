"""Erzeugt EN-16931-konformes ZUGFeRD-XML (Profil EN 16931 / "Comfort") und
bettet es per factur-x in das von WeasyPrint erzeugte PDF ein.

Das Ergebnis ist eine Hybrid-Datei: fuer Menschen ein normales PDF, fuer
Maschinen eine strukturierte E-Rechnung im Sinne des deutschen Umsatzsteuer-
gesetzes (§ 14 UStG) und der EU-Norm EN 16931.
"""

from __future__ import annotations

from decimal import Decimal
from io import BytesIO
from pathlib import Path
from xml.sax.saxutils import escape

from facturx import generate_from_binary

from .adresse import zusatzzeilen, zustellzeile
from .models import Invoice
from .steuer import steuergruppen


def _category(inv: Invoice, rate: Decimal) -> str:
    """Steuerkategorie nach EN 16931 / UNCL5305: S = Steuersatz über 0 %,
    Z = Nullsatz, E = steuerbefreit, AE = Reverse Charge."""
    if inv.tax_regime in ("small_business", "vat_exempt"):
        return "E"
    if inv.reverse_charge:
        return "AE"
    return "S" if Decimal(rate) > 0 else "Z"


def _exemption_reason(inv: Invoice, rate: Decimal) -> str:
    """Begründung (BT-120), Pflicht bei Befreiung und Reverse Charge."""
    kategorie = _category(inv, rate)
    if kategorie == "AE":
        text = "Reverse Charge - Steuerschuld geht auf den Leistungsempfänger über"
    elif kategorie == "E" and inv.tax_regime == "small_business":
        text = "Kleinunternehmerregelung nach § 19 UStG"
    elif kategorie == "E":
        text = "Umsatzsteuerbefreit"
    else:
        return ""
    return f"<ram:ExemptionReason>{text}</ram:ExemptionReason>"


def _tax_registrations(inv: Invoice) -> str:
    """USt-IdNr. (BT-31) und Steuernummer (BT-32), nur soweit vorhanden."""
    return "".join(
        f'<ram:SpecifiedTaxRegistration><ram:ID schemeID="{art}">{escape(nr)}</ram:ID></ram:SpecifiedTaxRegistration>'
        for art, nr in (("VA", inv.seller_tax_id), ("FC", inv.seller_tax_number)) if nr)


def _seller_id(inv: Invoice) -> str:
    """Kennung des Verkäufers (BT-29). Ohne USt-IdNr. verlangt BR-CO-26 eine andere."""
    if inv.seller_tax_id or not inv.seller_tax_number:
        return ""
    return f"<ram:ID>{escape(inv.seller_tax_number)}</ram:ID>"


def _seller_legal(inv: Invoice) -> str:
    """Rechtliche Angaben (BT-33) und Registernummer (BT-30) des Verkäufers."""
    xml = ""
    if inv.seller_legal:
        text = ", ".join(f"{k}: {v}" for k, v in inv.seller_legal)
        xml += f"<ram:Description>{escape(text)}</ram:Description>"
    if inv.seller_register_number:
        xml += ("<ram:SpecifiedLegalOrganization>"
                f"<ram:ID>{escape(inv.seller_register_number)}</ram:ID></ram:SpecifiedLegalOrganization>")
    return xml


def _seller_contact(inv: Invoice) -> str:
    """Ansprechpartner (BG-6) mit Name, Telefon und E-Mail. Für Telefax gibt es kein Feld."""
    if not (inv.seller_contact or inv.seller_phone):
        return ""
    xml = ""
    if inv.seller_contact:
        xml += f"<ram:PersonName>{escape(inv.seller_contact)}</ram:PersonName>"
    if inv.seller_phone:
        xml += ("<ram:TelephoneUniversalCommunication><ram:CompleteNumber>"
                f"{escape(inv.seller_phone)}</ram:CompleteNumber></ram:TelephoneUniversalCommunication>")
    if inv.seller_email:
        xml += ("<ram:EmailURIUniversalCommunication><ram:URIID>"
                f"{escape(inv.seller_email)}</ram:URIID></ram:EmailURIUniversalCommunication>")
    return f"<ram:DefinedTradeContact>{xml}</ram:DefinedTradeContact>"


def _payment_means(inv: Invoice) -> str:
    """Überweisung (BG-16). Ohne IBAN entfällt der Block, leer wäre er ungültig (BR-50)."""
    iban = (inv.seller_iban or "").replace(" ", "")
    if not iban:
        return ""
    bic = (f"<ram:PayeeSpecifiedCreditorFinancialInstitution><ram:BICID>{escape(inv.seller_bic)}</ram:BICID>"
           "</ram:PayeeSpecifiedCreditorFinancialInstitution>") if inv.seller_bic else ""
    return ("<ram:SpecifiedTradeSettlementPaymentMeans><ram:TypeCode>58</ram:TypeCode>"
            f"<ram:PayeePartyCreditorFinancialAccount><ram:IBANID>{escape(iban)}</ram:IBANID>"
            f"</ram:PayeePartyCreditorFinancialAccount>{bic}</ram:SpecifiedTradeSettlementPaymentMeans>")


def _delivery_date(inv: Invoice) -> str:
    """Leistungsdatum (BT-72), entfällt bei einem Leistungszeitraum."""
    if inv.delivery_end:
        return ""
    return ('<ram:ActualDeliverySupplyChainEvent><ram:OccurrenceDateTime>'
            f'<udt:DateTimeString format="102">{_date(inv.delivery_date)}</udt:DateTimeString>'
            '</ram:OccurrenceDateTime></ram:ActualDeliverySupplyChainEvent>')


def _billing_period(inv: Invoice) -> str:
    """Leistungszeitraum (BG-14 mit BT-73 und BT-74)."""
    if not inv.delivery_end:
        return ""
    return "<ram:BillingSpecifiedPeriod>" + "".join(
        f'<ram:{tag}><udt:DateTimeString format="102">{_date(tag_datum)}</udt:DateTimeString></ram:{tag}>'
        for tag, tag_datum in (("StartDateTime", inv.delivery_date), ("EndDateTime", inv.delivery_end))
    ) + "</ram:BillingSpecifiedPeriod>"


def _product(description: str) -> str:
    """Erste Zeile als Artikelname (BT-153), der Rest als Beschreibung (BT-154)."""
    name, _, rest = description.strip().partition("\n")
    xml = f"<ram:Name>{escape(name.strip())}</ram:Name>"
    if rest.strip():
        xml += f"<ram:Description>{escape(rest.strip())}</ram:Description>"
    return xml


def _buyer_lines(inv: Invoice) -> str:
    """Adresszeilen BT-50, BT-51 und BT-163. EN 16931 kennt nur drei, deshalb
    stehen ab der zweiten Zusatzzeile alle weiteren gemeinsam in der dritten."""
    zusatz = zusatzzeilen(inv.buyer_extra)
    zeilen = [zustellzeile(inv.buyer_street, inv.buyer_pobox), *zusatz[:1]]
    if zusatz[1:]:
        zeilen.append(", ".join(zusatz[1:]))
    return "".join(f"<ram:{tag}>{escape(z)}</ram:{tag}>"
                   for tag, z in zip(("LineOne", "LineTwo", "LineThree"), zeilen))


def _fmt(d: Decimal) -> str:
    return f"{Decimal(d):.2f}"


def _fmt4(d: Decimal) -> str:
    return f"{Decimal(d):.4f}"


def _date(d) -> str:
    return d.strftime("%Y%m%d")


def build_xml(inv: Invoice) -> bytes:
    """Baut eine CII-XML (Cross Industry Invoice, UN/CEFACT) im ZUGFeRD-Profil
    EN 16931. factur-x akzeptiert dieses XML und bettet es als 'factur-x.xml' ein."""

    items_xml = []
    for i, it in enumerate(inv.items, start=1):
        items_xml.append(f"""
  <ram:IncludedSupplyChainTradeLineItem>
    <ram:AssociatedDocumentLineDocument>
      <ram:LineID>{i}</ram:LineID>
    </ram:AssociatedDocumentLineDocument>
    <ram:SpecifiedTradeProduct>
      {_product(it.description)}
    </ram:SpecifiedTradeProduct>
    <ram:SpecifiedLineTradeAgreement>
      <ram:NetPriceProductTradePrice>
        <ram:ChargeAmount>{_fmt4(it.unit_price)}</ram:ChargeAmount>
      </ram:NetPriceProductTradePrice>
    </ram:SpecifiedLineTradeAgreement>
    <ram:SpecifiedLineTradeDelivery>
      <ram:BilledQuantity unitCode="{escape(it.unit)}">{_fmt4(it.quantity)}</ram:BilledQuantity>
    </ram:SpecifiedLineTradeDelivery>
    <ram:SpecifiedLineTradeSettlement>
      <ram:ApplicableTradeTax>
        <ram:TypeCode>VAT</ram:TypeCode>
        <ram:CategoryCode>{_category(inv, it.tax_rate)}</ram:CategoryCode>
        <ram:RateApplicablePercent>{_fmt(it.tax_rate)}</ram:RateApplicablePercent>
      </ram:ApplicableTradeTax>
      <ram:SpecifiedTradeSettlementLineMonetarySummation>
        <ram:LineTotalAmount>{_fmt(it.net_amount)}</ram:LineTotalAmount>
      </ram:SpecifiedTradeSettlementLineMonetarySummation>
    </ram:SpecifiedLineTradeSettlement>
  </ram:IncludedSupplyChainTradeLineItem>""")

    # Die Reihenfolge der Elemente gibt das Schema vor
    tax_xml = []
    for grp in steuergruppen(inv.items):
        tax_xml.append(f"""
      <ram:ApplicableTradeTax>
        <ram:CalculatedAmount>{_fmt(grp.tax)}</ram:CalculatedAmount>
        <ram:TypeCode>VAT</ram:TypeCode>
        {_exemption_reason(inv, grp.rate)}
        <ram:BasisAmount>{_fmt(grp.basis)}</ram:BasisAmount>
        <ram:CategoryCode>{_category(inv, grp.rate)}</ram:CategoryCode>
        <ram:RateApplicablePercent>{_fmt(grp.rate)}</ram:RateApplicablePercent>
      </ram:ApplicableTradeTax>""")

    # BT-10 BuyerReference ist nur bei XRechnung Pflicht (BR-DE-15), manche
    # Prüfprogramme verlangen sie aber auch bei ZUGFeRD.
    # Wenn der Nutzer keine Referenz eingetragen hat, verwenden wir die
    # Rechnungsnummer als Fallback - nie leer lassen.
    buyer_ref = inv.buyer_reference or inv.invoice_number
    cur = escape(inv.currency)

    xml = f"""<?xml version="1.0" encoding="UTF-8"?>
<rsm:CrossIndustryInvoice
  xmlns:rsm="urn:un:unece:uncefact:data:standard:CrossIndustryInvoice:100"
  xmlns:ram="urn:un:unece:uncefact:data:standard:ReusableAggregateBusinessInformationEntity:100"
  xmlns:udt="urn:un:unece:uncefact:data:standard:UnqualifiedDataType:100">
  <rsm:ExchangedDocumentContext>
    <ram:GuidelineSpecifiedDocumentContextParameter>
      <ram:ID>urn:cen.eu:en16931:2017</ram:ID>
    </ram:GuidelineSpecifiedDocumentContextParameter>
  </rsm:ExchangedDocumentContext>
  <rsm:ExchangedDocument>
    <ram:ID>{escape(inv.invoice_number)}</ram:ID>
    <ram:TypeCode>380</ram:TypeCode>
    <ram:IssueDateTime>
      <udt:DateTimeString format="102">{_date(inv.issue_date)}</udt:DateTimeString>
    </ram:IssueDateTime>
    {f'<ram:IncludedNote><ram:Content>{escape(inv.notes)}</ram:Content></ram:IncludedNote>' if inv.notes else ''}
  </rsm:ExchangedDocument>
  <rsm:SupplyChainTradeTransaction>
    {''.join(items_xml)}
    <ram:ApplicableHeaderTradeAgreement>
      <ram:BuyerReference>{escape(buyer_ref)}</ram:BuyerReference>
      <ram:SellerTradeParty>
        {_seller_id(inv)}
        <ram:Name>{escape(inv.seller_name)}</ram:Name>
        {_seller_legal(inv)}
        {_seller_contact(inv)}
        <ram:PostalTradeAddress>
          <ram:PostcodeCode>{escape(inv.seller_postcode)}</ram:PostcodeCode>
          <ram:LineOne>{escape(inv.seller_street)}</ram:LineOne>
          <ram:CityName>{escape(inv.seller_city)}</ram:CityName>
          <ram:CountryID>{escape(inv.seller_country)}</ram:CountryID>
        </ram:PostalTradeAddress>
        <ram:URIUniversalCommunication>
          <ram:URIID schemeID="EM">{escape(inv.seller_email)}</ram:URIID>
        </ram:URIUniversalCommunication>
        {_tax_registrations(inv)}
      </ram:SellerTradeParty>
      <ram:BuyerTradeParty>
        <ram:Name>{escape(inv.buyer_name)}</ram:Name>
        <ram:PostalTradeAddress>
          <ram:PostcodeCode>{escape(inv.buyer_postcode)}</ram:PostcodeCode>
          {_buyer_lines(inv)}
          <ram:CityName>{escape(inv.buyer_city)}</ram:CityName>
          <ram:CountryID>{escape(inv.buyer_country)}</ram:CountryID>
        </ram:PostalTradeAddress>
        {f'<ram:SpecifiedTaxRegistration><ram:ID schemeID="VA">{escape(inv.buyer_tax_id)}</ram:ID></ram:SpecifiedTaxRegistration>' if inv.buyer_tax_id else ''}
      </ram:BuyerTradeParty>
    </ram:ApplicableHeaderTradeAgreement>
    <ram:ApplicableHeaderTradeDelivery>{_delivery_date(inv)}</ram:ApplicableHeaderTradeDelivery>
    <ram:ApplicableHeaderTradeSettlement>
      <ram:InvoiceCurrencyCode>{escape(inv.currency)}</ram:InvoiceCurrencyCode>
      {_payment_means(inv)}
      {''.join(tax_xml)}
      {_billing_period(inv)}
      <ram:SpecifiedTradePaymentTerms>
        <ram:Description>{escape(inv.payment_terms)}</ram:Description>
        <ram:DueDateDateTime>
          <udt:DateTimeString format="102">{_date(inv.due_date)}</udt:DateTimeString>
        </ram:DueDateDateTime>
      </ram:SpecifiedTradePaymentTerms>
      <ram:SpecifiedTradeSettlementHeaderMonetarySummation>
        <ram:LineTotalAmount>{_fmt(inv.net_total)}</ram:LineTotalAmount>
        <ram:TaxBasisTotalAmount>{_fmt(inv.net_total)}</ram:TaxBasisTotalAmount>
        <ram:TaxTotalAmount currencyID="{cur}">{_fmt(inv.tax_total)}</ram:TaxTotalAmount>
        <ram:GrandTotalAmount>{_fmt(inv.gross_total)}</ram:GrandTotalAmount>
        <ram:DuePayableAmount>{_fmt(inv.gross_total)}</ram:DuePayableAmount>
      </ram:SpecifiedTradeSettlementHeaderMonetarySummation>
    </ram:ApplicableHeaderTradeSettlement>
  </rsm:SupplyChainTradeTransaction>
</rsm:CrossIndustryInvoice>
"""
    return xml.encode("utf-8")


def embed_xml_in_pdf(pdf_bytes: bytes, xml_bytes: bytes, out_path: Path) -> None:
    """Bettet das ZUGFeRD-XML als 'factur-x.xml' in das PDF ein und schreibt
    das Ergebnis als PDF/A-3 nach out_path.

    factur-x 3.x hat die API geaendert - viele Keyword-Argumente wurden
    entfernt oder umbenannt. Wir nutzen nur die Minimal-Signatur und
    verlassen uns auf die Defaults (attachment_filename ist hardcoded
    auf 'factur-x.xml', flavor/level werden autodetected)."""
    try:
        # Neue API: nur pdf_bytes + xml_bytes, alles andere Defaults
        output_bytes = generate_from_binary(pdf_bytes, xml_bytes)
    except TypeError:
        # Falls doch aeltere API aktiv ist, mit check_xsd=False zur Sicherheit
        output_bytes = generate_from_binary(pdf_bytes, xml_bytes, check_xsd=False)
    out_path.write_bytes(output_bytes)
