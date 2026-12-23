# -*- coding: utf-8 -*-
"""Jährliche Unterweisung: lesen → Test → Abschluss → Gespräch mit der Führungskraft → PDF-Nachweis (Unterlagen).

Erst sichtbar, wenn die Leitung freigegeben hat (merker „unterweisung“ = {start, frist, von, fassung}) und der Start
erreicht ist. Wer nicht eingestempelt ist, wird beim Beginn automatisch ein- und am Ende wieder ausgestempelt
(quelle „unterweisung“); ohne Aktivität endet die Zeit bei der letzten Aktivität."""
import datetime as dt
import hashlib
import io
import random

from sqlalchemy import func, insert, select, update

from . import config, dienstplan, logik, unterlagen
from .db import as_utc, buchung, einmal, log, merker, mitarbeiter, now_utc, unterweisung
from .logik import TZ, Fehler
from .unterweisung_inhalt import DAUER_MIN, FASSUNG, FRAGEN_SAETZE, GRUNDLAGEN, KAPITEL, PUNKTE_GESAMT, PUNKTE_NOETIG

VORLAUF_TAGE = 28          # so früh vor der Fälligkeit geht die nächste Runde auf
LEERLAUF = dt.timedelta(minutes=10)
QUELLE = "unterweisung"
ERKLAERUNG = ("Ich habe die Unterweisung selbst gelesen und verstanden. Ich halte mich daran und frage nach, "
              "wenn mir etwas unklar ist.")


def antwort_id(text):
    return hashlib.sha256(text.encode()).hexdigest()[:10]


def in_einem_jahr(tag):
    try:
        return tag.replace(year=tag.year + 1)
    except ValueError:   # 29.02.
        return tag.replace(year=tag.year + 1, day=28)


# ----------------------------------------------------------------- Freigabe und Fälligkeit
def freigabe(conn):
    w = conn.execute(select(merker.c.wert).where(merker.c.name == "unterweisung")).scalar()
    return {**w, "start": dt.date.fromisoformat(w["start"]), "frist": dt.date.fromisoformat(w["frist"])} if w else None


def freigeben(conn, start, frist, wer):
    if frist < start:
        raise Fehler("Die Frist liegt vor dem Start")
    if frist < unterlagen.heute():
        raise Fehler("Die Frist liegt in der Vergangenheit")
    w = {"start": start.isoformat(), "frist": frist.isoformat(), "von": wer, "fassung": FASSUNG,
         "am": now_utc().isoformat(timespec="seconds")}
    if freigabe(conn):
        conn.execute(update(merker).where(merker.c.name == "unterweisung").values(wert=w))
    else:
        conn.execute(insert(merker).values(name="unterweisung", wert=w))
    log(conn, wer, "unterweisung_freigegeben", **w)


def teilnahme(conn, ma_id, pflicht, wer):
    if not conn.execute(update(mitarbeiter).where(mitarbeiter.c.id == ma_id).values(unterweisung=pflicht)).rowcount:
        raise Fehler("Mitarbeiter nicht gefunden")
    log(conn, wer, "unterweisung_teilnahme", ma=ma_id, pflicht=pflicht)


def begonnen(conn, ma_id):
    return _letzter(conn, ma_id, False)


def _letzter(conn, ma_id, fertig):
    u = unterweisung.c
    q = select(unterweisung).where(u.ma_id == ma_id, u.abgeschlossen.is_not(None) if fertig else
                                   u.abgeschlossen.is_(None))
    r = conn.execute(q.order_by(u.id.desc()).limit(1)).mappings().first()
    return dict(r) if r else None


def stand(conn, ma, heute=None):
    """None = (noch) nicht aktiv, sonst {offen, faellig, ueberfaellig, letzte, lauf}."""
    heute = heute or unterlagen.heute()
    f = freigabe(conn)
    if not f or heute < f["start"] or ma["unterweisung"] is False or unterlagen.ist_ehemalig(ma, heute):
        return None
    letzte, lauf = _letzter(conn, ma["id"], True), _letzter(conn, ma["id"], False)
    if letzte:
        faellig = in_einem_jahr(as_utc(letzte["abgeschlossen"]).astimezone(TZ).date())
    else:   # neue Mitarbeiter vor Aufnahme der Tätigkeit (§ 4 Abs. 2 DGUV Vorschrift 23), alle anderen bis zur Frist
        neu = ma["eintritt"] and ma["eintritt"] > f["start"]
        faellig = ma["eintritt"] if neu else f["frist"]
    offen = bool(lauf) or not letzte or heute >= faellig - dt.timedelta(days=VORLAUF_TAGE)
    return {"offen": offen, "faellig": faellig, "ueberfaellig": offen and heute > faellig, "letzte": letzte,
            "lauf": lauf}


