"""FastAPI-App - Multi-Firma-Desktop-Variante."""

from __future__ import annotations

import errno
import os
import sys
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Optional
from urllib.parse import quote

from fastapi import Depends, FastAPI, Form, HTTPException, Request, Response, status
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse
from fastapi.templating import Jinja2Templates
from sqlalchemy.orm import Session
from starlette.exceptions import HTTPException as StarletteHTTPException

from . import validator as preflight
from .adresse import adressfehler, postfach_nummer, zusatzzeilen
from .branding import load_branding, save_branding, list_templates
from .config import (
    COMPANIES_DIR, Company, create_company, delete_company,
    get_company, list_companies, settings as _cfg,
)
from .pdf_analyzer import analyze_pdf, save_logo
from .db import Base, engine, get_db
from . import einvoice_reader
from . import einvoice_validator
from . import gobd_export
from . import datenort, umzug
from . import pdf_abgleich
from .lastschrift import lastschrift
from . import mailer
from .models import Article, Customer, IncomingInvoice, Invoice
from .schemas import InvoiceIn, InvoiceItemIn
from .sicherheit import LokalerSchutz, freier_stamm, sicherer_dateiname
from .bank import bank_zu, iban_fehler, normalisiert
from .nummern import format_fehler, formatiere, ordner, ordner_fehler
from .zahlen import zahl
from .service import (
    InvoiceNumberTakenError, SellerNotConfiguredError,
    create_invoice, create_invoice_from_pdf, verify_chain,
)


Base.metadata.create_all(bind=engine)

# Legacy-Schema-Migration: fehlende Spalten nachtragen (einmaliger Upgrade-Pfad)
with engine.begin() as conn:
    cols = {r[1] for r in conn.exec_driver_sql("PRAGMA table_info(invoices)").fetchall()}
    if "company_slug" not in cols:
        conn.exec_driver_sql("ALTER TABLE invoices ADD COLUMN company_slug VARCHAR(128) DEFAULT ''")
    if "tax_regime" not in cols:
        conn.exec_driver_sql("ALTER TABLE invoices ADD COLUMN tax_regime VARCHAR(32) DEFAULT 'regular'")
    if "reverse_charge" not in cols:
        conn.exec_driver_sql("ALTER TABLE invoices ADD COLUMN reverse_charge BOOLEAN DEFAULT 0")
    if "qr_code_filename" not in cols:
        conn.exec_driver_sql("ALTER TABLE invoices ADD COLUMN qr_code_filename VARCHAR(256) DEFAULT ''")

    if "buyer_extra" not in cols:
        conn.exec_driver_sql("ALTER TABLE invoices ADD COLUMN buyer_extra TEXT NOT NULL DEFAULT ''")
    if "buyer_pobox" not in cols:
        conn.exec_driver_sql("ALTER TABLE invoices ADD COLUMN buyer_pobox VARCHAR(64) NOT NULL DEFAULT ''")

    for spalte in ("seller_contact", "seller_phone", "seller_fax", "seller_managers", "seller_seat", "seller_register_court", "seller_register_number"):
        if spalte not in cols:
            conn.exec_driver_sql(f"ALTER TABLE invoices ADD COLUMN {spalte} TEXT NOT NULL DEFAULT ''")

    if "delivery_end" not in cols:
        conn.exec_driver_sql("ALTER TABLE invoices ADD COLUMN delivery_end DATE")

    cols = {r[1] for r in conn.exec_driver_sql("PRAGMA table_info(customers)").fetchall()}
    if "extra" not in cols:
        conn.exec_driver_sql("ALTER TABLE customers ADD COLUMN extra TEXT NOT NULL DEFAULT ''")
    if "pobox" not in cols:
        conn.exec_driver_sql("ALTER TABLE customers ADD COLUMN pobox VARCHAR(64) NOT NULL DEFAULT ''")
    if "is_default" not in cols:
        conn.exec_driver_sql("ALTER TABLE customers ADD COLUMN is_default BOOLEAN NOT NULL DEFAULT 0")

    # Kunden-Tabelle wird durch Base.metadata.create_all automatisch angelegt,
    # falls sie noch nicht existiert (Upgrade-Pfad für bestehende DBs).


app = FastAPI(title="E-Rechnung", docs_url=None, redoc_url=None, openapi_url=None)
app.add_middleware(umzug.Umzugssperre)
app.add_middleware(LokalerSchutz)  # zuletzt = außen, prüft jede Anfrage zuerst
templates = Jinja2Templates(directory=str(Path(__file__).parent / "templates"))
templates.env.filters["zahl"] = zahl
# Mengeneinheiten nach UN/ECE Rec 20
EINHEITEN = {"C62": "Stück", "HUR": "Stunde", "DAY": "Tag", "MTR": "Meter",
             "KGM": "kg", "LTR": "Liter", "XPP": "Pauschal"}
templates.env.globals["EINHEITEN"] = EINHEITEN

LOGO_ENDUNGEN = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".svg"}


# Nur Bilder aus dem Branding-Ordner bereitstellen. Der übrige Firmenordner
# enthält Zugangsdaten und Rechnungen und darf nicht abrufbar sein.
@app.get("/data/{slug}/branding/{filename}")
def branding_file(slug: str, filename: str):
    c = get_company(slug)
    if not c or filename != Path(filename).name or "\\" in filename:
        raise HTTPException(404)
    full = c.assets_dir / filename
    if full.suffix.lower() not in LOGO_ENDUNGEN or not full.is_file():
        raise HTTPException(404)
    return FileResponse(full, headers={"Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'"})


# --- Aktive Firma (Cookie) ----------------------------------------------
ACTIVE_COOKIE = "active_company"


def active_company(request: Request) -> Optional[Company]:
    slug = request.cookies.get(ACTIVE_COOKIE)
    if slug:
        c = get_company(slug)
        if c:
            return c
    cs = list_companies()
    return cs[0] if cs else None


def _render(request: Request, template: str, ctx: dict, status_code: int = 200):
    ctx.setdefault("request", request)
    ctx.setdefault("active", active_company(request))
    ctx.setdefault("companies", list_companies())
    ctx.setdefault("branding", load_branding(ctx["active"]) if ctx["active"] else {})
    return templates.TemplateResponse(request, template, ctx, status_code=status_code)


# --- Fehlerseiten -------------------------------------------------------
def _err_page(request: Request, title: str, message: str, code: int = 400):
    return _render(request, "error.html",
                   {"title": title, "message": message}, status_code=code)


@app.exception_handler(StarletteHTTPException)
async def http_err(request: Request, exc: StarletteHTTPException):
    if exc.status_code == 404:
        return _err_page(request, "Seite nicht gefunden",
                         "Die aufgerufene Rechnung oder Seite existiert nicht.", 404)
    return _err_page(request, "Ups, da ging etwas schief",
                     str(exc.detail or "Unbekannter Fehler."), exc.status_code or 400)


@app.exception_handler(RequestValidationError)
async def validation_err(request: Request, exc: RequestValidationError):
    first = exc.errors()[0] if exc.errors() else {}
    loc = " - ".join(str(x) for x in first.get("loc", []))
    msg = first.get("msg", "Eingabe ungültig.")
    return _err_page(request, "Eingabe nicht vollständig",
                     f"Bitte prüfe das Feld: {loc}. ({msg})", 400)


