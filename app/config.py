# -*- coding: utf-8 -*-
"""Einstellungen – kommen aus Umgebungsvariablen (.env neben docker-compose.yml)."""
import os
import secrets


def _env(name, default=""):
    return os.environ.get(name, default).strip()


def _int(name, default):
    try:
        return int(_env(name, str(default)))
    except ValueError:
        return default


APP_VERSION = "1.0.0"
TZ = _env("TZ_NAME", "Europe/Berlin")

# Datenbank: im Container PostgreSQL, lokal zum Testen SQLite
DATABASE_URL = _env("DATABASE_URL", "sqlite:///./portal-wachdienst.db")

# Öffentliche Adresse (über Nginx Proxy Manager), z. B. https://portal.beispiel.de
BASE_URL = _env("BASE_URL", "http://localhost:8085").rstrip("/")
SECRET_KEY = _env("SECRET_KEY")
# Fehlt der Schlüssel oder steht noch der Beispielwert drin, könnte jeder, der den Code kennt, Anmeldungen fälschen.
# Dann gilt ein Zufallswert: sicher, aber nach jedem Neustart müssen sich alle neu anmelden.
SECRET_KEY_UNSICHER = len(SECRET_KEY) < 16 or "ZUFALLSWERT" in SECRET_KEY.upper()
if SECRET_KEY_UNSICHER:
    SECRET_KEY = secrets.token_hex(32)

# Anmeldung: eigene Zugänge (Passwort + Authenticator-App)
EINLADUNG_TAGE = _int("EINLADUNG_TAGE", 7)          # so lange gilt ein Einladungslink
SITZUNG_TAGE = _int("SITZUNG_TAGE", 30)             # so lange bleibt man angemeldet
MAX_FEHLVERSUCHE = _int("MAX_FEHLVERSUCHE", 5)      # danach 15 Minuten gesperrt
FIRMA = _env("FIRMA", "Wachdienst")                       # Name in der Authenticator-App

# Unterlagen (Lohnabrechnungen usw.): verschlüsselt im Portal gespeichert
UNTERLAGEN_ORDNER = _env("UNTERLAGEN_ORDNER", "./daten/unterlagen")
UNTERLAGEN_SCHLUESSEL = _env("UNTERLAGEN_SCHLUESSEL")   # openssl rand -hex 32 – NICHT mit den Daten sichern
ZUGRIFF_MONATE = _int("ZUGRIFF_MONATE_NACH_AUSTRITT", 3)
AUFBEWAHRUNG_JAHRE = _int("AUFBEWAHRUNG_JAHRE", 10)
MAX_UPLOAD_MB = _int("MAX_UPLOAD_MB", 25)
# Nextcloud-Eingangsordner (vom Dienstkonto aus gesehen, nur für die Leitung freigeben; leer = aus)
NC_ORDNER_UNTERLAGEN_EINGANG = _env("NC_ORDNER_UNTERLAGEN_EINGANG", "Portal-Wachdienst/Unterlagen-Eingang")
NC_ORDNER_ARCHIV = _env("NC_ORDNER_ARCHIV")   # optional: Kopie freigegebener Unterlagen (nur Leitung)

# Nextcloud (nur noch Datenablage, Kalender und Benachrichtigungen an die Leitung)
NC_URL = _env("NC_URL").rstrip("/")                  # https://cloud.eure-domain.de
NC_SERVICE_USER = _env("NC_SERVICE_USER")            # Dienstkonto für Kalender, Dateien, Benachrichtigungen
NC_SERVICE_PASSWORD = _env("NC_SERVICE_PASSWORD")    # App-Passwort des Dienstkontos
NC_GROUP_LEITUNG = _env("NC_GROUP_LEITUNG", "")  # bekommt Nextcloud-Hinweise zu Anträgen
NC_KALENDER = _env("NC_KALENDER", "abwesenheiten")   # URL-Name des Kalenders im Dienstkonto
NC_KALENDER_NAME = _env("NC_KALENDER_NAME", "Abwesenheiten")
NC_ORDNER_ZEITERFASSUNG = _env("NC_ORDNER_ZEITERFASSUNG", "Portal-Wachdienst/Zeiterfassung")
NC_ORDNER_DIENSTPLAN = _env("NC_ORDNER_DIENSTPLAN", "Dienstplan-Wachdienst")

