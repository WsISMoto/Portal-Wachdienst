# -*- coding: utf-8 -*-
"""Fachlogik mit Datenbank: Status, Stempeln, Monatsbericht."""
import datetime as dt
from zoneinfo import ZoneInfo

from sqlalchemy import insert, select, update

from . import config, dienstplan, stundenlohn, zeit
from .db import antrag, as_utc, buchung, log, mitarbeiter, monatsabschluss, now_utc

TZ = ZoneInfo(config.TZ)
ARTEN = config.ANTRAG_ARTEN   # aus der .env (CODE_* bzw. ANTRAG_ARTEN)


def art_text(art):
    """Bezeichnung einer Antragsart – auch für alte Anträge, deren Art aus der .env entfernt wurde."""
    return ARTEN.get(art) or config.BEKANNTE_ARTEN.get(art) or str(art).capitalize()


class Fehler(Exception):
    """Fehler mit Text für den Benutzer."""


# ----------------------------------------------------------------- Buchungen und Status
def buchungen_von(conn, ma_id, von=None, bis=None):
    q = select(buchung).where(buchung.c.ma_id == ma_id, buchung.c.storniert.is_not(True))
    if von:
        q = q.where(buchung.c.zeit >= von)
    if bis:
        q = q.where(buchung.c.zeit < bis)
    out = []
    for r in conn.execute(q.order_by(buchung.c.zeit, buchung.c.id)).mappings():
        d = dict(r)
        d["zeit"] = as_utc(d["zeit"])
        out.append(d)
    return out


SCHICHT_ARTEN = ("kommen", "gehen", "pause_start", "pause_ende")


def letzte_buchung(conn, ma_id, arten=SCHICHT_ARTEN):
    """Letzte Buchung – ohne Angabe nur Kommen/Gehen/Pause (Bereitschaft ändert den Schicht-Zustand nicht)."""
    q = select(buchung).where(buchung.c.ma_id == ma_id, buchung.c.storniert.is_not(True))
    if arten:
        q = q.where(buchung.c.art.in_(arten))
    r = conn.execute(q.order_by(buchung.c.zeit.desc(), buchung.c.id.desc()).limit(1)).mappings().first()
    if r:
        r = dict(r)
        r["zeit"] = as_utc(r["zeit"])
    return r


def zustand(letzte):
    """aus | da | pause"""
    if not letzte or letzte["art"] == "gehen":
        return "aus"
    return "pause" if letzte["art"] == "pause_start" else "da"


def bereitschaft_offen(conn, ma_id):
    """Laufende Bereitschaft (die „Bereitschaft“-Buchung) oder None. Sie endet mit „Bereitschaft Ende“, Kommen oder Gehen."""
    b = letzte_buchung(conn, ma_id, ("kommen", "gehen", "bereit_start", "bereit_ende"))
    return b if b and b["art"] == "bereit_start" else None


def abwesenheit_heute(conn, ma_id, tag):
    return conn.execute(select(antrag).where(antrag.c.ma_id == ma_id, antrag.c.von <= tag, antrag.c.bis >= tag,
                                             antrag.c.status.in_(("genehmigt", "kenntnis")))).mappings().first()


def status(conn, ma):
    """Status für die Leitung: da | pause | bereit | urlaub | abwesend | aus (+ „bereitschaft“ = seit, falls läuft)."""
    letzte = letzte_buchung(conn, ma["id"])
    z = zustand(letzte)
    br = bereitschaft_offen(conn, ma["id"])
    if br and z == "aus":
        return {"status": "bereit", "text": "Bereitschaft", "seit": br["zeit"], "bereitschaft": br["zeit"],
                "adresse": br.get("adresse"), "lat": br.get("lat"), "lon": br.get("lon")}
    if z == "pause":
        return {"status": "pause", "text": "Pause", "seit": letzte["zeit"], "adresse": letzte.get("adresse"),
                "lat": letzte.get("lat"), "lon": letzte.get("lon")}
    if z == "da":
        start = schicht_start(conn, ma["id"]) or letzte
        return {"status": "da", "text": "Eingestempelt · Bereitschaft" if br else "Eingestempelt", "seit": start["zeit"],
                "adresse": start.get("adresse"), "lat": start.get("lat"), "lon": start.get("lon"),
                "bereitschaft": br["zeit"] if br else None}
    a = abwesenheit_heute(conn, ma["id"], dt.datetime.now(TZ).date())
    if a:
        frei = a["art"] not in config.PRIVATE_ARTEN   # Krank/Sonstiges: Grund steht nicht in der Liste
        return {"status": "urlaub" if frei else "abwesend", "text": art_text(a["art"]) if frei else "Abwesend",
                "seit": None}
    return {"status": "aus", "text": "Nicht da", "seit": letzte["zeit"] if letzte else None}


