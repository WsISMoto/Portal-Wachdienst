# -*- coding: utf-8 -*-
"""Portal Wachdienst – Webserver (Starlette). Start: uvicorn app.main:app --port 8085"""
import asyncio
import contextlib
import datetime as dt
import io
import logging
import os
import re
from zoneinfo import ZoneInfo

import httpx
from sqlalchemy import delete, func, insert, or_, select, update
from starlette.applications import Starlette
from starlette.middleware import Middleware
from starlette.middleware.sessions import SessionMiddleware
from starlette.requests import Request
from starlette.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse, Response
from starlette.routing import Mount, Route
from starlette.staticfiles import StaticFiles

from . import (ablage, arbeitszeit, brett, config, dienstplan, export, konten, logik, mail, nextcloud, plan_veroeffentlichen,
               offene_dienste, soll_ist, unterlagen, urlaub, urlaub_aenderung, unterweisung,
               vertretung, zeit)
from .db import (antrag, as_utc, buchung, dokument, dokument_abruf, einmal, engine, erledigt, konto, log, mail_offen,
                 mail_vormerken, mitarbeiter, mitteilung_anhang, monatsabschluss, nachtrag, now_utc, protokoll, urlaub_eintrag, vertretung_antwort)
from .logik import ARTEN, Fehler, art_text
from .schutz import Schutz

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
L = logging.getLogger("portal")
TZ = ZoneInfo(config.TZ)
MAX_ANHAENGE = 20   # Dateien je Info
STATIC = os.path.join(os.path.dirname(__file__), "static")


# ----------------------------------------------------------------- Hilfen
def fehler(text, code=400):
    return JSONResponse({"fehler": text}, status_code=code)


def iso(t):
    return as_utc(t).astimezone(TZ).isoformat(timespec="minutes") if t else None


def hhmm(t):
    return as_utc(t).astimezone(TZ).strftime("%H:%M") if t else ""


def benutzer(request):
    """Angemeldeter Zugang – wird bei jeder Anfrage geprüft (deaktiviert/zurückgesetzt = sofort abgemeldet)."""
    s = request.session.get("user")
    if not s or "konto" not in s:
        return None
    with engine().connect() as c:
        k = c.execute(select(konto).where(konto.c.id == s["konto"])).mappings().first()
        ma = c.execute(select(mitarbeiter.c.austritt, mitarbeiter.c.zugriff_bis).where(
            mitarbeiter.c.id == k["ma_id"])).mappings().first() if k and k["ma_id"] else None
    if not k or not k["aktiv"] or not k["pw_hash"] or (k["version"] or 1) != s.get("v") or \
            unterlagen.ist_gesperrt(ma):
        request.session.clear()
        return None
    return {"id": k["benutzer"], "name": k["name"], "rolle": k["rolle"], "leitung": k["rolle"] == "leitung",
            "konto": k["id"], "ma_id": k["ma_id"], "ehemalig": unterlagen.ist_ehemalig(ma),
            "zugriff_bis": ma["zugriff_bis"] if ma else None}


def nur_aktive(u):
    if u.get("ehemalig"):
        raise Fehler("Du bist ausgeschieden – im Portal siehst du nur noch deine Unterlagen")


def sitzung_starten(request, k):
    request.session.clear()
    request.session["user"] = {"konto": k["id"], "v": k["version"] or 1}


def braucht_login(leitung=False):
    def deko(fn):
        async def inner(request):
            u = benutzer(request)
            if not u:
                return fehler("Bitte anmelden", 401)
            if leitung and not u.get("leitung"):
                return fehler("Nur für die Leitung", 403)
            try:
                return await fn(request, u)
            except (Fehler, konten.KontoFehler, unterlagen.UnterlagenFehler, ablage.AblageFehler) as e:
                return fehler(str(e))
        return inner
    return deko


def eigener_ma(conn, u):
    ma = conn.execute(select(mitarbeiter).where(mitarbeiter.c.id == u["ma_id"])).mappings().first() \
        if u.get("ma_id") else None
    nur_aktive(u)
    if not ma or not ma["aktiv"]:
        raise Fehler("Dein Zugang ist noch keinem Mitarbeiter zugeordnet – bitte bei der Leitung melden")
    return ma


def ma_emails(conn, ma_id):
    """E-Mail-Adressen der Zugänge eines Mitarbeiters (für Benachrichtigungen)."""
    return [r[0] for r in conn.execute(select(konto.c.email).where(
        konto.c.ma_id == ma_id, konto.c.aktiv.is_not(False), konto.c.email.is_not(None)))]


def leitung_emails(conn):
    """E-Mail-Adressen aller aktiven Leitungs-Zugänge (bekommen jeden Antrag und jede Krankmeldung)."""
    return [r[0] for r in conn.execute(select(konto.c.email).where(
        konto.c.rolle == "leitung", konto.c.aktiv.is_not(False), konto.c.email.is_not(None), konto.c.email != ""))]


def client_ip(request):
    return request.client.host if request.client else ""


def disposition(art, name):
    """Content-Disposition mit ASCII-Ersatzname und UTF-8-Namen (Umlaute)."""
    import urllib.parse
    ascii_name = "".join(c if 32 <= ord(c) < 127 and c not in '"\\' else "_" for c in name or "datei")
    return f"{art}; filename=\"{ascii_name}\"; filename*=UTF-8''{urllib.parse.quote(name or 'datei')}"


def ma_laden(conn, ma_id):
    ma = conn.execute(select(mitarbeiter).where(mitarbeiter.c.id == int(ma_id))).mappings().first()
    if not ma:
        raise Fehler("Mitarbeiter nicht gefunden")
    return ma


def monat_param(request):
    m = request.query_params.get("monat")
    h = dt.datetime.now(TZ)
    try:
        j, mo = (int(x) for x in m.split("-")) if m else (h.year, h.month)
        assert 1 <= mo <= 12
        return j, mo
    except (ValueError, AssertionError):
        raise Fehler("Monat bitte als JJJJ-MM")


def datum(text):
    try:
        return dt.date.fromisoformat(str(text))
    except ValueError:
        raise Fehler("Ungültiges Datum")


def leitung_benutzer():
    """Nextcloud-Benutzer der Leitungsgruppe (für Benachrichtigungen)."""
    try:
        return [u["id"] for u in nextcloud.gruppen_mitglieder(config.NC_GROUP_LEITUNG)] if nextcloud.aktiv() and config.NC_GROUP_LEITUNG else []
    except Exception:
        return []


async def im_hintergrund(fn, *args):
    try:
        return await asyncio.to_thread(fn, *args)
    except Exception as e:
        L.warning("Hintergrund %s: %s", getattr(fn, "__name__", fn), e)


# ----------------------------------------------------------------- Seiten
async def datenschutz(request):
    """Datenschutzerklärung – öffentlich; Firmendaten und Fristen aus der .env."""
    import html
    with open(os.path.join(STATIC, "datenschutz.html"), encoding="utf-8") as f:
        text = f.read()
    d = dict(config.DATENSCHUTZ)
    werte = {k: html.escape(v) for k, v in d.items() if v}
    if d["BETRIEBSVEREINBARUNG"]:
        werte["BETRIEBSVEREINBARUNG"] = " und " + html.escape(d["BETRIEBSVEREINBARUNG"])
    else:
        werte["BETRIEBSVEREINBARUNG"] = ""
    werte.update(STANDORT_TAGE=str(config.STANDORT_LOESCHEN_NACH_TAGEN), ZUGRIFF_MONATE=str(config.ZUGRIFF_MONATE),
                 AUFBEWAHRUNG_JAHRE=str(config.AUFBEWAHRUNG_JAHRE),
                 SICHERUNG_TAGE=html.escape(os.environ.get("SICHERUNG_TAGE", "30")))

    def ersetzen(m):
        k = m.group(1)
        return werte[k] if k in werte else f"<mark>[bitte in der .env eintragen: {k}]</mark>"
    return HTMLResponse(re.sub(r"\{\{([A-Z_]+)\}\}", ersetzen, text), headers={"Cache-Control": "no-cache"})


def seite(name):
    async def h(request):
        return FileResponse(os.path.join(STATIC, name), headers={"Cache-Control": "no-cache"})
    return h


async def handy_seite(request):
    u = benutzer(request)
    if not u:
        return RedirectResponse("/auth/login")
    if u["leitung"] and not u["ma_id"]:   # Leitung ohne eigene Zeiterfassung
        return RedirectResponse("/leitung")
    return FileResponse(os.path.join(STATIC, "handy.html"), headers={"Cache-Control": "no-cache"})


async def leitung_seite(request):
    u = benutzer(request)
    if not u:
        return RedirectResponse("/auth/login?ziel=/leitung")
    if not u.get("leitung"):
        return HTMLResponse("<p>Nur für die Leitung. <a href='/'>Zurück</a></p>", 403)
    return FileResponse(os.path.join(STATIC, "leitung.html"), headers={"Cache-Control": "no-cache"})


async def sw(request):  # Service Worker muss im Wurzelverzeichnis liegen
    return FileResponse(os.path.join(STATIC, "sw.js"), media_type="application/javascript",
                        headers={"Cache-Control": "no-cache"})


async def gesund(request):
    with engine().connect() as c:
        c.execute(select(1))
    return JSONResponse({"ok": True, "version": config.APP_VERSION})


# ----------------------------------------------------------------- Anmeldung
def _ziel(text):
    return text if text and text.startswith("/") and not text.startswith("//") else "/"


async def login(request):
    if benutzer(request):
        return RedirectResponse(_ziel(request.query_params.get("ziel")), 303)
    return FileResponse(os.path.join(STATIC, "anmelden.html"), headers={"Cache-Control": "no-cache"})


async def anmelden_api(request):
    d = await request.json()
    fe = None
    with engine().begin() as conn:   # Fehlversuche müssen gespeichert werden → Fehler hier drinnen abfangen
        try:
            k = konten.anmelden(conn, d.get("benutzer"), d.get("passwort"), d.get("code"))
            ma = conn.execute(select(mitarbeiter).where(mitarbeiter.c.id == k["ma_id"])).mappings().first() \
                if k["ma_id"] else None
            if unterlagen.ist_gesperrt(ma):
                raise konten.KontoFehler(f"Dein Zugang ist am {ma['zugriff_bis']:%d.%m.%Y} abgelaufen. "
                                         f"Für Unterlagen wende dich bitte an die Leitung.")
        except konten.KontoFehler as e:
            fe = e
    if fe:
        L.info("Anmeldung fehlgeschlagen für %r von %s", str(d.get("benutzer"))[:80], client_ip(request))
        return fehler(str(fe), 401 if "falsch" in str(fe) else 403 if "abgelaufen" in str(fe) else 429)
    sitzung_starten(request, k)
    return JSONResponse({"ok": True, "ziel": _ziel(d.get("ziel"))})


async def einladung_seite(request):
    return FileResponse(os.path.join(STATIC, "einladung.html"), headers={"Cache-Control": "no-store",
                                                                          "Referrer-Policy": "no-referrer"})


async def einladung_api(request):
    token = request.path_params["token"]
    if request.method == "GET":
        with engine().connect() as conn:
            k = konten.per_token(conn, token)
        if not k:
            return fehler("Der Link ist abgelaufen oder ungültig – bitte bei der Leitung einen neuen anfordern", 404)
        uri = konten.totp_uri(k["totp"], k["benutzer"])
        return JSONResponse({"name": k["name"], "benutzer": k["benutzer"], "neu": not k["letzte_anmeldung"],
                             "geheim": " ".join(k["totp"][i:i + 4] for i in range(0, len(k["totp"]), 4)),
                             "uri": uri, "qr": konten.qr_svg(uri), "min": konten.MIN_PASSWORT},
                            headers={"Cache-Control": "no-store"})
    d = await request.json()
    if d.get("passwort") != d.get("passwort2"):
        return fehler("Die beiden Passwörter sind nicht gleich")
    try:
        with engine().begin() as conn:
            k = konten.einrichten(conn, token, d.get("passwort") or "", d.get("code"))
    except konten.KontoFehler as e:
        return fehler(str(e))
    sitzung_starten(request, k)
    return JSONResponse({"ok": True, "ziel": "/leitung" if k["rolle"] == "leitung" and not k["ma_id"] else "/"})


async def dev_login(request):
    """Nur zum Ausprobieren (DEV_LOGIN=1): Anmeldung ohne Passwort, Zugang wird bei Bedarf angelegt."""
    if not config.DEV_LOGIN:
        return fehler("aus", 404)
    if request.method == "GET":
        return FileResponse(os.path.join(STATIC, "dev_login.html"))
    f = await request.form()
    uid = (f.get("user") or "").strip().lower()
    if not uid:
        return RedirectResponse("/auth/dev", 303)
    rolle = f.get("rolle") or ("leitung" if f.get("leitung") else "mitarbeiter")
    with engine().begin() as conn:
        k = conn.execute(select(konto).where(konto.c.benutzer == uid)).mappings().first()
        if not k:
            name = f.get("name") or uid.title()
            ma_id = None
            if rolle != "leitung":
                ma_id = conn.execute(insert(mitarbeiter).values(name=name, aktiv=True, soll_min_monat=0,
                                                                urlaub_tage_jahr=0, saldo_start_min=0)
                                     ).inserted_primary_key[0]
            kid = conn.execute(insert(konto).values(benutzer=uid, name=name, rolle=rolle, ma_id=ma_id, aktiv=True,
                                                    pw_hash="dev", totp=konten.totp_neu(), version=1,
                                                    erstellt=now_utc())).inserted_primary_key[0]
            k = conn.execute(select(konto).where(konto.c.id == kid)).mappings().first()
    sitzung_starten(request, k)
    return RedirectResponse("/leitung" if k["rolle"] == "leitung" else "/", 303)


async def logout(request):
    request.session.clear()
    return RedirectResponse("/abgemeldet", 303)


@braucht_login()
async def passwort_aendern(request, u):
    d = await request.json()
    if d.get("neu") != d.get("neu2"):
        raise Fehler("Die beiden neuen Passwörter sind nicht gleich")
    with engine().begin() as conn:
        k = konten.passwort_aendern(conn, u["konto"], d.get("alt"), d.get("neu") or "", d.get("code"))
    sitzung_starten(request, k)   # andere Geräte werden abgemeldet, dieses bleibt angemeldet
    return JSONResponse({"ok": True})


# ----------------------------------------------------------------- Web-App (Handy und Browser)
def schicht_json(s):
    verlauf = [{"zeit": hhmm(b["zeit"]), "art": b["art"], "quelle": b["quelle"], "adresse": b.get("adresse") or "",
                "lat": b.get("lat"), "lon": b.get("lon"), "genauigkeit": b.get("genauigkeit")}
               for b in s["buchungen"]]
    return {"start": iso(s["start"]), "ende": iso(s["ende"]), "offen": s["ende"] is None,
            "werte": s["werte"], "hinweise": s["hinweise"], "verlauf": verlauf,
            "ids": [b["id"] for b in s["buchungen"] if b["art"] not in zeit.BEREIT],
            "alle_ids": [b["id"] for b in s["buchungen"]],   # zum Löschen (mit Bereitschaft)
            "nur_bereitschaft": bool(s.get("nur_bereitschaft"))}


def zeit_param(text, feld):
    """Datum+Uhrzeit aus der Web-App (Ortszeit, z. B. 2026-12-01T06:00) → UTC."""
    try:
        t = dt.datetime.fromisoformat(str(text))
    except (TypeError, ValueError):
        raise Fehler(f"Ungültige Zeit bei „{feld}“")
    return (t if t.tzinfo else t.replace(tzinfo=TZ)).astimezone(dt.timezone.utc)


def nachtrag_json(n, name=None):
    return {"id": n["id"], "name": name, "kommen": iso(n["kommen"]), "gehen": iso(n["gehen"]),
            "ersetzt": n["ersetzt"] or [], "grund": n["grund"] or "", "status": n["status"],
            "erstellt": iso(n["erstellt"]), "entschieden_von": n["entschieden_von"], "antwort": n["antwort"] or "",
            "loeschen": bool(n["loeschen"])}


def _ersetzt_text(conn, ids):
    """Bisherige Zeiten einer zu ändernden Schicht als Text (für die Leitung)."""
    if not ids:
        return ""
    rows = conn.execute(select(buchung).where(buchung.c.id.in_([int(i) for i in ids]))
                        .order_by(buchung.c.zeit)).mappings().all()
    return ", ".join(f"{zeit._ART.get(r['art'], r['art'])} {as_utc(r['zeit']).astimezone(TZ):%d.%m. %H:%M}"
                     for r in rows)


