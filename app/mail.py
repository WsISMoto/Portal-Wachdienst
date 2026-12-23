# -*- coding: utf-8 -*-
"""E-Mail-Versand über SMTP (Einstellungen SMTP_* und MAIL_* in der .env)."""
import logging
import smtplib
import ssl
from email.message import EmailMessage
from email.utils import formatdate, make_msgid

from . import config

L = logging.getLogger("portal.mail")


def aktiv():
    return bool(config.SMTP_HOST and config.SMTP_ABSENDER)


def empfaenger_fuer(art, zusatz=()):
    """Wer bekommt eine Mail zu einem neuen Antrag dieser Art? zusatz: weitere Adressen, z. B. der Leitung
    (doppelte Adressen nur einmal)"""
    if not aktiv():
        return []
    liste = list(config.MAIL_ANTRAEGE) + (list(config.MAIL_KRANK) if art == "krank" else []) + list(zusatz)
    gesehen, out = set(), []
    for a in liste:
        if a.lower() not in gesehen:
            gesehen.add(a.lower())
            out.append(a)
    return out


def sicherheit():
    """Port 465 spricht immer direkt SSL – egal was in SMTP_SICHERHEIT steht (häufigster Einrichtungsfehler)."""
    if config.SMTP_PORT == 465:
        return "ssl"
    return config.SMTP_SICHERHEIT if config.SMTP_SICHERHEIT in ("ssl", "starttls", "keine") else "starttls"


def tipp(fehler):
    """Hinweis zu typischen SMTP-Fehlern für die Kommandozeile."""
    t = str(fehler).lower()
    if isinstance(fehler, (TimeoutError, smtplib.SMTPServerDisconnected)) or "timed out" in t:
        return ("Tipp: Zeitüberschreitung – Port/Verschlüsselung passen meist nicht zusammen: Port 587 = starttls, "
                "Port 465 = ssl. Oder der Server/Provider sperrt ausgehende Verbindungen auf diesem Port.")
    if isinstance(fehler, smtplib.SMTPAuthenticationError):
        return "Tipp: Benutzername oder Passwort (SMTP_USER / SMTP_PASSWORT) stimmen nicht."
    if "name or service not known" in t or "nodename" in t:
        return "Tipp: SMTP_HOST ist falsch geschrieben oder nicht erreichbar."
    return ""


def server_weg(e):
    """Der Mailserver ist gerade nicht erreichbar oder nimmt nichts an – trifft jede Mail, also später erneut versuchen."""
    if isinstance(e, smtplib.SMTPAuthenticationError):
        return True
    if isinstance(e, smtplib.SMTPResponseException):
        return e.smtp_code < 500
    return isinstance(e, OSError) and not isinstance(e, (smtplib.SMTPRecipientsRefused, smtplib.SMTPNotSupportedError))


def spaeter(e):
    """Lohnt ein neuer Versuch? Nicht bei endgültig abgelehnten Empfängern oder Mails."""
    if isinstance(e, smtplib.SMTPRecipientsRefused):
        return any(code < 500 for code, _ in e.recipients.values())
    return server_weg(e)


def senden(empfaenger, betreff, text, anhaenge=()):
    """Schickt eine Text-Mail an alle Empfänger (BCC untereinander nicht sichtbar). Blockiert – im Thread aufrufen.
    anhaenge = [(Dateiname, Bytes, „haupt/unter“)]."""
    if not aktiv() or not empfaenger:
        return False
    m = EmailMessage()
    m["From"] = config.SMTP_ABSENDER
    m["To"] = config.SMTP_ABSENDER
    m["Bcc"] = ", ".join(empfaenger)
    m["Subject"] = betreff
    m["Date"] = formatdate(localtime=True)
    m["Message-ID"] = make_msgid(domain=config.SMTP_ABSENDER.rpartition("@")[2] or None)
    m.set_content(text + "\n\n-- \nAutomatische Nachricht vom Portal\n")
    for name, inhalt, typ in anhaenge:
        haupt, _, unter = typ.partition("/")
        m.add_attachment(inhalt, maintype=haupt, subtype=unter or "octet-stream", filename=name)
    kontext = ssl.create_default_context()
    art = sicherheit()
    if art == "ssl":
        s = smtplib.SMTP_SSL(config.SMTP_HOST, config.SMTP_PORT, timeout=20, context=kontext)
    else:
        s = smtplib.SMTP(config.SMTP_HOST, config.SMTP_PORT, timeout=20)
    with s:
        if art == "starttls":
            s.starttls(context=kontext)
        if config.SMTP_USER:
            s.login(config.SMTP_USER, config.SMTP_PASSWORT)
        s.send_message(m, to_addrs=empfaenger)
    L.info("Mail an %d Empfänger: %s", len(empfaenger), betreff)
    return True