def _protokolliere(art: str) -> None:
    """Schreibt den aktuellen Fehler vollständig in die startup.log."""
    try:
        import traceback as _tb
        from .config import DATA_DIR
        import time as _time
        with open(DATA_DIR / "startup.log", "a", encoding="utf-8") as f:
            f.write(f"[{_time.strftime('%Y-%m-%d %H:%M:%S')}] [{art}]\n")
            f.write(_tb.format_exc())
            f.write("\n")
    except Exception:
        pass


@app.exception_handler(Exception)
async def unexpected_err(request: Request, exc: Exception):
    _protokolliere("HTTP-FEHLER")
    short = str(exc)[:500] or type(exc).__name__
    return _err_page(
        request, "Technischer Fehler",
        f"Etwas ist unerwartet schiefgelaufen: {type(exc).__name__}: {short}\n\n"
        "Details stehen in der Datei startup.log im Datenordner. "
        "Deine bisherigen Rechnungen sind sicher gespeichert.",
        500,
    )


# --- Startseite / Weiche --------------------------------------------------
@app.get("/ueber")
def about_page(request: Request):
    return _render(request, "about.html", {"version": "1.0.12"})


@app.get("/einrichtung")
def wizard_page(request: Request):
    """Onboarding-Wizard für die erste Firma (einfacher als /firmen/neu)."""
    return _render(request, "wizard.html", {})


@app.get("/einstellungen")
def settings_dashboard(request: Request, db: Session = Depends(get_db)):
    """Zentrales Einstellungs-Dashboard mit Kacheln zu allen Bereichen."""
    companies = list_companies()
    if not companies:
        return RedirectResponse("/einrichtung", status_code=303)
    c = active_company(request) or companies[0]
    customer_count = db.query(Customer).filter(Customer.company_slug == c.slug).count() if c else 0
    return _render(request, "settings_dashboard.html",
                   {"customer_count": customer_count, "datenordner": _cfg.data_dir,
                    "article_count": len(_articles(db, c))})


@app.get("/")
def index(request: Request, db: Session = Depends(get_db)):
    companies = list_companies()
    if not companies:
        return RedirectResponse("/einrichtung", status_code=303)
    c = active_company(request) or companies[0]
    if not c.is_configured():
        return RedirectResponse(f"/firmen/{c.slug}", status_code=303)

    invoices = (
        db.query(Invoice)
        .filter(Invoice.company_slug == c.slug)
        .order_by(Invoice.issue_date.desc(), Invoice.id.desc())
        .all()
    )
    chain_issues = verify_chain(db, c)
    return _render(request, "invoice_list.html",
                   {"invoices": invoices, "chain_issues": chain_issues})


# --- Datenordner -----------------------------------------------------------
def _app_fenster():
    """Fenster der Desktop-App oder None, wenn die Seite im Browser läuft."""
    webview = sys.modules.get("webview")
    return webview.windows[0] if webview and webview.windows else None


def _datenordner_seite(request: Request, ziel: str = "", fehler: str = ""):
    jetzt = Path(_cfg.data_dir)
    return _render(request, "data_folder.html",
                   {"jetzt": jetzt, "groesse": umzug.groesse(jetzt), "fest": bool(datenort.vorgabe()),
                    "auswahl": _app_fenster() is not None, "ziel": ziel, "fehler": fehler},
                   status_code=400 if fehler else 200)


@app.get("/datenordner")
def data_folder(request: Request):
    return _datenordner_seite(request)


# POST, obwohl nichts geändert wird: So weist LokalerSchutz fremde Webseiten ab
@app.post("/datenordner/pruefung")
def data_folder_check(ziel: str = Form("")):
    neu, fehler = umzug.pruefe(ziel, Path(_cfg.data_dir))
    if fehler:
        return {"ok": False, "fehler": fehler}
    dienst = umzug.cloud(neu)
    return {"ok": True, "ziel": str(neu), "hinweis": dienst and (
        f"Der Ordner liegt in {dienst}. Wird die Datenbank während der Arbeit abgeglichen oder "
        "auf zwei Rechnern geöffnet, kann sie beschädigt werden.")}


@app.post("/datenordner/auswaehlen")
def data_folder_choose():
    fenster = _app_fenster()
    wahl = fenster and fenster.create_file_dialog(sys.modules["webview"].FOLDER_DIALOG)
    if not wahl:
        return {"ordner": ""}
    p = Path(wahl if isinstance(wahl, str) else wahl[0])
    return {"ordner": str(p if p.name == "SmartRechnung" else p / "SmartRechnung")}


@app.post("/datenordner")
def data_folder_move(request: Request, ziel: str = Form(""), trotzdem: str = Form("")):
    if datenort.vorgabe():
        return _datenordner_seite(request, ziel, "Der Ordner ist fest vorgegeben.")
    quelle = Path(_cfg.data_dir)
    neu, fehler = umzug.pruefe(ziel, quelle)
    if not fehler and umzug.cloud(neu) and not trotzdem:
        fehler = (f"Der Ordner liegt in {umzug.cloud(neu)}. Bitte bestätige, dass du ihn "
                  "trotzdem verwenden möchtest.")
    if fehler:
        return _datenordner_seite(request, ziel, fehler)
    try:
        umzug.Umzugssperre.umziehen(quelle, neu)
    except umzug.UmzugFehler as e:
        return _datenordner_seite(request, ziel, str(e))
    except Exception:
        _protokolliere("UMZUG")
        return _datenordner_seite(request, ziel, "Der Umzug ist gescheitert, es gilt weiter der bisherige Ordner. "
                                  "Details stehen in der Datei startup.log im Datenordner.")
    return RedirectResponse("/datenordner", status_code=303)


@app.post("/datenordner/beenden")
def data_folder_quit():
    if umzug.Umzugssperre.zustand == "fertig" and (fenster := _app_fenster()):
        fenster.destroy()
    return HTMLResponse("<p>Du kannst dieses Fenster jetzt schließen und SmartRechnung neu starten.</p>")


# --- Firmen-Umschalter ---------------------------------------------------
@app.post("/firma/wechseln")
async def switch_company(request: Request):
    form = await request.form()
    slug = form.get("slug", "")
    resp = RedirectResponse("/", status_code=303)
    if c := get_company(slug):
        resp.set_cookie(ACTIVE_COOKIE, c.slug, max_age=60 * 60 * 24 * 365, httponly=True)
    return resp


# --- Firmen-Verwaltung ---------------------------------------------------
@app.get("/firmen")
def companies_page(request: Request):
    return _render(request, "companies.html", {})


def _nummernformat_fehler(form) -> str:
    return format_fehler((form.get("number_format") or "").strip() or "{year}-{nn:03d}")


@app.get("/iban-pruefung")
def check_iban(iban: str = ""):
    """Prüfung bei der Eingabe, mit BIC und Bankname zum Ausfüllen."""
    fehler = iban_fehler(iban)
    bank = None if fehler else bank_zu(iban)
    hinweis = ""
    if not fehler and normalisiert(iban).startswith("DE") and not bank:
        hinweis = "Prüfsumme richtig, aber die Bankleitzahl ist nicht bekannt. Bitte prüfen, BIC und Bank selbst eintragen."
    return {"fehler": fehler, "hinweis": hinweis,
            "bic": bank.bic if bank else "", "bank": bank.name if bank else ""}


