# -*- coding: utf-8 -*-
"""Gesetzliche Feiertage nach Bundesland."""
import datetime as dt
from functools import lru_cache


def ostersonntag(jahr):
    a, b, c = jahr % 19, jahr // 100, jahr % 100
    d, e = b // 4, b % 4
    f = (b + 8) // 25
    g = (b - f + 1) // 3
    h = (19 * a + b - d - g + 15) % 30
    i, k = c // 4, c % 4
    l = (32 + 2 * e + 2 * i - h - k) % 7
    m = (a + 11 * h + 22 * l) // 451
    monat = (h + l - 7 * m + 114) // 31
    tag = (h + l - 7 * m + 114) % 31 + 1
    return dt.date(jahr, monat, tag)


def _buss_und_bettag(jahr):
    d = dt.date(jahr, 11, 22)
    while d.weekday() != 2:
        d -= dt.timedelta(days=1)
    return d


@lru_cache(maxsize=64)
def feiertage(jahr, land=""):
    """{Datum: Name} für das Jahr. land = Kürzel (leer = nur bundesweite Feiertage; SH, HH, NI, HB, NW, HE, RP, BW, BY, SL, BE, BB, MV, SN, ST, TH)."""
    o = ostersonntag(jahr)
    t = lambda n: o + dt.timedelta(days=n)
    out = {
        dt.date(jahr, 1, 1): "Neujahr", t(-2): "Karfreitag", t(1): "Ostermontag", dt.date(jahr, 5, 1): "Tag der Arbeit",
        t(39): "Christi Himmelfahrt", t(50): "Pfingstmontag", dt.date(jahr, 10, 3): "Tag der Deutschen Einheit",
        dt.date(jahr, 12, 25): "1. Weihnachtstag", dt.date(jahr, 12, 26): "2. Weihnachtstag",
    }
    land = (land or "").upper()
    if land in ("SH", "HH", "NI", "HB", "BB", "MV", "SN", "ST", "TH"):
        out[dt.date(jahr, 10, 31)] = "Reformationstag"
    if land in ("BW", "BY", "ST"):
        out[dt.date(jahr, 1, 6)] = "Heilige Drei Könige"
    if land in ("BW", "BY", "HE", "NW", "RP", "SL"):
        out[t(60)] = "Fronleichnam"
    if land in ("BW", "BY", "NW", "RP", "SL"):
        out[dt.date(jahr, 11, 1)] = "Allerheiligen"
    if land == "SL":
        out[dt.date(jahr, 8, 15)] = "Mariä Himmelfahrt"
    if land == "SN":
        out[_buss_und_bettag(jahr)] = "Buß- und Bettag"
    if land in ("BE", "MV"):
        out[dt.date(jahr, 3, 8)] = "Frauentag"
    if land == "TH":
        out[dt.date(jahr, 9, 20)] = "Weltkindertag"
    return out
