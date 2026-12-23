# -*- coding: utf-8 -*-
"""Portal-Zugänge: Passwörter, Zwei-Faktor (TOTP/Authenticator-App), Einladungslinks.

Kommandozeile (auf dem Server, z. B. für den ersten Leitungs-Zugang):
  docker compose exec app python -m app.konten einladen --name "Max Muster" --benutzer max --email max@firma.de --rolle leitung
  docker compose exec app python -m app.konten liste
  docker compose exec app python -m app.konten zuruecksetzen max
"""
import base64
import datetime as dt
import hashlib
import hmac
import secrets
import struct
import time
import urllib.parse

from sqlalchemy import func, insert, select, update

from . import config
from .db import konto, log, mitarbeiter, now_utc

ROLLEN = {"mitarbeiter": "Mitarbeiter", "revierleiter": "Revierleiter", "leitung": "Leitung"}
MIN_PASSWORT = 10


class KontoFehler(Exception):
    pass


# ----------------------------------------------------------------- Passwörter (scrypt, nur Standardbibliothek)
def passwort_hash(pw):
    salz = secrets.token_bytes(16)
    h = hashlib.scrypt(pw.encode(), salt=salz, n=2 ** 14, r=8, p=1, dklen=32)
    return "scrypt$16384$8$1$" + base64.b64encode(salz).decode() + "$" + base64.b64encode(h).decode()


def passwort_ok(pw, gespeichert):
    try:
        _, n, r, p, salz, h = (gespeichert or "").split("$")
        neu = hashlib.scrypt(pw.encode(), salt=base64.b64decode(salz), n=int(n), r=int(r), p=int(p), dklen=32)
        return hmac.compare_digest(neu, base64.b64decode(h))
    except (ValueError, TypeError):
        return False


def passwort_pruefen(pw, benutzer=""):
    if len(pw or "") < MIN_PASSWORT:
        raise KontoFehler(f"Das Passwort muss mindestens {MIN_PASSWORT} Zeichen lang sein")
    if benutzer and benutzer.lower() in pw.lower():
        raise KontoFehler("Das Passwort darf den Benutzernamen nicht enthalten")


# ----------------------------------------------------------------- Zwei-Faktor (RFC 6238, 30 s, 6 Stellen)
def totp_neu():
    return base64.b32encode(secrets.token_bytes(20)).decode().rstrip("=")


def _hotp(geheim, zaehler):
    key = base64.b32decode(geheim + "=" * (-len(geheim) % 8))
    d = hmac.new(key, struct.pack(">Q", zaehler), hashlib.sha1).digest()
    o = d[-1] & 15
    return f"{(struct.unpack('>I', d[o:o + 4])[0] & 0x7FFFFFFF) % 1000000:06d}"