@app.get("/rechnungsnummer-vorschau")
def number_preview(format: str = "", next: str = "1"):
    """Beispiel für die Formulare: die nächsten beiden Rechnungsnummern."""
    n = max(1, int(next)) if next.isascii() and next.isdigit() and len(next) < 10 else 1
    fmt = format.strip() or "{year}-{nn:03d}"
    if fehler := format_fehler(fmt):
        return {"ok": False, "fehler": fehler}
    return {"ok": True, "beispiele": [formatiere(fmt, n), formatiere(fmt, n + 1)]}


@app.get("/speicherort-vorschau")
def folder_preview(pfad: str = ""):
    """Speicherort mit eingesetztem Datum. Legt nichts an."""
    pfad = pfad.strip()
    if not pfad:
        return {"ok": True, "ordner": ""}
    if fehler := ordner_fehler(pfad):
        return {"ok": False, "fehler": fehler}
    return {"ok": True, "ordner": str(ordner(pfad))}


@app.get("/firmen/neu")
def company_new_form(request: Request):
    return _render(
        request, "company_form.html",
        {"form_action": "/firmen/neu", "company": None,
         "is_first": request.query_params.get("first") == "1"},
    )


@app.post("/firmen/neu")
async def company_new_save(request: Request):
    form = await request.form()
    data = {k: form.get(k) for k in form}
    data["next_number"] = form.get("next_number") or 1
    data["seller_iban"] = normalisiert(form.get("seller_iban"))
    fehler = _nummernformat_fehler(form)
    if fehler:
        return _err_page(request, "Format der Rechnungsnummer ungültig", fehler, 400)
    if iban_fehler(form.get("seller_iban")):
        return _err_page(request, "IBAN ungültig", iban_fehler(form.get("seller_iban")), 400)
    try:
        c = create_company(data)
    except ValueError as e:
        return _err_page(request, "Firma konnte nicht angelegt werden", str(e), 400)
    resp = RedirectResponse("/", status_code=303)
    resp.set_cookie(ACTIVE_COOKIE, c.slug, max_age=60 * 60 * 24 * 365, httponly=True)
    return resp


@app.get("/firmen/{slug}")
def company_edit_form(slug: str, request: Request):
    c = get_company(slug)
    if not c:
        raise HTTPException(404)
    return _render(
        request, "company_form.html",
        {"form_action": f"/firmen/{slug}", "company": c, "is_first": False,
         "template_list": list_templates(c),
         "branding_for_form": load_branding(c)},
    )


@app.post("/firmen/{slug}")
async def company_edit_save(slug: str, request: Request):
    c = get_company(slug)
    if not c:
        raise HTTPException(404)
    form = await request.form()
    fehler = _nummernformat_fehler(form)
    if fehler:
        return _err_page(request, "Format der Rechnungsnummer ungültig", fehler, 400)
    if iban_fehler(form.get("seller_iban")):
        return _err_page(request, "IBAN ungültig", iban_fehler(form.get("seller_iban")), 400)
    save_folder = (form.get("save_folder") or "").strip()
    if save_folder and (fehler := ordner_fehler(save_folder)):
        return _err_page(request, "Speicherort ungültig", fehler, 400)
    c.update({
        "display_name": form.get("display_name"),
        "seller_name": form.get("seller_name"),
        "seller_street": form.get("seller_street"),
        "seller_postcode": form.get("seller_postcode"),
        "seller_city": form.get("seller_city"),
        "seller_country": form.get("seller_country") or "DE",
        "seller_tax_id": form.get("seller_tax_id"),
        "seller_tax_number": form.get("seller_tax_number"),
        "seller_email": form.get("seller_email"),
        "seller_iban": normalisiert(form.get("seller_iban")),
        "seller_bic": form.get("seller_bic"),
        "seller_bank": form.get("seller_bank"),
        "seller_contact": (form.get("seller_contact") or "").strip(),
        "seller_phone": (form.get("seller_phone") or "").strip(),
        "seller_fax": (form.get("seller_fax") or "").strip(),
        "seller_managers": (form.get("seller_managers") or "").strip(),
        "seller_seat": (form.get("seller_seat") or "").strip(),
        "seller_register_court": (form.get("seller_register_court") or "").strip(),
        "seller_register_number": (form.get("seller_register_number") or "").strip(),
        "number_format": form.get("number_format") or "{year}-{nn:03d}",
        "next_number": form.get("next_number") or 1,
        "tax_regime": form.get("tax_regime") or "regular",
        "reverse_charge_default": bool(form.get("reverse_charge_default")),
        "qr_code_enabled": bool(form.get("qr_code_enabled")),
        "smtp_host": form.get("smtp_host") or "",
        "smtp_port": form.get("smtp_port") or 587,
        "smtp_user": form.get("smtp_user") or "",
        # Leeres Feld heißt "unverändert": Das Formular zeigt das Passwort nicht an.
        "smtp_pass": form.get("smtp_pass") or (c.smtp_pass if form.get("smtp_host") else ""),
        "smtp_use_tls": bool(form.get("smtp_use_tls")),
        "smtp_from_name": form.get("smtp_from_name") or "",
        "email_subject_tpl": form.get("email_subject_tpl") or "",
        "email_body_tpl": form.get("email_body_tpl") or "",
        "save_folder": save_folder,
    })

    # Branding speichern
    save_branding(c, {
        "template": form.get("template") or "standard.html",
        "primary_color": form.get("primary_color") or "#1e3a8a",
        "accent_color": form.get("accent_color") or "#3b82f6",
        "text_color": form.get("text_color") or "#111827",
        "muted_color": form.get("muted_color") or "#6b7280",
        "font_family": form.get("font_family") or "DejaVu Sans, sans-serif",
        "footer_line_1": form.get("footer_line_1") or "",
        "footer_line_2": form.get("footer_line_2") or "",
        "footer_line_3": form.get("footer_line_3") or "",
    })

    logo = form.get("logo")
    if hasattr(logo, "filename") and logo.filename:
        safe = sicherer_dateiname(logo.filename)
        if Path(safe).suffix.lower() not in LOGO_ENDUNGEN:
            return _err_page(request, "Logo nicht lesbar",
                             "Bitte ein Bild als PNG, JPG, GIF, WebP oder SVG wählen.", 400)
        (c.assets_dir / safe).write_bytes(await logo.read())
        current = load_branding(c)
        current["logo_filename"] = safe
        save_branding(c, current)

    return RedirectResponse(f"/firmen/{c.slug}", status_code=303)


@app.get("/firmen/{slug}/vorlage-aus-pdf")
def template_wizard(slug: str, request: Request):
    c = get_company(slug)
    if not c:
        raise HTTPException(404)
    return _render(request, "template_wizard.html",
                   {"company": c, "layout": None, "saved": False})


