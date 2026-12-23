# -*- coding: utf-8 -*-
"""Dienst über dem Arbeitszeit-Schnitt (ArbZG/Tarif) nur mit Zustimmung des Mitarbeiters.

Gerechnet und gesperrt wird in Dienstplan Wachdienst. Möchte die Planung einen gesperrten Dienst trotzdem eintragen, legt das Programm eine
Anfrage in die Nextcloud (<Zeiterfassung>/Antraege/arbeitszeit/<id>.json). Der Mitarbeiter bekommt eine Mail und antwortet im
Portal mit Ja/Nein; die Antworten stehen in <Zeiterfassung>/Antraege/arbeitszeit-zustimmung.json. Eigene Datei: eine Antwort hier
darf nie genehmigten Urlaub freigeben (zustimmung.json, urlaub_aenderung.py).
"""
import datetime as dt
import json
import logging

from sqlalchemy import insert, select, update

from . import config, nextcloud
from .db import arbeitszeit_anfrage as tab, konto, mitarbeiter, now_utc

L = logging.getLogger("portal.arbeitszeit")
ORDNER = "Antraege/arbeitszeit"
BEHALTEN_TAGE = 366   # nach dem Dienst: so lange kann er im 12-Monats-Schnitt noch zählen


def _ordner():
    return f"{config.NC_ORDNER_ZEITERFASSUNG.strip('/')}/{ORDNER}"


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
        st, inhalt, _ = nextcloud.datei_lesen(pfad)
        if st != 200:
            continue
        try:
            d = json.loads(inhalt)
            aid, code, text = str(d["id"])[:40], str(d["code"])[:40], str(d.get("text") or "")[:300]
            datum, eid = dt.date.fromisoformat(d["datum"]), str(d["dienstplan_id"])
        except (ValueError, TypeError, KeyError) as e:
            L.warning("Arbeitszeit-Anfrage %s: %s", o["name"], e)
            erledigt.append(pfad)
            continue
        ma = conn.execute(select(mitarbeiter).where(mitarbeiter.c.dienstplan_id == eid,
                                                    mitarbeiter.c.aktiv.is_not(False))).mappings().first() if eid else None
        if not (aid and code and ma):
            L.warning("Arbeitszeit-Anfrage %s: ungültig, verworfen", o["name"])
        elif not conn.execute(select(tab.c.id).where(tab.c.anfrage == aid)).first():
            conn.execute(insert(tab).values(anfrage=aid, ma_id=ma["id"], datum=datum, code=code, text=text,
                                            status="offen", erstellt=now_utc()))
            mails += _mail(conn, ma, datum, code, text)
        erledigt.append(pfad)
    return mails, erledigt


def _mail(conn, ma, datum, code, text):
    k = conn.execute(select(konto.c.email).where(konto.c.ma_id == ma["id"], konto.c.aktiv.is_not(False))).first()
    an = ((k[0] if k else "") or "").strip()
    if not an:
        return []
    return [(an, f"{config.FIRMA}-Portal: Zustimmung zu einem Dienst am {datum:%d.%m.%Y}",
             f"Hallo,\n\ndie Planung möchte dich am {datum:%d.%m.%Y} für {code} einteilen. Damit liegt deine Arbeitszeit über dem "
             f"erlaubten Schnitt von 8 Stunden je Werktag.\n{text}\n\n"
             f"Bitte antworte im Portal mit „Einverstanden“ oder „Nein“: {config.BASE_URL}/\n\n"
             "Deine Zustimmung ist freiwillig. Ohne sie wirst du für diesen Dienst nicht eingeteilt.")]


def offen_fuer(conn, ma_id, heute):
    return conn.execute(select(tab).where(tab.c.ma_id == ma_id, tab.c.status == "offen", tab.c.datum >= heute)
                        .order_by(tab.c.datum)).mappings().all()


def antworten(conn, ma_id, aid, antwort):
    """True, wenn die offene Anfrage dem Mitarbeiter gehört und beantwortet wurde."""
    r = conn.execute(update(tab).where(tab.c.id == aid, tab.c.ma_id == ma_id, tab.c.status == "offen")
                     .values(status=antwort, am=now_utc()))
    return r.rowcount == 1


def zustimmung_daten(conn, heute):
    """Datei für Dienstplan Wachdienst: Anfragen mit Stand (offen | ja | nein), ohne Namen."""
    rows = conn.execute(select(tab, mitarbeiter.c.dienstplan_id).join(mitarbeiter, mitarbeiter.c.id == tab.c.ma_id).where(
        mitarbeiter.c.dienstplan_id.is_not(None), mitarbeiter.c.dienstplan_id != "",
        tab.c.datum >= heute - dt.timedelta(days=BEHALTEN_TAGE)).order_by(tab.c.datum, tab.c.id)).mappings().all()
    return {"format": 1, "erstellt": now_utc().strftime("%Y-%m-%dT%H:%M:%SZ"),
            "anfragen": [{"id": r["anfrage"], "dienstplan_id": r["dienstplan_id"], "datum": r["datum"].isoformat(),
                          "code": r["code"], "antwort": r["status"]} for r in rows]}
