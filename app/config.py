"""Multi-Firma-Konfiguration.

Pro Installation koennen beliebig viele Firmen angelegt werden. Jede Firma hat
ihren eigenen Ordner unter data/companies/<slug>/ mit:
  seller.json      -> Firmendaten + Nummernformat + Naechster-Zaehler
  branding.json    -> Farben, Schrift, Logo, aktive Vorlage
  templates/       -> HTML-Vorlagen fuer die PDF-Rechnung (editierbar)
  branding/        -> Logo-Dateien

Die aktive Firma wird pro Browsersitzung in einem Cookie gehalten.
"""

from __future__ import annotations

import json
import re
import hashlib
import shutil
import unicodedata
from datetime import date
from pathlib import Path
from typing import Optional

from . import datenort
from .nummern import formatiere, zaehler_aus


# --- Datenverzeichnis ---------------------------------------------------
DATA_DIR: Path = datenort.aktuell()
DATA_DIR.mkdir(parents=True, exist_ok=True)

COMPANIES_DIR = DATA_DIR / "companies"
COMPANIES_DIR.mkdir(parents=True, exist_ok=True)


# --- Firma --------------------------------------------------------------
DEFAULT_SELLER = {
    "display_name": "",            # Anzeigename im UI, kann Leerzeichen etc. enthalten
    "seller_name": "",
    "seller_street": "",
    "seller_postcode": "",
    "seller_city": "",
    "seller_country": "DE",
    "seller_tax_id": "",
    "seller_tax_number": "",
    "seller_email": "",
    "seller_iban": "",
    "seller_bic": "",
    "seller_bank": "",
    # Ansprechpartner für Rückfragen
    "seller_contact": "",
    "seller_phone": "",
    "seller_fax": "",
    # Pflichtangaben auf Geschäftsbriefen (§ 35a GmbHG, § 80 AktG)
    "seller_managers": "",
    "seller_seat": "",
    "seller_register_court": "",
    "seller_register_number": "",
    # Nummernkreis
    "number_format": "{year}-{nn:03d}",
    "next_number": 1,
    # Umsatzsteuer-Regime (bestimmt Pflichthinweise auf der Rechnung)
    "tax_regime": "regular",   # regular | small_business | vat_exempt
    "reverse_charge_default": False,
    # EPC-QR-Code ("Giro-Code") auf jede Rechnung drucken.
    # Banking-Apps scannen ihn und fuellen die Ueberweisung automatisch aus.
    "qr_code_enabled": True,
    # SMTP für direkten E-Mail-Versand von Rechnungen
    "smtp_host": "",
    "smtp_port": 587,
    "smtp_user": "",
    "smtp_pass": "",
    "smtp_use_tls": True,
    "smtp_from_name": "",
    "email_subject_tpl": "Rechnung {number} von {sender}",
    "email_body_tpl": (
        "Hallo,\n\n"
        "anbei die Rechnung {number} vom {date} über {amount}.\n"
        "Die Datei ist eine E-Rechnung nach EN 16931 (ZUGFeRD) - "
        "sie enthält die Daten sowohl als lesbares PDF als auch als "
        "maschinenlesbares XML.\n\n"
        "Viele Grüße\n{sender}"
    ),
    # Ordner, in den heruntergeladene Rechnungen gespeichert werden.
    # Leer → ~/Downloads/SmartRechnung/ (Standard)
    "save_folder": "",
}


def _slugify(name: str) -> str:
    """URL-tauglicher Ordnername aus einem Firmen-Anzeigenamen."""
    s = name.strip().lower()
    s = re.sub(r"[^\w\s-]", "", s, flags=re.UNICODE)
    s = re.sub(r"[\s_-]+", "-", s)
    s = s.strip("-")
    return s or "firma"


