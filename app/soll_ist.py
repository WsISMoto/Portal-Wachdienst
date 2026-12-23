# -*- coding: utf-8 -*-
"""Soll/Ist für Dienstplan Wachdienst – Austausch nur über die Nextcloud, keine Portal-API.

Das Portal schreibt in der Wartung (alle 5 min, nur bei Änderungen):
  <NC_ORDNER_ZEITERFASSUNG>/Soll-Ist/<JJJJ-MM>.json  – Vormonat und laufender Monat (Format siehe monat_daten)
  <NC_ORDNER_ZEITERFASSUNG>/Antraege/offen.json       – noch nicht entschiedene Urlaubsanträge (nur Dienstplan-ID, Zeitraum; keine Namen)
  <NC_ORDNER_ZEITERFASSUNG>/Antraege/zustimmung.json  – Antworten der Mitarbeiter auf Änderungen an genehmigtem Urlaub
  <NC_ORDNER_DIENSTPLAN>/portal.json                  – nur relative Pfade (Soll-Ist, Anträge, Eingangsordner), keine
                                                        Zeiten; der Plan-Ordner ist auch für Handys/Betrachter lesbar.
Dienstplan Wachdienst löst die Pfade relativ zu seinem eigenen Plan-Ordner auf und legt Unterlagen in die Eingangsordner
(<Unterlagen-Eingang>/<Personalnummer>/<Art>/Datei, siehe unterlagen.eingang_einlesen).
"""
import datetime as dt
import hashlib
import json
import logging
import posixpath

from sqlalchemy import select

from . import arbeitszeit, config, logik, nextcloud, urlaub_aenderung
from .db import antrag, konto, mitarbeiter, now_utc
from .logik import TZ

L = logging.getLogger("portal.soll_ist")
ORDNER = "Soll-Ist"
ANTRAEGE_ORDNER = "Antraege"
FORMAT = 1
_zuletzt = {}   # Pfad → Prüfsumme des zuletzt geschriebenen Inhalts (ohne „erstellt“)


def _lokal(t):
    return t.astimezone(TZ).strftime("%Y-%m-%dT%H:%M") if t else None


def _schicht(s):
    w = s.get("werte") or {}
    return {"start": _lokal(s["start"]), "ende": _lokal(s["ende"]) if not s.get("fehler") else None,
            "arbeit": w.get("arbeit", 0), "pause": w.get("pause", 0), "bereitschaft": w.get("bereitschaft", 0),
            "hinweise": list(s.get("hinweise", []))}


def monat_daten(conn, jahr, monat):
    """{format, monat, abgeschlossen, erstellt, mitarbeiter: [{dienstplan_id, personalnr, name, email (Portal-Konto), soll, soll_quelle, ist,
    saldo, nacht, nacht_0_4, sonntag, feiertag, pause, bereitschaft (davon, in ist enthalten), hinweise, schichten: [{start, ende, arbeit, pause, hinweise}]}]}
    Minuten als ganze Zahlen, Zeiten lokal (Europe/Berlin) als „JJJJ-MM-TTTHH:MM“."""
    rows, abgeschlossen = logik.monatsbericht(conn, jahr, monat)
    mas = {m["id"]: m for m in conn.execute(select(mitarbeiter)).mappings().all()}
    mails = {k["ma_id"]: (k["email"] or "").strip() for k in conn.execute(
        select(konto.c.ma_id, konto.c.email).where(konto.c.ma_id.is_not(None), konto.c.aktiv.is_not(False))).mappings()}   # Dienstplan Wachdienst gleicht damit seine Adressen ab
    aus = []
    for r in rows:
        ma = mas.get(r["ma_id"]) or {}
        liste = logik.schichten_monat(conn, r["ma_id"], jahr, monat)
        aus.append({"dienstplan_id": ma.get("dienstplan_id") or "", "personalnr": ma.get("personalnr") or "",
                    "name": r["name"], "email": mails.get(r["ma_id"], ""), "soll": r["soll"], "soll_quelle": r["soll_quelle"], "ist": r["ist"],
                    "saldo": r["saldo"], "nacht": r["nacht"], "nacht_0_4": r["nacht_0_4"], "sonntag": r["sonntag"],
                    "feiertag": r["feiertag"], "pause": r["pause"], "bereitschaft": r.get("bereitschaft", 0),
                    "hinweise": list(r.get("hinweise") or []),
                    "schichten": [_schicht(s) for s in liste]})
    return {"format": FORMAT, "monat": f"{jahr}-{monat:02d}", "abgeschlossen": bool(abgeschlossen),
            "erstellt": now_utc().strftime("%Y-%m-%dT%H:%M:%SZ"), "mitarbeiter": aus}


