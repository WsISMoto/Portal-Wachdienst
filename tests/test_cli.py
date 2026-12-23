# -*- coding: utf-8 -*-
"""Kommandozeile: ein Mailfehler darf den neu angelegten Zugang nicht wieder verwerfen."""
import os
import sys
import tempfile
import unittest
from unittest import mock

os.environ.setdefault("DATABASE_URL", f"sqlite:///{os.path.join(tempfile.mkdtemp(), 'cli.db')}")

from sqlalchemy import select  # noqa: E402

from app import config, db, konten, mail  # noqa: E402


class Cli(unittest.TestCase):
    def test_einladen_trotz_mailfehler(self):
        with mock.patch.object(config, "SMTP_HOST", "smtp.test"), mock.patch.object(config, "SMTP_ABSENDER", "a@test"), \
                mock.patch.object(mail, "senden", side_effect=TimeoutError("timed out")), \
                mock.patch.object(sys, "argv", ["x", "einladen", "--name", "Test Leitung", "--benutzer", "cli.test",
                                                "--email", "t@test", "--rolle", "leitung"]):
            konten._cli()
        with db.engine().connect() as c:
            k = c.execute(select(db.konto).where(db.konto.c.benutzer == "cli.test")).mappings().first()
        self.assertIsNotNone(k)
        self.assertIsNotNone(k["token_hash"])

    def test_port_465_ist_ssl(self):
        with mock.patch.object(config, "SMTP_PORT", 465), mock.patch.object(config, "SMTP_SICHERHEIT", "starttls"):
            self.assertEqual(mail.sicherheit(), "ssl")
        self.assertIn("465", mail.tipp(TimeoutError("timed out")))


if __name__ == "__main__":
    unittest.main()
