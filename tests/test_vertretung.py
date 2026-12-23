# -*- coding: utf-8 -*-
"""Vertretungsanfrage bei Krankheit (app/vertretung.py): Kandidatenauswahl und Auslöser."""
import copy
import datetime as dt
import os
import tempfile
import unittest
from zoneinfo import ZoneInfo

_db = os.path.join(tempfile.mkdtemp(), "test_vertretung.db")
os.environ.update(DATABASE_URL=f"sqlite:///{_db}", DEV_LOGIN="1", NC_URL="", NC_SERVICE_USER="", SMTP_HOST="")

from sqlalchemy import delete, insert, select  # noqa: E402

from app import config, db, vertretung  # noqa: E402

TZ = ZoneInfo(config.TZ)
TAG = dt.datetime.now(TZ).date() + dt.timedelta(days=3)   # Schicht liegt in der Zukunft (sonst keine Anfrage)
KRANK = config.DIENSTPLAN_CODES.get("krank") or "k"


def plan(eintraege, absences=(), allowed=None):
    """eintraege: {emp: {tag_offset: code}} relativ zu TAG."""
    allowed = allowed or {}
    plans = {}
    for emp, tage in eintraege.items():
        for off, code in tage.items():
            t = TAG + dt.timedelta(days=off)
            plans.setdefault(f"{t.year}-{t.month:02d}", {}).setdefault(emp, {})[str(t.day)] = code
    emps = ["krank", "frei", "doppelt", "nachtvorher", "fruehdanach", "ohne_quali", "urlaub", "abwesend"]
    return {"employees": [{"id": e, "name": e, "allowed": allowed.get(e, "")} for e in emps],
            "shifts": [{"code": "N1", "name": "Nacht 1", "start": "22:00", "end": "06:00"},
                       {"code": "V1", "name": "Tag 1", "start": "06:00", "end": "14:00"},
                       {"code": "S1", "name": "Spät 1", "start": "14:00", "end": "22:00"},
                       {"code": "U", "name": "Urlaub", "start": "", "end": "", "std": "8"},
                       {"code": KRANK, "name": "Krank", "start": "", "end": "", "std": "8"}],
            "plans": plans, "month_shifts": {}, "absences": list(absences)}


def schicht(code="V1"):
    s = {"V1": ("06:00", "14:00", 0), "N1": ("22:00", "06:00", 1)}[code]
    a = dt.datetime.combine(TAG, dt.time.fromisoformat(s[0]))
    return a, dt.datetime.combine(TAG + dt.timedelta(days=s[2]), dt.time.fromisoformat(s[1]))


class Urlaubspruefung(unittest.TestCase):
    def test_engpass(self):
        daten = plan({"urlaub": {0: "U"}}, allowed={e: "N1" for e in ["ohne_quali"]})
        daten["shifts"][1]["min_verfuegbar"] = "2"      # V1
        # geeignet für V1: alle außer ohne_quali; ohne „krank“ und „urlaub“ bleiben 5
        self.assertEqual(vertretung.engpaesse(daten, "krank", TAG, TAG), [])
        weg = [(e, TAG, TAG) for e in ["frei", "doppelt", "nachtvorher", "fruehdanach"]]
        self.assertEqual(vertretung.engpaesse(daten, "krank", TAG, TAG, weg), [f"V1 (mind. 2): {TAG:%d.%m.} nur 1"])
        self.assertEqual(vertretung.engpaesse(daten, "ohne_quali", TAG, TAG, weg), [])
        mo, sa = dt.date(2027, 3, 1), dt.date(2027, 3, 6)
        self.assertTrue(vertretung._laeuft("Mo-Fr", mo))
        self.assertFalse(vertretung._laeuft("Mo-Fr", sa))
        self.assertTrue(vertretung._laeuft("", sa))
        self.assertFalse(vertretung._laeuft("Mo-Fr", dt.date(2027, 5, 17)))      # Pfingstmontag
        self.assertFalse(vertretung._laeuft("!Ft", dt.date(2027, 5, 17)))


