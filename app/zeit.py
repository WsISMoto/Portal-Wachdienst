# -*- coding: utf-8 -*-
"""Zeitberechnung ohne Datenbank: Buchungen → Schichten → Stunden je Kategorie und ArbZG-Hinweise.

Grundsatz: Eine Schicht ist alles von „Kommen“ bis „Gehen“, auch über Mitternacht. Die Arbeitsminuten werden aber
minutengenau dem Kalendertag (Ortszeit) zugeordnet, an dem sie anfallen – so stimmen Monatsgrenzen, Sonntage und
Feiertage. Zuschläge in Prozent rechnet die App nicht aus, sie weist die Stunden je Kategorie aus (das Lohnprogramm rechnet).
"""
import datetime as dt
from zoneinfo import ZoneInfo

from . import config
from .feiertage import feiertage

TZ = ZoneInfo(config.TZ)
MIN = dt.timedelta(minutes=1)


def _minute(t):
    return t.replace(second=0, microsecond=0)


OFFEN_HOECHSTENS = dt.timedelta(hours=24)     # wie logik.MAX_SCHICHT_STUNDEN: länger offen = Ausstempeln vergessen
BEREIT = ("bereit_start", "bereit_ende")     # Bereitschaft – zählt als Arbeitszeit, wird aber getrennt ausgewiesen


def schichten(buchungen):
    """buchungen: [{id, zeit(UTC, aware), art, quelle, ...}] eines Mitarbeiters, nicht storniert.
    Rückgabe: [{start, ende|None, pausen:[[a,b|None]], bereit:[[a,b|None]], buchungen:[...], hinweise:[...]}].

    Bereitschaft ist bezahlte Arbeitszeit: „Bereitschaft“ außerhalb einer Schicht beginnt eine Schicht (Bereitschaft
    vor dem Dienst); Kommen setzt sie als normalen Dienst fort, „Bereitschaft Ende“ ohne Kommen beendet sie. Während
    einer Schicht läuft Bereitschaft bis „Bereitschaft Ende“, Kommen oder Gehen. s["nur_bereitschaft"]: kein Kommen."""
    out, cur = [], None

    def bereit_zu(t):
        if cur and cur["bereit"] and cur["bereit"][-1][1] is None:
            cur["bereit"][-1][1] = t

    for b in sorted(buchungen, key=lambda x: (x["zeit"], x["id"])):
        t, art = _minute(b["zeit"]), b["art"]
        if art == "bereit_start":
            if cur is None:
                cur = {"start": t, "ende": None, "pausen": [], "bereit": [[t, None]], "buchungen": [b], "hinweise": [],
                       "nur_bereitschaft": True}
            else:
                cur["buchungen"].append(b)
                if not (cur["bereit"] and cur["bereit"][-1][1] is None):
                    cur["bereit"].append([t, None])
            continue
        if art == "bereit_ende":
            if cur is not None:
                cur["buchungen"].append(b)
                bereit_zu(t)
                if cur.get("nur_bereitschaft"):   # Bereitschaft ohne Einsatz ist vorbei
                    cur["ende"] = t
                    out.append(cur)
                    cur = None
            continue
        if art == "kommen":
            if cur is not None and cur.get("nur_bereitschaft"):   # Einsatz aus der Bereitschaft: Schicht geht weiter
                bereit_zu(t)
                cur["nur_bereitschaft"] = False
                cur["buchungen"].append(b)
                continue
            if cur is not None:
                cur["hinweise"].append("Kommen ohne vorheriges Gehen")
                bereit_zu(t)
                cur["ende"] = None
                cur["ohne_gehen"] = True
                out.append(cur)
            cur = {"start": t, "ende": None, "pausen": [], "bereit": [], "buchungen": [b], "hinweise": []}
            continue
        if cur is None:
            out.append({"start": t, "ende": t, "pausen": [], "bereit": [], "buchungen": [b],
                        "hinweise": [f"{_ART.get(art, art)} ohne Kommen"], "fehler": True})
            continue
        cur["buchungen"].append(b)
        offen = cur["pausen"] and cur["pausen"][-1][1] is None
        if art == "pause_start":
            if offen:
                cur["hinweise"].append("Pause doppelt begonnen")
            else:
                cur["pausen"].append([t, None])
        elif art == "pause_ende":
            if offen:
                cur["pausen"][-1][1] = t
            else:
                cur["hinweise"].append("Pausenende ohne Pausenbeginn")
        elif art == "gehen":
            if offen:
                cur["pausen"][-1][1] = t
            bereit_zu(t)
            cur["ende"] = t
            out.append(cur)
            cur = None
    if cur is not None:
        out.append(cur)
    return out


_ART = {"kommen": "Kommen", "gehen": "Gehen", "pause_start": "Pause", "pause_ende": "Pausenende",
        "bereit_start": "Bereitschaft", "bereit_ende": "Bereitschaft Ende"}


