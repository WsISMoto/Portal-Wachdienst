# -*- coding: utf-8 -*-
"""Unterlagen: Lohnabrechnungen (Sammel-PDF aufteilen, per Personalnummer zuordnen), weitere Dokumente,
Dienstplan-PDFs aus dem Dienstplan Wachdienst, Eingangsordner in der Nextcloud, Ausgeschiedene (Zugriffsende)."""
import calendar
import datetime as dt
import hashlib
import io
import json
import logging
import mimetypes
import re
import uuid
from zoneinfo import ZoneInfo

from sqlalchemy import insert, select, update

from . import ablage, config, nextcloud
from .db import dokument, dokument_abruf, einmal, konto, log, mitarbeiter, now_utc

L = logging.getLogger("portal.unterlagen")
TZ = ZoneInfo(config.TZ)

ARTEN = {"lohnabrechnung": "Lohnabrechnung", "stundennachweis": "Stundennachweis",
         "lohnsteuerbescheinigung": "Lohnsteuerbescheinigung",
         "sv_meldung": "SV-Meldung", "arbeitsvertrag": "Arbeitsvertrag", "bescheinigung": "Bescheinigung",
         "arbeitszeitnachweis": "Arbeitszeitnachweis", "dienstplan": "Dienstplan", "gesamtplan": "Gesamtplan",
         "unterweisung": "Unterweisung",
         "sonstiges": "Sonstiges"}
HOCHLADBAR = [a for a in ARTEN if a not in ("dienstplan", "gesamtplan", "arbeitszeitnachweis", "unterweisung")]
SAMMEL = ("lohnabrechnung", "stundennachweis")   # Sammel-PDF: nach Personalnummer aufteilen
ERLAUBT = {".pdf": "application/pdf", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".png": "image/png"}
MONATE = ["januar", "februar", "märz", "april", "mai", "juni", "juli", "august", "september", "oktober",
          "november", "dezember"]


class UnterlagenFehler(Exception):
    pass


def heute():
    return dt.datetime.now(TZ).date()


# ----------------------------------------------------------------- Ausgeschiedene
def zugriff_standard(austritt):
    """Austritt + ZUGRIFF_MONATE (gleicher Tag, am Monatsende gekürzt)."""
    m = austritt.month - 1 + config.ZUGRIFF_MONATE
    j, m = austritt.year + m // 12, m % 12 + 1
    return dt.date(j, m, min(austritt.day, calendar.monthrange(j, m)[1]))


def ist_ehemalig(ma, tag=None):
    return bool(ma and ma.get("austritt") and ma["austritt"] < (tag or heute()))


def ist_gesperrt(ma, tag=None):
    return bool(ma and ma.get("zugriff_bis") and ma["zugriff_bis"] < (tag or heute()))


# ----------------------------------------------------------------- PDF-Auswertung
def _pdf(inhalt):
    from pypdf import PdfReader
    try:
        r = PdfReader(io.BytesIO(inhalt))
        if r.is_encrypted and not r.decrypt(""):   # nur Druck-/Kopierschutz: lässt sich ohne Passwort öffnen
            raise UnterlagenFehler("Das PDF ist mit einem Passwort geschützt")
        list(r.pages)   # beschädigte Dateien fallen erst hier auf
        return r
    except UnterlagenFehler:
        raise
    except Exception:
        raise UnterlagenFehler("Die Datei ist kein lesbares PDF")


def seiten_text(inhalt):
    out = []
    for s in _pdf(inhalt).pages:
        try:
            out.append(s.extract_text() or "")
        except Exception:
            out.append("")
    return out


# „_“ gilt in Dateinamen als Trenner (die Regex-Grenze „\b“ würde „Name_2026-12“ nicht finden)
VOR, NACH = r"(?<![0-9a-zäöüß])", r"(?![0-9a-zäöüß])"