@braucht_login()
async def ich(request, u):
    await asyncio.to_thread(offene_dienste.lesen)   # füllt den Zwischenspeicher, ohne den Server aufzuhalten
    with engine().connect() as conn:
        zaehler = {"unterlagen_neu": _unterlagen_neu(conn, u), "brett_neu": 0 if u["ehemalig"] else
                   brett.ungelesen(conn, u["konto"]), "rolle": u["rolle"], "benutzer": u["id"],
                   "ehemalig": u["ehemalig"], "leitung": u.get("leitung", False),
                   "zugriff_bis": u["zugriff_bis"].isoformat() if u["zugriff_bis"] else None}
        if u["ehemalig"]:   # nach dem Austritt: nur noch „Meine Unterlagen“
            return JSONResponse({**zaehler, "name": u["name"]})
        ma = eigener_ma(conn, u)
        st = logik.status(conn, ma)
        h = dt.datetime.now(TZ)
        letzte = logik.letzte_buchung(conn, ma["id"])
        aktuell = None
        if logik.zustand(letzte) != "aus" or st.get("bereitschaft"):
            bu = logik.buchungen_von(conn, ma["id"], now_utc() - dt.timedelta(days=2))
            liste = zeit.pruefen(zeit.schichten(bu))
            if liste:
                aktuell = schicht_json(liste[-1])
        daten = dienstplan.laden()
        # shortcut: die App zeigt nur einen Dienst – den laufenden/nächsten, sonst den letzten des Tages
        heutige = dienstplan.eintraege(daten, ma["dienstplan_id"], h.date())
        heute = next((e for e in heutige if e["ende"] and e["ende"] > h.replace(tzinfo=None)),
                     heutige[-1] if heutige else None)
        naechste = dienstplan.naechste_schicht(daten, ma["dienstplan_id"], h.replace(tzinfo=None) -
                                               dt.timedelta(hours=10))
        antraege = conn.execute(select(antrag).where(antrag.c.ma_id == ma["id"])
                                .order_by(antrag.c.von.desc()).limit(10)).mappings().all()
        nts = conn.execute(select(nachtrag).where(nachtrag.c.ma_id == ma["id"])
                           .order_by(nachtrag.c.erstellt.desc()).limit(10)).mappings().all()
        uk = urlaub.konto(conn, ma, h.year, h.date())
        start = logik.schicht_start(conn, ma["id"]) if logik.zustand(letzte) != "aus" else None
        vertr = conn.execute(select(vertretung.vertretung, vertretung_antwort.c.antwort).join(
            vertretung_antwort, vertretung_antwort.c.vertretung_id == vertretung.vertretung.c.id).where(
            vertretung_antwort.c.ma_id == ma["id"], vertretung.vertretung.c.frist > now_utc())
            .order_by(vertretung.vertretung.c.start)).mappings().all()

        def plan(e):
            return {"code": e["code"], "name": e["name"], "start": e["start"].isoformat() if e["start"] else None,
                    "ende": e["ende"].isoformat() if e["ende"] else None} if e else None

        uw = unterweisung.stand(conn, ma)

        return JSONResponse({
            **zaehler, "unterweisung": {"offen": uw["offen"], "faellig": uw["faellig"].isoformat(),
                                        "ueberfaellig": uw["ueberfaellig"],
                                        "laeuft": bool(uw["lauf"] and uw["lauf"]["buchung_id"])} if uw else None,
            "austritt": ma["austritt"].isoformat() if ma["austritt"] else None,
            "name": ma["name"], "status": st["status"], "text": st["text"],
            "zustand": logik.zustand(letzte), "schicht": aktuell, "heute": plan(heute), "naechste": plan(naechste),
            "resturlaub": uk["rest"], "urlaub": uk, "nachtraege": [nachtrag_json(n) for n in nts],
            "eingestempelt_seit": iso(start["zeit"]) if start else None,
            "bereitschaft_seit": iso(st["bereitschaft"]) if st.get("bereitschaft") else None,
            "vertretungen": [{"id": v["id"], "name": v["name"], "code": v["code"], "start": iso(v["start"]),
                              "ende": iso(v["ende"]), "frist": iso(v["frist"]), "antwort": v["antwort"]} for v in vertr],
            "offene_dienste": [{"datum": o_["datum"].isoformat(), "code": o_["code"], "name": o_["name"],
                                "start": o_["start"].strftime("%H:%M"), "ende": o_["ende"].strftime("%H:%M"),
                                "meldung": o_["meldung"]} for o_ in offene_dienste.fuer_ma(conn, ma)],
            "urlaub_aenderungen": [{"id": u_["id"], "von": u_["von"].isoformat(), "bis": u_["bis"].isoformat(),
                                    "grund": u_["grund"] or ""} for u_ in urlaub_aenderung.offen_fuer(conn, ma["id"])],
            "arbeitszeit_anfragen": [{"id": a_["id"], "datum": a_["datum"].isoformat(), "code": a_["code"], "text": a_["text"] or ""}
                                     for a_ in arbeitszeit.offen_fuer(conn, ma["id"], dt.datetime.now(TZ).date())],
            "antraege": [{"id": a["id"], "art": art_text(a["art"]), "von": a["von"].isoformat(),
                          "bis": a["bis"].isoformat(), "status": a["status"], "tage": a["tage"],
                          "au": a["au"]} for a in antraege],
            "arten": [{"id": k, "name": v} for k, v in ARTEN.items()],
            "geocoder": bool(config.GEOCODER_URL), "standort_pflicht": config.STANDORT_PFLICHT})


@braucht_login()
async def ich_stempeln(request, u):
    d = await request.json()
    ort = None
    if d.get("lat") is not None and d.get("lon") is not None:
        try:
            ort = {"lat": round(float(d["lat"]), 6), "lon": round(float(d["lon"]), 6),
                   "genauigkeit": round(float(d.get("genauigkeit") or 0)), "adresse": str(d.get("adresse") or "")[:300]}
        except (TypeError, ValueError):
            raise Fehler("Ungültiger Standort")
        if not (-90 <= ort["lat"] <= 90 and -180 <= ort["lon"] <= 180):
            raise Fehler("Ungültiger Standort")
    if ort is None and config.STANDORT_PFLICHT:
        raise Fehler("Ohne Standort kann nicht gestempelt werden. Bitte die Ortung (GPS) am Handy einschalten und "
                     "dem Browser den Standortzugriff erlauben. Klappt es nicht, bitte die Leitung informieren.")
    with engine().connect() as conn:
        ma = eigener_ma(conn, u)
        aktion = d.get("aktion") if d.get("aktion") in ("pause", "neu", "bereit", "bereit_ende") else "auto"
        r = logik.stempeln(conn, ma, aktion, "web", ort, wer=u["id"])
    return JSONResponse(r)


@braucht_login()
async def ich_plan_stempeln(request, u):
    """Vergessenes Stempeln: Dienstplan-Zeit zeigen (GET) bzw. direkt buchen (POST) – ohne Bestätigung der Leitung."""
    aktion = request.query_params.get("aktion") if request.method == "GET" else (await request.json()).get("aktion")
    daten = await asyncio.to_thread(dienstplan.laden)
    with engine().begin() as conn:
        ma = eigener_ma(conn, u)
        r = logik.plan_stempeln(conn, ma, aktion, daten, buchen=request.method == "POST")
    return JSONResponse({"art": r["art"], "text": r["text"], "uhr": r["zeit"].astimezone(TZ).strftime("%H:%M")})


@braucht_login()
async def adresse(request, u):
    """Adresse zu Koordinaten (nur wenn GEOCODER_URL gesetzt ist, z. B. eigener Nominatim-Server)."""
    if not config.GEOCODER_URL:
        return JSONResponse({"adresse": ""})
    try:
        lat, lon = float(request.query_params["lat"]), float(request.query_params["lon"])
        async with httpx.AsyncClient(timeout=6, headers={"User-Agent": "Portal Wachdienst"}) as c:
            r = await c.get(config.GEOCODER_URL, params={"lat": lat, "lon": lon, "format": "jsonv2", "zoom": 18,
                                                         "accept-language": "de"})
        a = r.json().get("address", {})
        strasse = " ".join(x for x in (a.get("road"), a.get("house_number")) if x)
        ort = a.get("city") or a.get("town") or a.get("village") or ""
        return JSONResponse({"adresse": ", ".join(x for x in (strasse, ort) if x)})
    except Exception:
        return JSONResponse({"adresse": ""})


@braucht_login()
async def antrag_vorschau(request, u):
    von, bis = datum(request.query_params.get("von")), datum(request.query_params.get("bis"))
    with engine().connect() as conn:
        ma = eigener_ma(conn, u)
        n, quelle = logik.betroffene_tage(ma, von, bis, request.query_params.get("art"))
        rest = jahr = im_jahr = None
        if request.query_params.get("art") == "urlaub":   # Konto des Jahres, in dem der Urlaub beginnt (z. B. 2027 inkl. Jahresanspruch)
            jahr = von.year
            rest = urlaub.konto(conn, ma, jahr)["rest"]
            im_jahr = urlaub.tage_je_jahr(ma["tage_woche"], von, bis).get(jahr, 0) if ma.get("tage_woche") in (5, 6) else n
    return JSONResponse({"tage": n, "quelle": quelle, "rest": rest, "jahr": jahr, "tage_im_jahr": im_jahr})


@braucht_login()
async def antrag_stellen(request, u):
    d = await request.json()
    art = d.get("art")
    if art not in ARTEN:
        raise Fehler("Unbekannte Art")
    von, bis = datum(d.get("von")), datum(d.get("bis"))
    if bis < von:
        raise Fehler("„Bis“ liegt vor „Von“")
    if (bis - von).days > 120:
        raise Fehler("Zeitraum zu lang (höchstens 4 Monate)")
    au = None
    if art == "krank":
        au = str(d.get("au") or "").lower()
        if au not in ("ja", "nein"):
            raise Fehler("Bitte angeben, ob eine AU (Krankschreibung vom Arzt) vorliegt")
    with engine().begin() as conn:
        ma = eigener_ma(conn, u)
        if ma["austritt"] and von > ma["austritt"]:
            raise Fehler(f"Der Zeitraum liegt nach deinem letzten Arbeitstag ({ma['austritt']:%d.%m.%Y})")
        n, _ = logik.betroffene_tage(ma, von, bis, art)
        status = "offen"
        r = conn.execute(insert(antrag).values(ma_id=ma["id"], art=art, von=von, bis=bis, tage=n, status=status,
                                               bemerkung=str(d.get("bemerkung") or "")[:500], au=au,
                                               erstellt=now_utc()))
        aid = r.inserted_primary_key[0]
        log(conn, u["id"], "antrag", id=aid, art=art, von=von, bis=bis, **({"au": au} if au else {}))
        empfaenger = mail.empfaenger_fuer(art, leitung_emails(conn))
    text = f"{ma['name']}: {art_text(art)} {von:%d.%m.} – {bis:%d.%m.%Y}"
    for lu in await asyncio.to_thread(leitung_benutzer):
        asyncio.create_task(im_hintergrund(nextcloud.benachrichtigen, lu, "Neuer Antrag: " + text,
                                           f"Bitte im Portal bearbeiten: {config.BASE_URL}/leitung"))
    if empfaenger:
        titel = "Krankmeldung" if art == "krank" else "Neuer Antrag"
        zeilen = [f"{titel} im Portal", "", f"Mitarbeiter: {ma['name']}", f"Art: {art_text(art)}",
                  f"Zeitraum: {von:%d.%m.%Y} – {bis:%d.%m.%Y} ({n} Arbeitstage)"]
        if au:
            zeilen.append("AU vom Arzt: " + ("ja – eAU kann bei der Krankenkasse abgerufen werden" if au == "ja"
                                             else "nein (noch keine AU)"))
        if d.get("bemerkung"):
            zeilen.append(f"Bemerkung: {str(d['bemerkung'])[:500]}")
        zeilen += ["", f"Bearbeiten: {config.BASE_URL}/leitung"]
        asyncio.create_task(im_hintergrund(mail.senden, empfaenger, f"{titel}: {text}", "\n".join(zeilen)))
    if art == "krank":
        asyncio.create_task(im_hintergrund(_vertretung_antrag, ma["id"], von, bis))
    return JSONResponse({"ok": True, "id": aid, "tage": n})


@braucht_login()
async def antrag_au_nachreichen(request, u):
    """Krankmeldung ohne AU: Mitarbeiter meldet, dass der Arzt die AU inzwischen ausgestellt hat."""
    aid = int(request.path_params["id"])
    with engine().begin() as conn:
        ma = eigener_ma(conn, u)
        a = conn.execute(select(antrag).where(antrag.c.id == aid, antrag.c.ma_id == ma["id"])).mappings().first()
        if not a or a["art"] != "krank":
            raise Fehler("Krankmeldung nicht gefunden")
        if a["au"] == "ja":
            raise Fehler("Die AU ist schon gemeldet")
        conn.execute(update(antrag).where(antrag.c.id == aid).values(au="ja"))
        log(conn, u["id"], "au_nachgereicht", id=aid)
        empfaenger = mail.empfaenger_fuer("krank", leitung_emails(conn))
    text = f"{ma['name']}: AU nachgereicht für Krank {a['von']:%d.%m.} – {a['bis']:%d.%m.%Y}"
    for lu in await asyncio.to_thread(leitung_benutzer):
        asyncio.create_task(im_hintergrund(nextcloud.benachrichtigen, lu, text, f"{config.BASE_URL}/leitung"))
    if empfaenger:
        asyncio.create_task(im_hintergrund(mail.senden, empfaenger, f"AU nachgereicht: {text}", "\n".join([
            "AU nachgereicht im Portal", "", f"Mitarbeiter: {ma['name']}",
            f"Krank: {a['von']:%d.%m.%Y} – {a['bis']:%d.%m.%Y}",
            "Der Arzt hat die AU inzwischen ausgestellt – eAU kann bei der Krankenkasse abgerufen werden.",
            "", f"Portal: {config.BASE_URL}/leitung"])))
    return JSONResponse({"ok": True})


# ----------------------------------------------------------------- Vertretungsanfrage bei Krankheit
def _mails_senden(mails):
    """Was der Mailserver gerade nicht annimmt, wird vorgemerkt (_mails_nachsenden)."""
    offen = []
    for i, (an, betreff, text) in enumerate(mails):
        try:
            mail.senden(an, betreff, text)
        except Exception as e:
            L.warning("Mail „%s“: %s", betreff, e)
            if mail.server_weg(e):   # nicht für jede weitere Mail erneut warten
                offen += mails[i:]
                break
            if mail.spaeter(e):
                offen.append((an, betreff, text))
    if offen:
        with engine().begin() as conn:
            for m in offen:
                mail_vormerken(conn, *m)


def _mails_nachsenden():
    if not mail.aktiv():
        return
    with engine().begin() as conn:
        n = conn.execute(delete(mail_offen).where(mail_offen.c.am < now_utc() - dt.timedelta(days=1))).rowcount
        rows = conn.execute(select(mail_offen).order_by(mail_offen.c.id)).mappings().all()
    if n:
        L.warning("%d Mail(s) nach einem Tag vergeblicher Versuche verworfen", n)
    for r in rows:
        try:
            mail.senden(r["an"], r["betreff"], r["text"])
        except Exception as e:
            if mail.server_weg(e):
                return
            if mail.spaeter(e):
                continue
            L.warning("Mail „%s“ endgültig abgelehnt: %s", r["betreff"], e)
        with engine().begin() as conn:
            conn.execute(delete(mail_offen).where(mail_offen.c.id == r["id"]))


def _erinnern(an, betreff, text):
    """Erinnerungsmail → (erledigt, gesendet, Server weg). Nicht erledigt = beim nächsten Wartungslauf erneut versuchen."""
    if not an or not mail.aktiv():
        return True, False, False
    try:
        return True, mail.senden(an, betreff, text), False
    except Exception as e:
        L.warning("Mail „%s“: %s", betreff, e)
        return not mail.spaeter(e), False, mail.server_weg(e)


def _vertretung_antrag(ma_id, von, bis):
    with engine().begin() as conn:
        mails = vertretung.aus_antrag(conn, dienstplan.laden(), ma_laden(conn, ma_id), von, bis)
    _mails_senden(mails)


@braucht_login()
async def ich_offener_dienst(request, u):
    """Freiwillige Meldung für einen offenen Dienst: {"datum": "JJJJ-MM-TT", "code": "S1"}. Die Leitung bestätigt."""
    d = await request.json()
    try:
        tag = dt.date.fromisoformat(str(d.get("datum")))
    except ValueError:
        raise Fehler("Ungültiges Datum")
    with engine().begin() as conn:
        ma = eigener_ma(conn, u)
        m = offene_dienste.melden(conn, ma, tag, str(d.get("code") or ""))
        log(conn, u["id"], "dienst_melden", datum=tag.isoformat(), code=d.get("code"))
        an = mail.empfaenger_fuer("krank", leitung_emails(conn))
    text = f"{ma['name']} möchte {m['name']} am {tag:%d.%m.%Y} ({m['start']:%H:%M}–{m['ende']:%H:%M}) übernehmen"
    for lu in await asyncio.to_thread(leitung_benutzer):
        asyncio.create_task(im_hintergrund(nextcloud.benachrichtigen, lu, "Offener Dienst: " + text,
                                           f"Bitte im Portal bestätigen: {config.BASE_URL}/leitung"))
    if an:
        asyncio.create_task(im_hintergrund(mail.senden, an, f"Offener Dienst: {text}",
                                           f"{text}.\n\nBitte im Portal bestätigen oder ablehnen: {config.BASE_URL}/leitung"))
    return JSONResponse({"ok": True})


@braucht_login()
async def ich_offener_dienst_zurueck(request, u):
    with engine().begin() as conn:
        offene_dienste.zurueckziehen(conn, eigener_ma(conn, u)["id"], int(request.path_params["id"]))
    return JSONResponse({"ok": True})


@braucht_login(leitung=True)
async def l_dienst_meldungen(request, u):
    with engine().connect() as conn:
        rows = offene_dienste.offene_meldungen(conn)
    return JSONResponse([{"id": r["id"], "name": r["ma_name"], "datum": r["datum"].isoformat(), "code": r["code"],
                          "dienst": r["name"], "start": r["start"].strftime("%H:%M"), "ende": r["ende"].strftime("%H:%M")}
                         for r in rows])


@braucht_login(leitung=True)
async def l_dienst_meldung(request, u):
    """Leitung bestätigt (trägt den Dienst in den Plan ein) oder lehnt ab: {"bestaetigen": true|false}."""
    mid = int(request.path_params["id"])
    ok = bool((await request.json()).get("bestaetigen"))
    with engine().begin() as conn:
        status, info = await asyncio.to_thread(offene_dienste.entscheiden, conn, mid, ok, u.get("name") or u.get("benutzer") or "")
        log(conn, u["id"], "dienst_" + ("bestaetigt" if ok else "abgelehnt"), id=mid)
        mails = offene_dienste.mails_fuer(conn, info)
    asyncio.create_task(im_hintergrund(_mails_senden, mails))
    return JSONResponse({"ok": True, "status": status})


@braucht_login()
async def ich_urlaub_aenderung(request, u):
    """Antwort auf den Wunsch der Planung, genehmigten Urlaub zu ändern: {"antwort": "ja" | "nein"}."""
    aid = int(request.path_params["id"])
    antwort = (await request.json()).get("antwort")
    if antwort not in ("ja", "nein"):
        raise Fehler("Unbekannte Antwort")
    with engine().begin() as conn:
        ma = eigener_ma(conn, u)
        if not urlaub_aenderung.antworten(conn, ma["id"], aid, antwort):
            raise Fehler("Anfrage nicht gefunden oder schon beantwortet")
        log(conn, u["id"], "urlaub_aenderung_" + antwort, id=aid)
    return JSONResponse({"ok": True})