# ----------------------------------------------------------------- Arbeitszeit
def _buchen(conn, ma, art, zeit):
    bid = conn.execute(insert(buchung).values(ma_id=ma["id"], zeit=zeit, art=art, quelle=QUELLE, erstellt=now_utc(),
                                              storniert=False)).inserted_primary_key[0]
    log(conn, ma["name"], "stempeln", ma=ma["id"], art=art, quelle=QUELLE)
    return bid


def zaehlt(conn, ma_id):
    """Läuft gerade bezahlte Zeit (Dienst oder Bereitschaft)?"""
    return logik.zustand(logik.letzte_buchung(conn, ma_id)) == "da" or \
        logik.bereitschaft_offen(conn, ma_id) is not None


def _darf_stempeln(conn, ma, jetzt):
    """Außerhalb des Dienstes: nicht bei Abwesenheit und nicht in die 11 h Ruhezeit vor dem nächsten Dienst."""
    lokal = jetzt.astimezone(TZ)
    if logik.abwesenheit_heute(conn, ma["id"], lokal.date()):
        raise Fehler("Du bist heute abwesend gemeldet (z. B. Urlaub oder krank). Mach die Unterweisung bitte danach.")
    grenze = lokal.replace(tzinfo=None) + dt.timedelta(hours=config.RUHEZEIT_STUNDEN, minutes=DAUER_MIN)
    daten = dienstplan.laden()
    for tage in (-1, 0, 1):
        for e in dienstplan.eintraege(daten, ma["dienstplan_id"], lokal.date() + dt.timedelta(days=tage)):
            if e["start"] and e["ende"] > lokal.replace(tzinfo=None) and e["start"] < grenze:
                raise Fehler(f"Dein nächster Dienst beginnt am {e['start']:%d.%m. um %H:%M} Uhr. Davor brauchst du "
                             f"{config.RUHEZEIT_STUNDEN} Stunden Ruhe. Mach die Unterweisung bitte im Dienst "
                             f"(nach „Kommen“) oder an einem freien Tag.")


def starten(conn, ma):
    """Beginnt oder setzt fort. Rückgabe True, wenn dafür automatisch eingestempelt wurde."""
    conn.execute(select(mitarbeiter.c.id).where(mitarbeiter.c.id == ma["id"]).with_for_update())   # Doppeltipp
    s = stand(conn, ma)
    if not s or not s["offen"]:
        raise Fehler("Für dich ist gerade keine Unterweisung offen")
    jetzt, lauf = now_utc(), s["lauf"]
    if lauf and lauf["buchung_id"] and jetzt - as_utc(lauf["aktiv"]) > LEERLAUF:
        beenden(conn, ma, lauf)   # die Zeit seit der letzten Aktivität nicht mitzählen
    if logik.zustand(logik.letzte_buchung(conn, ma["id"])) == "pause":
        raise Fehler("Du bist in der Pause. Bitte zuerst „Pause beenden“.")
    if not lauf:
        lid = conn.execute(insert(unterweisung).values(ma_id=ma["id"], fassung=FASSUNG, begonnen=jetzt, gelesen={},
                                                       versuche=0, aktiv=jetzt)).inserted_primary_key[0]
        log(conn, ma["name"], "unterweisung_begonnen", ma=ma["id"], id=lid, fassung=FASSUNG)
    else:
        lid = lauf["id"]
        if lauf["fassung"] != FASSUNG and not lauf["bestanden"]:   # Texte wurden geändert: neu lesen
            conn.execute(update(unterweisung).where(unterweisung.c.id == lid).values(fassung=FASSUNG, gelesen={}))
    werte, neu = {"aktiv": jetzt}, not zaehlt(conn, ma["id"])
    if neu:
        _darf_stempeln(conn, ma, jetzt)
        werte["buchung_id"] = _buchen(conn, ma, "kommen", jetzt)
    conn.execute(update(unterweisung).where(unterweisung.c.id == lid).values(**werte))
    return neu