# Geburtsdaten („geb. 12.03.2008“, „Geburtsdatum: 03/2008“) sind kein Abrechnungszeitraum
GEBURT = re.compile(r"(?:geb\.?-?\s?(?:datum)?|geboren(?:\s+am)?|geburtsdatum|geburtsjahr)[:\s]*(?:(?:\d{1,2}\s?[./-]\s?){0,2}(?:19|20)\d\d|\d{1,2}\s?[./-]\s?(?:19|20)\d\d)")


def zeitraum_aus_text(text):
    t = GEBURT.sub(" ", (text or "").lower())
    m = re.search(VOR + r"(" + "|".join(MONATE) + r")[\s._-]+(20\d\d)" + NACH, t)
    if m:
        return f"{m.group(2)}-{MONATE.index(m.group(1)) + 1:02d}"
    m = re.search(VOR + r"(20\d\d)[\s._-]+(" + "|".join(MONATE) + r")" + NACH, t)   # z. B. „…_2026_November_…“
    if m:
        return f"{m.group(1)}-{MONATE.index(m.group(2)) + 1:02d}"
    m = re.search(VOR + r"(20\d\d)[-_.](0[1-9]|1[0-2])" + NACH, t) or None
    if m:
        return f"{m.group(1)}-{m.group(2)}"
    m = re.search(VOR + r"(0?[1-9]|1[0-2])[/._-](20\d\d)" + NACH, t)
    if m:
        return f"{m.group(2)}-{int(m.group(1)):02d}"
    return None


def persnr_aus_text(text, bekannte=()):
    """Personalnummer einer Abrechnungsseite: zuerst hinter „Pers.-Nr.“, sonst eine bekannte Nummer im Text."""
    bekannte = {str(b) for b in bekannte if b}
    m = re.search(r"Pers(?:onal)?\.?\s*-?\s*(?:Nr|Nummer)\.?\s*:?\s*(\d{2,12})", text or "", re.I)
    if m and (not bekannte or m.group(1) in bekannte):
        return m.group(1)
    treffer = set(re.findall(r"(?<!\d)(\d{2,12})(?!\d)", text or "")) & bekannte
    if len(treffer) == 1:
        return treffer.pop()
    return m.group(1) if m else None


def aufteilen(inhalt, bekannte=()):
    """Sammel-PDF → [{persnr, zeitraum, seiten: [1, 2], pdf}]. Folgeseiten ohne Nummer gehören zur vorherigen."""
    from pypdf import PdfWriter
    reader = _pdf(inhalt)
    texte = seiten_text(inhalt)
    gruppen = []
    for i, t in enumerate(texte):
        nr = persnr_aus_text(t, bekannte)
        if gruppen and (nr is None or nr == gruppen[-1]["persnr"]):
            gruppen[-1]["seiten"].append(i + 1)
            gruppen[-1]["zeitraum"] = gruppen[-1]["zeitraum"] or zeitraum_aus_text(t)
        else:
            gruppen.append({"persnr": nr, "zeitraum": zeitraum_aus_text(t), "seiten": [i + 1]})
    if len(gruppen) == 1:   # nur eine Abrechnung: Datei unverändert übernehmen
        gruppen[0]["pdf"] = inhalt
        return gruppen
    for g in gruppen:
        w = PdfWriter()
        for s in g["seiten"]:
            w.add_page(reader.pages[s - 1])
        b = io.BytesIO()
        w.write(b)
        g["pdf"] = b.getvalue()
    return gruppen


def seiten_text_kurz(seiten):
    return f"Seite {seiten[0]}" if len(seiten) == 1 else f"Seiten {seiten[0]}–{seiten[-1]}"


# ----------------------------------------------------------------- Dokumente
def endung(dateiname):
    m = re.search(r"\.[A-Za-z0-9]+$", dateiname or "")
    return m.group(0).lower() if m else ""


def typ(dateiname):
    return ERLAUBT.get(endung(dateiname)) or mimetypes.guess_type(dateiname or "")[0] or "application/octet-stream"