def _schreiben(pfad, obj, typ="application/json"):
    """Nur hochladen, wenn sich der Inhalt (ohne Zeitstempel) seit dem letzten Mal geändert hat."""
    pruef = hashlib.sha256(json.dumps({k: v for k, v in obj.items() if k != "erstellt"}, sort_keys=True,
                                      ensure_ascii=False, default=str).encode()).hexdigest()
    if _zuletzt.get(pfad) == pruef:
        return False
    nextcloud.datei_hochladen(pfad, json.dumps(obj, ensure_ascii=False, indent=1, default=str).encode("utf-8"), typ)
    _zuletzt[pfad] = pruef
    return True


def zeiger():
    """portal.json für den Plan-Ordner: Pfade relativ zum Plan-Ordner (leer = aus)."""
    plan = config.NC_ORDNER_DIENSTPLAN.strip("/")

    def rel(p):
        p = (p or "").strip("/")
        return posixpath.relpath(p, plan) if p and plan else ""
    zeit = config.NC_ORDNER_ZEITERFASSUNG.strip("/")
    return {"format": FORMAT, "soll_ist": rel(f"{zeit}/{ORDNER}" if zeit else ""),
            "antraege": rel(f"{zeit}/{ANTRAEGE_ORDNER}" if zeit else ""),
            "unterlagen_eingang": rel(config.NC_ORDNER_UNTERLAGEN_EINGANG)}


def ablegen(conn, heute=None):
    """Vormonat und laufenden Monat schreiben (aus der Wartung). → Anzahl geschriebener Dateien."""
    if not (nextcloud.aktiv() and config.NC_ORDNER_ZEITERFASSUNG and config.NC_ORDNER_DIENSTPLAN):
        return 0
    h = heute or dt.datetime.now(TZ).date()
    vor = (h.replace(day=1) - dt.timedelta(days=1))
    n = int(_schreiben(f"{config.NC_ORDNER_DIENSTPLAN.strip('/')}/portal.json", zeiger()))
    ziel = f"{config.NC_ORDNER_ZEITERFASSUNG.strip('/')}/{ORDNER}"
    for j, m in ((vor.year, vor.month), (h.year, h.month)):
        n += int(_schreiben(f"{ziel}/{j}-{m:02d}.json", monat_daten(conn, j, m)))
    try:   # Offene Urlaubsanträge (Dienstplan Wachdienst zeigt sie im Plan als „U?“)
        n += int(_schreiben(f"{config.NC_ORDNER_ZEITERFASSUNG.strip('/')}/{ANTRAEGE_ORDNER}/offen.json", antraege_daten(conn)))
    except Exception as e:
        L.warning("Anträge ablegen: %s", e)
    try:   # Antworten auf Urlaub-Änderungen (Dienstplan Wachdienst gibt bei „ja“ die Tage frei)
        n += int(_schreiben(f"{config.NC_ORDNER_ZEITERFASSUNG.strip('/')}/{ANTRAEGE_ORDNER}/zustimmung.json",
                            urlaub_aenderung.zustimmung_daten(conn)))
    except Exception as e:
        L.warning("Zustimmungen ablegen: %s", e)
    try:   # Antworten auf Dienste über dem Arbeitszeit-Schnitt
        n += int(_schreiben(f"{config.NC_ORDNER_ZEITERFASSUNG.strip('/')}/{ANTRAEGE_ORDNER}/arbeitszeit-zustimmung.json",
                            arbeitszeit.zustimmung_daten(conn, h)))
    except Exception as e:
        L.warning("Arbeitszeit-Zustimmungen ablegen: %s", e)
    return n


def antraege_daten(conn):
    """Datei für Dienstplan Wachdienst: {format, erstellt, antraege: [{dienstplan_id, art, von, bis}]} – nur offene Urlaubsanträge
    von Mitarbeitern mit Dienstplan-Zuordnung. Ohne Namen: der Ordner ist für alle Dienstplan-Nutzer lesbar."""
    rows = conn.execute(select(antrag.c.von, antrag.c.bis, mitarbeiter.c.dienstplan_id).join(
        mitarbeiter, mitarbeiter.c.id == antrag.c.ma_id).where(
        antrag.c.status == "offen", antrag.c.art == "urlaub", mitarbeiter.c.dienstplan_id.is_not(None),
        mitarbeiter.c.dienstplan_id != "")).mappings().all()
    liste = sorted(({"dienstplan_id": r["dienstplan_id"], "art": "urlaub", "von": r["von"].isoformat(), "bis": r["bis"].isoformat()}
                    for r in rows), key=lambda a: (a["von"], a["dienstplan_id"], a["bis"]))
    return {"format": FORMAT, "erstellt": now_utc().strftime("%Y-%m-%dT%H:%M:%SZ"), "antraege": liste}
