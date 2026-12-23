import unittest



def zeitraum_aus_text(text):
    from app.unterlagen import zeitraum_aus_text as z   # erst hier: andere Tests setzen vorher ihre Umgebung
    return z(text)


class GeburtsdatumKeinZeitraum(unittest.TestCase):
    def test_geburtsdatum_wird_ignoriert(self):
        for t in ("geb. 2008", "geb. 12.03.2008", "Geburtsdatum: 03/2008", "geboren am 1.2.2008"):
            self.assertIsNone(zeitraum_aus_text(t), t)

    def test_zeitraum_neben_geburtsdatum(self):
        self.assertEqual(zeitraum_aus_text("Lohnabrechnung November 2026, geb. 12.03.2008"), "2026-11")
        self.assertEqual(zeitraum_aus_text("geb. 03.2008 Abrechnung 11/2026"), "2026-11")

    def test_normaler_zeitraum_bleibt(self):
        self.assertEqual(zeitraum_aus_text("Abrechnung 03.2008"), "2008-03")


if __name__ == "__main__":
    unittest.main()