def totp_code(geheim, t=None):
    return _hotp(geheim, int((time.time() if t is None else t) // 30))


def totp_pruefen(geheim, code, letzter=None, t=None):
    """Gibt den Zeitschritt zurück, wenn der Code passt (±30 s Toleranz), sonst None.
    Ein Code, der schon benutzt wurde (letzter), gilt nicht noch einmal."""
    code = "".join(ch for ch in str(code or "") if ch in "0123456789")
    if len(code) != 6 or not geheim:
        return None
    jetzt = int((time.time() if t is None else t) // 30)
    for z in (jetzt - 1, jetzt, jetzt + 1):
        if hmac.compare_digest(_hotp(geheim, z), code):
            if letzter and str(letzter).isdigit() and z <= int(letzter):
                return None
            return z
    return None


def totp_uri(geheim, benutzer):
    label = urllib.parse.quote(f"{config.FIRMA}-Portal:{benutzer}")
    return (f"otpauth://totp/{label}?secret={geheim}&issuer={urllib.parse.quote(config.FIRMA + '-Portal')}"
            "&algorithm=SHA1&digits=6&period=30")


def qr_svg(text):
    import segno
    # omitsize → viewBox statt fester Größe: lässt sich per CSS skalieren, ohne abgeschnitten zu werden.
    # Schwarz auf Weiß mit Ruhezone (border=4) – das lesen alle Authenticator-Apps zuverlässig.
    return segno.make(text, error="m").svg_inline(scale=1, border=4, dark="#000000", light="#ffffff", omitsize=True)


# ----------------------------------------------------------------- Einladung / Zurücksetzen
def _token_hash(token):
    return hashlib.sha256(token.encode()).hexdigest()


def link(token):
    return f"{config.BASE_URL}/einladung/{token}"


def neuer_link(conn, konto_id):
    """Setzt Passwort und Zwei-Faktor zurück, meldet alle Sitzungen ab und gibt einen neuen Einladungslink zurück."""
    token = secrets.token_urlsafe(32)
    conn.execute(update(konto).where(konto.c.id == konto_id).values(
        token_hash=_token_hash(token), token_bis=now_utc() + dt.timedelta(days=config.EINLADUNG_TAGE),
        pw_hash=None, totp=totp_neu(), letzter_code=None, fehlversuche=0, gesperrt_bis=None,
        version=func.coalesce(konto.c.version, 1) + 1))
    return link(token)


def per_token(conn, token):
    if not token:
        return None
    k = conn.execute(select(konto).where(konto.c.token_hash == _token_hash(token))).mappings().first()
    if not k or not k["aktiv"] or not k["token_bis"]:
        return None
    bis = k["token_bis"] if k["token_bis"].tzinfo else k["token_bis"].replace(tzinfo=dt.timezone.utc)
    return k if bis > now_utc() else None


def einrichten(conn, token, passwort, code):
    """Einladungslink einlösen: Passwort setzen und Authenticator-App bestätigen."""
    k = per_token(conn, token)
    if not k:
        raise KontoFehler("Der Link ist abgelaufen oder ungültig – bitte bei der Leitung einen neuen anfordern")
    passwort_pruefen(passwort, k["benutzer"])
    z = totp_pruefen(k["totp"], code)
    if z is None:
        raise KontoFehler("Der Code aus der Authenticator-App stimmt nicht – Uhrzeit am Handy prüfen und neu versuchen")
    conn.execute(update(konto).where(konto.c.id == k["id"]).values(
        pw_hash=passwort_hash(passwort), token_hash=None, token_bis=None, letzter_code=str(z), fehlversuche=0,
        letzte_anmeldung=now_utc()))
    log(conn, k["benutzer"], "zugang_eingerichtet")
    return conn.execute(select(konto).where(konto.c.id == k["id"])).mappings().first()


def benutzername_ok(b):
    b = (b or "").strip().lower()
    if not b or len(b) > 80 or not all(ch.isalnum() or ch in "._-@" for ch in b):
        raise KontoFehler("Benutzername: nur Buchstaben, Ziffern und . _ - @")
    return b


def anlegen(conn, name, benutzer, email="", rolle="mitarbeiter", ma_id=None, wer="system"):
    benutzer = benutzername_ok(benutzer)
    if rolle not in ROLLEN:
        raise KontoFehler("Unbekannte Rolle")
    if not (name or "").strip():
        raise KontoFehler("Name fehlt")
    if conn.execute(select(konto.c.id).where(konto.c.benutzer == benutzer)).first():
        raise KontoFehler("Diesen Benutzernamen gibt es schon")
    if ma_id and conn.execute(select(konto.c.id).where(konto.c.ma_id == ma_id)).first():
        raise KontoFehler("Dieser Mitarbeiter hat schon einen Zugang")
    kid = conn.execute(insert(konto).values(benutzer=benutzer, name=name.strip(), email=(email or "").strip() or None,
                                            rolle=rolle, ma_id=ma_id or None, aktiv=True, erstellt=now_utc(),
                                            version=1, fehlversuche=0)).inserted_primary_key[0]
    url = neuer_link(conn, kid)
    log(conn, wer, "zugang_angelegt", benutzer=benutzer, rolle=rolle, ma=ma_id)
    return kid, url


def einladung_text(name, url):
    return (f"Hallo {name},\n\ndu hast einen Zugang zum {config.FIRMA}-Portal (Zeiterfassung, Anträge, Unterlagen).\n\n"
            f"So richtest du ihn ein:\n"
            f"1. Installiere auf deinem Handy eine Authenticator-App (z. B. Google Authenticator, "
            f"Microsoft Authenticator oder 2FAS).\n"
            f"2. Öffne diesen Link und folge den Schritten:\n   {url}\n\n"
            f"Der Link gilt {config.EINLADUNG_TAGE} Tage und nur für dich. Bitte nicht weitergeben.\n")


# ----------------------------------------------------------------- Anmeldung
def _gesperrt(k):
    g = k["gesperrt_bis"]
    if not g:
        return False
    g = g if g.tzinfo else g.replace(tzinfo=dt.timezone.utc)
    return g > now_utc()


def _fehlversuch(conn, k):
    n = (k["fehlversuche"] or 0) + 1
    werte = {"fehlversuche": n}
    if n >= config.MAX_FEHLVERSUCHE:
        werte.update(fehlversuche=0, gesperrt_bis=now_utc() + dt.timedelta(minutes=15))
        log(conn, k["benutzer"], "zugang_gesperrt", minuten=15)
    conn.execute(update(konto).where(konto.c.id == k["id"]).values(**werte))


def anmelden(conn, benutzer, passwort, code):
    """Prüft Benutzername, Passwort und Code. Gibt das Konto zurück oder wirft KontoFehler (absichtlich ungenau)."""
    falsch = KontoFehler("Benutzername, Passwort oder Code falsch")
    b = (benutzer or "").strip().lower()
    k = conn.execute(select(konto).where((konto.c.benutzer == b) | (func.lower(konto.c.email) == b))).mappings().first()
    if not k or not k["aktiv"] or not k["pw_hash"]:
        passwort_ok(passwort or "", passwort_hash("x" * 12))   # gleiche Rechenzeit, verrät nichts
        raise falsch
    if _gesperrt(k):
        raise KontoFehler("Zu viele Fehlversuche – bitte in 15 Minuten erneut versuchen")
    if not passwort_ok(passwort or "", k["pw_hash"]):
        _fehlversuch(conn, k)
        raise falsch
    z = totp_pruefen(k["totp"], code, k["letzter_code"])
    if z is None:
        _fehlversuch(conn, k)
        raise falsch
    conn.execute(update(konto).where(konto.c.id == k["id"]).values(fehlversuche=0, gesperrt_bis=None,
                                                                    letzter_code=str(z), letzte_anmeldung=now_utc()))
    log(conn, k["benutzer"], "anmeldung")
    return k


def passwort_aendern(conn, konto_id, alt, neu, code):
    k = conn.execute(select(konto).where(konto.c.id == konto_id)).mappings().first()
    if not passwort_ok(alt or "", k["pw_hash"]):
        raise KontoFehler("Das bisherige Passwort stimmt nicht")
    passwort_pruefen(neu, k["benutzer"])
    z = totp_pruefen(k["totp"], code, k["letzter_code"])
    if z is None:
        raise KontoFehler("Der Code aus der Authenticator-App stimmt nicht")
    conn.execute(update(konto).where(konto.c.id == konto_id).values(
        pw_hash=passwort_hash(neu), letzter_code=str(z), version=func.coalesce(konto.c.version, 1) + 1))
    log(conn, k["benutzer"], "passwort_geaendert")
    return conn.execute(select(konto).where(konto.c.id == konto_id)).mappings().first()


# ----------------------------------------------------------------- Kommandozeile
def _cli():
    import argparse
    from . import mail
    from .db import engine
    p = argparse.ArgumentParser(prog="python -m app.konten", description="Portal-Zugänge verwalten")
    sub = p.add_subparsers(dest="cmd", required=True)
    e = sub.add_parser("einladen", help="Zugang anlegen und Einladungslink ausgeben")
    e.add_argument("--name", required=True)
    e.add_argument("--benutzer", required=True)
    e.add_argument("--email", default="")
    e.add_argument("--rolle", default="mitarbeiter", choices=list(ROLLEN))
    e.add_argument("--mitarbeiter-id", type=int, default=None, help="ID aus der Mitarbeiterliste (wer stempelt)")
    sub.add_parser("liste", help="alle Zugänge anzeigen")
    z = sub.add_parser("zuruecksetzen", help="Passwort und Zwei-Faktor zurücksetzen, neuen Link ausgeben")
    z.add_argument("benutzer")
    t = sub.add_parser("mailtest", help="Testmail schicken (prüft die SMTP_-Einstellungen)")
    t.add_argument("an")
    a = p.parse_args()
    if a.cmd == "mailtest":
        if not mail.aktiv():
            raise SystemExit("Mailversand ist nicht eingerichtet (SMTP_HOST und SMTP_ABSENDER in der .env)")
        print(f"Verbinde mit {config.SMTP_HOST}:{config.SMTP_PORT} ({mail.sicherheit()}) …")
        try:
            mail.senden([a.an], f"{config.FIRMA}-Portal: Testmail", "Der Mailversand funktioniert.")
        except Exception as ex:
            raise SystemExit(f"FEHLER: {ex}\n{mail.tipp(ex)}")
        print("Testmail verschickt.")
        return
    einladung = None
    with engine().begin() as conn:
        if a.cmd == "einladen":
            _, url = anlegen(conn, a.name, a.benutzer, a.email, a.rolle, a.mitarbeiter_id, wer="kommandozeile")
            einladung = url
        elif a.cmd == "liste":
            for k in conn.execute(select(konto).order_by(konto.c.name)).mappings():
                ma = k["ma_id"] and conn.execute(select(mitarbeiter.c.name).where(
                    mitarbeiter.c.id == k["ma_id"])).scalar()
                print(f"{k['benutzer']:<20} {k['name']:<25} {k['rolle']:<13} "
                      f"{'aktiv' if k['aktiv'] else 'inaktiv':<8} {'eingerichtet' if k['pw_hash'] else 'eingeladen':<13}"
                      f" {ma or ''}")
        else:
            k = conn.execute(select(konto).where(konto.c.benutzer == a.benutzer.lower())).mappings().first()
            if not k:
                raise SystemExit("Benutzer nicht gefunden")
            url = neuer_link(conn, k["id"])
            log(conn, "kommandozeile", "zugang_zurueckgesetzt", benutzer=k["benutzer"])
            print(f"Neuer Link (gilt {config.EINLADUNG_TAGE} Tage):\n{url}")
    if einladung:   # erst nach dem Speichern – ein Mailfehler darf den Zugang nicht wieder verwerfen
        print(f"Zugang angelegt. Einladungslink (gilt {config.EINLADUNG_TAGE} Tage):\n{einladung}")
        if a.email and mail.aktiv():
            try:
                mail.senden([a.email], f"Dein Zugang zum {config.FIRMA}-Portal", einladung_text(a.name, einladung))
                print("Einladung zusätzlich per Mail verschickt.")
            except Exception as ex:
                print(f"Mail konnte nicht verschickt werden ({ex}). Der Link oben gilt trotzdem.\n{mail.tipp(ex)}")


if __name__ == "__main__":
    _cli()