def pruefen(inhalt, dateiname):
    if endung(dateiname) not in ERLAUBT:
        raise UnterlagenFehler(f"{dateiname}: nur PDF, JPG oder PNG")
    if len(inhalt) > config.MAX_UPLOAD_MB * 1024 * 1024:
        raise UnterlagenFehler(f"{dateiname}: größer als {config.MAX_UPLOAD_MB} MB")
    if endung(dateiname) == ".pdf" and not inhalt.startswith(b"%PDF"):
        raise UnterlagenFehler(f"{dateiname}: ist kein PDF")


def monat_text(zeitraum):
    try:
        j, m = zeitraum.split("-")
        return f"{int(m):02d}/{j}"
    except (AttributeError, ValueError):
        return ""


def titel_vorschlag(art, zeitraum):
    return (ARTEN.get(art, "Dokument") + (" " + monat_text(zeitraum) if zeitraum else "")).strip()


def download_name(art, zeitraum, ma_name, original=""):
    from .export import _dateiname
    teile = [ARTEN.get(art, "Dokument"), zeitraum or "", ma_name or ""]
    return "_".join(_dateiname(t) for t in teile if t) + (endung(original) or ".pdf")


AKTIV = ("entwurf", "freigegeben", "ersetzt")


def text_hash(inhalt, dateiname):
    """Fingerabdruck des Textes eines PDFs (neu exportierte PDFs mit gleichem Inhalt haben andere Bytes), sonst None."""
    if endung(dateiname or "") != ".pdf":
        return None
    try:
        t = "\n".join(seiten_text(inhalt)).strip()
    except UnterlagenFehler:
        return None
    return hashlib.sha256(t.encode("utf-8")).hexdigest() if t else None


def doppelt(conn, inhalt, *, ma_id, art, zeitraum, dateiname):
    """id eines schon vorhandenen gleichen Dokuments desselben Mitarbeiters, sonst None: gleiche Datei, oder bei PDFs
    gleicher Text bei gleicher Art und gleichem Monat. Andere Mitarbeiter zählen nicht („für alle“ = Kopie je MA)."""
    gleich_ma = dokument.c.ma_id == ma_id if ma_id else dokument.c.ma_id.is_(None)
    r = conn.execute(select(dokument.c.id).where(dokument.c.status.in_(AKTIV), gleich_ma,
                                                 dokument.c.sha256 == hashlib.sha256(inhalt).hexdigest())).first()
    if r:
        return r[0]
    th = text_hash(inhalt, dateiname)
    if not th:
        return None
    gleich_zr = dokument.c.zeitraum == zeitraum if zeitraum else dokument.c.zeitraum.is_(None)
    for k in conn.execute(select(dokument.c.id, dokument.c.datei, dokument.c.dateiname).where(
            dokument.c.status.in_(AKTIV), gleich_ma, dokument.c.art == art, gleich_zr,
            dokument.c.datei.is_not(None))).mappings():
        try:
            if text_hash(ablage.lesen(k["datei"]), k["dateiname"]) == th:
                return k["id"]
        except Exception as e:   # Ablage nicht lesbar: lieber doppelt anlegen als etwas verlieren
            L.warning("Doppelt-Prüfung %s: %s", k["id"], e)
    return None


def anlegen(conn, inhalt, *, ma_id, art, zeitraum=None, titel=None, dateiname=None, status="entwurf",
            quelle="hochgeladen", wer="system", hinweis="", stapel=None, doppelt_pruefen=False):
    """→ id des neuen Dokuments; None, wenn doppelt_pruefen und es dasselbe Dokument schon gibt."""
    if art not in ARTEN:
        raise UnterlagenFehler("Unbekannte Dokumentart")
    if doppelt_pruefen:
        vorhanden = doppelt(conn, inhalt, ma_id=ma_id, art=art, zeitraum=zeitraum, dateiname=dateiname)
        if vorhanden:
            log(conn, wer, "unterlage_doppelt_uebersprungen", vorhanden=vorhanden, datei=dateiname, ma=ma_id,
                art=art, zeitraum=zeitraum)
            return None
    ma_name = ""
    if ma_id:
        ma_name = conn.execute(select(mitarbeiter.c.name).where(mitarbeiter.c.id == ma_id)).scalar() or ""
    name = ablage.speichern(inhalt)
    jetzt = now_utc()
    did = conn.execute(insert(dokument).values(
        ma_id=ma_id, art=art, titel=(titel or titel_vorschlag(art, zeitraum))[:200], zeitraum=zeitraum,
        dateiname=download_name(art, zeitraum, ma_name, dateiname or ".pdf")[:200], datei=name, groesse=len(inhalt),
        sha256=hashlib.sha256(inhalt).hexdigest(), status=status, quelle=quelle, hinweis=(hinweis or "")[:300],
        stapel=stapel, erstellt=jetzt, erstellt_von=wer,
        freigegeben=jetzt if status == "freigegeben" else None,
        freigegeben_von=wer if status == "freigegeben" else None)).inserted_primary_key[0]
    if status == "freigegeben":
        _aeltere_ersetzen(conn, did)
    return did


