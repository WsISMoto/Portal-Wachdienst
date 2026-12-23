# -*- coding: utf-8 -*-
"""Vergessenes Stempeln: Erinnerungs-Mail und Direktkorrektur mit der Dienstplan-Zeit (ohne Bestätigung der Leitung)."""
import datetime as dt
import unittest
from unittest import mock

from sqlalchemy import delete, insert, select

from tests import test_api  # noqa: F401  (richtet die Test-Datenbank ein)
from app import db, dienstplan, logik, main
from app.logik import Fehler

TZ = logik.TZ
UTC = dt.timezone.utc
TAG = dt.date(2026, 12, 7)   # Montag, Dienst T 06:00–14:00 (Berlin)


def plan():
    return {"shifts": [{"code": "T", "name": "Tag", "start": "06:00", "end": "14:00"}],
            "employees": [{"id": "e77", "name": "Plan Test"}],
            "plans": {"2026-12": {"e77": {"7": "T"}}}}


def um(stunde, minute):
    return dt.datetime.combine(TAG, dt.time(stunde, minute), TZ).astimezone(UTC)


class PlanStempeln(unittest.TestCase):
    def setUp(self):
        with db.engine().begin() as c:
            self.ma_id = c.execute(select(db.mitarbeiter.c.id).where(db.mitarbeiter.c.personalnr == "77001")).scalar()
            if not self.ma_id:
                self.ma_id = c.execute(insert(db.mitarbeiter).values(
                    name="Plan Test", personalnr="77001", aktiv=True, soll_min_monat=0,
                    dienstplan_id="e77")).inserted_primary_key[0]
            c.execute(delete(db.buchung).where(db.buchung.c.ma_id == self.ma_id))
            c.execute(delete(db.erledigt).where(db.erledigt.c.schluessel.like(f"stempel-kommen-{self.ma_id}-%")))
        p = mock.patch.object(dienstplan, "veroeffentlicht", return_value=True)
        p.start()
        self.addCleanup(p.stop)

    def ma(self, c):
        return c.execute(select(db.mitarbeiter).where(db.mitarbeiter.c.id == self.ma_id)).mappings().first()

    def buchungen(self, c):
        return [(b["art"], b["zeit"], b["quelle"]) for b in c.execute(
            select(db.buchung).where(db.buchung.c.ma_id == self.ma_id, db.buchung.c.storniert.is_not(True))
            .order_by(db.buchung.c.zeit)).mappings()]

    def jetzt(self, t):
        return mock.patch.object(logik, "now_utc", return_value=t)

    def test_kommen_bucht_dienstbeginn(self):
        with self.jetzt(um(6, 25)), db.engine().begin() as c:
            v = logik.plan_stempeln(c, self.ma(c), "kommen", plan())   # nur Vorschlag
            self.assertEqual(v["zeit"], um(6, 0))
            self.assertEqual(self.buchungen(c), [])
            logik.plan_stempeln(c, self.ma(c), "kommen", plan(), buchen=True)
            b = self.buchungen(c)
        self.assertEqual([(a, q) for a, _, q in b], [("kommen", "plan")])
        self.assertEqual(db.as_utc(b[0][1]), um(6, 0))

    def test_kommen_nicht_doppelt_und_nicht_ausserhalb(self):
        with self.jetzt(um(6, 25)), db.engine().begin() as c:
            logik.plan_stempeln(c, self.ma(c), "kommen", plan(), buchen=True)
            with self.assertRaises(Fehler):   # schon eingestempelt
                logik.plan_stempeln(c, self.ma(c), "kommen", plan(), buchen=True)
        with self.jetzt(um(15, 0)), db.engine().begin() as c:   # Dienst vorbei → nur noch Nachtrag mit Freigabe
            c.execute(delete(db.buchung).where(db.buchung.c.ma_id == self.ma_id))
            with self.assertRaises(Fehler):
                logik.plan_stempeln(c, self.ma(c), "kommen", plan(), buchen=True)
        with self.jetzt(um(6, 25)), db.engine().begin() as c:   # kein Dienst im Plan
            with self.assertRaises(Fehler):
                logik.plan_stempeln(c, self.ma(c), "kommen", {"shifts": [], "plans": {}})

    def test_gehen_bucht_dienstende(self):
        with db.engine().begin() as c:
            c.execute(insert(db.buchung).values(ma_id=self.ma_id, zeit=um(6, 2), art="kommen", quelle="web",
                                                erstellt=um(6, 2), storniert=False))
        with self.jetzt(um(14, 40)), db.engine().begin() as c:
            logik.plan_stempeln(c, self.ma(c), "gehen", plan(), buchen=True)
            b = self.buchungen(c)
        self.assertEqual([(a, q) for a, _, q in b], [("kommen", "web"), ("gehen", "plan")])
        self.assertEqual(db.as_utc(b[1][1]), um(14, 0))

    def test_gehen_nicht_vor_dienstende(self):
        with db.engine().begin() as c:
            c.execute(insert(db.buchung).values(ma_id=self.ma_id, zeit=um(6, 2), art="kommen", quelle="web",
                                                erstellt=um(6, 2), storniert=False))
        with self.jetzt(um(13, 0)), db.engine().begin() as c:
            with self.assertRaises(Fehler):
                logik.plan_stempeln(c, self.ma(c), "gehen", plan(), buchen=True)

    def test_erinnerung_kommen_einmal(self):
        sent = []
        with mock.patch.object(main.mail, "aktiv", return_value=True), \
                mock.patch.object(main.mail, "senden", side_effect=lambda an, b, t: sent.append((an, b, t)) or True), \
                mock.patch.object(main, "ma_emails", return_value=["a@b.de"]), \
                mock.patch.object(main, "now_utc", return_value=um(6, 5)):
            main._stempel_erinnern(plan())
            self.assertEqual(sent, [])   # erst 10 Min nach Beginn
        with mock.patch.object(main.mail, "aktiv", return_value=True), \
                mock.patch.object(main.mail, "senden", side_effect=lambda an, b, t: sent.append((an, b, t)) or True), \
                mock.patch.object(main, "ma_emails", return_value=["a@b.de"]), \
                mock.patch.object(main, "now_utc", return_value=um(6, 12)):
            main._stempel_erinnern(plan())
            main._stempel_erinnern(plan())   # zweiter Lauf: keine zweite Mail
        self.assertEqual(len(sent), 1)
        self.assertIn("plan=kommen", sent[0][2])

    def test_keine_erinnerung_wenn_eingestempelt(self):
        with db.engine().begin() as c:
            c.execute(insert(db.buchung).values(ma_id=self.ma_id, zeit=um(5, 58), art="kommen", quelle="web",
                                                erstellt=um(5, 58), storniert=False))
        sent = []
        with mock.patch.object(main.mail, "aktiv", return_value=True), \
                mock.patch.object(main.mail, "senden", side_effect=lambda *a: sent.append(a) or True), \
                mock.patch.object(main, "ma_emails", return_value=["a@b.de"]), \
                mock.patch.object(main, "now_utc", return_value=um(6, 20)):
            main._stempel_erinnern(plan())
        self.assertEqual(sent, [])


if __name__ == "__main__":
    unittest.main()
