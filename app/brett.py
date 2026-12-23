# -*- coding: utf-8 -*-
"""Informationen (bis 01.12.2026 „Schwarzes Brett“): allgemeine Informationen der Firma, z. B. aktueller Tarifvertrag.
Nur die Leitung veröffentlicht, alle aktiven Mitarbeiter lesen (Ehemalige nicht)."""
import datetime as dt

from sqlalchemy import and_, func, insert, or_, select, update

from .db import konto, mitarbeiter, mitteilung, mitteilung_anhang, mitteilung_gelesen, now_utc
from .unterlagen import heute, ist_ehemalig

SCHREIBEN = ("leitung",)


def _sichtbar():
    return and_(mitteilung.c.geloescht.is_not(True),
                or_(mitteilung.c.bis.is_(None), mitteilung.c.bis >= heute()))


def ungelesen(conn, konto_id):
    gelesen = select(mitteilung_gelesen.c.mitteilung_id).where(mitteilung_gelesen.c.konto_id == konto_id,
                                                                mitteilung_gelesen.c.gelesen.is_not(None))
    return conn.execute(select(func.count()).select_from(mitteilung).where(
        _sichtbar(), mitteilung.c.id.not_in(gelesen))).scalar() or 0


def liste(conn, u, alle=False):
    """Sichtbare Mitteilungen (angeheftete zuerst). Markiert sie für diesen Zugang als gelesen."""
    q = select(mitteilung).where(mitteilung.c.geloescht.is_not(True) if alle else _sichtbar())
    rows = conn.execute(q.order_by(mitteilung.c.angeheftet.desc(), mitteilung.c.erstellt.desc()).limit(100)
                        ).mappings().all()
    eigen = {r["mitteilung_id"]: r for r in conn.execute(select(mitteilung_gelesen).where(
        mitteilung_gelesen.c.konto_id == u["konto"])).mappings()}
    jetzt = now_utc()
    for r in rows:
        if r["id"] not in eigen:
            conn.execute(insert(mitteilung_gelesen).values(mitteilung_id=r["id"], konto_id=u["konto"], gelesen=jetzt))
    darf = u["rolle"] in SCHREIBEN
    anh = anhaenge(conn, [r["id"] for r in rows])
    out = []
    for r in rows:
        e = eigen.get(r["id"])
        out.append({"id": r["id"], "titel": r["titel"], "text": r["text"] or "", "von": r["von_name"],
                    "erstellt": r["erstellt"], "angeheftet": bool(r["angeheftet"]), "bis": r["bis"],
                    "bestaetigen": bool(r["bestaetigen"]), "anhaenge": anh.get(r["id"], []),
                    "neu": e is None, "bestaetigt": bool(e and e["bestaetigt"]),
                    "abgelaufen": bool(r["bis"] and r["bis"] < heute()),
                    "darf_verwalten": darf and (u["rolle"] == "leitung" or r["von_konto"] == u["konto"])})
    return out


def anhaenge(conn, mids):
    """{mitteilung_id: [{id, name, beschreibung, bild}]} – inkl. des einzelnen Anhangs alter Einträge (id 0)."""
    out = {}
    if not mids:
        return out
    for r in conn.execute(select(mitteilung.c.id, mitteilung.c.anhang_name, mitteilung.c.anhang_typ).where(
            mitteilung.c.id.in_(mids), mitteilung.c.anhang.is_not(None))).mappings():
        out.setdefault(r["id"], []).append({"id": 0, "name": r["anhang_name"], "beschreibung": "",
                                            "bild": (r["anhang_typ"] or "").startswith("image/")})
    for r in conn.execute(select(mitteilung_anhang).where(mitteilung_anhang.c.mitteilung_id.in_(mids))
                          .order_by(mitteilung_anhang.c.nr, mitteilung_anhang.c.id)).mappings():
        out.setdefault(r["mitteilung_id"], []).append({"id": r["id"], "name": r["name"],
                                                       "beschreibung": r["beschreibung"] or "",
                                                       "bild": (r["typ"] or "").startswith("image/")})
    return out


def empfaenger(conn):
    """Alle aktiven Zugänge, die das Brett sehen (ohne Ausgeschiedene): [{konto_id, name, email}]."""
    rows = conn.execute(select(konto.c.id, konto.c.name, konto.c.email, mitarbeiter.c.austritt).select_from(
        konto.outerjoin(mitarbeiter, mitarbeiter.c.id == konto.c.ma_id)).where(
        konto.c.aktiv.is_not(False), konto.c.pw_hash.is_not(None))).mappings().all()
    return [{"konto_id": r["id"], "name": r["name"], "email": r["email"]} for r in rows
            if not ist_ehemalig({"austritt": r["austritt"]})]


def stand(conn, mid):
    """Wer hat gelesen / bestätigt – für Verfasser und Leitung."""
    g = {r["konto_id"]: r for r in conn.execute(select(mitteilung_gelesen).where(
        mitteilung_gelesen.c.mitteilung_id == mid)).mappings()}
    out = []
    for e in empfaenger(conn):
        r = g.get(e["konto_id"])
        out.append({"name": e["name"], "gelesen": r["gelesen"] if r else None,
                    "bestaetigt": r["bestaetigt"] if r else None})
    return sorted(out, key=lambda x: (x["bestaetigt"] is not None, x["gelesen"] is not None, x["name"]))


def bestaetigen(conn, mid, konto_id):
    jetzt = now_utc()
    if conn.execute(select(mitteilung_gelesen.c.konto_id).where(
            mitteilung_gelesen.c.mitteilung_id == mid, mitteilung_gelesen.c.konto_id == konto_id)).first():
        conn.execute(update(mitteilung_gelesen).where(mitteilung_gelesen.c.mitteilung_id == mid,
                                                      mitteilung_gelesen.c.konto_id == konto_id)
                     .values(bestaetigt=jetzt))
    else:
        conn.execute(insert(mitteilung_gelesen).values(mitteilung_id=mid, konto_id=konto_id, gelesen=jetzt,
                                                       bestaetigt=jetzt))


def datum(text):
    if not text:
        return None
    try:
        return dt.date.fromisoformat(str(text))
    except ValueError:
        return None
