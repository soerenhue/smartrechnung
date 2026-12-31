"""Schutz des eingebauten Servers und sichere Dateinamen.

Der Server lauscht nur auf 127.0.0.1. Trotzdem kann jede Webseite, die der
Nutzer in seinem Browser öffnet, Anfragen dorthin schicken. Deshalb prüft
LokalerSchutz, an welchen Namen eine Anfrage geht und woher sie kommt.
"""

from __future__ import annotations

import re
from pathlib import Path
from urllib.parse import urlsplit

from starlette.datastructures import Headers, MutableHeaders
from starlette.responses import PlainTextResponse

ERLAUBTE_HOSTS = {"127.0.0.1", "localhost"}
LESENDE_METHODEN = {"GET", "HEAD", "OPTIONS"}


def anfrage_erlaubt(method: str, headers) -> bool:
    host = headers.get("host", "")
    # Fremder Name, der auf 127.0.0.1 zeigt (DNS-Rebinding)
    if host.rsplit(":", 1)[0].lower() not in ERLAUBTE_HOSTS:
        return False
    if method in LESENDE_METHODEN:
        return True
    # Schreibende Anfragen nur von den eigenen Seiten (CSRF)
    origin = headers.get("origin")
    if origin is not None:
        teile = urlsplit(origin)
        return teile.scheme == "http" and teile.netloc.lower() == host.lower()
    return headers.get("sec-fetch-site", "same-origin") in {"same-origin", "none"}


class LokalerSchutz:
    """ASGI-Middleware: weist fremde Anfragen ab und verbietet das Einbetten."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] == "websocket":
            await send({"type": "websocket.close", "code": 1008})
            return
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        if not anfrage_erlaubt(scope["method"], Headers(scope=scope)):
            antwort = PlainTextResponse("Anfrage von fremder Seite abgewiesen.", status_code=403)
            await antwort(scope, receive, send)
            return

        async def send_mit_kopf(message):
            if message["type"] == "http.response.start":
                kopf = MutableHeaders(scope=message)
                kopf["X-Frame-Options"] = "DENY"
                kopf["X-Content-Type-Options"] = "nosniff"
            await send(message)

        await self.app(scope, receive, send_mit_kopf)


def sicherer_dateiname(name: str) -> str:
    """Macht aus beliebigem Text einen Dateinamen ohne Pfadanteile.
    Auch Rechnungsnummern aus fremden E-Rechnungen landen hier."""
    s = (name or "").replace(" ", "_")
    s = re.sub(r"[^\w.\-]", "-", s).strip(".")
    return s[:120] or "datei"


def freier_stamm(ordner: Path, stamm: str, endungen: tuple[str, ...]) -> str:
    """Hängt -2, -3, ... an, bis keine vorhandene Datei überschrieben wird."""
    kandidat, n = stamm, 2
    while any((ordner / f"{kandidat}{e}").exists() for e in endungen):
        kandidat, n = f"{stamm}-{n}", n + 1
    return kandidat
