# -*- coding: utf-8 -*-
"""Urlaub/Krank bei Stundenlohn – 1:1 wie Dienstplan Wachdienst (Planlogik.Tagessatz/TagesStunden/LohnStunden, ab 2.0.5).

Quelle ist der Plan (daten.json), nicht die Stempelzeiten:
- Mitarbeiterfeld `stundenlohn` = "5" (Mo–Fr) oder "6" (Mo–Sa), sonst kein Stundenlohn.
- Urlaub/Krank = Dienstart ohne Uhrzeit, deren Bezeichnung „urlaub“ oder „krank“ enthält.
- Ein solcher Tag zählt nur an Arbeitstagen der 5-/6-Tage-Woche ohne gesetzlichen Feiertag (BUNDESLAND), sonst 0.
- Wert je Tag = Tagessatz des Monats = Plan-Stunden der 3 Vormonate ÷ 78, kaufmännisch auf 2 Stellen gerundet.
  Plan-Stunden zählen Urlaub/Krank wieder nach dieser Regel (mit dem Tagessatz ihres Monats), Zuschläge nicht.
Änderungen nur gemeinsam mit Dienstplan Wachdienst (StundenlohnTests.cs).
"""
import datetime as dt
from decimal import ROUND_HALF_UP, Decimal

from . import config
from .dienstplan import teile
from .feiertage import feiertage

TEILER = 78   # 13 Wochen × 6 Tage – gilt laut Leitung auch bei der 5-Tage-Woche


def woche(emp):
    return {"5": 5, "6": 6}.get(str((emp or {}).get("stundenlohn") or "").strip())


def _hhmm(s):
    try:
        h, m = (int(x) for x in str(s or "").split(":"))
        return h * 60 + m
    except ValueError:
        return None


def _dienst(daten, y, m, eid, tag, code):
    """Dienstart am Tag: Monatsabweichung (month_shifts) und Einzelzeit (day_times) eingerechnet, sonst None."""
    key = f"{y}-{m:02d}"
    s = next((dict(x) for x in daten.get("shifts") or [] if x.get("code") == code), None)
    if s is None:
        return None
    s.update({k: v for k, v in ((daten.get("month_shifts") or {}).get(key, {}).get(code) or {}).items()
              if k in ("start", "end", "name")})
    o = (daten.get("day_times") or {}).get(key, {}).get(eid, {}).get(str(tag))
    if o and o.get("code") == code and o.get("start") and o.get("end"):
        s.update(start=o["start"], end=o["end"])
    return s


def stunden(s):
    """Dauer einer Dienstart in Stunden; ohne Uhrzeit der Stundenansatz „std“ (wie Regeln.Stunden)."""
    a, b = _hhmm(s.get("start")), _hhmm(s.get("end"))
    if a is None or b is None:
        try:
            return max(0.0, float(str(s.get("std") or "0").strip().replace(",", ".") or 0))
        except ValueError:
            return 0.0
    h = (b - a) / 60
    return h + 24 if h <= 0 else h


def urlaub_oder_krank(s):
    n = str(s.get("name") or "").lower()
    return not s.get("start") and ("urlaub" in n or "krank" in n)


def tages_stunden(daten, emp, datum, code, cache=None):
    if len(teile(code)) > 1:   # „W1+L2“: jeder Dienst zählt einzeln
        cache = {} if cache is None else cache
        return sum(tages_stunden(daten, emp, datum, c, cache) for c in teile(code))
    s = _dienst(daten, datum.year, datum.month, emp["id"], datum.day, code) if code else None
    if s is None:
        return 0.0
    w = woche(emp)
    if w is None or not urlaub_oder_krank(s):
        return stunden(s)
    if datum.weekday() >= w or datum in feiertage(datum.year, config.BUNDESLAND):
        return 0.0
    return tagessatz(daten, emp, datum.year, datum.month, cache)


def tagessatz(daten, emp, y, m, cache=None):
    cache = {} if cache is None else cache
    summe = 0.0
    for i in range(1, 4):
        vy, vm = (y, m - i) if m > i else (y - 1, m - i + 12)
        summe += lohn_stunden(daten, emp, vy, vm, cache)
    return float(Decimal(repr(summe / TEILER)).quantize(Decimal("0.01"), ROUND_HALF_UP))


def lohn_stunden(daten, emp, y, m, cache=None):
    """Plan-Stunden des Monats mit der Stundenlohn-Regel für Urlaub/Krank."""
    cache = {} if cache is None else cache
    if (y, m) in cache:
        return cache[(y, m)]
    cache[(y, m)] = 0.0   # gegen Endlosschleifen bei kaputten Daten
    tage = (daten.get("plans") or {}).get(f"{y}-{m:02d}", {}).get(emp["id"], {})
    summe = 0.0
    for k, code in tage.items():
        try:
            summe += tages_stunden(daten, emp, dt.date(y, m, int(k)), code, cache)
        except ValueError:
            continue
    cache[(y, m)] = summe
    return summe


def urlaub_krank_tage(daten, emp_id, y, m):
    """{Datum: Stunden} der Urlaubs-/Krankheitstage mit Tagessatz > 0 (nur bei Stundenlohn, sonst {})."""
    emp = next((e for e in (daten or {}).get("employees") or [] if e.get("id") == emp_id), None)
    if not emp_id or woche(emp) is None:
        return {}
    cache, out = {}, {}
    for k, code in ((daten.get("plans") or {}).get(f"{y}-{m:02d}", {}).get(emp_id, {})).items():
        try:
            d = dt.date(y, m, int(k))
        except ValueError:
            continue
        for c in teile(code):
            s = _dienst(daten, y, m, emp_id, d.day, c)
            if s is not None and urlaub_oder_krank(s):
                h = tages_stunden(daten, emp, d, c, cache)
                if h > 0:
                    out[d] = out.get(d, 0) + h
    return out


def urlaub_krank_stunden(daten, emp_id, y, m):
    """Summe für den Monat (nur bei Stundenlohn, sonst None). Steht im Lohn-Export in einer eigenen Spalte."""
    emp = next((e for e in (daten or {}).get("employees") or [] if e.get("id") == emp_id), None)
    if not emp_id or woche(emp) is None:
        return None
    return round(sum(urlaub_krank_tage(daten, emp_id, y, m).values()), 2)


def minuten(h):
    return int(Decimal(repr(h * 60)).quantize(Decimal("1"), ROUND_HALF_UP))


def hmin(h):
    """7,25 → „7:15“."""
    mi = minuten(h)
    return f"{mi // 60}:{abs(mi % 60):02d}"