def ist_nacht(h):
    a, b = config.NACHT_VON, config.NACHT_BIS
    return (h >= a or h < b) if a > b else (a <= h < b)


def ist_feiertag(lokal):
    d = lokal.date()
    if d in feiertage(d.year, config.BUNDESLAND):
        return True
    return (d.month, d.day) in ((12, 24), (12, 31)) and lokal.hour >= config.HEILIGABEND_SILVESTER_AB


def ohne_zuschlag(s, ende):
    """[(von, bis)] automatisch gestempelte Unterweisung: zählt als Arbeitszeit, aber ohne Nacht/Sonntag/Feiertag.
    Endet mit der nächsten Buchung (Gehen, Bereitschaft …); ab da gelten wieder die normalen Regeln."""
    bu = s.get("buchungen", [])
    return [(_minute(b["zeit"]), _minute(n["zeit"]) if n else ende) for b, n in zip(bu, [*bu[1:], None])
            if b["art"] == "kommen" and b.get("quelle") == "unterweisung"]


def leer():
    return {"anwesend": 0, "pause": 0, "arbeit": 0, "nacht": 0, "nacht_0_4": 0, "sonntag": 0, "feiertag": 0,
            "bereitschaft": 0}


def auswerten(s, jetzt=None):
    """Minuten einer Schicht gesamt und je Kalendertag. Die laufende Schicht/Pause zählt bis jetzt; eine vergessene
    (danach neu eingestempelt oder seit über 24 h offen) zählt 0, bis das Gehen nachgetragen ist."""
    jetzt = _minute(jetzt or dt.datetime.now(dt.timezone.utc))
    ende = s["ende"] or max(jetzt, s["start"])
    if not s["ende"] and (s.get("ohne_gehen") or ende - s["start"] > OFFEN_HOECHSTENS):
        ende = s["start"]
    pausen = [(a, b or ende) for a, b in s["pausen"]]
    bereit = [(a, b or ende) for a, b in s.get("bereit", [])]
    ohne = ohne_zuschlag(s, ende)
    ges, tage = leer(), {}
    t = s["start"]
    while t < ende:
        lokal = t.astimezone(TZ)
        tag = tage.setdefault(lokal.date(), leer())
        for z in (ges, tag):
            z["anwesend"] += 1
        if any(a <= t < b for a, b in pausen):
            for z in (ges, tag):
                z["pause"] += 1
        else:
            nacht, frueh = ist_nacht(lokal.hour), lokal.hour < 4
            so, ft = lokal.weekday() == 6, ist_feiertag(lokal)
            if any(a <= t < b for a, b in ohne):
                nacht = frueh = so = ft = False
            br = any(a <= t < b for a, b in bereit)
            for z in (ges, tag):
                z["arbeit"] += 1
                z["bereitschaft"] += br
                z["nacht"] += nacht
                z["nacht_0_4"] += frueh
                z["sonntag"] += so
                z["feiertag"] += ft
        t += MIN
    return ges, tage


def pruefen(liste, jetzt=None):
    """ArbZG-Prüfung für zeitlich sortierte Schichten. Ergänzt s['werte'], s['tage'], s['hinweise']."""
    vorher = None
    for s in liste:
        ges, tage = auswerten(s, jetzt)
        s["werte"], s["tage"] = ges, tage
        if s.get("fehler"):
            continue
        # Pausen erfasst das Portal nicht (Abzug im Lohn-Export) – daher keine Pausenprüfung. Alte Pausenbuchungen
        # werden weiter abgezogen.
        if ges["arbeit"] > config.MAX_ARBEIT_MIN:
            s["hinweise"].append(f"Mehr als {config.MAX_ARBEIT_MIN // 60} Stunden gearbeitet")
        if vorher and vorher.get("ende") and not vorher.get("fehler"):
            ruhe = (s["start"] - vorher["ende"]).total_seconds() / 3600
            if ruhe < config.RUHEZEIT_STUNDEN:
                h, m = divmod(int(ruhe * 60), 60)
                s["hinweise"].append(f"Ruhezeit unter {config.RUHEZEIT_STUNDEN} h ({h}:{m:02d} h)")
        vorher = s
    return liste


def monat_summe(liste, jahr, monat):
    """Summiert die Tageswerte aller Schichten, die in den Monat fallen."""
    ges = leer()
    for s in liste:
        for d, w in s.get("tage", {}).items():
            if d.year == jahr and d.month == monat:
                for k in ges:
                    ges[k] += w[k]
    return ges


def hm(minuten, vorzeichen=False):
    """Minuten als „7:30“ bzw. „+3:30“/„−5:15“."""
    m = int(minuten)
    s = "−" if m < 0 else ("+" if vorzeichen else "")
    h, r = divmod(abs(m), 60)
    return f"{s}{h}:{r:02d}"
