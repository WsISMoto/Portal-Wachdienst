# -*- coding: utf-8 -*-
"""Knopf „Pause“: beginnt/beendet eine Pause im Dienst, die Dauer wird abgezogen, geprüft wird nichts."""
import datetime as dt
import unittest

from sqlalchemy import insert, select

from tests import test_api  # noqa: F401  (richtet die Test-Datenbank ein)
from app import db, logik


class Pause(unittest.TestCase):
    def neu(self, c, nr):
        mid = c.execute(insert(db.mitarbeiter).values(name="Pia Pause", personalnr=nr, aktiv=True,
                                                      soll_min_monat=0)).inserted_primary_key[0]
        return dict(c.execute(select(db.mitarbeiter).where(db.mitarbeiter.c.id == mid)).mappings().first())

    def buchen(self, c, ma, minuten_her, art):
        t = db.now_utc() - dt.timedelta(minutes=minuten_her)
        c.execute(insert(db.buchung).values(ma_id=ma["id"], zeit=t, art=art, quelle="web", erstellt=t, storniert=False))

    def test_pause_nur_im_dienst(self):
        with db.engine().connect() as c:
            ma = self.neu(c, "99001")
            c.commit()
            with self.assertRaisesRegex(logik.Fehler, "nur während des Dienstes"):
                logik.stempeln(c, ma, "pause", "web")

    def test_pause_beginnen_und_beenden(self):
        with db.engine().connect() as c:
            ma = self.neu(c, "99002")
            self.buchen(c, ma, 180, "kommen")
            c.commit()
            r = logik.stempeln(c, ma, "pause", "web")
            self.assertEqual(r["art"], "pause_start")
            self.assertEqual(logik.zustand(logik.letzte_buchung(c, ma["id"])), "pause")
            self.assertEqual(logik.status(c, ma)["status"], "pause")

    def test_pause_beenden_und_abziehen(self):
        with db.engine().connect() as c:
            ma = self.neu(c, "99003")
            self.buchen(c, ma, 180, "kommen")
            self.buchen(c, ma, 90, "pause_start")
            c.commit()
            self.assertEqual(logik.stempeln(c, ma, "pause", "web")["art"], "pause_ende")
            self.assertEqual(logik.zustand(logik.letzte_buchung(c, ma["id"])), "da")

    def test_keine_pruefung_und_abzug(self):
        from app import zeit
        t = dt.datetime(2026, 11, 2, tzinfo=dt.timezone.utc)

        def b(i, h, m, art):
            return {"id": i, "zeit": t + dt.timedelta(hours=h, minutes=m), "art": art, "quelle": "web"}
        ohne = zeit.pruefen(zeit.schichten([b(1, 5, 0, "kommen"), b(2, 16, 0, "gehen")]))
        mit = zeit.pruefen(zeit.schichten([b(1, 5, 0, "kommen"), b(2, 9, 0, "pause_start"), b(3, 9, 10, "pause_ende"),
                                           b(4, 16, 0, "gehen")]))
        self.assertEqual(ohne[0]["werte"]["arbeit"], 660)   # 11 Std. ohne Pause: keine Pausenmeldung
        self.assertFalse(any("Pause" in h for h in ohne[0]["hinweise"] + mit[0]["hinweise"]))
        self.assertEqual(mit[0]["werte"]["arbeit"], 650)    # 10 Minuten Pause werden abgezogen


if __name__ == "__main__":
    unittest.main()
