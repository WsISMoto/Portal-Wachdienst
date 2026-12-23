# -*- coding: utf-8 -*-
"""Anbindung an den Dienstplan Wachdienst (daten.json im Nextcloud-Ordner „Dienstplan-Wachdienst“).

Lesen: Schichten je Mitarbeiter und Tag (Vorlage + monatliche Abweichungen).
Schreiben: genehmigte Abwesenheiten – so, dass sie sich mit einem geöffneten Programm verträgt:
  * Sperre frei → kurz sperren (host „Portal“, damit ein startender PC wartet), absences + plans ändern, entsperren
  * PC hält die Sperre → je Tag aenderungen/<id>.json ablegen; der PC übernimmt sie, wenn der Tag noch „alt“ enthält
"""
import datetime as dt
import json
import logging
import threading
import time
import uuid

from . import config, nextcloud

log = logging.getLogger("portal.dienstplan")
LOCK_NAME, DATA_NAME, AENDER_DIR = "sperre.json", "daten.json", "aenderungen"
PORTAL = "Portal"   # Kennung in sperre.json und aenderungen/ – Dienstplan Wachdienst erkennt das Portal daran

_cache = {"daten": None, "etag": None, "zeit": 0.0, "fehler": 0.0}   # fehler: letzter vergeblicher Versuch
PAUSE_NACH_FEHLER = 60   # s ohne neuen Versuch, solange noch kein Plan geladen ist (sonst max_alter)
_lock = threading.Lock()


def _pfad(name):
    return f"{config.NC_ORDNER_DIENSTPLAN.strip('/')}/{name}"


def laden(max_alter=300):
    """daten.json (zwischengespeichert, höchstens max_alter Sekunden alt). None, wenn nicht erreichbar."""
    if not nextcloud.aktiv():
        return _cache["daten"]

    def reicht():
        jetzt, da = time.time(), _cache["daten"] is not None
        return (da and jetzt - _cache["zeit"] < max_alter
                or jetzt - _cache["fehler"] < (max_alter if da else min(max_alter, PAUSE_NACH_FEHLER)))
    if reicht():   # ohne Sperre: wartet nicht, während ein anderer Aufruf auf die Nextcloud wartet
        return _cache["daten"]
    with _lock:
        if reicht():
            return _cache["daten"]
        try:
            st, body, etag = nextcloud.datei_lesen(_pfad(DATA_NAME), _cache["etag"])
            if st == 200:
                _cache.update(daten=json.loads(body.decode("utf-8")), etag=etag)
            elif st != 304:
                raise OSError(f"HTTP {st}")
            _cache.update(zeit=time.time(), fehler=0.0)
        except Exception as e:   # nach einem Fehler Pause, sonst wartet jede Anfrage erneut bis zu 20 s
            _cache["fehler"] = time.time()
            log.warning("Dienstplan nicht lesbar: %s", e)
        return _cache["daten"]


def setze_testdaten(daten):
    """Für Tests und den Probebetrieb ohne Nextcloud."""
    _cache.update(daten=daten, etag=None, zeit=time.time(), fehler=0.0)


def _zeiten(daten, monat_key):
    ov = (daten.get("month_shifts") or {}).get(monat_key, {})
    out = {}
    for s in daten.get("shifts", []):
        t = dict(s)
        t.update({k: v for k, v in ov.get(s["code"], {}).items() if k in ("start", "end", "name")})
        out[s["code"]] = t
    return out


def _hhmm(s):
    try:
        h, m = (int(x) for x in str(s).split(":"))
        return dt.time(h, m)
    except (ValueError, TypeError):
        return None


def veroeffentlicht(daten, key):
    """Darf der Monat den Mitarbeitern gezeigt werden? Vergangene und laufende Monate immer; künftige erst, wenn die
    Planung sie veröffentlicht hat (Planung oder Versand am PC → daten.json „published“)."""
    heute = dt.date.today()
    return key <= f"{heute.year}-{heute.month:02d}" or key in (daten.get("published") or {})


def teile(eintrag_text):
    """Kürzel eines Tageseintrags: "" → [], „W1“ → [W1], „W1+L2“ → [W1, L2] (Reihenfolge = zeitliche Folge;
    wie Planlogik.Teile in Dienstplan Wachdienst)."""
    return [t.strip() for t in str(eintrag_text or "").split("+") if t.strip()]


def eintraege(daten, emp_id, tag, nur_veroeffentlicht=True):
    """Alle Dienste eines Tages einzeln (Liste wie eintrag(), leer = nichts geplant)."""
    if not daten or not emp_id:
        return []
    roh = (daten.get("plans") or {}).get(f"{tag.year}-{tag.month:02d}", {}).get(emp_id, {}).get(str(tag.day), "")
    out = [eintrag(daten, emp_id, tag, nur_veroeffentlicht, code=c) for c in teile(roh)]
    return [e for e in out if e]


def eintrag(daten, emp_id, tag, nur_veroeffentlicht=True, code=None):
    """Plan-Eintrag eines Tages: {code, name, start(datetime lokal)|None, ende|None, std}.
    Einzelzeiten (day_times: nur dieser Mitarbeiter an diesem Tag) haben Vorrang vor den Zeiten der Dienstart.
    code: statt des Plans diese Dienstart (z. B. die Schicht, die vor der Krankmeldung dort stand)."""
    if not daten or not emp_id:
        return None
    key = f"{tag.year}-{tag.month:02d}"
    if nur_veroeffentlicht and not veroeffentlicht(daten, key):
        return None
    # ohne code: der erste Dienst des Tages (alle: eintraege)
    code = code or next(iter(teile((daten.get("plans") or {}).get(key, {}).get(emp_id, {}).get(str(tag.day)))), "")
    if not code:
        return None
    s = dict(_zeiten(daten, key).get(code, {"code": code, "name": code}))
    o = (daten.get("day_times") or {}).get(key, {}).get(emp_id, {}).get(str(tag.day))
    if o and o.get("code") == code and o.get("start") and o.get("end"):
        s.update(start=o["start"], end=o["end"])
    a, b = _hhmm(s.get("start")), _hhmm(s.get("end"))
    start = ende = None
    if a and b:
        start = dt.datetime.combine(tag, a)
        ende = dt.datetime.combine(tag + dt.timedelta(days=1 if b <= a else 0), b)
    try:
        std = float(str(s.get("std") or "0").replace(",", "."))
    except ValueError:
        std = 0.0
    return {"code": code, "name": s.get("name") or code, "start": start, "ende": ende, "std": std}