def schicht_start(conn, ma_id):
    r = conn.execute(select(buchung).where(buchung.c.ma_id == ma_id, buchung.c.storniert.is_not(True),
                                           buchung.c.art == "kommen")
                     .order_by(buchung.c.zeit.desc(), buchung.c.id.desc()).limit(1)).mappings().first()
    if r:
        r = dict(r)
        r["zeit"] = as_utc(r["zeit"])
    return r


def monat_gesperrt(conn, t):
    lokal = t.astimezone(TZ)
    return conn.execute(select(monatsabschluss.c.monat)
                        .where(monatsabschluss.c.monat == f"{lokal.year}-{lokal.month:02d}")).first() is not None


def stempeln(conn, ma, aktion, quelle, ort=None, wer=None):
    """aktion: auto (Kommen/Gehen) | pause (Pause beginnen bzw. beenden – ohne jede Pausenprüfung) |
    neu (Kommen, obwohl noch eingestempelt – Ausstempeln vergessen) | bereit (Bereitschaft beginnt – vor oder während des Dienstes) | bereit_ende.
    Kommen und Gehen beenden eine laufende Bereitschaft von selbst. Rückgabe {art, text, zeit}."""
    jetzt = now_utc()
    letzte = letzte_buchung(conn, ma["id"])
    z = zustand(letzte)
    zuletzt = letzte_buchung(conn, ma["id"], None)
    # nach der Unterweisung (automatisch ausgestempelt) darf der Dienst sofort beginnen
    if zuletzt and zuletzt["quelle"] != "unterweisung" and (jetzt - zuletzt["zeit"]).total_seconds() < 60:
        raise Fehler("Du hast gerade eben schon gestempelt")
    br = bereitschaft_offen(conn, ma["id"])
    if aktion == "pause":   # Knopf „Pause“ / „Pause beenden“; die Dauer wird abgezogen, geprüft wird nichts
        if z == "aus":
            raise Fehler("Eine Pause gibt es nur während des Dienstes")
        art = "pause_ende" if z == "pause" else "pause_start"
    elif aktion == "bereit":
        if br:
            raise Fehler("Die Bereitschaft läuft schon")
        art = "bereit_start"
    elif aktion == "bereit_ende":
        if not br:
            raise Fehler("Es läuft keine Bereitschaft")
        art = "bereit_ende"
    elif aktion == "neu":   # Ausstempeln vergessen: neue Schicht beginnen, die alte bleibt offen (→ Nachtrag)
        art = "kommen"
    else:
        art = "kommen" if z == "aus" else "gehen"
    ort = ort or {}
    conn.execute(insert(buchung).values(ma_id=ma["id"], zeit=jetzt, art=art, quelle=quelle, erstellt=jetzt,
                                        storniert=False, lat=ort.get("lat"), lon=ort.get("lon"),
                                        genauigkeit=ort.get("genauigkeit"), adresse=ort.get("adresse")))
    log(conn, wer or ma["name"], "stempeln", ma=ma["id"], art=art, quelle=quelle)
    conn.commit()
    texte = {"kommen": "Willkommen", "gehen": "Schönen Feierabend", "pause_start": "Gute Pause",
             "pause_ende": "Pause beendet", "bereit_start": "Bereitschaft beginnt", "bereit_ende": "Bereitschaft beendet"}
    text = f"{texte[art]}, {ma['name'].split()[0]}!"
    if br and art in ("kommen", "gehen"):
        text += " Die Bereitschaft ist beendet."
    return {"art": art, "text": text,
            "zeit": jetzt.astimezone(TZ).strftime("%H:%M")}


