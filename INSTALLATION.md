# Portal Wachdienst einrichten

Die Anleitung gilt für einen Server mit Ubuntu 24.04. `portal.beispiel.de` und `cloud.beispiel.de` ersetzt ihr überall durch eure Adressen.

1. [Nextcloud vorbereiten](#1-nextcloud-vorbereiten)
2. [Portal auf den Server holen](#2-portal-auf-den-server-holen)
3. [Einstellungen eintragen](#3-einstellungen-eintragen)
4. [Starten und HTTPS einrichten](#4-starten-und-https-einrichten)
5. [Mit dem Dienstplan verbinden](#5-mit-dem-dienstplan-verbinden)
6. [Mitarbeiter einladen](#6-mitarbeiter-einladen)

Danach: [Sicherung](#sicherung) · [Aktualisieren](#aktualisieren) · [Portal wieder abschalten](#portal-wieder-abschalten) · [Wenn etwas nicht klappt](#wenn-etwas-nicht-klappt)

## 1. Nextcloud vorbereiten

Dienstplan und Portal tauschen ihre Daten über zwei Ordner in der Nextcloud aus. Dafür braucht ihr zwei Benutzer. Benutzt für keinen davon das Administratorkonto.

| Benutzer | Wofür | Ordner |
|---|---|---|
| `dienstplan` | Windows-Programm | `Dienstplan-Wachdienst` |
| `portal-wachdienst` | Portal | `Portal-Wachdienst` |

1. Richtet zuerst [Dienstplan Wachdienst](https://github.com/WsISMoto/Dienstplan-Wachdienst#6-mit-mehreren-pcs-planen-optional) mit dem Benutzer `dienstplan` ein und speichert den Plan auf der Nextcloud. Dabei entsteht der Ordner `Dienstplan-Wachdienst`.
2. Legt den Benutzer `portal-wachdienst` an.
3. Als `dienstplan` anmelden und den Ordner `Dienstplan-Wachdienst` für `portal-wachdienst` freigeben, **mit Schreibrecht** (Bearbeiten, Erstellen, Löschen).
4. Als `portal-wachdienst` anmelden. Der Ordner `Dienstplan-Wachdienst` muss dort in der obersten Ebene liegen. Fragt die Nextcloud nach, die Freigabe annehmen.
5. Unter **Einstellungen → Sicherheit** ein **App-Passwort** erstellen und notieren.

## 2. Portal auf den Server holen

```bash
sudo apt update
sudo apt install -y git docker.io docker-compose-v2
git clone https://github.com/WsISMoto/Portal-Wachdienst.git ~/portal-wachdienst
cd ~/portal-wachdienst
cp .env.example .env
chmod 600 .env
```

## 3. Einstellungen eintragen

Diesen Befehl **dreimal** ausführen. Jede Ausgabe ist ein eigener Zufallswert:

```bash
openssl rand -hex 32
```

Dann `nano .env` öffnen und mindestens diese Zeilen ausfüllen:

| Zeile | Wert |
|---|---|
| `DB_PASSWORD` | erster Zufallswert |
| `SECRET_KEY` | zweiter Zufallswert |
| `UNTERLAGEN_SCHLUESSEL` | dritter Zufallswert |
| `BASE_URL` | `https://portal.beispiel.de` |
| `FIRMA` | Name eures Wachdienstes |
| `NC_URL` | `https://cloud.beispiel.de` |
| `NC_SERVICE_PASSWORD` | App-Passwort aus Schritt 1 |
| `BUNDESLAND` | dasselbe wie im Dienstplan, z. B. `NI` |
| `SMTP_…` | Zugang eures Mailanbieters |
| `FIRMA_NAME` bis `DATENSCHUTZ_STAND` | Angaben für die Datenschutzerklärung |

> ⚠️ **Bewahrt den `UNTERLAGEN_SCHLUESSEL` zusätzlich getrennt auf**, z. B. im Passwort-Manager. Ohne ihn sind alle gespeicherten Lohnabrechnungen verloren, auch die in der Sicherung. Ändert ihn nie, solange Unterlagen gespeichert sind.

`DEV_LOGIN` muss auf `0` bleiben. Sonst kann sich jeder ohne Passwort anmelden.

Alle weiteren Einstellungen sind in der `.env` erklärt, z. B. Standort, Antragsarten und Lohn-Export. Änderungen gelten nach `sudo docker compose up -d`.

## 4. Starten und HTTPS einrichten

```bash
sudo docker compose up -d --build
curl http://127.0.0.1:8085/gesund
```

Das Portal ist jetzt nur auf dem Server selbst erreichbar. Für den Zugang von außen:

1. Bei eurem Domainanbieter `portal.beispiel.de` auf die IP-Adresse des Servers zeigen lassen.
2. Die Ports 80 und 443 zum Server öffnen, bei einem Server im Büro auch im Router. **Port 8085 nie nach außen öffnen.**
3. Caddy installieren. Es holt das HTTPS-Zertifikat selbst:

   ```bash
   sudo apt install -y caddy
   sudo nano /etc/caddy/Caddyfile
   ```

   Den Inhalt der Datei ersetzen durch:

   ```
   portal.beispiel.de {
       reverse_proxy 127.0.0.1:8085
   }
   ```

   ```bash
   sudo systemctl reload caddy
   ```

4. `https://portal.beispiel.de` öffnen. Es erscheint die Anmeldung.

<details>
<summary>Ihr benutzt schon einen anderen Proxy, z. B. den Nginx Proxy Manager?</summary>

Leitet `portal.beispiel.de` an Port `8085` weiter und erzwingt HTTPS. Läuft der Proxy auf einem anderen Rechner oder selbst in einem Docker-Container, erreicht er `127.0.0.1` nicht. Tragt dann in der `.env` bei `PORT_BINDUNG` die interne IP-Adresse des Servers ein und gebt den Port per Firewall nur für den Proxy frei. Achtung: Docker umgeht die Firewall `ufw`. Nutzt dafür die Kette `DOCKER-USER` oder die Firewall eures Anbieters.

</details>

### Ersten Zugang für die Leitung anlegen

```bash
sudo docker compose exec app python -m app.konten einladen --name "Vorname Nachname" --benutzer vorname.nachname --email name@beispiel.de --rolle leitung
```

1. Den ausgegebenen Link öffnen.
2. Den QR-Code mit einer Authenticator-App scannen, z. B. von Google oder Microsoft.
3. Passwort festlegen und den Code eingeben.

Die Leitungsansicht liegt unter `https://portal.beispiel.de/leitung`. Prüft gleich den Mailversand:

```bash
sudo docker compose exec app python -m app.konten mailtest name@beispiel.de
```

## 5. Mit dem Dienstplan verbinden

> **Wichtig:** Auf **allen** PCs muss Dienstplan Wachdienst 1.1.0 oder neuer laufen. Speichert noch ein PC mit Version 1.0.0, gehen die Veröffentlichungen für das Portal verloren.

1. Ein paar Minuten nach dem Start legt das Portal in der Nextcloud den Ordner `Portal-Wachdienst` an. Meldet euch dort als `portal-wachdienst` an und gebt ihn für `dienstplan` frei, **mit Schreibrecht**. Gebt ihn **nicht** für Mitarbeiter frei: Dort liegen auch Lohnunterlagen.
2. Als `dienstplan` prüfen, dass `Dienstplan-Wachdienst` und `Portal-Wachdienst` **nebeneinander** in der obersten Ebene liegen.
3. Im Dienstplan unter **Einstellungen** das Häkchen **Mit dem Portal verbinden** setzen und **Speichern**. Es gilt für alle PCs.

Links erscheinen jetzt **Soll / Ist** und **Dokumente**. So arbeiten beide zusammen:

| Im Portal | Im Dienstplan |
|---|---|
| Mitarbeiter beantragt Urlaub | erscheint als „U?“ im Plan |
| Leitung genehmigt Urlaub | wird eingetragen, auch wenn kein PC läuft |
| Mitarbeiter stempelt | erscheint unter **Soll / Ist** |
| Mitarbeiter sieht den Monat | nachdem ihr ihn beim **Versenden** im Portal veröffentlicht habt |
| Mitarbeiter übernimmt einen offenen Dienst | wird nach Bestätigung der Leitung eingetragen |

Das Portal gleicht alle 5 Minuten ab. Es kann also einen Moment dauern.

## 6. Mitarbeiter einladen

1. **Leitung → Mitarbeiter → Mitarbeiter anlegen:** Name und Personalnummer eintragen, beim **Dienstplan** den passenden Mitarbeiter auswählen. Die Personalnummer muss mit eurem Lohnprogramm übereinstimmen: Danach werden Lohnabrechnungen zugeordnet.
2. **Leitung → Zugänge → Zugang anlegen und einladen:** Rolle und Mitarbeiter auswählen. Die Einladung kommt per Mail und gilt 7 Tage. Ohne Mailkonto gebt ihr den Link selbst weiter.
3. Der Mitarbeiter öffnet den Link, richtet die Authenticator-App ein und legt sein Passwort fest.
4. Am Handy die Seite über das Browsermenü **zum Startbildschirm** hinzufügen. Dann startet sie wie eine App.

| Rolle | Darf |
|---|---|
| Mitarbeiter | eigene Zeiten, Anträge, Dienste und Unterlagen |
| Revierleiter | zusätzlich den Gesamtplan ansehen |
| Leitung | alles |

Probiert alles zuerst mit einem Mitarbeiter aus: stempeln, Urlaub beantragen und genehmigen, eine Probe-Abrechnung hochladen und freigeben.

## Sicherung

Jede Nacht legt das Portal Datenbank und Unterlagen im Ordner `sicherung` ab und behält sie 30 Tage. Kopiert diesen Ordner regelmäßig auf ein **zweites Gerät**. Sichert auch die `.env`, aber getrennt davon: Darin steht der Schlüssel zu den Unterlagen.

Wiederherstellen (Datum anpassen). **Das ersetzt den aktuellen Stand:**

```bash
cd ~/portal-wachdienst
sudo docker compose stop app
sudo gunzip -c sicherung/portal-wachdienst_2027-01-15.sql.gz | sudo docker compose exec -T db psql -U portal -d portal
sudo tar -xf sicherung/portal-wachdienst-unterlagen_2027-01-15.tar -C daten/unterlagen
sudo docker compose start app
```

Probiert das Wiederherstellen einmal aus, bevor ihr euch darauf verlasst.

## Aktualisieren

```bash
cd ~/portal-wachdienst
git pull
sudo docker compose up -d --build
```

`.env`, `daten` und `sicherung` bleiben dabei unverändert.

## Portal wieder abschalten

1. Im Dienstplan das Häkchen **Mit dem Portal verbinden** entfernen und speichern.
2. Auf dem Server `sudo docker compose down` ausführen.

Der Dienstplan funktioniert danach wie vorher ohne Portal. Die Portal-Daten bleiben im Ordner `daten` erhalten. Beachtet die Aufbewahrungsfristen für Arbeitszeiten und Lohnunterlagen, bevor ihr ihn löscht.

## Wenn etwas nicht klappt

| Problem | Lösung |
|---|---|
| Portal startet nicht | `sudo docker compose logs --tail 50 app` zeigt den Grund |
| Alle müssen sich nach jedem Neustart neu anmelden | In der `.env` fehlt ein eigener `SECRET_KEY` |
| Soll / Ist bleibt leer oder „portal.json fehlt“ | Liegen beide Ordner beim Benutzer `dienstplan` nebeneinander? Hat jeder Benutzer Schreibrecht auf den Ordner des anderen? |
| Mitarbeiter sieht keinen Dienstplan | Ist er unter **Mitarbeiter** dem Dienstplan zugeordnet? Ist der Monat veröffentlicht? |
| Handy verloren | **Leitung → Zugänge → Neuer Link**, für die Leitung selbst: `sudo docker compose exec app python -m app.konten zuruecksetzen vorname.nachname` |
| Keine Mails | `mailtest` aus Schritt 4 ausführen. Port 587 gehört zu `starttls`, Port 465 zu `ssl` |

Schickt Fehlermeldungen nie ungeprüft weiter: Sie können Namen enthalten, und die `.env` enthält eure Passwörter.
