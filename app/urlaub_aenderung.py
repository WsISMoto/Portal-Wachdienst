# -*- coding: utf-8 -*-
"""Änderung an genehmigtem Urlaub nur mit Zustimmung des Mitarbeiters.

Dienstplan Wachdienst sperrt genehmigten Urlaub. Will die Planung ihn ändern, legt das Programm eine Anfrage in die Nextcloud
(<Zeiterfassung>/Antraege/aenderung/<id>.json). Die Wartung liest sie ein, der Mitarbeiter bekommt eine Mail und antwortet im
Portal mit Ja/Nein. Die Antworten stehen in <Zeiterfassung>/Antraege/zustimmung.json (nur Dienstplan-ID, Zeitraum, Antwort);
das Programm gibt bei „ja“ die Tage frei.
"""
import datetime as dt
import json
import logging

from sqlalchemy import insert, select, update

from . import config, mail, nextcloud
from .db import mitarbeiter, now_utc, urlaub_aenderung

L = logging.getLogger("portal.urlaub_aenderung")
ORDNER = "Antraege/aenderung"
MAX_TAGE = 62
BEHALTEN_TAGE = 30   # beantwortete Anfragen bleiben so lange in zustimmung.json


def _ordner():
    return f"{config.NC_ORDNER_ZEITERFASSUNG.strip('/')}/{ORDNER}"


def _datum(s):
    try:
        return dt.date.fromisoformat(str(s))
    except ValueError:
        return None


def einlesen(conn):
    """Anfragen aus der Nextcloud übernehmen. → (Mails [(an, betreff, text)], erledigte Dateien).
    Die Dateien löscht der Aufrufer nach dem Commit; doppelt gelesene Anfragen erkennt die id."""
    if not (nextcloud.aktiv() and config.NC_ORDNER_ZEITERFASSUNG):
        return [], []
    mails, erledigt = [], []
    for o in nextcloud.ordner_liste(_ordner()):
        if o.get("ordner") or not o["name"].endswith(".json"):
            continue
        pfad = f"{_ordner()}/{o['name']}"
        try:
            st, inhalt, _ = nextcloud.datei_lesen(pfad)
            if st != 200:
                continue
            d = json.loads(inhalt)
            aid, von, bis = str(d.get("id") or "")[:40], _datum(d.get("von")), _datum(d.get("bis"))
            ma = conn.execute(select(mitarbeiter).where(mitarbeiter.c.dienstplan_id == str(d.get("dienstplan_id") or ""),
                                                        mitarbeiter.c.aktiv.is_not(False))).mappings().first()
            if not (aid and von and bis and ma) or bis < von or (bis - von).days > MAX_TAGE:
                L.warning("Urlaub-Änderung %s: ungültig, verworfen", o["name"])
            elif not conn.execute(select(urlaub_aenderung.c.id).where(urlaub_aenderung.c.anfrage == aid)).first():
                conn.execute(insert(urlaub_aenderung).values(
                    anfrage=aid, ma_id=ma["id"], von=von, bis=bis, grund=str(d.get("grund") or "")[:300],
                    status="offen", erstellt=now_utc()))
                mails += _mail(conn, ma, von, bis, str(d.get("grund") or ""))
            erledigt.append(pfad)
        except (ValueError, TypeError) as e:
            L.warning("Urlaub-Änderung %s: %s", o["name"], e)
            erledigt.append(pfad)
    return mails, erledigt


def _mail(conn, ma, von, bis, grund):
    from .db import konto
    k = conn.execute(select(konto.c.email).where(konto.c.ma_id == ma["id"], konto.c.aktiv.is_not(False))).first()
    an = (k[0] if k else "") or ""
    if not an.strip():
        return []
    zeit = f"{von:%d.%m.%Y}" if von == bis else f"{von:%d.%m.%Y} – {bis:%d.%m.%Y}"
    return [(an.strip(), f"{config.FIRMA}-Portal: Dein genehmigter Urlaub soll geändert werden",
             f"Hallo,\n\ndie Planung möchte deinen genehmigten Urlaub ({zeit}) im Dienstplan ändern."
             + (f"\nGrund: {grund}" if grund else "")
             + f"\n\nBitte antworte im Portal mit „Einverstanden“ oder „Nein“: {config.BASE_URL}/\n\n"
               "Ohne deine Zustimmung bleibt der Urlaub unverändert.")]


def offen_fuer(conn, ma_id):
    return conn.execute(select(urlaub_aenderung).where(urlaub_aenderung.c.ma_id == ma_id, urlaub_aenderung.c.status == "offen")
                        .order_by(urlaub_aenderung.c.von)).mappings().all()


def antworten(conn, ma_id, aid, antwort):
    """True, wenn die offene Anfrage dem Mitarbeiter gehört und beantwortet wurde."""
    r = conn.execute(update(urlaub_aenderung).where(
        urlaub_aenderung.c.id == aid, urlaub_aenderung.c.ma_id == ma_id, urlaub_aenderung.c.status == "offen")
        .values(status=antwort, am=now_utc()))
    return r.rowcount == 1


def zustimmung_daten(conn, jetzt=None):
    """Datei für Dienstplan Wachdienst: offene und zuletzt beantwortete Anfragen ohne Namen."""
    jetzt = jetzt or now_utc()
    grenze = jetzt - dt.timedelta(days=BEHALTEN_TAGE)
    rows = conn.execute(select(urlaub_aenderung, mitarbeiter.c.dienstplan_id).join(
        mitarbeiter, mitarbeiter.c.id == urlaub_aenderung.c.ma_id).where(
        mitarbeiter.c.dienstplan_id.is_not(None), mitarbeiter.c.dienstplan_id != "")).mappings().all()
    liste = [{"id": r["anfrage"], "dienstplan_id": r["dienstplan_id"], "von": r["von"].isoformat(), "bis": r["bis"].isoformat(),
              "antwort": r["status"]} for r in rows
             if r["status"] == "offen" or (r["am"] and r["am"].replace(tzinfo=r["am"].tzinfo or dt.timezone.utc) >= grenze)]
    liste.sort(key=lambda a: (a["von"], a["dienstplan_id"], a["id"]))
    return {"format": 1, "erstellt": now_utc().strftime("%Y-%m-%dT%H:%M:%SZ"), "anfragen": liste}
