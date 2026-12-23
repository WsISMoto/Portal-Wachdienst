# -*- coding: utf-8 -*-
"""Nachweise zu den Funden der Prüfung vom 23.12.2026: vergessenes Ausstempeln, Pause beim Ändern, geschützte PDFs,
Dienstplan bei nicht erreichbarer Nextcloud, /api/info mit Zugriffsende."""
import datetime as dt
import io
import json
import os
import smtplib
import tempfile
import unittest
from unittest import mock

_db = os.path.join(tempfile.mkdtemp(), "test_pruefung2.db")
os.environ.update(DATABASE_URL=f"sqlite:///{_db}", DEV_LOGIN="1", NC_URL="", NC_SERVICE_USER="", SMTP_HOST="")

from pypdf import PdfWriter  # noqa: E402
from sqlalchemy import insert, select, update  # noqa: E402
from starlette.testclient import TestClient  # noqa: E402

from app import db, dienstplan, export, logik, mail, main, nextcloud, unterlagen, zeit  # noqa: E402
from app.main import app  # noqa: E402

LEER = {"employees": [], "shifts": [], "plans": {}, "month_shifts": {}, "absences": []}


def u(tag, std, minute=0, monat=11):
    return dt.datetime(2026, monat, tag, std, minute, tzinfo=dt.timezone.utc)


def ma_mit(conn, *buchungen):
    mid = conn.execute(insert(db.mitarbeiter).values(name="Test, Person", personalnr="77", aktiv=True, soll_min_monat=0,
                                                     urlaub_tage_jahr=0, saldo_start_min=0)).inserted_primary_key[0]
    for t, art in buchungen:
        conn.execute(insert(db.buchung).values(ma_id=mid, zeit=t, art=art, quelle="web", erstellt=t, storniert=False))
    return dict(conn.execute(select(db.mitarbeiter).where(db.mitarbeiter.c.id == mid)).mappings().one())


def pdf(nutzer=None, besitzer=None):
    w = PdfWriter()
    w.add_blank_page(200, 200)
    if nutzer is not None:
        w.encrypt(nutzer, besitzer)
    o = io.BytesIO()
    w.write(o)
    return o.getvalue()


class VergessenesGehen(unittest.TestCase):
    def setUp(self):
        dienstplan.setze_testdaten(LEER)

    def test_neue_schicht_danach(self):
        with db.engine().begin() as conn:
            ma = ma_mit(conn, (u(3, 7), "kommen"), (u(4, 7), "kommen"), (u(4, 15), "gehen"))
            z = logik.monatszeile(conn, ma, 2026, 11)
            namen = dict(export.export_dateien(conn, 2026, 11, [z]))
        self.assertEqual(z["ist"], 480)
        self.assertIn("1× vergessen auszustempeln", z["hinweise"])
        self.assertIn("Nicht ausgestempelt", namen["HINWEIS.txt"].decode("utf-8-sig"))

    def test_naechste_buchung_erst_im_folgemonat(self):
        """November lädt nur bis 01.12. – die offene Schicht sieht dort wie die laufende aus."""
        with db.engine().begin() as conn:
            ma = ma_mit(conn, (u(30, 7), "kommen"), (u(3, 7, monat=12), "kommen"), (u(3, 15, monat=12), "gehen"))
            self.assertEqual([logik.monatszeile(conn, ma, 2026, m)["ist"] for m in (11, 12)], [0, 480])

    def test_laufende_schicht_zaehlt_weiter(self):
        s = zeit.pruefen(zeit.schichten([{"id": 1, "zeit": u(3, 7), "art": "kommen"}]), u(3, 9))
        self.assertEqual(s[0]["werte"]["arbeit"], 120)


class SchichtAendern(unittest.TestCase):
    def setUp(self):
        dienstplan.setze_testdaten(LEER)

    def aendern(self, kommen, gehen):
        with db.engine().begin() as conn:
            ma = ma_mit(conn, (u(10, 7), "kommen"), (u(10, 11), "pause_start"), (u(10, 11, 45), "pause_ende"), (u(10, 15), "gehen"))
            s = logik.schichten_monat(conn, ma["id"], 2026, 11)[0]
            logik.schicht_setzen(conn, ma, kommen, gehen, [b["id"] for b in s["buchungen"]], "Test", "x")
            s, = logik.schichten_monat(conn, ma["id"], 2026, 11)
        self.assertEqual([h for h in s["hinweise"] if "Pause" in h], [])
        return s["werte"]["arbeit"], s["werte"]["pause"]

    def test_pause_bleibt(self):
        self.assertEqual(self.aendern(u(10, 7), u(10, 15, 5)), (440, 45))

    def test_pause_ausserhalb_entfaellt(self):
        self.assertEqual(self.aendern(u(10, 7), u(10, 11, 30)), (270, 0))   # nur teilweise drin → ganz weg