def _aeltere_ersetzen(conn, did):
    """Neuer Plan ersetzt den alten für denselben Monat – der alte bleibt als Verlauf („ersetzt“)."""
    d = conn.execute(select(dokument).where(dokument.c.id == did)).mappings().first()
    if d["art"] not in ("dienstplan", "gesamtplan", "arbeitszeitnachweis"):
        return
    q = update(dokument).where(dokument.c.id != did, dokument.c.art == d["art"], dokument.c.zeitraum == d["zeitraum"],
                               dokument.c.status == "freigegeben")
    q = q.where(dokument.c.ma_id == d["ma_id"]) if d["ma_id"] else q.where(dokument.c.ma_id.is_(None))
    conn.execute(q.values(status="ersetzt"))


def persnr_karte(conn):
    return {str(r["personalnr"]).strip(): r["id"] for r in conn.execute(
        select(mitarbeiter.c.id, mitarbeiter.c.personalnr).where(mitarbeiter.c.personalnr.is_not(None))).mappings()
        if str(r["personalnr"] or "").strip()}


def lohn_sammel(conn, inhalt, dateiname, wer, quelle="hochgeladen", art="lohnabrechnung"):
    """Sammel-PDF (Lohnabrechnungen oder Stundennachweise) aufteilen und als Entwürfe anlegen
    (die Leitung prüft vor der Freigabe)."""
    karte = persnr_karte(conn)
    stapel = uuid.uuid4().hex
    ids = []
    for g in aufteilen(inhalt, karte):
        ma_id = karte.get(g["persnr"]) if g["persnr"] else None
        hinweis = f"{dateiname}, {seiten_text_kurz(g['seiten'])}, Pers.-Nr. {g['persnr'] or 'nicht gefunden'}"
        if g["persnr"] and not ma_id:
            hinweis += " (keinem Mitarbeiter zugeordnet)"
        ids.append(anlegen(conn, g["pdf"], ma_id=ma_id, art=art, zeitraum=g["zeitraum"], dateiname=dateiname,
                           quelle=quelle, wer=wer, hinweis=hinweis, stapel=stapel, doppelt_pruefen=True))
    log(conn, wer, "lohnabrechnungen_eingelesen" if art == "lohnabrechnung" else "sammel_pdf_eingelesen",
        datei=dateiname, art=art, anzahl=len(ids))
    return ids


