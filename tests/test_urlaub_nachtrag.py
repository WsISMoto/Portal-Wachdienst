# -*- coding: utf-8 -*-
"""Urlaubskonto (app/urlaub.py) und Nachträge bei vergessenem Stempeln."""
import datetime as dt
import os
import tempfile
import unittest
from unittest import mock
from zoneinfo import ZoneInfo

_db = os.path.join(tempfile.mkdtemp(), "test_urlaub.db")
os.environ.update(DATABASE_URL=f"sqlite:///{_db}", DEV_LOGIN="1", NC_URL="", NC_SERVICE_USER="", SMTP_HOST="")

from sqlalchemy import insert, select  # noqa: E402
from starlette.testclient import TestClient  # noqa: E402

from app import config, db, dienstplan, urlaub  # noqa: E402
from app.main import app  # noqa: E402

D = dt.date
TZ = ZoneInfo(config.TZ)


def ma_anlegen(conn, **w):
    werte = dict(name="Uwe Urlaub", aktiv=True, soll_min_monat=0, urlaub_tage_jahr=30, saldo_start_min=0)
    werte.update(w)
    mid = conn.execute(insert(db.mitarbeiter).values(**werte)).inserted_primary_key[0]
    return dict(conn.execute(select(db.mitarbeiter).where(db.mitarbeiter.c.id == mid)).mappings().first())


def urlaub_genehmigt(conn, ma, von, bis, tage=0):
    conn.execute(insert(db.antrag).values(ma_id=ma["id"], art="urlaub", von=von, bis=bis, tage=tage,
                                          status="genehmigt", erstellt=db.now_utc()))


def eintrag(conn, ma, datum, art, tage):
    conn.execute(insert(db.urlaub_eintrag).values(ma_id=ma["id"], datum=datum, art=art, tage=tage,
                                                  erstellt=db.now_utc(), storniert=False))


class Urlaubstage(unittest.TestCase):
    def test_arbeitswoche(self):
        # 21.12.2026 (Mo) – 03.01.2027 (So): 24./31.12. zählen, 25./26.12. und 01.01. sind Feiertage
        self.assertEqual(urlaub.tage_je_jahr(5, D(2026, 12, 21), D(2027, 1, 3)), {2026: 8})
        self.assertEqual(urlaub.tage_je_jahr(6, D(2026, 12, 21), D(2027, 1, 3)), {2026: 8, 2027: 1})
        self.assertEqual(sum(urlaub.tage_je_jahr(5, D(2027, 6, 7), D(2027, 6, 13)).values()), 5)
        self.assertEqual(sum(urlaub.tage_je_jahr(6, D(2027, 6, 7), D(2027, 6, 13)).values()), 6)

    def test_anteiliger_anspruch(self):
        a = urlaub.anspruch_jahr
        self.assertEqual(a({"urlaub_tage_jahr": 30, "eintritt": D(2027, 3, 1)}, 2027), 30)   # vor 01.07.: voll
        self.assertEqual(a({"urlaub_tage_jahr": 30, "eintritt": D(2027, 8, 15)}, 2027), 10)  # 4 volle Monate
        self.assertEqual(a({"urlaub_tage_jahr": 30, "eintritt": D(2027, 8, 1)}, 2027), 13)   # 12,5 → 13
        self.assertEqual(a({"urlaub_tage_jahr": 26, "austritt": D(2027, 3, 31)}, 2027), 7)   # 6,5 → 7
        self.assertEqual(a({"urlaub_tage_jahr": 26, "austritt": D(2027, 9, 30)}, 2027), 26)  # 2. Halbjahr: voll
        self.assertEqual(a({"urlaub_tage_jahr": 26, "austritt": D(2026, 9, 30)}, 2027), 0)