# ----------------------------------------------------------------- Auswertung
def monatsgrenzen(jahr, monat):
    a = dt.datetime(jahr, monat, 1, tzinfo=TZ)
    b = dt.datetime(jahr + (monat == 12), monat % 12 + 1, 1, tzinfo=TZ)
    return a, b


def schichten_monat(conn, ma_id, jahr, monat, jetzt=None):
    """Schichten, die Minuten im Monat haben (mit Puffer, damit Nacht- und Vormonatsschichten passen)."""
    a, b = monatsgrenzen(jahr, monat)
    bu = buchungen_von(conn, ma_id, a - dt.timedelta(days=2), b + dt.timedelta(days=1))
    alle = zeit.pruefen(zeit.schichten(bu), jetzt)
    return [s for s in alle if any(d.year == jahr and d.month == monat for d in s["tage"])
            or (s["start"].astimezone(TZ).year, s["start"].astimezone(TZ).month) == (jahr, monat)]


def soll_monat(ma, jahr, monat, daten=None):
    if ma["soll_min_monat"]:
        return ma["soll_min_monat"], "fest"
    daten = daten if daten is not None else dienstplan.laden()
    if not daten or not ma["dienstplan_id"]:
        return 0, "unbekannt"
    d, n = dt.date(jahr, monat, 1), 0
    while d.month == monat:
        n += sum(dienstplan.soll_minuten(e) for e in dienstplan.eintraege(daten, ma["dienstplan_id"], d)
                 if e["start"])
        d += dt.timedelta(days=1)
    return n, "dienstplan"


def monatszeile(conn, ma, jahr, monat, daten=None):
    liste = schichten_monat(conn, ma["id"], jahr, monat)
    summe = zeit.monat_summe(liste, jahr, monat)
    soll, quelle = soll_monat(ma, jahr, monat, daten)
    hinweise = {}
    for s in liste:
        for h in s["hinweise"]:
            k = h.split(":")[0].split(" (")[0]
            hinweise[k] = hinweise.get(k, 0) + 1
        if s["ende"] is None and (s.get("ohne_gehen") or s["start"] < now_utc() - dt.timedelta(hours=16)):
            hinweise["vergessen auszustempeln"] = hinweise.get("vergessen auszustempeln", 0) + 1
    return {"ma_id": ma["id"], "name": ma["name"], "personalnr": ma["personalnr"], "ist": summe["arbeit"],
            "soll": soll, "soll_quelle": quelle, "saldo": summe["arbeit"] - soll if quelle != "unbekannt" else None,
            "nacht": summe["nacht"], "nacht_0_4": summe["nacht_0_4"], "sonntag": summe["sonntag"],
            "feiertag": summe["feiertag"], "pause": summe["pause"], "schichten": len(liste),
            "bereitschaft": summe["bereitschaft"],   # davon Bereitschaft (ist bezahlte Arbeitszeit, steckt in „ist“)
            # Stunden (nicht Minuten!) für Urlaub/Krank bei Stundenlohn laut Plan, sonst None
            "urlaub_krank_std": stundenlohn.urlaub_krank_stunden(
                daten if daten is not None else dienstplan.laden(), ma["dienstplan_id"], jahr, monat),
            "hinweise": [f"{n}× {k}" for k, n in hinweise.items()]}


def monatsbericht(conn, jahr, monat):
    gespeichert = conn.execute(select(monatsabschluss).where(
        monatsabschluss.c.monat == f"{jahr}-{monat:02d}")).mappings().first()
    if gespeichert and gespeichert["ergebnis"]:
        return gespeichert["ergebnis"], True
    daten = dienstplan.laden()
    mas = conn.execute(select(mitarbeiter).where(mitarbeiter.c.aktiv.is_not(False))
                       .order_by(mitarbeiter.c.name)).mappings().all()
    return [monatszeile(conn, m, jahr, monat, daten) for m in mas], False