@braucht_login()
async def ich_arbeitszeit(request, u):
    """Antwort auf einen Dienst über dem Arbeitszeit-Schnitt: {"antwort": "ja" | "nein"}."""
    aid = int(request.path_params["id"])
    antwort = (await request.json()).get("antwort")
    if antwort not in ("ja", "nein"):
        raise Fehler("Unbekannte Antwort")
    with engine().begin() as conn:
        ma = eigener_ma(conn, u)
        if not arbeitszeit.antworten(conn, ma["id"], aid, antwort):
            raise Fehler("Anfrage nicht gefunden oder schon beantwortet")
        log(conn, u["id"], "arbeitszeit_" + antwort, id=aid)
    return JSONResponse({"ok": True})


@braucht_login()
async def ich_vertretung(request, u):
    """Antwort auf eine Vertretungsanfrage: {"antwort": "ja" | "nein"} (bis zur Frist änderbar)."""
    vid = int(request.path_params["id"])
    antwort = (await request.json()).get("antwort")
    if antwort not in ("ja", "nein"):
        raise Fehler("Unbekannte Antwort")
    v_t = vertretung.vertretung
    with engine().begin() as conn:
        ma = eigener_ma(conn, u)
        v = conn.execute(select(v_t).join(vertretung_antwort, vertretung_antwort.c.vertretung_id == v_t.c.id).where(
            v_t.c.id == vid, vertretung_antwort.c.ma_id == ma["id"])).mappings().first()
        if not v:
            raise Fehler("Anfrage nicht gefunden")
        if as_utc(v["frist"]) <= now_utc():
            raise Fehler("Die Anfrage ist geschlossen – die Frist ist abgelaufen")
        conn.execute(update(vertretung_antwort).where(vertretung_antwort.c.vertretung_id == vid,
                                                      vertretung_antwort.c.ma_id == ma["id"])
                     .values(antwort=antwort, am=now_utc()))
        log(conn, u["id"], "vertretung_" + antwort, id=vid)
        an = mail.empfaenger_fuer("krank", leitung_emails(conn)) if antwort == "ja" else []
    if antwort == "ja":
        text = f"{ma['name']} kann {v['name']} am {as_utc(v['start']).astimezone(TZ):%d.%m. %H:%M} übernehmen"
        for lu in await asyncio.to_thread(leitung_benutzer):
            asyncio.create_task(im_hintergrund(nextcloud.benachrichtigen, lu, "Vertretung: " + text,
                                               f"Bitte im Dienstplan eintragen: {config.BASE_URL}/leitung"))
        if an:
            asyncio.create_task(im_hintergrund(mail.senden, an, f"Vertretung: {text}",
                                               f"{text}.\n\nDas Portal trägt nichts in den Plan ein – bitte im "
                                               f"Dienstplan eintragen.\n\n{config.BASE_URL}/leitung"))
    return JSONResponse({"ok": True})


@braucht_login(leitung=True)
async def l_vertretungen(request, u):
    """Anfragen der letzten 7 Tage mit allen Antworten (neueste zuerst)."""
    v_t = vertretung.vertretung
    with engine().connect() as conn:
        rows = conn.execute(select(v_t, mitarbeiter.c.name.label("krank")).outerjoin(
            mitarbeiter, mitarbeiter.c.id == v_t.c.ma_id).where(v_t.c.erstellt > now_utc() - dt.timedelta(days=7))
            .order_by(v_t.c.erstellt.desc()).limit(100)).mappings().all()
        ant = conn.execute(select(vertretung_antwort, mitarbeiter.c.name).join(
            mitarbeiter, mitarbeiter.c.id == vertretung_antwort.c.ma_id).where(
            vertretung_antwort.c.vertretung_id.in_([r["id"] for r in rows]))).mappings().all() if rows else []
    reihe = {"ja": 0, "offen": 1, "nein": 2}
    return JSONResponse([{
        "id": r["id"], "krank": r["krank"] or r["emp"], "name": r["name"], "code": r["code"], "start": iso(r["start"]),
        "ende": iso(r["ende"]), "frist": iso(r["frist"]), "offen": as_utc(r["frist"]) > now_utc(),
        "quelle": r["quelle"],
        "antworten": sorted([{"name": a["name"], "antwort": a["antwort"], "am": iso(a["am"])}
                             for a in ant if a["vertretung_id"] == r["id"]],
                            key=lambda a: (reihe[a["antwort"]], a["name"]))} for r in rows])


@braucht_login()
async def ich_monat(request, u):
    j, m = monat_param(request)
    with engine().connect() as conn:
        ma = eigener_ma(conn, u)
        zeile = logik.monatszeile(conn, ma, j, m)
        tage = export.tageszeilen(conn, ma, j, m)
        schichten = [schicht_json(s) for s in logik.schichten_monat(conn, ma["id"], j, m)]
        gesperrt = conn.execute(select(monatsabschluss.c.monat).where(
            monatsabschluss.c.monat == f"{j}-{m:02d}")).first() is not None
        offen = [nachtrag_json(n) for n in conn.execute(select(nachtrag).where(
            nachtrag.c.ma_id == ma["id"], nachtrag.c.status == "offen")).mappings()]
    for t in tage:
        t["datum"] = t["datum"].isoformat()
    return JSONResponse({"summe": zeile, "tage": tage, "schichten": schichten, "abgeschlossen": gesperrt,
                         "nachtraege_offen": offen})


@braucht_login()
async def ich_nachtrag(request, u):
    """Vergessenes Stempeln: Schicht nachtragen oder Zeiten einer Schicht ändern (die Leitung genehmigt)."""
    d = await request.json()
    loeschen = bool(d.get("loeschen"))
    grund = str(d.get("grund") or "").strip()[:500]
    if not grund:
        raise Fehler("Bitte kurz den Grund angeben (z. B. „Ausstempeln vergessen“)")
    ersetzt = [int(x) for x in d.get("ersetzt") or []]
    with engine().begin() as conn:
        ma = eigener_ma(conn, u)
        if loeschen:   # Schicht löschen: Zeiten der bisherigen Buchungen merken (für die Leitung)
            alt = logik.schicht_loeschen_pruefen(conn, ma["id"], ersetzt)
            kommen, gehen = alt[0]["zeit"], alt[-1]["zeit"]
        else:
            kommen, gehen = zeit_param(d.get("kommen"), "Kommen"), zeit_param(d.get("gehen"), "Gehen")
            logik.schicht_pruefen(conn, ma["id"], kommen, gehen, ersetzt)
        for n in conn.execute(select(nachtrag).where(nachtrag.c.ma_id == ma["id"],
                                                     nachtrag.c.status == "offen")).mappings():
            if set(n["ersetzt"] or []) & set(ersetzt) or (as_utc(n["kommen"]) < gehen and as_utc(n["gehen"]) > kommen):
                raise Fehler("Für diese Zeit gibt es schon einen offenen Nachtrag")
        nid = conn.execute(insert(nachtrag).values(ma_id=ma["id"], kommen=kommen, gehen=gehen, ersetzt=ersetzt,
                                                   grund=grund, status="offen", erstellt=now_utc(),
                                                   loeschen=loeschen or None)).inserted_primary_key[0]
        log(conn, u["id"], "nachtrag", id=nid, kommen=kommen, gehen=gehen, ersetzt=ersetzt, grund=grund,
            loeschen=loeschen)
    text = (f"{ma['name']}: {'Schicht löschen' if loeschen else 'Zeit nachtragen'} "
            f"{kommen.astimezone(TZ):%d.%m. %H:%M} – {gehen.astimezone(TZ):%d.%m. %H:%M}")
    for lu in await asyncio.to_thread(leitung_benutzer):
        asyncio.create_task(im_hintergrund(nextcloud.benachrichtigen, lu, "Neuer Nachtrag: " + text,
                                           f"Bitte im Portal bearbeiten: {config.BASE_URL}/leitung"))
    if config.MAIL_ANTRAEGE:
        asyncio.create_task(im_hintergrund(mail.senden, config.MAIL_ANTRAEGE, f"Nachtrag: {text}",
                                           f"Nachtrag im Portal\n\n{text}\nGrund: {grund}\n\n"
                                           f"Bearbeiten: {config.BASE_URL}/leitung"))
    return JSONResponse({"ok": True, "id": nid})


@braucht_login()
async def ich_nachtrag_zurueck(request, u):
    nid = int(request.path_params["id"])
    with engine().begin() as conn:
        ma = eigener_ma(conn, u)
        n = conn.execute(select(nachtrag).where(nachtrag.c.id == nid, nachtrag.c.ma_id == ma["id"])).mappings().first()
        if not n or n["status"] != "offen":
            raise Fehler("Nachtrag nicht gefunden oder schon bearbeitet")
        conn.execute(update(nachtrag).where(nachtrag.c.id == nid).values(status="zurueckgezogen",
                                                                         entschieden_am=now_utc()))
        log(conn, u["id"], "nachtrag_zurueckgezogen", id=nid)
    return JSONResponse({"ok": True})


# ----------------------------------------------------------------- Leitung
@braucht_login(leitung=True)
async def l_anwesenheit(request, u):
    with engine().connect() as conn:
        mas = conn.execute(select(mitarbeiter).where(mitarbeiter.c.aktiv.is_not(False))
                           .order_by(mitarbeiter.c.name)).mappings().all()
        out = []
        for m in mas:
            s = logik.status(conn, m)
            out.append({"id": m["id"], "name": m["name"], "status": s["status"], "seit": hhmm(s["seit"]),
                        "bereitschaft": hhmm(s.get("bereitschaft")),
                        "adresse": s.get("adresse") or "", "lat": s.get("lat"), "lon": s.get("lon")})
    return JSONResponse(out)


@braucht_login(leitung=True)
async def l_antraege(request, u):
    nur_offen = request.query_params.get("alle") != "1"
    with engine().connect() as conn:
        q = select(antrag, mitarbeiter.c.name, mitarbeiter.c.dienstplan_id).join(
            mitarbeiter, mitarbeiter.c.id == antrag.c.ma_id)
        if nur_offen:
            q = q.where(antrag.c.status == "offen")
        rows = conn.execute(q.order_by(antrag.c.von).limit(200)).mappings().all()
        daten = dienstplan.laden()
        out = []
        konten_cache = {}
        for a in rows:
            rest = None
            if a["art"] == "urlaub" and a["status"] == "offen":
                if a["ma_id"] not in konten_cache:
                    konten_cache[a["ma_id"]] = urlaub.konto(conn, ma_laden(conn, a["ma_id"]), a["von"].year)
                k = konten_cache[a["ma_id"]]
                rest = {"jahr": k["jahr"], "vorher": k["rest"], "tage": a["tage"]}
            ueber = []
            if a["status"] == "offen" and daten and a["dienstplan_id"]:
                # Hinweis: wer arbeitet an diesen Tagen sonst noch? (zeigt geplante Schichten des Antragstellers)
                d = a["von"]
                while d <= a["bis"] and len(ueber) < 8:
                    ueber += [f"{e['name']} {d:%d.%m.}" for e in dienstplan.eintraege(
                        daten, a["dienstplan_id"], d, nur_veroeffentlicht=False) if e["start"]]
                    d += dt.timedelta(days=1)
            andere, engpass = [], []
            if a["status"] == "offen" and a["art"] != "krank":
                zeitgleich = conn.execute(select(antrag, mitarbeiter.c.name, mitarbeiter.c.dienstplan_id).join(
                    mitarbeiter, mitarbeiter.c.id == antrag.c.ma_id).where(
                    antrag.c.ma_id != a["ma_id"], antrag.c.status.in_(["offen", "genehmigt", "kenntnis"]),
                    antrag.c.von <= a["bis"], antrag.c.bis >= a["von"]).order_by(antrag.c.von)).mappings().all()
                andere = [f"{x['name']} {x['von']:%d.%m.}–{x['bis']:%d.%m.} ({'beantragt' if x['status'] == 'offen' else art_text(x['art'])})"
                          for x in zeitgleich]
                if daten and a["dienstplan_id"]:
                    engpass = vertretung.engpaesse(daten, a["dienstplan_id"], a["von"], a["bis"], [
                        (x["dienstplan_id"], x["von"], x["bis"]) for x in zeitgleich if x["status"] != "offen"])
            out.append({"id": a["id"], "andere": andere, "engpass": engpass, "name": a["name"], "art": a["art"], "art_text": art_text(a["art"]),
                        "von": a["von"].isoformat(), "bis": a["bis"].isoformat(), "tage": a["tage"],
                        "bemerkung": a["bemerkung"], "status": a["status"], "schichten": ueber,
                        "dienstplan": a["dienstplan_status"], "entschieden_von": a["entschieden_von"], "au": a["au"],
                        "urlaub": rest})
    return JSONResponse(out)