class Kandidaten(unittest.TestCase):
    def setUp(self):
        self.daten = plan({"krank": {0: "V1"},
                           "doppelt": {0: "S1"},            # am selben Tag schon eingeplant
                           "nachtvorher": {-1: "N1"},       # Nacht davor endet 06:00 → 0 h Ruhe
                           "fruehdanach": {1: "V1"},        # V1 am Folgetag: 16 h Ruhe → passt
                           "urlaub": {0: "U"}},             # Urlaub im Plan
                          absences=[{"id": "a", "emp": "abwesend", "code": "U",
                                     "von": TAG.isoformat(), "bis": TAG.isoformat()}],
                          allowed={"ohne_quali": "N1, N2"})

    def test_auswahl(self):
        a, b = schicht("V1")
        self.assertEqual(vertretung.kandidaten(self.daten, "krank", TAG, "V1", a, b), ["frei", "fruehdanach"])

    def test_ruhezeit_nach_nacht(self):
        # N1 am TAG endet 06:00 am Folgetag → V1 am Folgetag (Beginn 06:00) hat keine Ruhezeit
        d = copy.deepcopy(self.daten)
        d["plans"][f"{TAG.year}-{TAG.month:02d}"]["krank"][str(TAG.day)] = "N1"
        a, b = schicht("N1")
        k = vertretung.kandidaten(d, "krank", TAG, "N1", a, b)
        self.assertNotIn("fruehdanach", k)
        self.assertIn("ohne_quali", k)                       # N1 steht bei den erlaubten Dienstarten
        self.assertIn("nachtvorher", k)                      # N1 am Vortag endet 06:00 – Beginn 22:00: 16 h Ruhe

    def test_ruhezeit_knapp(self):
        a, b = schicht("V1")
        self.assertEqual(vertretung.kandidaten(self.daten, "krank", TAG, "V1", a, b, ruhe_h=17), ["frei"])

    def test_qualifikation(self):
        a, b = schicht("V1")
        self.assertNotIn("ohne_quali", vertretung.kandidaten(self.daten, "krank", TAG, "V1", a, b))


class Ausloeser(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.ids = {}
        with db.engine().begin() as c:
            for e in ("krank", "frei", "doppelt"):
                cls.ids[e] = c.execute(insert(db.mitarbeiter).values(
                    name=e.title(), dienstplan_id=e, aktiv=True)).inserted_primary_key[0]
                c.execute(insert(db.konto).values(benutzer="vt_" + e, name=e, rolle="mitarbeiter", ma_id=cls.ids[e],
                                                  aktiv=True, email=f"{e}@x.invalid", erstellt=db.now_utc()))

    def setUp(self):
        with db.engine().begin() as c:   # nur die eigenen Daten zurücksetzen (Datenbank teilen sich alle Tests)
            for t in (db.vertretung_antwort, db.vertretung, db.merker):
                c.execute(delete(t))
            c.execute(delete(db.erledigt).where(db.erledigt.c.schluessel.like("vertretung:%")))

    def test_dienstplan_krank(self):
        vorher = plan({"krank": {0: "V1"}, "doppelt": {0: "S1"}})
        nachher = plan({"krank": {0: KRANK}, "doppelt": {0: "S1"}})
        with db.engine().begin() as c:
            self.assertEqual(vertretung.aus_plan(c, vorher), [])        # erster Lauf merkt sich nur den Plan
            mails = vertretung.aus_plan(c, nachher)
            self.assertEqual(len(mails), 1)
            self.assertEqual(mails[0][0], ["frei@x.invalid"])
            self.assertIn("Tag 1", mails[0][1])
            self.assertEqual(vertretung.aus_plan(c, nachher), [])       # nicht doppelt
            v = c.execute(select(db.vertretung)).mappings().one()
            self.assertEqual((v["ma_id"], v["code"], v["quelle"]), (self.ids["krank"], "V1", "dienstplan"))
            self.assertLessEqual(db.as_utc(v["frist"]) - db.as_utc(v["erstellt"]), vertretung.FRIST)
            gefragt = [r[0] for r in c.execute(select(db.vertretung_antwort.c.ma_id))]
            self.assertEqual(gefragt, [self.ids["frei"]])

    def test_antrag_und_dann_plan_nur_einmal(self):
        vorher = plan({"krank": {0: "V1"}})
        with db.engine().begin() as c:
            vertretung.aus_plan(c, vorher)
            ma = c.execute(select(db.mitarbeiter).where(db.mitarbeiter.c.id == self.ids["krank"])).mappings().one()
            self.assertEqual(len(vertretung.aus_antrag(c, vorher, ma, TAG, TAG)), 1)
            self.assertEqual(vertretung.aus_plan(c, plan({"krank": {0: KRANK}})), [])   # Leitung trägt k ein
            self.assertEqual(c.execute(select(db.vertretung)).mappings().all().__len__(), 1)


if __name__ == "__main__":
    unittest.main()
