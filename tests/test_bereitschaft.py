# -*- coding: utf-8 -*-
"""Bereitschaft: vor dem Dienst (endet mit Kommen) und während des Dienstes (endet mit „Bereitschaft Ende“ oder Gehen)."""
import datetime as dt
import os
import tempfile
import unittest
from unittest import mock
from zoneinfo import ZoneInfo

_db = os.path.join(tempfile.mkdtemp(), "test_bereitschaft.db")
os.environ.update(DATABASE_URL=f"sqlite:///{_db}", DEV_LOGIN="1", NC_URL="", NC_SERVICE_USER="", SMTP_HOST="")

from starlette.testclient import TestClient  # noqa: E402

from app import config, db, dienstplan, logik, zeit  # noqa: E402
from app.main import app  # noqa: E402

TZ = ZoneInfo(config.TZ)


def t(tag, h, m=0):
    return dt.datetime(2027, 3, tag, h, m, tzinfo=TZ).astimezone(dt.timezone.utc)


def bu(*liste):
    return [{"id": i, "zeit": z, "art": a} for i, (z, a) in enumerate(liste, 1)]


def rechnen(b, jetzt=None):
    return zeit.pruefen(zeit.schichten(b), jetzt)


class Rechnen(unittest.TestCase):
    """Bereitschaft ist bezahlte Arbeitszeit; „bereitschaft“ weist sie zusätzlich aus (davon)."""

    def test_vor_dem_dienst_endet_mit_kommen(self):
        liste = rechnen(bu((t(3, 18), "bereit_start"), (t(3, 20), "kommen"), (t(4, 4), "gehen")))
        self.assertEqual(len(liste), 1)
        w = liste[0]["werte"]
        self.assertEqual((w["arbeit"], w["bereitschaft"], liste[0]["hinweise"]), (600, 120, []))
        self.assertEqual(liste[0]["start"], t(3, 18))

    def test_im_dienst(self):
        w = rechnen(bu((t(3, 6), "kommen"), (t(3, 10), "bereit_start"), (t(3, 12), "bereit_ende"),
                       (t(3, 14), "gehen")))[0]["werte"]
        self.assertEqual((w["arbeit"], w["bereitschaft"]), (480, 120))
        w = rechnen(bu((t(3, 6), "kommen"), (t(3, 12), "bereit_start"), (t(3, 14), "gehen")))[0]["werte"]
        self.assertEqual((w["arbeit"], w["bereitschaft"]), (480, 120))   # Gehen beendet beides

    def test_ohne_einsatz_ueber_mitternacht_mit_nacht_und_sonntag(self):
        # Sa 06.03.2027 22 Uhr – So 07.03. 06 Uhr
        liste = rechnen(bu((dt.datetime(2027, 3, 6, 22, tzinfo=TZ), "bereit_start"),
                           (dt.datetime(2027, 3, 7, 6, tzinfo=TZ), "bereit_ende")))
        s = liste[0]
        self.assertTrue(s["nur_bereitschaft"])
        self.assertEqual((s["werte"]["arbeit"], s["werte"]["bereitschaft"], s["werte"]["sonntag"]), (480, 480, 360))
        self.assertEqual(sorted(w["arbeit"] for w in s["tage"].values()), [120, 360])

    def test_offen(self):
        s = rechnen(bu((t(3, 8), "bereit_start")), t(3, 9))[0]
        self.assertIsNone(s["ende"])
        self.assertEqual(s["werte"]["bereitschaft"], 60)


def anmelden(c, user, leitung=False):
    r = c.post("/auth/dev", data={"user": user, "name": user.title(), **({"leitung": "1"} if leitung else {})},
               follow_redirects=False)
    assert r.status_code == 303, r.text