class Company:
    def __init__(self, slug: str, data: dict):
        self.slug = slug
        self._data = {**DEFAULT_SELLER, **data}

    @property
    def dir(self) -> Path:
        return COMPANIES_DIR / self.slug

    @property
    def templates_dir(self) -> Path:
        return self.dir / "templates"

    @property
    def assets_dir(self) -> Path:
        return self.dir / "branding"

    @property
    def seller_file(self) -> Path:
        return self.dir / "seller.json"

    @property
    def branding_file(self) -> Path:
        return self.dir / "branding.json"

    @property
    def display_name(self) -> str:
        return self._data["display_name"] or self._data["seller_name"] or self.slug

    def __getattr__(self, name: str):
        if name in DEFAULT_SELLER:
            return self._data[name]
        raise AttributeError(name)

    def to_dict(self) -> dict:
        return {"slug": self.slug, **self._data, "display_name": self.display_name}

    def is_configured(self) -> bool:
        d = self._data
        minimum = [d["seller_name"], d["seller_street"], d["seller_postcode"],
                   d["seller_city"], d["seller_email"]]
        has_tax = d["seller_tax_id"] or d["seller_tax_number"]
        return all(minimum) and bool(has_tax)

    def format_next_number(self, when: Optional[date] = None, n: Optional[int] = None) -> str:
        """Erzeugt die naechste Rechnungsnummer anhand des Firmen-Formats.
        Platzhalter: {year}, {yy}, {month}, {mm}, {nn} (unterstuetzt :0Nd-Breite)."""
        when = when or date.today()
        n = n if n is not None else int(self._data["next_number"])
        try:
            return formatiere(self._data["number_format"], n, when)
        except ValueError:
            # Fallback auf Standardformat bei fehlerhaftem Muster
            return f"{when.year}-{n:03d}"

    def bump_number_after(self, used_number: str) -> None:
        """Nach einer erfolgreichen Rechnung: next_number auf den nächsten
        Wert bringen. Eine von Hand vergebene Nummer, die nicht zum Format
        passt, verändert den Zähler nicht."""
        try:
            used = zaehler_aus(self._data["number_format"], used_number)
        except ValueError:
            used = zaehler_aus(DEFAULT_SELLER["number_format"], used_number)
        if used is not None:
            self._data["next_number"] = max(int(self._data["next_number"]), used + 1)
            self.save()

    def save(self) -> None:
        self.dir.mkdir(parents=True, exist_ok=True)
        self.templates_dir.mkdir(parents=True, exist_ok=True)
        self.assets_dir.mkdir(parents=True, exist_ok=True)
        # Enthält das SMTP-Passwort: nur für den Besitzer lesbar
        # (unter Windows regeln das die Rechte des Benutzerordners).
        self.seller_file.touch(mode=0o600, exist_ok=True)
        self.seller_file.chmod(0o600)
        self.seller_file.write_text(
            json.dumps(self._data, indent=2, ensure_ascii=False), encoding="utf-8"
        )

    def update(self, data: dict) -> None:
        for k in DEFAULT_SELLER:
            if k in data and data[k] is not None:
                v = data[k]
                if isinstance(v, str):
                    v = v.strip()
                if k == "next_number":
                    try:
                        v = max(1, int(v))
                    except (TypeError, ValueError):
                        v = self._data["next_number"]
                self._data[k] = v
        self.save()


# --- CompanyManager -----------------------------------------------------
def list_companies() -> list[Company]:
    out = []
    for p in sorted(COMPANIES_DIR.iterdir() if COMPANIES_DIR.exists() else []):
        if p.is_dir() and (p / "seller.json").exists():
            data = json.loads((p / "seller.json").read_text(encoding="utf-8"))
            out.append(Company(p.name, data))
    return out


def _company_dir(slug: str) -> Optional[Path]:
    """Ordner einer Firma oder None. Der Name kommt aus URL oder Cookie. Er wird
    nur mit den vorhandenen Ordnern verglichen und nie selbst zum Pfad."""
    if not COMPANIES_DIR.exists():
        return None
    # Umlaute speichern manche Dateisysteme zerlegt (u + Punkte)
    gesucht = unicodedata.normalize("NFC", slug)
    return next((p for p in COMPANIES_DIR.iterdir()
                 if unicodedata.normalize("NFC", p.name) == gesucht and p.is_dir()), None)


def get_company(slug: str) -> Optional[Company]:
    p = _company_dir(slug)
    if p is None:
        return None
    seller = p / "seller.json"
    if not seller.exists():
        return None
    data = json.loads(seller.read_text(encoding="utf-8"))
    return Company(p.name, data)


def create_company(form_data: dict) -> Company:
    display = (form_data.get("display_name") or form_data.get("seller_name") or "").strip()
    if not display:
        raise ValueError("Firmenname fehlt.")
    base_slug = _slugify(display)
    slug = base_slug
    n = 2
    while (COMPANIES_DIR / slug).exists():
        slug = f"{base_slug}-{n}"
        n += 1
    c = Company(slug, {})
    c._data["display_name"] = display
    c.update(form_data)
    _init_company_files(c)
    return c


def delete_company(slug: str) -> None:
    """Entfernt die Firma aus der App. Der Ordner mit den Rechnungen bleibt
    unter "geloeschte-firmen" erhalten (Aufbewahrungspflicht)."""
    c = get_company(slug)
    if c is None:
        return
    archiv = DATA_DIR / "geloeschte-firmen"
    archiv.mkdir(exist_ok=True)
    name = f"{c.slug}-{date.today().isoformat()}"
    ziel, n = archiv / name, 2
    while ziel.exists():
        ziel, n = archiv / f"{name}-{n}", n + 1
    shutil.move(str(COMPANIES_DIR / c.slug), str(ziel))


def _bundled_template_dir() -> Path:
    return Path(__file__).parent / "templates" / "invoice_pdf"


def _init_company_files(c: Company) -> None:
    """Kopiert Standardvorlagen und schreibt ein Default-Branding - nur einmal
    pro Firma. Bestehende Dateien werden nie ueberschrieben."""
    c.templates_dir.mkdir(parents=True, exist_ok=True)
    c.assets_dir.mkdir(parents=True, exist_ok=True)
    for tpl in _bundled_template_dir().glob("*.html"):
        target = c.templates_dir / tpl.name
        if not target.exists():
            shutil.copy(tpl, target)
    if not c.branding_file.exists():
        from .branding import DEFAULT_BRANDING
        c.branding_file.write_text(
            json.dumps(DEFAULT_BRANDING, indent=2, ensure_ascii=False), encoding="utf-8"
        )


