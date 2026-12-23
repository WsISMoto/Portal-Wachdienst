<img src="app/static/icon-192.png" width="96" align="right" alt="Symbol von Portal Wachdienst">

# Portal Wachdienst

Web-App für Mitarbeiter von Wachdiensten und Sicherheitsunternehmen: stempeln, Urlaub beantragen, Dienstplan und Lohnabrechnung ansehen. Läuft auf eurem eigenen Server und ergänzt das Windows-Programm [Dienstplan Wachdienst](https://github.com/WsISMoto/Dienstplan-Wachdienst).

*Self-hosted employee portal for security companies: time clock, leave requests, shift plan, payslips, CSV payroll export (Python, Docker, PostgreSQL). User interface and guide are in German.*

Das Projekt ist **mit Hilfe von KI und einem Wachdienst** entstanden.

| Mitarbeiter am Handy | Leitung |
|---|---|
| <img src="docs/bilder/handy.png" width="250" alt="Stempeln am Handy"> | <img src="docs/bilder/leitung.png" width="560" alt="Übersicht der Leitung"> |

Alle Namen in den Bildern sind erfunden.

## Was es kann

**Mitarbeiter** (im Browser am Handy oder PC, keine App aus dem Store nötig):

- **Stempeln:** Kommen, Pause, Bereitschaft, Gehen, auf Wunsch mit Standort
- **Anträge:** Urlaub, Krankmeldung, vergessene Zeiten nachtragen
- **Dienste:** eigener Dienstplan, freie Dienste übernehmen, bei Ausfällen einspringen
- **Unterlagen:** Lohnabrechnung, Stundennachweis und Bescheinigungen
- **Info und Unterweisung:** Mitteilungen lesen und bestätigen, jährliche Unterweisung mit Fragen

**Leitung:** Anträge entscheiden, Zeiten korrigieren, Unterlagen freigeben, Monat abschließen, [Lohn-Export](#lohn-export).

## Was ihr braucht

| | |
|---|---|
| Server | Linux mit Docker, gemietet oder im Büro |
| Adresse | eigene Domain mit HTTPS, z. B. `portal.beispiel.de` |
| Cloud | **Nextcloud**, eigene oder gemietete. Andere Clouds gehen hier nicht |
| Planung | [Dienstplan Wachdienst](https://github.com/WsISMoto/Dienstplan-Wachdienst/releases/latest) ab Version 1.1.0 |
| Mailkonto | empfohlen, für Einladungen und Erinnerungen |

Ohne Erfahrung mit Linux-Servern holt euch bitte Hilfe. Auf dem Portal liegen Lohnabrechnungen und Krankmeldungen.

**➡ [Schritt-für-Schritt-Anleitung](INSTALLATION.md)**: Server einrichten, mit dem Dienstplan verbinden, Mitarbeiter einladen

## Nur ausprobieren

Mit Python 3.13 läuft das Portal ohne Server und ohne Nextcloud auf eurem PC, mit erfundenen Beispieldaten:

```
python -m pip install -r requirements.txt
python werkzeuge/demo.py
```

Danach <http://localhost:8085/auth/dev> öffnen. Meldet euch als `chef` mit der Rolle Leitung oder als `anna` mit der Rolle Mitarbeiter an. Diese Anmeldung ohne Passwort ist nur für die Demo gedacht.

## Lohn-Export

**Leitung → Monat → Lohn-Export (ZIP)** erstellt CSV-Dateien für Excel und Lohnprogramme:

| Datei | Inhalt |
|---|---|
| `Monatssummen_JJJJ-MM.csv` | eine Zeile je Mitarbeiter |
| `Schichten_JJJJ-MM.csv` | jede einzelne Schicht |
| `Lohnarten_JJJJ-MM.csv` | Personalnummer, Lohnart, Wert; nur wenn ihr Lohnartnummern eintragt |

Spalten, Trennzeichen, Dezimalzeichen und Lohnartnummern wählt ihr in der `.env`.

**Pausen beachten:** „Brutto“ ist die Zeit von Kommen bis Gehen. „Netto“ zieht die gesetzliche Mindestpause ab. Nacht-, Sonntags- und Feiertagsstunden sind immer brutto, weil das Portal nicht weiß, wann die Pause lag. Vergleicht den ersten Export mit eurer bisherigen Abrechnung, bevor ihr ihn verwendet.

## Datenschutz: ihr seid verantwortlich

Wer das Portal betreibt, ist für die Daten seiner Mitarbeiter verantwortlich, nicht die Ersteller dieser Software. Verarbeitet werden unter anderem **Standorte beim Stempeln, Krankmeldungen und Lohnabrechnungen**. Klärt vor dem Start mindestens:

- Information der Mitarbeiter: Die [mitgelieferte Datenschutzerklärung](app/static/datenschutz.html) ist nur ein **Muster**. Lasst sie prüfen.
- Beteiligung des Betriebsrats, falls vorhanden
- Ob ihr den Standort wirklich braucht. Mit `STANDORT_PFLICHT=0` ist er freiwillig.
- Prüfung, ob eine Datenschutz-Folgenabschätzung nötig ist
- Verträge mit Server-, Nextcloud- und Mailanbieter
- Löschfristen, Sicherungen und wer als Leitung Zugriff hat

Die mitgelieferten Texte und Fragen der Unterweisung sind ebenfalls nur Beispiele. Prüft sie und ergänzt eure Objekte, bevor ihr sie freigebt. **Nichts hier ist Rechtsberatung.**

## Sicherheit

- Anmeldung mit Passwort **und** Code aus einer Authenticator-App
- Unterlagen liegen verschlüsselt auf dem Server
- Das Portal ist nur über euren HTTPS-Zugang erreichbar, die Datenbank gar nicht von außen

Haltet Server und Portal aktuell. Eine Sicherheitslücke meldet ihr bitte nicht öffentlich, sondern über [Report a vulnerability](https://github.com/WsISMoto/Portal-Wachdienst/security/advisories/new).

## Selbst anpassen

Ihr dürft den Quellcode ändern und an euren Betrieb anpassen.

| Ordner | Inhalt |
|---|---|
| `app` | Portal (Python, Starlette) |
| `app/static` | Oberfläche (HTML, JavaScript) |
| `tests` | Tests: `python -m pip install pytest` und `python -m pytest` |
| `werkzeuge` | Start, Sicherung, Demo |

Passend dazu: [Dienstplan Wachdienst](https://github.com/WsISMoto/Dienstplan-Wachdienst) und [Wächterkontrolle](https://github.com/WsISMoto/Waechterkontrolle), das Kontrollsystem mit QR-Codes für die Streife.

## Lizenz

[MIT mit Commons Clause](LICENSE). Der Quellcode ist einsehbar, das Projekt ist aber wegen des Verkaufsverbots kein „Open Source“ im strengen Sinn.

- ✅ kostenlos nutzen, auch im eigenen Wachdienst
- ✅ ändern, anpassen und kostenlos weitergeben, mit Lizenzhinweis
- ❌ verkaufen, vermieten oder als bezahlten Dienst anbieten

Verbindlich ist der Text in [LICENSE](LICENSE). Verwendete Bibliotheken stehen in [DRITTLIZENZEN.md](DRITTLIZENZEN.md).

Die Software wird ohne Gewähr bereitgestellt. Es gibt keinen Anspruch auf Support. Fehler könnt ihr unter [Issues](https://github.com/WsISMoto/Portal-Wachdienst/issues) melden. Schreibt dort bitte keine Mitarbeiterdaten, Passwörter oder Inhalte eurer `.env` hinein.
