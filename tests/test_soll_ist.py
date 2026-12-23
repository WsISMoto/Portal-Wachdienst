# -*- coding: utf-8 -*-
"""Soll/Ist für Dienstplan Wachdienst über die Nextcloud (app/soll_ist.py)."""
import datetime as dt
import json
import os
import tempfile
import unittest
from unittest import mock

_db = os.path.join(tempfile.mkdtemp(), "test_si.db")
os.environ.update(DATABASE_URL=f"sqlite:///{_db}", DEV_LOGIN="1", NC_URL="", NC_SERVICE_USER="", SMTP_HOST="")

from sqlalchemy import insert  # noqa: E402

from app import config, db, dienstplan, soll_ist  # noqa: E402

PLAN = {"employees": [{"id": "s1", "name": "Anna Soll"}],
        "shifts": [{"code": "F", "name": "Früh", "start": "06:00", "end": "14:00"}],
        "plans": {"2026-12": {"s1": {"1": "F", "2": "F"}}}, "month_shifts": {}, "absences": []}


def utc(*a):
    return dt.datetime(*a, tzinfo=dt.timezone.utc)


class SollIst(unittest.TestCase):
    def test_ablegen(self):
        db.reset_engine()
        dienstplan.setze_testdaten(PLAN)
        with db.engine().begin() as conn:
            mid = conn.execute(insert(db.mitarbeiter).values(name="Anna Soll", dienstplan_id="s1", personalnr="17",
                                                             aktiv=True, soll_min_monat=0)).inserted_primary_key[0]
            conn.execute(insert(db.antrag).values(ma_id=mid, art="urlaub", von=dt.date(2026, 12, 28), bis=dt.date(2026, 12, 30),
                                                  status="offen", erstellt=utc(2026, 12, 10)))
            conn.execute(insert(db.antrag).values(ma_id=mid, art="urlaub", von=dt.date(2026, 12, 7), bis=dt.date(2026, 12, 8),
                                                  status="genehmigt", erstellt=utc(2026, 12, 1)))
            for t, art in ((utc(2026, 12, 1, 5, 0), "kommen"), (utc(2026, 12, 1, 13, 0), "gehen")):
                conn.execute(insert(db.buchung).values(ma_id=mid, zeit=t, art=art, quelle="web", erstellt=t,
                                                       storniert=False))
        dateien = {}
        with mock.patch.object(soll_ist.nextcloud, "aktiv", return_value=True), \
                mock.patch.object(soll_ist.nextcloud, "datei_hochladen",
                                  side_effect=lambda p, b, t="": dateien.__setitem__(p, b)), \
                mock.patch.object(config, "NC_ORDNER_DIENSTPLAN", "Dienstplan-Wachdienst"), \
                mock.patch.object(config, "NC_ORDNER_ZEITERFASSUNG", "Portal-Wachdienst/Zeiterfassung"), \
                mock.patch.object(config, "NC_ORDNER_UNTERLAGEN_EINGANG", "Portal-Wachdienst/Unterlagen-Eingang"):
            soll_ist._zuletzt.clear()
            with db.engine().begin() as conn:
                self.assertEqual(soll_ist.ablegen(conn, heute=dt.date(2026, 12, 15)), 6)
                self.assertEqual(soll_ist.ablegen(conn, heute=dt.date(2026, 12, 15)), 0, "unverändert = nichts")
        self.assertEqual(sorted(dateien), ["Dienstplan-Wachdienst/portal.json",
                                           "Portal-Wachdienst/Zeiterfassung/Antraege/arbeitszeit-zustimmung.json",
                                           "Portal-Wachdienst/Zeiterfassung/Antraege/offen.json",
                                           "Portal-Wachdienst/Zeiterfassung/Antraege/zustimmung.json",
                                           "Portal-Wachdienst/Zeiterfassung/Soll-Ist/2026-11.json",
                                           "Portal-Wachdienst/Zeiterfassung/Soll-Ist/2026-12.json"])
        zeiger = json.loads(dateien["Dienstplan-Wachdienst/portal.json"])
        self.assertEqual(zeiger, {"format": 1, "soll_ist": "../Portal-Wachdienst/Zeiterfassung/Soll-Ist",
                                  "antraege": "../Portal-Wachdienst/Zeiterfassung/Antraege",
                                  "unterlagen_eingang": "../Portal-Wachdienst/Unterlagen-Eingang"})
        offen = json.loads(dateien["Portal-Wachdienst/Zeiterfassung/Antraege/offen.json"])
        self.assertEqual(offen["antraege"], [{"dienstplan_id": "s1", "art": "urlaub", "von": "2026-12-28", "bis": "2026-12-30"}])
        dez = json.loads(dateien["Portal-Wachdienst/Zeiterfassung/Soll-Ist/2026-12.json"])
        self.assertEqual((dez["format"], dez["monat"], dez["abgeschlossen"]), (1, "2026-12", False))
        a = next(m for m in dez["mitarbeiter"] if m["dienstplan_id"] == "s1")
        # Soll: 2 × 8 h (brutto wie das Ist, dienstplan.soll_minuten)
        self.assertEqual((a["personalnr"], a["soll"], a["soll_quelle"], a["ist"]), ("17", 960, "dienstplan", 480))
        self.assertEqual(a["saldo"], -480)
        self.assertEqual(len(a["schichten"]), 1)
        s = a["schichten"][0]
        self.assertEqual((s["start"], s["ende"], s["arbeit"]), ("2026-12-01T06:00", "2026-12-01T14:00", 480))
        self.assertFalse(any("Pause" in h for h in s["hinweise"]))


if __name__ == "__main__":
    unittest.main()