# Nur für Tests ohne Nextcloud: Anmeldung per Name (NIEMALS produktiv einschalten)
DEV_LOGIN = _env("DEV_LOGIN") == "1"

# Abrechnung (noch offen, siehe Konzept „Noch offen“ Punkt 2/3)
NACHT_VON = _int("NACHT_VON", 20)     # Nachtzeit 20–6 Uhr
NACHT_BIS = _int("NACHT_BIS", 6)
BUNDESLAND = _env("BUNDESLAND")   # leer = nur bundesweite Feiertage
HEILIGABEND_SILVESTER_AB = _int("HEILIGABEND_SILVESTER_AB", 24)  # 24.12./31.12. ab dieser Stunde wie Feiertag, 24 = gar nicht

# Prüfungen nach ArbZG
RUHEZEIT_STUNDEN = _int("RUHEZEIT_STUNDEN", 11)
MAX_ARBEIT_MIN = _int("MAX_ARBEIT_STUNDEN", 10) * 60
ERINNERUNG_NACH_MIN = _int("ERINNERUNG_NACH_MIN", 30)   # vergessenes Ausstempeln: Minuten nach Dienstende
ERINNERUNG_KOMMEN_MIN = _int("ERINNERUNG_KOMMEN_MIN", 10)   # vergessenes Einstempeln: Minuten nach Dienstbeginn

# Standort
GEOCODER_URL = _env("GEOCODER_URL")   # leer = nur Koordinaten; z. B. https://nominatim.openstreetmap.org/reverse
STANDORT_LOESCHEN_NACH_TAGEN = _int("STANDORT_LOESCHEN_NACH_TAGEN", 90)
# Datenschutzerklärung (/datenschutz): Firmendaten – leer = Seite zeigt gelb „bitte in .env eintragen“
DATENSCHUTZ = {k: _env(k) for k in (
    "FIRMA_NAME", "FIRMA_ANSCHRIFT", "FIRMA_VERTRETER", "FIRMA_TELEFON", "DATENSCHUTZ_EMAIL",
    "DATENSCHUTZBEAUFTRAGTER", "LOHNBUERO", "MAIL_ANBIETER", "AUFSICHTSBEHOERDE", "BETRIEBSVEREINBARUNG",
    "DATENSCHUTZ_STAND", "SERVER_STANDORT")}
# 1 = Stempeln in der Web-App nur mit Standort (Nachträge der Leitung brauchen keinen)
STANDORT_PFLICHT = _env("STANDORT_PFLICHT", "1").strip() not in ("0", "nein", "false", "")

# Antragsarten in der Web-App + Dienstplan-Kürzel für genehmigte Abwesenheiten.
# Jede Zeile CODE_<ART>=<Kürzel> in der .env ergibt eine Antragsart (Kürzel leer = nicht in den Dienstplan
# übertragen). Alternativ ausdrücklich: ANTRAG_ARTEN=urlaub,krank,frei=Freier Tag,sonstiges
BEKANNTE_ARTEN = {"urlaub": "Urlaub", "krank": "Krank", "abbau": "Überstundenabbau", "frei": "Frei",
                  "sonstiges": "Sonstiges"}
PRIVATE_ARTEN = {"krank", "sonstiges"}   # Grund erscheint nicht im Team-Kalender/in der Übersicht
_STANDARD_CODES = {"urlaub": "U", "krank": "k"}


def _schluessel(text):
    t = text.strip().lower()
    for a, b in (("ä", "ae"), ("ö", "oe"), ("ü", "ue"), ("ß", "ss")):
        t = t.replace(a, b)
    return "".join(ch for ch in t if ch.isalnum() or ch == "_")[:16]