def beenden(conn, ma, lauf):
    """Automatisch begonnene Zeit beenden. Rückgabe True, wenn ausgestempelt wurde. Hat der Mitarbeiter inzwischen
    selbst gestempelt, bleibt seine Buchung unberührt."""
    if not lauf or not lauf["buchung_id"]:
        return False
    conn.execute(select(mitarbeiter.c.id).where(mitarbeiter.c.id == ma["id"]).with_for_update())
    if not conn.execute(update(unterweisung).where(unterweisung.c.id == lauf["id"], unterweisung.c.buchung_id ==
                                                   lauf["buchung_id"]).values(buchung_id=None)).rowcount:
        return False   # gerade schon beendet
    letzte = logik.letzte_buchung(conn, ma["id"])
    if not letzte or letzte["id"] != lauf["buchung_id"]:
        return False
    jetzt, aktiv = now_utc(), as_utc(lauf["aktiv"])
    _buchen(conn, ma, "gehen", max(jetzt if jetzt - aktiv <= LEERLAUF else aktiv, letzte["zeit"]))
    return True


def leerlauf_beenden(conn):
    """Aus der Wartung: Seite geschlossen oder Handy weggelegt → Zeit endet bei der letzten Aktivität."""
    rows = conn.execute(select(unterweisung).where(unterweisung.c.buchung_id.is_not(None))).mappings().all()
    for r in rows:
        if now_utc() - as_utc(r["aktiv"]) > LEERLAUF:
            ma = conn.execute(select(mitarbeiter).where(mitarbeiter.c.id == r["ma_id"])).mappings().first()
            beenden(conn, ma, r)


def laufend(conn, ma):
    """Begonnener Durchgang, während bezahlte Zeit läuft; merkt sich die Aktivität."""
    lauf = _letzter(conn, ma["id"], False)
    if not lauf:
        raise Fehler("Bitte die Unterweisung zuerst starten")
    if lauf["buchung_id"] and now_utc() - as_utc(lauf["aktiv"]) > LEERLAUF:
        beenden(conn, ma, lauf)   # kein Fehler werfen: das Ausstempeln muss gespeichert werden
        return None
    if not zaehlt(conn, ma["id"]):
        return None
    conn.execute(update(unterweisung).where(unterweisung.c.id == lauf["id"]).values(aktiv=now_utc()))
    return lauf


# ----------------------------------------------------------------- Lesen und Test
def fragensatz(conn, ma_id):
    """Nach jeder abgeschlossenen Unterweisung kommt der nächste Satz, danach geht es von vorn los."""
    n = conn.execute(select(func.count()).select_from(unterweisung).where(
        unterweisung.c.ma_id == ma_id, unterweisung.c.abgeschlossen.is_not(None))).scalar()
    return FRAGEN_SAETZE[n % len(FRAGEN_SAETZE)]


def fragen_gemischt(conn, ma_id):
    """Fragen ohne Hinweis auf die richtige Antwort, Reihenfolge jedes Mal neu."""
    out = [{"id": f["id"], "frage": f["frage"], "punkte": f["punkte"],
            "antworten": random.sample([{"id": antwort_id(a), "text": a} for a in f["antworten"]],
                                       len(f["antworten"]))} for f in fragensatz(conn, ma_id)]
    random.shuffle(out)
    return out


def kapitel_gelesen(conn, lauf, kid):
    if kid not in {k["id"] for k in KAPITEL}:
        raise Fehler("Unbekanntes Kapitel")
    if kid not in (lauf["gelesen"] or {}):
        conn.execute(update(unterweisung).where(unterweisung.c.id == lauf["id"]).values(
            gelesen={**(lauf["gelesen"] or {}), kid: now_utc().isoformat(timespec="seconds")}))


