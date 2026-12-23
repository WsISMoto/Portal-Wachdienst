# -*- coding: utf-8 -*-
"""Nextcloud-Anbindung: Dateien (WebDAV), Kalender (CalDAV), Benachrichtigungen an die Leitung.

Die Anmeldung am Portal läuft NICHT über die Nextcloud (eigene Zugänge, siehe konten.py).
Alles hier läuft über ein technisches Dienstkonto (NC_SERVICE_USER + App-Passwort).
Für Benachrichtigungen an andere Benutzer muss das Dienstkonto Administrator sein.
"""
import datetime as dt
import logging
import urllib.parse
import uuid

import httpx

from . import config

log = logging.getLogger("portal.nextcloud")
q = lambda s: urllib.parse.quote(s, safe="")


def aktiv():
    return bool(config.NC_URL and config.NC_SERVICE_USER and config.NC_SERVICE_PASSWORD)


def _client(**kw):
    return httpx.Client(timeout=20, follow_redirects=False, **kw)


def _svc(method, url, **kw):
    with _client(auth=(config.NC_SERVICE_USER, config.NC_SERVICE_PASSWORD)) as c:
        return c.request(method, url, **kw)


# ----------------------------------------------------------------- Gruppen (für Benachrichtigungen an die Leitung)
def gruppen_mitglieder(gruppe):
    """Benutzer einer Gruppe: [{id, name}] (Dienstkonto braucht Admin- oder Subadmin-Rechte)."""
    r = _svc("GET", f"{config.NC_URL}/ocs/v2.php/cloud/groups/{q(gruppe)}/users/details?format=json",
             headers={"OCS-APIRequest": "true"})
    if r.status_code != 200:
        return []
    users = r.json()["ocs"]["data"]["users"]
    return [{"id": u["id"], "name": u.get("displayname") or u["id"]} for u in users.values()]


# ----------------------------------------------------------------- Dateien
def _dav(pfad):
    teile = [p for p in pfad.strip("/").split("/") if p]
    return f"{config.NC_URL}/remote.php/dav/files/{q(config.NC_SERVICE_USER)}/" + "/".join(q(p) for p in teile)


def ordner_anlegen(pfad):
    teile = [p for p in pfad.strip("/").split("/") if p]
    for i in range(1, len(teile) + 1):
        _svc("MKCOL", _dav("/".join(teile[:i])))   # 405 = gibt es schon


def datei_hochladen(pfad, inhalt, typ="application/octet-stream"):
    ordner_anlegen(pfad.rsplit("/", 1)[0])
    r = _svc("PUT", _dav(pfad), content=inhalt, headers={"Content-Type": typ})
    if r.status_code not in (200, 201, 204):
        raise RuntimeError(f"Hochladen {pfad}: HTTP {r.status_code}")


def datei_lesen(pfad, nur_wenn_neu=None):
    """→ (status, bytes|None, etag)."""
    h = {"If-None-Match": nur_wenn_neu} if nur_wenn_neu else {}
    r = _svc("GET", _dav(pfad), headers=h)
    return r.status_code, (r.content if r.status_code == 200 else None), r.headers.get("ETag")


def datei_schreiben_wenn_neu(pfad, inhalt):
    """PUT mit If-None-Match: * (für Sperrdateien). True = angelegt."""
    r = _svc("PUT", _dav(pfad), content=inhalt, headers={"If-None-Match": "*", "Content-Type": "application/json"})
    return r.status_code in (200, 201, 204)


def datei_loeschen(pfad):
    return _svc("DELETE", _dav(pfad)).status_code


def ordner_liste(pfad):
    """Inhalt eines Ordners (eine Ebene): [{name, ordner}] – [] wenn es ihn nicht gibt."""
    return _auflisten(pfad) or []


def ordner_leer(pfad):
    """True nur, wenn der Ordner sicher leer ist – bei einer Serverstörung False (nichts auf Verdacht löschen)."""
    return _auflisten(pfad) == []


