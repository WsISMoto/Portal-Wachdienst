#!/bin/sh
# Nächtliche Datenbanksicherung (läuft im Container „portal-wachdienst-sicherung“).
# Legt /sicherung/portal-wachdienst_JJJJ-MM-TT.sql.gz ab und löscht Sicherungen älter als SICHERUNG_TAGE.
# Wiederherstellen: siehe INSTALLATION.md
set -u
UHRZEIT="${SICHERUNG_UHRZEIT:-02:30}"
TAGE="${SICHERUNG_TAGE:-30}"

sichern() {
  datei="/sicherung/portal-wachdienst_$(date +%Y-%m-%d).sql.gz"
  if pg_dump --no-owner --clean --if-exists | gzip > "$datei.tmp"; then
    mv "$datei.tmp" "$datei"
    echo "$(date '+%F %T') Sicherung ok: $datei"
  else
    rm -f "$datei.tmp"
    echo "$(date '+%F %T') FEHLER bei der Sicherung" >&2
  fi
  # Unterlagen (Lohnabrechnungen usw.) – liegen bereits verschlüsselt vor; der Schlüssel steht NUR in der .env
  if [ -d /unterlagen ] && [ -n "$(ls -A /unterlagen 2>/dev/null)" ]; then
    udatei="/sicherung/portal-wachdienst-unterlagen_$(date +%Y-%m-%d).tar"
    if tar -cf "$udatei.tmp" -C /unterlagen .; then
      mv "$udatei.tmp" "$udatei"
      echo "$(date '+%F %T') Unterlagen gesichert: $udatei"
    else
      rm -f "$udatei.tmp"
      echo "$(date '+%F %T') FEHLER bei der Sicherung der Unterlagen" >&2
    fi
  fi
  # alte Sicherungen löschen
  find /sicherung \( -name 'portal-wachdienst_*.sql.gz' -o -name 'portal-wachdienst-unterlagen_*.tar' \) -mtime +"$TAGE" -delete
}

echo "Sicherung täglich um $UHRZEIT Uhr, aufbewahrt $TAGE Tage"
sichern   # einmal direkt beim Start
while true; do
  sleep 50
  if [ "$(date +%H:%M)" = "$UHRZEIT" ]; then
    sichern
    sleep 70
  fi
done
