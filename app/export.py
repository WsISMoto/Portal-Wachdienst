# -*- coding: utf-8 -*-
"""Lohn-Export als CSV (für Excel und Lohnprogramme) und Monats-PDF je Mitarbeiter.

Im Export-ZIP stecken:
1. Monatssummen_JJJJ-MM.csv: je Mitarbeiter eine Zeile.
2. Schichten_JJJJ-MM.csv: je Schicht eine Zeile. Eine Schicht über den Monatswechsel ist um 0 Uhr geteilt, damit die Summe
   der Schichten genau der Monatssumme entspricht.
3. Lohnarten_JJJJ-MM.csv (nur mit eingetragenen Lohnartnummern): Jahr;Monat;Personalnummer;Lohnart;Wert ohne Kopfzeile,
   so lesen es viele Lohnprogramme ein.
Spalten, Trennzeichen, Dezimalzeichen und Lohnartnummern stehen in der .env (EXPORT_*, LOHNART_*).

Pausen: Das Portal erfasst keine Pausen. „brutto“ ist die gestempelte Zeit, „pause“ die gesetzliche Mindestpause (§ 4 ArbZG),
soweit sie nicht gestempelt wurde, „netto“ die Differenz. Zuschlagsstunden (Nacht, Sonntag …) sind immer brutto.
"""
import csv
import datetime as dt
import io
import unicodedata
import zipfile
from zoneinfo import ZoneInfo

from sqlalchemy import select

from . import config, logik, zeit
from .db import mitarbeiter

TZ = ZoneInfo(config.TZ)
WOCHENTAG = ["Montag", "Dienstag", "Mittwoch", "Donnerstag", "Freitag", "Samstag", "Sonntag"]
PERSON = {"personalnr": "Personalnummer", "name": "Name", "nachname": "Nachname", "vorname": "Vorname"}
STUNDEN = {"brutto": "Stunden brutto", "pause": "Pause (gesetzlich)", "netto": "Stunden netto", "nacht": "Nacht",
           "nacht_0_4": "Nacht 0-4 Uhr", "sonntag": "Sonntag", "feiertag": "Feiertag", "bereitschaft": "davon Bereitschaft"}
SPALTEN_MONAT = {**PERSON, "monat": "Monat", **STUNDEN, "urlaub_krank": "Urlaub/Krank (Stundenlohn)", "soll": "Soll",
                 "saldo": "Saldo", "schichten": "Schichten", "hinweis": "Hinweis"}
SPALTEN_SCHICHT = {**PERSON, "datum": "Datum", "wochentag": "Wochentag", "von": "Von", "bis": "Bis", **STUNDEN,
                   "hinweis": "Hinweis"}
TRENNER = {"semikolon": ";", ";": ";", "komma": ",", ",": ",", "tab": "\t", "tabulator": "\t"}


def _dateiname(text):
    """Nur ASCII im Dateinamen (Yıldız → Yildiz, Krüger → Krueger)."""
    ers = {"ä": "ae", "ö": "oe", "ü": "ue", "Ä": "Ae", "Ö": "Oe", "Ü": "Ue", "ß": "ss", "ı": "i", "ł": "l",
           "Ł": "L", "ø": "o", "Ø": "O", "đ": "d", "Đ": "D"}
    text = "".join(ers.get(c, c) for c in text)
    text = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode()
    return "".join(c if c.isalnum() or c == "-" else "_" for c in text).strip("_") or "Mitarbeiter"


def name_teilen(name):
    """„Anna Schmidt“ → („Schmidt“, „Anna“). Steht schon ein Komma drin („Schmidt, Anna“), gilt das."""
    if "," in name:
        nach, vor = (x.strip() for x in name.split(",", 1))
    else:
        teile = name.split()
        nach, vor = (teile[-1], " ".join(teile[:-1])) if len(teile) > 1 else (name.strip(), "")
    return nach, vor


