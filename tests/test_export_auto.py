# -*- coding: utf-8 -*-
"""Lohn-Export: CSV-Inhalt, Monatswechsel, Pausen und automatischer Export zu festen Terminen."""
import csv
import datetime as dt
import io
import unittest
import zipfile
from unittest import mock

from sqlalchemy import insert

from tests import test_api  # noqa: F401  (richtet die Test-Datenbank und .env-Werte ein)
from app import config, db, export, logik, main

TZ = export.TZ


def t(*a):
    return dt.datetime(*a, tzinfo=TZ)


def lesen(inhalt, trenner=";"):
    return list(csv.DictReader(io.StringIO(inhalt.decode("utf-8-sig")), delimiter=trenner))


class Inhalt(unittest.TestCase):
    def setUp(self):
        db.reset_engine()
        self.conn = db.engine().connect()
        self.addCleanup(self.conn.close)   # ohne Commit: alles wird zurückgerollt

    def ma(self, name, nr, *schichten):
        mid = self.conn.execute(insert(db.mitarbeiter).values(name=name, personalnr=nr, aktiv=True, soll_min_monat=0)
                                ).inserted_primary_key[0]
        for a, b in schichten:
            for zeit, art in ((a, "kommen"), (b, "gehen")):
                self.conn.execute(insert(db.buchung).values(ma_id=mid, zeit=zeit.astimezone(dt.timezone.utc), art=art, quelle="web",
                                                            erstellt=db.now_utc(), storniert=False))
        return mid

    def export(self, mid, j, m):
        zeilen = [z for z in logik.monatsbericht(self.conn, j, m)[0] if z["ma_id"] == mid]
        d = dict(export.export_dateien(self.conn, j, m, zeilen))
        return lesen(d[f"Monatssummen_{j}-{m:02d}.csv"])[0], lesen(d[f"Schichten_{j}-{m:02d}.csv"]), d

    def test_pflichtpause(self):
        self.assertEqual([export.pflichtpause(x) for x in (360, 370, 390, 480, 540, 570, 580, 585, 720)],
                         [0, 10, 30, 30, 30, 30, 40, 45, 45])

    def test_monatswechsel_summe_gleich(self):
        mid = self.ma("Nils Nacht", "31", (t(2028, 5, 31, 22), t(2028, 6, 1, 6)), (t(2028, 6, 3, 7), t(2028, 6, 3, 12)))
        mai, s_mai, _ = self.export(mid, 2028, 5)
        juni, s_juni, _ = self.export(mid, 2028, 6)
        self.assertEqual([(s["Von"], s["Bis"], s["Stunden brutto"]) for s in s_mai], [("22:00", "00:00", "2,00")])
        self.assertEqual([(s["Datum"], s["Von"], s["Bis"]) for s in s_juni],
                         [("01.06.2028", "00:00", "06:00"), ("03.06.2028", "07:00", "12:00")])
        zahl = lambda x: float(x.replace(",", "."))
        for spalte in ("Stunden brutto", "Pause (gesetzlich)", "Stunden netto", "Nacht", "Sonntag", "Feiertag"):
            for summe, einzeln in ((mai, s_mai), (juni, s_juni)):
                self.assertAlmostEqual(zahl(summe[spalte]), sum(zahl(s[spalte]) for s in einzeln), delta=0.011, msg=spalte)
        # 8 Std. mit 30 Min. Pause, auf beide Monate verteilt
        self.assertAlmostEqual(zahl(mai["Pause (gesetzlich)"]) + zahl(juni["Pause (gesetzlich)"]), 0.5, delta=0.011)

    def test_format_und_spalten(self):
        mid = self.ma("=1+1", "32", (t(2028, 7, 3, 6), t(2028, 7, 3, 14)))
        with mock.patch.multiple(config, EXPORT_SPALTEN_MONAT=["name", "netto", "quatsch"], EXPORT_TRENNZEICHEN="tab",
                                 EXPORT_ZEITFORMAT="hhmm", LOHNARTEN={"netto": "200", "nacht": "300"}):
            _, _, d = self.export(mid, 2028, 7)
        self.assertEqual(d["Monatssummen_2028-07.csv"].decode("utf-8-sig"), "Name\tStunden netto\r\n'=1+1\t7:30\r\n")
        self.assertEqual(d["Lohnarten_2028-07.csv"].decode(), "2028\t7\t32\t200\t7:30\r\n")
        self.assertIn("quatsch", d["HINWEIS.txt"].decode("utf-8-sig"))

    def test_urlaub_stundenlohn_eigene_spalte(self):
        z = {"ma_id": 0, "name": "Anna Schmidt", "personalnr": "17", "ist": 120, "soll": 0, "saldo": None, "schichten": 1,
             "hinweise": [], "urlaub_krank_std": 10.36}
        s = export.monatssumme(z, [], 2026, 12)
        self.assertEqual((export._zahl(s["brutto"]), export._zahl(s["urlaub_krank"])), ("2,00", "10,36"))


class Termine(unittest.TestCase):
    def test_termine(self):
        with mock.patch.multiple(config, EXPORT_AUTO_TAGE=[20], EXPORT_AUTO_VORMONAT=1, EXPORT_AUTO_UHRZEIT="08:00"):
            self.assertEqual(main.export_termine(t(2027, 1, 1, 7, 59)), [])
            self.assertEqual(main.export_termine(t(2027, 1, 1, 8)), [(2026, 12, "export_auto:2026-12:komplett")])
            self.assertEqual(main.export_termine(t(2027, 1, 20, 8, 5)),
                             [(2027, 1, "export_auto:2027-01:tag20"), (2026, 12, "export_auto:2026-12:komplett")])
        with mock.patch.multiple(config, EXPORT_AUTO_TAGE=[], EXPORT_AUTO_VORMONAT=0):
            self.assertEqual(main.export_termine(t(2027, 1, 25, 12)), [])

    def test_ablauf_einmal(self):
        hoch, mails = [], []
        with db.engine().begin() as c:
            c.execute(db.erledigt.delete().where(db.erledigt.c.schluessel.like("export_auto:%")))
        with mock.patch.multiple(config, EXPORT_AUTO_TAGE=[20], EXPORT_AUTO_VORMONAT=1, EXPORT_AUTO_UHRZEIT="08:00",
                                 EXPORT_AUTO_MAIL=["lohn@x.invalid"]), \
                mock.patch.object(main.nextcloud, "aktiv", return_value=True), \
                mock.patch.object(main.nextcloud, "datei_hochladen", side_effect=lambda p, i, typ: hoch.append(p)), \
                mock.patch.object(main.mail, "aktiv", return_value=True), \
                mock.patch.object(main.mail, "senden", side_effect=lambda *a, **k: mails.append((a, k))):
            main._export_auto(t(2026, 12, 20, 9))
            main._export_auto(t(2026, 12, 20, 9, 5))   # zweiter Lauf: nichts mehr
        self.assertEqual(len(mails), 2)   # 12/2026 Stand 20. und 11/2026 komplett
        self.assertTrue(all("/Lohn-Export/" in p for p in hoch))
        self.assertTrue(any("2026-12_Stand_2026-12-20/Monatssummen_" in p for p in hoch))
        name, inhalt, typ = mails[0][1]["anhaenge"][0]
        self.assertEqual(typ, "application/zip")
        self.assertTrue(any(n.endswith(".csv") for n in zipfile.ZipFile(io.BytesIO(inhalt)).namelist()))


if __name__ == "__main__":
    unittest.main()
