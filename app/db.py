# -*- coding: utf-8 -*-
"""Datenbank (SQLAlchemy Core). Zeiten werden immer in UTC gespeichert."""
import datetime as dt
import json

from sqlalchemy import (JSON, Boolean, Column, Date, DateTime, Float, ForeignKey, Integer, MetaData, String, Table,
                        Text, create_engine, insert)

from . import config

meta = MetaData()

mitarbeiter = Table(
    "mitarbeiter", meta,
    Column("id", Integer, primary_key=True),
    Column("name", String(120), nullable=False),
    Column("personalnr", String(20)),                    # für den Lohn-Export
    Column("nc_user", String(120), unique=True),        # Nextcloud-Benutzername
    Column("dienstplan_id", String(64)),                 # id in daten.json des Dienstplan Wachdiensts
    Column("aktiv", Boolean, default=True),
    Column("soll_min_monat", Integer, default=0),        # 0 = Soll aus dem Dienstplan
    Column("urlaub_tage_jahr", Float, default=0),
    Column("saldo_start_min", Integer, default=0),       # Überstundenkonto bei Einführung
    Column("austritt", Date),                            # letzter Arbeitstag; danach nur noch „Meine Unterlagen“
    Column("zugriff_bis", Date),                         # danach ist die Anmeldung gesperrt
    Column("eintritt", Date),                            # erster Arbeitstag (Urlaubsanspruch im Eintrittsjahr)
    Column("tage_woche", Integer),                       # 5 (Mo–Fr) | 6 (Mo–Sa) – zählt Urlaubstage; leer = Dienstplan
    Column("unterweisung", Boolean),                     # jährliche Unterweisung: False = muss nicht (z. B. Büro), leer = ja
)

buchung = Table(
    "buchung", meta,
    Column("id", Integer, primary_key=True),
    Column("ma_id", Integer, ForeignKey("mitarbeiter.id"), nullable=False, index=True),
    Column("zeit", DateTime(timezone=True), nullable=False, index=True),
    Column("art", String(16), nullable=False),           # kommen | gehen | pause_start | pause_ende
    Column("quelle", String(16), nullable=False),        # web | korrektur | plan (Dienstplan-Zeit übernommen)
    Column("lat", Float), Column("lon", Float), Column("genauigkeit", Float),
    Column("adresse", String(300)),
    Column("erstellt", DateTime(timezone=True), nullable=False),
    Column("storniert", Boolean, default=False),
    Column("grund", Text),                               # bei Korrekturen
)

antrag = Table(
    "antrag", meta,
    Column("id", Integer, primary_key=True),
    Column("ma_id", Integer, ForeignKey("mitarbeiter.id"), nullable=False, index=True),
    Column("art", String(16), nullable=False),           # urlaub | krank | abbau | sonstiges
    Column("von", Date, nullable=False),
    Column("bis", Date, nullable=False),
    Column("bemerkung", Text),
    Column("tage", Float, default=0),                    # betroffene Schichten laut Dienstplan
    Column("status", String(16), nullable=False, default="offen"),  # offen | genehmigt | abgelehnt | kenntnis
    Column("erstellt", DateTime(timezone=True), nullable=False),
    Column("entschieden_von", String(120)),
    Column("entschieden_am", DateTime(timezone=True)),
    Column("kalender_uid", String(80)),
    Column("dienstplan_status", String(200)),
    Column("au", String(8)),                             # nur Krank: "ja" | "nein" – AU (eAU) vom Arzt vorhanden?
)