@app.post("/firmen/{slug}/vorlage-aus-pdf")
async def template_wizard_save(slug: str, request: Request):
    c = get_company(slug)
    if not c:
        raise HTTPException(404)
    form = await request.form()
    upload = form.get("pdf_file")
    if not hasattr(upload, "filename") or not upload.filename:
        return _err_page(request, "Keine PDF-Datei gewaehlt",
                         "Bitte lade eine PDF-Rechnung hoch, aus der die Vorlage gebaut werden soll.", 400)
    pdf_bytes = await upload.read()
    if not pdf_bytes.startswith(b"%PDF"):
        return _err_page(request, "Keine gültige PDF",
                         "Die Datei konnte nicht als PDF gelesen werden.", 400)

    try:
        layout = analyze_pdf(pdf_bytes)
    except Exception as e:
        return _err_page(request, "PDF-Analyse fehlgeschlagen",
                         f"Konnte das Layout nicht ermitteln: {e}", 400)

    # Nur Logo, Farben und Schrift übernehmen, nie die PDF selbst: Sonst
    # stünden Positionen und Summen der alten Rechnung auf den neuen.
    logo_filename = save_logo(layout, c.assets_dir, name_stem="logo-imported")

    br = load_branding(c)
    br["template"] = "standard.html"
    br["primary_color"] = layout.primary_color
    br["accent_color"] = layout.accent_color
    br["text_color"] = layout.text_color
    br["font_family"] = f'"{layout.font_family}", DejaVu Sans, sans-serif'
    if logo_filename:
        br["logo_filename"] = logo_filename
    save_branding(c, br)

    return _render(request, "template_wizard.html",
                   {"company": c, "layout": layout, "saved": True})


@app.post("/firmen/{slug}/löschen")
def company_delete(slug: str, request: Request):
    delete_company(slug)
    resp = RedirectResponse("/firmen", status_code=303)
    if request.cookies.get(ACTIVE_COOKIE) == slug:
        resp.delete_cookie(ACTIVE_COOKIE)
    return resp


# --- Rechnung anlegen ----------------------------------------------------
def _suggest_next_number(db: Session, c: Company) -> str:
    return c.format_next_number()


@app.get("/neu")
def new_invoice_form(request: Request, db: Session = Depends(get_db)):
    c = active_company(request)
    if not c:
        return RedirectResponse("/firmen/neu?first=1", status_code=303)
    if not c.is_configured():
        return RedirectResponse(f"/firmen/{c.slug}", status_code=303)
    # Gespeicherte Kunden für das Dropdown, sortiert nach letzter Nutzung
    customers = (
        db.query(Customer)
        .filter(Customer.company_slug == c.slug)
        .order_by(Customer.use_count.desc(), Customer.last_used_at.desc().nullslast())
        .all()
    )
    return _render(
        request, "invoice_form.html",
        {"suggested_number": _suggest_next_number(db, c),
         "customers": customers,
         "articles": [{"id": a.id, "name": a.name, "description": a.description,
                       "unit": a.unit, "unit_price": float(a.unit_price),
                       "tax_rate": int(a.tax_rate)} for a in _articles(db, c)]},
    )


def _parse_items(form) -> list[InvoiceItemIn]:
    # Die Nummern haben Lücken, wenn im Formular eine Zeile entfernt wurde.
    nummern = sorted(int(k[5:]) for k in form if k.startswith("desc_") and k[5:].isdigit())
    items = []
    for i in nummern:
        desc = "\n".join((form.get(f"desc_{i}") or "").strip().splitlines())
        if desc:
            items.append(InvoiceItemIn(
                description=desc,
                quantity=form.get(f"qty_{i}") or "0",
                unit=form.get(f"unit_{i}") or "C62",
                unit_price=form.get(f"price_{i}") or "0",
                tax_rate=form.get(f"tax_{i}") or "19",
            ))
    return items


def _parse_buyer(form) -> dict:
    """Empfängerfelder aus Rechnungs- und Kundenformular. Die Schlüssel
    heißen wie die Spalten in Customer."""
    d = {k: (form.get(f"buyer_{k}") or "").strip()
         for k in ("name", "street", "postcode", "city", "country", "tax_id", "email", "reference")}
    d["country"] = d["country"].upper() or "DE"
    d["extra"] = "\n".join(zusatzzeilen(form.get("buyer_extra") or ""))
    d["pobox"] = postfach_nummer(form.get("buyer_pobox") or "")
    return d


def _set_default_customer(db: Session, cust: Customer) -> None:
    """Höchstens ein Standard-Empfänger pro Firma."""
    db.query(Customer).filter(Customer.company_slug == cust.company_slug).update({"is_default": False})
    cust.is_default = True


def _remember_customer(db: Session, c: Company, buyer: dict, cust_id: str, make_default: bool) -> None:
    """Empfänger einer Rechnung speichern. Ein im Formular ausgewählter Kunde
    wird aktualisiert, solange der Name gleich bleibt."""
    own = db.query(Customer).filter(Customer.company_slug == c.slug, Customer.name == buyer["name"])
    cust = own.filter(Customer.id == int(cust_id)).first() if cust_id.isdigit() else None
    if cust is None:
        cust = own.filter(*[getattr(Customer, k) == buyer[k]
                            for k in ("extra", "street", "pobox", "postcode", "city")]).first()
    if cust is None:
        cust = Customer(company_slug=c.slug, use_count=0)
        db.add(cust)
    for k, v in buyer.items():
        setattr(cust, k, v)
    cust.display_name = buyer["name"]
    cust.use_count += 1
    cust.last_used_at = datetime.utcnow()
    if make_default:
        _set_default_customer(db, cust)
    db.commit()


def _parse_invoice_in(form) -> InvoiceIn:
    zeitraum = form.get("delivery_kind") == "period"
    if zeitraum and not (form.get("delivery_date") and form.get("delivery_end")):
        raise ValueError("Bitte Beginn und Ende des Leistungszeitraums eintragen.")
    return InvoiceIn(
        invoice_number=form["invoice_number"],
        issue_date=form["issue_date"],
        delivery_date=form.get("delivery_date") or form["issue_date"],
        delivery_end=form["delivery_end"] if zeitraum else None,
        due_date=form["due_date"],
        **{f"buyer_{k}": v for k, v in _parse_buyer(form).items()},
        items=_parse_items(form),
        notes=form.get("notes") or "",
        payment_terms=form.get("payment_terms") or "Zahlbar innerhalb von 14 Tagen ohne Abzug.",
        reverse_charge=bool(form.get("reverse_charge")),
    )


@app.post("/neu")
async def new_invoice_submit(request: Request, db: Session = Depends(get_db)):
    c = active_company(request)
    if not c:
        raise HTTPException(400, "Keine Firma ausgewaehlt.")

    form = await request.form()
    mode = form.get("mode", "generate")

    items = _parse_items(form)
    if not items:
        return _err_page(request, "Rechnung unvollständig",
                         "Bitte mindestens eine Rechnungsposition eintragen.", 400)

    try:
        data = _parse_invoice_in(form)
    except Exception as e:
        return _err_page(request, "Eingabe ungültig", str(e), 400)

    # Pflicht-Check VOR dem Erzeugen
    issues = preflight.check_company(c) + preflight.check_invoice(data, c)
    if issues:
        return _render(request, "error.html", {
            "title": "Diese Rechnung waere nicht rechtskonform",
            "message": "Bitte korrigiere die folgenden Punkte:",
            "issues": issues,
        }, status_code=400)

    # Pflichthinweis automatisch in notes ergänzen (falls nicht schon enthalten)
    notice = preflight.mandatory_notice(c, data.reverse_charge)
    if notice and notice not in data.notes:
        data.notes = (data.notes + ("\n\n" if data.notes else "") + notice).strip()

    try:
        if mode == "upload":
            upload = form.get("pdf_file")
            if not hasattr(upload, "filename") or not upload.filename:
                return _err_page(request, "PDF fehlt", "Bitte eine PDF-Datei auswählen.", 400)
            pdf_bytes = await upload.read()
            inv = create_invoice_from_pdf(db, data, c, pdf_bytes)
        else:
            inv = create_invoice(db, data, c)

        if form.get("save_customer") or form.get("default_customer"):
            _remember_customer(db, c, _parse_buyer(form), form.get("customer_id") or "",
                               bool(form.get("default_customer")))

    except InvoiceNumberTakenError as e:
        return _err_page(request, "Rechnungsnummer bereits vergeben", str(e), 409)
    except SellerNotConfiguredError as e:
        return _err_page(request, "Firma nicht vollständig eingerichtet", str(e), 400)
    except ValueError as e:
        return _err_page(request, "Ungültige Eingabe", str(e), 400)

    return RedirectResponse(f"/rechnung/{inv.id}", status_code=303)


