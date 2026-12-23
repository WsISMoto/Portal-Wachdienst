# -*- coding: utf-8 -*-
"""Antragsarten aus der .env und Mail-Versand (SMTP gemockt)."""
import os
import unittest
from unittest import mock

os.environ.setdefault("DATABASE_URL", "sqlite://")

from app import config, mail  # noqa: E402


class Arten(unittest.TestCase):
    def arten(self, env):
        alt = {k: v for k, v in os.environ.items() if k.startswith("CODE_") or k == "ANTRAG_ARTEN"}
        with mock.patch.dict(os.environ, env):
            for k in alt:
                if k not in env:
                    del os.environ[k]
            return config._antrag_arten()

    def test_aus_code_zeilen(self):
        a = self.arten({"CODE_SONSTIGES": "", "CODE_FREI": "F", "CODE_KRANK": "k", "CODE_URLAUB": "U"})
        self.assertEqual(list(a), ["urlaub", "krank", "frei", "sonstiges"])
        self.assertEqual(a["frei"], "Frei")

    def test_ausdruecklich(self):
        a = self.arten({"ANTRAG_ARTEN": "Urlaub, krank, frei=Freier Tag, Überstunden"})
        self.assertEqual(a, {"urlaub": "Urlaub", "krank": "Krank", "frei": "Freier Tag",
                             "ueberstunden": "Überstunden"})

    def test_standard(self):
        self.assertEqual(list(self.arten({})), ["urlaub", "krank", "abbau", "sonstiges"])


class Mail(unittest.TestCase):
    def setUp(self):
        p = mock.patch.multiple(config, SMTP_HOST="smtp.test", SMTP_PORT=587, SMTP_SICHERHEIT="starttls",
                                SMTP_USER="portal@test", SMTP_PASSWORT="x", SMTP_ABSENDER="portal@test",
                                MAIL_ANTRAEGE=["chef@test", "buero@test"], MAIL_KRANK=["lohn@test", "Chef@test"])
        p.start()
        self.addCleanup(p.stop)

    def test_empfaenger(self):
        self.assertEqual(mail.empfaenger_fuer("urlaub"), ["chef@test", "buero@test"])
        self.assertEqual(mail.empfaenger_fuer("krank"), ["chef@test", "buero@test", "lohn@test"])
        # Leitungs-Adressen kommen dazu, doppelte nur einmal
        self.assertEqual(mail.empfaenger_fuer("frei", ["CHEF@test", "leitung@test"]),
                         ["chef@test", "buero@test", "leitung@test"])
        with mock.patch.object(config, "SMTP_HOST", ""):
            self.assertEqual(mail.empfaenger_fuer("krank"), [])

    def test_senden(self):
        with mock.patch("smtplib.SMTP") as smtp:
            self.assertTrue(mail.senden(["a@test", "b@test"], "Neuer Antrag", "Text"))
        s = smtp.return_value
        s.starttls.assert_called_once()
        s.login.assert_called_once_with("portal@test", "x")
        msg = s.send_message.call_args[0][0]
        self.assertEqual(s.send_message.call_args[1]["to_addrs"], ["a@test", "b@test"])
        self.assertEqual(msg["Subject"], "Neuer Antrag")


if __name__ == "__main__":
    unittest.main()
