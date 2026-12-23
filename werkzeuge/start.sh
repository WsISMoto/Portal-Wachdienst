#!/bin/sh
# Start im Container: Unterlagen-Ordner anlegen und dem Benutzer „portal“ geben,
# dann das Portal ohne Root-Rechte starten.
set -e
ORDNER="${UNTERLAGEN_ORDNER:-/srv/unterlagen}"
mkdir -p "$ORDNER"
chown -R portal:portal "$ORDNER"   # -R: auch nach einer Wiederherstellung mit sudo tar
chmod 700 "$ORDNER"
exec setpriv --reuid=portal --regid=portal --init-groups \
  uvicorn app.main:app --host 0.0.0.0 --port 8085 --proxy-headers --forwarded-allow-ips "${TRUSTED_PROXY:-*}"
