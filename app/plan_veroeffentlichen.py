# -*- coding: utf-8 -*-
"""Dienstplan veröffentlichen.

Die Planung gibt einen Monat in der Planung frei → daten.json „published“[JJJJ-MM] = {zeit, von,
versendet: false}. Das Portal erledigt dann, was am PC der „Versand“ macht:
  1. pdfs_erzeugen: Plan je Mitarbeiter + Gesamtplan als PDF nach <Dienstplan-Ordner>/Dienstplaene/<JJJJ-MM>/ legen
     (gleiches index.json-Format wie der PC) – unterlagen.plaene_einlesen übernimmt sie danach wie gewohnt.
  2. mails_senden: jeder Mitarbeiter mit Zugang bekommt eine Mail „Dienstplan … veröffentlicht“ (ohne Anhang).
Hat der PC selbst versendet (versendet: true), passiert hier nichts. Jeder Schritt läuft je Freigabe nur einmal.
"""
import calendar
import datetime as dt
import io
import json
import logging
from xml.sax.saxutils import escape

from sqlalchemy import select

from . import config, dienstplan, mail, nextcloud
from .db import einmal, erledigt, konto, log, mail_vormerken, mitarbeiter
from .feiertage import feiertage

L = logging.getLogger("portal.veroeffentlichen")
MONATE = ["Januar", "Februar", "März", "April", "Mai", "Juni", "Juli", "August", "September", "Oktober",
          "November", "Dezember"]
WT = ["Mo", "Di", "Mi", "Do", "Fr", "Sa", "So"]


def offene(daten):
    """[(monat, freigabe)] – in der App veröffentlicht, aber (noch) nicht vom PC versendet."""
    pub = (daten or {}).get("published") or {}
    return [(k, v) for k, v in sorted(pub.items()) if isinstance(v, dict) and not v.get("versendet")]


def _std(e):
    if not e:
        return 0.0
    if e["start"]:
        return (e["ende"] - e["start"]).total_seconds() / 3600
    return e["std"]


def _fmt(h):
    return f"{h:.1f}".replace(".", ",")


def _farbe(s):
    from reportlab.lib import colors
    c = str((s or {}).get("color") or "")
    try:
        return colors.HexColor(c) if len(c) == 7 and c.startswith("#") else None
    except ValueError:
        return None


def pdf_mitarbeiter(daten, emp, key):
    """Plan eines Mitarbeiters (wie build_employee_pdf am PC). → PDF-Bytes"""
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import getSampleStyleSheet
    from reportlab.lib.units import mm
    from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

    y, m = (int(x) for x in key.split("-"))
    styles = getSampleStyleSheet()
    shifts = dienstplan._zeiten(daten, key)
    story = []
    firma = (daten.get("settings") or {}).get("firma", "")
    if firma:
        story.append(Paragraph(escape(firma), styles["Normal"]))
    story += [Paragraph(f"Dienstplan {MONATE[m - 1]} {y}", styles["Title"]),
              Paragraph(f"<b>{escape(emp['name'])}</b>", styles["Heading2"]), Spacer(1, 6)]
    rows = [["Datum", "Tag", "Dienst", "Zeit", "Std."]]
    styl = [("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#404040")), ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
            ("GRID", (0, 0), (-1, -1), 0.4, colors.grey), ("FONTSIZE", (0, 0), (-1, -1), 9),
            ("ALIGN", (4, 0), (4, -1), "RIGHT"), ("TOPPADDING", (0, 0), (-1, -1), 2),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 2)]
    ft = feiertage(y, config.BUNDESLAND)
    summe = 0.0
    for d in range(1, calendar.monthrange(y, m)[1] + 1):
        tag = dt.date(y, m, d)
        # „W1+L2“ = eine Zeile je Dienst
        for e in dienstplan.eintraege(daten, emp["id"], tag, nur_veroeffentlicht=False) or [None]:
            h = _std(e)
            summe += h
            s = shifts.get(e["code"]) if e else None
            normal = s and s.get("start") and e and e["start"] and e["start"].strftime("%H:%M") == s.get("start")
            zeit = f"{e['start']:%H:%M} - {e['ende']:%H:%M}" + ("" if normal else " *") if e and e["start"] else ""
            rows.append([tag.strftime("%d.%m.%Y"), WT[tag.weekday()] + (" Ft" if tag in ft else ""),
                         e["name"] if e else (ft.get(tag, "") if tag in ft else ""), zeit, _fmt(h) if h else ""])
            r = len(rows) - 1
            farbe = _farbe(s)
            if farbe:
                styl.append(("BACKGROUND", (0, r), (-1, r), farbe))
            elif tag.weekday() >= 5 or tag in ft:
                styl.append(("BACKGROUND", (0, r), (-1, r), colors.HexColor("#EEEEEE")))
    rows.append(["", "", "Summe", "", _fmt(summe)])
    styl.append(("FONTNAME", (0, len(rows) - 1), (-1, len(rows) - 1), "Helvetica-Bold"))
    t = Table(rows, colWidths=[26 * mm, 16 * mm, 60 * mm, 40 * mm, 18 * mm], repeatRows=1)
    t.setStyle(TableStyle(styl))
    story += [t, Spacer(1, 8), Paragraph(f"Erstellt am {dt.date.today():%d.%m.%Y} · * = abweichende Zeit",
                                         styles["Italic"])]
    buf = io.BytesIO()
    SimpleDocTemplate(buf, pagesize=A4, leftMargin=18 * mm, rightMargin=18 * mm, topMargin=15 * mm,
                      bottomMargin=15 * mm, title=f"Dienstplan {MONATE[m - 1]} {y} {emp['name']}").build(story)
    return buf.getvalue()


