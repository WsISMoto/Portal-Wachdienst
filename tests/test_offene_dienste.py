# -*- coding: utf-8 -*-
"""Offene Dienste im Portal: melden, Leitung bestätigt (app/offene_dienste.py)."""
import datetime as dt
import json
import os
import tempfile
import unittest
from unittest import mock

_db = os.path.join(tempfile.mkdtemp(), "test_od.db")
os.environ.update(DATABASE_URL=f"sqlite:///{_db}", DEV_LOGIN="1", NC_URL="", NC_SERVICE_USER="", SMTP_HOST="")

from sqlalchemy import insert, select  # noqa: E402

from app import config, db, dienstplan, offene_dienste as od  # noqa: E402
from app.logik import Fehler  # noqa: E402

HEUTE = dt.date(2026, 12, 18)
TAG = dt.date(2026, 12, 21)
DATEN = {"employees": [{"id": "od1", "name": "Anna"}, {"id": "od2", "name": "Ben", "allowed": "T1"}, {"id": "od3", "name": "Cy"}],
         "shifts": [{"code": "S1", "name": "SD spät", "start": "14:00", "end": "22:00"}, {"code": "T1", "name": "TD", "start": "06:00", "end": "14:00"}],
         "plans": {"2026-12": {"od3": {"21": "T1"}}}, "month_shifts": {}, "absences": []}
DIENSTE = [{"datum": TAG, "code": "S1", "name": "SD spät", "start": dt.datetime(2026, 12, 21, 14), "ende": dt.datetime(2026, 12, 21, 22)}]


class OffeneDienste(unittest.TestCase):
    def test_ablauf(self):
        dienstplan.setze_testdaten(DATEN)
        with db.engine().begin() as conn:
            ids = {}
            for eid, n in (("od1", 981), ("od2", 982), ("od3", 983)):
                ids[eid] = conn.execute(
                    insert(db.mitarbeiter).values(name=eid, dienstplan_id=eid, personalnr=str(n), aktiv=True,
                                                  soll_min_monat=0)).inserted_primary_key[0]
            mas = {k: dict(conn.execute(select(db.mitarbeiter).where(db.mitarbeiter.c.id == v)).mappings().one()) for k, v in ids.items()}
            kw = dict(heute=HEUTE, dienste=DIENSTE, daten=DATEN)
            with mock.patch.object(od, "VORAUS_TAGE", 28), mock.patch.object(od, "_jetzt", return_value=dt.datetime(2026, 12, 18, 10, 0)):
                self.assertEqual([x["code"] for x in od.fuer_ma(conn, mas["od1"], **kw)], ["S1"])
                self.assertEqual(od.fuer_ma(conn, mas["od2"], **kw), [], "darf S1 nicht")
                self.assertEqual(od.fuer_ma(conn, mas["od3"], **kw), [], "ist an dem Tag schon eingeplant")
                gesperrt = [{**DIENSTE[0], "nicht": ["od1"]}]
                self.assertEqual(od.fuer_ma(conn, mas["od1"], **{**kw, "dienste": gesperrt}), [], "Arbeitszeit-Schnitt")
                with mock.patch.object(od, "lesen", return_value=DIENSTE), mock.patch.object(dienstplan, "laden", return_value=DATEN):
                    m = od.melden(conn, mas["od1"], TAG, "S1")
                    with self.assertRaises(Fehler):
                        od.melden(conn, mas["od1"], TAG, "S1")
                    with self.assertRaises(Fehler):
                        od.melden(conn, mas["od2"], TAG, "S1")
                    self.assertEqual(len(od.offene_meldungen(conn)), 1)
                    with mock.patch.object(od, "lesen", return_value=gesperrt), self.assertRaises(Fehler):
                        od.entscheiden(conn, m["id"], True, "Leitung")
                    eingetragen = []
                    with mock.patch.object(dienstplan, "abwesenheit_eintragen",
                                           side_effect=lambda e, c, v, b, absenz=True: eingetragen.append((e, c, v, absenz)) or "Dienstplan: eingetragen"):
                        status, info = od.entscheiden(conn, m["id"], True, "Leitung")
                    self.assertEqual(eingetragen, [("od1", "S1", TAG, False)])
                    self.assertEqual([(i[0] == ids["od1"], i[1]) for i in info], [(True, True)])
                    self.assertTrue(od.vergeben(conn, TAG, "S1"))
                    self.assertEqual(od.offene_meldungen(conn), [])
                    self.assertEqual(od.fuer_ma(conn, mas["od1"], **kw)[0]["meldung"]["status"], "bestaetigt")


if __name__ == "__main__":
    unittest.main()
