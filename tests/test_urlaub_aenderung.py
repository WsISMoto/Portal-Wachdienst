# -*- coding: utf-8 -*-
"""Änderung an genehmigtem Urlaub nur mit Zustimmung (app/urlaub_aenderung.py)."""
import datetime as dt
import json
import os
import tempfile
import unittest
from unittest import mock

_db = os.path.join(tempfile.mkdtemp(), "test_ua.db")
os.environ.update(DATABASE_URL=f"sqlite:///{_db}", DEV_LOGIN="1", NC_URL="", NC_SERVICE_USER="", SMTP_HOST="")

from sqlalchemy import insert, select  # noqa: E402

from app import config, db, urlaub_aenderung as ua  # noqa: E402


def anfrage(aid, eid="ua1", von="2026-12-21", bis="2026-12-23"):
    return json.dumps({"id": aid, "dienstplan_id": eid, "von": von, "bis": bis, "grund": "Schulung"}).encode()


class UrlaubAenderung(unittest.TestCase):
    def test_ablauf(self):
        
        with db.engine().begin() as conn:
            mid = conn.execute(insert(db.mitarbeiter).values(name="Anna", dienstplan_id="ua1", personalnr="991", aktiv=True,
                                  soll_min_monat=0)).inserted_primary_key[0]
            conn.execute(insert(db.konto).values(name="Anna", benutzer="ua_anna", email="anna@x.de", ma_id=mid, aktiv=True, erstellt=db.now_utc()))
        dateien = {"a1": anfrage("a1"), "a1b": anfrage("a1"), "x": anfrage("x", eid="gibtsnicht"), "k": anfrage("k", bis="2026-12-01")}
        geloescht = []
        with mock.patch.object(ua.nextcloud, "aktiv", return_value=True), \
                mock.patch.object(config, "NC_ORDNER_ZEITERFASSUNG", "Z"), \
                mock.patch.object(ua.nextcloud, "ordner_liste", return_value=[{"name": k + ".json", "ordner": False} for k in dateien]), \
                mock.patch.object(ua.nextcloud, "datei_lesen", side_effect=lambda p: (200, dateien[p.split("/")[-1][:-5]], "")), \
                mock.patch.object(ua.nextcloud, "datei_loeschen", side_effect=geloescht.append):
            with db.engine().begin() as conn:
                mails, fertig = ua.einlesen(conn)
        self.assertEqual(len(mails), 1)           # doppelte Id, unbekannter MA und bis<von: keine weitere Anfrage
        self.assertEqual(mails[0][0], "anna@x.de")
        self.assertEqual((len(fertig), geloescht), (4, []), "gelöscht wird erst nach dem Commit")
        with db.engine().begin() as conn:
            offen = ua.offen_fuer(conn, mid)
            self.assertEqual(len(offen), 1)
            self.assertFalse(ua.antworten(conn, mid + 99, offen[0]["id"], "ja"), "fremde Anfrage")
            self.assertEqual(ua.zustimmung_daten(conn)["anfragen"][0]["antwort"], "offen")
            self.assertTrue(ua.antworten(conn, mid, offen[0]["id"], "ja"))
            self.assertFalse(ua.antworten(conn, mid, offen[0]["id"], "nein"), "nur einmal")
            d = ua.zustimmung_daten(conn)
            self.assertEqual(d["anfragen"], [{"id": "a1", "dienstplan_id": "ua1", "von": "2026-12-21", "bis": "2026-12-23",
                                              "antwort": "ja"}])
            self.assertEqual(ua.zustimmung_daten(conn, db.now_utc() + dt.timedelta(days=40))["anfragen"], [], "nach 30 Tagen weg")


if __name__ == "__main__":
    unittest.main()