# ----------------------------------------------------------------- Zeilen (Minuten)
def pflichtpause(anwesend):
    """Gesetzliche Mindestpause in Minuten: über 6 Std. Arbeit 30, über 9 Std. 45 – aber nie mehr, als nötig ist, um
    wieder auf 6 bzw. 9 Stunden zu kommen (6:10 Std. → 10 Min.)."""
    return max(min(30, max(0, anwesend - 360)), min(45, max(0, anwesend - 540)))


def schichtzeilen(conn, ma, jahr, monat):
    """Je Schicht eine Zeile mit den Minuten, die in den Monat fallen."""
    nach, vor = name_teilen(ma["name"])
    a, b = logik.monatsgrenzen(jahr, monat)
    out = []
    for s in logik.schichten_monat(conn, ma["id"], jahr, monat):
        if s.get("fehler"):
            continue
        hier = {k: sum(w[k] for d, w in s["tage"].items() if (d.year, d.month) == (jahr, monat)) for k in zeit.leer()}
        if not hier["arbeit"]:
            continue
        w = s["werte"]
        abzug = max(0, pflichtpause(w["anwesend"]) - w["pause"])
        frueher = sum(x["arbeit"] for d, x in s["tage"].items() if (d.year, d.month) < (jahr, monat))
        # Pause einer geteilten Schicht anteilig, so dass beide Monate zusammen genau den ganzen Abzug ergeben
        pause = abzug * (frueher + hier["arbeit"]) // w["arbeit"] - abzug * frueher // w["arbeit"]
        von = max(s["start"], a).astimezone(TZ)
        bis = min(s["ende"], b).astimezone(TZ) if s["ende"] else None
        hinweise = list(s["hinweise"])
        if s["start"] < a or (s["ende"] and s["ende"] > b):
            hinweise.append("Schicht über den Monatswechsel, um 0 Uhr geteilt")
        if not s["ende"]:
            hinweise.append("nicht ausgestempelt")
        out.append({"personalnr": ma["personalnr"] or "", "name": ma["name"], "nachname": nach, "vorname": vor,
                    "datum": f"{von:%d.%m.%Y}", "wochentag": WOCHENTAG[von.weekday()], "von": f"{von:%H:%M}",
                    "bis": f"{bis:%H:%M}" if bis else "", "brutto": hier["arbeit"], "pause": pause,
                    "netto": hier["arbeit"] - pause, "hinweis": "; ".join(hinweise),
                    **{k: hier[k] for k in ("nacht", "nacht_0_4", "sonntag", "feiertag", "bereitschaft")}})
    return out


def monatssumme(z, schichten, jahr, monat):
    """z = Monatszeile (logik.monatszeile), schichten = schichtzeilen desselben Mitarbeiters."""
    nach, vor = name_teilen(z["name"])
    pause = sum(s["pause"] for s in schichten)
    return {"personalnr": z["personalnr"] or "", "name": z["name"], "nachname": nach, "vorname": vor,
            "monat": f"{jahr}-{monat:02d}", "brutto": z["ist"], "pause": pause, "netto": z["ist"] - pause,
            **{k: z.get(k) or 0 for k in ("nacht", "nacht_0_4", "sonntag", "feiertag", "bereitschaft")},
            "urlaub_krank": (z.get("urlaub_krank_std") or 0) * 60,   # mit Bruchteil, damit 10,36 Std. auch 10,36 bleibt
            "soll": z["soll"], "saldo": z["saldo"] if z["saldo"] is not None else "", "schichten": str(z["schichten"]),
            "hinweis": "; ".join(z["hinweise"])}


# ----------------------------------------------------------------- CSV
def _zahl(minuten):
    if config.EXPORT_ZEITFORMAT == "hhmm":
        m = round(abs(minuten))
        return f"{'-' if minuten < 0 else ''}{m // 60}:{m % 60:02d}"
    return f"{minuten / 60:.2f}".replace(".", "." if config.EXPORT_DEZIMAL == "punkt" else ",")


def _zelle(v):
    if isinstance(v, (int, float)):
        return _zahl(v)
    v = str(v or "")
    return "'" + v if v[:1] in ("=", "+", "-", "@", "\t", "\r") else v   # sonst rechnet Excel den Text als Formel aus