# --- Artikel und Leistungen ----------------------------------------------
def _articles(db: Session, c: Company) -> list[Article]:
    return (db.query(Article).filter(Article.company_slug == c.slug)
            .order_by(Article.name.asc()).all())


def _own_article(art_id: int, c: Optional[Company], db: Session) -> Article:
    art = db.get(Article, art_id)
    if not art or not c or art.company_slug != c.slug:
        raise HTTPException(404)
    return art


@app.get("/artikel")
def article_list(request: Request, db: Session = Depends(get_db)):
    c = active_company(request)
    if not c:
        return RedirectResponse("/", status_code=303)
    return _render(request, "article_list.html", {"article_list": _articles(db, c)})


@app.get("/artikel/neu")
def article_new_form(request: Request):
    if not active_company(request):
        return RedirectResponse("/", status_code=303)
    return _render(request, "article_form.html", {"art": None, "form_action": "/artikel/neu"})


@app.get("/artikel/{art_id}/bearbeiten")
def article_edit_form(art_id: int, request: Request, db: Session = Depends(get_db)):
    art = _own_article(art_id, active_company(request), db)
    return _render(request, "article_form.html",
                   {"art": art, "form_action": f"/artikel/{art.id}/bearbeiten"})


async def _save_article_form(request: Request, db: Session, art: Article):
    form = await request.form()
    name = (form.get("name") or "").strip()[:120]
    try:
        preis = Decimal(form.get("unit_price") or "0")
    except InvalidOperation:
        preis = Decimal("-1")
    satz, einheit = form.get("tax_rate") or "0", form.get("unit") or "C62"
    fehler = []
    if not name:
        fehler.append("Der Kurzname fehlt")
    if not preis.is_finite() or not 0 <= preis < 10**10:
        fehler.append("Der Einzelpreis ist keine gültige Zahl")
    if satz not in {"19", "7", "0"} or einheit not in EINHEITEN:
        fehler.append("Einheit oder Umsatzsteuersatz ist unbekannt")
    if fehler:
        return _render(request, "error.html", {
            "title": "Artikel unvollständig", "message": "Bitte korrigiere die folgenden Punkte:",
            "issues": fehler}, status_code=400)
    art.name, art.unit, art.unit_price, art.tax_rate = name, einheit, preis, Decimal(satz)
    art.description = "\n".join((form.get("description") or "").strip().splitlines()) or name
    db.add(art)
    db.commit()
    return RedirectResponse("/artikel", status_code=303)


@app.post("/artikel/neu")
async def article_new_save(request: Request, db: Session = Depends(get_db)):
    c = active_company(request)
    if not c:
        raise HTTPException(400, "Keine Firma ausgewählt.")
    return await _save_article_form(request, db, Article(company_slug=c.slug))


@app.post("/artikel/{art_id}/bearbeiten")
async def article_edit_save(art_id: int, request: Request, db: Session = Depends(get_db)):
    return await _save_article_form(request, db, _own_article(art_id, active_company(request), db))


@app.post("/artikel/{art_id}/löschen")
def article_delete(art_id: int, request: Request, db: Session = Depends(get_db)):
    db.delete(_own_article(art_id, active_company(request), db))
    db.commit()
    return RedirectResponse("/artikel", status_code=303)


# --- Details, Downloads --------------------------------------------------
@app.get("/kunden")
def customers_list(request: Request, db: Session = Depends(get_db)):
    c = active_company(request)
    if not c:
        return RedirectResponse("/", status_code=303)
    rows = (
        db.query(Customer)
        .filter(Customer.company_slug == c.slug)
        .order_by(Customer.display_name.asc())
        .all()
    )
    return _render(request, "customers.html", {"customers_list": rows})


def _own_customer(cust_id: int, c: Optional[Company], db: Session) -> Customer:
    cust = db.get(Customer, cust_id)
    if not cust or not c or cust.company_slug != c.slug:
        raise HTTPException(404)
    return cust


@app.get("/kunden/neu")
def customer_new_form(request: Request):
    return _render(request, "customer_form.html", {"cust": None, "form_action": "/kunden/neu"})


@app.get("/kunden/{cust_id}/bearbeiten")
def customer_edit_form(cust_id: int, request: Request, db: Session = Depends(get_db)):
    cust = _own_customer(cust_id, active_company(request), db)
    return _render(request, "customer_form.html",
                   {"cust": cust, "form_action": f"/kunden/{cust.id}/bearbeiten"})


async def _save_customer_form(request: Request, db: Session, c: Company, cust: Customer):
    form = await request.form()
    buyer = _parse_buyer(form)
    fehler = [f"{titel} fehlt" for k, titel in (("name", "Name"), ("postcode", "PLZ"), ("city", "Ort"))
              if not buyer[k]]
    fehler += adressfehler(buyer["extra"], buyer["street"], buyer["pobox"])
    if fehler:
        return _render(request, "error.html", {
            "title": "Kunde unvollständig", "message": "Bitte korrigiere die folgenden Punkte:",
            "issues": fehler}, status_code=400)
    for k, v in buyer.items():
        setattr(cust, k, v)
    cust.display_name = buyer["name"]
    if form.get("is_default"):
        _set_default_customer(db, cust)
    else:
        cust.is_default = False
    db.add(cust)
    db.commit()
    return RedirectResponse("/kunden", status_code=303)


@app.post("/kunden/neu")
async def customer_new_save(request: Request, db: Session = Depends(get_db)):
    c = active_company(request)
    if not c:
        raise HTTPException(400, "Keine Firma ausgewählt.")
    return await _save_customer_form(request, db, c, Customer(company_slug=c.slug, use_count=0))


@app.post("/kunden/{cust_id}/bearbeiten")
async def customer_edit_save(cust_id: int, request: Request, db: Session = Depends(get_db)):
    c = active_company(request)
    return await _save_customer_form(request, db, c, _own_customer(cust_id, c, db))


@app.post("/kunden/{cust_id}/löschen")
def customer_delete(cust_id: int, request: Request, db: Session = Depends(get_db)):
    c = active_company(request)
    cust = db.get(Customer, cust_id)
    if cust and c and cust.company_slug == c.slug:
        db.delete(cust)
        db.commit()
    return RedirectResponse("/kunden", status_code=303)