nachtrag = Table(  # vergessenes Stempeln: Mitarbeiter beantragt Kommen/Gehen, die Leitung genehmigt
    "nachtrag", meta,
    Column("id", Integer, primary_key=True),
    Column("ma_id", Integer, ForeignKey("mitarbeiter.id"), nullable=False, index=True),
    Column("kommen", DateTime(timezone=True), nullable=False),
    Column("gehen", DateTime(timezone=True), nullable=False),
    Column("ersetzt", JSON),                             # ids der Buchungen, die dafür storniert werden (Schicht ändern)
    Column("grund", Text),
    Column("status", String(16), nullable=False, default="offen"),  # offen | genehmigt | abgelehnt | zurueckgezogen
    Column("erstellt", DateTime(timezone=True), nullable=False),
    Column("entschieden_von", String(120)),
    Column("entschieden_am", DateTime(timezone=True)),
    Column("antwort", Text),                             # Begründung der Leitung (z. B. bei Ablehnung)
    Column("loeschen", Boolean),                         # True = Schicht löschen (ersetzt wird storniert, nichts Neues)
)

urlaub_eintrag = Table(  # Urlaubskonto: was nicht über Anträge läuft (Auszahlung, Urlaub vor dem Portal, Korrektur)
    "urlaub_eintrag", meta,
    Column("id", Integer, primary_key=True),
    Column("ma_id", Integer, ForeignKey("mitarbeiter.id"), nullable=False, index=True),
    Column("datum", Date, nullable=False),
    Column("art", String(16), nullable=False),           # auszahlung | genommen | korrektur (siehe urlaub.py)
    Column("tage", Float, nullable=False),
    Column("bemerkung", Text),
    Column("erstellt", DateTime(timezone=True), nullable=False),
    Column("von", String(120)),
    Column("storniert", Boolean, default=False),         # nie löschen, nur stornieren
    Column("bis", Date),                                 # „genommen“: Zeitraum datum–bis, Tage rechnet das Portal
)

monatsabschluss = Table(
    "monatsabschluss", meta,
    Column("monat", String(7), primary_key=True),        # 2026-11
    Column("am", DateTime(timezone=True), nullable=False),
    Column("von", String(120)),
    Column("ergebnis", JSON),
)

protokoll = Table(
    "protokoll", meta,
    Column("id", Integer, primary_key=True),
    Column("zeit", DateTime(timezone=True), nullable=False, index=True),
    Column("wer", String(120)),
    Column("aktion", String(60), nullable=False),
    Column("details", Text),
)

erinnerung = Table(  # damit eine Erinnerung pro Schicht nur einmal verschickt wird
    "erinnerung", meta,
    Column("buchung_id", Integer, primary_key=True),
    Column("am", DateTime(timezone=True), nullable=False),
)

konto = Table(  # Portal-Zugänge (eigene Anmeldung mit Passwort + Zwei-Faktor, kein Nextcloud-Konto nötig)
    "konto", meta,
    Column("id", Integer, primary_key=True),
    Column("benutzer", String(80), nullable=False, unique=True),   # Anmeldename, klein geschrieben
    Column("email", String(200)),
    Column("name", String(120), nullable=False),
    Column("rolle", String(16), nullable=False, default="mitarbeiter"),  # mitarbeiter | revierleiter | leitung
    Column("ma_id", Integer, ForeignKey("mitarbeiter.id")),        # wer stempelt (Leitung ggf. ohne)
    Column("pw_hash", String(200)),
    Column("totp", String(64)),                                    # Geheimnis der Authenticator-App
    Column("aktiv", Boolean, default=True),
    Column("token_hash", String(64), index=True),                  # Einladungs-/Zurücksetzen-Link
    Column("token_bis", DateTime(timezone=True)),
    Column("fehlversuche", Integer, default=0),
    Column("gesperrt_bis", DateTime(timezone=True)),
    Column("letzter_code", String(8)),                             # gegen doppelte Verwendung eines Codes
    Column("version", Integer, default=1),                         # erhöht = alle Sitzungen abgemeldet
    Column("letzte_anmeldung", DateTime(timezone=True)),
    Column("erstellt", DateTime(timezone=True), nullable=False),
    Column("email_privat", String(200)),                           # für die Zeit nach dem Austritt
)

