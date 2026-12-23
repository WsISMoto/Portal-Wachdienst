# -*- coding: utf-8 -*-
"""Verschlüsselte Dateiablage für Unterlagen (AES-256-GCM).

Der Schlüssel steht in UNTERLAGEN_SCHLUESSEL (.env) und gehört NICHT in dieselbe Sicherung wie der Ordner.
Ohne Schlüssel speichert das Portal keine Unterlagen (es gibt bewusst keinen unverschlüsselten Rückfall).
"""
import base64
import binascii
import os
import re
import secrets

from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from . import config

KENNUNG = b"PWDA1"


class AblageFehler(Exception):
    pass


def _schluessel():
    s = config.UNTERLAGEN_SCHLUESSEL.strip()
    if not s:
        raise AblageFehler("Unterlagen sind nicht eingerichtet: UNTERLAGEN_SCHLUESSEL fehlt in der .env")
    try:
        k = bytes.fromhex(s) if re.fullmatch(r"[0-9a-fA-F]{64}", s) else base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))
    except (ValueError, binascii.Error):
        k = b""
    if len(k) != 32:
        raise AblageFehler("UNTERLAGEN_SCHLUESSEL muss 32 Byte haben (openssl rand -hex 32)")
    return k


def aktiv():
    try:
        _schluessel()
        return True
    except AblageFehler:
        return False


def _pfad(name):
    if not re.fullmatch(r"[0-9a-f]{32}\.bin", name or ""):
        raise AblageFehler("ungültiger Dateiname")
    return os.path.join(config.UNTERLAGEN_ORDNER, name[:2], name)


def speichern(inhalt: bytes) -> str:
    k = _schluessel()
    name = secrets.token_hex(16) + ".bin"
    p = _pfad(name)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    nonce = secrets.token_bytes(12)
    daten = KENNUNG + nonce + AESGCM(k).encrypt(nonce, inhalt, KENNUNG + name.encode())
    tmp = p + ".tmp"
    with open(tmp, "wb") as f:
        f.write(daten)
    os.replace(tmp, p)
    return name


def lesen(name) -> bytes:
    k = _schluessel()
    with open(_pfad(name), "rb") as f:
        daten = f.read()
    if not daten.startswith(KENNUNG):
        raise AblageFehler("Datei ist beschädigt")
    nonce = daten[5:17]
    try:
        return AESGCM(k).decrypt(nonce, daten[17:], KENNUNG + name.encode())
    except Exception:
        raise AblageFehler("Datei lässt sich nicht entschlüsseln (falscher Schlüssel?)")


def loeschen(name):
    try:
        os.remove(_pfad(name))
    except FileNotFoundError:
        pass
