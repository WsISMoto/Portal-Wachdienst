# -*- coding: utf-8 -*-
"""Start: python -m pytest tests   (oder: python -m unittest discover tests)"""
import datetime as dt
import unittest
from unittest import mock
from zoneinfo import ZoneInfo

from app import config, zeit
from app.feiertage import feiertage, ostersonntag

B = ZoneInfo("Europe/Berlin")


def b(i, tag, uhr, art):
    y, m, d = tag
    h, mi = uhr
    return {"id": i, "zeit": dt.datetime(y, m, d, h, mi, tzinfo=B).astimezone(dt.timezone.utc), "art": art}


class Konzeptbeispiel(unittest.TestCase):
    def test_nachtschicht_sa_so(self):
        """Mehmet Sa 28.11. 22:00 – So 06:00, Pause 01:30–02:00 (Werte aus dem Konzept)."""
        bu = [b(1, (2026, 11, 28), (22, 0), "kommen"), b(2, (2026, 11, 29), (1, 30), "pause_start"),
              b(3, (2026, 11, 29), (2, 0), "pause_ende"), b(4, (2026, 11, 29), (6, 0), "gehen")]
        s = zeit.pruefen(zeit.schichten(bu))
        self.assertEqual(len(s), 1)
        w = s[0]["werte"]
        self.assertEqual(w["anwesend"], 480)
        self.assertEqual(w["pause"], 30)
        self.assertEqual(w["arbeit"], 450)
        self.assertEqual(w["nacht"], 450)
        self.assertEqual(w["nacht_0_4"], 210)
        self.assertEqual(w["sonntag"], 330)
        self.assertEqual(w["feiertag"], 0)
        self.assertEqual(s[0]["hinweise"], [])
        tage = s[0]["tage"]
        self.assertEqual(tage[dt.date(2026, 11, 28)]["arbeit"], 120)
        self.assertEqual(tage[dt.date(2026, 11, 29)]["arbeit"], 330)

    def test_monatsgrenze(self):
        bu = [b(1, (2026, 11, 30), (22, 0), "kommen"), b(2, (2026, 12, 1), (6, 0), "gehen")]
        s = zeit.pruefen(zeit.schichten(bu))
        self.assertEqual(zeit.monat_summe(s, 2026, 11)["arbeit"], 120)
        self.assertEqual(zeit.monat_summe(s, 2026, 12)["arbeit"], 360)


class Pruefungen(unittest.TestCase):
    def test_keine_pausenpruefung(self):
        """Das Portal erfasst keine Pausen und meldet deshalb keine fehlende."""
        bu = [b(1, (2026, 11, 2), (6, 0), "kommen"), b(2, (2026, 11, 2), (14, 0), "gehen")]
        s = zeit.pruefen(zeit.schichten(bu))
        self.assertFalse(any("Pause" in h for h in s[0]["hinweise"]))
        self.assertEqual(s[0]["werte"]["arbeit"], 480)

    def test_ruhezeit(self):
        bu = [b(1, (2026, 11, 2), (14, 0), "kommen"), b(2, (2026, 11, 2), (22, 0), "gehen"),
              b(3, (2026, 11, 3), (6, 0), "kommen"), b(4, (2026, 11, 3), (10, 0), "gehen")]
        s = zeit.pruefen(zeit.schichten(bu))
        self.assertTrue(any("Ruhezeit" in h for h in s[1]["hinweise"]))

    def test_ueber_zehn_stunden(self):
        bu = [b(1, (2026, 11, 2), (6, 0), "kommen"), b(2, (2026, 11, 2), (10, 0), "pause_start"),
              b(3, (2026, 11, 2), (10, 45), "pause_ende"), b(4, (2026, 11, 2), (17, 0), "gehen")]
        s = zeit.pruefen(zeit.schichten(bu))
        self.assertTrue(any("10 Stunden" in h for h in s[0]["hinweise"]))

    def test_heiligabend_ab_14(self):
        bu = [b(1, (2026, 12, 24), (12, 0), "kommen"), b(2, (2026, 12, 24), (16, 0), "gehen")]
        self.assertEqual(zeit.pruefen(zeit.schichten(bu))[0]["werte"]["feiertag"], 0)   # Vorgabe: kein Feiertag
        with mock.patch.object(config, "HEILIGABEND_SILVESTER_AB", 14):
            self.assertEqual(zeit.pruefen(zeit.schichten(bu))[0]["werte"]["feiertag"], 120)

    def test_zeitumstellung(self):
        """Nacht der Umstellung auf Winterzeit (25.10.2026): 22–6 Uhr sind 9 echte Stunden."""
        bu = [b(1, (2026, 10, 24), (22, 0), "kommen"), b(2, (2026, 10, 25), (6, 0), "gehen")]
        s = zeit.pruefen(zeit.schichten(bu))
        self.assertEqual(s[0]["werte"]["anwesend"], 540)

    def test_offene_schicht(self):
        bu = [b(1, (2026, 11, 2), (6, 0), "kommen")]
        jetzt = dt.datetime(2026, 11, 2, 8, 0, tzinfo=B)
        s = zeit.pruefen(zeit.schichten(bu), jetzt)
        self.assertIsNone(s[0]["ende"])
        self.assertEqual(s[0]["werte"]["arbeit"], 120)


class Feiertage(unittest.TestCase):
    def test_ostern(self):
        self.assertEqual(ostersonntag(2026), dt.date(2026, 4, 5))
        self.assertEqual(ostersonntag(2027), dt.date(2027, 3, 28))

    def test_sh(self):
        f = feiertage(2026, "SH")
        self.assertIn(dt.date(2026, 10, 31), f)
        self.assertIn(dt.date(2026, 5, 14), f)   # Himmelfahrt
        self.assertNotIn(dt.date(2026, 11, 1), f)
        self.assertEqual(len(f), 10)


if __name__ == "__main__":
    unittest.main()