def pdf_gesamt(daten, key):
    """Gesamtplan aller Mitarbeiter (Querformat, wie build_overview_pdf am PC). → PDF-Bytes"""
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import A4, landscape
    from reportlab.lib.styles import getSampleStyleSheet
    from reportlab.lib.units import mm
    from reportlab.platypus import Paragraph, SimpleDocTemplate, Table, TableStyle

    y, m = (int(x) for x in key.split("-"))
    nd = calendar.monthrange(y, m)[1]
    shifts = dienstplan._zeiten(daten, key)
    plan = (daten.get("plans") or {}).get(key, {})
    ft = feiertage(y, config.BUNDESLAND)
    rows = [["Mitarbeiter"] + [WT[dt.date(y, m, d).weekday()] for d in range(1, nd + 1)] + ["Std."],
            [""] + [str(d) for d in range(1, nd + 1)] + [""]]
    styl = [("GRID", (0, 0), (-1, -1), 0.3, colors.grey), ("FONTSIZE", (0, 0), (-1, -1), 7),
            ("ALIGN", (1, 0), (-1, -1), "CENTER"), ("BACKGROUND", (0, 0), (-1, 1), colors.HexColor("#D9D9D9")),
            ("TOPPADDING", (0, 0), (-1, -1), 2), ("BOTTOMPADDING", (0, 0), (-1, -1), 2),
            ("LEFTPADDING", (0, 0), (-1, -1), 1.5), ("RIGHTPADDING", (0, 0), (-1, -1), 1.5)]
    for d in range(1, nd + 1):
        tag = dt.date(y, m, d)
        if tag.weekday() >= 5 or tag in ft:
            styl.append(("BACKGROUND", (d, 0), (d, 1), colors.HexColor("#E57373" if tag in ft else "#F4B183")))
    for emp in daten.get("employees", []):
        p = plan.get(emp["id"], {})
        row, summe = [emp["name"]], 0.0
        for d in range(1, nd + 1):
            code = p.get(str(d), "")
            summe += sum(_std(e) for e in dienstplan.eintraege(daten, emp["id"], dt.date(y, m, d),
                                                               nur_veroeffentlicht=False))
            row.append(code)
            farbe = _farbe(shifts.get(next(iter(dienstplan.teile(code)), "")))
            if farbe:
                styl.append(("BACKGROUND", (d, len(rows)), (d, len(rows)), farbe))
        row.append(_fmt(summe) if summe else "")
        rows.append(row)
    avail = 297 * mm - 20 * mm
    namew, hw = 38 * mm, 11 * mm
    t = Table(rows, colWidths=[namew] + [(avail - namew - hw) / nd] * nd + [hw], repeatRows=2)
    t.setStyle(TableStyle(styl))
    buf = io.BytesIO()
    SimpleDocTemplate(buf, pagesize=landscape(A4), leftMargin=10 * mm, rightMargin=10 * mm, topMargin=10 * mm,
                      bottomMargin=10 * mm).build([Paragraph(f"Dienstplan {MONATE[m - 1]} {y}",
                                                             getSampleStyleSheet()["Title"]), t])
    return buf.getvalue()