def doppelte_finden(conn):
    """Vorhandene Doppelte: [(behalten_id, [weg_ids])]. Behalten wird freigegeben vor ersetzt vor Entwurf, dann das
    älteste. Gleich = gleiche Datei, oder gleicher PDF-Text bei gleichem Mitarbeiter, gleicher Art und gleichem Monat."""
    docs = conn.execute(select(dokument).where(dokument.c.status.in_(AKTIV), dokument.c.datei.is_not(None))
                        .order_by(dokument.c.id)).mappings().all()
    gruppen = {}
    for d in docs:
        gruppen.setdefault(("sha", d["ma_id"], d["sha256"]), []).append(d)
    kandidaten = {}
    for d in docs:
        kandidaten.setdefault((d["ma_id"], d["art"], d["zeitraum"]), []).append(d)
    for (ma_id, art, zr), liste in kandidaten.items():
        if len(liste) < 2 or ma_id is None:
            continue
        for d in liste:
            try:
                th = text_hash(ablage.lesen(d["datei"]), d["dateiname"])
            except Exception as e:
                L.warning("Doppelte suchen %s: %s", d["id"], e)
                continue
            if th:
                gruppen.setdefault(("text", ma_id, art, zr, th), []).append(d)
    rang = {"freigegeben": 0, "ersetzt": 1, "entwurf": 2}
    weg, out = set(), []
    for liste in gruppen.values():
        liste = [d for d in liste if d["id"] not in weg]
        if len(liste) < 2:
            continue
        liste.sort(key=lambda d: (rang[d["status"]], d["id"]))
        out.append((liste[0]["id"], [d["id"] for d in liste[1:]]))
        weg.update(d["id"] for d in liste[1:])
    return out


def doppelte_entfernen(conn, wer):
    """Doppelte löschen (Abrufe wandern zum behaltenen Dokument). → (Anzahl, Ablage-Dateien zum Löschen nach Commit)."""
    dateien, n = [], 0
    for behalten, weg in doppelte_finden(conn):
        for did in weg:
            d = conn.execute(select(dokument).where(dokument.c.id == did)).mappings().first()
            conn.execute(update(dokument_abruf).where(dokument_abruf.c.dokument_id == did).values(dokument_id=behalten))
            conn.execute(update(dokument).where(dokument.c.id == did).values(status="geloescht", datei=None))
            log(conn, wer, "unterlage_doppelt_geloescht", id=did, behalten=behalten, ma=d["ma_id"], art=d["art"],
                titel=d["titel"], war=d["status"])
            dateien.append(d["datei"])
            n += 1
    return n, dateien


def freigeben(conn, ids, wer):
    """Entwürfe freigeben → [(dokument, mitarbeiter)] für die Benachrichtigung, dazu Hinweise für die Leitung."""
    out, hinweise = [], []
    for did in ids:
        d = conn.execute(select(dokument).where(dokument.c.id == did)).mappings().first()
        if not d or d["status"] != "entwurf":
            continue
        if not d["ma_id"]:
            raise UnterlagenFehler(f"„{d['titel']}“ ist noch keinem Mitarbeiter zugeordnet")
        conn.execute(update(dokument).where(dokument.c.id == did).values(
            status="freigegeben", freigegeben=now_utc(), freigegeben_von=wer))
        ma = conn.execute(select(mitarbeiter).where(mitarbeiter.c.id == d["ma_id"])).mappings().first()
        if ma["zugriff_bis"]:
            if ist_gesperrt(ma):
                hinweise.append(f"{ma['name']}: Zugriff ist seit {ma['zugriff_bis']:%d.%m.%Y} beendet – "
                                f"Unterlagen sieht nur die Leitung (Zugriffsende ggf. verlängern)")
            elif ist_ehemalig(ma) or (ma["austritt"] and ma["austritt"] <= heute()):
                hinweise.append(f"{ma['name']} ist ausgeschieden, Zugriff endet am {ma['zugriff_bis']:%d.%m.%Y} "
                                f"(wird durch den Upload nicht verlängert)")
        out.append((dict(d), dict(ma)))
        log(conn, wer, "unterlage_freigegeben", id=did, ma=d["ma_id"], art=d["art"], zeitraum=d["zeitraum"])
    return out, sorted(set(hinweise))


def mail_adressen(conn, ma_id, privat_zuerst=False):
    rows = conn.execute(select(konto.c.email, konto.c.email_privat).where(
        konto.c.ma_id == ma_id, konto.c.aktiv.is_not(False))).mappings().all()
    out = []
    for r in rows:
        reihe = (r["email_privat"], r["email"]) if privat_zuerst else (r["email"], r["email_privat"])
        a = next((x for x in reihe if x), None)
        if a and a not in out:
            out.append(a)
    return out