dokument = Table(  # Unterlagen: Datei liegt verschlüsselt in der Ablage (ablage.py)
    "dokument", meta,
    Column("id", Integer, primary_key=True),
    Column("ma_id", Integer, ForeignKey("mitarbeiter.id"), index=True),  # leer = Gesamtplan
    Column("art", String(32), nullable=False),           # siehe unterlagen.ARTEN
    Column("titel", String(200), nullable=False),
    Column("zeitraum", String(7)),                       # JJJJ-MM (Abrechnungsmonat, Planmonat)
    Column("dateiname", String(200), nullable=False),    # Name beim Herunterladen
    Column("datei", String(64)),                         # Name in der Ablage (leer = gelöscht)
    Column("groesse", Integer),
    Column("sha256", String(64), index=True),
    Column("status", String(16), nullable=False),        # entwurf | freigegeben | ersetzt | geloescht
    Column("quelle", String(32)),                        # hochgeladen | eingang | dienstplan | abschluss
    Column("hinweis", String(300)),                      # z. B. erkannte Personalnummer, Seiten
    Column("stapel", String(32), index=True),            # gemeinsamer Upload
    Column("erstellt", DateTime(timezone=True), nullable=False),
    Column("erstellt_von", String(120)),
    Column("freigegeben", DateTime(timezone=True)),
    Column("freigegeben_von", String(120)),
)

dokument_abruf = Table(  # jeder Abruf wird protokolliert („gelesen am …“)
    "dokument_abruf", meta,
    Column("id", Integer, primary_key=True),
    Column("dokument_id", Integer, ForeignKey("dokument.id"), nullable=False, index=True),
    Column("konto_id", Integer),
    Column("wer", String(120)),
    Column("eigener", Boolean),                          # True = der Mitarbeiter selbst (nicht die Leitung)
    Column("art", String(16)),                           # ansehen | herunterladen | zip
    Column("zeit", DateTime(timezone=True), nullable=False),
)

mitteilung = Table(  # Informationen (früher Schwarzes Brett)
    "mitteilung", meta,
    Column("id", Integer, primary_key=True),
    Column("titel", String(200), nullable=False),
    Column("text", Text),
    Column("von_konto", Integer),
    Column("von_name", String(120)),
    Column("erstellt", DateTime(timezone=True), nullable=False),
    Column("angeheftet", Boolean, default=False),
    Column("bis", Date),                                 # Ablaufdatum (danach ausgeblendet)
    Column("bestaetigen", Boolean, default=False),       # „gelesen bestätigen“ verlangt
    Column("anhang", String(64)),                        # Datei in der Ablage
    Column("anhang_name", String(200)),
    Column("anhang_typ", String(80)),
    Column("geloescht", Boolean, default=False),
)

mitteilung_anhang = Table(  # mehrere Dateien je Information, jeweils mit Beschreibung
    "mitteilung_anhang", meta,
    Column("id", Integer, primary_key=True),
    Column("mitteilung_id", Integer, ForeignKey("mitteilung.id"), nullable=False, index=True),
    Column("datei", String(64), nullable=False),         # Datei in der Ablage
    Column("name", String(200)),
    Column("typ", String(80)),
    Column("beschreibung", String(300)),
    Column("nr", Integer, default=0),                    # Reihenfolge
)

mitteilung_gelesen = Table(
    "mitteilung_gelesen", meta,
    Column("mitteilung_id", Integer, ForeignKey("mitteilung.id"), primary_key=True),
    Column("konto_id", Integer, primary_key=True),
    Column("gelesen", DateTime(timezone=True)),
    Column("bestaetigt", DateTime(timezone=True)),
)

erledigt = Table(  # einmalige Vorgänge (Erinnerungsmails, importierte Pläne), damit nichts doppelt passiert
    "erledigt", meta,
    Column("schluessel", String(200), primary_key=True),
    Column("am", DateTime(timezone=True), nullable=False),
)