@braucht_login(leitung=True)
async def l_nachtraege(request, u):
    nur_offen = request.query_params.get("alle") != "1"
    with engine().connect() as conn:
        q = select(nachtrag, mitarbeiter.c.name.label("ma_name")).join(mitarbeiter, mitarbeiter.c.id == nachtrag.c.ma_id)
        if nur_offen:
            q = q.where(nachtrag.c.status == "offen")
        out = []
        for n in conn.execute(q.order_by(nachtrag.c.erstellt.desc()).limit(200)).mappings().all():
            j = nachtrag_json(n, n["ma_name"])
            j["ma_id"] = n["ma_id"]
            j["bisher"] = _ersetzt_text(conn, n["ersetzt"])
            j["dauer"] = int((as_utc(n["gehen"]) - as_utc(n["kommen"])).total_seconds() // 60)
            out.append(j)
    return JSONResponse(out)


def _nachtrag_mailen(nid):
    with engine().connect() as conn:
        n = conn.execute(select(nachtrag).where(nachtrag.c.id == nid)).mappings().first()
        ma = ma_laden(conn, n["ma_id"])
        an = ma_emails(conn, ma["id"])
    if not an or not mail.aktiv():
        return
    txt = {"genehmigt": "genehmigt und gelöscht" if n["loeschen"] else "genehmigt und eingetragen",
           "abgelehnt": "abgelehnt"}[n["status"]]
    kurz = (f"{'Löschen der Schicht' if n['loeschen'] else 'Nachtrag'} {as_utc(n['kommen']).astimezone(TZ):%d.%m. %H:%M} – "
            f"{as_utc(n['gehen']).astimezone(TZ):%d.%m. %H:%M} wurde {txt}")
    mail.senden(an, f"{config.FIRMA}-Portal: {kurz}", f"Hallo {ma['name']},\n\ndein {kurz}."
                + (f"\nAnmerkung der Leitung: {n['antwort']}" if n["antwort"] else "")
                + f"\n\nDetails im Portal: {config.BASE_URL}/")


@braucht_login(leitung=True)
async def l_nachtrag_entscheiden(request, u):
    nid = int(request.path_params["id"])
    d = await request.json()
    e = d.get("entscheidung")
    if e not in ("genehmigt", "abgelehnt"):
        raise Fehler("Unbekannte Entscheidung")
    antwort = str(d.get("antwort") or "").strip()[:500]
    with engine().begin() as conn:
        n = conn.execute(select(nachtrag).where(nachtrag.c.id == nid)).mappings().first()
        if not n:
            raise Fehler("Nachtrag nicht gefunden")
        if n["status"] != "offen":
            raise Fehler("Nachtrag ist schon bearbeitet")
        if e == "genehmigt":
            ma = ma_laden(conn, n["ma_id"])
            grund = f"Nachtrag {ma['name']}: {n['grund']} (genehmigt von {u['name']})"
            if n["loeschen"]:
                logik.schicht_loeschen(conn, ma, n["ersetzt"] or [], grund, u["id"], quelle="nachtrag")
            else:
                logik.schicht_setzen(conn, ma, as_utc(n["kommen"]), as_utc(n["gehen"]), n["ersetzt"] or [], grund,
                                     u["id"], quelle="nachtrag")
        conn.execute(update(nachtrag).where(nachtrag.c.id == nid).values(
            status=e, entschieden_von=u["name"], entschieden_am=now_utc(), antwort=antwort or None))
        log(conn, u["id"], "nachtrag_" + e, id=nid)
    asyncio.create_task(im_hintergrund(_nachtrag_mailen, nid))
    return JSONResponse({"ok": True})


@braucht_login(leitung=True)
async def l_schicht(request, u):
    """Leitung: Schicht nachtragen (Kommen + Gehen), bestehende Schicht ändern (ersetzt = Buchungs-ids) oder löschen
    (loeschen = true, ersetzt = alle Buchungs-ids der Schicht)."""
    d = await request.json()
    grund = str(d.get("grund") or "").strip()[:500]
    if not grund:
        raise Fehler("Bitte einen Grund für die Korrektur angeben")
    if d.get("loeschen"):
        with engine().begin() as conn:
            ma = ma_laden(conn, d.get("ma_id"))
            alt = logik.schicht_loeschen(conn, ma, [int(x) for x in d.get("ersetzt") or []], grund, u["id"])
        return JSONResponse({"ok": True, "storniert": [b["id"] for b in alt]})
    kommen, gehen = zeit_param(d.get("kommen"), "Kommen"), zeit_param(d.get("gehen"), "Gehen")
    with engine().begin() as conn:
        ma = ma_laden(conn, d.get("ma_id"))
        neu = logik.schicht_setzen(conn, ma, kommen, gehen, [int(x) for x in d.get("ersetzt") or []], grund, u["id"])
    return JSONResponse({"ok": True, "ids": neu})


def _dienstplan_erledigt(status):
    return bool(status) and "Fehler" not in status.split(KALENDER_FEHLER)[0] and "nicht lesbar" not in status


KALENDER_FEHLER = " · Kalender: Fehler"


def _antrag_uebertragen(aid):
    """Genehmigte Abwesenheit in Kalender und Dienstplan eintragen. Was schon geklappt hat, bleibt beim erneuten Versuch
    unangetastet (die Planung kann den Tag inzwischen geändert haben). → True, wenn alles übertragen ist."""
    with engine().begin() as conn:
        a = conn.execute(select(antrag).where(antrag.c.id == aid)).mappings().first()
        ma = ma_laden(conn, a["ma_id"])
        werte, status, kalender = {}, a["dienstplan_status"] or "", ""
        if a["status"] in ("genehmigt", "kenntnis") and nextcloud.aktiv():
            # Im Team-Kalender steht bei Krankheit/Sonstigem nur „Abwesend“
            titel = f"{ma['name']}: " + (art_text(a["art"]) + (" (genehmigt)" if a["art"] == "urlaub" else "")
                                         if a["art"] not in config.PRIVATE_ARTEN else "Abwesend")
            try:
                werte["kalender_uid"] = nextcloud.termin_setzen(a["kalender_uid"] or f"portal-{aid}", titel,
                                                                a["von"], a["bis"])
            except Exception as e:
                L.warning("Kalender: %s", e)
                kalender = KALENDER_FEHLER
            status = status.split(KALENDER_FEHLER)[0]
            if not _dienstplan_erledigt(status):
                try:
                    status = dienstplan.abwesenheit_eintragen(
                        ma["dienstplan_id"], config.DIENSTPLAN_CODES.get(a["art"]), a["von"], a["bis"])
                except Exception as e:
                    L.warning("Dienstplan: %s", e)
                    status = f"Dienstplan: Fehler ({e})"
            werte["dienstplan_status"] = status[:200 - len(kalender)] + kalender   # Spalte fasst 200 Zeichen
            conn.execute(update(antrag).where(antrag.c.id == aid).values(**werte))
    return not kalender and (not werte or _dienstplan_erledigt(status))


def _leitung_melden(schluessel, betreff, text):
    """Einmalige Mail an die Leitung über etwas, das im Hintergrund nicht geklappt hat."""
    with engine().begin() as conn:
        an = leitung_emails(conn)
        if not an or not mail.aktiv() or not einmal(conn, schluessel):
            return
    _mails_senden([(an, f"{config.FIRMA}-Portal: {betreff}", text)])


def _antraege_nachholen():
    """Fehlgeschlagene Übertragungen der letzten 7 Tage erneut versuchen; klappt es nach einer Stunde noch nicht, erfährt
    es die Leitung. Nur bei ausdrücklichem Fehler – ältere Anträge ohne Status bleiben unberührt."""
    if not nextcloud.aktiv():
        return
    jetzt = now_utc()
    with engine().connect() as conn:
        rows = conn.execute(select(antrag, mitarbeiter.c.name).join(mitarbeiter, mitarbeiter.c.id == antrag.c.ma_id).where(
            antrag.c.status.in_(("genehmigt", "kenntnis")), antrag.c.bis >= unterlagen.heute(),
            antrag.c.entschieden_am >= jetzt - dt.timedelta(days=7),
            or_(antrag.c.dienstplan_status.like("%Fehler%"), antrag.c.dienstplan_status.like("%nicht lesbar%")))
        ).mappings().all()
    for a in rows:
        if _antrag_uebertragen(a["id"]) or as_utc(a["entschieden_am"]) > jetzt - dt.timedelta(hours=1):
            continue
        with engine().connect() as conn:
            stand = conn.execute(select(antrag.c.dienstplan_status).where(antrag.c.id == a["id"])).scalar()
        _leitung_melden(f"antrag-uebertragung:{a['id']}", "Abwesenheit nicht übertragen",
                        f"Die Abwesenheit von {a['name']} ({a['von']:%d.%m.} – {a['bis']:%d.%m.%Y}) konnte noch nicht in "
                        f"Kalender und Dienstplan eingetragen werden:\n{stand}\n\nDas Portal versucht es 7 Tage lang "
                        f"weiter. Bitte prüfen und notfalls von Hand eintragen.")


def _antrag_umsetzen(aid):
    """Kalender + Dienstplan + Benachrichtigung (läuft im Hintergrund)."""
    _antrag_uebertragen(aid)
    with engine().connect() as conn:
        a = conn.execute(select(antrag).where(antrag.c.id == aid)).mappings().first()
        ma = ma_laden(conn, a["ma_id"])
        an = ma_emails(conn, ma["id"])
        rest = urlaub.konto(conn, ma, a["von"].year)["rest"] if a["art"] == "urlaub" else None
    txt = {"genehmigt": "genehmigt", "abgelehnt": "abgelehnt"}.get(a["status"])
    if an and txt and a["art"] != "krank" and mail.aktiv():
        kurz = f"{art_text(a['art'])} {a['von']:%d.%m.} – {a['bis']:%d.%m.%Y} wurde {txt}"
        zusatz = f"\nDein Resturlaub {a['von'].year}: {str(rest).replace('.', ',')} Tage." if rest is not None else ""
        mail.senden(an, f"{config.FIRMA}-Portal: {kurz}",
                    f"Hallo {ma['name']},\n\ndein Antrag ({kurz}).{zusatz}\n\nDetails im Portal: {config.BASE_URL}/")


@braucht_login(leitung=True)
async def l_antrag_entscheiden(request, u):
    aid = int(request.path_params["id"])
    d = await request.json()
    e = d.get("entscheidung")
    if e not in ("genehmigt", "abgelehnt", "kenntnis"):
        raise Fehler("Unbekannte Entscheidung")
    with engine().begin() as conn:
        a = conn.execute(select(antrag).where(antrag.c.id == aid)).mappings().first()
        if not a:
            raise Fehler("Antrag nicht gefunden")
        if a["status"] != "offen":
            raise Fehler("Antrag ist schon bearbeitet")
        if e == "kenntnis" and a["art"] != "krank":
            raise Fehler("„Zur Kenntnis“ gibt es nur bei Krankmeldungen")
        werte = {"status": e, "entschieden_von": u["name"], "entschieden_am": now_utc()}
        if e == "genehmigt" and a["art"] == "urlaub":   # Urlaubstage nach der aktuellen Arbeitswoche zählen
            ma = ma_laden(conn, a["ma_id"])
            if ma["tage_woche"] in (5, 6):
                werte["tage"] = logik.betroffene_tage(ma, a["von"], a["bis"], "urlaub")[0]
        conn.execute(update(antrag).where(antrag.c.id == aid).values(**werte))
        log(conn, u["id"], "antrag_" + e, id=aid)
    asyncio.create_task(im_hintergrund(_antrag_umsetzen, aid))
    return JSONResponse({"ok": True})


@braucht_login(leitung=True)
async def l_monat(request, u):
    j, m = monat_param(request)
    with engine().connect() as conn:
        rows, gesperrt = logik.monatsbericht(conn, j, m)
        ab = conn.execute(select(monatsabschluss).where(monatsabschluss.c.monat == f"{j}-{m:02d}")).mappings().first()
    return JSONResponse({"zeilen": rows, "abgeschlossen": gesperrt,
                         "abschluss": {"am": iso(ab["am"]), "von": ab["von"]} if ab else None})


MA_FELDER = ("name", "personalnr", "dienstplan_id", "aktiv", "soll_min_monat", "urlaub_tage_jahr",
             "saldo_start_min", "austritt", "zugriff_bis", "eintritt", "tage_woche")


def _ma_json(m):
    return {**{k: (m[k].isoformat() if isinstance(m[k], dt.date) else m[k]) for k in MA_FELDER}, "id": m["id"],
            "ehemalig": unterlagen.ist_ehemalig(m), "gesperrt": unterlagen.ist_gesperrt(m)}


@braucht_login(leitung=True)
async def l_mitarbeiter(request, u):
    with engine().connect() as conn:
        mas = conn.execute(select(mitarbeiter).order_by(mitarbeiter.c.aktiv.desc(), mitarbeiter.c.name)).mappings().all()
        zugang = {r["ma_id"]: r["benutzer"] for r in conn.execute(
            select(konto.c.ma_id, konto.c.benutzer).where(konto.c.ma_id.is_not(None))).mappings()}
        rest = {m["id"]: urlaub.konto(conn, m)["rest"] for m in mas if not unterlagen.ist_ehemalig(m)}
    return JSONResponse({"mitarbeiter": [{**_ma_json(m), "zugang": zugang.get(m["id"]), "resturlaub": rest.get(m["id"])}
                                         for m in mas],
                         "zugriff_monate": config.ZUGRIFF_MONATE,
                         "dienstplan": dienstplan.mitarbeiter(dienstplan.laden())})


def _konto_json(k, ma_namen):
    if k["pw_hash"]:
        stand = "eingerichtet"
    elif k["token_bis"] and as_utc(k["token_bis"]) > now_utc():
        stand = "eingeladen"
    else:
        stand = "Link abgelaufen"
    return {"id": k["id"], "benutzer": k["benutzer"], "name": k["name"], "email": k["email"] or "",
            "email_privat": k["email_privat"] or "",
            "rolle": k["rolle"], "ma_id": k["ma_id"], "ma_name": ma_namen.get(k["ma_id"], ""), "aktiv": k["aktiv"],
            "stand": stand, "letzte_anmeldung": iso(k["letzte_anmeldung"]),
            "gesperrt": bool(k["gesperrt_bis"] and as_utc(k["gesperrt_bis"]) > now_utc())}


@braucht_login(leitung=True)
async def l_konten(request, u):
    with engine().connect() as conn:
        namen = {r["id"]: r["name"] for r in conn.execute(select(mitarbeiter.c.id, mitarbeiter.c.name)).mappings()}
        ks = conn.execute(select(konto).order_by(konto.c.aktiv.desc(), konto.c.name)).mappings().all()
    return JSONResponse({"konten": [_konto_json(k, namen) for k in ks], "rollen": konten.ROLLEN,
                         "mail": mail.aktiv()})


def _einladung_mailen(email, name, url):
    if email and mail.aktiv():
        try:
            mail.senden([email], f"Dein Zugang zum {config.FIRMA}-Portal", konten.einladung_text(name, url))
            return True
        except Exception as e:   # Link wird trotzdem angezeigt und gilt
            L.warning("Einladungsmail an %s fehlgeschlagen: %s", email, e)
    return False


@braucht_login(leitung=True)
async def l_konto_speichern(request, u):
    """Neuer Zugang (mit Einladungslink) oder Änderung von Name, E-Mail, Rolle, Mitarbeiter, aktiv."""
    d = await request.json()
    rolle = d.get("rolle") or "mitarbeiter"
    if rolle not in konten.ROLLEN:
        raise Fehler("Unbekannte Rolle")
    ma_id = int(d["ma_id"]) if d.get("ma_id") else None
    email = str(d.get("email") or "").strip()
    privat = str(d.get("email_privat") or "").strip()
    for a in (email, privat):
        if a and ("@" not in a or " " in a):
            raise Fehler("Ungültige E-Mail-Adresse")
    url = None
    with engine().begin() as conn:
        if ma_id:
            ma_laden(conn, ma_id)
        if d.get("id"):
            kid = int(d["id"])
            if kid == u["konto"] and (rolle != "leitung" or d.get("aktiv") is False):
                raise Fehler("Die eigene Leitungsrolle kann man sich nicht selbst wegnehmen")
            if ma_id and conn.execute(select(konto.c.id).where(konto.c.ma_id == ma_id, konto.c.id != kid)).first():
                raise Fehler("Dieser Mitarbeiter hat schon einen anderen Zugang")
            werte = {"name": str(d.get("name") or "").strip(), "email": email or None, "rolle": rolle, "ma_id": ma_id,
                     "aktiv": d.get("aktiv") is not False, "email_privat": privat or None}
            if not werte["name"]:
                raise Fehler("Name fehlt")
            alt = conn.execute(select(konto).where(konto.c.id == kid)).mappings().first()
            if not alt:
                raise Fehler("Zugang nicht gefunden")
            if alt["aktiv"] and not werte["aktiv"]:
                werte["version"] = (alt["version"] or 1) + 1   # sofort abmelden
            conn.execute(update(konto).where(konto.c.id == kid).values(**werte))
            log(conn, u["id"], "zugang_geaendert", benutzer=alt["benutzer"], rolle=rolle, ma=ma_id,
                aktiv=werte["aktiv"])
            name = werte["name"]
        else:
            name = str(d.get("name") or "").strip()
            kid, url = konten.anlegen(conn, name, d.get("benutzer"), email, rolle, ma_id, wer=u["id"])
            if privat:
                conn.execute(update(konto).where(konto.c.id == kid).values(email_privat=privat))
    gemailt = await asyncio.to_thread(_einladung_mailen, email, name, url) if url else False
    return JSONResponse({"ok": True, "id": kid, "link": url, "gemailt": gemailt})


@braucht_login(leitung=True)
async def l_konto_link(request, u):
    """Passwort und Zwei-Faktor zurücksetzen (z. B. neues Handy) und neuen Einladungslink erzeugen."""
    kid = int(request.path_params["id"])
    with engine().begin() as conn:
        k = conn.execute(select(konto).where(konto.c.id == kid)).mappings().first()
        if not k:
            raise Fehler("Zugang nicht gefunden")
        if not k["aktiv"]:
            raise Fehler("Der Zugang ist deaktiviert")
        url = konten.neuer_link(conn, kid)
        log(conn, u["id"], "zugang_zurueckgesetzt", benutzer=k["benutzer"])
    gemailt = await asyncio.to_thread(_einladung_mailen, k["email"], k["name"], url)
    return JSONResponse({"ok": True, "link": url, "gemailt": gemailt})


@braucht_login(leitung=True)
async def l_mitarbeiter_speichern(request, u):
    d = await request.json()
    werte = {}
    for k in MA_FELDER:
        if k in d:
            v = d[k]
            if k in ("soll_min_monat", "saldo_start_min"):
                v = int(v or 0)
            elif k == "urlaub_tage_jahr":
                v = float(str(v or 0).replace(",", "."))
            elif k == "aktiv":
                v = bool(v)
            elif k in ("austritt", "zugriff_bis", "eintritt"):
                v = datum(v) if v else None
            elif k == "tage_woche":
                v = int(v) if v not in (None, "", 0, "0") else None
                if v not in (None, 5, 6):
                    raise Fehler("Arbeitstage pro Woche: 5 oder 6")
            else:
                v = (str(v).strip() or None) if v is not None else None
            werte[k] = v
    if "name" in werte and not werte["name"]:
        raise Fehler("Name fehlt")
    if werte.get("austritt") and not werte.get("zugriff_bis"):
        werte["zugriff_bis"] = unterlagen.zugriff_standard(werte["austritt"])
    if werte.get("austritt") and werte.get("zugriff_bis") and werte["zugriff_bis"] < werte["austritt"]:
        raise Fehler("Das Zugriffsende liegt vor dem Austritt")
    if "austritt" in werte and not werte["austritt"]:
        werte["zugriff_bis"] = None
    if werte.get("eintritt") and werte.get("austritt") and werte["austritt"] < werte["eintritt"]:
        raise Fehler("Der Austritt liegt vor dem Eintritt")
    with engine().begin() as conn:
        if d.get("id"):
            mid = int(d["id"])
            alt = ma_laden(conn, mid)
            if "urlaub_tage_jahr" in werte and float(alt.get("urlaub_tage_jahr") or 0) != werte["urlaub_tage_jahr"]:
                # neuer Jahresanspruch gilt ab dem laufenden Jahr; frühere Jahre behalten den bisherigen Wert
                h = dt.datetime.now(TZ).date()
                if not urlaub.eintraege(conn, mid) or not any(e["art"] == "anspruch" for e in urlaub.eintraege(conn, mid)):
                    conn.execute(insert(urlaub_eintrag).values(ma_id=mid, datum=dt.date(2000, 1, 1), art="anspruch",
                        tage=float(alt.get("urlaub_tage_jahr") or 0), bemerkung="bisheriger Anspruch", erstellt=now_utc(), von=u["name"], storniert=False))
                conn.execute(insert(urlaub_eintrag).values(ma_id=mid, datum=dt.date(h.year, 1, 1), art="anspruch",
                    tage=werte["urlaub_tage_jahr"], bemerkung=f"gilt ab {h.year}", erstellt=now_utc(), von=u["name"], storniert=False))
            if werte:
                conn.execute(update(mitarbeiter).where(mitarbeiter.c.id == mid).values(**werte))
        else:
            if not werte.get("name"):
                raise Fehler("Name fehlt")
            werte.setdefault("aktiv", True)
            mid = conn.execute(insert(mitarbeiter).values(**werte)).inserted_primary_key[0]
        log(conn, u["id"], "mitarbeiter_gespeichert", id=mid, felder=sorted(werte))
    return JSONResponse({"ok": True, "id": mid})


@braucht_login(leitung=True)
async def l_urlaub(request, u):
    """Urlaubskonto eines Mitarbeiters: Jahr, Übertrag, genommen, Rest, Einträge und Urlaubsanträge."""
    ma_id = int(request.query_params.get("ma_id", 0))
    h = dt.datetime.now(TZ).date()
    try:
        jahr = int(request.query_params.get("jahr") or h.year)
    except ValueError:
        raise Fehler("Ungültiges Jahr")
    with engine().connect() as conn:
        ma = ma_laden(conn, ma_id)
        k = urlaub.konto(conn, ma, jahr, h)
        ant = conn.execute(select(antrag).where(antrag.c.ma_id == ma_id, antrag.c.art == "urlaub",
                                                antrag.c.bis >= dt.date(jahr, 1, 1), antrag.c.von <= dt.date(jahr, 12, 31))
                           .order_by(antrag.c.von)).mappings().all()
        ein = urlaub.eintraege(conn, ma_id, mit_storno=True)
    return JSONResponse({
        "name": ma["name"], "tage_woche": ma["tage_woche"], "konto": k,
        "antraege": [{"id": a["id"], "von": a["von"].isoformat(), "bis": a["bis"].isoformat(), "tage": a["tage"],
                      "status": a["status"]} for a in ant],
        "eintraege": [{"id": e["id"], "datum": e["datum"].isoformat(), "art": e["art"],
                       "art_text": {**urlaub.ARTEN, **urlaub.ARTEN_AUTO}.get(e["art"], e["art"]), "tage": e["tage"],
                       "bemerkung": e["bemerkung"] or "", "von": e["von"], "storniert": bool(e["storniert"]),
                       "bis": e["bis"].isoformat() if e.get("bis") else None}
                      for e in ein if e["datum"].year in (jahr - 1, jahr, jahr + 1)],
        "arten": urlaub.ARTEN})


def _urlaub_zeitraum(ma, von, bis):
    """[(von, bis, Tage)] je Kalenderjahr; Tage nach 5-/6-Tage-Woche ohne Feiertage (sonst Dienstplan)."""
    if bis < von:
        raise Fehler("„Bis“ liegt vor „Von“")
    if (bis - von).days > 366:
        raise Fehler("Der Zeitraum ist zu lang")
    out = []
    for j in range(von.year, bis.year + 1):
        a, b = max(von, dt.date(j, 1, 1)), min(bis, dt.date(j, 12, 31))
        out.append((a, b, logik.betroffene_tage(ma, a, b, "urlaub")[0]))
    return out


@braucht_login(leitung=True)
async def l_urlaub_tage(request, u):
    """Vorschau für „Urlaub genommen“: wie viele Urlaubstage liegen zwischen Von und Bis?"""
    von, bis = datum(request.query_params.get("von")), datum(request.query_params.get("bis"))
    with engine().connect() as conn:
        ma = ma_laden(conn, request.query_params.get("ma_id", 0))
    return JSONResponse({"tage": sum(t for _, _, t in _urlaub_zeitraum(ma, von, bis)), "tage_woche": ma["tage_woche"]})


@braucht_login(leitung=True)
async def l_urlaub_eintragen(request, u):
    """Eintrag im Urlaubskonto: Auszahlung des Resturlaubs, Urlaub außerhalb des Portals (von–bis, Tage rechnet das
    Portal), Korrektur des Anspruchs."""
    d = await request.json()
    art = d.get("art")
    if art not in urlaub.ARTEN:
        raise Fehler("Unbekannte Art")
    if art == "genommen" and d.get("von") and d.get("bis"):
        von, bis = datum(d.get("von")), datum(d.get("bis"))
        with engine().begin() as conn:
            ma = ma_laden(conn, d.get("ma_id"))
            teile = [t for t in _urlaub_zeitraum(ma, von, bis) if t[2] > 0]
            if not teile:
                raise Fehler("Im Zeitraum liegen keine Urlaubstage (Wochenende oder Feiertage)")
            ids = [conn.execute(insert(urlaub_eintrag).values(
                ma_id=ma["id"], datum=a, bis=b, art=art, tage=t, bemerkung=str(d.get("bemerkung") or "").strip()[:500],
                erstellt=now_utc(), von=u["name"], storniert=False)).inserted_primary_key[0] for a, b, t in teile]
            log(conn, u["id"], "urlaub_eintrag", ids=ids, ma=ma["id"], art=art, von=von, bis=bis,
                tage=sum(t for _, _, t in teile))
            rest = urlaub.konto(conn, ma, von.year)["rest"]
        return JSONResponse({"ok": True, "id": ids[0], "rest": rest, "tage": sum(t for _, _, t in teile)})
    if art == "verlaengerung":
        tag = datum(d.get("datum"))
        if tag <= dt.date(tag.year, *urlaub.VERFALL):
            raise Fehler("Der neue Stichtag muss nach dem 31.03. liegen (Jahr = Jahr, in dem der Übertrag sonst verfällt)")
        with engine().begin() as conn:
            ma = ma_laden(conn, d.get("ma_id"))
            eid = conn.execute(insert(urlaub_eintrag).values(
                ma_id=ma["id"], datum=tag, art=art, tage=0, bemerkung=str(d.get("bemerkung") or "").strip()[:500],
                erstellt=now_utc(), von=u["name"], storniert=False)).inserted_primary_key[0]
            log(conn, u["id"], "urlaub_eintrag", id=eid, ma=ma["id"], art=art, datum=tag)
            rest = urlaub.konto(conn, ma, tag.year)["rest"]
        return JSONResponse({"ok": True, "id": eid, "rest": rest})
    try:
        tage = float(str(d.get("tage") or "").replace(",", "."))
    except ValueError:
        raise Fehler("Bitte die Anzahl Tage angeben")
    if not tage or (art != "korrektur" and tage < 0) or abs(tage) > 400:
        raise Fehler("Bitte eine gültige Anzahl Tage angeben" + ("" if art == "korrektur" else " (positiv)"))
    tag = datum(d.get("datum"))
    with engine().begin() as conn:
        ma = ma_laden(conn, d.get("ma_id"))
        eid = conn.execute(insert(urlaub_eintrag).values(
            ma_id=ma["id"], datum=tag, art=art, tage=tage, bemerkung=str(d.get("bemerkung") or "").strip()[:500],
            erstellt=now_utc(), von=u["name"], storniert=False)).inserted_primary_key[0]
        log(conn, u["id"], "urlaub_eintrag", id=eid, ma=ma["id"], art=art, tage=tage, datum=tag)
        rest = urlaub.konto(conn, ma, tag.year)["rest"]
    return JSONResponse({"ok": True, "id": eid, "rest": rest})


@braucht_login(leitung=True)
async def l_urlaub_storno(request, u):
    eid = int(request.path_params["id"])
    with engine().begin() as conn:
        e = conn.execute(select(urlaub_eintrag).where(urlaub_eintrag.c.id == eid)).mappings().first()
        if not e or e["storniert"]:
            raise Fehler("Eintrag nicht gefunden")
        conn.execute(update(urlaub_eintrag).where(urlaub_eintrag.c.id == eid).values(storniert=True))
        log(conn, u["id"], "urlaub_eintrag_storno", id=eid, ma=e["ma_id"], art=e["art"], tage=e["tage"])
    return JSONResponse({"ok": True})


@braucht_login(leitung=True)
async def l_buchungen(request, u):
    j, m = monat_param(request)
    ma_id = int(request.query_params.get("ma_id", 0))
    a, b = logik.monatsgrenzen(j, m)
    with engine().connect() as conn:
        ma = ma_laden(conn, ma_id)
        rows = conn.execute(select(buchung).where(buchung.c.ma_id == ma_id, buchung.c.zeit >= a - dt.timedelta(days=1),
                                                  buchung.c.zeit < b + dt.timedelta(days=1))
                            .order_by(buchung.c.zeit, buchung.c.id)).mappings().all()
        schichten = [schicht_json(s) for s in logik.schichten_monat(conn, ma_id, j, m)]
    return JSONResponse({"name": ma["name"], "schichten": schichten, "buchungen": [
        {"id": r["id"], "zeit": iso(r["zeit"]), "art": r["art"], "quelle": r["quelle"], "storniert": r["storniert"],
         "grund": r["grund"], "adresse": r["adresse"] or "",
         "ort": f"{r['lat']:.5f}, {r['lon']:.5f}" if r["lat"] is not None else "",
         "lat": r["lat"], "lon": r["lon"], "genauigkeit": r["genauigkeit"]} for r in rows]})


@braucht_login(leitung=True)
async def l_buchung_neu(request, u):
    d = await request.json()
    grund = str(d.get("grund") or "").strip()
    if not grund:
        raise Fehler("Bitte einen Grund für die Korrektur angeben")
    if d.get("art") not in ("kommen", "gehen", "pause_start", "pause_ende", "bereit_start", "bereit_ende"):
        raise Fehler("Unbekannte Buchungsart")
    try:
        t = dt.datetime.fromisoformat(d["zeit"])
    except (KeyError, ValueError):
        raise Fehler("Ungültige Zeit")
    t = (t if t.tzinfo else t.replace(tzinfo=TZ)).astimezone(dt.timezone.utc)
    with engine().begin() as conn:
        ma = ma_laden(conn, d.get("ma_id"))
        if logik.monat_gesperrt(conn, t):
            raise Fehler("Der Monat ist abgeschlossen")
        bid = conn.execute(insert(buchung).values(ma_id=ma["id"], zeit=t, art=d["art"], quelle="korrektur",
                                                  erstellt=now_utc(), storniert=False, grund=grund)
                           ).inserted_primary_key[0]
        log(conn, u["id"], "korrektur_neu", buchung=bid, ma=ma["id"], art=d["art"], zeit=t, grund=grund)
    return JSONResponse({"ok": True, "id": bid})


@braucht_login(leitung=True)
async def l_buchung_storno(request, u):
    bid = int(request.path_params["id"])
    d = await request.json()
    grund = str(d.get("grund") or "").strip()
    if not grund:
        raise Fehler("Bitte einen Grund angeben")
    with engine().begin() as conn:
        b = conn.execute(select(buchung).where(buchung.c.id == bid)).mappings().first()
        if not b:
            raise Fehler("Buchung nicht gefunden")
        if logik.monat_gesperrt(conn, as_utc(b["zeit"])):
            raise Fehler("Der Monat ist abgeschlossen")
        conn.execute(update(buchung).where(buchung.c.id == bid).values(storniert=True, grund=grund))
        log(conn, u["id"], "korrektur_storno", buchung=bid, ma=b["ma_id"], art=b["art"], zeit=b["zeit"], grund=grund)
    return JSONResponse({"ok": True})


def _abschluss_hochladen(j, m, rows):
    with engine().connect() as conn:
        mas = conn.execute(select(mitarbeiter).where(mitarbeiter.c.id.in_([r["ma_id"] for r in rows]))
                           ).mappings().all()
        ordner = f"{config.NC_ORDNER_ZEITERFASSUNG.strip('/')}/{j}-{m:02d}"
        for name, inhalt in export.export_dateien(conn, j, m, rows):
            nextcloud.datei_hochladen(f"{ordner}/Lohn-Export/{name}", inhalt, "text/csv")
        z = {r["ma_id"]: r for r in rows}
        for ma in mas:
            nextcloud.datei_hochladen(f"{ordner}/{export._dateiname(ma['name'])}_{j}-{m:02d}.pdf",
                                      export.monats_pdf(conn, ma, j, m, z[ma["id"]]), "application/pdf")
    with engine().begin() as conn:
        conn.execute(delete(erledigt).where(erledigt.c.schluessel == f"{ABSCHLUSS_OFFEN}nextcloud:{j}-{m:02d}"))


ABSCHLUSS_OFFEN = "abschluss-offen:"   # steht in „erledigt“, bis die Dateien des Monatsabschlusses abgelegt sind


def _abschluss_nachholen():
    """Beim Monatsabschluss nicht abgelegte Dateien nachholen (Nextcloud weg, Server neu gestartet)."""
    jetzt = now_utc()
    with engine().connect() as conn:
        offen = conn.execute(select(erledigt).where(erledigt.c.schluessel.like(ABSCHLUSS_OFFEN + "%"),
                                                    erledigt.c.am < jetzt - dt.timedelta(minutes=10))).mappings().all()
    for o in offen:   # 10 min Abstand: der erste Versuch direkt nach dem Abschluss läuft evtl. noch
        ziel, monat = o["schluessel"].removeprefix(ABSCHLUSS_OFFEN).split(":")
        j, m = (int(x) for x in monat.split("-"))
        with engine().connect() as conn:
            rows = conn.execute(select(monatsabschluss.c.ergebnis).where(monatsabschluss.c.monat == monat)).scalar() or []
        try:
            (_abschluss_hochladen if ziel == "nextcloud" else _nachweise_ablegen)(j, m, rows)
        except Exception as e:
            L.warning("Monatsabschluss %s (%s): %s", monat, ziel, e)
            if as_utc(o["am"]) < jetzt - dt.timedelta(hours=1):
                was = "die Lohn-Dateien und PDFs in der Nextcloud" if ziel == "nextcloud" else \
                    "die Arbeitszeitnachweise unter „Unterlagen“"
                _leitung_melden(f"abschluss-fehler:{ziel}:{monat}", f"Monatsabschluss {m:02d}/{j} unvollständig",
                                f"Der Monat {m:02d}/{j} ist abgeschlossen, aber {was} fehlen noch. Das Portal versucht es "
                                f"weiter.\n\nFehler: {e}")


@braucht_login(leitung=True)
async def l_abschluss(request, u):
    j, m = monat_param(request)
    h = dt.datetime.now(TZ)
    if (j, m) >= (h.year, h.month):
        raise Fehler("Nur vergangene Monate können abgeschlossen werden")
    with engine().begin() as conn:
        if conn.execute(select(monatsabschluss).where(monatsabschluss.c.monat == f"{j}-{m:02d}")).first():
            raise Fehler("Monat ist schon abgeschlossen")
        rows, _ = logik.monatsbericht(conn, j, m)
        offen = [r["name"] for r in rows if any("vergessen" in h for h in r["hinweise"])]
        if offen and not request.query_params.get("trotzdem"):
            raise Fehler("Noch offene Schichten (nicht ausgestempelt): " + ", ".join(offen))
        conn.execute(insert(monatsabschluss).values(monat=f"{j}-{m:02d}", am=now_utc(), von=u["name"], ergebnis=rows))
        for ziel, an in (("nextcloud", nextcloud.aktiv()), ("nachweise", ablage.aktiv())):
            if an:
                einmal(conn, f"{ABSCHLUSS_OFFEN}{ziel}:{j}-{m:02d}")
        log(conn, u["id"], "monat_abgeschlossen", monat=f"{j}-{m:02d}")
    if nextcloud.aktiv():
        asyncio.create_task(im_hintergrund(_abschluss_hochladen, j, m, rows))
    if ablage.aktiv():
        asyncio.create_task(im_hintergrund(_nachweise_ablegen, j, m, rows))
    return JSONResponse({"ok": True, "nextcloud": nextcloud.aktiv()})


def _nachweise_ablegen(j, m, rows):
    """Arbeitszeitnachweis (Monats-PDF) je Mitarbeiter unter „Meine Unterlagen“ ablegen."""
    with engine().begin() as conn:
        if not conn.execute(delete(erledigt).where(
                erledigt.c.schluessel == f"{ABSCHLUSS_OFFEN}nachweise:{j}-{m:02d}")).rowcount:
            return   # schon abgelegt
        z = {r["ma_id"]: r for r in rows}
        mas = conn.execute(select(mitarbeiter).where(mitarbeiter.c.id.in_(list(z)))).mappings().all()
        for ma in mas:
            pdf = export.monats_pdf(conn, ma, j, m, z[ma["id"]])
            unterlagen.anlegen(conn, pdf, ma_id=ma["id"], art="arbeitszeitnachweis", zeitraum=f"{j}-{m:02d}",
                               dateiname=".pdf", status="freigegeben", quelle="abschluss", wer="Monatsabschluss")


@braucht_login(leitung=True)
async def l_export(request, u):
    j, m = monat_param(request)
    with engine().connect() as conn:
        zeilen, _ = logik.monatsbericht(conn, j, m)
        inhalt = export.zippen(export.export_dateien(conn, j, m, zeilen))
        log(conn, u["id"], "export", monat=f"{j}-{m:02d}")
        conn.commit()
    return Response(inhalt, media_type="application/zip",
                    headers={"Content-Disposition": f'attachment; filename="Lohn-Export_{j}-{m:02d}.zip"'})


@braucht_login(leitung=True)
async def l_pdf(request, u):
    j, m = monat_param(request)
    with engine().connect() as conn:
        ma = ma_laden(conn, request.query_params.get("ma_id", 0))
        zeile = logik.monatszeile(conn, ma, j, m)
        pdf = export.monats_pdf(conn, ma, j, m, zeile)
    return Response(pdf, media_type="application/pdf",
                    headers={"Content-Disposition": f'inline; filename="Zeiten_{j}-{m:02d}.pdf"'})


@braucht_login(leitung=True)
async def l_protokoll(request, u):
    with engine().connect() as conn:
        rows = conn.execute(select(protokoll).order_by(protokoll.c.id.desc()).limit(300)).mappings().all()
    return JSONResponse([{"zeit": iso(r["zeit"]), "wer": r["wer"], "aktion": r["aktion"], "details": r["details"]}
                         for r in rows])


async def info(request):
    u = benutzer(request)
    if u and u["zugriff_bis"]:
        u["zugriff_bis"] = u["zugriff_bis"].isoformat()
    return JSONResponse({"version": config.APP_VERSION, "nacht": [config.NACHT_VON, config.NACHT_BIS],
                         "user": u, "dev": config.DEV_LOGIN})


# ----------------------------------------------------------------- Unterlagen (Mitarbeiter)
def _unterlagen_neu(conn, u):
    if not u.get("ma_id"):
        return 0
    gesehen = select(dokument_abruf.c.dokument_id).where(dokument_abruf.c.konto_id == u["konto"])
    return conn.execute(select(func.count()).select_from(dokument).where(
        dokument.c.ma_id == u["ma_id"], dokument.c.status == "freigegeben", dokument.c.id.not_in(gesehen))).scalar()


def _dok_json(d, gesehen=None):
    return {"id": d["id"], "art": d["art"], "art_text": unterlagen.ARTEN.get(d["art"], d["art"]), "titel": d["titel"],
            "zeitraum": d["zeitraum"], "datum": iso(d["freigegeben"] or d["erstellt"]), "groesse": d["groesse"],
            "status": d["status"], "neu": gesehen is not None and d["id"] not in gesehen,
            "typ": unterlagen.typ(d["dateiname"])}


@braucht_login()
async def ich_unterlagen(request, u):
    with engine().connect() as conn:
        q = select(dokument).where(dokument.c.status.in_(("freigegeben", "ersetzt")))
        bedingung = [dokument.c.ma_id == u["ma_id"]] if u.get("ma_id") else []
        if u["rolle"] in ("revierleiter", "leitung") and not u["ehemalig"]:
            bedingung.append(dokument.c.art == "gesamtplan")
        rows = conn.execute(q.where(or_(*bedingung)).order_by(dokument.c.zeitraum.desc(), dokument.c.id.desc())
                            ).mappings().all() if bedingung else []
        gesehen = {r[0] for r in conn.execute(select(dokument_abruf.c.dokument_id).where(
            dokument_abruf.c.konto_id == u["konto"]))}
        k = conn.execute(select(konto.c.email, konto.c.email_privat).where(konto.c.id == u["konto"])).first()
    return JSONResponse({"dokumente": [_dok_json(d, gesehen) for d in rows], "ehemalig": u["ehemalig"],
                         "zugriff_bis": u["zugriff_bis"].isoformat() if u["zugriff_bis"] else None,
                         "email": k[0] or "", "email_privat": k[1] or ""})


def _dok_zugriff(conn, u, did):
    d = conn.execute(select(dokument).where(dokument.c.id == did)).mappings().first()
    if not d or not d["datei"] or d["status"] == "geloescht":
        raise Fehler("Dokument nicht gefunden")
    if u["leitung"]:
        return d
    if d["status"] not in ("freigegeben", "ersetzt"):
        raise Fehler("Dokument nicht gefunden")
    if u.get("ma_id") and d["ma_id"] == u["ma_id"]:
        return d
    if d["art"] == "gesamtplan" and u["rolle"] == "revierleiter" and not u["ehemalig"]:
        return d
    raise Fehler("Dokument nicht gefunden")


def _abruf(conn, u, d, art):
    conn.execute(insert(dokument_abruf).values(dokument_id=d["id"], konto_id=u["konto"], wer=u["name"],
                                               eigener=bool(u.get("ma_id") and d["ma_id"] == u["ma_id"]),
                                               art=art, zeit=now_utc()))


@braucht_login()
async def ich_unterlagen_gelesen(request, u):
    """„Alle als gelesen markieren“: neue Unterlagen ohne Öffnen als gesehen vermerken (Protokoll-Art „gelesen“)."""
    with engine().begin() as conn:
        bedingung = [dokument.c.ma_id == u["ma_id"]] if u.get("ma_id") else []
        if u["rolle"] in ("revierleiter", "leitung") and not u["ehemalig"]:
            bedingung.append(dokument.c.art == "gesamtplan")
        if not bedingung:
            return JSONResponse({"ok": True, "anzahl": 0})
        gesehen = select(dokument_abruf.c.dokument_id).where(dokument_abruf.c.konto_id == u["konto"])
        rows = conn.execute(select(dokument).where(or_(*bedingung), dokument.c.status == "freigegeben",
                                                   dokument.c.id.not_in(gesehen))).mappings().all()
        for d in rows:
            _abruf(conn, u, d, "gelesen")
    return JSONResponse({"ok": True, "anzahl": len(rows)})


@braucht_login()
async def unterlage_abrufen(request, u):
    did = int(request.path_params["id"])
    runter = request.query_params.get("download") == "1"
    with engine().begin() as conn:
        d = _dok_zugriff(conn, u, did)
        inhalt = await asyncio.to_thread(ablage.lesen, d["datei"])
        _abruf(conn, u, d, "herunterladen" if runter else "ansehen")
    name = d["dateiname"]
    return Response(inhalt, media_type=unterlagen.typ(name), headers={
        "Content-Disposition": disposition("attachment" if runter else "inline", name),
        "Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"})


@braucht_login()
async def ich_unterlagen_zip(request, u):
    import zipfile
    if not u.get("ma_id"):
        raise Fehler("Keine Unterlagen")
    buf = io.BytesIO()
    with engine().begin() as conn:
        rows = conn.execute(select(dokument).where(dokument.c.ma_id == u["ma_id"],
                                                   dokument.c.status == "freigegeben")).mappings().all()
        namen = set()
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
            for d in rows:
                n = f"{unterlagen.ARTEN.get(d['art'], 'Sonstiges')}/{d['dateiname']}"
                while n in namen:
                    n = n.replace(".", "_.", 1)
                namen.add(n)
                z.writestr(n, ablage.lesen(d["datei"]))
                _abruf(conn, u, d, "zip")
        log(conn, u["id"], "unterlagen_zip", anzahl=len(rows))
    return Response(buf.getvalue(), media_type="application/zip", headers={
        "Content-Disposition": 'attachment; filename="Meine_Unterlagen.zip"', "Cache-Control": "no-store"})


@braucht_login()
async def ich_zugang(request, u):
    """Mitarbeiter ändert seine E-Mail-Adresse (Benachrichtigungen, Anmeldung) und/oder die private Adresse."""
    d = await request.json()
    werte = {}
    if "email" in d:
        e = str(d.get("email") or "").strip()
        if not e:
            raise Fehler("Bitte eine E-Mail-Adresse angeben – dorthin gehen die Benachrichtigungen")
        werte["email"] = e
    if "email_privat" in d:
        werte["email_privat"] = str(d.get("email_privat") or "").strip() or None
    for a in werte.values():
        if a and ("@" not in a or " " in a or len(a) > 200):
            raise Fehler(f"Ungültige E-Mail-Adresse: {a}")
    with engine().begin() as conn:
        alt = conn.execute(select(konto).where(konto.c.id == u["konto"])).mappings().first()
        if "email" in werte and conn.execute(select(konto.c.id).where(
                or_(func.lower(konto.c.email) == werte["email"].lower(), konto.c.benutzer == werte["email"].lower()),
                konto.c.id != u["konto"])).first():
            raise Fehler("Diese E-Mail-Adresse gehört schon zu einem anderen Zugang")
        werte = {k: v for k, v in werte.items() if v != alt[k]}
        if werte:
            conn.execute(update(konto).where(konto.c.id == u["konto"]).values(**werte))
            for k, v in werte.items():
                log(conn, u["id"], k + "_geaendert", alt=alt[k], neu=v)
    return JSONResponse({"ok": True, "geaendert": bool(werte)})


# ----------------------------------------------------------------- Unterlagen (Leitung)
@braucht_login(leitung=True)
async def l_unterlagen(request, u):
    p = request.query_params
    with engine().connect() as conn:
        q = select(dokument, mitarbeiter.c.name.label("ma_name")).select_from(
            dokument.outerjoin(mitarbeiter, mitarbeiter.c.id == dokument.c.ma_id))
        if p.get("status") == "entwurf":
            q = q.where(dokument.c.status == "entwurf")
        else:
            q = q.where(dokument.c.status.in_(("freigegeben", "ersetzt")))
        if p.get("ma_id"):
            q = q.where(dokument.c.ma_id == int(p["ma_id"]))
        rows = conn.execute(q.order_by(dokument.c.erstellt.desc(), dokument.c.id).limit(500)).mappings().all()
        ids = [r["id"] for r in rows]
        abrufe = {}
        if ids:
            for r in conn.execute(select(dokument_abruf.c.dokument_id, func.min(dokument_abruf.c.zeit))
                                  .where(dokument_abruf.c.dokument_id.in_(ids), dokument_abruf.c.eigener.is_(True))
                                  .group_by(dokument_abruf.c.dokument_id)):
                abrufe[r[0]] = r[1]
    out = []
    for r in rows:
        j = _dok_json(r)
        j.update(ma_id=r["ma_id"], ma_name=r["ma_name"] or ("Revierleiter + Leitung" if r["art"] == "gesamtplan"
                                                              else ""),
                 hinweis=r["hinweis"] or "", quelle=r["quelle"], stapel=r["stapel"],
                 erster_abruf=iso(abrufe.get(r["id"])) if r["id"] in abrufe else None)
        out.append(j)
    return JSONResponse({"dokumente": out, "arten": unterlagen.ARTEN, "hochladbar": unterlagen.HOCHLADBAR,
                         "ablage": ablage.aktiv(), "eingang": {"unterlagen": config.NC_ORDNER_UNTERLAGEN_EINGANG,
                                                                "nextcloud": nextcloud.aktiv()}})


@braucht_login(leitung=True)
async def l_unterlagen_hochladen(request, u):
    form = await request.form(max_files=200, max_part_size=config.MAX_UPLOAD_MB * 1024 * 1024)
    art = form.get("art") or "lohnabrechnung"
    if art not in unterlagen.HOCHLADBAR:
        raise Fehler("Unbekannte Dokumentart")
    ma_id = int(form["ma_id"]) if form.get("ma_id") else None
    zeitraum = form.get("zeitraum") or None
    if zeitraum and not re.fullmatch(r"20\d\d-(0[1-9]|1[0-2])", zeitraum):
        raise Fehler("Zeitraum bitte als JJJJ-MM")
    dateien = [f for f in form.getlist("dateien") if hasattr(f, "read")]
    if not dateien:
        raise Fehler("Keine Datei ausgewählt")
    ids = []
    with engine().begin() as conn:
        if ma_id:
            ma_laden(conn, ma_id)
        for f in dateien:
            inhalt = await f.read()
            unterlagen.pruefen(inhalt, f.filename)
            if art in unterlagen.SAMMEL and not ma_id and unterlagen.endung(f.filename) == ".pdf":
                ids += await asyncio.to_thread(unterlagen.lohn_sammel, conn, inhalt, f.filename, u["name"],
                                               art=art)
            else:
                zr = zeitraum or unterlagen.zeitraum_aus_text(f.filename)
                titel = form.get("titel") or (None if art in unterlagen.SAMMEL else
                                              re.sub(r"\.[^.]+$", "", f.filename)[:200])
                ids.append(unterlagen.anlegen(conn, inhalt, ma_id=ma_id, art=art, zeitraum=zr, titel=titel,
                                              dateiname=f.filename, wer=u["name"], hinweis=f.filename,
                                              doppelt_pruefen=True))
        doppelt = ids.count(None)
        ids = [i for i in ids if i]
        log(conn, u["id"], "unterlagen_hochgeladen", art=art, anzahl=len(ids), doppelt=doppelt)
    return JSONResponse({"ok": True, "ids": ids, "doppelt": doppelt})


@braucht_login(leitung=True)
async def l_unterlagen_doppelte(request, u):
    """GET: wie viele Doppelte gibt es? POST: Doppelte löschen (eins bleibt, Abrufe wandern mit)."""
    if request.method == "GET":
        with engine().connect() as conn:
            g = await asyncio.to_thread(unterlagen.doppelte_finden, conn)
        return JSONResponse({"anzahl": sum(len(w) for _, w in g)})
    with engine().begin() as conn:
        n, dateien = await asyncio.to_thread(unterlagen.doppelte_entfernen, conn, u["id"])
    for datei in dateien:   # Ablage erst nach erfolgreicher DB-Änderung aufräumen
        try:
            ablage.loeschen(datei)
        except Exception as e:
            L.warning("Ablage löschen %s: %s", datei, e)
    return JSONResponse({"ok": True, "anzahl": n})


@braucht_login(leitung=True)
async def l_unterlage_aendern(request, u):
    did = int(request.path_params["id"])
    d = await request.json()
    with engine().begin() as conn:
        alt = conn.execute(select(dokument).where(dokument.c.id == did)).mappings().first()
        if not alt or alt["status"] != "entwurf":
            raise Fehler("Nur Entwürfe können geändert werden")
        werte = {}
        if "ma_id" in d:
            werte["ma_id"] = int(d["ma_id"]) if d["ma_id"] else None
            if werte["ma_id"]:
                ma_laden(conn, werte["ma_id"])
        if d.get("art"):
            if d["art"] not in unterlagen.HOCHLADBAR:
                raise Fehler("Unbekannte Dokumentart")
            werte["art"] = d["art"]
        if "zeitraum" in d:
            z = d["zeitraum"] or None
            if z and not re.fullmatch(r"20\d\d-(0[1-9]|1[0-2])", z):
                raise Fehler("Zeitraum bitte als JJJJ-MM")
            werte["zeitraum"] = z
        if d.get("titel"):
            werte["titel"] = str(d["titel"])[:200]
        neu = {**alt, **werte}
        if "titel" not in werte and alt["titel"] == unterlagen.titel_vorschlag(alt["art"], alt["zeitraum"]):
            werte["titel"] = unterlagen.titel_vorschlag(neu["art"], neu["zeitraum"])
        name = conn.execute(select(mitarbeiter.c.name).where(mitarbeiter.c.id == neu["ma_id"])).scalar() \
            if neu["ma_id"] else ""
        werte["dateiname"] = unterlagen.download_name(neu["art"], neu["zeitraum"], name, alt["dateiname"])
        conn.execute(update(dokument).where(dokument.c.id == did).values(**werte))
    return JSONResponse({"ok": True})


def _freigabe_benachrichtigen(liste):
    """Mail „Neue Lohnabrechnung 11/2026 verfügbar“ (ohne Anhang) + optionale Archivkopie."""
    je_ma = {}
    for d, ma in liste:
        je_ma.setdefault(ma["id"], (ma, []))[1].append(d)
    with engine().connect() as conn:
        for ma_id, (ma, docs) in je_ma.items():
            for d in docs:
                if config.NC_ORDNER_ARCHIV:
                    try:
                        unterlagen.archiv_kopie(d, ablage.lesen(d["datei"]), ma["name"])
                    except Exception as e:
                        L.warning("Archiv: %s", e)
            if unterlagen.ist_gesperrt(ma) or not mail.aktiv():
                continue
            an = unterlagen.mail_adressen(conn, ma_id, privat_zuerst=unterlagen.ist_ehemalig(ma))
            if not an:
                continue
            titel = docs[0]["titel"] if len(docs) == 1 else f"{len(docs)} neue Unterlagen"
            text = (f"Hallo {ma['name']},\n\nim {config.FIRMA}-Portal liegt für dich bereit: "
                    + ", ".join(d["titel"] for d in docs) + f".\n\nAnsehen und herunterladen unter „Unterlagen“: "
                    f"{config.BASE_URL}/\n\n(Aus Datenschutzgründen hängt das Dokument nicht an dieser Mail.)")
            try:
                mail.senden(an, f"{config.FIRMA}-Portal: Neue {titel} verfügbar" if len(docs) == 1 else
                            f"{config.FIRMA}-Portal: {titel} verfügbar", text)
            except Exception as e:
                L.warning("Mail Unterlagen an %s: %s", ma["name"], e)


@braucht_login(leitung=True)
async def l_unterlagen_freigeben(request, u):
    d = await request.json()
    ids = [int(x) for x in d.get("ids") or []]
    with engine().begin() as conn:
        liste, hinweise = unterlagen.freigeben(conn, ids, u["name"])
    if liste:
        asyncio.create_task(im_hintergrund(_freigabe_benachrichtigen, liste))
    return JSONResponse({"ok": True, "anzahl": len(liste), "hinweise": hinweise, "mail": mail.aktiv()})


@braucht_login(leitung=True)
async def l_unterlage_loeschen(request, u):
    did = int(request.path_params["id"])
    with engine().begin() as conn:
        d = conn.execute(select(dokument).where(dokument.c.id == did)).mappings().first()
        if not d or d["status"] == "geloescht":
            raise Fehler("Dokument nicht gefunden")
        if d["datei"]:
            ablage.loeschen(d["datei"])
        conn.execute(update(dokument).where(dokument.c.id == did).values(status="geloescht", datei=None))
        log(conn, u["id"], "unterlage_geloescht", id=did, ma=d["ma_id"], art=d["art"], titel=d["titel"],
            war=d["status"])
    return JSONResponse({"ok": True})


@braucht_login(leitung=True)
async def l_unterlage_abrufe(request, u):
    did = int(request.path_params["id"])
    with engine().connect() as conn:
        rows = conn.execute(select(dokument_abruf).where(dokument_abruf.c.dokument_id == did)
                            .order_by(dokument_abruf.c.zeit.desc())).mappings().all()
    return JSONResponse([{"zeit": iso(r["zeit"]), "wer": r["wer"], "eigener": r["eigener"], "art": r["art"]}
                         for r in rows])


@braucht_login(leitung=True)
async def l_eingang_pruefen(request, u):
    if not nextcloud.aktiv():
        raise Fehler("Nextcloud-Dienstkonto ist nicht eingerichtet")
    n = await asyncio.to_thread(_eingaenge)
    return JSONResponse({"ok": True, **n})


def _eingaenge():
    out = {"eingang": 0, "plaene": 0}
    if not (nextcloud.aktiv() and ablage.aktiv()):
        return out
    with engine().begin() as conn:
        try:
            out["eingang"] = unterlagen.eingang_einlesen(conn)
        except Exception as e:
            L.warning("Eingangsordner: %s", e)
    with engine().begin() as conn:
        try:   # in der Planung veröffentlicht → PDFs ablegen (danach liest plaene_einlesen sie ein)
            plan_veroeffentlichen.pdfs_erzeugen(conn, dienstplan.laden(max_alter=0))
        except Exception as e:
            L.warning("Dienstplan veröffentlichen: %s", e)
    with engine().begin() as conn:
        try:
            out["plaene"] = unterlagen.plaene_einlesen(conn)
        except Exception as e:
            L.warning("Dienstpläne: %s", e)
    with engine().begin() as conn:
        try:
            plan_veroeffentlichen.mails_senden(conn, dienstplan.laden())
        except Exception as e:
            L.warning("Dienstplan-Mails: %s", e)
    return out


@braucht_login(leitung=True)
async def l_aufbewahrung(request, u):
    """Unterlagen Ausgeschiedener, deren Aufbewahrungsfrist abgelaufen ist (Löschen nur von Hand)."""
    grenze = unterlagen.heute().replace(year=unterlagen.heute().year - config.AUFBEWAHRUNG_JAHRE)
    with engine().connect() as conn:
        rows = conn.execute(select(dokument, mitarbeiter.c.name.label("ma_name"), mitarbeiter.c.austritt).select_from(
            dokument.join(mitarbeiter, mitarbeiter.c.id == dokument.c.ma_id)).where(
            mitarbeiter.c.austritt.is_not(None), mitarbeiter.c.austritt < grenze,
            dokument.c.status.in_(("freigegeben", "ersetzt")))).mappings().all()
    faellig = [r for r in rows if (r["zeitraum"] or iso(r["erstellt"])[:7]) < f"{grenze:%Y-%m}"]
    return JSONResponse({"jahre": config.AUFBEWAHRUNG_JAHRE, "dokumente": [
        {**_dok_json(r), "ma_name": r["ma_name"], "austritt": r["austritt"].isoformat()} for r in faellig]})


# ----------------------------------------------------------------- Unterweisung
def _uw_json(conn, ma):
    s = unterweisung.stand(conn, ma)
    if not s:
        return {"aktiv": False}
    lauf, letzte = s["lauf"], s["letzte"]
    return {"aktiv": True, "offen": s["offen"], "faellig": s["faellig"].isoformat(), "ueberfaellig": s["ueberfaellig"],
            "dauer": unterweisung.DAUER_MIN, "fragen": len(unterweisung.FRAGEN_SAETZE[0]),
            "noetig": unterweisung.PUNKTE_NOETIG, "gesamt": unterweisung.PUNKTE_GESAMT, "erklaerung": unterweisung.ERKLAERUNG,
            "eingestempelt": unterweisung.zaehlt(conn, ma["id"]), "begonnen": bool(lauf),
            "bestanden": bool(lauf and lauf["bestanden"]), "gelesen": list((lauf["gelesen"] or {})) if lauf else [],
            "kapitel": [{"id": k["id"], "titel": k["titel"], "text": k["text"]} for k in unterweisung.KAPITEL],
            "letzte": {"am": iso(letzte["abgeschlossen"]), "dokument_id": letzte["dokument_id"],
                       "gespraech": bool(letzte["gespraech_am"])} if letzte else None}


@braucht_login()
async def ich_unterweisung(request, u):
    with engine().connect() as conn:
        return JSONResponse(_uw_json(conn, eigener_ma(conn, u)))


@braucht_login()
async def ich_unterweisung_schritt(request, u):
    """start | ende | puls | kapitel | fragen | test | abschluss. Antwort {"gestoppt": true} = es läuft keine
    Arbeitszeit mehr (Leerlauf oder ausgestempelt), die App bietet dann „Weiter“ an."""
    schritt, d = request.path_params["schritt"], await request.json()
    betreff = text = ""   # Nachricht an die Leitung
    with engine().begin() as conn:
        ma = eigener_ma(conn, u)
        if schritt == "start":
            return JSONResponse({"gestempelt": unterweisung.starten(conn, ma), **_uw_json(conn, ma)})
        if schritt == "ende":
            return JSONResponse({"gestempelt": unterweisung.beenden(conn, ma, unterweisung.begonnen(conn, ma["id"]))})
        lauf = unterweisung.laufend(conn, ma)
        if not lauf:
            return JSONResponse({"gestoppt": True})
        r = {"ok": True}
        if schritt == "kapitel":
            unterweisung.kapitel_gelesen(conn, lauf, d.get("id"))
        elif schritt == "fragen":
            r = {"fragen": unterweisung.fragen_gemischt(conn, ma["id"])}
        elif schritt == "test":
            r = unterweisung.auswerten(conn, ma, lauf, d.get("antworten"))
            if not r["bestanden"]:
                betreff = f"Unterweisung nicht bestanden: {ma['name']}"
                text = (f"{ma['name']} hat den Test der Unterweisung nicht bestanden: {r['punkte']} von {r['gesamt']} "
                        f"Punkten, nötig sind {r['noetig']} (Versuch {r['versuch']}). Der Test muss wiederholt werden."
                        f"\n\nFalsch beantwortet:\n" + "\n".join(f"- {f['frage']}" for f in r["falsch"]))
        elif schritt == "abschluss":
            frage = str(d.get("rueckfrage") or "").strip()[:1000]
            r = {"gestempelt": unterweisung.abschliessen(conn, ma, lauf, frage)}
            if frage:
                betreff = f"Unterweisung: Rückfrage von {ma['name']}"
                text = f"{ma['name']} hat zur Unterweisung eine Rückfrage:\n\n{frage}\n\nBitte im Gespräch klären."
        elif schritt != "puls":
            raise Fehler("Unbekannter Schritt")
    if betreff and mail.aktiv() and config.MAIL_ANTRAEGE:
        asyncio.create_task(im_hintergrund(mail.senden, config.MAIL_ANTRAEGE, betreff,
                                           f"{text}\n\nStand: {config.BASE_URL}/leitung"))
    return JSONResponse(r)


@braucht_login(leitung=True)
async def l_unterweisung(request, u):
    with engine().connect() as conn:
        f = unterweisung.freigabe(conn)
        return JSONResponse({
            "freigabe": {"start": f["start"].isoformat(), "frist": f["frist"].isoformat(), "von": f["von"]} if f else None,
            "fassung": unterweisung.FASSUNG, "kapitel": unterweisung.KAPITEL, "fragen": unterweisung.FRAGEN_SAETZE,
            "noetig": unterweisung.PUNKTE_NOETIG, "gesamt": unterweisung.PUNKTE_GESAMT,
            "name": u["name"], "liste": unterweisung.uebersicht(conn)})


@braucht_login(leitung=True)
async def l_unterweisung_freigeben(request, u):
    d = await request.json()
    with engine().begin() as conn:
        unterweisung.freigeben(conn, datum(d.get("start")), datum(d.get("frist")), u["id"])
    return JSONResponse({"ok": True})


@braucht_login(leitung=True)
async def l_unterweisung_teilnahme(request, u):
    d = await request.json()
    with engine().begin() as conn:
        unterweisung.teilnahme(conn, ma_laden(conn, d.get("ma_id") or 0)["id"], d.get("pflicht") is True, u["id"])
    return JSONResponse({"ok": True})


@braucht_login(leitung=True)
async def l_unterweisung_gespraech(request, u):
    d = await request.json()
    with engine().begin() as conn:
        did = unterweisung.gespraech(conn, request.path_params["id"], datum(d.get("datum")), str(d.get("von") or ""),
                                     str(d.get("notiz") or ""), u["name"])
        dok = conn.execute(select(dokument, mitarbeiter.c.name.label("ma_name")).join(
            mitarbeiter, mitarbeiter.c.id == dokument.c.ma_id).where(dokument.c.id == did)).mappings().first()
    asyncio.create_task(im_hintergrund(unterlagen.archiv_kopie, dok, ablage.lesen(dok["datei"]), dok["ma_name"]))
    return JSONResponse({"dokument_id": did})


# ----------------------------------------------------------------- Info (früher „Schwarzes Brett“ / „Informationen“)
@braucht_login()
async def brett_liste(request, u):
    nur_aktive(u)
    with engine().begin() as conn:
        rows = brett.liste(conn, u, alle=u["rolle"] in brett.SCHREIBEN and request.query_params.get("alle") == "1")
    for r in rows:
        r["erstellt"] = iso(r["erstellt"])
        r["bis"] = r["bis"].isoformat() if r["bis"] else None
    return JSONResponse({"mitteilungen": rows, "darf_schreiben": u["rolle"] in brett.SCHREIBEN,
                         "mail": mail.aktiv()})


async def _brett_dateien(form, ab_nr=0):
    """Dateien „anhang“ (+ „beschreibung“) aus dem Formular prüfen und in der Ablage speichern."""
    dateien = [f for f in form.getlist("anhang") if hasattr(f, "read") and f.filename]
    beschreibungen = [str(b or "").strip() for b in form.getlist("beschreibung")]
    anhaenge = []
    for i, f in enumerate(dateien):
        inhalt = await f.read()
        unterlagen.pruefen(inhalt, f.filename)
        anhaenge.append((inhalt, f.filename, beschreibungen[i] if i < len(beschreibungen) else ""))
    gespeichert = []
    try:
        for nr, (inhalt, name, beschr) in enumerate(anhaenge, start=ab_nr):
            gespeichert.append({"datei": ablage.speichern(inhalt), "name": name[:200], "typ": unterlagen.typ(name),
                                "beschreibung": beschr[:300], "nr": nr})
    except Exception:
        for g in gespeichert:
            ablage.loeschen(g["datei"])
        raise
    return gespeichert


def _anhang_zahl(conn, m):
    n = conn.execute(select(func.count()).select_from(mitteilung_anhang).where(
        mitteilung_anhang.c.mitteilung_id == m["id"])).scalar() or 0
    return n + (1 if m["anhang"] else 0)


@braucht_login()
async def brett_neu(request, u):
    nur_aktive(u)
    if u["rolle"] not in brett.SCHREIBEN:
        raise Fehler("Infos veröffentlicht nur die Leitung")
    form = await request.form(max_files=MAX_ANHAENGE, max_part_size=config.MAX_UPLOAD_MB * 1024 * 1024)
    titel = str(form.get("titel") or "").strip()
    if not titel:
        raise Fehler("Bitte einen Titel angeben")
    werte = {"titel": titel[:200], "text": str(form.get("text") or "")[:20000], "von_konto": u["konto"],
             "von_name": u["name"], "erstellt": now_utc(), "angeheftet": form.get("angeheftet") == "1",
             "bis": brett.datum(form.get("bis")), "bestaetigen": form.get("bestaetigen") == "1", "geloescht": False}
    gespeichert = await _brett_dateien(form)
    with engine().begin() as conn:
        mid = conn.execute(insert(brett.mitteilung).values(**werte)).inserted_primary_key[0]
        for g in gespeichert:
            conn.execute(insert(mitteilung_anhang).values(mitteilung_id=mid, **g))
        log(conn, u["id"], "mitteilung", id=mid, titel=titel, anhaenge=len(gespeichert))
        an = [e["email"] for e in brett.empfaenger(conn) if e["email"] and e["konto_id"] != u["konto"]]
    if form.get("mail") == "1" and an and mail.aktiv():
        text = (f"Neue Info im {config.FIRMA}-Portal von {u['name']}:\n\n{titel}\n\n{werte['text'][:3000]}"
                + ("\n\nBitte im Portal als gelesen bestätigen." if werte["bestaetigen"] else "")
                + f"\n\n{config.BASE_URL}/")
        asyncio.create_task(im_hintergrund(mail.senden, an, f"{config.FIRMA}-Portal: {titel}", text))
    return JSONResponse({"ok": True, "id": mid})


@braucht_login()
async def brett_bestaetigen(request, u):
    nur_aktive(u)
    mid = int(request.path_params["id"])
    with engine().begin() as conn:
        if not conn.execute(select(brett.mitteilung.c.id).where(brett.mitteilung.c.id == mid)).first():
            raise Fehler("Mitteilung nicht gefunden")
        brett.bestaetigen(conn, mid, u["konto"])
    return JSONResponse({"ok": True})


def _mitteilung_verwalten(conn, u, mid):
    m = conn.execute(select(brett.mitteilung).where(brett.mitteilung.c.id == mid)).mappings().first()
    if not m or m["geloescht"]:
        raise Fehler("Mitteilung nicht gefunden")
    if not (u["leitung"] or (u["rolle"] == "revierleiter" and m["von_konto"] == u["konto"])):
        raise Fehler("Nur der Verfasser oder die Leitung")
    return m


@braucht_login()
async def brett_aendern(request, u):
    nur_aktive(u)
    mid = int(request.path_params["id"])
    d = await request.json()
    entfernen = []
    with engine().begin() as conn:
        m = _mitteilung_verwalten(conn, u, mid)
        if d.get("loeschen"):
            if m["anhang"]:
                ablage.loeschen(m["anhang"])
            for a in conn.execute(select(mitteilung_anhang.c.datei).where(mitteilung_anhang.c.mitteilung_id == mid)):
                ablage.loeschen(a[0])
            conn.execute(delete(mitteilung_anhang).where(mitteilung_anhang.c.mitteilung_id == mid))
            conn.execute(update(brett.mitteilung).where(brett.mitteilung.c.id == mid).values(geloescht=True,
                                                                                                anhang=None))
            log(conn, u["id"], "mitteilung_geloescht", id=mid)
        elif "anhaenge_entfernen" in d:
            # einzelne oder mehrere Anhänge entfernen; id 0 = der einzelne Anhang alter Einträge
            ids = {int(x) for x in (d.get("anhaenge_entfernen") or []) if str(x).lstrip("-").isdigit()}
            weg = []
            if 0 in ids and m["anhang"]:
                weg.append(m["anhang"])
                conn.execute(update(brett.mitteilung).where(brett.mitteilung.c.id == mid)
                             .values(anhang=None, anhang_name=None, anhang_typ=None))
            rows = conn.execute(select(mitteilung_anhang.c.id, mitteilung_anhang.c.datei).where(
                mitteilung_anhang.c.mitteilung_id == mid, mitteilung_anhang.c.id.in_(ids - {0}))).all()
            if rows:
                conn.execute(delete(mitteilung_anhang).where(mitteilung_anhang.c.id.in_([r[0] for r in rows])))
            weg += [r[1] for r in rows]
            if not weg:
                raise Fehler("Kein passender Anhang")
            log(conn, u["id"], "mitteilung_anhang_entfernt", id=mid, anzahl=len(weg))
            entfernen += weg   # Dateien erst nach erfolgreicher Änderung löschen
        elif "angeheftet" in d:
            conn.execute(update(brett.mitteilung).where(brett.mitteilung.c.id == mid)
                         .values(angeheftet=bool(d["angeheftet"])))
    for datei in entfernen:
        ablage.loeschen(datei)
    return JSONResponse({"ok": True})


@braucht_login()
async def brett_anhaenge_neu(request, u):
    """Weitere Dateien zu einer bestehenden Info hinzufügen (höchstens MAX_ANHAENGE insgesamt)."""
    nur_aktive(u)
    mid = int(request.path_params["id"])
    with engine().connect() as conn:   # erst die Berechtigung, dann die Dateien annehmen
        _mitteilung_verwalten(conn, u, mid)
    form = await request.form(max_files=MAX_ANHAENGE, max_part_size=config.MAX_UPLOAD_MB * 1024 * 1024)
    if not [f for f in form.getlist("anhang") if hasattr(f, "read") and f.filename]:
        raise Fehler("Bitte Dateien auswählen")
    with engine().connect() as conn:
        m = _mitteilung_verwalten(conn, u, mid)
        vorher = _anhang_zahl(conn, m)
        nr = (conn.execute(select(func.max(mitteilung_anhang.c.nr)).where(
            mitteilung_anhang.c.mitteilung_id == mid)).scalar() or 0) + 1
    if vorher + len([f for f in form.getlist("anhang") if hasattr(f, "read") and f.filename]) > MAX_ANHAENGE:
        raise Fehler(f"Höchstens {MAX_ANHAENGE} Dateien je Info (bisher {vorher})")
    gespeichert = await _brett_dateien(form, nr)
    try:
        with engine().begin() as conn:
            _mitteilung_verwalten(conn, u, mid)
            for g in gespeichert:
                conn.execute(insert(mitteilung_anhang).values(mitteilung_id=mid, **g))
            log(conn, u["id"], "mitteilung_anhang_neu", id=mid, anzahl=len(gespeichert))
    except Exception:
        for g in gespeichert:
            ablage.loeschen(g["datei"])
        raise
    return JSONResponse({"ok": True, "anzahl": len(gespeichert)})


@braucht_login()
async def brett_stand(request, u):
    nur_aktive(u)
    mid = int(request.path_params["id"])
    with engine().connect() as conn:
        _mitteilung_verwalten(conn, u, mid)
        rows = brett.stand(conn, mid)
    return JSONResponse([{"name": r["name"], "gelesen": iso(r["gelesen"]), "bestaetigt": iso(r["bestaetigt"])}
                         for r in rows])


@braucht_login()
async def brett_anhang(request, u):
    """/api/brett/{id}/anhang (einzelner Anhang alter Einträge) oder /api/brett/{id}/anhang/{aid}."""
    nur_aktive(u)
    mid, aid = int(request.path_params["id"]), int(request.path_params.get("aid", 0))
    with engine().connect() as conn:
        m = conn.execute(select(brett.mitteilung).where(brett.mitteilung.c.id == mid)).mappings().first()
        if not m or m["geloescht"]:
            raise Fehler("Kein Anhang")
        if aid:
            a = conn.execute(select(mitteilung_anhang).where(mitteilung_anhang.c.id == aid,
                                                             mitteilung_anhang.c.mitteilung_id == mid)
                             ).mappings().first()
            if not a:
                raise Fehler("Kein Anhang")
            datei, name, typ = a["datei"], a["name"], a["typ"]
        elif m["anhang"]:
            datei, name, typ = m["anhang"], m["anhang_name"], m["anhang_typ"]
        else:
            raise Fehler("Kein Anhang")
    inhalt = await asyncio.to_thread(ablage.lesen, datei)
    return Response(inhalt, media_type=typ or "application/octet-stream", headers={
        "Content-Disposition": disposition("attachment" if request.query_params.get("download") else "inline", name),
        "Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"})


# ----------------------------------------------------------------- Hintergrund: Erinnerungen, Aufräumen
def _wartung():
    from .db import erinnerung
    jetzt = now_utc()
    daten = dienstplan.laden()
    with engine().begin() as conn:
        mas = conn.execute(select(mitarbeiter).where(mitarbeiter.c.aktiv.is_not(False))).mappings().all()
        for ma in mas:
            letzte = logik.letzte_buchung(conn, ma["id"])
            if logik.zustand(letzte) == "aus":
                continue
            start = logik.schicht_start(conn, ma["id"])
            if not start or conn.execute(select(erinnerung).where(erinnerung.c.buchung_id == start["id"])).first():
                continue
            lokal = start["zeit"].astimezone(TZ).replace(tzinfo=None)
            ende = None
            for d in (lokal.date() - dt.timedelta(days=1), lokal.date()):
                for e in dienstplan.eintraege(daten, ma["dienstplan_id"], d):
                    if e["start"] and e["start"] - dt.timedelta(hours=3) <= lokal <= e["ende"]:
                        # bei zwei passenden Diensten zählt das spätere Ende (keine zu frühe Erinnerung)
                        ende = max(ende or e["ende"].replace(tzinfo=TZ), e["ende"].replace(tzinfo=TZ))
            grenze = (ende + dt.timedelta(minutes=config.ERINNERUNG_NACH_MIN)) if ende else \
                start["zeit"] + dt.timedelta(hours=11)
            if jetzt >= grenze:
                fertig, ok, weg = _erinnern(
                    ma_emails(conn, ma["id"]), f"{config.FIRMA}-Portal: Hast du vergessen auszustempeln?",
                    f"Hallo {ma['name']},\n\ndu bist seit {lokal:%d.%m. %H:%M} Uhr eingestempelt."
                    f"\n\nAusstempeln: {config.BASE_URL}/\n\nFalls du pünktlich zum Dienstende gegangen bist, "
                    f"übernimmt dieser Link die Dienstplan-Zeit sofort (ohne Bestätigung): "
                    f"{config.BASE_URL}/?plan=gehen\n\nSonst trage bitte im Portal unter "
                    f"„Mein Monat“ → „Ändern“ die richtige Zeit ein (die Leitung bestätigt sie).")
                if fertig:
                    conn.execute(insert(erinnerung).values(buchung_id=start["id"], am=jetzt))
                    log(conn, "system", "erinnerung", ma=ma["id"], gesendet=ok)
                if weg:
                    break
        # Standortdaten nach Frist löschen
        frist = jetzt - dt.timedelta(days=config.STANDORT_LOESCHEN_NACH_TAGEN)
        conn.execute(update(buchung).where(buchung.c.zeit < frist, buchung.c.lat.is_not(None))
                     .values(lat=None, lon=None, genauigkeit=None, adresse=None))
    _stempel_erinnern(daten)
    _austritt_erinnern()
    _urlaub_erinnern()
    _eingaenge()
    for nachholen in (_mails_nachsenden, _antraege_nachholen, _abschluss_nachholen):
        try:
            nachholen()
        except Exception as e:
            L.warning("%s: %s", nachholen.__name__, e)
    try:   # Unterweisung: vergessene Zeiten beenden, an offene erinnern
        with engine().begin() as conn:
            unterweisung.leerlauf_beenden(conn)
        with engine().begin() as conn:
            mails = unterweisung.erinnerungen(conn, ma_emails) if mail.aktiv() else []
        _mails_senden(mails)
    except Exception as e:
        L.warning("Unterweisung: %s", e)
    try:   # Krank im Dienstplan eingetragen → Vertretung suchen
        with engine().begin() as conn:
            mails = vertretung.aus_plan(conn, daten)
        _mails_senden(mails)
    except Exception as e:
        L.warning("Vertretung: %s", e)
    try:   # Änderungswünsche der Planung an genehmigtem Urlaub → Mitarbeiter fragen
        with engine().begin() as conn:
            mails, dateien = urlaub_aenderung.einlesen(conn)
        _mails_senden(mails)
        for pfad in dateien:   # erst löschen, wenn die Anfragen sicher gespeichert sind
            nextcloud.datei_loeschen(pfad)
    except Exception as e:
        L.warning("Urlaub-Änderung: %s", e)
    try:   # Dienste über dem Arbeitszeit-Schnitt → Mitarbeiter fragen
        with engine().begin() as conn:
            mails, dateien = arbeitszeit.einlesen(conn)
        _mails_senden(mails)
        for pfad in dateien:
            nextcloud.datei_loeschen(pfad)
    except Exception as e:
        L.warning("Arbeitszeit-Anfragen: %s", e)
    try:   # Soll/Ist für Dienstplan Wachdienst in die Nextcloud (nur bei Änderungen)
        with engine().begin() as conn:
            soll_ist.ablegen(conn)
    except Exception as e:
        L.warning("Soll/Ist ablegen: %s", e)
    try:
        _export_auto()
    except Exception as e:
        L.warning("Automatischer Export: %s", e)


def export_termine(h):
    """Fällige Export-Termine zum Zeitpunkt h (Ortszeit): [(Jahr, Monat, Schlüssel)]. Ein Termin bleibt fällig, bis er
    erledigt ist (Server war aus → wird nachgeholt), aber nur innerhalb seines Monats."""
    jetzt = (h.day, h.strftime("%H:%M"))
    out = [(h.year, h.month, f"export_auto:{h:%Y-%m}:tag{t}") for t in config.EXPORT_AUTO_TAGE
           if jetzt >= (t, config.EXPORT_AUTO_UHRZEIT)]
    v = config.EXPORT_AUTO_VORMONAT
    if 1 <= v <= 28 and jetzt >= (v, config.EXPORT_AUTO_UHRZEIT):
        j, m = (h.year, h.month - 1) if h.month > 1 else (h.year - 1, 12)
        out.append((j, m, f"export_auto:{j}-{m:02d}:komplett"))
    return out


def _export_auto(h=None):
    """Lohn-Export zu festen Terminen in die Nextcloud und/oder per Mail (je Termin einmal)."""
    ziel_nc, ziel_mail = nextcloud.aktiv(), bool(config.EXPORT_AUTO_MAIL) and mail.aktiv()
    if not (ziel_nc or ziel_mail):
        return
    h = h or dt.datetime.now(TZ)
    for j, m, schluessel in export_termine(h):
        with engine().begin() as conn:   # Fehler → Rollback, dann neuer Versuch beim nächsten Durchlauf
            if not einmal(conn, schluessel):
                continue
            zeilen, _ = logik.monatsbericht(conn, j, m)
            dateien = export.export_dateien(conn, j, m, zeilen)
            komplett = schluessel.endswith("komplett")
            stand = f"{j}-{m:02d}_Stand_{h:%Y-%m-%d}"
            if ziel_nc:
                ordner = f"{config.NC_ORDNER_ZEITERFASSUNG.strip('/')}/Lohn-Export/{stand}"
                for name, inhalt in dateien:
                    nextcloud.datei_hochladen(f"{ordner}/{name}", inhalt, "text/csv")
            if ziel_mail:
                art = "kompletter Monat" if komplett else f"Stand {h:%d.%m.%Y %H:%M} Uhr"
                mail.senden(config.EXPORT_AUTO_MAIL, f"{config.FIRMA}-Portal: Lohn-Export {m:02d}/{j} ({art})",
                            f"Im Anhang der Lohn-Export als CSV: {m:02d}/{j}, {art}.",
                            anhaenge=[(f"Lohn-Export_{stand}.zip", export.zippen(dateien), "application/zip")])
            log(conn, "system", "export_auto", monat=f"{j}-{m:02d}", komplett=komplett, nextcloud=ziel_nc,
                mail=ziel_mail, dateien=len(dateien))


def _stempel_erinnern(daten):
    """Mail, wenn zu einem geplanten Dienst 10 Min nach Beginn (ERINNERUNG_KOMMEN_MIN) noch niemand eingestempelt ist.
    Ausstempeln vergessen: siehe _wartung. Je Dienst nur eine Mail (Tabelle erledigt)."""
    if not daten or not mail.aktiv():
        return
    jetzt = now_utc()
    heute = jetzt.astimezone(TZ).date()
    with engine().begin() as conn:
        for ma in conn.execute(select(mitarbeiter).where(mitarbeiter.c.aktiv.is_not(False),
                                                         mitarbeiter.c.dienstplan_id.is_not(None))).mappings().all():
            for e in dienstplan.eintraege(daten, ma["dienstplan_id"], heute):
                if not (e["start"] and e["ende"]):
                    continue
                start = e["start"].replace(tzinfo=TZ).astimezone(dt.timezone.utc)
                ende = e["ende"].replace(tzinfo=TZ).astimezone(dt.timezone.utc)
                if not (start + dt.timedelta(minutes=config.ERINNERUNG_KOMMEN_MIN) <= jetzt < ende):
                    continue
                key = f"stempel-kommen-{ma['id']}-{start:%Y%m%d%H%M}"
                if conn.execute(select(erledigt.c.schluessel).where(erledigt.c.schluessel == key)).first():
                    continue
                schon = conn.execute(select(buchung.c.id).where(
                    buchung.c.ma_id == ma["id"], buchung.c.storniert.is_not(True), buchung.c.art == "kommen",
                    buchung.c.zeit >= start - dt.timedelta(hours=3))).first()
                if schon or logik.zustand(logik.letzte_buchung(conn, ma["id"])) != "aus" \
                        or logik.abwesenheit_heute(conn, ma["id"], heute):
                    continue   # ist schon da (auch noch vom Vortag), oder abwesend
                fertig, ok, weg = _erinnern(
                    ma_emails(conn, ma["id"]), f"{config.FIRMA}-Portal: Stempeln vergessen?",
                    f"Hallo {ma['name']},\n\nlaut Dienstplan hat dein Dienst um {e['start']:%H:%M} Uhr "
                    f"begonnen, du bist aber nicht eingestempelt.\n\nMit der Dienstplan-Zeit "
                    f"({e['start']:%H:%M} Uhr) einstempeln – gilt sofort, ohne Bestätigung:\n"
                    f"{config.BASE_URL}/?plan=kommen\n\nOder normal stempeln: {config.BASE_URL}/")
                if weg:
                    return
                if fertig:
                    conn.execute(insert(erledigt).values(schluessel=key, am=jetzt))
                    log(conn, "system", "erinnerung_kommen", ma=ma["id"], gesendet=ok)


def _austritt_erinnern():
    """Mails an Ausgeschiedene: beim Austritt, 30 und 7 Tage vor dem Zugriffsende (je einmal)."""
    if not mail.aktiv():
        return
    h = unterlagen.heute()
    with engine().begin() as conn:
        mas = conn.execute(select(mitarbeiter).where(mitarbeiter.c.austritt.is_not(None),
                                                     mitarbeiter.c.zugriff_bis >= h)).mappings().all()
        for ma in mas:
            if not unterlagen.ist_ehemalig(ma):
                continue
            rest = (ma["zugriff_bis"] - h).days
            stufe = "austritt" if rest > 30 else "30" if rest > 7 else "7"
            key = f"austritt:{ma['id']}:{ma['zugriff_bis']}:{stufe}"
            if conn.execute(select(erledigt.c.schluessel).where(erledigt.c.schluessel == key)).first():
                continue
            an = unterlagen.mail_adressen(conn, ma["id"], privat_zuerst=True)
            if not an:
                continue
            text = (f"Hallo {ma['name']},\n\ndein Zugang zum {config.FIRMA}-Portal endet am "
                    f"{ma['zugriff_bis']:%d.%m.%Y}. Bis dahin kannst du unter „Unterlagen“ deine Lohnabrechnungen "
                    f"und Dokumente ansehen und mit „Alle Unterlagen als ZIP herunterladen“ sichern.\n\n"
                    f"{config.BASE_URL}/\n\nDanach ist keine Anmeldung mehr möglich.")
            fertig, ok, weg = _erinnern(an, f"{config.FIRMA}-Portal: Dein Zugang endet am {ma['zugriff_bis']:%d.%m.%Y}", text)
            if weg:
                return
            if fertig:
                einmal(conn, key)
                log(conn, "system", "austritt_erinnerung", ma=ma["id"], stufe=stufe, gesendet=ok)


def _urlaub_erinnern():
    """Mails an Mitarbeiter mit Resturlaub: ab 01.10. („bis Jahresende nehmen“) und ab 01.03. (Übertrag verfällt am
    31.03.) – je einmal im Jahr. Im Portal steht derselbe Hinweis dauerhaft auf der Startseite."""
    if not mail.aktiv():
        return
    h = dt.datetime.now(TZ).date()
    if h.year < config.URLAUB_AB_JAHR or h.month not in (3, 10, 11, 12):
        return
    with engine().begin() as conn:
        mas = conn.execute(select(mitarbeiter).where(mitarbeiter.c.aktiv.is_not(False))).mappings().all()
        for ma in mas:
            if unterlagen.ist_ehemalig(ma) or not ma["urlaub_tage_jahr"]:
                continue
            k = urlaub.konto(conn, ma, h.year, h)
            if not k["hinweis"]:
                continue
            stufe = "maerz" if h.month == 3 else "oktober"
            if (stufe == "maerz") != (k["uebertrag_offen"] > 0):
                continue
            an, key = ma_emails(conn, ma["id"]), f"urlaub:{ma['id']}:{h.year}:{stufe}"
            if not an or conn.execute(select(erledigt.c.schluessel).where(erledigt.c.schluessel == key)).first():
                continue
            fertig, ok, weg = _erinnern(an, f"{config.FIRMA}-Portal: Dein Resturlaub",
                                        f"Hallo {ma['name']},\n\n{k['hinweis']}\n\nUrlaub beantragen: {config.BASE_URL}/")
            if weg:
                return
            if fertig:
                einmal(conn, key)
                log(conn, "system", "urlaub_erinnerung", ma=ma["id"], stufe=stufe, rest=k["rest"], gesendet=ok)


async def wartung_schleife():
    while True:
        await asyncio.sleep(300)
        await im_hintergrund(_wartung)


@contextlib.asynccontextmanager
async def lebenszyklus(app):
    engine()
    if config.SECRET_KEY_UNSICHER:
        L.warning("SECRET_KEY fehlt oder ist der Beispielwert – es gilt ein Zufallswert, nach jedem Neustart müssen sich alle neu anmelden")
    if config.DEV_LOGIN:
        L.warning("DEV_LOGIN ist eingeschaltet – nur zum Testen!")
    task = asyncio.create_task(wartung_schleife())
    yield
    task.cancel()


routes = [
    Route("/", handy_seite), Route("/leitung", leitung_seite),
    Route("/abgemeldet", seite("abgemeldet.html")), Route("/sw.js", sw), Route("/gesund", gesund),
    Route("/auth/login", login), Route("/auth/dev", dev_login, methods=["GET", "POST"]),
    Route("/auth/logout", logout), Route("/api/anmelden", anmelden_api, methods=["POST"]),
    Route("/einladung/{token}", einladung_seite),
    Route("/api/einladung/{token}", einladung_api, methods=["GET", "POST"]),
    Route("/api/ich/passwort", passwort_aendern, methods=["POST"]),
    Route("/api/leitung/konten", l_konten), Route("/api/leitung/konto", l_konto_speichern, methods=["POST"]),
    Route("/api/leitung/konto/{id:int}/link", l_konto_link, methods=["POST"]),
    Route("/datenschutz", datenschutz),
    Route("/api/ich/unterlagen", ich_unterlagen), Route("/api/ich/unterlagen.zip", ich_unterlagen_zip),
    Route("/api/ich/zugang", ich_zugang, methods=["POST"]),
    Route("/api/ich/unterlagen/gelesen", ich_unterlagen_gelesen, methods=["POST"]),
    Route("/api/unterlagen/{id:int}", unterlage_abrufen),
    Route("/api/leitung/unterlagen", l_unterlagen),
    Route("/api/leitung/unterlagen", l_unterlagen_hochladen, methods=["POST"]),
    Route("/api/leitung/unterlagen/freigeben", l_unterlagen_freigeben, methods=["POST"]),
    Route("/api/leitung/unterlagen/eingang", l_eingang_pruefen, methods=["POST"]),
    Route("/api/leitung/unterlagen/aufbewahrung", l_aufbewahrung),
    Route("/api/leitung/unterlagen/doppelte", l_unterlagen_doppelte, methods=["GET", "POST"]),
    Route("/api/leitung/unterlagen/{id:int}", l_unterlage_aendern, methods=["POST"]),
    Route("/api/leitung/unterlagen/{id:int}/loeschen", l_unterlage_loeschen, methods=["POST"]),
    Route("/api/leitung/unterlagen/{id:int}/abrufe", l_unterlage_abrufe),
    Route("/api/brett", brett_liste), Route("/api/brett", brett_neu, methods=["POST"]),
    Route("/api/brett/{id:int}", brett_aendern, methods=["POST"]),
    Route("/api/brett/{id:int}/anhaenge", brett_anhaenge_neu, methods=["POST"]),
    Route("/api/brett/{id:int}/bestaetigen", brett_bestaetigen, methods=["POST"]),
    Route("/api/brett/{id:int}/stand", brett_stand), Route("/api/brett/{id:int}/anhang", brett_anhang),
    Route("/api/brett/{id:int}/anhang/{aid:int}", brett_anhang),
    Route("/api/info", info),
    Route("/api/ich", ich), Route("/api/ich/stempeln", ich_stempeln, methods=["POST"]),
    Route("/api/ich/plan-stempeln", ich_plan_stempeln, methods=["GET", "POST"]),
    Route("/api/ich/monat", ich_monat), Route("/api/adresse", adresse),
    Route("/api/ich/antrag/vorschau", antrag_vorschau), Route("/api/ich/antrag", antrag_stellen, methods=["POST"]),
    Route("/api/ich/antrag/{id:int}/au", antrag_au_nachreichen, methods=["POST"]),
    Route("/api/ich/nachtrag", ich_nachtrag, methods=["POST"]),
    Route("/api/ich/vertretung/{id:int}", ich_vertretung, methods=["POST"]),
    Route("/api/ich/urlaub-aenderung/{id:int}", ich_urlaub_aenderung, methods=["POST"]),
    Route("/api/ich/arbeitszeit/{id:int}", ich_arbeitszeit, methods=["POST"]),
    Route("/api/ich/offener-dienst", ich_offener_dienst, methods=["POST"]),
    Route("/api/ich/offener-dienst/{id:int}/zurueck", ich_offener_dienst_zurueck, methods=["POST"]),
    Route("/api/ich/unterweisung", ich_unterweisung),
    Route("/api/ich/unterweisung/{schritt}", ich_unterweisung_schritt, methods=["POST"]),
    Route("/api/leitung/unterweisung", l_unterweisung),
    Route("/api/leitung/unterweisung/freigeben", l_unterweisung_freigeben, methods=["POST"]),
    Route("/api/leitung/unterweisung/teilnahme", l_unterweisung_teilnahme, methods=["POST"]),
    Route("/api/leitung/unterweisung/{id:int}/gespraech", l_unterweisung_gespraech, methods=["POST"]),
    Route("/api/leitung/dienst-meldungen", l_dienst_meldungen),
    Route("/api/leitung/dienst-meldung/{id:int}", l_dienst_meldung, methods=["POST"]),
    Route("/api/leitung/vertretungen", l_vertretungen),
    Route("/api/ich/nachtrag/{id:int}/zurueckziehen", ich_nachtrag_zurueck, methods=["POST"]),
    Route("/api/leitung/nachtraege", l_nachtraege),
    Route("/api/leitung/nachtrag/{id:int}", l_nachtrag_entscheiden, methods=["POST"]),
    Route("/api/leitung/schicht", l_schicht, methods=["POST"]),
    Route("/api/leitung/urlaub/tage", l_urlaub_tage),
    Route("/api/leitung/urlaub", l_urlaub), Route("/api/leitung/urlaub", l_urlaub_eintragen, methods=["POST"]),
    Route("/api/leitung/urlaub/{id:int}/storno", l_urlaub_storno, methods=["POST"]),
    Route("/api/leitung/anwesenheit", l_anwesenheit), Route("/api/leitung/antraege", l_antraege),
    Route("/api/leitung/antrag/{id:int}", l_antrag_entscheiden, methods=["POST"]),
    Route("/api/leitung/monat", l_monat), Route("/api/leitung/mitarbeiter", l_mitarbeiter),
    Route("/api/leitung/mitarbeiter", l_mitarbeiter_speichern, methods=["POST"]),
    Route("/api/leitung/buchungen", l_buchungen), Route("/api/leitung/buchung", l_buchung_neu, methods=["POST"]),
    Route("/api/leitung/buchung/{id:int}/storno", l_buchung_storno, methods=["POST"]),
    Route("/api/leitung/abschluss", l_abschluss, methods=["POST"]), Route("/api/leitung/export", l_export),
    Route("/api/leitung/pdf", l_pdf), Route("/api/leitung/protokoll", l_protokoll),
    Mount("/static", StaticFiles(directory=STATIC), name="static"),
]

app = Starlette(routes=routes, lifespan=lebenszyklus, middleware=[
    Middleware(Schutz),
    Middleware(SessionMiddleware, secret_key=config.SECRET_KEY, session_cookie="portal-wachdienst",
               max_age=60 * 60 * 24 * config.SITZUNG_TAGE, same_site="lax",
               https_only=config.BASE_URL.startswith("https"))])
