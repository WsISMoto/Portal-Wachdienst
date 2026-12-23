# -*- coding: utf-8 -*-
"""Dienst über dem Arbeitszeit-Schnitt nur mit Zustimmung (app/arbeitszeit.py)."""
import datetime as dt
import json
import os
import tempfile
import unittest
from unittest import mock

_db = os.path.join(tempfile.mkdtemp(), "test_az.db")
os.environ.update(DATABASE_URL=f"sqlite:///{_db}", DEV_LOGIN="1", NC_URL="", NC_SERVICE_USER="", SMTP_HOST="")

from sqlalchemy import insert  # noqa: E402

from app import arbeitszeit as az, config, db, urlaub_aenderung  # noqa: E402

TAG = dt.date(2027, 1, 25)


def anfrage(aid, eid="az1", datum="2027-01-25", code="N2"):
    return json.dumps({"id": aid, "dienstplan_id": eid, "datum": datum, "code": code, "text": "Ø 8,36 Std."}).encode()


class Arbeitszeit(unittest.TestCase):
    def test_ablauf(self):
        with db.engine().begin() as conn:
            mid = conn.execute(insert(db.mitarbeiter).values(name="Anna", dienstplan_id="az1", personalnr="971", aktiv=True,
                                  soll_min_monat=0)).inserted_primary_key[0]
            conn.execute(insert(db.konto).values(name="Anna", benutzer="az_anna", email="az@x.de", ma_id=mid, aktiv=True, erstellt=db.now_utc()))
        dateien = {"a1": anfrage("a1"), "a1b": anfrage("a1"), "x": anfrage("x", eid="gibtsnicht"), "k": anfrage("k", datum="kaputt"), "j": b"{"}
        with mock.patch.object(az.nextcloud, "aktiv", return_value=True), \
                mock.patch.object(config, "NC_ORDNER_ZEITERFASSUNG", "Z"), \
                mock.patch.object(az.nextcloud, "ordner_liste", return_value=[{"name": k + ".json", "ordner": False} for k in dateien]), \
                mock.patch.object(az.nextcloud, "datei_lesen", side_effect=lambda p: (200, dateien[p.split("/")[-1][:-5]], "")):
            with db.engine().begin() as conn:
                mails, fertig = az.einlesen(conn)
        self.assertEqual([m[0] for m in mails], ["az@x.de"])
        self.assertEqual(len(fertig), 5)
        with db.engine().begin() as conn:
            offen = az.offen_fuer(conn, mid, TAG)
            self.assertEqual([(o["datum"], o["code"]) for o in offen], [(TAG, "N2")])
            self.assertEqual(az.offen_fuer(conn, mid, TAG + dt.timedelta(days=1)), [], "Dienst ist vorbei")
            self.assertFalse(az.antworten(conn, mid + 99, offen[0]["id"], "ja"), "fremde Anfrage")
            self.assertTrue(az.antworten(conn, mid, offen[0]["id"], "ja"))
            self.assertFalse(az.antworten(conn, mid, offen[0]["id"], "nein"), "nur einmal")
            self.assertEqual(az.zustimmung_daten(conn, TAG + dt.timedelta(days=300))["anfragen"],
                             [{"id": "a1", "dienstplan_id": "az1", "datum": "2027-01-25", "code": "N2", "antwort": "ja"}])
            self.assertEqual(az.zustimmung_daten(conn, TAG + dt.timedelta(days=400))["anfragen"], [])
            self.assertNotIn("a1", [a["id"] for a in urlaub_aenderung.zustimmung_daten(conn)["anfragen"]], "gibt keinen Urlaub frei")


if __name__ == "__main__":
    unittest.main()