mail_offen = Table(  # Mails, die der Mailserver nicht annehmen konnte – die Wartung versucht es einen Tag lang erneut
    "mail_offen", meta,
    Column("id", Integer, primary_key=True),
    Column("an", JSON, nullable=False),
    Column("betreff", Text, nullable=False),
    Column("text", Text, nullable=False),
    Column("am", DateTime(timezone=True), nullable=False),
)

vertretung = Table(  # Vertretungsanfrage bei Krankheit (vertretung.py): eine Schicht, für die Ersatz gesucht wird
    "vertretung", meta,
    Column("id", Integer, primary_key=True),
    Column("ma_id", Integer, ForeignKey("mitarbeiter.id")),   # wer krank ist (leer = nur im Dienstplan) – nur Leitung
    Column("emp", String(64)),                           # id im Dienstplan
    Column("datum", Date, nullable=False),
    Column("code", String(16)),
    Column("name", String(120)),
    Column("start", DateTime(timezone=True), nullable=False),
    Column("ende", DateTime(timezone=True), nullable=False),
    Column("quelle", String(16)),                        # antrag | dienstplan
    Column("erstellt", DateTime(timezone=True), nullable=False),
    Column("frist", DateTime(timezone=True), nullable=False),   # danach keine Antwort mehr möglich
)

vertretung_antwort = Table(  # wer gefragt wurde und was er geantwortet hat
    "vertretung_antwort", meta,
    Column("vertretung_id", Integer, ForeignKey("vertretung.id"), primary_key=True),
    Column("ma_id", Integer, primary_key=True),
    Column("antwort", String(8), nullable=False, default="offen"),   # offen | ja | nein
    Column("am", DateTime(timezone=True)),
)

urlaub_aenderung = Table(  # Änderung an genehmigtem Urlaub: nur mit Zustimmung des Mitarbeiters (urlaub_aenderung.py)
    "urlaub_aenderung", meta,
    Column("id", Integer, primary_key=True),
    Column("anfrage", String(40), nullable=False, unique=True),   # Id aus Dienstplan Wachdienst
    Column("ma_id", Integer, ForeignKey("mitarbeiter.id"), nullable=False, index=True),
    Column("von", Date, nullable=False),
    Column("bis", Date, nullable=False),
    Column("grund", Text),
    Column("status", String(8), nullable=False, default="offen"),   # offen | ja | nein
    Column("erstellt", DateTime(timezone=True), nullable=False),
    Column("am", DateTime(timezone=True)),
)

arbeitszeit_anfrage = Table(  # Dienst über dem Arbeitszeit-Schnitt: nur mit Zustimmung des Mitarbeiters (arbeitszeit.py)
    "arbeitszeit_anfrage", meta,
    Column("id", Integer, primary_key=True),
    Column("anfrage", String(40), nullable=False, unique=True),   # Id aus Dienstplan Wachdienst
    Column("ma_id", Integer, ForeignKey("mitarbeiter.id"), nullable=False, index=True),
    Column("datum", Date, nullable=False),
    Column("code", String(40), nullable=False),
    Column("text", Text),
    Column("status", String(8), nullable=False, default="offen"),   # offen | ja | nein
    Column("erstellt", DateTime(timezone=True), nullable=False),
    Column("am", DateTime(timezone=True)),
)

dienst_meldung = Table(  # freiwillige Meldung für einen offenen Dienst; die Leitung bestätigt (offene_dienste.py)
    "dienst_meldung", meta,
    Column("id", Integer, primary_key=True),
    Column("ma_id", Integer, ForeignKey("mitarbeiter.id"), nullable=False, index=True),
    Column("datum", Date, nullable=False),
    Column("code", String(16), nullable=False),
    Column("name", String(120)),
    Column("start", DateTime, nullable=False),            # lokale Zeit (naiv), wie im Dienstplan
    Column("ende", DateTime, nullable=False),
    Column("status", String(16), nullable=False, default="offen"),   # offen | bestaetigt | abgelehnt | zurueckgezogen
    Column("erstellt", DateTime(timezone=True), nullable=False),
    Column("am", DateTime(timezone=True)),
    Column("von", String(120)),                           # wer entschieden hat
)

