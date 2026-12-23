# -*- coding: utf-8 -*-
"""Vertretungsanfrage bei Krankheit.

Auslöser: Antrag „Krank“ im Portal (aus_antrag) oder eine Schicht, die im Dienstplan/Dienstplan Wachdienst durch das
Krank-Kürzel (CODE_KRANK) ersetzt wurde (aus_plan, im Wartungslauf: Vergleich mit dem zuletzt gesehenen Plan).
Gefragt wird, wer an dem Tag nichts im Plan hat, nicht abwesend ist, die Ruhezeit einhält und die Dienstart machen
darf („allowed“ im Dienstplan, leer = alle). Antwort 2 Stunden lang; den Plan ändert die Leitung.
"""
import datetime as dt
import re
from zoneinfo import ZoneInfo

from sqlalchemy import insert, select, update

from . import config, dienstplan, feiertage
from .db import konto, merker, mitarbeiter, now_utc, vertretung, vertretung_antwort

TZ = ZoneInfo(config.TZ)
FRIST = dt.timedelta(hours=2)
RUHE_H = 11          # ArbZG § 5
VORAUS_TAGE = 14     # nur Schichten der nächsten zwei Wochen
WT = ["Mo", "Di", "Mi", "Do", "Fr", "Sa", "So"]


def _erlaubt(emp, code):
    roh = [c for c in re.split(r"[,\s;]+", emp.get("allowed") or "") if c]
    return not roh or code in roh


def _abwesend(daten, eid, tag):
    iso = tag.isoformat()
    return any(a.get("emp") == eid and a.get("von", "") <= iso <= a.get("bis", "") for a in daten.get("absences") or [])


def _plan_code(daten, eid, tag):
    return (daten.get("plans") or {}).get(f"{tag.year}-{tag.month:02d}", {}).get(eid, {}).get(str(tag.day), "")


def _ausgeschieden(emp, tag):
    try:
        return dt.datetime.strptime(emp.get("austritt") or "", "%d.%m.%Y").date() < tag
    except ValueError:
        return False


def _laeuft(tage, tag):
    """Wird der Dienst an dem Tag besetzt? Feld „tage“ wie in Dienstplan Wachdienst („Mo-Fr“, „Sa, !Ft“, „Ft“; leer = täglich)."""
    wt_namen = [w.lower() for w in WT]
    menge = set()
    for teil in re.split(r"[,;\s]+", re.sub(r"ohne\s+(ft|feiertage?)", "!ft", tage or "", flags=re.I).lower()):
        if not teil:
            continue
        if teil.startswith(("!f", "ohne")):
            menge.add(8)
        elif teil.startswith(("ft", "feiertag")):
            menge.add(7)
        else:
            a, _, b = teil.partition("-")
            if a[:2] not in wt_namen or (b and b[:2] not in wt_namen):
                return True      # unbekannte Schreibweise: lieber prüfen als übersehen
            i, k = wt_namen.index(a[:2]), wt_namen.index((b or a)[:2])
            menge.update((i + n) % 7 for n in range((k - i) % 7 + 1))
    if not menge:
        return True
    if tag in feiertage.feiertage(tag.year, config.BUNDESLAND):
        return 8 not in menge and bool(menge & {5, 6, 7})
    wt = {x for x in menge if x < 7} or (set(range(7)) if 8 in menge else set())
    return tag.weekday() in wt