# ----------------------------------------------------------------- Dienstplan-PDFs (vom Dienstplan Wachdienst)
def _monate_um(tag, vorher=1, nachher=2):
    out = []
    for k in range(-vorher, nachher + 1):
        m = tag.month - 1 + k
        out.append(f"{tag.year + m // 12}-{m % 12 + 1:02d}")
    return out


def plaene_einlesen(conn):
    """Liest <Dienstplan-Ordner>/Dienstplaene/<JJJJ-MM>/index.json und übernimmt neue PDFs. → Anzahl neu."""
    neu = 0
    basis = config.NC_ORDNER_DIENSTPLAN.strip("/") + "/Dienstplaene"
    for key in _monate_um(heute()):
        st, daten, _ = nextcloud.datei_lesen(f"{basis}/{key}/index.json")
        if st != 200 or not daten:
            continue
        try:
            index = json.loads(daten)
        except ValueError:
            continue
        eintraege = [(emp_id, e) for emp_id, e in (index.get("mitarbeiter") or {}).items()]
        if index.get("gesamt"):
            eintraege.append((None, index["gesamt"]))
        for emp_id, e in eintraege:
            marke = f"plan:{key}:{emp_id or 'gesamt'}:{e.get('zeit')}"
            from .db import erledigt
            if conn.execute(select(erledigt.c.schluessel).where(erledigt.c.schluessel == marke[:200])).first():
                continue
            ma_id = None
            if emp_id:
                ma_id = conn.execute(select(mitarbeiter.c.id).where(mitarbeiter.c.dienstplan_id == emp_id)).scalar()
                if not ma_id:
                    continue   # (noch) nicht zugeordnet – beim nächsten Durchlauf wieder versuchen
            st, pdf, _ = nextcloud.datei_lesen(f"{basis}/{key}/{e.get('datei')}")
            if st != 200 or not pdf:
                continue
            art = "dienstplan" if emp_id else "gesamtplan"
            anlegen(conn, pdf, ma_id=ma_id, art=art, zeitraum=key, dateiname=".pdf", status="freigegeben",
                    quelle="dienstplan", wer="Dienstplan")
            einmal(conn, marke)
            neu += 1
    if neu:
        log(conn, "system", "dienstplaene_uebernommen", anzahl=neu)
    return neu


# ----------------------------------------------------------------- Eingangsordner in der Nextcloud
# Stichworte im Dateinamen (ohne Trennzeichen, klein) → Art; die erste passende Zeile gewinnt
STICHWORTE = [("lohnsteuerbescheinigung", "lohnsteuerbescheinigung"), ("lohnsteuer", "lohnsteuerbescheinigung"),
              ("lohnabrechnung", "lohnabrechnung"), ("entgeltabrechnung", "lohnabrechnung"),
              ("gehaltsabrechnung", "lohnabrechnung"), ("verdienstabrechnung", "lohnabrechnung"),
              ("abrechnung", "lohnabrechnung"),
              ("stundennachweis", "stundennachweis"), ("stundenerfassung", "stundennachweis"),
              ("stundenzettel", "stundennachweis"), ("einzelnachweis", "stundennachweis"),
              ("svmeldung", "sv_meldung"), ("sozialversicherung", "sv_meldung"), ("arbeitsvertrag", "arbeitsvertrag"),
              ("bescheinigung", "bescheinigung")]


def _art_aus_name(name):
    """Art aus dem Dateinamen (Stichwort irgendwo im Namen), sonst None."""
    n = re.sub(r"[\s._-]+", "", name.lower())
    for stichwort, art in STICHWORTE:
        if stichwort in n:
            return art
    for k, v in ARTEN.items():   # Bezeichnung am Anfang, z. B. „Sonstiges …“
        if k in HOCHLADBAR and n.startswith(re.sub(r"[\s._()-]+", "", v.lower())):
            return k
    return None


