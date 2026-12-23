# -*- coding: utf-8 -*-
"""Offene Dienste: Dienstplan Wachdienst legt die unterbesetzten Dienste der nächsten 4 Wochen in die Nextcloud
(<Zeiterfassung>/Antraege/offene-dienste.json). Geeignete Mitarbeiter sehen sie im Portal und melden sich freiwillig;
die Leitung bestätigt jede Übernahme, erst dann wird der Dienst in den Plan eingetragen (nichts automatisch).
Geeignet = wie bei der Vertretungsanfrage (vertretung.kandidaten): am Tag nichts eingeplant, nicht abwesend, Ruhezeit, erlaubte Dienstart –
und nicht in der Liste „nicht“ des Dienstes (Arbeitszeit-Schnitt, rechnet Dienstplan Wachdienst).
"""
import datetime as dt
import json
import logging
import time
from zoneinfo import ZoneInfo

from sqlalchemy import insert, select, update

from . import config, dienstplan, nextcloud, vertretung
from .db import dienst_meldung, konto, mitarbeiter, now_utc
from .logik import Fehler

L = logging.getLogger("portal.offene_dienste")
TZ = ZoneInfo(config.TZ)
VORAUS_TAGE = 28
_cache = {"zeit": 0.0, "liste": []}


def _jetzt():
    return dt.datetime.now(TZ).replace(tzinfo=None)


def _pfad():
    return f"{config.NC_ORDNER_ZEITERFASSUNG.strip('/')}/Antraege/offene-dienste.json"


def lesen(max_alter=120):
    """Dienste aus der Nextcloud: [{datum(date), code, name, start(datetime), ende(datetime)}], kurz zwischengespeichert."""
    if time.time() - _cache["zeit"] < max_alter:
        return _cache["liste"]
    liste = []
    if nextcloud.aktiv() and config.NC_ORDNER_ZEITERFASSUNG:
        try:
            st, inhalt, _ = nextcloud.datei_lesen(_pfad())
            if st == 200:
                for d in json.loads(inhalt).get("dienste") or []:
                    try:
                        tag = dt.date.fromisoformat(d["datum"])
                        a = dt.datetime.combine(tag, dt.time.fromisoformat(d["start"]))
                        b = dt.datetime.combine(tag, dt.time.fromisoformat(d["ende"]))
                    except (KeyError, ValueError):
                        continue
                    if b <= a:
                        b += dt.timedelta(days=1)
                    liste.append({"datum": tag, "code": str(d.get("code") or ""), "name": str(d.get("name") or d.get("code") or ""),
                                  "start": a, "ende": b, "nicht": [str(i) for i in d.get("nicht") or []]})
            elif st != 404:
                raise ConnectionError(f"HTTP {st}")
        except (ValueError, TypeError) as e:
            L.warning("offene-dienste.json: %s", e)
        except Exception as e:   # Nextcloud nicht erreichbar: letzter Stand bleibt, neuer Versuch nach einer Minute
            L.warning("offene-dienste.json lesen: %s", e)
            _cache["zeit"] = time.time() - max_alter + 60
            return _cache["liste"]
    _cache.update(zeit=time.time(), liste=liste)
    return liste


UEBERGABE = dt.timedelta(hours=1)   # so lange darf es dauern, bis ein bestätigter Dienst im Plan steht