class Konto(unittest.TestCase):
    def setUp(self):
        db.reset_engine()
        self.alt = config.URLAUB_AB_JAHR
        config.URLAUB_AB_JAHR = 2027

    def tearDown(self):
        config.URLAUB_AB_JAHR = self.alt

    def test_uebertrag_und_verfall(self):
        with db.engine().begin() as conn:
            ma = ma_anlegen(conn, tage_woche=5)
            eintrag(conn, ma, D(2027, 1, 1), "uebertrag", 5)       # Rest aus 2026 (vor dem Start)
            urlaub_genehmigt(conn, ma, D(2027, 2, 1), D(2027, 2, 5))   # Mo–Fr = 5 Tage, verbraucht den Übertrag
            urlaub_genehmigt(conn, ma, D(2027, 7, 5), D(2027, 7, 16))  # 10 Tage
            k = urlaub.konto(conn, ma, 2027, D(2027, 2, 15))
            self.assertEqual((k["anspruch"], k["uebertrag"], k["uebertrag_genommen"], k["genommen"]), (30, 5, 5, 15))
            self.assertEqual((k["rest"], k["uebertrag_offen"], k["verfallen"]), (20, 0, 0))
            # 2028: Rest 2027 (20) wird übertragen; nur 3 davon bis 31.03. genommen → 17 verfallen
            urlaub_genehmigt(conn, ma, D(2028, 3, 1), D(2028, 3, 3))
            k = urlaub.konto(conn, ma, 2028, D(2028, 2, 1))
            self.assertEqual((k["uebertrag"], k["uebertrag_offen"], k["rest"]), (20, 17, 47))
            self.assertIn("verfallen am 31.03.2028", k["hinweis"])
            k = urlaub.konto(conn, ma, 2028, D(2028, 4, 1))
            self.assertEqual((k["verfallen"], k["uebertrag_offen"], k["rest"]), (17, 0, 30))
            self.assertIsNone(k["hinweis"])
            # ab Oktober: Hinweis „bis Jahresende nehmen“
            k = urlaub.konto(conn, ma, 2028, D(2028, 10, 1))
            self.assertIn("bis 31.12.2028", k["hinweis"])
            self.assertIn("31.03.2029", k["hinweis"])

    def test_verfall_verlaengert(self):
        with db.engine().begin() as conn:
            ma = ma_anlegen(conn, tage_woche=5)
            eintrag(conn, ma, D(2027, 1, 1), "uebertrag", 5)
            eintrag(conn, ma, D(2027, 6, 30), "verlaengerung", 0)   # Übertrag gilt bis 30.06.
            k = urlaub.konto(conn, ma, 2027, D(2027, 4, 15))
            self.assertEqual((k["uebertrag_offen"], k["verfallen"], k["verfall_datum"]), (5, 0, "2027-06-30"))
            self.assertIn("30.06.2027", k["hinweis"])
            urlaub_genehmigt(conn, ma, D(2027, 4, 19), D(2027, 4, 23))   # 5 Tage im April verbrauchen den Übertrag
            k = urlaub.konto(conn, ma, 2027, D(2027, 5, 1))
            self.assertEqual((k["uebertrag_genommen"], k["uebertrag_offen"], k["rest"]), (5, 0, 30))
            k = urlaub.konto(conn, ma, 2027, D(2027, 7, 1))
            self.assertEqual(k["verfallen"], 0)
            # anderer Mitarbeiter ohne Urlaub: nach dem neuen Stichtag verfällt der Übertrag
            ma2 = ma_anlegen(conn, name="Zweite", tage_woche=5)
            eintrag(conn, ma2, D(2027, 1, 1), "uebertrag", 5)
            eintrag(conn, ma2, D(2027, 6, 30), "verlaengerung", 0)
            self.assertEqual(urlaub.konto(conn, ma2, 2027, D(2027, 6, 30))["uebertrag_offen"], 5)
            self.assertEqual(urlaub.konto(conn, ma2, 2027, D(2027, 7, 1))["verfallen"], 5)

    def test_anspruch_aenderung_gilt_ab_dem_jahr(self):
        with db.engine().begin() as conn:
            ma = ma_anlegen(conn, tage_woche=5, urlaub_tage_jahr=32)   # aktueller Wert nach der Änderung
            eintrag(conn, ma, D(2000, 1, 1), "anspruch", 30)           # bisheriger Anspruch
            eintrag(conn, ma, D(2028, 1, 1), "anspruch", 32)           # gilt ab 2028
            k27 = urlaub.konto(conn, ma, 2027, D(2027, 6, 1))
            k28 = urlaub.konto(conn, ma, 2028, D(2028, 2, 1))
            self.assertEqual((k27["anspruch"], k27["anspruch_voll"]), (30, 30))
            self.assertEqual((k28["anspruch"], k28["uebertrag"], k28["rest"]), (32, 30, 62))

    def test_auszahlung_und_korrektur(self):
        with db.engine().begin() as conn:
            ma = ma_anlegen(conn, tage_woche=6, urlaub_tage_jahr=24)
            urlaub_genehmigt(conn, ma, D(2027, 6, 7), D(2027, 6, 12))  # Mo–Sa = 6 Tage
            eintrag(conn, ma, D(2027, 1, 1), "korrektur", -2)
            self.assertEqual(urlaub.konto(conn, ma, 2027, D(2027, 6, 1))["rest"], 16)
            eintrag(conn, ma, D(2027, 12, 15), "auszahlung", 16)
            k = urlaub.konto(conn, ma, 2027, D(2027, 12, 20))
            self.assertEqual((k["rest"], k["genommen"], k["hinweis"]), (0, 22, None))
            self.assertEqual(urlaub.konto(conn, ma, 2028, D(2028, 1, 5))["uebertrag"], 0)

    def test_vorgriff_und_dienstplan(self):
        with db.engine().begin() as conn:
            ma = ma_anlegen(conn, urlaub_tage_jahr=20)   # ohne Arbeitswoche: Tage aus dem Antrag (Dienstplan)
            urlaub_genehmigt(conn, ma, D(2027, 8, 1), D(2027, 8, 31), tage=22)
            self.assertEqual(urlaub.konto(conn, ma, 2027, D(2027, 9, 1))["rest"], -2)
            k = urlaub.konto(conn, ma, 2028, D(2028, 1, 2))
            self.assertEqual((k["vorgriff"], k["uebertrag"], k["rest"]), (-2, 0, 18))

    def test_vor_dem_start_kein_automatischer_uebertrag(self):
        with db.engine().begin() as conn:
            ma = ma_anlegen(conn, tage_woche=5)
            urlaub_genehmigt(conn, ma, D(2026, 12, 21), D(2026, 12, 23))
            k = urlaub.konto(conn, ma, 2026, D(2026, 12, 3))
            self.assertEqual((k["rest"], k["hinweis"]), (27, None))    # vor URLAUB_AB_JAHR: keine Hinweise
            self.assertEqual(urlaub.konto(conn, ma, 2027, D(2027, 1, 5))["uebertrag"], 0)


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
        anmelden(cls.L, "nachtragchef", leitung=True)
        cls.M = TestClient(app)
        anmelden(cls.M, "nina")
        cls.ma_id = next(m["id"] for m in cls.L.get("/api/leitung/mitarbeiter").json()["mitarbeiter"]
                         if m["zugang"] == "nina")

    @classmethod
    def tearDownClass(cls):
        cls.L.__exit__(None, None, None)

    def test_nachtrag(self):
        L, M = self.L, self.M
        tag = (dt.datetime.now(TZ) - dt.timedelta(days=3)).date()
        f = lambda h, m=0, d=tag: f"{d.isoformat()}T{h:02d}:{m:02d}"
        monat = tag.strftime("%Y-%m")
        # Mitarbeiter trägt eine vergessene Schicht nach – zählt erst nach der Genehmigung
        self.assertIn("Grund", M.post("/api/ich/nachtrag", json={"kommen": f(6), "gehen": f(14)}).json()["fehler"])
        self.assertIn("nach", M.post("/api/ich/nachtrag", json={"kommen": f(14), "gehen": f(6),
                                                                "grund": "x"}).json()["fehler"])
        r = M.post("/api/ich/nachtrag", json={"kommen": f(6), "gehen": f(14), "grund": "Handy leer"})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertIn("offenen Nachtrag", M.post("/api/ich/nachtrag", json={"kommen": f(7), "gehen": f(9),
                                                                            "grund": "x"}).json()["fehler"])
        self.assertEqual(M.get(f"/api/ich/monat?monat={monat}").json()["schichten"], [])
        offen = L.get("/api/leitung/nachtraege").json()
        self.assertEqual([(n["name"], n["dauer"]) for n in offen], [("Nina", 480)])
        self.assertEqual(L.post(f"/api/leitung/nachtrag/{offen[0]['id']}",
                                json={"entscheidung": "genehmigt"}).status_code, 200)
        self.assertEqual(L.get("/api/leitung/nachtraege").json(), [])
        sch = M.get(f"/api/ich/monat?monat={monat}").json()["schichten"]
        self.assertEqual([(s["werte"]["arbeit"], s["verlauf"][0]["quelle"]) for s in sch], [(480, "nachtrag")])

        # Schicht ändern: Gehen war falsch → alte Buchungen werden storniert, neue eingetragen
        r = M.post("/api/ich/nachtrag", json={"kommen": f(6), "gehen": f(15, 30), "grund": "länger geblieben",
                                              "ersetzt": sch[0]["ids"]})
        self.assertEqual(r.status_code, 200, r.text)
        n = L.get("/api/leitung/nachtraege").json()[0]
        self.assertIn("Kommen", n["bisher"])
        L.post(f"/api/leitung/nachtrag/{n['id']}", json={"entscheidung": "genehmigt"})
        sch = M.get(f"/api/ich/monat?monat={monat}").json()["schichten"]
        self.assertEqual([s["werte"]["arbeit"] for s in sch], [570])
        bu = L.get(f"/api/leitung/buchungen?ma_id={self.ma_id}&monat={monat}").json()["buchungen"]
        self.assertEqual(sum(b["storniert"] for b in bu), 2)

        # Ablehnen mit Begründung; Überschneidung mit einer bestehenden Schicht wird abgewiesen
        self.assertIn("schon Buchungen", M.post("/api/ich/nachtrag", json={"kommen": f(5), "gehen": f(7),
                                                                         "grund": "x"}).json()["fehler"])
        M.post("/api/ich/nachtrag", json={"kommen": f(18), "gehen": f(20), "grund": "Einsatz"})
        n = L.get("/api/leitung/nachtraege").json()[0]
        L.post(f"/api/leitung/nachtrag/{n['id']}", json={"entscheidung": "abgelehnt", "antwort": "war frei"})
        ich = M.get("/api/ich").json()
        self.assertEqual([(x["status"], x["antwort"]) for x in ich["nachtraege"]][0], ("abgelehnt", "war frei"))

        # Leitung trägt direkt nach (ohne Genehmigung) und ändert
        gestern = tag + dt.timedelta(days=1)
        r = L.post("/api/leitung/schicht", json={"ma_id": self.ma_id, "kommen": f(22, d=gestern),
                                                 "gehen": f(6, d=gestern + dt.timedelta(days=1)), "grund": "Rücksprache"})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertIn("Zukunft", L.post("/api/leitung/schicht", json={
            "ma_id": self.ma_id, "kommen": "2099-01-01T06:00", "gehen": "2099-01-01T14:00", "grund": "x"}).json()["fehler"])

    def test_schicht_loeschen(self):
        """Schicht löschen: Mitarbeiter beantragt (Leitung genehmigt) oder Leitung direkt – Buchungen werden storniert."""
        L, M = self.L, self.M
        anmelden(M, "lena")
        mid = next(m["id"] for m in L.get("/api/leitung/mitarbeiter").json()["mitarbeiter"] if m["zugang"] == "lena")
        tag = (dt.datetime.now(TZ) - dt.timedelta(days=2)).replace(hour=8, minute=0, second=0, microsecond=0)
        utc = lambda t: t.astimezone(dt.timezone.utc)
        with db.engine().begin() as conn:
            for h, art in ((0, "kommen"), (2, "bereit_start"), (3, "bereit_ende"), (8, "gehen"),
                           (24, "kommen"), (30, "gehen")):
                t = utc(tag + dt.timedelta(hours=h))
                conn.execute(insert(db.buchung).values(ma_id=mid, zeit=t, art=art, quelle="web", erstellt=t,
                                                       storniert=False))
        monat, monat2 = tag.strftime("%Y-%m"), (tag + dt.timedelta(days=1)).strftime("%Y-%m")   # evtl. Monatswechsel
        ab = utc(tag) - dt.timedelta(minutes=1)
        sch = lambda: [s for mo in sorted({monat, monat2}) for s in M.get(f"/api/ich/monat?monat={mo}").json()["schichten"]
                       if dt.datetime.fromisoformat(s["start"]) >= ab]
        erste = sch()[0]
        self.assertEqual(len(erste["alle_ids"]), 4)
        self.assertIn("Grund", M.post("/api/ich/nachtrag", json={"loeschen": True,
                                                                 "ersetzt": erste["alle_ids"]}).json()["fehler"])
        r = M.post("/api/ich/nachtrag", json={"loeschen": True, "ersetzt": erste["alle_ids"], "grund": "aus Versehen"})
        self.assertEqual(r.status_code, 200, r.text)
        n = next(x for x in L.get("/api/leitung/nachtraege").json() if x["ma_id"] == mid)
        self.assertTrue(n["loeschen"])
        self.assertEqual(n["dauer"], 480)
        L.post(f"/api/leitung/nachtrag/{n['id']}", json={"entscheidung": "genehmigt"})
        self.assertEqual(len(sch()), 1)
        bu = L.get(f"/api/leitung/buchungen?ma_id={mid}&monat={monat}").json()["buchungen"]
        self.assertEqual(sum(b["storniert"] for b in bu), 4)
        self.assertTrue(all(b["grund"].startswith("gelöscht") for b in bu if b["storniert"]))

        # Leitung löscht direkt; fremde/stornierte Buchungen und abgeschlossene Monate werden abgewiesen
        zweite = sch()[0]
        self.assertIn("schon geändert", L.post("/api/leitung/schicht", json={
            "ma_id": mid, "loeschen": True, "ersetzt": erste["alle_ids"], "grund": "x"}).json()["fehler"])
        with db.engine().begin() as conn:
            conn.execute(insert(db.monatsabschluss).values(monat=monat2, am=db.now_utc(), von="Test"))
        try:
            self.assertIn("abgeschlossen", L.post("/api/leitung/schicht", json={
                "ma_id": mid, "loeschen": True, "ersetzt": zweite["alle_ids"], "grund": "x"}).json()["fehler"])
        finally:
            with db.engine().begin() as conn:
                conn.execute(db.monatsabschluss.delete().where(db.monatsabschluss.c.monat == monat2))
        r = L.post("/api/leitung/schicht", json={"ma_id": mid, "loeschen": True, "ersetzt": zweite["alle_ids"],
                                                 "grund": "doppelt"})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(sch(), [])

    def test_vergessen_auszustempeln(self):
        """Noch von gestern eingestempelt: „neu kommen“ beginnt eine neue Schicht, die alte wird per Nachtrag beendet."""
        L, M = self.L, self.M
        anmelden(M, "olaf")
        mid = next(m["id"] for m in L.get("/api/leitung/mitarbeiter").json()["mitarbeiter"] if m["zugang"] == "olaf")
        alt = dt.datetime.now(dt.timezone.utc) - dt.timedelta(hours=26)
        with db.engine().begin() as conn:
            conn.execute(insert(db.buchung).values(ma_id=mid, zeit=alt, art="kommen", quelle="web", erstellt=alt,
                                                   storniert=False))
        ich = M.get("/api/ich").json()
        self.assertEqual(ich["zustand"], "da")
        self.assertIsNotNone(ich["eingestempelt_seit"])
        r = M.post("/api/ich/stempeln", json={"aktion": "neu", "lat": 54.3, "lon": 10.1})
        self.assertEqual(r.json()["art"], "kommen", r.text)
        monat = alt.astimezone(TZ).strftime("%Y-%m")
        sch = [s for s in M.get(f"/api/ich/monat?monat={monat}").json()["schichten"] if s["offen"]]
        k = alt.astimezone(TZ)
        r = M.post("/api/ich/nachtrag", json={"kommen": k.strftime("%Y-%m-%dT%H:%M"),
                                              "gehen": (k + dt.timedelta(hours=8)).strftime("%Y-%m-%dT%H:%M"),
                                              "grund": "Ausstempeln vergessen", "ersetzt": sch[0]["ids"]})
        self.assertEqual(r.status_code, 200, r.text)

    def test_urlaub_ueber_portal(self):
        L, M = self.L, self.M
        anmelden(M, "paula")
        mid = next(m["id"] for m in L.get("/api/leitung/mitarbeiter").json()["mitarbeiter"] if m["zugang"] == "paula")
        r = L.post("/api/leitung/mitarbeiter", json={"id": mid, "name": "Paula", "urlaub_tage_jahr": "26",
                                                     "tage_woche": "5"})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(L.post("/api/leitung/mitarbeiter", json={"id": mid, "tage_woche": "4"}).status_code, 400)
        j = dt.date.today().year + 1
        v = M.get(f"/api/ich/antrag/vorschau?von={j}-06-07&bis={j}-06-18&art=urlaub").json()
        self.assertEqual((v["tage"], v["quelle"]), (10, "woche5"))
        with mock.patch.object(config, "URLAUB_AB_JAHR", j):
            aid = M.post("/api/ich/antrag", json={"art": "urlaub", "von": f"{j}-06-07", "bis": f"{j}-06-18"}).json()["id"]
            a = next(x for x in L.get("/api/leitung/antraege").json() if x["id"] == aid)
            self.assertEqual(a["urlaub"], {"jahr": j, "vorher": 26, "tage": 10})
            L.post(f"/api/leitung/antrag/{aid}", json={"entscheidung": "genehmigt"})
            k = L.get(f"/api/leitung/urlaub?ma_id={mid}&jahr={j}").json()["konto"]
            self.assertEqual((k["genommen"], k["rest"]), (10, 16))
            r = L.post("/api/leitung/urlaub", json={"ma_id": mid, "art": "auszahlung", "datum": f"{j}-12-01", "tage": "16"})
            self.assertEqual(r.json()["rest"], 0)
            eid = r.json()["id"]
            L.post(f"/api/leitung/urlaub/{eid}/storno", json={})
            d = L.get(f"/api/leitung/urlaub?ma_id={mid}&jahr={j}").json()
            self.assertEqual((d["konto"]["rest"], next(e for e in d["eintraege"] if e["id"] == eid)["storniert"]), (16, True))
            self.assertEqual(L.post("/api/leitung/urlaub", json={"ma_id": mid, "art": "auszahlung", "datum": f"{j}-12-01",
                                                                 "tage": "-3"}).status_code, 400)
        # nach dem Austritt kein Antrag mehr
        L.post("/api/leitung/mitarbeiter", json={"id": mid, "austritt": f"{j}-06-30", "zugriff_bis": f"{j}-09-30"})
        r = M.post("/api/ich/antrag", json={"art": "urlaub", "von": f"{j}-07-01", "bis": f"{j}-07-02"})
        self.assertIn("letzten Arbeitstag", r.json()["fehler"])


if __name__ == "__main__":
    unittest.main()
