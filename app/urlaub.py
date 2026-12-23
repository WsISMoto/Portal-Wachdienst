# -*- coding: utf-8 -*-
"""Urlaubskonto je Mitarbeiter und Jahr.

Regeln (Vorgabe der Firma, Dezember 2026):
- Anspruch = `mitarbeiter.urlaub_tage_jahr` (+ Korrekturen des Jahres), gezählt in Arbeitstagen der eigenen Woche:
  `tage_woche` 5 = Mo–Fr, 6 = Mo–Sa; gesetzliche Feiertage (BUNDESLAND) zählen nicht. Ohne Angabe zählen wie bisher
  die Schichten laut Dienstplan (beim Antrag gespeichert).
- Genommen = genehmigte Urlaubsanträge (auch künftige – „Rest“ ist, was noch beantragt werden kann), dazu Einträge der
  Leitung: Auszahlung und „außerhalb des Portals genommen“.
- Resturlaub wird ins nächste Jahr übertragen und verfällt am 31.03.; Urlaub bis dahin verbraucht zuerst den Übertrag.
  Die Leitung kann den Stichtag je Mitarbeiter und Jahr verschieben („verlaengerung“, Datum = neuer Stichtag, z. B. 30.06.).
  Ab 01.10. bekommt der Mitarbeiter den Hinweis, den Rest bis zum Jahresende zu nehmen.
- Ein Minus (Vorgriff) wird vom nächsten Jahr abgezogen.
- Das Portal rechnet ab `URLAUB_AB_JAHR` (.env, Standard 2027). Den Rest aus dem Jahr davor trägt die Leitung als
  „Übertrag aus dem Vorjahr“ ein; danach überträgt das Portal selbst. Hinweise/Mails erst ab diesem Jahr.
"""
import datetime as dt

from sqlalchemy import select

from . import config
from .db import antrag, urlaub_eintrag
from .feiertage import feiertage

ARTEN = {"auszahlung": "Resturlaub ausgezahlt", "genommen": "Genommen (außerhalb des Portals)",
         "uebertrag": "Übertrag aus dem Vorjahr (verfällt 31.03.)", "verlaengerung": "Übertrag verfällt erst später (Datum = neuer Stichtag)", "korrektur": "Korrektur Anspruch (+/−)"}
# entstehen automatisch, wenn die Leitung den Jahresanspruch bei „Bearbeiten“ ändert (gilt ab dem Jahr des Datums, Vorjahre bleiben)
ARTEN_AUTO = {"anspruch": "Jahresanspruch geändert"}
VERBRAUCH = ("auszahlung", "genommen")      # zählen wie genommener Urlaub
HINWEIS_AB_MONAT = 10                       # ab 01.10. Hinweis „bis Jahresende nehmen“
VERFALL = (3, 31)                           # Übertrag verfällt am 31.03. des Folgejahres


def _runde(x):
    return round(x + 0, 2)


def arbeitstag(d, tage_woche):
    """Zählt der Tag als Urlaubstag? (5-Tage-Woche Mo–Fr, 6-Tage-Woche Mo–Sa, keine Feiertage)"""
    return d.weekday() < int(tage_woche) and d not in feiertage(d.year, config.BUNDESLAND)


def tage_je_jahr(tage_woche, von, bis):
    """{Jahr: Urlaubstage} im Zeitraum nach der Arbeitswoche."""
    out, d = {}, von
    while d <= bis:
        if arbeitstag(d, tage_woche):
            out[d.year] = out.get(d.year, 0) + 1
        d += dt.timedelta(days=1)
    return out


def _plus_monate(d, n):
    m = d.month - 1 + n
    j, m = d.year + m // 12, m % 12 + 1
    while True:
        try:
            return dt.date(j, m, d.day)
        except ValueError:          # 31. in kürzerem Monat → 1. des Folgemonats (Monat ist dann voll)
            return dt.date(j + (m == 12), m % 12 + 1, 1)


def _volle_monate(a, b):
    """Volle Beschäftigungsmonate von a bis b (beide einschließlich), z. B. 15.03.–31.12. = 9, 01.08.–31.12. = 5."""
    n = 0
    while _plus_monate(a, n + 1) - dt.timedelta(days=1) <= b:
        n += 1
    return n


