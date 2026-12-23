# -*- coding: utf-8 -*-
"""Schutz vor jeder Anfrage: begrenzte Größe (sonst könnte jeder ohne Anmeldung den Speicher füllen) und Schutz-Kopfzeilen."""
import re

from starlette.datastructures import Headers, MutableHeaders
from starlette.responses import JSONResponse

from . import config

MAX_BYTES = 1024 * 1024
# Diese Seiten nehmen Dateien an und prüfen die Anmeldung, bevor sie die Daten lesen (Grenze: MAX_UPLOAD_MB je Datei)
UPLOAD = re.compile(r"/api/leitung/unterlagen|/api/brett(/\d+/anhaenge)?")
CSP = ("default-src 'self' 'unsafe-inline'; img-src 'self' data: blob:; object-src 'none'; base-uri 'self'; "
       "form-action 'self'; frame-ancestors 'none'")


class Schutz:
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)

        async def senden(m):
            if m["type"] == "http.response.start":
                h = MutableHeaders(scope=m)
                h.setdefault("X-Content-Type-Options", "nosniff")
                h.setdefault("X-Frame-Options", "DENY")
                h.setdefault("Referrer-Policy", "same-origin")
                if config.BASE_URL.startswith("https"):
                    h.setdefault("Strict-Transport-Security", "max-age=31536000")
                if h.get("content-type", "").startswith("text/html"):
                    h.setdefault("Content-Security-Policy", CSP)
            await send(m)

        h = Headers(scope=scope)
        laenge = h.get("content-length", "0")
        if not UPLOAD.fullmatch(scope["path"]) and (
                "transfer-encoding" in h or not laenge.isdigit() or int(laenge) > MAX_BYTES):
            return await JSONResponse({"fehler": "Die Anfrage ist zu groß"}, 413)(scope, receive, senden)
        await self.app(scope, receive, senden)