def _csv(zeilen):
    buf = io.StringIO()
    csv.writer(buf, delimiter=TRENNER.get(config.EXPORT_TRENNZEICHEN, ";"), lineterminator="\r\n").writerows(zeilen)
    return buf.getvalue()


def tabelle(zeilen, spalten, auswahl):
    """CSV mit Kopfzeile, UTF-8 mit BOM (Excel erkennt so die Umlaute)."""
    keys = [k for k in auswahl if k in spalten] or list(spalten)
    return _csv([[spalten[k] for k in keys]] + [[_zelle(z[k]) for k in keys] for z in zeilen]).encode("utf-8-sig")


def lohnarten():
    """Kategorie → Lohnartnummer (nur die in der .env gesetzten)."""
    return {k: v for k, v in config.LOHNARTEN.items() if v}


def lohnarten_csv(summen, jahr, monat):
    """Jahr;Monat;Personalnummer;Lohnart;Wert – ohne Kopfzeile, nur Werte über 0 und nur mit Personalnummer."""
    return _csv([[jahr, monat, z["personalnr"], nr, _zahl(z[k])] for z in summen if z["personalnr"]
                 for k, nr in lohnarten().items() if z[k]]).encode("utf-8")


def export_dateien(conn, jahr, monat, zeilen):
    """[(Dateiname, Bytes)] für Export, Monatsabschluss und automatischen Export. zeilen = logik.monatsbericht."""
    mas = conn.execute(select(mitarbeiter).where(mitarbeiter.c.id.in_([z["ma_id"] for z in zeilen]))
                       .order_by(mitarbeiter.c.name)).mappings().all()
    je_ma = {ma["id"]: schichtzeilen(conn, ma, jahr, monat) for ma in mas}
    summen = [monatssumme(z, je_ma.get(z["ma_id"], []), jahr, monat) for z in zeilen]
    m = f"{jahr}-{monat:02d}"
    out = [(f"Monatssummen_{m}.csv", tabelle(summen, SPALTEN_MONAT, config.EXPORT_SPALTEN_MONAT)),
           (f"Schichten_{m}.csv", tabelle([s for ma in mas for s in je_ma[ma["id"]]], SPALTEN_SCHICHT,
                                          config.EXPORT_SPALTEN_SCHICHT))]
    if lohnarten():
        out.append((f"Lohnarten_{m}.csv", lohnarten_csv(summen, jahr, monat)))
    hinweise = []
    fehlend = [z["name"] for z in summen if not z["personalnr"]]
    if fehlend:
        hinweise.append("Ohne Personalnummer (bitte im Portal unter Mitarbeiter eintragen):\r\n" + "\r\n".join(fehlend))
    unbekannt = [k for auswahl, spalten in ((config.EXPORT_SPALTEN_MONAT, SPALTEN_MONAT),
                                            (config.EXPORT_SPALTEN_SCHICHT, SPALTEN_SCHICHT)) for k in auswahl if k not in spalten]
    if unbekannt:
        hinweise.append("Unbekannte Spalten in der .env (weggelassen): " + ", ".join(unbekannt))
    offen = [z["name"] for z in zeilen if any("vergessen" in h for h in z.get("hinweise") or [])]
    if offen:
        hinweise.append("Nicht ausgestempelt – diese Schichten zählen 0 Stunden, bis das Gehen nachgetragen ist:\r\n"
                        + "\r\n".join(offen))
    if hinweise:
        out.append(("HINWEIS.txt", ("\r\n\r\n".join(hinweise) + "\r\n").encode("utf-8-sig")))
    return out


def zippen(dateien):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, inhalt in dateien:
            zf.writestr(name, inhalt)
    return buf.getvalue()


