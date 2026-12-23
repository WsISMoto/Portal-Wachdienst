# -*- coding: utf-8 -*-
"""Dienstplan veröffentlichen (Planung → Portal legt PDFs ab und mailt), Einzelzeiten, Sichtbarkeit."""
import datetime as dt
import json
import os
import tempfile
import unittest
from unittest import mock

_db = os.path.join(tempfile.mkdtemp(), "test_v.db")
os.environ.update(DATABASE_URL=f"sqlite:///{_db}", DEV_LOGIN="1", NC_URL="", NC_SERVICE_USER="", SMTP_HOST="")

from sqlalchemy import insert  # noqa: E402

from app import db, dienstplan, plan_veroeffentlichen as pv  # noqa: E402

heute = dt.date.today()
NAECHSTER = f"{heute.year + heute.month // 12}-{heute.month % 12 + 1:02d}"
JETZT = f"{heute.year}-{heute.month:02d}"
PLAN = {"employees": [{"id": "v1", "name": "Anna Schmidt"}, {"id": "v2", "name": "Bernd Bauer"}],
        "shifts": [{"code": "N1", "name": "Nacht", "start": "21:00", "end": "06:00", "color": "#9DC3E6"},
                   {"code": "U", "name": "Urlaub", "start": "", "end": ""}],
        "plans": {NAECHSTER: {"v1": {"1": "N1", "2": "N1"}}, JETZT: {"v1": {"1": "N1"}}},
        "day_times": {NAECHSTER: {"v1": {"2": {"code": "N1", "start": "21:00", "end": "08:00"}}}},
        "month_shifts": {}, "absences": []}


class Veroeffentlichen(unittest.TestCase):
    def test_sichtbarkeit_und_einzelzeit(self):
        y, m = (int(x) for x in NAECHSTER.split("-"))
        d = dict(PLAN)
        self.assertIsNone(dienstplan.eintrag(d, "v1", dt.date(y, m, 1)), "künftiger Monat ohne Freigabe unsichtbar")
        self.assertIsNotNone(dienstplan.eintrag(d, "v1", dt.date(y, m, 1), nur_veroeffentlicht=False))
        jy, jm = (int(x) for x in JETZT.split("-"))
        self.assertIsNotNone(dienstplan.eintrag(d, "v1", dt.date(jy, jm, 1)), "laufender Monat immer sichtbar")
        d = dict(PLAN, published={NAECHSTER: {"zeit": "2026-12-01T10:00:00Z", "von": "RR", "versendet": False}})
        e = dienstplan.eintrag(d, "v1", dt.date(y, m, 2))
        self.assertEqual((e["ende"] - e["start"]).total_seconds() / 3600, 11, "Einzelzeit 21–08 zählt")
        self.assertEqual(dienstplan.eintrag(d, "v1", dt.date(y, m, 1))["ende"].hour, 6)

    def test_pdfs_und_mails(self):
        db.reset_engine()
        daten = dict(PLAN, published={NAECHSTER: {"zeit": "2026-12-01T10:00:00Z", "von": "RR", "versendet": False},
                                      JETZT: {"zeit": "x", "versendet": True}})
        dateien = {}
        with db.engine().begin() as conn:
            conn.execute(insert(db.mitarbeiter).values(name="Anna Veröff", dienstplan_id="v1", aktiv=True))
            ma = conn.execute(db.mitarbeiter.select().where(db.mitarbeiter.c.dienstplan_id == "v1")).first()
            conn.execute(insert(db.konto).values(benutzer="anna_veroeff", name="Anna", ma_id=ma.id, email="anna.v@example.org", aktiv=True, erstellt=db.now_utc(),
                                                 rolle="mitarbeiter"))
        with mock.patch.object(pv.nextcloud, "aktiv", return_value=True), \
                mock.patch.object(pv.nextcloud, "ordner_anlegen"), \
                mock.patch.object(pv.nextcloud, "datei_lesen", side_effect=lambda p, *a: (404, None, None)), \
                mock.patch.object(pv.nextcloud, "datei_hochladen", side_effect=lambda p, b, t="": dateien.__setitem__(p, b)), \
                mock.patch.object(pv.mail, "aktiv", return_value=True), \
                mock.patch.object(pv.mail, "senden") as senden:
            with db.engine().begin() as conn:
                self.assertEqual(pv.pdfs_erzeugen(conn, daten), 1, "nur der App-Monat, nicht der vom PC versendete")
                self.assertEqual(pv.pdfs_erzeugen(conn, daten), 0, "nur einmal je Freigabe")
                self.assertEqual(pv.mails_senden(conn, daten), 1)
                self.assertEqual(pv.mails_senden(conn, daten), 0, "Mail nur einmal")
        namen = sorted(p.rsplit("/", 1)[-1] for p in dateien)
        self.assertEqual(namen, sorted([f"v1_{NAECHSTER}.pdf", f"Gesamtplan_{NAECHSTER}.pdf", "index.json"]))
        index = json.loads(next(b for p, b in dateien.items() if p.endswith("index.json")))
        self.assertEqual(index["mitarbeiter"]["v1"]["datei"], f"v1_{NAECHSTER}.pdf")
        self.assertTrue(all(b[:4] == b"%PDF" for p, b in dateien.items() if p.endswith(".pdf")))
        self.assertEqual(senden.call_args[0][0], ["anna.v@example.org"])


if __name__ == "__main__":
    unittest.main()