def auswerten(conn, ma, lauf, antworten):
    if lauf["bestanden"]:
        raise Fehler("Der Test ist schon bestanden")
    gelesen = lauf["gelesen"] or {}
    if any(k["id"] not in gelesen for k in KAPITEL):
        raise Fehler("Bitte zuerst alle Kapitel lesen und bestätigen")
    fragen, falsch, punkte = [], [], 0
    for f in fragensatz(conn, ma["id"]):
        text = {antwort_id(a): a for a in f["antworten"]}.get((antworten or {}).get(f["id"]))
        if text is None:
            raise Fehler("Bitte alle Fragen beantworten")
        ok = text == f["antworten"][0]
        fragen.append({"frage": f["frage"], "antwort": text, "ok": ok, "richtig": f["antworten"][0],
                       "punkte": f["punkte"]})
        if ok:
            punkte += f["punkte"]
        else:
            falsch.append({"frage": f["frage"], "antwort": text, "erklaerung": f["erklaerung"]})
    bestanden = punkte >= PUNKTE_NOETIG
    werte = {"versuche": (lauf["versuche"] or 0) + 1}
    if not bestanden:
        werte["fehlversuche"] = (lauf["fehlversuche"] or []) + [
            {"am": now_utc().isoformat(timespec="seconds"), "punkte": punkte, "gesamt": PUNKTE_GESAMT}]
    if bestanden:   # genauer Wortlaut für den Nachweis, auch wenn sich die Texte später ändern
        werte.update(bestanden=now_utc(), punkte=punkte, gesamt=PUNKTE_GESAMT, nachweis={
            "kapitel": [[k["titel"], gelesen[k["id"]]] for k in KAPITEL], "fragen": fragen})
    conn.execute(update(unterweisung).where(unterweisung.c.id == lauf["id"]).values(**werte))
    log(conn, ma["name"], "unterweisung_test", ma=ma["id"], id=lauf["id"], versuch=werte["versuche"], punkte=punkte,
        gesamt=PUNKTE_GESAMT, bestanden=bestanden)
    return {"bestanden": bestanden, "punkte": punkte, "gesamt": PUNKTE_GESAMT, "noetig": PUNKTE_NOETIG,
            "versuch": werte["versuche"], "falsch": falsch}


def abschliessen(conn, ma, lauf, rueckfrage):
    """Rückgabe True, wenn dabei automatisch ausgestempelt wurde."""
    if not lauf["bestanden"]:
        raise Fehler("Der Test ist noch nicht bestanden")
    conn.execute(update(unterweisung).where(unterweisung.c.id == lauf["id"]).values(
        abgeschlossen=now_utc(), rueckfrage=(rueckfrage or "").strip()[:1000] or None))
    log(conn, ma["name"], "unterweisung_abgeschlossen", ma=ma["id"], id=lauf["id"])
    return beenden(conn, ma, {**lauf, "aktiv": now_utc()})


# ----------------------------------------------------------------- Gespräch und Nachweis
def gespraech(conn, uid, tag, gefuehrt_von, notiz, wer):
    r = conn.execute(select(unterweisung).where(unterweisung.c.id == uid).with_for_update()).mappings().first()
    if not r or not r["abgeschlossen"]:
        raise Fehler("Der Mitarbeiter hat die Unterweisung noch nicht abgeschlossen")
    if r["gespraech_am"]:
        raise Fehler("Das Gespräch ist schon eingetragen")
    if not gefuehrt_von.strip():
        raise Fehler("Bitte eintragen, wer das Gespräch geführt hat")
    ende = as_utc(r["abgeschlossen"]).astimezone(TZ).date()
    if not ende <= tag <= unterlagen.heute():
        raise Fehler(f"Das Gespräch muss zwischen dem {ende:%d.%m.%Y} und heute liegen")
    ma = conn.execute(select(mitarbeiter).where(mitarbeiter.c.id == r["ma_id"])).mappings().first()
    werte = {"gespraech_am": tag, "gespraech_von": gefuehrt_von.strip()[:120],
             "gespraech_notiz": notiz.strip()[:1000] or None}
    did = unterlagen.anlegen(conn, pdf(ma, {**r, **werte}, wer), ma_id=ma["id"], art="unterweisung",
                             zeitraum=f"{ende:%Y-%m}", titel=f"Unterweisung {ende.year}", dateiname=".pdf",
                             status="freigegeben", quelle=QUELLE, wer=wer)
    conn.execute(update(unterweisung).where(unterweisung.c.id == uid).values(**werte, dokument_id=did))
    log(conn, wer, "unterweisung_gespraech", ma=ma["id"], id=uid, dokument=did, **werte)
    return did