class GeschuetztePdfs(unittest.TestCase):
    def test_mit_passwort(self):
        for inhalt in (pdf("geheim"), b"%PDF-1.7 kaputt"):
            with self.assertRaises(unterlagen.UnterlagenFehler):
                unterlagen.seiten_text(inhalt)

    def test_nur_druckschutz_lesbar(self):
        self.assertEqual(len(unterlagen.seiten_text(pdf("", "besitzer"))), 1)


class DienstplanAusfall(unittest.TestCase):
    def tearDown(self):
        dienstplan.setze_testdaten(LEER)

    def test_pause_nach_fehler(self):
        for daten in (LEER, None):
            for antwort in (mock.Mock(side_effect=ConnectionError("weg")), mock.Mock(return_value=(503, None, None))):
                dienstplan._cache.update(daten=daten, zeit=0.0, fehler=0.0)
                with mock.patch.object(nextcloud, "aktiv", lambda: True), mock.patch.object(nextcloud, "datei_lesen", antwort):
                    for _ in range(4):
                        self.assertEqual(dienstplan.laden(), daten)
                    self.assertEqual(antwort.call_count, 1)
                    dienstplan.laden(max_alter=0)   # ausdrücklich frisch: immer ein Versuch
                    self.assertEqual(antwort.call_count, 2)


class Info(unittest.TestCase):
    def test_mit_zugriffsende(self):
        c = TestClient(app)
        self.assertIsNone(c.get("/api/info").json()["user"])
        c.post("/auth/dev", data={"user": "info1", "name": "Info Eins"})
        with db.engine().begin() as conn:
            conn.execute(update(db.mitarbeiter).where(db.mitarbeiter.c.name == "Info Eins").values(zugriff_bis=dt.date(2099, 1, 1)))
        self.assertEqual(c.get("/api/info").json()["user"]["zugriff_bis"], "2099-01-01")


class Uebertragung(unittest.TestCase):
    """Genehmigter Urlaub, während die Nextcloud streikt: erneuter Versuch, nichts doppelt, Planung bleibt unangetastet."""

    def setUp(self):
        self.addCleanup(dienstplan.setze_testdaten, LEER)
        self.dateien, self.geht, self.kalender = {}, False, True
        self.daten = {**LEER, "employees": [{"id": "p1", "name": "A"}]}
        for name, fn in (("aktiv", lambda: True), ("datei_schreiben_wenn_neu", lambda p, i: self.geht),
                         ("datei_lesen", self.lesen), ("datei_loeschen", lambda p: 204), ("termin_setzen", self.termin),
                         ("datei_hochladen", lambda p, i, t="": self.dateien.__setitem__(p.rsplit("/", 1)[-1], i))):
            p = mock.patch.object(nextcloud, name, fn)
            p.start()
            self.addCleanup(p.stop)

    def lesen(self, pfad, etag=None):
        if not self.geht:
            raise ConnectionError("weg " + "x" * 300)
        if pfad.endswith("sperre.json"):
            return 404, None, None
        return 200, self.dateien.get("daten.json", json.dumps(self.daten).encode()), None

    def termin(self, uid, *a):
        if not self.kalender:
            raise RuntimeError("HTTP 503")
        return uid

    def antrag(self, **werte):
        with db.engine().begin() as conn:
            conn.execute(db.antrag.delete())
            ma = ma_mit(conn)
            conn.execute(update(db.mitarbeiter).where(db.mitarbeiter.c.id == ma["id"]).values(dienstplan_id="p1"))
            h = unterlagen.heute()
            return conn.execute(insert(db.antrag).values(**{**dict(
                ma_id=ma["id"], art="urlaub", von=h, bis=h, status="genehmigt", erstellt=db.now_utc(),
                entschieden_am=db.now_utc()), **werte})).inserted_primary_key[0]

    def status(self, aid):
        with db.engine().connect() as conn:
            return conn.execute(select(db.antrag.c.dienstplan_status).where(db.antrag.c.id == aid)).scalar()

    def test_wird_nachgeholt(self):
        dienstplan._cache.update(daten=None, zeit=0.0, fehler=0.0)
        aid = self.antrag()
        self.assertFalse(main._antrag_uebertragen(aid))
        self.geht = True
        main._antraege_nachholen()
        self.assertEqual(self.status(aid), "Dienstplan: eingetragen")
        self.assertTrue(main._antrag_uebertragen(aid))
        self.assertEqual(len(json.loads(self.dateien["daten.json"])["absences"]), 1)

    def test_langer_fehlertext_passt_in_die_spalte(self):
        self.kalender = False
        aid = self.antrag()
        with mock.patch.object(dienstplan, "abwesenheit_eintragen", side_effect=RuntimeError("x" * 400)):
            main._antrag_uebertragen(aid)
        self.assertEqual(len(self.status(aid)), 200)
        self.assertTrue(self.status(aid).endswith(main.KALENDER_FEHLER))

    def test_nur_kalender_fehlt(self):
        self.geht, self.kalender = True, False
        aid = self.antrag()
        self.assertFalse(main._antrag_uebertragen(aid))
        self.kalender = True
        with mock.patch.object(dienstplan, "abwesenheit_eintragen") as plan:
            main._antraege_nachholen()
            plan.assert_not_called()
        self.assertEqual(self.status(aid), "Dienstplan: eingetragen")

    def test_alte_antraege_bleiben_unberuehrt(self):
        self.antrag()   # ohne Status
        with mock.patch.object(main, "_antrag_uebertragen") as m:
            main._antraege_nachholen()
            self.antrag(dienstplan_status="Dienstplan: Fehler (x)", entschieden_am=db.now_utc() - dt.timedelta(days=8))
            main._antraege_nachholen()
            m.assert_not_called()

    def test_monatsabschluss(self):
        key = main.ABSCHLUSS_OFFEN + "nextcloud:2025-01"
        with db.engine().begin() as conn:
            conn.execute(insert(db.erledigt).values(schluessel=key, am=db.now_utc() - dt.timedelta(minutes=20)))

        def offen():
            with db.engine().connect() as conn:
                return conn.execute(select(db.erledigt).where(db.erledigt.c.schluessel == key)).first() is not None
        with mock.patch.object(export, "lohnarten", dict):
            with mock.patch.object(nextcloud, "datei_hochladen", side_effect=RuntimeError("HTTP 503")):
                main._abschluss_nachholen()
            self.assertTrue(offen())
            main._abschluss_nachholen()
        self.assertFalse(offen())


