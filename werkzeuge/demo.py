# -*- coding: utf-8 -*-
"""Probebetrieb ohne Docker und Nextcloud: SQLite, Testanmeldung, Beispiel-Dienstplan und Beispielbuchungen.

Start (im Projektordner):  python werkzeuge/demo.py   → http://localhost:8085
  /            Web-App (Anmeldung: anna, jonas, sabine, mehmet, lena – Passwort und Code siehe Ausgabe beim Start)
  /leitung     Leitung (Benutzer „chef“)
  /auth/dev    Anmeldung ohne Passwort (DEV_LOGIN)
"""
import datetime as dt
import os
import sys
import tempfile

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
DB = os.path.join(tempfile.gettempdir(), "portal_wachdienst_demo.db")
os.environ.setdefault("DATABASE_URL", f"sqlite:///{DB}")
os.environ.setdefault("DEV_LOGIN", "1")
os.environ.setdefault("BASE_URL", "http://localhost:8085")
for _k, _v in (("CODE_URLAUB", "U"), ("CODE_KRANK", "k"), ("CODE_FREI", ""), ("CODE_SONSTIGES", "")):
    os.environ.setdefault(_k, _v)
# Unterlagen: fester Demo-Schlüssel (nur zum Ausprobieren!) und Ordner neben der Demo-Datenbank
os.environ.setdefault("UNTERLAGEN_SCHLUESSEL", "0" * 64)
os.environ.setdefault("UNTERLAGEN_ORDNER", os.path.join(tempfile.gettempdir(), "portal_wachdienst_demo_unterlagen"))

from zoneinfo import ZoneInfo  # noqa: E402

from sqlalchemy import insert, select  # noqa: E402

from app import db, dienstplan  # noqa: E402

TZ = ZoneInfo("Europe/Berlin")
NAMEN = [("anna", "Anna Schmidt", "F"), ("jonas", "Jonas Weber", "S"), ("sabine", "Sabine Krüger", "F"),
         ("mehmet", "Mehmet Yıldız", "N"), ("lena", "Lena Hoffmann", "F")]


def plan():
    heute = dt.date.today()
    plans = {}
    for k in range(-2, 2):
        y, m = heute.year + (heute.month + k - 1) // 12, (heute.month + k - 1) % 12 + 1
        tage = {}
        for i, (u, _, c) in enumerate(NAMEN):
            d = dt.date(y, m, 1)
            tage[u] = {}
            while d.month == m:
                if (d.toordinal() + i) % 7 not in (0, 1):
                    tage[u][str(d.day)] = c
                d += dt.timedelta(days=1)
        plans[f"{y}-{m:02d}"] = tage
    return {"employees": [{"id": u, "name": n} for u, n, _ in NAMEN],
            "shifts": [{"code": "F", "name": "Frühschicht", "start": "06:00", "end": "14:00"},
                       {"code": "S", "name": "Spätschicht", "start": "14:00", "end": "22:00"},
                       {"code": "N", "name": "Nachtschicht", "start": "22:00", "end": "06:00"},
                       {"code": "U", "name": "Urlaub", "start": "", "end": "", "std": ""}],
            "plans": plans, "month_shifts": {}, "absences": []}


DEMO_PASSWORT = "Demo-Passwort-123"
DEMO_TOTP = "JBSWY3DPEHPK3PXPJBSWY3DPEHPK3PXP"   # Authenticator-Geheimnis aller Demo-Zugänge