def ueberstundenkonto(conn, ma):
    """Startsaldo + abgeschlossene Monate + laufender Monat (live)."""
    s = ma["saldo_start_min"] or 0
    for r in conn.execute(select(monatsabschluss.c.ergebnis)).scalars():
        for z in r or []:
            if z["ma_id"] == ma["id"] and z.get("saldo") is not None:
                s += z["saldo"]
    h = dt.datetime.now(TZ)
    if not conn.execute(select(monatsabschluss.c.monat).where(
            monatsabschluss.c.monat == f"{h.year}-{h.month:02d}")).first():
        z = monatszeile(conn, ma, h.year, h.month)
        # Soll nur bis heute zählen, sonst wäre das Konto am Monatsanfang stark im Minus
        if z["soll_quelle"] == "dienstplan":
            daten = dienstplan.laden()
            soll, d = 0, dt.date(h.year, h.month, 1)
            while d <= h.date():
                soll += sum(dienstplan.soll_minuten(e)
                            for e in dienstplan.eintraege(daten, ma["dienstplan_id"], d)
                            if e["start"] and e["ende"] <= h.replace(tzinfo=None))
                d += dt.timedelta(days=1)
            s += z["ist"] - soll
        elif z["saldo"] is not None:
            s += z["saldo"]
    return s


def resturlaub(conn, ma, jahr=None):
    """Noch verfügbarer Urlaub (Rest des Jahres + noch gültiger Übertrag), siehe urlaub.konto."""
    from . import urlaub
    return urlaub.konto(conn, ma, jahr)["rest"]


def betroffene_tage(ma, von, bis, art=None):
    """Tage eines Antrags. Urlaub mit 5-/6-Tage-Woche: Arbeitstage ohne Feiertage, sonst Schichten laut Dienstplan."""
    if art == "urlaub" and ma.get("tage_woche") in (5, 6):
        from . import urlaub
        return sum(urlaub.tage_je_jahr(ma["tage_woche"], von, bis).values()), f"woche{ma['tage_woche']}"
    daten = dienstplan.laden()
    if daten and ma["dienstplan_id"]:
        return dienstplan.geplante_tage(daten, ma["dienstplan_id"], von, bis), "dienstplan"
    n, d = 0, von
    while d <= bis:  # ohne Dienstplan: Werktage Mo–Fr
        n += d.weekday() < 5
        d += dt.timedelta(days=1)
    return n, "werktage"


# ----------------------------------------------------------------- Nachträge (vergessenes Stempeln)
MAX_SCHICHT_STUNDEN = 24


def schicht_pruefen(conn, ma_id, kommen, gehen, ersetzt=()):
    """Prüft einen Nachtrag/eine Änderung (Zeiten UTC). Gibt die zu stornierenden Buchungen zurück."""
    if gehen <= kommen:
        raise Fehler("„Gehen“ muss nach „Kommen“ liegen")
    if gehen - kommen > dt.timedelta(hours=MAX_SCHICHT_STUNDEN):
        raise Fehler(f"Eine Schicht darf höchstens {MAX_SCHICHT_STUNDEN} Stunden lang sein")
    if gehen > now_utc() + dt.timedelta(minutes=5):
        raise Fehler("Zeiten in der Zukunft kann man nicht nachtragen")
    alt = []
    for bid in ersetzt or ():
        b = conn.execute(select(buchung).where(buchung.c.id == int(bid))).mappings().first()
        if not b or b["ma_id"] != ma_id:
            raise Fehler("Buchung nicht gefunden")
        if b["storniert"]:
            raise Fehler("Die Schicht wurde inzwischen schon geändert – bitte neu laden")
        b = dict(b)
        b["zeit"] = as_utc(b["zeit"])
        alt.append(b)
    for t in [kommen, gehen] + [b["zeit"] for b in alt]:
        if monat_gesperrt(conn, t):
            raise Fehler(f"Der Monat {t.astimezone(TZ):%m/%Y} ist abgeschlossen")
    ids = {b["id"] for b in alt}
    andere = [b for b in buchungen_von(conn, ma_id, kommen - dt.timedelta(minutes=1), gehen + dt.timedelta(minutes=1))
              if b["id"] not in ids and b["art"] not in zeit.BEREIT]
    if andere:
        raise Fehler("In diesem Zeitraum gibt es schon Buchungen (" + ", ".join(
            f"{b['zeit'].astimezone(TZ):%d.%m. %H:%M}" for b in andere[:3]) + ") – bitte diese Schicht ändern")
    # Eine offene Schicht davor würde mit dem neuen „Kommen“ enden – das ist gewollt nur, wenn sie ersetzt wird
    vorher = conn.execute(select(buchung).where(buchung.c.ma_id == ma_id, buchung.c.storniert.is_not(True),
                                                buchung.c.zeit < kommen, buchung.c.id.not_in(ids or {0}),
                                                buchung.c.art.in_(SCHICHT_ARTEN))
                          .order_by(buchung.c.zeit.desc(), buchung.c.id.desc()).limit(1)).mappings().first()
    if vorher and vorher["art"] != "gehen" and as_utc(vorher["zeit"]) > kommen - dt.timedelta(hours=MAX_SCHICHT_STUNDEN):
        raise Fehler(f"Die Schicht ab {as_utc(vorher['zeit']).astimezone(TZ):%d.%m. %H:%M} ist noch offen – bitte "
                     "zuerst diese ändern (Gehen nachtragen)")
    return alt