def engpaesse(daten, emp_id, von, bis, abwesend=()):
    """Urlaubsprüfung: Dienste mit „min_verfuegbar“, für die ohne emp_id an einem Tag von–bis zu wenige Geeignete da sind.
    abwesend = weitere (eid, von, bis), z. B. im Portal genehmigte Anträge, die noch nicht im Plan stehen."""
    frei_codes = {c for c in config.DIENSTPLAN_CODES.values() if c}
    treffer = {}
    for s in (daten or {}).get("shifts") or []:
        code, roh = s.get("code"), str(s.get("min_verfuegbar") or "").strip()
        if not roh.isdigit() or not int(roh):
            continue
        geeignet = [e for e in daten.get("employees") or [] if e.get("id") and _erlaubt(e, code)]
        if not any(e["id"] == emp_id for e in geeignet):   # der Antragsteller kann den Dienst gar nicht
            continue
        tag = von
        while tag <= bis:
            if not _laeuft(s.get("tage"), tag):
                tag += dt.timedelta(days=1)
                continue
            da = [e for e in geeignet if e["id"] != emp_id and not _ausgeschieden(e, tag) and not _abwesend(daten, e["id"], tag)
                  and not frei_codes & set(dienstplan.teile(_plan_code(daten, e["id"], tag)))
                  and not any(x == e["id"] and a <= tag <= b for x, a, b in abwesend)]
            if len(da) < int(roh):
                treffer.setdefault((code, int(roh)), []).append(f"{tag:%d.%m.} nur {len(da)}")
            tag += dt.timedelta(days=1)
    return [f"{code} (mind. {n}): " + ", ".join(t[:6]) + (f" und {len(t) - 6} weitere Tage" if len(t) > 6 else "")
            for (code, n), t in treffer.items()]


def kandidaten(daten, krank_id, tag, code, start, ende, ruhe_h=RUHE_H):
    """Dienstplan-ids, die die Schicht code am tag (start/ende lokal, naiv) übernehmen könnten."""
    ruhe = dt.timedelta(hours=ruhe_h)
    out = []
    for e in (daten or {}).get("employees") or []:
        eid = e.get("id")
        if not eid or eid == krank_id or not _erlaubt(e, code) or _abwesend(daten, eid, tag) \
                or _plan_code(daten, eid, tag):      # schon eingeplant oder Urlaub/Frei/Krank eingetragen
            continue
        frei = True
        for i in (-2, -1, 1, 2):   # Ruhezeit zu allen Diensten davor und danach
            for x in dienstplan.eintraege(daten, eid, tag + dt.timedelta(days=i), nur_veroeffentlicht=False):
                if x["start"] and not (x["ende"] + ruhe <= start or ende + ruhe <= x["start"]):
                    frei = False
        if frei:
            out.append(eid)
    return out


def _lokal(t):
    return t.replace(tzinfo=TZ).astimezone(dt.timezone.utc)