@app.get("/kunden/{cust_id}.json")
def customer_json(cust_id: int, request: Request, db: Session = Depends(get_db)):
    """Wird vom Rechnungsformular aufgerufen, wenn ein Kunde im Dropdown
    ausgewaehlt wird - fuellt die Felder per JavaScript."""
    c = active_company(request)
    cust = db.get(Customer, cust_id)
    if not cust or not c or cust.company_slug != c.slug:
        raise HTTPException(404)
    return {
        "name": cust.name, "street": cust.street,
        "extra": cust.extra, "pobox": cust.pobox,
        "postcode": cust.postcode, "city": cust.city,
        "country": cust.country, "tax_id": cust.tax_id,
        "email": cust.email, "reference": cust.reference,
    }


def _abgleich(pdf_rel: str, xml_rel: str):
    """Vergleich von PDF und XML. Fehlt eine Datei, entfällt er."""
    if not (pdf_rel and xml_rel):
        return None
    try:
        ordner = Path(_cfg.data_dir)
        return pdf_abgleich.vergleiche((ordner / pdf_rel).read_bytes(), (ordner / xml_rel).read_bytes())
    except OSError:
        return None


@app.get("/rechnung/{inv_id}")
def invoice_detail(inv_id: int, request: Request, db: Session = Depends(get_db)):
    inv = db.get(Invoice, inv_id)
    if not inv:
        raise HTTPException(404)
    # Abweichungen gleich zeigen, vor allem nach dem Hochladen eines eigenen PDFs
    return _render(request, "invoice_detail.html",
                   {"inv": inv, "abgleich": _abgleich(inv.pdf_path, inv.xml_path)})


@app.get("/rechnung/{inv_id}/pdf")
def invoice_pdf(inv_id: int, db: Session = Depends(get_db)):
    inv = db.get(Invoice, inv_id)
    if not inv or not inv.pdf_path:
        raise HTTPException(404)
    full = Path(_cfg.data_dir) / inv.pdf_path
    return FileResponse(
        full,
        media_type="application/pdf",
        filename=full.name,
        headers={"Content-Disposition": f'attachment; filename="{full.name}"'},
    )


@app.get("/rechnung/{inv_id}/verifizieren")
def invoice_verify(inv_id: int, request: Request, db: Session = Depends(get_db)):
    """Zeigt, ob die PDF wirklich eine E-Rechnung ist: extrahiert die XML
    und parst sie, damit der User sieht was wirklich drin ist."""
    inv = db.get(Invoice, inv_id)
    if not inv or not inv.pdf_path:
        raise HTTPException(404)
    pdf_path = Path(_cfg.data_dir) / inv.pdf_path
    try:
        pdf_bytes = pdf_path.read_bytes()
    except Exception:
        raise HTTPException(500, "PDF-Datei kann nicht gelesen werden.")
    result = einvoice_reader.read_einvoice(pdf_bytes)

    # XML hübsch formatieren für die Vorschau (mit Einrückung)
    pretty_xml = ""
    validation = None
    if result.xml_bytes:
        try:
            from lxml import etree as _et
            parsed = _et.fromstring(result.xml_bytes)
            pretty_xml = _et.tostring(parsed, pretty_print=True,
                                      encoding="unicode", xml_declaration=False)
            pretty_xml = '<?xml version="1.0" encoding="UTF-8"?>\n' + pretty_xml
        except Exception:
            pretty_xml = result.xml_bytes.decode("utf-8", errors="replace")

        # Volle EN-16931-Validierung durchführen
        pdf_a3 = einvoice_validator.check_pdf_a3(pdf_bytes)
        validation = einvoice_validator.validate_einvoice_xml(
            result.xml_bytes, source_kind=result.source_kind, pdf_a3=pdf_a3)

    return _render(request, "verify.html",
                   {"inv": inv, "verify": result, "pretty_xml": pretty_xml,
                    "validation": validation,
                    "abgleich": pdf_abgleich.vergleiche(pdf_bytes, result.xml_bytes)
                    if result.xml_bytes else None})


@app.get("/rechnung/{inv_id}/versenden")
def invoice_send_form(inv_id: int, request: Request, db: Session = Depends(get_db)):
    inv = db.get(Invoice, inv_id)
    if not inv:
        raise HTTPException(404)
    c = active_company(request)
    return _render(request, "send_email.html",
                   {"inv": inv, "company": c,
                    "smtp_configured": bool(getattr(c, "smtp_host", "") and getattr(c, "smtp_user", ""))})


@app.post("/rechnung/{inv_id}/versenden")
async def invoice_send(inv_id: int, request: Request, db: Session = Depends(get_db)):
    inv = db.get(Invoice, inv_id)
    if not inv:
        raise HTTPException(404)
    c = active_company(request)
    if not c:
        raise HTTPException(400, "Keine Firma ausgewählt.")

    form = await request.form()
    to_email = (form.get("to_email") or "").strip()
    mode = form.get("mode", "pdf")  # pdf | xml | both
    subject = (form.get("subject") or "").strip() or None
    body = (form.get("body") or "").strip() or None

    attach_pdf = mode in ("pdf", "both")
    attach_xml = mode in ("xml", "both")

    try:
        mailer.send_invoice(inv, c, Path(_cfg.data_dir), to_email,
                            attach_pdf=attach_pdf,
                            attach_xml_separately=attach_xml,
                            custom_subject=subject, custom_body=body)
    except mailer.SmtpNotConfiguredError as e:
        return _err_page(request, "SMTP nicht eingerichtet",
                         str(e) + " Klicke oben auf 'Firmen' → 'Bearbeiten' → "
                         "scroll nach unten zu 'E-Mail-Versand'.", 400)
    except Exception as e:
        return _err_page(request, "E-Mail-Versand fehlgeschlagen",
                         f"{type(e).__name__}: {e}", 400)

    return _render(request, "send_email.html",
                   {"inv": inv, "company": c, "sent_to": to_email,
                    "smtp_configured": True})


@app.get("/eingang")
def incoming_list(request: Request, db: Session = Depends(get_db)):
    c = active_company(request)
    if not c:
        return RedirectResponse("/", status_code=303)
    rows = (db.query(IncomingInvoice)
            .filter(IncomingInvoice.company_slug == c.slug)
            .order_by(IncomingInvoice.received_at.desc())
            .all())
    return _render(request, "incoming_list.html", {"rows": rows})


@app.get("/eingang/neu")
def incoming_upload_form(request: Request):
    return _render(request, "incoming_upload.html", {})