def schicht_loeschen_pruefen(conn, ma_id, ids):
    """Prüft das Löschen einer Schicht (Buchungs-ids). Gibt die Buchungen (Zeiten UTC, nach Zeit sortiert) zurück."""
    if not ids:
        raise Fehler("Keine Schicht angegeben")
    alt = []
    for bid in ids:
        b = conn.execute(select(buchung).where(buchung.c.id == int(bid))).mappings().first()
        if not b or b["ma_id"] != ma_id:
            raise Fehler("Buchung nicht gefunden")
        if b["storniert"]:
            raise Fehler("Die Schicht wurde inzwischen schon geändert – bitte neu laden")
        b = dict(b)
        b["zeit"] = as_utc(b["zeit"])
        if monat_gesperrt(conn, b["zeit"]):
            raise Fehler(f"Der Monat {b['zeit'].astimezone(TZ):%m/%Y} ist abgeschlossen")
        alt.append(b)
    return sorted(alt, key=lambda b: (b["zeit"], b["id"]))


def schicht_loeschen(conn, ma, ids, grund, wer, quelle="korrektur"):
    """Schicht löschen: alle Buchungen stornieren (mit Grund, bleiben sichtbar) – Buchungen werden nie gelöscht."""
    alt = schicht_loeschen_pruefen(conn, ma["id"], ids)
    for b in alt:
        conn.execute(update(buchung).where(buchung.c.id == b["id"]).values(storniert=True,
                                                                           grund=f"gelöscht: {grund}"[:500]))
    log(conn, wer, "schicht_geloescht", ma=ma["id"], storniert=[b["id"] for b in alt], grund=grund, quelle=quelle)
    return alt


def schicht_setzen(conn, ma, kommen, gehen, ersetzt, grund, wer, quelle="korrektur"):
    """Schicht nachtragen oder ändern: alte Buchungen stornieren (mit Grund), Kommen + Gehen neu buchen.
    Vollständige Pausen innerhalb der neuen Zeiten bleiben stehen (sonst würden sie als Arbeitszeit bezahlt)."""
    alt = schicht_pruefen(conn, ma["id"], kommen, gehen, ersetzt)
    folge = sorted(alt, key=lambda b: (b["zeit"], b["id"]))
    pausen = {b["id"] for a, e in zip(folge, folge[1:]) if (a["art"], e["art"]) == ("pause_start", "pause_ende")
              and kommen < a["zeit"] and e["zeit"] <= gehen for b in (a, e)}
    alt = [b for b in alt if b["id"] not in pausen]
    jetzt = now_utc()
    for b in alt:
        conn.execute(update(buchung).where(buchung.c.id == b["id"]).values(storniert=True,
                                                                           grund=f"geändert: {grund}"[:500]))
    neu = []
    for t, art in ((kommen, "kommen"), (gehen, "gehen")):
        neu.append(conn.execute(insert(buchung).values(ma_id=ma["id"], zeit=t, art=art, quelle=quelle, erstellt=jetzt,
                                                       storniert=False, grund=grund)).inserted_primary_key[0])
    log(conn, wer, "schicht_geaendert" if alt else "schicht_nachgetragen", ma=ma["id"], kommen=kommen, gehen=gehen,
        storniert=[b["id"] for b in alt], neu=neu, grund=grund, quelle=quelle)
    return neu