def _auflisten(pfad):
    """Wie ordner_liste, aber None, wenn der Ordner fehlt oder sich nicht lesen lässt."""
    import xml.etree.ElementTree as ET
    body = ('<?xml version="1.0"?><d:propfind xmlns:d="DAV:"><d:prop><d:resourcetype/></d:prop></d:propfind>')
    r = _svc("PROPFIND", _dav(pfad).rstrip("/") + "/", content=body,
             headers={"Depth": "1", "Content-Type": "application/xml"})
    if r.status_code != 207:
        return None
    basis = urllib.parse.urlparse(_dav(pfad)).path.rstrip("/")
    out = []
    for resp in ET.fromstring(r.content).findall("{DAV:}response"):
        href = urllib.parse.unquote(urllib.parse.urlparse(resp.findtext("{DAV:}href") or "").path).rstrip("/")
        if href == urllib.parse.unquote(basis):
            continue
        ordner = resp.find(".//{DAV:}resourcetype/{DAV:}collection") is not None
        out.append({"name": href.rsplit("/", 1)[-1], "ordner": ordner})
    return out


def verschieben(von, nach):
    ordner_anlegen(nach.rsplit("/", 1)[0])
    r = _svc("MOVE", _dav(von), headers={"Destination": _dav(nach), "Overwrite": "T"})
    return r.status_code in (201, 204)


# ----------------------------------------------------------------- Kalender
def _kal_url(uid=""):
    base = f"{config.NC_URL}/remote.php/dav/calendars/{q(config.NC_SERVICE_USER)}/{q(config.NC_KALENDER)}/"
    return base + (f"{uid}.ics" if uid else "")


def kalender_anlegen():
    body = (f'<?xml version="1.0"?><c:mkcalendar xmlns:d="DAV:" xmlns:c="urn:ietf:params:xml:ns:caldav">'
            f'<d:set><d:prop><d:displayname>{config.NC_KALENDER_NAME}</d:displayname>'
            f'<c:supported-calendar-component-set><c:comp name="VEVENT"/></c:supported-calendar-component-set>'
            f'</d:prop></d:set></c:mkcalendar>')
    r = _svc("MKCALENDAR", _kal_url(), content=body, headers={"Content-Type": "application/xml"})
    return r.status_code in (201, 405)


def _ics_text(s):
    return s.replace("\\", "\\\\").replace(";", "\\;").replace(",", "\\,").replace("\n", "\\n")


def termin_setzen(uid, titel, von, bis, beschreibung=""):
    """Ganztägiger Termin von–bis (beide einschließlich)."""
    uid = uid or uuid.uuid4().hex
    stamp = dt.datetime.now(dt.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    ics = "\r\n".join([
        "BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//Portal Wachdienst//DE", "BEGIN:VEVENT",
        f"UID:{uid}", f"DTSTAMP:{stamp}", f"DTSTART;VALUE=DATE:{von:%Y%m%d}",
        f"DTEND;VALUE=DATE:{bis + dt.timedelta(days=1):%Y%m%d}", f"SUMMARY:{_ics_text(titel)}",
        f"DESCRIPTION:{_ics_text(beschreibung)}", "TRANSP:TRANSPARENT", "END:VEVENT", "END:VCALENDAR", ""])
    r = _svc("PUT", _kal_url(uid), content=ics.encode(), headers={"Content-Type": "text/calendar; charset=utf-8"})
    if r.status_code == 404 and kalender_anlegen():
        r = _svc("PUT", _kal_url(uid), content=ics.encode(), headers={"Content-Type": "text/calendar; charset=utf-8"})
    if r.status_code not in (200, 201, 204):
        raise RuntimeError(f"Kalender: HTTP {r.status_code}")
    return uid


def termin_loeschen(uid):
    return _svc("DELETE", _kal_url(uid)).status_code


# ----------------------------------------------------------------- Benachrichtigungen
def benachrichtigen(user, kurz, lang=""):
    """Nextcloud-Benachrichtigung (erscheint auch als Push in der Nextcloud-App auf dem Handy)."""
    if not aktiv() or not user:
        return False
    try:
        r = _svc("POST", f"{config.NC_URL}/ocs/v2.php/apps/notifications/api/v2/admin_notifications/{q(user)}",
                 data={"shortMessage": kurz[:255], "longMessage": lang[:4000]}, headers={"OCS-APIRequest": "true"})
        return r.status_code == 200
    except httpx.HTTPError as e:
        log.warning("Benachrichtigung an %s fehlgeschlagen: %s", user, e)
        return False