class Ablauf(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        db.reset_engine()
        dienstplan.setze_testdaten({"employees": [], "shifts": [], "plans": {}, "month_shifts": {}, "absences": []})
        cls.L = TestClient(app)
        cls.L.__enter__()
        anmelden(cls.L, "bereitchef", leitung=True)
        cls.M = TestClient(app)
        anmelden(cls.M, "bert")
        cls.ma_id = next(m["id"] for m in cls.L.get("/api/leitung/mitarbeiter").json()["mitarbeiter"]
                         if m["zugang"] == "bert")

    @classmethod
    def tearDownClass(cls):
        cls.L.__exit__(None, None, None)

    def stempeln(self, aktion, um):
        with mock.patch.object(logik, "now_utc", return_value=um):
            return self.M.post("/api/ich/stempeln", json={"aktion": aktion, "lat": 54.3, "lon": 10.1})

    def test_ablauf(self):
        M, L = self.M, self.L
        basis = (dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=2)).replace(second=0, microsecond=0)
        um = lambda h: basis + dt.timedelta(hours=h)   # noqa: E731
        # Bereitschaft vor dem Dienst → Kommen beendet sie
        r = self.stempeln("bereit", um(0))
        self.assertEqual(r.json()["art"], "bereit_start", r.text)
        self.assertIn("läuft schon", self.stempeln("bereit", um(0.5)).json()["fehler"])
        with mock.patch.object(logik, "now_utc", return_value=um(1)):
            ich = M.get("/api/ich").json()
        self.assertEqual((ich["status"], ich["zustand"]), ("bereit", "aus"))
        self.assertIsNotNone(ich["bereitschaft_seit"])
        anw = next(x for x in L.get("/api/leitung/anwesenheit").json() if x["id"] == self.ma_id)
        self.assertEqual(anw["status"], "bereit")
        r = self.stempeln("auto", um(2))
        self.assertEqual(r.json()["art"], "kommen")
        self.assertIn("Bereitschaft ist beendet", r.json()["text"])
        self.assertIsNone(M.get("/api/ich").json()["bereitschaft_seit"])
        self.assertIn("keine Bereitschaft", self.stempeln("bereit_ende", um(2.5)).json()["fehler"])
        # Bereitschaft im Dienst → „Bereitschaft Ende“, danach Gehen
        self.assertEqual(self.stempeln("bereit", um(4)).json()["art"], "bereit_start")
        ich = M.get("/api/ich").json()
        self.assertEqual((ich["status"], ich["zustand"]), ("da", "da"))
        self.assertEqual(self.stempeln("bereit_ende", um(5)).json()["art"], "bereit_ende")
        self.assertEqual(self.stempeln("auto", um(8)).json()["art"], "gehen")

        monat = um(0).astimezone(TZ).strftime("%Y-%m")
        s = M.get(f"/api/ich/monat?monat={monat}").json()
        # (Monatswechsel im Testzeitraum ausgeschlossen, wenn alles im selben Monat liegt)
        if um(0).astimezone(TZ).month == um(8).astimezone(TZ).month:
            # Bereitschaft vor dem Dienst 2 h + Dienst 6 h (davon 1 h Bereitschaft) = 8 h Arbeit
            self.assertEqual((s["summe"]["ist"], s["summe"]["bereitschaft"]), (480, 180))
            self.assertEqual([(x["werte"]["arbeit"], x["werte"]["bereitschaft"]) for x in s["schichten"]], [(480, 180)])
            z = next(x for x in L.get(f"/api/leitung/monat?monat={monat}").json()["zeilen"] if x["ma_id"] == self.ma_id)
            self.assertEqual((z["ist"], z["bereitschaft"]), (480, 180))

        # Nachtrag/Änderung der Schicht lässt die Bereitschaftsbuchungen stehen
        sch = s["schichten"][0]
        k, g = um(2).astimezone(TZ), um(9).astimezone(TZ)
        r = M.post("/api/ich/nachtrag", json={"kommen": k.strftime("%Y-%m-%dT%H:%M"), "gehen": g.strftime("%Y-%m-%dT%H:%M"),
                                              "grund": "länger", "ersetzt": sch["ids"]})
        self.assertEqual(r.status_code, 200, r.text)
        n = next(x for x in L.get("/api/leitung/nachtraege").json() if x["name"] == "Bert")
        self.assertEqual(L.post(f"/api/leitung/nachtrag/{n['id']}", json={"entscheidung": "genehmigt"}).status_code, 200)
        b = L.get(f"/api/leitung/buchungen?ma_id={self.ma_id}&monat={monat}").json()["buchungen"]
        self.assertEqual(sorted(x["art"] for x in b if x["storniert"]), ["gehen", "kommen"])
        self.assertEqual(sorted(x["art"] for x in b if not x["storniert"] and x["art"].startswith("bereit")),
                         ["bereit_ende", "bereit_start", "bereit_start"])


if __name__ == "__main__":
    unittest.main()