# ----------------------------------------------------------------- Monats-PDF
def tageszeilen(conn, ma, jahr, monat):
    """Je Schicht eine Zeile (Datum = Beginn der Schicht)."""
    out = []
    for s in logik.schichten_monat(conn, ma["id"], jahr, monat):
        if s.get("fehler"):
            continue
        a = s["start"].astimezone(TZ)
        e = s["ende"].astimezone(TZ) if s["ende"] else None
        w = s["werte"]
        out.append({"datum": a.date(), "von": a.strftime("%H:%M"), "bis": e.strftime("%H:%M") if e else "",
                    "pause": w["pause"], "arbeit": w["arbeit"], "nacht": w["nacht"], "nacht_0_4": w["nacht_0_4"],
                    "sonntag": w["sonntag"], "feiertag": w["feiertag"], "bereitschaft": w.get("bereitschaft", 0),
                    "hinweise": "; ".join(s["hinweise"]),
                    "offen": e is None})
    return out


def monats_pdf(conn, ma, jahr, monat, zeile):
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import getSampleStyleSheet
    from reportlab.lib.units import mm
    from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

    buf = io.BytesIO()
    doc = SimpleDocTemplate(buf, pagesize=A4, leftMargin=15 * mm, rightMargin=15 * mm, topMargin=15 * mm,
                            bottomMargin=15 * mm, title=f"Zeiterfassung {ma['name']} {monat:02d}/{jahr}")
    st = getSampleStyleSheet()
    teile = [Paragraph(f"Arbeitszeitnachweis {monat:02d}/{jahr}", st["Title"]),
             Paragraph(f"{ma['name']}" + (f" · Personalnummer {ma['personalnr']}" if ma["personalnr"] else ""),
                       st["Normal"]), Spacer(1, 6 * mm)]
    wd = ["Mo", "Di", "Mi", "Do", "Fr", "Sa", "So"]
    daten = [["Datum", "Von", "Bis", "Pause", "Arbeit", "Nacht", "Sonntag", "Feiertag", "Hinweis"]]
    for z in tageszeilen(conn, ma, jahr, monat):
        daten.append([f"{wd[z['datum'].weekday()]} {z['datum']:%d.%m.}", z["von"], z["bis"] or "offen",
                      zeit.hm(z["pause"]), zeit.hm(z["arbeit"]), zeit.hm(z["nacht"]), zeit.hm(z["sonntag"]),
                      zeit.hm(z["feiertag"]), Paragraph(z["hinweise"], st["BodyText"]) if z["hinweise"] else ""])
    daten.append(["Summe", "", "", zeit.hm(zeile["pause"]), zeit.hm(zeile["ist"]), zeit.hm(zeile["nacht"]),
                  zeit.hm(zeile["sonntag"]), zeit.hm(zeile["feiertag"]), ""])
    t = Table(daten, repeatRows=1, colWidths=[20 * mm, 14 * mm, 14 * mm, 14 * mm, 15 * mm, 15 * mm, 16 * mm,
                                              17 * mm, None])
    t.setStyle(TableStyle([
        ("FONTSIZE", (0, 0), (-1, -1), 8), ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#1F4E79")),
        ("TEXTCOLOR", (0, 0), (-1, 0), colors.white), ("GRID", (0, 0), (-1, -1), 0.25, colors.grey),
        ("BACKGROUND", (0, -1), (-1, -1), colors.HexColor("#E7E6E6")), ("VALIGN", (0, 0), (-1, -1), "TOP")]))
    teile += [t, Spacer(1, 6 * mm)]
    teile.append(Paragraph(f"Gearbeitet {zeit.hm(zeile['ist'])} h · davon Nacht 0–4 Uhr "
                           f"{zeit.hm(zeile['nacht_0_4'])} h", st["Normal"]))
    if zeile.get("bereitschaft"):
        teile.append(Paragraph(f"Davon Bereitschaft {zeit.hm(zeile['bereitschaft'])} h (bezahlte Arbeitszeit, "
                               f"in „Gearbeitet“ enthalten)", st["Normal"]))
    teile.append(Spacer(1, 3 * mm))
    teile.append(Paragraph(f"Nachtzeit {config.NACHT_VON}–{config.NACHT_BIS} Uhr. Erstellt "
                           f"{dt.datetime.now(TZ):%d.%m.%Y %H:%M} mit dem Portal Wachdienst.", st["Italic"]))
    doc.build(teile)
    return buf.getvalue()