def _norm(text):
    import unicodedata
    t = unicodedata.normalize("NFKD", str(text or "").lower().replace("ß", "ss").replace("ä", "ae").replace("ö", "oe").replace("ü", "ue"))
    return re.sub(r"[^a-z0-9]+", " ", "".join(c for c in t if not unicodedata.combining(c))).strip()


def ma_aus_name(conn, dateiname):
    """Mitarbeiter-id aus dem Dateinamen: bekannte Personalnummer (Monat/Jahr zählen nicht) oder ganzer Name
    („Anna_Schmidt“, „Schmidt, Anna“). Nur bei genau einem Treffer, sonst None."""
    karte = persnr_karte(conn)
    ohne = re.sub(r"(?<!\d)(?:20\d\d[-_.]\d\d|\d\d[-_.]20\d\d)(?!\d)", " ", re.sub(r"\.[^.]+$", "", dateiname))
    nummern = {karte[n] for n in re.findall(r"(?<!\d)(\d{2,12})(?!\d)", ohne) if n in karte}
    if len(nummern) == 1:
        return nummern.pop()
    wort = set(_norm(dateiname).split())
    namen = {r["id"] for r in conn.execute(select(mitarbeiter.c.id, mitarbeiter.c.name)).mappings()
             if len(_norm(r["name"]).split()) >= 2 and set(_norm(r["name"]).split()) <= wort}
    return namen.pop() if len(namen) == 1 else None


def eingang_datei(conn, name, inhalt, *, standard_art=None, quelle="eingang", wer="Eingangsordner", hinweis=""):
    """Eine Datei aus dem Eingangsordner: Art und Mitarbeiter werden am Namen (bei PDFs auch am Text) erkannt.
    Sammel-PDFs (Lohnabrechnung, Stundennachweis) ohne erkannten Namen werden nach Personalnummer aufgeteilt.
    Alles wird ein Entwurf, die Leitung gibt frei. → Liste der neuen Dokument-ids (leer = schon vorhanden)."""
    pruefen(inhalt, name)
    art = _art_aus_name(name) or standard_art or "sonstiges"
    ma_id = ma_aus_name(conn, name)
    if art in SAMMEL and ma_id is None and endung(name) == ".pdf":
        return [i for i in lohn_sammel(conn, inhalt, name, wer, quelle=quelle, art=art) if i]
    text = " ".join(seiten_text(inhalt)[:1]) if endung(name) == ".pdf" else ""
    if ma_id is None and text:
        karte = persnr_karte(conn)
        nr = persnr_aus_text(text, karte)
        ma_id = karte.get(nr) if nr else None
    zr = zeitraum_aus_text(name) or zeitraum_aus_text(text)
    i = anlegen(conn, inhalt, ma_id=ma_id, art=art, zeitraum=zr, titel=re.sub(r"\.[^.]+$", "", name)[:200],
                dateiname=name, quelle=quelle, wer=wer, doppelt_pruefen=True,
                hinweis=(hinweis or f"Import aus {name}") + ("" if ma_id else " – Mitarbeiter nicht erkannt"))
    return [i] if i else []