def anfragen(conn, daten, emp_id, schichten, quelle, ma_id=None):
    """Legt für jede Schicht [(tag, code)] eine Anfrage an (je Mitarbeiter, Tag und Dienst nur einmal) und gibt die Mails
    zurück: [(empfänger, betreff, text)] – verschickt wird nach dem Commit."""
    jetzt = now_utc()
    mails = []
    for tag, code in schichten:
        e = dienstplan.eintrag(daten, emp_id, tag, nur_veroeffentlicht=False, code=code)
        if not e or not e["start"]:
            continue
        start, ende = _lokal(e["start"]), _lokal(e["ende"])
        if start <= jetzt or start > jetzt + dt.timedelta(days=VORAUS_TAGE) or conn.execute(
                select(vertretung.c.id).where(vertretung.c.emp == emp_id, vertretung.c.datum == tag,
                                              vertretung.c.code == e["code"])).first():   # je Dienst nur einmal
            continue
        if ma_id is None:
            r = conn.execute(select(mitarbeiter.c.id).where(mitarbeiter.c.dienstplan_id == emp_id)).first()
            ma_id = r[0] if r else None
        ids = kandidaten(daten, emp_id, tag, e["code"], e["start"], e["ende"])
        mas = conn.execute(select(mitarbeiter).where(mitarbeiter.c.dienstplan_id.in_(ids),
                                                     mitarbeiter.c.aktiv.is_not(False))).mappings().all() if ids else []
        mas = [m for m in mas if not m["austritt"] or m["austritt"] >= tag]
        frist = min(jetzt + FRIST, start)
        vid = conn.execute(insert(vertretung).values(
            ma_id=ma_id, emp=emp_id, datum=tag, code=e["code"], name=e["name"], start=start, ende=ende, quelle=quelle,
            erstellt=jetzt, frist=frist)).inserted_primary_key[0]
        for m in mas:
            conn.execute(insert(vertretung_antwort).values(vertretung_id=vid, ma_id=m["id"], antwort="offen"))
        an = [r[0] for r in conn.execute(select(konto.c.email).where(
            konto.c.ma_id.in_([m["id"] for m in mas]), konto.c.aktiv.is_not(False), konto.c.email.is_not(None)))] \
            if mas else []
        if an:
            wann = f"{WT[tag.weekday()]} {tag:%d.%m.} {e['start']:%H:%M}–{e['ende']:%H:%M} Uhr"
            f_lokal = frist.astimezone(TZ)
            mails.append((an, f"{config.FIRMA}-Portal: Vertretung gesucht – {e['name']} {wann}",
                          f"Hallo,\n\nfür die Schicht {e['name']} ({e['code']}) am {wann} wird kurzfristig "
                          f"Ersatz gesucht. Kannst du übernehmen?\n\nBitte bis {f_lokal:%d.%m. %H:%M} Uhr im Portal "
                          f"antworten („Kann übernehmen“ oder „Geht leider nicht“): {config.BASE_URL}/\n\n"
                          f"Danach ist die Anfrage geschlossen. Eingetragen wird die Schicht erst von der Leitung."))
    return mails


def aus_antrag(conn, daten, ma, von, bis):
    """Krankmeldung im Portal: geplante Schichten von–bis (der Plan enthält sie noch)."""
    if not daten or not ma["dienstplan_id"]:
        return []
    tage = [von + dt.timedelta(days=i) for i in range((bis - von).days + 1)]
    return anfragen(conn, daten, ma["dienstplan_id"],
                    [(t, c) for t in tage for c in dienstplan.teile(_plan_code(daten, ma["dienstplan_id"], t))],
                    "antrag", ma["id"])


def _geplant(daten, heute):
    """{"emp|JJJJ-MM-TT": „code“ bzw. „W1+L2“} aller Dienste mit Uhrzeit von heute bis VORAUS_TAGE."""
    out = {}
    for e in daten.get("employees") or []:
        for i in range(VORAUS_TAGE + 1):
            t = heute + dt.timedelta(days=i)
            codes = [x["code"] for x in dienstplan.eintraege(daten, e.get("id"), t, nur_veroeffentlicht=False)
                     if x["start"]]
            if codes:
                out[f"{e['id']}|{t.isoformat()}"] = "+".join(codes)
    return out


def aus_plan(conn, daten, heute=None):
    """Wartungslauf: Schichten, die seit dem letzten Lauf durch das Krank-Kürzel ersetzt wurden."""
    krank = config.DIENSTPLAN_CODES.get("krank")
    if not daten or not krank:
        return []
    heute = heute or dt.datetime.now(TZ).date()
    neu = _geplant(daten, heute)
    r = conn.execute(select(merker.c.wert).where(merker.c.name == "plan_schichten")).first()
    mails = []
    if r is None:
        conn.execute(insert(merker).values(name="plan_schichten", wert=neu))
        return mails
    for k, code in (r[0] or {}).items():
        eid, iso = k.split("|")
        tag = dt.date.fromisoformat(iso)
        if tag < heute or krank not in dienstplan.teile(_plan_code(daten, eid, tag)):
            continue
        weg = [c for c in dienstplan.teile(code) if c not in dienstplan.teile(neu.get(k))]
        if weg:
            mails += anfragen(conn, daten, eid, [(tag, c) for c in weg], "dienstplan")
    if neu != r[0]:
        conn.execute(update(merker).where(merker.c.name == "plan_schichten").values(wert=neu))
    return mails