def pdf(ma, r, wer):
    from xml.sax.saxutils import escape

    from reportlab.lib import colors
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
    from reportlab.lib.units import mm
    from reportlab.platypus import KeepTogether, Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

    def zeit(t):
        return as_utc(t).astimezone(TZ).strftime("%d.%m.%Y %H:%M")

    st = getSampleStyleSheet()
    n = ParagraphStyle("n", parent=st["Normal"], fontSize=9, leading=12)
    h = ParagraphStyle("h", parent=st["Heading2"], fontSize=12, textColor=colors.HexColor("#1F4E79"), spaceBefore=10)

    def p(text, stil=n):
        return Paragraph(escape(str(text)).replace("\n", "<br/>"), stil)

    def tabelle(zeilen, breiten, kopf=False):
        t = Table([[p(z) for z in zeile] for zeile in zeilen], colWidths=[b * mm for b in breiten], repeatRows=int(kopf))
        t.setStyle(TableStyle([("GRID", (0, 0), (-1, -1), 0.25, colors.grey), ("VALIGN", (0, 0), (-1, -1), "TOP"),
                               ("BACKGROUND", (0, 0), (-1, 0) if kopf else (0, -1), colors.HexColor("#ECEFF4"))]))
        return t

    firma = config.DATENSCHUTZ["FIRMA_NAME"] or config.FIRMA
    teile = [
        p("Nachweis der Unterweisung", st["Title"]), p(f"nach {GRUNDLAGEN}"), Spacer(1, 4 * mm),
        tabelle([["Firma", firma], ["Mitarbeiter", ma["name"]], ["Personalnummer", ma["personalnr"] or "–"],
                 ["Fassung der Unterweisung", r["fassung"]], ["Begonnen", zeit(r["begonnen"])],
                 ["Test bestanden", f"{zeit(r['bestanden'])} mit {r['punkte']} von {r['gesamt']} Punkten "
                                    f"(Versuch {r['versuche']}, nötig {PUNKTE_NOETIG})"],
                 ["Nicht bestandene Versuche", "\n".join(
                     f"{zeit(dt.datetime.fromisoformat(v['am']))}: {v['punkte']} von {v['gesamt']} Punkten"
                     for v in r["fehlversuche"] or []) or "keine"],
                 ["Abgeschlossen", zeit(r["abgeschlossen"])],
                 ["Nächste Unterweisung fällig", f"{in_einem_jahr(as_utc(r['abgeschlossen']).astimezone(TZ).date()):%d.%m.%Y}"]],
                [50, 130]),
        p("Bestätigung des Mitarbeiters", h),
        p(f"„{ERKLAERUNG}“"),
        p(f"Elektronisch bestätigt von {ma['name']} am {zeit(r['abgeschlossen'])} Uhr im persönlichen Portal-Zugang."),
        p(f"Rückfrage: {r['rueckfrage'] or 'keine'}"),
        p("Ergänzendes Gespräch mit der Führungskraft", h),
        p(f"Geführt am {r['gespraech_am']:%d.%m.%Y} von {r['gespraech_von']}. Eingetragen von {wer}."),
        p(f"Notiz: {r['gespraech_notiz'] or 'keine'}"),
        KeepTogether([p("Gelesene Themen", h), tabelle([["Thema", "Gelesen"]] + [
            [t, zeit(dt.datetime.fromisoformat(z))] for t, z in r["nachweis"]["kapitel"]], [140, 40], True)]),
        p("Fragen und Antworten", h),
        tabelle([["Frage", "Antwort des Mitarbeiters", "Ergebnis", "Punkte"]] + [
            [f["frage"], f["antwort"], "richtig" if f["ok"] else f"falsch. Richtig: {f['richtig']}",
             f"{f['punkte'] if f['ok'] else 0} von {f['punkte']}"]
            for f in r["nachweis"]["fragen"]], [62, 58, 42, 18], True),
        Spacer(1, 4 * mm),
        p(f"Die Einweisung in das jeweilige Objekt (§ 9 DGUV Vorschrift 23) wird gesondert dokumentiert. "
          f"Erstellt am {zeit(now_utc())} Uhr mit dem Portal Wachdienst.")]

    def fuss(c, doc):
        c.setFont("Helvetica", 8)
        c.drawString(15 * mm, 9 * mm, f"Unterweisung · {ma['name']}")
        c.drawRightString(195 * mm, 9 * mm, f"Seite {doc.page}")

    buf = io.BytesIO()
    SimpleDocTemplate(buf, pagesize=A4, leftMargin=15 * mm, rightMargin=15 * mm, topMargin=15 * mm,
                      bottomMargin=16 * mm, title=f"Unterweisung {ma['name']}", author=firma
                      ).build(teile, onFirstPage=fuss, onLaterPages=fuss)
    return buf.getvalue()