def vergeben(conn, datum, code, daten=None):
    """Ist der Dienst durch eine bestätigte Übernahme besetzt, auch wenn ihn die Liste von Dienstplan Wachdienst noch zeigt?
    Maßgeblich ist der Plan: Wird der Übernehmer wieder ausgetragen (z. B. krank) oder fehlt noch jemand, ist der Dienst offen."""
    rows = conn.execute(select(dienst_meldung.c.am, mitarbeiter.c.dienstplan_id).join(
        mitarbeiter, mitarbeiter.c.id == dienst_meldung.c.ma_id).where(
        dienst_meldung.c.datum == datum, dienst_meldung.c.code == code, dienst_meldung.c.status == "bestaetigt")).all()
    if not rows:
        return False
    key = f"{datum.year}-{datum.month:02d}"
    tag = {eid: dienstplan.teile(z.get(str(datum.day))) for eid, z in ((daten or {}).get("plans") or {}).get(key, {}).items()}
    if any(am and now_utc() - am.replace(tzinfo=am.tzinfo or dt.timezone.utc) < UEBERGABE and code not in tag.get(eid, [])
           for am, eid in rows):
        return True
    if not any(code in tag.get(eid, []) for _, eid in rows):
        return False
    soll = str((dienstplan._zeiten(daten, key).get(code) or {}).get("soll") or "").strip()
    return sum(code in z for z in tag.values()) >= (int(soll) if soll.isdigit() else 1)


def fuer_ma(conn, ma, heute=None, dienste=None, daten=None):
    """Offene Dienste, die dieser Mitarbeiter übernehmen könnte, mit eigenem Meldestand: [{datum, code, name, start, ende,
    meldung: {id, status}|None}]."""
    if not ma.get("dienstplan_id"):
        return []
    heute = heute or _jetzt().date()
    dienste = lesen() if dienste is None else dienste
    daten = dienstplan.laden() if daten is None else daten
    if not daten:
        return []
    meine = {(m["datum"], m["code"]): m for m in conn.execute(select(dienst_meldung).where(
        dienst_meldung.c.ma_id == ma["id"], dienst_meldung.c.status.in_(["offen", "bestaetigt"]))).mappings()}
    jetzt = _jetzt()
    out = []
    for d in sorted(dienste, key=lambda x: (x["datum"], x["start"], x["code"])):
        if not (heute <= d["datum"] <= heute + dt.timedelta(days=VORAUS_TAGE)) or d["start"] <= jetzt:
            continue
        m = meine.get((d["datum"], d["code"]))
        if not m and ma["dienstplan_id"] in d.get("nicht", ()):   # Arbeitszeit-Schnitt (rechnet Dienstplan Wachdienst)
            continue
        if not m and (vergeben(conn, d["datum"], d["code"], daten) or ma["dienstplan_id"] not in vertretung.kandidaten(
                daten, None, d["datum"], d["code"], d["start"], d["ende"])):
            continue
        out.append({**d, "meldung": {"id": m["id"], "status": m["status"]} if m else None})
    return out


def melden(conn, ma, datum, code):
    """Freiwillige Meldung des Mitarbeiters; die Leitung bestätigt. → Meldung (dict)."""
    d = next((x for x in fuer_ma(conn, ma) if x["datum"] == datum and x["code"] == code), None)
    if not d:
        raise Fehler("Dieser Dienst ist nicht (mehr) offen oder passt nicht zu deinem Plan")
    if d["meldung"]:
        raise Fehler("Du hast dich für diesen Dienst schon gemeldet")
    mid = conn.execute(insert(dienst_meldung).values(
        ma_id=ma["id"], datum=datum, code=code, name=d["name"], start=d["start"], ende=d["ende"], status="offen",
        erstellt=now_utc())).inserted_primary_key[0]
    return {"id": mid, "name": d["name"], "start": d["start"], "ende": d["ende"]}


def zurueckziehen(conn, ma_id, mid):
    r = conn.execute(update(dienst_meldung).where(dienst_meldung.c.id == mid, dienst_meldung.c.ma_id == ma_id,
                                                  dienst_meldung.c.status == "offen").values(status="zurueckgezogen", am=now_utc()))
    if r.rowcount != 1:
        raise Fehler("Meldung nicht gefunden oder schon entschieden")


def offene_meldungen(conn):
    """Für die Leitung: alle noch nicht entschiedenen Meldungen, nach Dienst gruppiert sortiert."""
    rows = conn.execute(select(dienst_meldung, mitarbeiter.c.name.label("ma_name")).join(
        mitarbeiter, mitarbeiter.c.id == dienst_meldung.c.ma_id).where(dienst_meldung.c.status == "offen")
        .order_by(dienst_meldung.c.datum, dienst_meldung.c.code, dienst_meldung.c.erstellt)).mappings().all()
    jetzt = _jetzt()
    return [r for r in rows if r["start"] > jetzt]


