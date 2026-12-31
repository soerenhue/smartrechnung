"""Rendert das Rechnungs-PDF per Playwright (Chromium headless).

Warum nicht WeasyPrint?
WeasyPrint nutzt Pango/Cairo/GLib als C-Libraries via cffi. Auf macOS+
PyInstaller fuehrt das zu nicht behebbaren GObject-Double-Registration-
Crashes (cffi laedt Libs RTLD_LOCAL, libpango laedt libgobject neu).

Playwright steuert Chromium (das die PDF-Erzeugung macht). Chromium bringt
alles Noetige mit und ist vollstaendig unabhaengig vom System.
"""

from __future__ import annotations

import concurrent.futures
import os
import re
import sys
import time
import tempfile
import traceback
from datetime import date
from decimal import Decimal
from pathlib import Path

import fitz
from jinja2 import Environment, FileSystemLoader, select_autoescape
from markupsafe import Markup

from .branding import load_branding
from .config import Company, DATA_DIR
from .models import Invoice
from .sicherheit import sicherer_dateiname
from .zahlen import zahl


# Playwright's sync API kann nicht im FastAPI-asyncio-Loop laufen.
# Wir fuehren sie in einem separaten Thread aus, der keinen asyncio-
# Loop hat. ThreadPoolExecutor = 1 damit Chromium-Instanzen nicht
# parallel laufen (das wuerde den Prozess bei vielen Rechnungen killen).
_pdf_executor = concurrent.futures.ThreadPoolExecutor(max_workers=1, thread_name_prefix="pdf-render")


def _diag(msg: str) -> None:
    try:
        log_file = DATA_DIR / "startup.log"
        with open(log_file, "a", encoding="utf-8") as f:
            f.write(f"[{time.strftime('%Y-%m-%d %H:%M:%S')}] [PDF] {msg}\n")
            f.flush()
            os.fsync(f.fileno())
    except Exception:
        pass


def _fmt_money(value, currency: str = "EUR") -> str:
    v = Decimal(value).quantize(Decimal("0.01"))
    s = f"{v:,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")
    symbol = {"EUR": "€", "USD": "$", "CHF": "CHF"}.get(currency, currency)
    return f"{s} {symbol}"


def _fmt_date(d: date) -> str:
    return d.strftime("%d.%m.%Y") if d else ""


def _fmt_qty(v) -> str:
    return zahl(v, 3, 0)


def render_invoice_pdf(inv: Invoice, company: Company) -> bytes:
    _diag(f"START render_invoice_pdf fuer {inv.invoice_number}")

    branding = load_branding(company)
    template_name = branding.get("template", "standard.html")
    _diag(f"  Vorlage: {template_name}")

    tpl_path = company.templates_dir / template_name
    if not tpl_path.exists():
        _diag(f"  FEHLER: Vorlage nicht gefunden: {tpl_path}")
        raise FileNotFoundError(f"Vorlage {template_name} nicht gefunden")

    env = Environment(
        loader=FileSystemLoader(str(company.templates_dir)),
        autoescape=select_autoescape(["html", "xml"]),
    )
    env.filters["money"] = _fmt_money
    env.filters["date"] = _fmt_date
    env.filters["qty"] = _fmt_qty

    template = env.get_template(template_name)
    # Schriftnamen stehen in <style>. Dort würde Jinja die Anführungszeichen zu
    # &#34; machen und der Browser die Angabe verwerfen. Deshalb nur harmlose
    # Zeichen zulassen und unverändert einsetzen.
    branding["font_family"] = Markup(re.sub(r'[^\w\s,"\'\-]', "", branding["font_family"]))

    def erzeugen(mehrseitig: bool) -> bytes:
        return _html_zu_pdf(template.render(inv=inv, items=inv.items, branding=branding,
                                            mehrseitig=mehrseitig), inv, company)

    pdf_bytes = erzeugen(False)
    # Eine Vorlage kennt die Zahl der Seiten nicht. Nur wenn es mehrere sind,
    # bekommt auch die erste Seite eine Seitenzahl.
    with fitz.open(stream=pdf_bytes, filetype="pdf") as doc:
        seiten = len(doc)
    return erzeugen(True) if seiten > 1 else pdf_bytes


def _html_zu_pdf(html_text: str, inv: Invoice, company: Company) -> bytes:
    _diag(f"  Jinja-Render fertig, HTML {len(html_text)} Zeichen")

    # HTML temporaer in das Assets-Verzeichnis der Firma schreiben, damit
    # relative Pfade (Logo, QR-Code) aufgeloest werden koennen.
    safe_number = sicherer_dateiname(inv.invoice_number)
    tmp_html = company.assets_dir / f".invoice_render_{safe_number}.html"
    tmp_html.write_text(html_text, encoding="utf-8")
    _diag(f"  Temp-HTML: {tmp_html}")

    try:
        # Playwright in separatem Thread laufen lassen - der FastAPI-
        # asyncio-Loop wuerde sonst die sync-API blockieren.
        future = _pdf_executor.submit(_render_pdf_in_thread, tmp_html.resolve().as_uri())
        try:
            pdf_bytes = future.result(timeout=90)
            _diag(f"  PDF fertig: {len(pdf_bytes)} Bytes")
            return pdf_bytes
        except Exception:
            _diag("PDF-FEHLER (Playwright):\n" + traceback.format_exc())
            raise
    finally:
        try:
            tmp_html.unlink()
        except OSError:
            pass


def _render_pdf_in_thread(file_url: str) -> bytes:
    """Laeuft im ThreadPoolExecutor - hier ist KEIN asyncio-Loop aktiv,
    also funktioniert Playwright's sync API einwandfrei."""
    from playwright.sync_api import sync_playwright

    with sync_playwright() as p:
        browser = p.chromium.launch(
            headless=True,
            # Unter Linux fehlt der Sandbox oft das nötige Kernel-Recht.
            chromium_sandbox=not sys.platform.startswith("linux"),
            args=["--disable-dev-shm-usage"],
        )
        try:
            # Eine Rechnung braucht weder JavaScript noch Internet. Lokale
            # Dateien nur aus dem Ordner der Firma (Logo, QR-Code).
            page = browser.new_page(java_script_enabled=False)
            ordner = file_url.rsplit("/", 1)[0] + "/"
            page.route("**/*", lambda route: (
                route.continue_()
                if route.request.url.startswith((ordner, "data:"))
                else route.abort()))
            page.goto(file_url, wait_until="networkidle", timeout=30000)
            return page.pdf(
                format="A4",
                print_background=True,
                margin={"top": "18mm", "right": "15mm",
                        "bottom": "22mm", "left": "15mm"},
                prefer_css_page_size=True,
            )
        finally:
            browser.close()