def voll_anspruch(ma, jahr, verlauf=()):
    """Volle Jahrestage für ein Jahr: letzter Eintrag „anspruch“ mit Datum im oder vor dem Jahr, sonst der aktuelle Wert."""
    gueltig = [t for d, t in sorted(verlauf, key=lambda e: e[0]) if d.year <= jahr]   # gleiches Datum: der zuletzt eingetragene gilt
    return float(gueltig[-1] if gueltig else ma.get("urlaub_tage_jahr") or 0)


def anspruch_jahr(ma, jahr, verlauf=()):
    """Jahresanspruch, anteilig nach § 5 BUrlG: Eintritt nach dem 01.07. bzw. Austritt bis 30.06. = 1/12 je vollem
    Monat; Bruchteile ab einem halben Tag werden aufgerundet. (Abweichende Regeln: Korrektur eintragen.)"""
    voll = voll_anspruch(ma, jahr, verlauf)
    ein, aus = ma.get("eintritt"), ma.get("austritt")
    a, b = dt.date(jahr, 1, 1), dt.date(jahr, 12, 31)
    if (ein and ein.year > jahr) or (aus and aus.year < jahr):
        return 0.0
    teil = False
    if ein and ein.year == jahr and ein > dt.date(jahr, 7, 1):
        a, teil = ein, True
    if aus and aus.year == jahr and aus <= dt.date(jahr, 6, 30):
        b, teil = aus, True
    if not teil:
        return voll
    x = voll * _volle_monate(a, b) / 12
    return float(int(x) + 1) if x - int(x) >= 0.5 else round(x, 2)


def _verteilen(von, bis, tage, tage_woche=None):
    """[(datum, tage)]: verteilt die Tage eines Zeitraums gleichmäßig (möglichst ganze Tage), damit Stichtage wie der
    31.03. und der Jahreswechsel nur ihren Teil zählen. Ohne Arbeitswoche zählt jeder Kalendertag gleich."""
    alle = [von + dt.timedelta(days=i) for i in range((max(bis or von, von) - von).days + 1)]
    if tage_woche in (5, 6):
        alle = [d for d in alle if arbeitstag(d, tage_woche)] or alle
    out, bisher = [], 0.0
    for i, d in enumerate(alle, 1):
        soll = tage if i == len(alle) else float(round(tage * i / len(alle)))
        if soll != bisher:
            out.append((d, soll - bisher))
            bisher = soll
    return out


def _verbrauch(conn, ma):
    """[(datum, tage)] aller verbrauchten Urlaubstage (genehmigte Anträge + Einträge), sortiert."""
    ev = []
    for a in conn.execute(select(antrag.c.von, antrag.c.bis, antrag.c.tage).where(
            antrag.c.ma_id == ma["id"], antrag.c.art == "urlaub", antrag.c.status == "genehmigt")).mappings():
        if ma.get("tage_woche") in (5, 6):
            d = a["von"]
            while d <= a["bis"]:
                if arbeitstag(d, ma["tage_woche"]):
                    ev.append((d, 1.0))
                d += dt.timedelta(days=1)
        elif a["tage"]:
            ev += _verteilen(a["von"], a["bis"], float(a["tage"]))
    korrektur, uebertrag, fristen, verlauf = {}, {}, {}, []
    for e in eintraege(conn, ma["id"]):
        j = e["datum"].year
        if e["art"] in VERBRAUCH:
            ev += _verteilen(e["datum"], e["bis"], float(e["tage"]), ma.get("tage_woche"))
        elif e["art"] == "korrektur":
            korrektur[j] = korrektur.get(j, 0) + float(e["tage"])
        elif e["art"] == "uebertrag":
            uebertrag[j] = uebertrag.get(j, 0) + float(e["tage"])
        elif e["art"] == "anspruch":
            verlauf.append((e["datum"], float(e["tage"])))
        elif e["art"] == "verlaengerung":
            fristen[j] = max(fristen.get(j, e["datum"]), e["datum"])   # spätester Stichtag gilt
    return sorted(ev), korrektur, uebertrag, fristen, verlauf


def eintraege(conn, ma_id, mit_storno=False):
    q = select(urlaub_eintrag).where(urlaub_eintrag.c.ma_id == ma_id)
    if not mit_storno:
        q = q.where(urlaub_eintrag.c.storniert.is_not(True))
    return [dict(r) for r in conn.execute(q.order_by(urlaub_eintrag.c.datum, urlaub_eintrag.c.id)).mappings()]