def entscheiden(conn, mid, bestaetigen, von):
    """Leitung bestätigt oder lehnt ab. Bei Bestätigung wird der Dienst in den Plan eingetragen und konkurrierende Meldungen für
    denselben Dienst werden abgelehnt. → (text, [(ma_id, ok, dienst-text)]) für die Benachrichtigung der Mitarbeiter."""
    m = conn.execute(select(dienst_meldung).where(dienst_meldung.c.id == mid, dienst_meldung.c.status == "offen")).mappings().first()
    if not m:
        raise Fehler("Meldung nicht gefunden oder schon entschieden")
    ma = conn.execute(select(mitarbeiter).where(mitarbeiter.c.id == m["ma_id"])).mappings().first()
    wann = f"{m['name']} am {m['datum']:%d.%m.%Y} ({m['start']:%H:%M}–{m['ende']:%H:%M})"
    jetzt = now_utc()
    if not bestaetigen:
        conn.execute(update(dienst_meldung).where(dienst_meldung.c.id == mid).values(status="abgelehnt", am=jetzt, von=von))
        return "abgelehnt", [(m["ma_id"], False, wann)]
    daten = dienstplan.laden(max_alter=0)
    if not ma or not ma["dienstplan_id"] or ma["dienstplan_id"] not in vertretung.kandidaten(
            daten, None, m["datum"], m["code"], m["start"], m["ende"]):
        raise Fehler("Der Tag ist inzwischen belegt oder passt nicht mehr (Ruhezeit, Abwesenheit) – bitte ablehnen")
    if any(ma["dienstplan_id"] in d.get("nicht", ()) for d in lesen(max_alter=0) if (d["datum"], d["code"]) == (m["datum"], m["code"])):
        raise Fehler("Der Dienst würde den erlaubten Arbeitszeit-Schnitt überschreiten – bitte ablehnen")
    status = dienstplan.abwesenheit_eintragen(ma["dienstplan_id"], m["code"], m["datum"], m["datum"], absenz=False)
    if not status.startswith("Dienstplan: eingetragen") and "übergeben" not in status:
        raise Fehler(status)
    conn.execute(update(dienst_meldung).where(dienst_meldung.c.id == mid).values(status="bestaetigt", am=jetzt, von=von))
    info = [(m["ma_id"], True, wann)]
    for a in conn.execute(select(dienst_meldung).where(
            dienst_meldung.c.datum == m["datum"], dienst_meldung.c.code == m["code"], dienst_meldung.c.status == "offen")).mappings():
        conn.execute(update(dienst_meldung).where(dienst_meldung.c.id == a["id"]).values(status="abgelehnt", am=jetzt, von=von))
        info.append((a["ma_id"], False, wann))
    _cache["zeit"] = 0.0
    return status, info


def mail_text(ok, wann):
    if ok:
        return (f"Dienst bestätigt: {wann}", f"Hallo,\n\ndie Leitung hat deine Übernahme bestätigt: {wann}.\nDer Dienst steht jetzt in deinem Plan.")
    return (f"Dienst nicht übernommen: {wann}", f"Hallo,\n\ndie Übernahme von {wann} hat leider nicht geklappt "
                                                 "(die Leitung hat anders geplant oder der Dienst ist vergeben). Danke für deine Bereitschaft!")


def mails_fuer(conn, info):
    """[(an, betreff, text)] für die Ergebnisse aus entscheiden()."""
    out = []
    for ma_id, ok, wann in info:
        k = conn.execute(select(konto.c.email).where(konto.c.ma_id == ma_id, konto.c.aktiv.is_not(False))).first()
        if k and (k[0] or "").strip():
            b, t = mail_text(ok, wann)
            out.append((k[0].strip(), f"{config.FIRMA}-Portal: {b}", t + f"\n\n{config.BASE_URL}/"))
    return out