def eingang_einlesen(conn):
    """Unterlagen-Eingang: lose Dateien (Art/Mitarbeiter am Namen, Sammel-PDFs nach Pers.-Nr.) und
    <Personalnummer>/[<Art>/]Datei → Entwürfe. Verarbeitetes wandert nach „verarbeitet/“."""
    n = 0
    stempel = dt.datetime.now(TZ).strftime("%Y-%m-%d_%H%M")
    if config.NC_ORDNER_UNTERLAGEN_EINGANG:
        ein = config.NC_ORDNER_UNTERLAGEN_EINGANG.strip("/")
        karte = persnr_karte(conn)
        for o in nextcloud.ordner_liste(ein):
            if not o["ordner"]:   # lose Datei direkt im Ordner: Art und Mitarbeiter aus dem Namen erkennen
                st, inhalt, _ = nextcloud.datei_lesen(f"{ein}/{o['name']}")
                if st != 200 or not inhalt:
                    continue
                try:
                    n += len(eingang_datei(conn, o["name"], inhalt))
                    nextcloud.verschieben(f"{ein}/{o['name']}", f"{ein}/verarbeitet/{stempel}/{o['name']}")
                except UnterlagenFehler as e:
                    L.warning("Eingang %s: %s", o["name"], e)
                    nextcloud.verschieben(f"{ein}/{o['name']}", f"{ein}/fehler/{stempel}/{o['name']}")
                continue
            if o["name"] in ("verarbeitet", "fehler"):
                continue
            nr = re.match(r"\d+", o["name"])
            ma_id = karte.get(nr.group(0)) if nr else None
            dateien = []
            for f in nextcloud.ordner_liste(f"{ein}/{o['name']}"):
                if f["ordner"]:
                    art = _art_aus_name(f["name"]) or "sonstiges"
                    dateien += [(f"{f['name']}/{g['name']}", art) for g in
                                nextcloud.ordner_liste(f"{ein}/{o['name']}/{f['name']}") if not g["ordner"]]
                else:
                    dateien.append((f["name"], _art_aus_name(f["name"]) or "sonstiges"))
            stapel = uuid.uuid4().hex
            for rel, art in dateien:
                pfad = f"{ein}/{o['name']}/{rel}"
                st, inhalt, _ = nextcloud.datei_lesen(pfad)
                if st != 200 or not inhalt:
                    continue
                name = rel.rsplit("/", 1)[-1]
                try:
                    pruefen(inhalt, name)
                    text = " ".join(seiten_text(inhalt)[:1]) if endung(name) == ".pdf" else ""
                    ma = ma_id or ma_aus_name(conn, name)   # Export mancher Lohnprogramme: Ordner heißt wie die Firma, Pers.-Nr. steckt im Dateinamen
                    if not ma and text:
                        nr = persnr_aus_text(text, karte)
                        ma = karte.get(nr) if nr else None
                    zr = zeitraum_aus_text(name) or zeitraum_aus_text(text)
                    anlegen(conn, inhalt, ma_id=ma, art=art, zeitraum=zr,
                            titel=None if zr else re.sub(r"\.[^.]+$", "", name)[:200], dateiname=name, quelle="eingang",
                            wer="Eingangsordner", stapel=stapel,
                            hinweis=f"Import aus {o['name']}/{rel}" + ("" if ma else " – Mitarbeiter nicht erkannt"),
                            doppelt_pruefen=True)
                    nextcloud.verschieben(pfad, f"{ein}/verarbeitet/{stempel}/{o['name']}/{rel}")
                    n += 1
                except UnterlagenFehler as e:
                    L.warning("Unterlagen-Eingang %s: %s", pfad, e)
                    nextcloud.verschieben(pfad, f"{ein}/fehler/{stempel}/{o['name']}/{rel}")
            _leere_ordner_loeschen(ein, o["name"])
    return n


def _leere_ordner_loeschen(ein, name):
    """Unterordner und Ordner  entfernen, wenn alles verarbeitet und nichts mehr darin ist."""
    wurzel = f"{ein}/{name}"
    for f in nextcloud.ordner_liste(wurzel):
        if f["ordner"] and nextcloud.ordner_leer(f"{wurzel}/{f['name']}"):
            nextcloud.datei_loeschen(f"{wurzel}/{f['name']}")
    if nextcloud.ordner_leer(wurzel):
        nextcloud.datei_loeschen(wurzel)


def archiv_kopie(d, inhalt, ma_name):
    """Optionale Kopie freigegebener Unterlagen in die Nextcloud (Ordner nur für die Leitung)."""
    if not (config.NC_ORDNER_ARCHIV and nextcloud.aktiv()):
        return
    from .export import _dateiname
    pfad = f"{config.NC_ORDNER_ARCHIV.strip('/')}/{_dateiname(ma_name or 'Allgemein')}/{d['dateiname']}"
    try:
        nextcloud.datei_hochladen(pfad, inhalt, typ(d["dateiname"]))
    except Exception as e:
        L.warning("Archiv-Kopie %s: %s", pfad, e)