def beantragt(conn, ma, jahr):
    """Offene Urlaubsanträge (noch nicht entschieden) im Jahr."""
    n = 0.0
    for a in conn.execute(select(antrag.c.von, antrag.c.bis, antrag.c.tage).where(
            antrag.c.ma_id == ma["id"], antrag.c.art == "urlaub", antrag.c.status == "offen")).mappings():
        if ma.get("tage_woche") in (5, 6):
            n += tage_je_jahr(ma["tage_woche"], a["von"], a["bis"]).get(jahr, 0)
        else:
            n += sum(t for d, t in _verteilen(a["von"], a["bis"], float(a["tage"] or 0)) if d.year == jahr)
    return n


def konto(conn, ma, jahr=None, heute=None):
    """Urlaubskonto für ein Jahr. heute bestimmt, ob der Übertrag noch gilt.

    {jahr, anspruch, korrektur, uebertrag, uebertrag_genommen, uebertrag_offen (noch nutzbar bis 31.03.),
     verfallen, genommen, rest (noch zu beantragen), beantragt, verfall_datum, hinweis}"""
    heute = heute or dt.date.today()
    jahr = jahr or heute.year
    ma = dict(ma)
    ev, korrektur, manuell, fristen, verlauf = _verbrauch(conn, ma)
    ein = ma.get("eintritt")
    start = min(jahr, max(config.URLAUB_AB_JAHR, ein.year if ein else 0))
    uebertrag, minus, erg = 0.0, 0.0, None
    for j in range(start, jahr + 1):
        anspruch = anspruch_jahr(ma, j, verlauf) + korrektur.get(j, 0)
        frist = max(dt.date(j, *VERFALL), fristen.get(j, dt.date.min))
        uebertrag += manuell.get(j, 0)
        ue, ue_gen, gen, rest = uebertrag, 0.0, 0.0, anspruch + minus
        for d, t in ev:
            if d.year != j:
                continue
            gen += t
            if d <= frist and ue > 0:
                x = min(ue, t)
                ue, t, ue_gen = ue - x, t - x, ue_gen + x
            rest -= t
        abgelaufen = heute > frist or j < heute.year
        erg = {"jahr": j, "anspruch": _runde(anspruch), "anspruch_voll": voll_anspruch(ma, j, verlauf), "korrektur": _runde(korrektur.get(j, 0)),
               "uebertrag": _runde(uebertrag), "uebertrag_genommen": _runde(ue_gen),
               "uebertrag_offen": 0.0 if abgelaufen else _runde(ue), "verfallen": _runde(ue) if abgelaufen else 0.0,
               "genommen": _runde(gen), "verfall_datum": frist.isoformat(), "vorgriff": _runde(minus)}
        erg["rest"] = _runde(rest + erg["uebertrag_offen"])
        erg["rest_jahr"] = _runde(rest)
        uebertrag, minus = (rest, 0.0) if rest > 0 else (0.0, rest)
    erg["beantragt"] = _runde(beantragt(conn, ma, jahr))
    erg["hinweis"] = hinweis(erg, heute) if jahr >= config.URLAUB_AB_JAHR else None
    return erg


def _tage(x):
    x = _runde(x)
    s = (str(int(x)) if x == int(x) else str(x).replace(".", ","))
    return s + (" Tag" if x == 1 else " Tage")


def hinweis(k, heute):
    """Hinweis für den Mitarbeiter (oder None): Übertrag verfällt / Rest bis Jahresende nehmen."""
    if k["jahr"] != heute.year:
        return None
    if k["uebertrag_offen"] > 0:
        return (f"{_tage(k['uebertrag_offen'])} Resturlaub aus {k['jahr'] - 1} verfallen am "
                f"{dt.date.fromisoformat(k['verfall_datum']):%d.%m.%Y}, wenn sie bis dahin nicht genommen werden.")
    if heute.month >= HINWEIS_AB_MONAT and k["rest_jahr"] > 0:
        return (f"Du hast noch {_tage(k['rest_jahr'])} Urlaub für {k['jahr']}. Bitte beantrage ihn so, dass du ihn bis "
                f"31.12.{k['jahr']} nimmst. Resturlaub verfällt spätestens am 31.03.{k['jahr'] + 1}.")
    return None
