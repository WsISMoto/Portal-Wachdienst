# -*- coding: utf-8 -*-
"""Durchlauf über die Schnittstellen mit SQLite und Testanmeldung (ohne Nextcloud)."""
import os
import tempfile
import unittest

_db = os.path.join(tempfile.mkdtemp(), "test.db")
os.environ.update(DATABASE_URL=f"sqlite:///{_db}", DEV_LOGIN="1", NC_URL="", NC_SERVICE_USER="",
                  LOHNART_NETTO="1000", LOHNART_NACHT="1100", SMTP_HOST="",
                  UNTERLAGEN_SCHLUESSEL="ab" * 32, UNTERLAGEN_ORDNER=os.path.join(os.path.dirname(_db), "unterlagen"))

import base64  # noqa: E402
import io  # noqa: E402
import time  # noqa: E402
import zipfile  # noqa: E402
from unittest import mock  # noqa: E402

from starlette.testclient import TestClient  # noqa: E402

from app import db, dienstplan, konten  # noqa: E402
from app.main import app  # noqa: E402

PLAN = {"employees": [{"id": "e1", "name": "Anna Schmidt"}],
        "shifts": [{"code": "F", "name": "Früh", "start": "06:00", "end": "14:00"},
                   {"code": "U", "name": "Urlaub", "start": "", "end": "", "std": ""}],
        "plans": {"2026-12": {"e1": {str(d): "F" for d in range(1, 32)}}}, "month_shifts": {}, "absences": []}


def anmelden(c, user, leitung=False):
    r = c.post("/auth/dev", data={"user": user, "name": user.title(), **({"leitung": "1"} if leitung else {})},
               follow_redirects=False)
    assert r.status_code == 303, r.text