# ----------------------------------------------------------------- Vergessenes Stempeln: Dienstplan-Zeit übernehmen
UTC = dt.timezone.utc


def _dienste_utc(daten, ma, jetzt):
    """Geplante Dienste mit Uhrzeit von gestern und heute als (Beginn, Ende) in UTC."""
    heute = jetzt.astimezone(TZ).date()
    out = []
    for tag in (heute - dt.timedelta(days=1), heute):
        for e in dienstplan.eintraege(daten, ma["dienstplan_id"], tag):
            if e["start"] and e["ende"]:
                out.append((e["start"].replace(tzinfo=TZ).astimezone(UTC), e["ende"].replace(tzinfo=TZ).astimezone(UTC)))
    return out


def plan_stempeln(conn, ma, aktion, daten, buchen=False):
    """Vergessenes Kommen/Gehen mit der geplanten Dienstplan-Zeit buchen – ohne Bestätigung der Leitung.
    Gebucht wird nie eine frei eingegebene Zeit, nur Beginn bzw. Ende des eigenen Dienstes laut Dienstplan.
    aktion: kommen | gehen. Ohne buchen nur der Vorschlag. Rückgabe {art, zeit (UTC), text}."""
    if aktion not in ("kommen", "gehen"):
        raise Fehler("Unbekannte Aktion")
    jetzt = now_utc()
    z = zustand(letzte_buchung(conn, ma["id"]))
    dienste = _dienste_utc(daten, ma, jetzt)
    if aktion == "kommen":
        if z != "aus":
            raise Fehler("Du bist schon eingestempelt")
        letzte = letzte_buchung(conn, ma["id"], None)
        laufend = [d for d in dienste if d[0] <= jetzt < d[1] and not (letzte and letzte["zeit"] >= d[0])]
        if not laufend:
            raise Fehler("Im Dienstplan läuft gerade kein Dienst, der noch nicht gestempelt ist – bitte „Zeit nachtragen“ nutzen")
        t = max(laufend)[0]
        art = "kommen"
    else:
        if z == "pause":
            raise Fehler("Bitte zuerst die Pause beenden oder die Zeit über „Ändern“ korrigieren")
        if z != "da":
            raise Fehler("Du bist nicht eingestempelt")
        start = schicht_start(conn, ma["id"])
        passend = [d for d in dienste if d[0] - dt.timedelta(hours=3) <= start["zeit"] <= d[1]]
        if not passend:
            raise Fehler("Zu deiner Schicht gibt es keinen Dienst im Dienstplan – bitte „Ändern“ nutzen")
        t = max(p[1] for p in passend)
        if t > jetzt:
            raise Fehler("Dein Dienst läuft noch – bitte ganz normal ausstempeln")
        if t <= start["zeit"] or (letzte_buchung(conn, ma["id"], None) or start)["zeit"] > t:
            raise Fehler("Die Dienstplan-Zeit passt nicht zu deinen Buchungen – bitte „Ändern“ nutzen")
        art = "gehen"
    if monat_gesperrt(conn, t):
        raise Fehler(f"Der Monat {t.astimezone(TZ):%m/%Y} ist abgeschlossen")
    text = f"{'Kommen' if art == 'kommen' else 'Gehen'} um {t.astimezone(TZ):%H:%M} Uhr (Dienstplan)"
    if buchen:
        grund = "Dienstplan-Zeit nach Erinnerung übernommen"
        conn.execute(insert(buchung).values(ma_id=ma["id"], zeit=t, art=art, quelle="plan", erstellt=jetzt,
                                            storniert=False, grund=grund))
        log(conn, ma["name"], "plan_stempeln", ma=ma["id"], art=art, zeit=t, grund=grund)
    return {"art": art, "zeit": t, "text": text}