# ----------------------------------------------------------------- Übersicht und Erinnerungen
def _aktive(conn):
    return conn.execute(select(mitarbeiter).where(mitarbeiter.c.aktiv.is_not(False))
                        .order_by(mitarbeiter.c.name)).mappings().all()


def uebersicht(conn):
    """Alle aktiven Mitarbeiter: wer muss teilnehmen, was ist offen, welches Gespräch fehlt noch?
    faellig ist leer, solange die Unterweisung nicht gestartet ist oder der Mitarbeiter nicht teilnehmen muss."""
    out = []
    for ma in _aktive(conn):
        if unterlagen.ist_ehemalig(ma):
            continue
        s = stand(conn, ma)
        l, lauf = _letzter(conn, ma["id"], True), s and s["lauf"]
        out.append({"ma_id": ma["id"], "name": ma["name"], "pflicht": ma["unterweisung"] is not False,
                    "faellig": s["faellig"].isoformat() if s else None, "offen": bool(s and s["offen"]),
                    "ueberfaellig": bool(s and s["ueberfaellig"]),
                    "gelesen": len(lauf["gelesen"] or {}) if lauf else None,
                    "bestanden": bool(lauf and lauf["bestanden"]), "versuche": lauf["versuche"] if lauf else 0,
                    "fehlversuche": ((lauf or l or {}).get("fehlversuche")) or [],
                    "letzte": {"id": l["id"], "am": as_utc(l["abgeschlossen"]).astimezone(TZ).date().isoformat(),
                               "punkte": l["punkte"], "gesamt": l["gesamt"], "versuche": l["versuche"],
                               "rueckfrage": l["rueckfrage"] or "", "dokument_id": l["dokument_id"],
                               "gespraech_am": l["gespraech_am"].isoformat() if l["gespraech_am"] else None,
                               "gespraech_von": l["gespraech_von"]} if l else None})
    return out


def erinnerungen(conn, adressen, heute=None):
    """[(an, betreff, text)] – je Fälligkeit höchstens drei Mails: offen, 7 Tage vorher, überfällig."""
    heute, mails = heute or unterlagen.heute(), []
    for ma in _aktive(conn):
        s = stand(conn, ma, heute)
        if not s or not s["offen"]:
            continue
        stufe = "ueberfaellig" if s["ueberfaellig"] else "7tage" if (s["faellig"] - heute).days <= 7 else "neu"
        an = adressen(conn, ma["id"])
        if not an or not einmal(conn, f"unterweisung:{ma['id']}:{s['faellig']}:{stufe}"):
            continue
        satz = {"neu": f"deine jährliche Unterweisung ist offen. Bitte mach sie bis zum {s['faellig']:%d.%m.%Y}.",
                "7tage": f"deine jährliche Unterweisung ist noch offen. Frist: {s['faellig']:%d.%m.%Y}.",
                "ueberfaellig": f"deine jährliche Unterweisung war am {s['faellig']:%d.%m.%Y} fällig. "
                                f"Bitte hol sie so bald wie möglich nach."}[stufe]
        mails.append((an, f"{config.FIRMA}-Portal: Deine Unterweisung",
                      f"Hallo {ma['name']},\n\n{satz}\n\nSie dauert etwa {DAUER_MIN} Minuten und zählt als Arbeitszeit. "
                      f"Am besten machst du sie im Dienst.\n\nStarten: {config.BASE_URL}/?tab=unterweisung"))
        log(conn, "system", "unterweisung_erinnerung", ma=ma["id"], stufe=stufe)
    return mails
