# -*- coding: utf-8 -*-
"""Jährliche Unterweisung: Freigabe, Arbeitszeit, Test, Gespräch, PDF-Nachweis, Fälligkeit."""
import datetime as dt
import io
import time
import unittest
from unittest import mock

from pypdf import PdfReader
from sqlalchemy import delete, insert, select, update
from starlette.testclient import TestClient

from tests.test_api import anmelden
from app import db, dienstplan, unterlagen, unterweisung
from app.main import app
from app.unterweisung_inhalt import FRAGEN_SAETZE, KAPITEL

HEUTE = unterlagen.heute()
FRAGEN = FRAGEN_SAETZE[0]
TAG = dt.timedelta(days=1)
ORT = {"aktion": "auto", "lat": 54.3, "lon": 10.1}


def antworten(falsch=0, satz=0):
    return {f["id"]: unterweisung.antwort_id(f["antworten"][1 if i < falsch else 0]) for i, f in enumerate(FRAGEN_SAETZE[satz])}


class Unterweisung(unittest.TestCase):
    nr = 0

    def setUp(self):
        Unterweisung.nr += 1
        self.name = f"uw{self.nr}"
        self.M, self.L = TestClient(app), TestClient(app)
        self.M.__enter__()   # eine Ereignisschleife, damit Hintergrund-Mails laufen
        self.addCleanup(self.M.__exit__, None, None, None)
        anmelden(self.M, self.name)
        anmelden(self.L, "uwchef", leitung=True)
        with db.engine().begin() as c:
            c.execute(delete(db.merker).where(db.merker.c.name == "unterweisung"))
            self.ma_id = c.execute(select(db.konto.c.ma_id).where(db.konto.c.benutzer == self.name)).scalar()

    def tearDown(self):
        with db.engine().begin() as c:
            c.execute(delete(db.merker).where(db.merker.c.name == "unterweisung"))

    def frei(self, start=HEUTE, frist=HEUTE + 30 * TAG):
        r = self.L.post("/api/leitung/unterweisung/freigeben", json={"start": str(start), "frist": str(frist)})
        self.assertEqual(r.status_code, 200, r.text)

    def schritt(self, name, code=200, **body):
        r = self.M.post(f"/api/ich/unterweisung/{name}", json=body)
        self.assertEqual(r.status_code, code, r.text)
        return r.json()

    def buchungen(self):
        with db.engine().connect() as c:
            return [(b["art"], b["quelle"], db.as_utc(b["zeit"])) for b in c.execute(select(db.buchung).where(
                db.buchung.c.ma_id == self.ma_id).order_by(db.buchung.c.id)).mappings()]

    def arten(self):
        return [b[:2] for b in self.buchungen()]

    def still(self, minuten):
        """Letzte Aktivität und das laufende automatische Kommen in die Vergangenheit schieben."""
        t = db.now_utc() - dt.timedelta(minutes=minuten)
        with db.engine().begin() as c:
            bid = c.execute(select(db.unterweisung.c.buchung_id).where(
                db.unterweisung.c.ma_id == self.ma_id)).scalar()
            c.execute(update(db.unterweisung).where(db.unterweisung.c.ma_id == self.ma_id).values(aktiv=t))
            c.execute(update(db.buchung).where(db.buchung.c.id == bid).values(zeit=t - dt.timedelta(minutes=5)))
        return t

    def test_gesperrt_bis_start(self):
        self.assertIsNone(self.M.get("/api/ich").json()["unterweisung"])
        self.schritt("start", 400)
        self.frei(HEUTE + TAG)
        self.assertIsNone(self.M.get("/api/ich").json()["unterweisung"])
        self.schritt("start", 400)
        self.assertEqual({x["faellig"] for x in self.L.get("/api/leitung/unterweisung").json()["liste"]}, {None})
        with db.engine().begin() as c:
            self.assertEqual(unterweisung.erinnerungen(c, lambda *_: ["a@b.de"]), [])
        self.assertEqual(self.arten(), [])
        for pfad in ("/api/leitung/unterweisung/freigeben", "/api/leitung/unterweisung/1/gespraech"):
            self.assertEqual(self.M.post(pfad, json={}).status_code, 403)

    def test_ganzer_ablauf(self):
        self.frei()
        self.assertTrue(self.M.get("/api/ich").json()["unterweisung"]["offen"])
        self.assertTrue(self.schritt("start")["gestempelt"])
        self.assertIn("Kapitel", self.schritt("test", 400, antworten=antworten())["fehler"])
        for k in KAPITEL:
            self.schritt("kapitel", id=k["id"])
        fr = self.schritt("fragen")["fragen"]
        self.assertEqual(len(fr), len(FRAGEN))
        self.assertEqual({k for f in fr for k in f}, {"id", "frage", "punkte", "antworten"})   # keine Lösung im Browser
        self.assertEqual({k for f in fr for a in f["antworten"] for k in a}, {"id", "text"})
        self.schritt("test", 400, antworten={})
        with mock.patch("app.mail.aktiv", return_value=True), mock.patch("app.mail.senden") as senden, \
                mock.patch("app.config.MAIL_ANTRAEGE", ["leitung@firma.de"]):
            e = self.schritt("test", antworten=antworten(falsch=5))      # 6 + 4 + 4 + 6 + 6 Punkte fehlen
            for _ in range(50):   # die Mail geht im Hintergrund raus
                if senden.called:
                    break
                self.M.get("/gesund")
                time.sleep(0.02)
        self.assertEqual((e["bestanden"], e["punkte"], len(e["falsch"])), (False, 74, 5))
        an, betreff, text = senden.call_args.args
        self.assertEqual(an, ["leitung@firma.de"])
        self.assertIn("nicht bestanden", betreff)
        self.assertIn("74 von 100", text)
        z = next(x for x in self.L.get("/api/leitung/unterweisung").json()["liste"] if x["ma_id"] == self.ma_id)
        self.assertEqual([v["punkte"] for v in z["fehlversuche"]], [74])
        self.schritt("abschluss", 400)
        self.assertTrue(self.schritt("test", antworten=antworten(falsch=4))["bestanden"])   # genau 80 Punkte
        self.assertTrue(self.schritt("abschluss", rueckfrage="Was ist mit <Tor 3>?")["gestempelt"])
        self.assertEqual(self.arten(), [("kommen", "unterweisung"), ("gehen", "unterweisung")])

        z = next(x for x in self.L.get("/api/leitung/unterweisung").json()["liste"] if x["ma_id"] == self.ma_id)
        self.assertEqual((z["offen"], z["faellig"]), (False, str(unterweisung.in_einem_jahr(HEUTE))))
        self.assertIsNone(z["letzte"]["dokument_id"])
        pfad = f"/api/leitung/unterweisung/{z['letzte']['id']}/gespraech"
        self.assertEqual(self.L.post(pfad, json={"datum": str(HEUTE + TAG), "von": "Chef"}).status_code, 400)
        r = self.L.post(pfad, json={"datum": str(HEUTE), "von": "Chef", "notiz": "Geklärt"})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(self.L.post(pfad, json={"datum": str(HEUTE), "von": "Chef"}).status_code, 400)   # nur einmal
        p = self.M.get(f"/api/unterlagen/{r.json()['dokument_id']}")
        text = " ".join(" ".join(s.extract_text() for s in PdfReader(io.BytesIO(p.content)).pages).split())
        for t in ("80 von 100 Punkten", "74 von 100 Punkten", "Versuch 2", "Was ist mit <Tor 3>?", "Geklärt", KAPITEL[0]["titel"], "falsch. Richtig:"):
            self.assertIn(t, text)
        self.assertIn("unterweisung", {d["art"] for d in self.M.get("/api/ich/unterlagen").json()["dokumente"]})

    def test_fragen_wechseln_jedes_jahr(self):
        self.frei()
        alt = dt.datetime.now(dt.timezone.utc) - 360 * TAG
        for runde in range(4):
            self.schritt("start")
            for k in KAPITEL:
                self.schritt("kapitel", id=k["id"])
            satz = runde % 3
            self.assertEqual({f["id"] for f in self.schritt("fragen")["fragen"]}, {f["id"] for f in FRAGEN_SAETZE[satz]})
            self.schritt("test", 400, antworten=antworten(satz=(satz + 1) % 3))   # Antworten aus einem anderen Jahr
            self.assertFalse(self.schritt("test", antworten=antworten(falsch=10, satz=satz))["bestanden"])
            self.assertEqual(self.schritt("test", antworten=antworten(satz=satz))["punkte"], 100)
            self.schritt("abschluss")
            with db.engine().begin() as c:   # ein Jahr später
                c.execute(update(db.unterweisung).where(db.unterweisung.c.ma_id == self.ma_id).values(abgeschlossen=alt))

    def test_teilnahme(self):
        self.frei()
        self.schritt("start")

        def setzen(pflicht):
            r = self.L.post("/api/leitung/unterweisung/teilnahme", json={"ma_id": self.ma_id, "pflicht": pflicht})
            self.assertEqual(r.status_code, 200, r.text)
        setzen(False)
        self.assertIsNone(self.M.get("/api/ich").json()["unterweisung"])
        self.schritt("start", 400)
        self.assertTrue(self.schritt("ende")["gestempelt"])   # laufende Zeit wird trotzdem beendet
        with db.engine().begin() as c:
            self.assertNotIn([str(self.ma_id)], [m[0] for m in unterweisung.erinnerungen(c, lambda _, i: [str(i)])])
        z = next(x for x in self.L.get("/api/leitung/unterweisung").json()["liste"] if x["ma_id"] == self.ma_id)
        self.assertEqual((z["pflicht"], z["offen"], z["faellig"]), (False, False, None))
        setzen(True)
        self.assertTrue(self.M.get("/api/ich").json()["unterweisung"]["offen"])
        self.assertEqual(self.M.post("/api/leitung/unterweisung/teilnahme", json={}).status_code, 403)

    def test_im_dienst_wird_nichts_gestempelt(self):
        self.frei()
        self.M.post("/api/ich/stempeln", json=ORT)
        self.assertFalse(self.schritt("start")["gestempelt"])
        self.assertFalse(self.schritt("ende")["gestempelt"])
        self.assertEqual(self.arten(), [("kommen", "web")])

    def test_bereitschaft_bleibt_bereitschaft(self):
        self.frei()
        self.M.post("/api/ich/stempeln", json={**ORT, "aktion": "bereit"})
        self.assertFalse(self.schritt("start")["gestempelt"])
        self.assertEqual(self.schritt("puls"), {"ok": True})
        self.assertEqual(self.arten(), [("bereit_start", "web")])

    def test_unterbrechen_und_gleich_zum_dienst(self):
        self.frei()
        self.schritt("start")
        self.assertTrue(self.schritt("ende")["gestempelt"])
        self.assertFalse(self.schritt("ende")["gestempelt"])
        self.assertTrue(self.schritt("puls")["gestoppt"])
        r = self.M.post("/api/ich/stempeln", json=ORT)   # keine 60-s-Sperre nach dem automatischen Gehen
        self.assertEqual(r.json().get("art"), "kommen", r.text)

    def test_zaehlt_ohne_zuschlaege(self):
        from app import export, zeit
        so = dt.datetime(2027, 2, 14, 20, 0, tzinfo=dt.timezone.utc)   # Sonntag, 21 Uhr Ortszeit
        with db.engine().begin() as c:
            ma = c.execute(select(db.mitarbeiter).where(db.mitarbeiter.c.id == self.ma_id)).mappings().first()
            for minute, art, quelle in ((0, "kommen", "unterweisung"), (30, "gehen", "unterweisung"),
                                        (60, "kommen", "web"), (90, "gehen", "web")):
                c.execute(insert(db.buchung).values(ma_id=self.ma_id, zeit=so + minute * zeit.MIN, art=art,
                                                    quelle=quelle, erstellt=db.now_utc(), storniert=False))
            from app import logik
            z = logik.monatszeile(c, ma, 2027, 2)
            self.assertEqual((z["ist"], z["nacht"], z["sonntag"]), (60, 30, 30))   # nur der Dienst zählt doppelt
            r = export.schichtzeilen(c, ma, 2027, 2)
        self.assertEqual([(x["brutto"], x["nacht"], x["sonntag"]) for x in r], [(30, 0, 0), (30, 30, 30)])

    def test_zuschlaege_wieder_ab_bereitschaft(self):
        from app import zeit
        t = dt.datetime(2027, 2, 14, 21, 0, tzinfo=dt.timezone.utc)
        s = zeit.schichten([{"id": i, "zeit": t + m * zeit.MIN, "art": a, "quelle": q} for i, (m, a, q) in enumerate(
            ((0, "kommen", "unterweisung"), (20, "bereit_start", "web"), (50, "gehen", "web")))])[0]
        w = zeit.auswerten(s)[0]
        self.assertEqual((w["arbeit"], w["nacht"]), (50, 30))

    def test_selbst_gegangen(self):
        self.frei()
        self.schritt("start")
        self.M.post("/api/ich/stempeln", json=ORT)
        self.assertFalse(self.schritt("ende")["gestempelt"])
        self.assertEqual(self.arten(), [("kommen", "unterweisung"), ("gehen", "web")])

    def test_leerlauf_endet_bei_letzter_aktivitaet(self):
        self.frei()
        self.schritt("start")
        self.still(5)
        with db.engine().begin() as c:
            unterweisung.leerlauf_beenden(c)
        self.assertEqual(len(self.arten()), 1)
        t = self.still(25)
        with db.engine().begin() as c:
            unterweisung.leerlauf_beenden(c)
        self.assertEqual(self.buchungen()[-1], ("gehen", "unterweisung", t))

    def test_leerlauf_bei_naechster_anfrage_und_beim_start(self):
        self.frei()
        self.schritt("start")
        t = self.still(60)
        self.assertTrue(self.schritt("puls")["gestoppt"])
        self.assertEqual(self.buchungen()[-1], ("gehen", "unterweisung", t))
        self.schritt("start")
        t = self.still(25)
        self.assertTrue(self.schritt("start")["gestempelt"])
        self.assertEqual([b[0] for b in self.buchungen()], ["kommen", "gehen", "kommen", "gehen", "kommen"])
        self.assertEqual(self.buchungen()[-2][2], t)

    def test_ruhezeit_und_abwesenheit(self):
        self.frei()
        h = dt.datetime.now(unterweisung.TZ).replace(tzinfo=None)
        dienst = {"start": h + dt.timedelta(hours=5), "ende": h + dt.timedelta(hours=13)}
        with mock.patch.object(dienstplan, "eintraege", lambda d, e, tag: [dienst] if tag == HEUTE else []):
            self.assertIn("Ruhe", self.schritt("start", 400)["fehler"])
            self.assertEqual(self.arten(), [])
            dienst.update(start=h + dt.timedelta(hours=12), ende=h + dt.timedelta(hours=20))
            self.assertTrue(self.schritt("start")["gestempelt"])
        self.schritt("ende")
        with db.engine().begin() as c:
            c.execute(insert(db.antrag).values(ma_id=self.ma_id, art="krank", von=HEUTE, bis=HEUTE, status="kenntnis",
                                               tage=1, erstellt=db.now_utc()))
        self.assertIn("abwesend", self.schritt("start", 400)["fehler"])

    def test_faelligkeit_und_mails(self):
        self.frei()
        with db.engine().begin() as c:
            ma = dict(c.execute(select(db.mitarbeiter).where(db.mitarbeiter.c.id == self.ma_id)).mappings().first())
            self.assertEqual(unterweisung.stand(c, ma)["faellig"], HEUTE + 30 * TAG)
            neu = {**ma, "eintritt": HEUTE + 3 * TAG}   # Neue vor dem ersten Arbeitstag
            self.assertEqual(unterweisung.stand(c, neu)["faellig"], HEUTE + 3 * TAG)

            def mails(tag):
                return [m for m in unterweisung.erinnerungen(c, lambda _, i: [str(i)], tag) if m[0] == [str(self.ma_id)]]
            self.assertEqual([len(mails(HEUTE + n * TAG)) for n in (0, 1, 24, 25, 31, 60)], [1, 0, 1, 0, 1, 0])
            c.execute(insert(db.unterweisung).values(ma_id=self.ma_id, fassung="x", begonnen=db.now_utc(),
                                                     bestanden=db.now_utc(), abgeschlossen=db.now_utc()))
            jahr = unterweisung.in_einem_jahr(HEUTE)
            self.assertEqual([unterweisung.stand(c, ma, jahr - n * TAG)["offen"] for n in (29, 28)], [False, True])
        self.assertEqual(unterweisung.in_einem_jahr(dt.date(2028, 2, 29)), dt.date(2029, 2, 28))

    def test_inhalt(self):
        alle = [f for s in FRAGEN_SAETZE for f in s]
        self.assertEqual(len({f["id"] for f in alle}), 60)
        self.assertEqual(len({f["frage"] for f in alle}), 60)
        self.assertEqual(len({k["id"] for k in KAPITEL}), len(KAPITEL))
        for s in FRAGEN_SAETZE:
            self.assertEqual((len(s), sum(f["punkte"] for f in s)), (20, 100))
        for f in alle:
            self.assertEqual(len(set(f["antworten"])), 3)


if __name__ == "__main__":
    unittest.main()