def _utc():
    return dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def pdfs_erzeugen(conn, daten):
    """Für jede neue Freigabe: PDFs + index.json in die Nextcloud. → Anzahl bearbeiteter Monate."""
    if not daten or not nextcloud.aktiv():
        return 0
    n = 0
    basis = config.NC_ORDNER_DIENSTPLAN.strip("/") + "/Dienstplaene"
    for key, info in offene(daten):
        marke = f"veroeff-pdf:{key}:{info.get('zeit')}"
        if conn.execute(select(erledigt.c.schluessel).where(erledigt.c.schluessel == marke[:200])).first():
            continue
        nextcloud.ordner_anlegen(basis)
        nextcloud.ordner_anlegen(f"{basis}/{key}")
        st, alt, _ = nextcloud.datei_lesen(f"{basis}/{key}/index.json")
        try:
            index = json.loads(alt) if st == 200 and alt else {}
        except ValueError:
            index = {}
        index.update(monat=key, erstellt=_utc())
        index.setdefault("mitarbeiter", {})
        geplant = (daten.get("plans") or {}).get(key, {})
        for emp in daten.get("employees", []):
            if not geplant.get(emp["id"]):
                continue
            name = f"{emp['id']}_{key}.pdf"
            nextcloud.datei_hochladen(f"{basis}/{key}/{name}", pdf_mitarbeiter(daten, emp, key), "application/pdf")
            index["mitarbeiter"][emp["id"]] = {"name": emp["name"], "datei": name, "zeit": _utc()}
        gname = f"Gesamtplan_{key}.pdf"
        nextcloud.datei_hochladen(f"{basis}/{key}/{gname}", pdf_gesamt(daten, key), "application/pdf")
        index["gesamt"] = {"datei": gname, "zeit": _utc()}
        nextcloud.datei_hochladen(f"{basis}/{key}/index.json",   # zuletzt: plaene_einlesen liest erst danach
                                  json.dumps(index, ensure_ascii=False, indent=1).encode("utf-8"), "application/json")
        einmal(conn, marke)
        log(conn, "system", "dienstplan_veroeffentlicht", monat=key, von=info.get("von", ""),
            mitarbeiter=len(index["mitarbeiter"]))
        n += 1
    return n


def mails_senden(conn, daten):
    """Nach dem Ablegen der PDFs: jeder Mitarbeiter mit Zugang bekommt eine Mail. → Anzahl Mails."""
    if not daten or not mail.aktiv():
        return 0
    gesendet = 0
    for key, info in offene(daten):
        if not conn.execute(select(erledigt.c.schluessel).where(
                erledigt.c.schluessel == f"veroeff-pdf:{key}:{info.get('zeit')}"[:200])).first():
            continue   # PDFs noch nicht abgelegt
        if not einmal(conn, f"veroeff-mail:{key}:{info.get('zeit')}"):
            continue
        y, m = (int(x) for x in key.split("-"))
        ids = {e["id"] for e in daten.get("employees", []) if (daten.get("plans") or {}).get(key, {}).get(e["id"])}
        mas = conn.execute(select(mitarbeiter.c.id, mitarbeiter.c.name, mitarbeiter.c.dienstplan_id)
                           .where(mitarbeiter.c.aktiv.is_not(False))).all()
        weg = False
        for ma_id, name, dp_id in mas:
            if dp_id not in ids:
                continue
            an = [r[0] for r in conn.execute(select(konto.c.email).where(
                konto.c.ma_id == ma_id, konto.c.aktiv.is_not(False), konto.c.email.is_not(None)))]
            if not an:
                continue
            betreff = f"Dienstplan {MONATE[m - 1]} {y} ist veröffentlicht"
            text = (f"Hallo {name},\n\nder Dienstplan für {MONATE[m - 1]} {y} ist da. Du findest ihn im "
                    f"{config.FIRMA}-Portal unter „Unterlagen“ (als PDF) und in der Übersicht:\n\n"
                    f"{config.BASE_URL}/\n\nViele Grüße")
            if weg:   # Mailserver ist schon ausgefallen: nicht für jeden erneut warten
                mail_vormerken(conn, an, betreff, text)
                continue
            try:
                mail.senden(an, betreff, text)
                gesendet += 1
            except Exception as e:
                L.warning("Mail an %s: %s", name, e)
                weg = mail.server_weg(e)
                if mail.spaeter(e):
                    mail_vormerken(conn, an, betreff, text)
        log(conn, "system", "dienstplan_mails", monat=key, anzahl=gesendet)
    return gesendet