def zugaenge():
    """Echte Zugänge zum Ausprobieren der Anmeldung (chef = Leitung, die anderen = Mitarbeiter)."""
    from app import konten
    with db.engine().begin() as c:
        if c.execute(select(db.konto)).first():
            return
        h = konten.passwort_hash(DEMO_PASSWORT)
        for m in c.execute(select(db.mitarbeiter)).mappings().all():
            rolle = "revierleiter" if m["nc_user"] == "jonas" else "mitarbeiter"
            c.execute(insert(db.konto).values(benutzer=m["nc_user"], name=m["name"], rolle=rolle, ma_id=m["id"],
                                              aktiv=True, pw_hash=h, totp=DEMO_TOTP, version=1, erstellt=db.now_utc(),
                                              email=f"{m['nc_user']}@demo.invalid"))
        kid = c.execute(insert(db.konto).values(benutzer="chef", name="Chef Demo", rolle="leitung", aktiv=True,
                                                pw_hash=h, totp=DEMO_TOTP, version=1, erstellt=db.now_utc())
                        ).inserted_primary_key[0]
        c.execute(insert(db.mitteilung).values(
            titel="Neue Dienstanweisung", text="Ab dem nächsten Monat gilt die neue Schlüsselregelung.\n"
            "Bitte lesen und bestätigen.", von_konto=kid, von_name="Chef Demo", erstellt=db.now_utc(),
            angeheftet=True, bestaetigen=True, geloescht=False))
        c.execute(insert(db.mitteilung).values(
            titel="Sommerfest", text="Der Termin folgt.", von_konto=kid, von_name="Chef Demo",
            erstellt=db.now_utc(), angeheftet=False, bestaetigen=False, geloescht=False))


def befuellen():
    daten = plan()
    dienstplan.setze_testdaten(daten)
    e = db.engine()
    with e.begin() as c:
        if c.execute(select(db.mitarbeiter)).first():
            return
        heute = dt.datetime.now(TZ).date()
        for nr, (u, n, code) in enumerate(NAMEN, 1):
            mid = c.execute(insert(db.mitarbeiter).values(
                name=n, nc_user=u, dienstplan_id=u, personalnr=str(100 + nr), aktiv=True, soll_min_monat=0,
                urlaub_tage_jahr=30, saldo_start_min=0)).inserted_primary_key[0]
            # Buchungen der letzten 40 Tage laut Plan
            for i in range(40, 0, -1):
                d = heute - dt.timedelta(days=i)
                ein = dienstplan.eintrag(daten, u, d)
                if not ein or not ein["start"]:
                    continue
                v = (i * 7 + nr * 3) % 11 - 5
                a = ein["start"].replace(tzinfo=TZ) + dt.timedelta(minutes=v)
                b = ein["ende"].replace(tzinfo=TZ) + dt.timedelta(minutes=(i * 5 + nr) % 23)
                p = a + dt.timedelta(hours=3, minutes=30)
                for t, art in ((a, "kommen"), (p, "pause_start"), (p + dt.timedelta(minutes=30), "pause_ende"),
                               (b, "gehen")):
                    c.execute(insert(db.buchung).values(ma_id=mid, zeit=t.astimezone(dt.timezone.utc), art=art,
                                                        quelle="web", erstellt=db.now_utc(), storniert=False))
            if u == "anna":  # heute eingestempelt
                c.execute(insert(db.buchung).values(ma_id=mid, zeit=db.now_utc() - dt.timedelta(hours=2, minutes=5),
                                                    art="kommen", quelle="web", erstellt=db.now_utc(),
                                                    storniert=False, adresse="Industriestraße 12"))
            if u == "jonas":
                c.execute(insert(db.antrag).values(ma_id=mid, art="urlaub", von=dt.date(heute.year, 12, 21),
                                                   bis=dt.date(heute.year, 12, 30), tage=6, status="offen",
                                                   bemerkung="", erstellt=db.now_utc()))
            if u == "sabine":
                c.execute(insert(db.antrag).values(ma_id=mid, art="krank", von=heute, bis=heute + dt.timedelta(days=2),
                                                   tage=3, status="offen", erstellt=db.now_utc()))


if __name__ == "__main__":
    import uvicorn
    befuellen()
    zugaenge()
    from app import main  # noqa: F401
    print("\nWeb-App: http://localhost:8085   Leitung: http://localhost:8085/leitung")
    print(f"Anmeldung: chef (Leitung) oder anna, jonas, … · Passwort {DEMO_PASSWORT} · "
          f"Authenticator-Geheimnis {DEMO_TOTP}\n")
    uvicorn.run(main.app, host="127.0.0.1", port=int(os.environ.get("PORT", "8085")))