def _antrag_arten():
    arten = {}
    liste = _env("ANTRAG_ARTEN")
    if liste:
        for teil in liste.split(","):
            key, _, name = teil.partition("=")
            k = _schluessel(key)
            if k:
                arten[k] = name.strip() or BEKANNTE_ARTEN.get(k) or key.strip().capitalize()
    else:
        for var in os.environ:
            if var.upper().startswith("CODE_") and len(var) > 5:
                k = _schluessel(var[5:])
                if k:
                    arten[k] = BEKANNTE_ARTEN.get(k) or var[5:].replace("_", " ").strip().capitalize()
        if not arten:
            arten = {k: BEKANNTE_ARTEN[k] for k in ("urlaub", "krank", "abbau", "sonstiges")}
    # feste Reihenfolge: Urlaub, Krank, dann der Rest, „Sonstiges“ zuletzt
    reihe = sorted(arten, key=lambda k: (k != "urlaub", k != "krank", k == "sonstiges"))
    return {k: arten[k] for k in reihe}


ANTRAG_ARTEN = _antrag_arten()
DIENSTPLAN_CODES = {k: _env("CODE_" + k.upper(), _STANDARD_CODES.get(k, "")) for k in ANTRAG_ARTEN}

# E-Mail-Benachrichtigung (leer = keine Mails). Mehrere Empfänger mit Komma trennen.
SMTP_HOST = _env("SMTP_HOST")
SMTP_PORT = _int("SMTP_PORT", 587)
SMTP_SICHERHEIT = _env("SMTP_SICHERHEIT", "starttls").lower()   # starttls | ssl | keine
SMTP_USER = _env("SMTP_USER")
SMTP_PASSWORT = _env("SMTP_PASSWORT")
SMTP_ABSENDER = _env("SMTP_ABSENDER") or SMTP_USER


def _liste(name):
    return [x.strip() for x in _env(name).replace(";", ",").split(",") if x.strip()]


MAIL_ANTRAEGE = _liste("MAIL_ANTRAEGE")     # bekommen jeden neuen Antrag (auch Krankmeldungen)
MAIL_KRANK = _liste("MAIL_KRANK")           # zusätzlich nur bei Krankmeldungen (z. B. Lohnbüro)

# Automatischer Lohn-Export (main._export_auto): in die Nextcloud (<NC_ORDNER_ZEITERFASSUNG>/Lohn-Export/…)
# und als ZIP an EXPORT_AUTO_MAIL. EXPORT_AUTO_TAGE = Tage für den laufenden Monat (Stand bis dahin, z. B. 20 für
# die Beitragsabrechnung), EXPORT_AUTO_VORMONAT = Tag im Folgemonat für den kompletten Vormonat (0 = aus).
EXPORT_AUTO_TAGE = [int(x) for x in _liste("EXPORT_AUTO_TAGE") if x.isdigit() and 1 <= int(x) <= 28]
EXPORT_AUTO_VORMONAT = _int("EXPORT_AUTO_VORMONAT", 0)
EXPORT_AUTO_UHRZEIT = _env("EXPORT_AUTO_UHRZEIT", "08:00")
EXPORT_AUTO_MAIL = _liste("EXPORT_AUTO_MAIL")

# Urlaubskonto (app/urlaub.py): ab diesem Jahr überträgt das Portal den Resturlaub selbst und verschickt Hinweise.
# Den Rest aus dem Jahr davor trägt die Leitung je Mitarbeiter als „Übertrag aus dem Vorjahr“ ein.
URLAUB_AB_JAHR = _int("URLAUB_AB_JAHR", 2027)

# Lohn-Export (app/export.py): Spalten, Format und Lohnartnummern
EXPORT_SPALTEN_MONAT = [x.lower() for x in _liste("EXPORT_SPALTEN_MONAT")]         # leer = alle Spalten
EXPORT_SPALTEN_SCHICHT = [x.lower() for x in _liste("EXPORT_SPALTEN_SCHICHT")]
EXPORT_TRENNZEICHEN = _env("EXPORT_TRENNZEICHEN", "semikolon").lower()             # semikolon | komma | tab
EXPORT_DEZIMAL = _env("EXPORT_DEZIMAL", "komma").lower()                           # komma | punkt
EXPORT_ZEITFORMAT = _env("EXPORT_ZEITFORMAT", "dezimal").lower()                   # dezimal (7,50) | hhmm (7:30)
LOHNARTEN = {k: _env("LOHNART_" + k.upper()) for k in (
    "netto", "brutto", "nacht", "nacht_0_4", "sonntag", "feiertag", "bereitschaft", "urlaub_krank")}
