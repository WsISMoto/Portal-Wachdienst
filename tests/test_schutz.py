# -*- coding: utf-8 -*-
"""Schutzmaßnahmen: gefälschte Anmeldung, zu große Anfragen, Schutz-Kopfzeilen, fremder Benutzername als E-Mail."""
import base64
import json
import os
import subprocess
import sys
import unittest

import itsdangerous
from starlette.testclient import TestClient

from tests.test_api import anmelden   # setzt die Test-Umgebung

from app import config, db, konten
from app.main import app


class Schutzmassnahmen(unittest.TestCase):
    def setUp(self):
        db.reset_engine()
        self.c = TestClient(app)

    def test_beispielwert_als_schluessel_ist_wertlos(self):
        for wert in ("", "HIER_ANDEREN_ZUFALLSWERT_EINTRAGEN", "nur-zum-testen"):
            r = subprocess.run([sys.executable, "-c", "from app import config; print(config.SECRET_KEY)"],
                               env={**os.environ, "SECRET_KEY": wert}, capture_output=True, text=True, check=True)
            self.assertNotEqual(r.stdout.strip(), wert)
            self.assertGreaterEqual(len(r.stdout.strip()), 32)
        echt = "ab" * 32
        r = subprocess.run([sys.executable, "-c", "from app import config; print(config.SECRET_KEY)"],
                           env={**os.environ, "SECRET_KEY": echt}, capture_output=True, text=True, check=True)
        self.assertEqual(r.stdout.strip(), echt)

    def test_gefaelschte_sitzung_gilt_nicht(self):
        anmelden(self.c, "schutzchef", leitung=True)
        with db.engine().connect() as conn:
            k = conn.execute(db.konto.select().where(db.konto.c.benutzer == "schutzchef")).mappings().first()
        daten = base64.b64encode(json.dumps({"user": {"konto": k["id"], "v": 1}}).encode())
        for schluessel, erwartet in (("HIER_ANDEREN_ZUFALLSWERT_EINTRAGEN", 401), (config.SECRET_KEY, 200)):
            c = TestClient(app)
            c.cookies.set("portal-wachdienst", itsdangerous.TimestampSigner(schluessel).sign(daten).decode())
            self.assertEqual(c.get("/api/leitung/konten").status_code, erwartet)

    def test_grosse_anfragen_werden_abgewiesen(self):
        r = self.c.post("/api/anmelden", content=b"x" * (1024 * 1024 + 1))
        self.assertEqual(r.status_code, 413)
        r = self.c.post("/api/anmelden", content=iter([b"{", b"}"]))   # ohne Längenangabe
        self.assertEqual(r.status_code, 413)
        # Datei-Seiten lassen mehr zu, lesen ohne Anmeldung aber gar nichts ein
        self.assertEqual(self.c.post("/api/leitung/unterlagen", content=b"x" * (1024 * 1024 + 1)).status_code, 401)

    def test_kopfzeilen(self):
        r = self.c.get("/auth/login")
        self.assertIn("frame-ancestors 'none'", r.headers["content-security-policy"])
        self.assertEqual(r.headers["x-frame-options"], "DENY")
        self.assertEqual(self.c.get("/einladung/x").headers["referrer-policy"], "no-referrer")

    def test_email_darf_kein_fremder_benutzername_sein(self):
        with db.engine().begin() as conn:
            if not conn.execute(db.konto.select().where(db.konto.c.benutzer == "opfer@firma.example")).first():
                konten.anlegen(conn, "Opfer", "opfer@firma.example")
        anmelden(self.c, "schutzma")
        r = self.c.post("/api/ich/zugang", json={"email": "Opfer@firma.example"})
        self.assertIn("gehört schon", r.json()["fehler"])

    def test_code_mit_sonderziffern(self):
        self.assertIsNone(konten.totp_pruefen(konten.totp_neu(), "²²²²²²"))


if __name__ == "__main__":
    unittest.main()