@app.post("/eingang/neu")
async def incoming_upload(request: Request, db: Session = Depends(get_db)):
    c = active_company(request)
    if not c:
        raise HTTPException(400, "Keine Firma ausgewählt.")

    form = await request.form()
    upload = form.get("file")
    if not hasattr(upload, "filename") or not upload.filename:
        return _err_page(request, "Keine Datei ausgewählt",
                         "Bitte eine PDF- oder XML-Datei hochladen.", 400)
    raw = await upload.read()
    result = einvoice_reader.read_einvoice(raw)

    # Archiv-Pfade
    inbox_dir = c.dir / "eingang"
    inbox_dir.mkdir(parents=True, exist_ok=True)
    safe_stem = freier_stamm(
        inbox_dir,
        sicherer_dateiname(result.invoice_number or Path(upload.filename).stem),
        (".pdf", ".xml"))

    pdf_rel = ""
    xml_rel = ""
    if result.source_kind == "pdf-hybrid":
        pdf_file = inbox_dir / f"{safe_stem}.pdf"
        pdf_file.write_bytes(raw)
        pdf_rel = str(pdf_file.relative_to(_cfg.data_dir))
        if result.xml_bytes:
            xml_file = inbox_dir / f"{safe_stem}.xml"
            xml_file.write_bytes(result.xml_bytes)
            xml_rel = str(xml_file.relative_to(_cfg.data_dir))
    elif result.source_kind == "xml-pure":
        xml_file = inbox_dir / f"{safe_stem}.xml"
        xml_file.write_bytes(raw)
        xml_rel = str(xml_file.relative_to(_cfg.data_dir))
    else:
        # Unbekannt - trotzdem archivieren als Rohdatei
        name = Path(sicherer_dateiname(upload.filename))
        raw_file = inbox_dir / (freier_stamm(inbox_dir, name.stem, (name.suffix,)) + name.suffix)
        raw_file.write_bytes(raw)
        pdf_rel = str(raw_file.relative_to(_cfg.data_dir))

    rec = IncomingInvoice(
        company_slug=c.slug,
        source_kind=result.source_kind,
        format_profile=result.format_profile,
        is_valid=result.is_valid,
        issues="\n".join(result.issues),
        invoice_number=result.invoice_number,
        issue_date_str=result.issue_date,
        seller_name=result.seller_name,
        buyer_name=result.buyer_name,
        currency=result.currency,
        net_total=result.net_total,
        tax_total=result.tax_total,
        gross_total=result.gross_total,
        iban=result.iban,
        original_filename=upload.filename,
        pdf_path=pdf_rel, xml_path=xml_rel,
    )
    db.add(rec)
    db.commit()
    db.refresh(rec)
    return RedirectResponse(f"/eingang/{rec.id}", status_code=303)


@app.get("/eingang/{rid}")
def incoming_detail(rid: int, request: Request, db: Session = Depends(get_db)):
    rec = db.get(IncomingInvoice, rid)
    if not rec:
        raise HTTPException(404)

    # Volle EN-16931-Validierung on-the-fly
    validation = None
    einzug = None
    pretty_xml = ""
    xml_bytes = None
    pdf_a3 = None
    if rec.xml_path:
        try:
            xml_bytes = (Path(_cfg.data_dir) / rec.xml_path).read_bytes()
        except Exception:
            pass
    if rec.pdf_path:
        try:
            pdf_bytes = (Path(_cfg.data_dir) / rec.pdf_path).read_bytes()
            pdf_a3 = einvoice_validator.check_pdf_a3(pdf_bytes)
        except Exception:
            pass
    if xml_bytes:
        try:
            from lxml import etree as _et
            parsed = _et.fromstring(xml_bytes)
            einzug = lastschrift(parsed)
            pretty_xml = '<?xml version="1.0" encoding="UTF-8"?>\n' + _et.tostring(
                parsed, pretty_print=True, encoding="unicode", xml_declaration=False)
        except Exception:
            pretty_xml = xml_bytes.decode("utf-8", errors="replace")
        validation = einvoice_validator.validate_einvoice_xml(
            xml_bytes, source_kind=rec.source_kind, pdf_a3=pdf_a3)

    return _render(request, "incoming_detail.html",
                   {"rec": rec, "validation": validation, "einzug": einzug,
                    "pretty_xml": pretty_xml,
                    "abgleich": _abgleich(rec.pdf_path, rec.xml_path)})


@app.get("/eingang/{rid}/datei")
def incoming_file(rid: int, which: str = "pdf", db: Session = Depends(get_db)):
    rec = db.get(IncomingInvoice, rid)
    if not rec:
        raise HTTPException(404)
    rel = rec.pdf_path if which == "pdf" else rec.xml_path
    if not rel:
        raise HTTPException(404)
    full = Path(_cfg.data_dir) / rel
    mt = "application/pdf" if which == "pdf" else "application/xml"
    return FileResponse(
        full, media_type=mt, filename=full.name,
        headers={"Content-Disposition": f'attachment; filename="{full.name}"'})


def _eingangsdatei(rid: int, format: str, db: Session) -> tuple[Path, Path, str]:
    """Archivierte Datei, Speicherordner und Name der Kopie."""
    rec = db.get(IncomingInvoice, rid)
    rel = (rec.xml_path if format == "xml" else rec.pdf_path) if rec else ""
    src = Path(_cfg.data_dir) / rel
    if not rel or not src.is_file():
        raise HTTPException(404)
    tag = _belegdatum(rec.issue_date_str) or rec.received_at.date()
    return src, _downloads_dir(get_company(rec.company_slug), tag), f"Eingang_{src.name}"


@app.post("/eingang/{rid}/speichern")
def incoming_save(rid: int, format: str = "pdf", oeffnen: bool = True, db: Session = Depends(get_db)):
    try:
        src, dl, name = _eingangsdatei(rid, format, db)
    except HTTPException:
        return JSONResponse({"ok": False, "error": "Die Datei fehlt im Archiv."}, status_code=404)
    try:
        ziel = _ablegen(src.read_bytes(), dl, name)
    except OSError as e:
        return _speicherfehler("Die Rechnung", e)
    if oeffnen:
        _open_file_in_system(ziel)
    return JSONResponse({"ok": True, "filename": ziel.name, "folder": str(dl)})


@app.post("/eingang/{rid}/ordner-oeffnen")
def incoming_open_folder(rid: int, format: str = "pdf", db: Session = Depends(get_db)):
    src, dl, name = _eingangsdatei(rid, format, db)
    _reveal_in_system(_abgelegt(src.read_bytes(), dl, name) or dl)
    return JSONResponse({"ok": True})


@app.get("/rechnung/{inv_id}/xml")
def invoice_xml(inv_id: int, db: Session = Depends(get_db)):
    inv = db.get(Invoice, inv_id)
    if not inv or not inv.xml_path:
        raise HTTPException(404)
    full = Path(_cfg.data_dir) / inv.xml_path
    return FileResponse(
        full,
        media_type="application/octet-stream",
        filename=full.name,
        headers={"Content-Disposition": f'attachment; filename="{full.name}"'},
    )


def _belegdatum(text: str) -> Optional[date]:
    """Datum einer Eingangsrechnung: 20261231 (CII) oder 2026-12-31 (UBL)."""
    try:
        return datetime.strptime((text or "").strip()[:10].replace("-", ""), "%Y%m%d").date()
    except ValueError:
        return None