class Mails(unittest.TestCase):
    WEG = smtplib.SMTPServerDisconnected("weg")

    def setUp(self):
        with db.engine().begin() as conn:
            for t in (db.mail_offen, db.erledigt):
                conn.execute(t.delete())
        p = mock.patch.object(mail, "aktiv", lambda: True)
        p.start()
        self.addCleanup(p.stop)

    def offen(self):
        with db.engine().connect() as conn:
            return [r["betreff"] for r in conn.execute(select(db.mail_offen).order_by(db.mail_offen.c.id)).mappings()]

    def test_einstufung(self):
        for e, weg, spaeter in ((self.WEG, 1, 1), (TimeoutError(), 1, 1), (smtplib.SMTPAuthenticationError(535, b""), 1, 1),
                                (smtplib.SMTPDataError(550, b""), 0, 0), (smtplib.SMTPDataError(451, b""), 1, 1), (ValueError(), 0, 0),
                                (smtplib.SMTPRecipientsRefused({"a": (550, b"")}), 0, 0),
                                (smtplib.SMTPRecipientsRefused({"a": (450, b"")}), 0, 1)):
            self.assertEqual((mail.server_weg(e), mail.spaeter(e)), (bool(weg), bool(spaeter)), repr(e))

    def test_vormerken_und_nachsenden(self):
        with mock.patch.object(mail, "senden", side_effect=self.WEG) as s:
            main._mails_senden([(["a@x.de"], "eins", "t"), (["b@x.de"], "zwei", "t")])
            self.assertEqual(s.call_count, 1)   # wartet nicht für jede Mail erneut
            main._mails_nachsenden()
        self.assertEqual(self.offen(), ["eins", "zwei"])
        with mock.patch.object(mail, "senden", return_value=True) as s:
            main._mails_nachsenden()
            self.assertEqual(s.call_args_list[0].args, (["a@x.de"], "eins", "t"))
        self.assertEqual(self.offen(), [])

    def test_erinnerung_erst_nach_versand_erledigt(self):
        h = unterlagen.heute()
        with db.engine().begin() as conn:
            conn.execute(update(db.mitarbeiter).values(austritt=None))
            ma = ma_mit(conn)
            conn.execute(update(db.mitarbeiter).where(db.mitarbeiter.c.id == ma["id"]).values(
                austritt=h - dt.timedelta(days=1), zugriff_bis=h + dt.timedelta(days=60)))
        with mock.patch.object(unterlagen, "mail_adressen", lambda *a, **k: ["a@x.de"]):
            for wirkung, aufrufe in ((self.WEG, 1), (None, 1), (None, 0)):   # Ausfall → erneut → fertig
                with mock.patch.object(mail, "senden", side_effect=wirkung, return_value=True) as s:
                    main._austritt_erinnern()
                    self.assertEqual(s.call_count, aufrufe)


if __name__ == "__main__":
    unittest.main()
