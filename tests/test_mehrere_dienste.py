# -*- coding: utf-8 -*-
"""Mehrere Dienste an einem Tag: „XA+XB“ = erst XA, danach XB (Fälle wie MehrereDiensteTests.cs in Dienstplan Wachdienst)."""
import datetime as dt
import unittest
from unittest import mock

from tests import test_api  # noqa: F401  (richtet die Test-Datenbank ein)
from app import config, db, dienstplan, logik, plan_veroeffentlichen, stundenlohn, vertretung


def daten(**tage_e1):
    shifts = [{"code": c, "name": c, "start": a, "end": b}
              for c, a, b in (("XA", "06:00", "14:00"), ("XB", "15:00", "19:00"), ("XN", "22:00", "06:00"))]
    shifts += [{"code": "u", "name": "Urlaub", "std": "8"}]
    return {"shifts": shifts, "employees": [{"id": "e1", "name": "Eins"}, {"id": "e2", "name": "Zwei"}],
            "plans": {"2026-12": {"e1": {k[1:]: v for k, v in tage_e1.items()}}}}


T7 = dt.date(2026, 12, 7)


class MehrereDienste(unittest.TestCase):
    def test_teile_und_eintraege(self):
        self.assertEqual(dienstplan.teile("XA+XB"), ["XA", "XB"])
        self.assertEqual(dienstplan.teile(""), [])
        d = daten(t7="XA+XB")
        d["day_times"] = {"2026-12": {"e1": {"7": {"code": "XB", "start": "16:00", "end": "20:00"}}}}
        a, b = dienstplan.eintraege(d, "e1", T7, nur_veroeffentlicht=False)
        self.assertEqual((a["code"], f"{a['start']:%H:%M}"), ("XA", "06:00"))
        self.assertEqual((b["code"], f"{b['start']:%H:%M}"), ("XB", "16:00"))   # Einzelzeit nur für XB
        self.assertEqual(dienstplan.eintrag(d, "e1", T7, nur_veroeffentlicht=False)["code"], "XA")

    def test_soll_und_naechste_schicht(self):
        d = daten(t7="XA+XB")
        with mock.patch.object(dienstplan, "veroeffentlicht", return_value=True):
            self.assertEqual(logik.soll_monat({"soll_min_monat": None, "dienstplan_id": "e1"}, 2026, 12, d)[0], 720)
            self.assertEqual(dienstplan.naechste_schicht(d, "e1", dt.datetime(2026, 12, 7, 10))["code"], "XB")

    def test_stundenlohn_summiert(self):
        d = daten(t7="XA+XB")
        emp = {"id": "e1", "stundenlohn": "6"}
        self.assertEqual(stundenlohn.tages_stunden(d, emp, T7, "XA+XB"), 12)
        self.assertEqual(stundenlohn.lohn_stunden(d, emp, 2026, 12), 12)

    def test_ruhezeit_alle_dienste(self):
        d = daten()
        d["plans"]["2026-12"]["e2"] = {"7": "XA+XN"}   # XN bis 06:00 → XB 15:00 am 8. = 9 Std.
        tag = dt.date(2026, 12, 8)
        k = vertretung.kandidaten(d, "e1", tag, "XB", dt.datetime(2026, 12, 8, 15), dt.datetime(2026, 12, 8, 19))
        self.assertNotIn("e2", k)

    def test_krank_ergibt_anfrage_je_dienst(self):
        tag = dt.datetime.now(vertretung.TZ).date() + dt.timedelta(days=3)
        d = daten()
        d["plans"] = {f"{tag:%Y-%m}": {"md1": {str(tag.day): "XA+XB"}}}
        with db.engine().begin() as c:
            for _ in range(2):   # zweite Meldung legt nichts Neues an
                vertretung.aus_antrag(c, d, {"dienstplan_id": "md1", "id": None}, tag, tag)
            codes = [r[0] for r in c.execute(db.vertretung.select().with_only_columns(db.vertretung.c.code)
                                             .where(db.vertretung.c.emp == "md1").order_by(db.vertretung.c.start))]
            c.execute(db.vertretung.delete().where(db.vertretung.c.emp == "md1"))
        self.assertEqual(codes, ["XA", "XB"])

    def test_nur_ein_dienst_durch_krank_ersetzt(self):
        tag = dt.datetime.now(vertretung.TZ).date() + dt.timedelta(days=3)
        d = daten()
        d["plans"] = {f"{tag:%Y-%m}": {"e1": {str(tag.day): "XA+XB"}}}
        merker = db.merker.delete().where(db.merker.c.name == "plan_schichten")
        anfragen = db.vertretung.delete().where(db.vertretung.c.emp == "e1", db.vertretung.c.datum == tag)
        with db.engine().begin() as c, mock.patch.dict(config.DIENSTPLAN_CODES, {"krank": "k"}):
            c.execute(merker)
            c.execute(anfragen)
            vertretung.aus_plan(c, d)   # merkt sich den Plan
            d["plans"][f"{tag:%Y-%m}"]["e1"][str(tag.day)] = "XA+k"
            vertretung.aus_plan(c, d)
            codes = [r.code for r in c.execute(db.vertretung.select().where(db.vertretung.c.emp == "e1",
                                                                            db.vertretung.c.datum == tag))]
            c.execute(anfragen)
            c.execute(merker)
        self.assertEqual(codes, ["XB"])

    def test_plan_pdf(self):
        d = daten(t7="XA+XB")
        with mock.patch.object(config, "BUNDESLAND", "SH"):
            self.assertTrue(plan_veroeffentlichen.pdf_mitarbeiter(d, d["employees"][0], "2026-12").startswith(b"%PDF"))
            self.assertTrue(plan_veroeffentlichen.pdf_gesamt(d, "2026-12").startswith(b"%PDF"))


if __name__ == "__main__":
    unittest.main()