def _downloads_dir(company=None, tag: Optional[date] = None) -> Path:
    """Ordner für heruntergeladene Rechnungen. Wenn die Firma einen
    eigenen Speicher-Ordner konfiguriert hat, wird der verwendet.
    Platzhalter wie {year} richten sich nach tag, sonst nach heute.
    Sonst Fallback auf ~/Downloads/SmartRechnung/."""
    if company is not None:
        custom = getattr(company, "save_folder", "") or ""
        if custom.strip():
            try:
                p = ordner(custom, tag)
                p.mkdir(parents=True, exist_ok=True)
                # Testschreibrechte
                test = p / ".write_test"
                test.touch()
                test.unlink()
                return p
            except Exception:
                pass  # ungültig/schreibgeschützt → Fallback
    if sys.platform.startswith("win"):
        base = Path(os.environ.get("USERPROFILE", str(Path.home()))) / "Downloads"
    else:
        base = Path.home() / "Downloads"
    d = base / "SmartRechnung"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _open_file_in_system(path: Path) -> None:
    """Öffnet eine Datei im System-Default-Viewer (PDF-App, XML-Editor)."""
    try:
        if sys.platform.startswith("win"):
            os.startfile(str(path))  # type: ignore[attr-defined]
        elif sys.platform == "darwin":
            import subprocess
            subprocess.Popen(["open", str(path)])
        else:
            import subprocess
            subprocess.Popen(["xdg-open", str(path)])
    except Exception:
        pass  # Datei ist gespeichert, nur Auto-Open schlug fehl - kein Drama


def _reveal_in_system(path: Path) -> None:
    """Öffnet den ORDNER der Datei im System-Datei-Explorer, Datei markiert."""
    try:
        if sys.platform.startswith("win"):
            import subprocess
            subprocess.Popen(["explorer", "/select,", str(path)])
        elif sys.platform == "darwin":
            import subprocess
            subprocess.Popen(["open", "-R", str(path)])
        else:
            import subprocess
            subprocess.Popen(["xdg-open", str(path.parent)])
    except Exception:
        pass


def _speicherfehler(was: str, e: OSError) -> JSONResponse:
    _protokolliere("SPEICHERN")
    if isinstance(e, PermissionError):
        grund = "Keine Schreibrechte im Ordner, oder die Datei ist gerade geöffnet."
    elif e.errno == errno.ENOSPC:
        grund = "Der Datenträger ist voll."
    else:
        grund = "Details stehen in der Datei startup.log im Datenordner."
    return JSONResponse({"ok": False, "error": f"{was} konnte nicht gespeichert werden. {grund}"},
                        status_code=500)


def _abgelegt(inhalt: bytes, ordner: Path, name: str) -> Optional[Path]:
    """Schon gespeicherte Datei mit genau diesem Inhalt."""
    p = Path(name)
    return next((k for k in sorted(ordner.glob(f"{p.stem}*{p.suffix}"))
                 if k.stat().st_size == len(inhalt) and k.read_bytes() == inhalt), None)


def _ablegen(inhalt: bytes, ordner: Path, name: str) -> Path:
    """Speichert, ohne eine andere Datei zu überschreiben."""
    p = Path(name)
    ziel = _abgelegt(inhalt, ordner, name)
    if ziel is None:
        ziel = ordner / (freier_stamm(ordner, p.stem, (p.suffix,)) + p.suffix)
        ziel.write_bytes(inhalt)
    return ziel


@app.post("/rechnung/{inv_id}/speichern")
def invoice_save_to_downloads(inv_id: int, format: str = "pdf",
                              oeffnen: bool = True,
                              db: Session = Depends(get_db)):
    """Kopiert PDF oder XML in den Downloads-Ordner des Users und öffnet
    optional die Datei im System-Viewer. Gibt JSON zurück, damit die
    Seite NICHT weg-navigiert - das löst das 'kein Zurück-Button'-Problem
    im eingebetteten Chromium von PyWebView, das Datei-Downloads nicht
    unterstützt und stattdessen die Datei im Fenster öffnet."""
    import shutil

    inv = db.get(Invoice, inv_id)
    if not inv:
        return JSONResponse({"ok": False, "error": "Rechnung nicht gefunden"}, status_code=404)

    if format == "xml":
        src_rel = inv.xml_path
        suffix = ".xml"
    else:
        src_rel = inv.pdf_path
        suffix = ".pdf"

    if not src_rel:
        return JSONResponse({"ok": False, "error": f"Keine {format.upper()}-Datei vorhanden."},
                            status_code=404)

    src = Path(_cfg.data_dir) / src_rel
    if not src.exists():
        return JSONResponse({"ok": False, "error": "Quelldatei fehlt auf der Festplatte."},
                            status_code=404)

    c = get_company(inv.company_slug) if inv.company_slug else None
    dl = _downloads_dir(c, inv.issue_date)
    safe_num = sicherer_dateiname(inv.invoice_number)
    dst = dl / f"Rechnung_{safe_num}{suffix}"
    # Falls Datei existiert und identisch: nicht nochmal kopieren
    try:
        if not dst.exists() or dst.stat().st_size != src.stat().st_size:
            shutil.copy2(src, dst)
    except OSError as e:
        return _speicherfehler("Die Rechnung", e)

    if oeffnen:
        _open_file_in_system(dst)

    return JSONResponse({"ok": True, "path": str(dst),
                         "filename": dst.name,
                         "folder": str(dl)})


@app.post("/rechnung/{inv_id}/ordner-oeffnen")
def invoice_open_folder(inv_id: int, format: str = "pdf",
                        db: Session = Depends(get_db)):
    """Öffnet den Ordner mit der zuletzt gespeicherten Datei im Datei-Explorer."""
    inv = db.get(Invoice, inv_id)
    if not inv:
        return JSONResponse({"ok": False}, status_code=404)
    c = get_company(inv.company_slug) if inv.company_slug else None
    dl = _downloads_dir(c, inv.issue_date)
    safe_num = sicherer_dateiname(inv.invoice_number)
    suffix = ".xml" if format == "xml" else ".pdf"
    dst = dl / f"Rechnung_{safe_num}{suffix}"
    _reveal_in_system(dst if dst.exists() else dl)
    return JSONResponse({"ok": True})


# --- GoBD-Export (pro Firma) ---------------------------------------------
def _export_firma(request: Request) -> Company:
    c = active_company(request)
    if not c:
        raise HTTPException(400, "Keine Firma ausgewaehlt.")
    return c


@app.get("/export/gobd")
def gobd_download(request: Request, db: Session = Depends(get_db)):
    """Für den normalen Browser. Das App-Fenster kann nichts herunterladen."""
    c = _export_firma(request)
    return Response(
        content=gobd_export.erstelle(db, c)[0], media_type="application/zip",
        headers={"Content-Disposition": f"attachment; filename*=UTF-8''{quote(f'gobd-export-{c.slug}.zip')}"},
    )


@app.post("/export/gobd/speichern")
def gobd_speichern(request: Request, db: Session = Depends(get_db)):
    c = _export_firma(request)
    inhalt, fehlend = gobd_export.erstelle(db, c)
    dl = _downloads_dir(c)
    try:
        ziel = _ablegen(inhalt, dl, f"GoBD-Export_{c.slug}_{date.today().isoformat()}.zip")
    except OSError as e:
        return _speicherfehler("Der Export", e)
    return JSONResponse({"ok": True, "filename": ziel.name, "folder": str(dl), "fehlend": len(fehlend)})


@app.post("/export/gobd/ordner-oeffnen")
def gobd_ordner(request: Request):
    c = _export_firma(request)
    dl = _downloads_dir(c)
    exporte = sorted(dl.glob(f"GoBD-Export_{c.slug}_*.zip"), key=lambda p: p.stat().st_mtime)
    _reveal_in_system(exporte[-1] if exporte else dl)
    return JSONResponse({"ok": True})