def soll_minuten(e):
    """Soll einer geplanten Schicht: ganze Dauer brutto (das Portal erfasst keine Pausen, siehe export.py);
    ohne Uhrzeit (Urlaub) der Stundenansatz."""
    if not e:
        return 0
    if e["start"]:
        return int((e["ende"] - e["start"]).total_seconds() // 60)
    return int(e["std"] * 60)


def mitarbeiter(daten):
    return [{"id": e["id"], "name": e["name"]} for e in (daten or {}).get("employees", [])]


def naechste_schicht(daten, emp_id, ab):
    """Nächste geplante Schicht mit Uhrzeit, die nach ab (lokal, naiv) beginnt – sucht 31 Tage."""
    for i in range(32):
        for e in eintraege(daten, emp_id, ab.date() + dt.timedelta(days=i)):
            if e["start"] and e["start"] > ab:
                return e
    return None


def geplante_tage(daten, emp_id, von, bis):
    """Tage im Zeitraum mit einer Schicht mit Uhrzeit (für „Betroffene Schichten“)."""
    n, d = 0, von
    while d <= bis:
        n += any(e["start"] for e in eintraege(daten, emp_id, d))
        d += dt.timedelta(days=1)
    return n


# ----------------------------------------------------------------- Abwesenheit übertragen
def _utc_now():
    return dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _get_json(name):
    st, body, _ = nextcloud.datei_lesen(_pfad(name))
    return st, (json.loads(body.decode("utf-8")) if st == 200 else None)


def _put_json(name, obj):
    nextcloud.datei_hochladen(_pfad(name), json.dumps(obj, ensure_ascii=False, indent=1).encode("utf-8"),
                              "application/json")


def abwesenheit_eintragen(emp_id, code, von, bis, absenz=True):
    """Rückgabe: kurzer Status-Text für die Leitung."""
    if not nextcloud.aktiv():
        return "Dienstplan: Nextcloud nicht eingerichtet"
    if not code or not emp_id:
        return "Dienstplan: nicht übertragen (kein Kürzel oder keine Zuordnung)"
    sperre = {"editor": PORTAL, "host": PORTAL, "since": _utc_now(), "beat": _utc_now()}
    if nextcloud.datei_schreiben_wenn_neu(_pfad(LOCK_NAME), json.dumps(sperre).encode()):
        try:
            st, daten = _get_json(DATA_NAME)
            if daten is None:
                return f"Dienstplan: daten.json nicht lesbar (HTTP {st})"
            if absenz:   # absenz=False: nur den Plan-Eintrag setzen (z. B. übernommener offener Dienst)
                neu = {"emp": emp_id, "code": code, "von": von.isoformat(), "bis": bis.isoformat()}
                liste = daten.setdefault("absences", [])
                if not any(all(a.get(k) == v for k, v in neu.items()) for a in liste):   # erneuter Versuch: nicht doppelt
                    liste.append({"id": uuid.uuid4().hex[:8], **neu})
            d = von
            while d <= bis:
                daten.setdefault("plans", {}).setdefault(f"{d.year}-{d.month:02d}", {}) \
                    .setdefault(emp_id, {})[str(d.day)] = code
                d += dt.timedelta(days=1)
            _put_json(DATA_NAME, daten)
            setze_testdaten(daten)
            return "Dienstplan: eingetragen"
        finally:
            st, info = _get_json(LOCK_NAME)
            if info and info.get("host") == PORTAL:
                nextcloud.datei_loeschen(_pfad(LOCK_NAME))
    # Ein PC bearbeitet gerade den Plan → Änderungen je Tag ablegen
    daten = laden(0)
    if not daten:   # ohne Plan wäre „alt“ geraten, und der PC würde die Änderung verwerfen
        return "Dienstplan: daten.json nicht lesbar"
    d, n = von, 0
    # der PC trägt damit auch den Zeitraum unter „Abwesenheiten“ ein (einmal je id)
    antrag = {"absenz": {"id": uuid.uuid4().hex[:8], "von": von.isoformat(), "bis": bis.isoformat()}} if absenz else {}
    while d <= bis:
        key = f"{d.year}-{d.month:02d}"
        alt = (daten.get("plans") or {}).get(key, {}).get(emp_id, {}).get(str(d.day), "")
        if alt != code:
            cid = uuid.uuid4().hex[:12]
            nextcloud.datei_hochladen(_pfad(f"{AENDER_DIR}/{cid}.json"), json.dumps({
                "id": cid, "zeit": _utc_now(), "von": PORTAL, "monat": key, "emp": emp_id,
                "emp_name": "", "tag": str(d.day), "alt": alt, "neu": code, **antrag}, ensure_ascii=False).encode("utf-8"),
                "application/json")
            n += 1
        d += dt.timedelta(days=1)
    return f"Dienstplan: {n} Tag(e) an das geöffnete Programm „Dienstplan Wachdienst“ übergeben"