class Ablauf(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        db.reset_engine()
        dienstplan.setze_testdaten(PLAN)
        cls.leitung = TestClient(app)
        cls.leitung.__enter__()
        anmelden(cls.leitung, "chef", leitung=True)
        cls.ma = TestClient(app)
        anmelden(cls.ma, "anna")

    @classmethod
    def tearDownClass(cls):
        cls.leitung.__exit__(None, None, None)

    def test_1_ablauf(self):
        L, M = self.leitung, self.ma
        # Leitung: Mitarbeiter „anna“ ist bei der Anmeldung angelegt worden → zuordnen
        mas = L.get("/api/leitung/mitarbeiter").json()["mitarbeiter"]
        self.assertFalse(any(m["zugang"] == "chef" for m in mas))   # Leitung allein stempelt nicht
        anna = next(m for m in mas if m["zugang"] == "anna")
        r = L.post("/api/leitung/mitarbeiter", json={"id": anna["id"], "dienstplan_id": "e1", "name": "Anna Schmidt",
                                                     "urlaub_tage_jahr": 30, "personalnr": "17"})
        self.assertEqual(r.status_code, 200, r.text)

        # Web-App: stempeln mit Standort
        self.assertIn("Standort", M.post("/api/ich/stempeln", json={"aktion": "auto"}).json()["fehler"])   # Pflicht
        self.assertIn("nur während des Dienstes", M.post("/api/ich/stempeln", json={"aktion": "pause", "lat": 54.3,
                                                                                     "lon": 10.1}).json()["fehler"])
        r = M.post("/api/ich/stempeln", json={"aktion": "auto", "lat": 54.32, "lon": 10.13, "genauigkeit": 15,
                                              "adresse": "Industriestraße 12"})
        self.assertEqual(r.json()["art"], "kommen", r.text)
        self.assertIn("gerade eben", M.post("/api/ich/stempeln", json={"aktion": "auto", "lat": 54.32,
                                                                       "lon": 10.13}).json()["fehler"])
        anw = L.get("/api/leitung/anwesenheit").json()
        a = next(x for x in anw if x["id"] == anna["id"])
        self.assertEqual((a["status"], a["adresse"], a["lat"], a["lon"]), ("da", "Industriestraße 12", 54.32, 10.13))
        bu = L.get(f"/api/leitung/buchungen?ma_id={anna['id']}&monat=" + time.strftime("%Y-%m")).json()["buchungen"]
        self.assertEqual((bu[-1]["lat"], bu[-1]["lon"], bu[-1]["genauigkeit"]), (54.32, 10.13, 15))
        ich = M.get("/api/ich").json()
        self.assertEqual(ich["zustand"], "da")
        self.assertEqual(ich["schicht"]["verlauf"][0]["quelle"], "web")
        self.assertEqual(ich["arten"][0], {"id": "urlaub", "name": "Urlaub"})
        self.assertEqual(M.post("/api/ich/antrag", json={"art": "gibtsnicht", "von": "2026-12-21",
                                                         "bis": "2026-12-21"}).status_code, 400)

        # Korrektur durch die Leitung: Nachtrag mit Grund
        self.assertEqual(L.post("/api/leitung/buchung", json={"ma_id": anna["id"], "zeit": "2026-10-05T06:00",
                                                               "art": "kommen", "grund": ""}).status_code, 400)
        for z, art in (("2026-10-05T06:00", "kommen"), ("2026-10-05T10:00", "pause_start"),
                       ("2026-10-05T10:30", "pause_ende"), ("2026-10-05T14:30", "gehen")):
            r = L.post("/api/leitung/buchung", json={"ma_id": anna["id"], "zeit": z, "art": art, "grund": "Test"})
            self.assertEqual(r.status_code, 200, r.text)
        mon = L.get("/api/leitung/monat?monat=2026-10").json()
        zeile = next(z for z in mon["zeilen"] if z["ma_id"] == anna["id"])
        self.assertEqual(zeile["ist"], 8 * 60)

        # Antrag: Urlaub im Dezember (laut Plan 3 Schichten)
        r = M.get("/api/ich/antrag/vorschau?von=2026-12-21&bis=2026-12-23").json()
        self.assertEqual(r["tage"], 3)
        r = M.post("/api/ich/antrag", json={"art": "urlaub", "von": "2026-12-21", "bis": "2026-12-23"})
        self.assertEqual(r.status_code, 200, r.text)
        offen = L.get("/api/leitung/antraege").json()
        self.assertEqual(len(offen), 1)
        self.assertEqual(L.post(f"/api/leitung/antrag/{offen[0]['id']}", json={"entscheidung": "kenntnis"}).status_code, 400)
        self.assertEqual(L.post(f"/api/leitung/antrag/{offen[0]['id']}", json={"entscheidung": "genehmigt"}).status_code, 200)
        self.assertEqual(M.get("/api/ich").json()["resturlaub"], 27)

        # Krankmeldung: Angabe „AU vom Arzt vorhanden“ ist Pflicht und kommt bei der Leitung an
        r = M.post("/api/ich/antrag", json={"art": "krank", "von": "2026-12-28", "bis": "2026-12-29"})
        self.assertEqual(r.status_code, 400, r.text)
        r = M.post("/api/ich/antrag", json={"art": "krank", "von": "2026-12-28", "bis": "2026-12-29", "au": "ja"})
        self.assertEqual(r.status_code, 200, r.text)
        krank = [a for a in L.get("/api/leitung/antraege").json() if a["art"] == "krank"]
        self.assertEqual(krank[0]["au"], "ja")
        self.assertEqual(next(a for a in M.get("/api/ich").json()["antraege"] if a["id"] == krank[0]["id"])["au"], "ja")
        self.assertEqual(L.post(f"/api/leitung/antrag/{krank[0]['id']}", json={"entscheidung": "kenntnis"}).status_code, 200)
        # AU nachreichen: nur bei eigener Krankmeldung ohne AU
        self.assertEqual(M.post(f"/api/ich/antrag/{krank[0]['id']}/au", json={}).status_code, 400)   # schon „ja“
        r = M.post("/api/ich/antrag", json={"art": "krank", "von": "2027-01-04", "bis": "2027-01-04", "au": "nein"})
        kid = r.json()["id"]
        self.assertEqual(L.post(f"/api/ich/antrag/{kid}/au", json={}).status_code, 400)   # fremde Krankmeldung
        self.assertEqual(M.post(f"/api/ich/antrag/{kid}/au", json={}).status_code, 200)
        self.assertEqual(next(a for a in M.get("/api/ich").json()["antraege"] if a["id"] == kid)["au"], "ja")

        # Rechte
        self.assertEqual(M.get("/api/leitung/monat").status_code, 403)

        # Export, PDF, Abschluss
        r = L.get("/api/leitung/export?monat=2026-10")
        self.assertEqual(r.status_code, 200)
        zf = zipfile.ZipFile(io.BytesIO(r.content))
        self.assertIn("17;Anna Schmidt;Schmidt;Anna;05.10.2026;Montag;06:00;14:30;8,00;0,00;8,00",
                      zf.read("Schichten_2026-10.csv").decode("utf-8-sig"))   # 30 Min. gestempelte Pause: kein weiterer Abzug
        self.assertEqual(zf.read("Lohnarten_2026-10.csv").decode(), "2026;10;17;1000;8,00\r\n")
        pdf = L.get(f"/api/leitung/pdf?monat=2026-10&ma_id={anna['id']}")
        self.assertTrue(pdf.content.startswith(b"%PDF"))
        r = L.post("/api/leitung/abschluss?monat=2026-10&trotzdem=1", json={})
        self.assertEqual(r.status_code, 200, r.text)
        r = L.post("/api/leitung/buchung", json={"ma_id": anna["id"], "zeit": "2026-10-06T06:00", "art": "kommen",
                                                  "grund": "zu spät"})
        self.assertIn("abgeschlossen", r.json()["fehler"])
        self.assertTrue(L.get("/api/leitung/monat?monat=2026-10").json()["abgeschlossen"])

        # Seiten
        self.assertEqual(L.get("/terminal").status_code, 404)
        self.assertEqual(L.get("/auth/callback").status_code, 404)   # keine Nextcloud-Anmeldung mehr
        self.assertEqual(L.get("/leitung").status_code, 200)
        self.assertEqual(M.get("/leitung").status_code, 403)
        self.assertEqual(L.get("/gesund").json()["ok"], True)
        ds = TestClient(app).get("/datenschutz")   # öffentlich, Fristen aus der Konfiguration eingesetzt
        self.assertEqual(ds.status_code, 200)
        self.assertIn("90 Tagen", ds.text)
        self.assertIn("bitte in der .env eintragen: FIRMA_NAME", ds.text)
        self.assertIn("bitte in der .env eintragen: AUFSICHTSBEHOERDE", ds.text)
        self.assertNotIn("{{", ds.text)


    def test_2_zugaenge(self):
        """Einladung → Passwort + Authenticator → Anmeldung; Sperre; Zurücksetzen meldet ab; Deaktivieren."""
        L = self.leitung
        mas = L.get("/api/leitung/mitarbeiter").json()["mitarbeiter"]
        ma = L.post("/api/leitung/mitarbeiter", json={"name": "Ben Berg", "personalnr": "18"}).json()["id"]
        r = L.post("/api/leitung/konto", json={"name": "Ben Berg", "benutzer": "Ben.Berg", "email": "ben@test",
                                               "rolle": "mitarbeiter", "ma_id": ma})
        self.assertEqual(r.status_code, 200, r.text)
        link = r.json()["link"]
        token = link.rsplit("/", 1)[1]
        self.assertEqual(L.post("/api/leitung/konto", json={"name": "X", "benutzer": "ben.berg"}).status_code, 400)
        self.assertEqual(L.post("/api/leitung/konto", json={"name": "Y", "benutzer": "y", "ma_id": ma}).status_code,
                         400)   # Mitarbeiter hat schon einen Zugang
        self.assertTrue(any(m["zugang"] == "ben.berg" for m in L.get("/api/leitung/mitarbeiter").json()["mitarbeiter"]))
        self.assertTrue(len(mas) >= 1)

        B = TestClient(app)
        self.assertEqual(B.get("/api/ich").status_code, 401)
        info = B.get(f"/api/einladung/{token}").json()
        self.assertEqual(info["benutzer"], "ben.berg")
        self.assertIn("<svg", info["qr"])
        geheim = info["geheim"].replace(" ", "")
        code = konten.totp_code(geheim)
        self.assertIn("mindestens", B.post(f"/api/einladung/{token}", json={"passwort": "kurz", "passwort2": "kurz",
                                                                            "code": code}).json()["fehler"])
        pw = "Sonnenblume im Mai 7"
        self.assertEqual(B.post(f"/api/einladung/{token}", json={"passwort": pw, "passwort2": pw,
                                                                 "code": "000000"}).status_code, 400)
        r = B.post(f"/api/einladung/{token}", json={"passwort": pw, "passwort2": pw, "code": code})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(B.get("/api/ich").json()["name"], "Ben Berg")
        self.assertEqual(B.get(f"/api/einladung/{token}").status_code, 404)   # Link nur einmal gültig

        # neu anmelden: derselbe Code gilt nicht zweimal, der nächste schon
        B2 = TestClient(app)
        self.assertEqual(B2.post("/api/anmelden", json={"benutzer": "ben.berg", "passwort": pw, "code": code}
                                 ).status_code, 401)
        naechster = konten.totp_code(geheim, time.time() + 30)
        r = B2.post("/api/anmelden", json={"benutzer": "BEN@test", "passwort": pw, "code": naechster, "ziel": "//x"})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(r.json()["ziel"], "/")
        self.assertEqual(B2.get("/api/ich").status_code, 200)

        # Sperre nach Fehlversuchen
        B3 = TestClient(app)
        for _ in range(5):
            self.assertEqual(B3.post("/api/anmelden", json={"benutzer": "ben.berg", "passwort": "falsch falsch",
                                                            "code": "123456"}).status_code, 401)
        r = B3.post("/api/anmelden", json={"benutzer": "ben.berg", "passwort": pw,
                                           "code": konten.totp_code(geheim, time.time() + 60)})
        self.assertEqual(r.status_code, 429)
        kid = next(k for k in L.get("/api/leitung/konten").json()["konten"] if k["benutzer"] == "ben.berg")["id"]
        self.assertTrue(next(k for k in L.get("/api/leitung/konten").json()["konten"] if k["id"] == kid)["gesperrt"])

        # Zurücksetzen: alle Sitzungen abgemeldet, neuer Link
        r = L.post(f"/api/leitung/konto/{kid}/link", json={})
        self.assertEqual(r.status_code, 200)
        self.assertEqual(B.get("/api/ich").status_code, 401)
        self.assertEqual(B2.get("/api/ich").status_code, 401)
        self.assertEqual(B.get(f"/api/einladung/{token}").status_code, 404)   # alter Link ungültig
        self.assertEqual(B.get(f"/api/einladung/{r.json()['link'].rsplit('/', 1)[1]}").status_code, 200)

        # Rechte: Mitarbeiter darf keine Zugänge verwalten; Leitung kann sich nicht selbst entmachten
        self.assertEqual(self.ma.get("/api/leitung/konten").status_code, 403)
        chef = next(k for k in L.get("/api/leitung/konten").json()["konten"] if k["benutzer"] == "chef")
        self.assertEqual(L.post("/api/leitung/konto", json={**chef, "rolle": "mitarbeiter"}).status_code, 400)

        # Deaktivieren
        anna = next(k for k in L.get("/api/leitung/konten").json()["konten"] if k["benutzer"] == "anna")
        self.assertEqual(L.post("/api/leitung/konto", json={**anna, "aktiv": False}).status_code, 200)
        self.assertEqual(self.ma.get("/api/ich").status_code, 401)
        self.assertEqual(L.post("/api/leitung/konto", json={**anna, "aktiv": True}).status_code, 200)

    def test_3_standort(self):
        anmelden(self.ma, "anna")
        with mock.patch("app.logik.stempeln", return_value={"ok": True}) as st:
            r = self.ma.post("/api/ich/stempeln", json={"aktion": "auto", "lat": 1, "lon": 2, "adresse": "Hafen"})
            self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(st.call_args[0][4], {"lat": 1.0, "lon": 2.0, "genauigkeit": 0, "adresse": "Hafen"})

    def test_4_unterlagen(self):
        """Sammel-PDF → nach Pers.-Nr. aufgeteilt → Entwurf → Freigabe → Mitarbeiter sieht nur seine."""
        from reportlab.pdfgen import canvas
        L, M = self.leitung, self.ma
        anmelden(M, "anna")
        C = TestClient(app)
        anmelden(C, "carl")
        mas = L.get("/api/leitung/mitarbeiter").json()["mitarbeiter"]
        carl = next(m for m in mas if m["zugang"] == "carl")
        L.post("/api/leitung/mitarbeiter", json={"id": carl["id"], "name": "Carl Clausen", "personalnr": "19"})

        buf = io.BytesIO()
        cv = canvas.Canvas(buf)
        for nr in ("17", "17", "19", "999"):   # Anna 2 Seiten, Carl 1 Seite, unbekannte Nummer
            cv.drawString(72, 760, f"Pers.-Nr. {nr}")
            cv.drawString(72, 740, "Abrechnung der Brutto-Netto-Bezüge November 2026")
            cv.showPage()
        cv.save()
        r = L.post("/api/leitung/unterlagen", data={"art": "lohnabrechnung"},
                   files=[("dateien", ("Abrechnungen_11_2026.pdf", buf.getvalue(), "application/pdf"))])
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(len(r.json()["ids"]), 3)
        entw = L.get("/api/leitung/unterlagen?status=entwurf").json()["dokumente"]
        self.assertEqual(len(entw), 3)
        a = next(d for d in entw if d["ma_name"] == "Anna Schmidt")
        self.assertEqual((a["art"], a["zeitraum"]), ("lohnabrechnung", "2026-11"))
        offen = next(d for d in entw if not d["ma_id"])
        self.assertIn("999", offen["hinweis"])
        lohn = lambda: [d for d in M.get("/api/ich/unterlagen").json()["dokumente"] if d["art"] == "lohnabrechnung"]
        vorher = M.get("/api/ich/unterlagen").json()["dokumente"]   # Arbeitszeitnachweis vom Monatsabschluss
        self.assertEqual([d["art"] for d in vorher], ["arbeitszeitnachweis"])
        self.assertEqual(lohn(), [])   # Entwurf: noch unsichtbar
        self.assertEqual(M.get(f"/api/unterlagen/{a['id']}").status_code, 400)

        # Freigabe (die unzugeordnete Seite bleibt Entwurf und wird verworfen)
        r = L.post("/api/leitung/unterlagen/freigeben", json={"ids": [d["id"] for d in entw if d["ma_id"]]})
        self.assertEqual(r.json()["anzahl"], 2, r.text)
        self.assertEqual(L.post(f"/api/leitung/unterlagen/{offen['id']}/loeschen", json={}).status_code, 200)
        self.assertEqual(L.get("/api/leitung/unterlagen?status=entwurf").json()["dokumente"], [])

        ich = lohn()
        self.assertEqual(len(ich), 1)
        self.assertTrue(ich[0]["neu"])
        self.assertEqual(M.get("/api/ich").json()["unterlagen_neu"], 2)   # Nachweis + Abrechnung
        pdf = M.get(f"/api/unterlagen/{ich[0]['id']}")
        self.assertTrue(pdf.content.startswith(b"%PDF"))
        from pypdf import PdfReader
        self.assertEqual(len(PdfReader(io.BytesIO(pdf.content)).pages), 2)
        self.assertFalse(lohn()[0]["neu"])
        self.assertEqual(C.get(f"/api/unterlagen/{ich[0]['id']}").status_code, 400)   # fremdes Dokument
        zf = zipfile.ZipFile(io.BytesIO(M.get("/api/ich/unterlagen.zip").content))
        self.assertEqual(len(zf.namelist()), 2)
        abrufe = L.get(f"/api/leitung/unterlagen/{ich[0]['id']}/abrufe").json()
        self.assertEqual({x["art"] for x in abrufe}, {"ansehen", "zip"})
        self.assertTrue(all(x["eigener"] for x in abrufe))
        frei = L.get("/api/leitung/unterlagen").json()["dokumente"]
        self.assertIsNotNone(next(d for d in frei if d["id"] == ich[0]["id"])["erster_abruf"])

        # Einzeldokument direkt für einen Mitarbeiter; Datei liegt verschlüsselt auf der Platte
        r = L.post("/api/leitung/unterlagen", data={"art": "bescheinigung", "ma_id": str(carl["id"])},
                   files=[("dateien", ("Bescheinigung.pdf", b"%PDF-1.4 test", "application/pdf"))])
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(L.post("/api/leitung/unterlagen", data={"art": "bescheinigung"},
                                files=[("dateien", ("x.exe", b"MZ", "application/octet-stream"))]).status_code, 400)

        # Stundennachweise: Sammel-PDF wird wie Lohnabrechnungen nach Pers.-Nr. aufgeteilt,
        # mehrere Dateien in einem Hochladevorgang werden alle übernommen
        def sammel(monat):
            b = io.BytesIO()
            cv = canvas.Canvas(b)
            for nr in ("17", "19"):
                cv.drawString(72, 760, f"Pers.-Nr. {nr}")
                cv.drawString(72, 740, f"Stundenerfassung {monat} 2026")
                cv.showPage()
            cv.save()
            return b.getvalue()
        r = L.post("/api/leitung/unterlagen", data={"art": "stundennachweis"},
                   files=[("dateien", ("Stunden_11_2026.pdf", sammel("November"), "application/pdf")),
                          ("dateien", ("Stunden_10_2026.pdf", sammel("Oktober"), "application/pdf"))])
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(len(r.json()["ids"]), 4)
        # dieselbe Datei noch einmal (auch neu erzeugt = andere Bytes, gleicher Text) → wird übersprungen
        r = L.post("/api/leitung/unterlagen", data={"art": "stundennachweis"},
                   files=[("dateien", ("Stunden_11_2026_neu.pdf", sammel("November"), "application/pdf"))])
        self.assertEqual((r.json()["ids"], r.json()["doppelt"]), ([], 2))
        self.assertEqual(L.get("/api/leitung/unterlagen/doppelte").json()["anzahl"], 0)
        entw = L.get("/api/leitung/unterlagen?status=entwurf").json()["dokumente"]
        st = [d for d in entw if d["art"] == "stundennachweis"]
        self.assertEqual(len(st), 4)
        self.assertEqual({d["ma_name"] for d in st}, {"Anna Schmidt", "Carl Clausen"})
        r = L.post("/api/leitung/unterlagen", data={"art": "lohnabrechnung", "ma_id": str(carl["id"])},
                   files=[("dateien", (f"Abrechnung_{m}.pdf", b"%PDF-1.4 x" + bytes([m]), "application/pdf"))
                          for m in (9, 10, 11)])
        self.assertEqual(len(r.json()["ids"]), 3)
        ordner = os.environ["UNTERLAGEN_ORDNER"]
        for wurzel, _, dateien in os.walk(ordner):
            for n in dateien:
                with open(os.path.join(wurzel, n), "rb") as f:
                    self.assertNotIn(b"%PDF", f.read())

    def test_5_brett(self):
        L, M = self.leitung, self.ma
        anmelden(M, "anna")
        self.assertEqual(M.post("/api/brett", data={"titel": "Darf ich?"}).status_code, 400)   # nur die Leitung
        r = L.post("/api/brett", data={"titel": "Neue Dienstanweisung", "text": "Bitte lesen.", "bestaetigen": "1",
                                       "angeheftet": "1", "beschreibung": ["Dienstanweisung", "Lageplan"]},
                   files=[("anhang", ("Anweisung.pdf", b"%PDF-1.4 x", "application/pdf")),
                          ("anhang", ("Plan.png", b"PNGDATA", "image/png"))])
        self.assertEqual(r.status_code, 200, r.text)
        mid = r.json()["id"]
        self.assertEqual(M.get("/api/ich").json()["brett_neu"], 1)
        m = next(x for x in M.get("/api/brett").json()["mitteilungen"] if x["id"] == mid)
        self.assertTrue(m["neu"] and m["bestaetigen"] and not m["bestaetigt"])
        self.assertEqual(M.get("/api/ich").json()["brett_neu"], 0)   # beim Anzeigen gelesen
        a = m["anhaenge"]
        self.assertEqual([(x["name"], x["beschreibung"], x["bild"]) for x in a],
                         [("Anweisung.pdf", "Dienstanweisung", False), ("Plan.png", "Lageplan", True)])
        self.assertEqual(M.get(f"/api/brett/{mid}/anhang/{a[0]['id']}").content, b"%PDF-1.4 x")
        self.assertEqual(M.get(f"/api/brett/{mid}/anhang/{a[1]['id']}").content, b"PNGDATA")
        self.assertNotEqual(M.get(f"/api/brett/{mid}/anhang/{a[1]['id'] + 99}").status_code, 200)
        self.assertEqual(M.post(f"/api/brett/{mid}/bestaetigen", json={}).status_code, 200)
        stand = L.get(f"/api/brett/{mid}/stand").json()
        anna = next(x for x in stand if x["name"] == "Anna")
        self.assertIsNotNone(anna["bestaetigt"])
        self.assertNotEqual(M.get(f"/api/brett/{mid}/stand").status_code, 200)
        # weitere Dokumente hinzufügen, einzeln und mehrere entfernen – nur die Leitung
        neu = [("anhang", ("Tarif.pdf", b"%PDF-1.4 t", "application/pdf")), ("anhang", ("Liste.pdf", b"%PDF-1.4 l", "application/pdf"))]
        self.assertNotEqual(M.post(f"/api/brett/{mid}/anhaenge", files=neu).status_code, 200)
        r = L.post(f"/api/brett/{mid}/anhaenge", data={"beschreibung": ["Tarifvertrag 2027", ""]}, files=neu)
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(r.json()["anzahl"], 2)
        b = next(x for x in L.get("/api/brett").json()["mitteilungen"] if x["id"] == mid)["anhaenge"]
        self.assertEqual([(x["name"], x["beschreibung"]) for x in b],
                         [("Anweisung.pdf", "Dienstanweisung"), ("Plan.png", "Lageplan"),
                          ("Tarif.pdf", "Tarifvertrag 2027"), ("Liste.pdf", "")])
        self.assertEqual(M.get(f"/api/brett/{mid}/anhang/{b[2]['id']}").content, b"%PDF-1.4 t")
        self.assertNotEqual(M.post(f"/api/brett/{mid}", json={"anhaenge_entfernen": [b[0]["id"]]}).status_code, 200)
        self.assertEqual(L.post(f"/api/brett/{mid}", json={"anhaenge_entfernen": [b[1]["id"]]}).status_code, 200)
        self.assertEqual(L.post(f"/api/brett/{mid}", json={"anhaenge_entfernen": [b[0]["id"], b[3]["id"]]}).status_code, 200)
        self.assertNotEqual(L.post(f"/api/brett/{mid}", json={"anhaenge_entfernen": [b[0]["id"]]}).status_code, 200)
        rest = next(x for x in L.get("/api/brett").json()["mitteilungen"] if x["id"] == mid)["anhaenge"]
        self.assertEqual([x["name"] for x in rest], ["Tarif.pdf"])
        self.assertNotEqual(M.get(f"/api/brett/{mid}/anhang/{b[1]['id']}").status_code, 200)
        zuviel = [("anhang", (f"d{i}.pdf", b"%PDF-1.4", "application/pdf")) for i in range(20)]
        self.assertEqual(L.post(f"/api/brett/{mid}/anhaenge", files=zuviel).status_code, 400)   # 1 + 20 > 20
        self.assertNotEqual(M.post(f"/api/brett/{mid}", json={"loeschen": True}).status_code, 200)
        self.assertEqual(L.post(f"/api/brett/{mid}", json={"loeschen": True}).status_code, 200)
        self.assertNotEqual(M.get(f"/api/brett/{mid}/anhang/{a[0]['id']}").status_code, 200)

    def test_6_ausgeschieden(self):
        """Nach dem Austritt nur noch Unterlagen; nach Zugriffsende keine Anmeldung mehr."""
        import datetime as dt
        L, M = self.leitung, self.ma
        anmelden(M, "anna")
        anna = next(m for m in L.get("/api/leitung/mitarbeiter").json()["mitarbeiter"] if m["zugang"] == "anna")
        gestern = dt.date.today() - dt.timedelta(days=1)
        r = L.post("/api/leitung/mitarbeiter", json={**anna, "austritt": gestern.isoformat(), "zugriff_bis": None})
        self.assertEqual(r.status_code, 200, r.text)
        anna = next(m for m in L.get("/api/leitung/mitarbeiter").json()["mitarbeiter"] if m["id"] == anna["id"])
        self.assertTrue(anna["ehemalig"])
        self.assertGreater(anna["zugriff_bis"], dt.date.today().isoformat())   # Standard: + 3 Monate
        ich = M.get("/api/ich").json()
        self.assertTrue(ich["ehemalig"])
        self.assertEqual(len(M.get("/api/ich/unterlagen").json()["dokumente"]), 2)
        self.assertEqual(M.get("/api/brett").status_code, 400)
        self.assertNotEqual(M.post("/api/ich/stempeln", json={"aktion": "auto"}).status_code, 200)
        self.assertEqual(M.get("/api/ich/unterlagen.zip").status_code, 200)
        # Zugriffsende vorbei → abgemeldet
        r = L.post("/api/leitung/mitarbeiter", json={**anna, "austritt": (gestern - dt.timedelta(days=100)).isoformat(),
                                                     "zugriff_bis": gestern.isoformat()})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(M.get("/api/ich").status_code, 401)
        self.assertTrue(next(m for m in L.get("/api/leitung/mitarbeiter").json()["mitarbeiter"]
                             if m["id"] == anna["id"])["gesperrt"])
        # Wieder rückgängig (für spätere Läufe)
        L.post("/api/leitung/mitarbeiter", json={**anna, "austritt": None, "zugriff_bis": None})

    def test_7_email_und_alle_gelesen(self):
        L = self.leitung
        D = TestClient(app)
        anmelden(D, "dora")
        dora = next(m for m in L.get("/api/leitung/mitarbeiter").json()["mitarbeiter"] if m["zugang"] == "dora")
        # Mitarbeiter ändert seine E-Mail selbst → steht danach auch bei der Leitung
        r = D.post("/api/ich/zugang", json={"email": "dora.neu@x.invalid", "email_privat": "dora@privat.invalid"})
        self.assertEqual(r.status_code, 200, r.text)
        k = next(k for k in L.get("/api/leitung/konten").json()["konten"] if k["benutzer"] == "dora")
        self.assertEqual((k["email"], k["email_privat"]), ("dora.neu@x.invalid", "dora@privat.invalid"))
        self.assertEqual(D.get("/api/ich/unterlagen").json()["email"], "dora.neu@x.invalid")
        self.assertIn("Ungültige", D.post("/api/ich/zugang", json={"email": "kaputt"}).json()["fehler"])
        self.assertIn("Benachrichtigungen", D.post("/api/ich/zugang", json={"email": ""}).json()["fehler"])
        # „Alle als gelesen markieren“
        for i in (1, 2):
            r = L.post("/api/leitung/unterlagen", data={"art": "bescheinigung", "ma_id": str(dora["id"])},
                       files=[("dateien", (f"B{i}.pdf", b"%PDF-1.4 dora" + bytes([i]), "application/pdf"))])
            L.post("/api/leitung/unterlagen/freigeben", json={"ids": r.json()["ids"]})
        self.assertEqual(D.get("/api/ich").json()["unterlagen_neu"], 2)
        self.assertEqual(D.post("/api/ich/unterlagen/gelesen", json={}).json()["anzahl"], 2)
        self.assertEqual(D.get("/api/ich").json()["unterlagen_neu"], 0)
        self.assertFalse(any(d["neu"] for d in D.get("/api/ich/unterlagen").json()["dokumente"]))
        # Urlaub „genommen“ als Von–Bis: Tage rechnet das Portal (5-Tage-Woche, ohne Feiertage), je Jahr ein Eintrag
        mas = L.get("/api/leitung/mitarbeiter").json()["mitarbeiter"]
        dora_alt = next(m for m in mas if m["zugang"] == "dora")
        L.post("/api/leitung/mitarbeiter", json={**dora_alt, "tage_woche": 5, "urlaub_tage_jahr": 30})
        self.assertEqual(L.get(f"/api/leitung/urlaub/tage?ma_id={dora['id']}&von=2027-03-01&bis=2027-03-07")
                         .json()["tage"], 5)
        self.assertIn("Bis", L.post("/api/leitung/urlaub", json={"ma_id": dora["id"], "art": "genommen",
                                                               "von": "2027-03-05", "bis": "2027-03-01"}).json()["fehler"])
        r = L.post("/api/leitung/urlaub", json={"ma_id": dora["id"], "art": "genommen", "von": "2026-12-28",
                                                "bis": "2027-01-04", "bemerkung": "vor dem Portal"})
        self.assertEqual((r.status_code, r.json()["tage"]), (200, 5), r.text)   # 28.–31.12. = 4, 4.1. = 1 (1.1. Feiertag)
        e26 = [e for e in L.get(f"/api/leitung/urlaub?ma_id={dora['id']}&jahr=2026").json()["eintraege"]
               if e["art"] == "genommen"]
        self.assertEqual(sorted((e["datum"], e["bis"], e["tage"]) for e in e26),
                         [("2026-12-28", "2026-12-31", 4), ("2027-01-01", "2027-01-04", 1)])
        # Alte Doppelte (vor der Prüfung hochgeladen) aufräumen: das freigegebene bleibt, der Entwurf geht
        from app import unterlagen
        with db.engine().begin() as c:
            unterlagen.anlegen(c, b"%PDF-1.4 dora" + bytes([1]), ma_id=dora["id"], art="bescheinigung",
                               dateiname="B1.pdf")
        self.assertEqual(L.get("/api/leitung/unterlagen/doppelte").json()["anzahl"], 1)
        self.assertEqual(L.post("/api/leitung/unterlagen/doppelte", json={}).json()["anzahl"], 1)
        self.assertEqual(L.get("/api/leitung/unterlagen/doppelte").json()["anzahl"], 0)
        self.assertEqual(len([d for d in D.get("/api/ich/unterlagen").json()["dokumente"]]), 2)


class Konten(unittest.TestCase):
    def test_passwort_und_totp(self):
        h = konten.passwort_hash("geheimes Passwort")
        self.assertTrue(konten.passwort_ok("geheimes Passwort", h))
        self.assertFalse(konten.passwort_ok("geheimes passwort", h))
        # RFC 6238 Testvektor (SHA1, Geheimnis „12345678901234567890“): 59 s → 287082
        g = base64.b32encode(b"12345678901234567890").decode()
        self.assertEqual(konten.totp_code(g, 59), "287082")
        self.assertEqual(konten.totp_pruefen(g, "287 082", t=59), 1)
        self.assertIsNone(konten.totp_pruefen(g, "287082", letzter="1", t=59))


if __name__ == "__main__":
    unittest.main()
