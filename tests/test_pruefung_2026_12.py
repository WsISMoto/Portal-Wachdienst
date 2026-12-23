# -*- coding: utf-8 -*-
"""Nachweise zu den Funden der Prüfung vom 20.12.2026 (Urlaubskonto, offene Dienste, Ordner löschen)."""
import datetime as dt
import os
import tempfile
import unittest
from unittest import mock

_db = os.path.join(tempfile.mkdtemp(), "test_pruefung.db")
os.environ.update(DATABASE_URL=f"sqlite:///{_db}", DEV_LOGIN="1", NC_URL="", NC_SERVICE_USER="", SMTP_HOST="")

from sqlalchemy import insert, select  # noqa: E402

from app import db, nextcloud, offene_dienste as od, unterlagen, urlaub  # noqa: E402


def ma_anlegen(conn, **werte):
    mid = conn.execute(insert(db.mitarbeiter).values(aktiv=True, **werte)).inserted_primary_key[0]
    return dict(conn.execute(select(db.mitarbeiter).where(db.mitarbeiter.c.id == mid)).mappings().one())


class Pruefung(unittest.TestCase):
    def test_anspruch_zuletzt_eingetragener_gilt(self):
        v = [(dt.date(2000, 1, 1), 28.0), (dt.date(2027, 1, 1), 30.0), (dt.date(2027, 1, 1), 28.0)]
        self.assertEqual(urlaub.voll_anspruch({"urlaub_tage_jahr": 28}, 2027, v), 28)

    def test_verteilen(self):
        self.assertEqual(sum(t for _, t in urlaub._verteilen(dt.date(2027, 3, 30), dt.date(2027, 4, 14), 10, 5)), 10)
        self.assertEqual(urlaub._verteilen(dt.date(2027, 1, 4), None, 2.5), [(dt.date(2027, 1, 4), 2.5)])
        x = urlaub._verteilen(dt.date(2026, 12, 30), dt.date(2027, 1, 2), 4)
        self.assertEqual([t for _, t in x], [1, 1, 1, 1])

    def test_uebertrag_nur_bis_stichtag(self):
        with db.engine().begin() as conn:
            ma = ma_anlegen(conn, name="C", tage_woche=5, urlaub_tage_jahr=30)
            for art, von, bis in (("uebertrag", dt.date(2027, 1, 1), None), ("genommen", dt.date(2027, 3, 30), dt.date(2027, 4, 14))):
                conn.execute(insert(db.urlaub_eintrag).values(ma_id=ma["id"], datum=von, bis=bis, art=art, tage=10, erstellt=db.now_utc()))
            k = urlaub.konto(conn, ma, 2027, dt.date(2027, 5, 1))
        self.assertEqual((k["genommen"], k["uebertrag_genommen"], k["verfallen"]), (10, 2, 8))   # nur 30. und 31.03.

    def test_dienst_nach_ausfall_wieder_offen(self):
        tag, soll = dt.date(2027, 2, 10), {"code": "S1", "name": "S", "start": "14:00", "end": "22:00", "soll": "1"}

        def daten(plan):
            return {"employees": [], "shifts": [soll, {"code": "K", "name": "Krank"}], "plans": {"2027-02": plan}, "month_shifts": {}}
        with db.engine().begin() as conn:
            a = ma_anlegen(conn, name="A", dienstplan_id="pa")
            self.assertFalse(od.vergeben(conn, tag, "S1", daten({})))
            conn.execute(insert(db.dienst_meldung).values(
                ma_id=a["id"], datum=tag, code="S1", name="S", start=dt.datetime(2027, 2, 10, 14), ende=dt.datetime(2027, 2, 10, 22),
                status="bestaetigt", erstellt=db.now_utc(), am=db.now_utc()))
            self.assertTrue(od.vergeben(conn, tag, "S1", daten({})), "gerade bestätigt, noch nicht im Plan")
            with mock.patch.object(od, "UEBERGABE", dt.timedelta(0)):
                self.assertTrue(od.vergeben(conn, tag, "S1", daten({"pa": {"10": "S1"}})), "besetzt, Liste nur veraltet")
                self.assertFalse(od.vergeben(conn, tag, "S1", daten({"pa": {"10": "K"}})), "A ist krank: wieder offen")
                soll["soll"] = "2"
                self.assertFalse(od.vergeben(conn, tag, "S1", daten({"pa": {"10": "S1"}})), "es fehlt noch jemand")

    def test_ordner_bleibt_bei_serverfehler(self):
        for status, geloescht in ((503, []), (404, [])):
            weg = []
            with mock.patch.object(nextcloud, "_svc", return_value=mock.Mock(status_code=status, content=b"")), \
                    mock.patch.object(nextcloud, "datei_loeschen", side_effect=weg.append):
                unterlagen._leere_ordner_loeschen("Ein", "4711")
            self.assertEqual(weg, geloescht)


if __name__ == "__main__":
    unittest.main()