# --- Vorlagen aktualisieren ---------------------------------------------
# SHA-256 aller früher ausgelieferten Rechnungsvorlagen (Zeilenenden als \n).
_ALTE_VORLAGEN = {
    "018491db9d789a582c91390429053ccfc8de3cab876c8a5d6c163e34304623bb",
    "75787acb35a60349e5dc72fcfd4d57d057555573fe645cbd381af52fe96b47c9",
    "4e46676481ee9a656a1355424b6b088e44db321401ff72f33e4019b95ae12602",
    "87dd653ced313191e47580656267f96621420bac8b2411f519bb0b8f9097ea26",
    "af88a9624cd196458fa9f31891098fcc2675a4376f9d5963b3d1743d45946955",
    "643659d9c87365d0378a8ab2a037ffd8706b26721f0a9cbaff96749e8b56e654",
    "9905dfba70735919331ef661915a879196b3aa194adcdb7ae185171ac3308624",
    "f6cc286c7b3aaa0acd14796747f4c447b642cb325dd4601b4a7083f45c600d81",
    "1649beb134a8d2d46697f6148148eefc6c5a375e0724c5804602e2205716c6d7",
    "518a1f970121c61a5fd8c1ea61a2004a60f3fff54e37d198dbbb6941261ed191",
    "205a8344726b94f928bf7af772ab95c275b6d044875a843a0a2c1cf77ed6d2f1",
    "c63300e2f1a075f81b5ca4647b9101a34be41c6ddbb105e2c7aba2d7cb2158b7",
    "25705a55d835748e413b318dd8421f828f1bca5fb150e6fd9e7bf307a822c95c",
    "c87eb46f7eca953108e446a2aefc004930f6ce8136695fbbf937f7325b27c100",
    "a56f6f9342623a7f6315831d702135a9e8e057fc3db1c7382ec87b92217f161c",
    "fcdbda2dcd33150cac279f593e7a1a94d9f7c9c513f1545c51c0b44f8bd82a01",
    "6d4b7f0fbdb18e6e8ac8e4fcc487d2d862b52db0268df712e14aa25eb523c7bd",
    "c9325302e6e7178e767e7ab2fac010d03884e8ffa7cc5f126c80cc2e22c7f600",
    "06d28c0582a0d5b6bb1346fbbdcb344007f6ca71c3ee88d2b57fdc01a640cbe8",
    "2838e645985e0bdc26c135971ba633687034a379fa4fff028471666c34b9f2ab",
    "bde24baefbe0303ea938ff338b0efd883c98f0b85acf33f598797b62f2007211",
    "fd70b80cb08c20de637d7f39b85cd50c1e3251c1fd93139e2e2b7233e8f644e8",
    "c06c70824e3da3654b81ce9ac7a4ab5d01815d495ce446b7efa55a8a3382de34",
}


def _vorlagen_aktualisieren() -> None:
    """Jede Firma hat eigene Kopien der Vorlagen. Unveränderte Kopien einer
    älteren Version ersetzen, vom Nutzer angepasste nicht anfassen."""
    for c in list_companies():
        for neu in _bundled_template_dir().glob("*.html"):
            kopie = c.templates_dir / neu.name
            if not kopie.is_file():
                continue
            inhalt = kopie.read_bytes().replace(b"\r\n", b"\n")
            if hashlib.sha256(inhalt).hexdigest() in _ALTE_VORLAGEN:
                shutil.copy(neu, kopie)


# --- Legacy-Migration: alte seller.json -> erste Firma ------------------
def _migrate_legacy() -> None:
    legacy = DATA_DIR / "seller.json"
    legacy_branding = DATA_DIR / "branding.json"
    legacy_templates = DATA_DIR / "templates"
    if legacy.exists() and not any(COMPANIES_DIR.iterdir()):
        data = json.loads(legacy.read_text(encoding="utf-8"))
        display = data.get("seller_name") or "Meine Firma"
        slug = _slugify(display)
        c = Company(slug, {})
        c._data["display_name"] = display
        c.update(data)
        _init_company_files(c)
        if legacy_branding.exists():
            shutil.copy(legacy_branding, c.branding_file)
        if legacy_templates.exists():
            for tpl in legacy_templates.glob("*.html"):
                target = c.templates_dir / tpl.name
                if not target.exists():
                    shutil.copy(tpl, target)


_migrate_legacy()
_vorlagen_aktualisieren()


# --- Legacy-Interface fuer DB-URL ---------------------------------------
class _SettingsProxy:
    @property
    def database_url(self) -> str:
        return f"sqlite:///{DATA_DIR}/erechnung.db"

    @property
    def data_dir(self) -> str:
        return str(DATA_DIR)


settings = _SettingsProxy()