unterweisung = Table(  # jährliche Unterweisung, ein Eintrag je Durchgang (unterweisung.py)
    "unterweisung", meta,
    Column("id", Integer, primary_key=True),
    Column("ma_id", Integer, ForeignKey("mitarbeiter.id"), nullable=False, index=True),
    Column("fassung", String(40), nullable=False),       # Stand der Texte
    Column("begonnen", DateTime(timezone=True), nullable=False),
    Column("gelesen", JSON),                             # {Kapitel-id: Zeit}
    Column("versuche", Integer, default=0),
    Column("fehlversuche", JSON),                        # [{am, punkte, gesamt}] – nicht bestanden
    Column("bestanden", DateTime(timezone=True)),
    Column("punkte", Integer), Column("gesamt", Integer),
    Column("nachweis", JSON),                            # Themen, Fragen und Antworten im Wortlaut
    Column("rueckfrage", Text),
    Column("abgeschlossen", DateTime(timezone=True)),    # vom Mitarbeiter bestätigt; ab hier zählt das Jahr
    Column("gespraech_am", Date),                        # ergänzendes Gespräch mit der Führungskraft
    Column("gespraech_von", String(120)),
    Column("gespraech_notiz", Text),
    Column("dokument_id", Integer),                      # PDF-Nachweis in den Unterlagen
    Column("aktiv", DateTime(timezone=True)),            # letzte Aktivität
    Column("buchung_id", Integer),                       # automatisches „Kommen“, solange die Zeit läuft
)

merker = Table(  # kleine Zustände zwischen zwei Wartungsläufen (z. B. letzter Stand der geplanten Schichten)
    "merker", meta,
    Column("name", String(60), primary_key=True),
    Column("wert", JSON),
)

_engine = None


def _nachruesten(e):
    """Fehlende Spalten in vorhandenen Tabellen anlegen (create_all macht nur neue Tabellen)."""
    from sqlalchemy import inspect, text
    ins = inspect(e)
    with e.begin() as c:
        for t in meta.sorted_tables:
            if not ins.has_table(t.name):
                continue
            da = {x["name"] for x in ins.get_columns(t.name)}
            for col in t.columns:
                if col.name not in da:
                    typ = col.type.compile(dialect=e.dialect)
                    c.execute(text(f'ALTER TABLE {t.name} ADD COLUMN "{col.name}" {typ}'))


def engine():
    global _engine
    if _engine is None:
        url = config.DATABASE_URL
        kw = {"future": True, "pool_pre_ping": True}
        if url.startswith("sqlite"):
            kw["connect_args"] = {"check_same_thread": False}
        _engine = create_engine(url, **kw)
        meta.create_all(_engine)
        _nachruesten(_engine)
    return _engine


def reset_engine():
    global _engine
    _engine = None


def now_utc():
    return dt.datetime.now(dt.timezone.utc)


def as_utc(t):
    """SQLite liefert Zeiten ohne Zeitzone zurück – dann sind sie UTC."""
    if t is None:
        return None
    return t if t.tzinfo else t.replace(tzinfo=dt.timezone.utc)


def einmal(conn, schluessel):
    """True, wenn der Vorgang neu ist (und merkt ihn sich), False wenn er schon erledigt war."""
    from sqlalchemy import select
    if conn.execute(select(erledigt.c.schluessel).where(erledigt.c.schluessel == schluessel[:200])).first():
        return False
    conn.execute(insert(erledigt).values(schluessel=schluessel[:200], am=now_utc()))
    return True


def mail_vormerken(conn, an, betreff, text):
    conn.execute(insert(mail_offen).values(an=list(an), betreff=betreff, text=text, am=now_utc()))


def log(conn, wer, aktion, **details):
    conn.execute(insert(protokoll).values(zeit=now_utc(), wer=wer, aktion=aktion,
                                          details=json.dumps(details, ensure_ascii=False, default=str)))
