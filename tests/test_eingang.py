# -*- coding: utf-8 -*-
"""Ein Eingangsordner: Art und Mitarbeiter werden am Dateinamen (bzw. PDF-Text) erkannt."""
import io
import unittest
from unittest import mock

from sqlalchemy import insert, select

from tests import test_api  # noqa: F401  (richtet Test-Datenbank und Ablage ein)
from app import config, db, unterlagen


def pdf(text):
    from reportlab.pdfgen import canvas
    b = io.BytesIO()
    c = canvas.Canvas(b)
    c.drawString(72, 760, text)
    c.save()
    return b.getvalue()


class Eingang(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with db.engine().begin() as c:
            for name, nr in (("Tim Testmann", "88123"), ("Uwe Ünger", "88124")):
                if not c.execute(select(db.mitarbeiter.c.id).where(db.mitarbeiter.c.personalnr == nr)).first():
                    c.execute(insert(db.mitarbeiter).values(name=name, personalnr=nr, aktiv=True,
                                                            soll_min_monat=0))

    def ma(self, c, nr):
        return c.execute(select(db.mitarbeiter.c.id).where(db.mitarbeiter.c.personalnr == nr)).scalar()

    def test_art_aus_name(self):
        f = unterlagen._art_aus_name
        self.assertEqual(f("Lohnabrechnung_2026-11_88123.pdf"), "lohnabrechnung")
        self.assertEqual(f("Abrechnung Tim Testmann Nov.pdf"), "lohnabrechnung")
        self.assertEqual(f("88123 Lohnsteuerbescheinigung 2025.pdf"), "lohnsteuerbescheinigung")
        self.assertEqual(f("Stundenerfassung_11_2026.pdf"), "stundennachweis")
        self.assertEqual(f("Arbeitsvertrag Testmann.pdf"), "arbeitsvertrag")
        self.assertEqual(f("Bescheinigung_Arbeitgeber.pdf"), "bescheinigung")
        self.assertIsNone(f("Foto.png"))

    def test_mitarbeiter_aus_name(self):
        with db.engine().begin() as c:
            tim, uwe = self.ma(c, "88123"), self.ma(c, "88124")
            self.assertEqual(unterlagen.ma_aus_name(c, "Lohnabrechnung_2026-11_88123.pdf"), tim)   # Monat ist keine Nr.
            self.assertEqual(unterlagen.ma_aus_name(c, "Testmann, Tim - Vertrag.pdf"), tim)
            self.assertEqual(unterlagen.ma_aus_name(c, "Uwe_Uenger_Bescheinigung.pdf"), uwe)
            self.assertIsNone(unterlagen.ma_aus_name(c, "Bescheinigung.pdf"))
            self.assertIsNone(unterlagen.ma_aus_name(c, "88123_88124.pdf"))   # nicht eindeutig

    def test_datei_wird_erkannt(self):
        with db.engine().begin() as c:
            tim = self.ma(c, "88123")
            ids = unterlagen.eingang_datei(c, "Arbeitsvertrag_Tim_Testmann_2026-12.pdf", pdf("Vertrag eins"))
            d = c.execute(select(db.dokument).where(db.dokument.c.id == ids[0])).mappings().first()
            self.assertEqual((d["art"], d["ma_id"], d["zeitraum"], d["status"]), ("arbeitsvertrag", tim, "2026-12",
                                                                                 "entwurf"))
            # gleiche Datei noch einmal → übersprungen
            self.assertEqual(unterlagen.eingang_datei(c, "Arbeitsvertrag_Tim_Testmann_2026-12.pdf",
                                                      pdf("Vertrag eins")), [])
            # unbekannter Name, aber „Pers.-Nr.“ im PDF-Text
            ids = unterlagen.eingang_datei(c, "Scan_0815.pdf", pdf("Pers.-Nr. 88124 Meldebescheinigung"))
            d = c.execute(select(db.dokument).where(db.dokument.c.id == ids[0])).mappings().first()
            self.assertEqual((d["art"], d["ma_id"]), ("sonstiges", self.ma(c, "88124")))
            # gar nichts erkannt → Entwurf ohne Mitarbeiter, die Leitung ordnet zu
            ids = unterlagen.eingang_datei(c, "Unbekannt.pdf", pdf("Irgendwas"))
            d = c.execute(select(db.dokument).where(db.dokument.c.id == ids[0])).mappings().first()
            self.assertIsNone(d["ma_id"])

    def test_sammel_pdf_im_eingang(self):
        from reportlab.pdfgen import canvas
        b = io.BytesIO()
        cv = canvas.Canvas(b)
        for nr in ("88123", "88124"):
            cv.drawString(72, 760, f"Pers.-Nr. {nr}")
            cv.drawString(72, 740, "Abrechnung Januar 2031")
            cv.showPage()
        cv.save()
        with db.engine().begin() as c:
            ids = unterlagen.eingang_datei(c, "Abrechnungen_gesamt.pdf", b.getvalue())
            self.assertEqual(len(ids), 2)

    def test_lose_datei_im_ordner(self):
        bewegt = []
        liste = [{"name": "Bescheinigung_Tim_Testmann_2027-01.pdf", "ordner": False}]
        with mock.patch.multiple(config, NC_ORDNER_UNTERLAGEN_EINGANG="Eingang"), \
                mock.patch.object(unterlagen.nextcloud, "ordner_liste", return_value=liste), \
                mock.patch.object(unterlagen.nextcloud, "datei_lesen",
                                  return_value=(200, pdf("Bescheinigung lose"), None)), \
                mock.patch.object(unterlagen.nextcloud, "verschieben", side_effect=lambda a, b: bewegt.append((a, b))):
            with db.engine().begin() as c:
                self.assertEqual(unterlagen.eingang_einlesen(c), 1)
        self.assertEqual(bewegt[0][0], "Eingang/Bescheinigung_Tim_Testmann_2027-01.pdf")
        self.assertIn("/verarbeitet/", bewegt[0][1])

    def test_exportordner(self):
        """Ordner heißt wie die Firma (keine Pers.-Nr.): Mitarbeiter aus dem Dateinamen, danach verschwinden die Ordner."""
        baum = {"Eingang": ["Firma_2026_November"], "Eingang/Firma_2026_November": ["Stunden-Einzelnachweis"],
                "Eingang/Firma_2026_November/Stunden-Einzelnachweis": ["Stunden-Einzelnachweis_2026_November_88123_Testmann_Tim.pdf"]}
        geloescht = []

        def liste(pfad):
            return [{"name": n, "ordner": f"{pfad}/{n}" in baum} for n in baum.get(pfad, [])]

        def verschieben(a, b):
            baum[a.rsplit("/", 1)[0]].remove(a.rsplit("/", 1)[1])

        def loeschen(p):
            geloescht.append(p)
            baum.get(p.rsplit("/", 1)[0], []).remove(p.rsplit("/", 1)[1])

        with mock.patch.multiple(config, NC_ORDNER_UNTERLAGEN_EINGANG="Eingang"), \
                mock.patch.object(unterlagen.nextcloud, "ordner_liste", side_effect=liste), \
                mock.patch.object(unterlagen.nextcloud, "ordner_leer", side_effect=lambda p: not liste(p)), \
                mock.patch.object(unterlagen.nextcloud, "datei_lesen", return_value=(200, pdf("Einzelnachweis"), None)), \
                mock.patch.object(unterlagen.nextcloud, "verschieben", side_effect=verschieben), \
                mock.patch.object(unterlagen.nextcloud, "datei_loeschen", side_effect=loeschen):
            with db.engine().begin() as c:
                self.assertEqual(unterlagen.eingang_einlesen(c), 1)
                d = c.execute(select(db.dokument).order_by(db.dokument.c.id.desc())).mappings().first()
                self.assertEqual((d["art"], d["ma_id"], d["zeitraum"], d["titel"]),
                                 ("stundennachweis", self.ma(c, "88123"), "2026-11", "Stundennachweis 11/2026"))
        self.assertEqual(geloescht, ["Eingang/Firma_2026_November/Stunden-Einzelnachweis", "Eingang/Firma_2026_November"])


if __name__ == "__main__":
    unittest.main()
