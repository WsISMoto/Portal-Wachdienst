# -*- coding: utf-8 -*-
"""Urlaub/Krank bei Stundenlohn (app/stundenlohn.py) – dieselben Fälle wie StundenlohnTests.cs in Dienstplan Wachdienst."""
import datetime as dt
import unittest
from unittest import mock

from app import stundenlohn


def plan(woche):
    plans = {}

    def setzen(monat, code, tage):
        for e in ("e1", "e2"):
            plans.setdefault(monat, {}).setdefault(e, {}).update({str(t): code for t in tage})
    setzen("2026-09", "T", range(1, 21))   # 160 Std.
    setzen("2026-10", "T", range(1, 21))   # 160 Std.
    setzen("2026-11", "T", range(1, 11))   # 80 Std.
    setzen("2026-11", "U", (15, 16))       # So 15.11. zählt nicht, Mo 16.11. = Tagessatz November
    setzen("2026-12", "k", (5, 7, 25))     # Sa 05.12., Mo 07.12., Fr 25.12. (Feiertag)
    return {"employees": [{"id": "e1", "name": "e1", "stundenlohn": woche}, {"id": "e2", "name": "e2"}],
            "shifts": [{"code": "T", "name": "Tag", "start": "07:00", "end": "15:00"},
                       {"code": "U", "name": "Urlaub", "start": "", "end": "", "std": "8"},
                       {"code": "k", "name": "Krank", "start": "", "end": "", "std": "8"}],
            "plans": plans, "month_shifts": {}}


class Stundenlohn(unittest.TestCase):
    def test_tagessatz_aus_drei_vormonaten_durch_78(self):
        d = plan("6")
        e1 = d["employees"][0]
        self.assertEqual(stundenlohn.tagessatz(d, e1, 2026, 11), 4.10)          # 320 / 78 = 4,1026
        self.assertAlmostEqual(stundenlohn.lohn_stunden(d, e1, 2026, 11), 84.10)
        self.assertEqual(stundenlohn.tagessatz(d, e1, 2026, 12), 5.18)          # 404,10 / 78 = 5,1808
        self.assertAlmostEqual(stundenlohn.lohn_stunden(d, e1, 2026, 12), 2 * 5.18)
        self.assertEqual(stundenlohn.urlaub_krank_stunden(d, "e1", 2026, 12), 10.36)   # Sa + Mo, 25.12. nicht
        self.assertEqual(stundenlohn.urlaub_krank_stunden(d, "e1", 2026, 11), 4.10)

    def test_fuenf_tage_woche_zaehlt_keinen_samstag(self):
        self.assertAlmostEqual(stundenlohn.urlaub_krank_stunden(plan("5"), "e1", 2026, 12), 5.18)

    def test_ohne_stundenlohn(self):
        d = plan("6")
        self.assertEqual(stundenlohn.lohn_stunden(d, d["employees"][1], 2026, 12), 24)
        self.assertIsNone(stundenlohn.urlaub_krank_stunden(d, "e2", 2026, 12))
        self.assertIsNone(stundenlohn.urlaub_krank_stunden(d, "", 2026, 12))

    def test_anzeige(self):
        self.assertEqual(stundenlohn.hmin(7.25), "7:15")
        self.assertEqual(stundenlohn.hmin(5.18), "5:11")
        self.assertEqual(stundenlohn.urlaub_krank_tage(plan("6"), "e1", 2026, 12),
                         {dt.date(2026, 12, 5): 5.18, dt.date(2026, 12, 7): 5.18})


if __name__ == "__main__":
    unittest.main()
