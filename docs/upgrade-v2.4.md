# Upgrade auf v2.4: Mails (#43, #14), Aussendungen (#35), QR-Code zum Überweisen (#36)

Von v2.3 auf v2.4. Die wichtigsten Änderungen:

- **Versand:** Mails gehen über die Brevo-API oder über einen eigenen SMTP-Server.
- **Aussendungen:** Der nächste Versand ist einstellbar, und ein Protokoll zeigt, was verschickt wurde.
- **Benachrichtigungen:** Mitglieder können bei Schwärzung und Aufbuchung eine Mail bekommen. Nach dem Update ist das ausgeschaltet.
- **QR-Code:** Auf der Buchen-Seite und in Mails gibt es einen Code zum Überweisen, sobald eine IBAN eingetragen ist.

**Das Update selbst verschickt keine Mails.** Die vollständige Liste der Änderungen steht im [CHANGELOG](../CHANGELOG.md).

## Neu & behoben

**Neu**
- Aussendungen: Rhythmus alle X Tage, an einem Wochentag oder an einem Tag im Monat. „Nächster Versand“ lässt sich ändern und löst den Versand aus.
- Aussendungen: neue Empfänger „Geschwärzte Mitglieder“, z. B. für eine monatliche Erinnerung.
- Versandprotokoll unter „Aussendungen“: Zeitpunkt, Empfänger, Gesendet, Wartet, Fehler. Ein Klick auf die Zeile zeigt den Text und jede einzelne Mail.
- Mails an Mitglieder bei Schwärzung und bei Aufbuchung, einzeln einschaltbar.
- Mail an die Admins, wenn eine Aussendung fehlschlägt.
- Mail-Vorlagen als Datei in `static/mail/`. Die Auswahl zeigt bei jeder Vorlage, woher sie kommt: `[Jinja]` oder `[Brevo]`.
- „Antworten an“: eigene Adresse für Antworten.
- Buchen-Seite: „Überweisen“ öffnet einen QR-Code für die Banking-App. Bei Geschwärzten gibt es zusätzlich „Jetzt überweisen“.

**Behoben**
- Buchen-Seite: „×“ und „−“ entfernen den richtigen Artikel.
- Inaktive Mitglieder und Artikel lassen sich nicht mehr buchen, auch nicht über eine noch offene Seite.
- Die Barliste scrollt nicht mehr um ein paar Pixel.
- Die Empfängerzahl vor dem Senden zählt nur Mitglieder mit E-Mail-Adresse.
- Ein ungültiger Rhythmus wird abgelehnt. Bisher wurde „0“ gespeichert und jede Minute verschickt.

## Neue Werte in der `.env`

Alle sind optional. Was mit „ja“ markiert ist, lässt sich auch im Adminpanel ändern.

| Variable | Bedeutung | Adminpanel |
|---|---|---|
| `SMTP_HOST` | Mailserver. Ist er gesetzt, geht alles über SMTP und nichts über die Brevo-API. | nein |
| `SMTP_PORT` | Standard 587 (STARTTLS), 465 für SSL | nein |
| `SMTP_USER`, `SMTP_PASSWORD` | Login. Das Passwort wird nur verschlüsselt gesendet. | nein |
| `SMTP_MAILS_PRO_MINUTE` | Standard 5 | ja |
| `ANTWORT_ADRESSE` | „Antworten an“, leer = Absender | ja |
| `MAIL_BEI_SCHWAERZUNG`, `MAIL_BEI_AUFBUCHUNG` | 1 = an, 0 = aus (Standard) | ja |
| `VORLAGE_SCHWAERZUNG`, `VORLAGE_AUFBUCHUNG` | leer = `schwaerzung.html` bzw. `aufbuchung.html` aus `static/mail/` | ja |
| `ADMIN_ADRESSEN` | Empfänger bei fehlgeschlagenen Aussendungen, mehrere mit Komma | ja |
| `QR_IBAN`, `QR_EMPFAENGER` | Konto für den QR-Code. Fehlt eines davon, gibt es keinen. | ja |
| `QR_ZWECK` | Standard `BS {name}`, muss zu `AUTO_KONTO_REGEX` passen | ja |
| `QR_AUFSCHLAG`, `QR_STANDARDBETRAG` | Betrag im Code: Schulden plus Aufschlag (10 €), ohne Schulden der Standardbetrag (20 €) | ja |

`BREVO_SENDER_MAIL` und `BREVO_SENDER_NAME` gelten auch für SMTP. Eine Nummer in `BREVO_TEMPLATE` gilt weiter als Brevo-Vorlage.

Den Abschnitt „Benachrichtigungen“ sehen alle Admins, „Aussendungen“, „Auto-Aufbuchung“ und „Überweisung per QR-Code“ nur Superuser.

## Mail-Vorlagen

- **Jinja:** Dateien `*.html` in `static/mail/`, per SSH oder FTP hochladen. Sie gelten sofort, ohne Neustart. Für eigene Vorlagen `standard.html` kopieren und **unter neuem Namen** speichern, sonst gibt es beim nächsten Update Konflikte.
  - `standard.html`: Guthaben und Tabelle mit dem Verbrauch
  - `guthaben.html`: nur Guthaben, Eingezahlt und Verbraucht, ohne Tabelle
  - `schwaerzung.html`, `aufbuchung.html`: für die Mails an Mitglieder
  - `aussendung_fehlgeschlagen.html`: für die Mail an die Admins, fest eingestellt
  - `layout.jinja`: gemeinsamer Header und Footer, steht nicht in der Auswahl
- **Brevo:** wie bisher bei Brevo anlegen. Nur mit der Brevo-API verfügbar, nicht mit SMTP.
- **Vereinsname und Anschrift** stehen im Footer. Oben in `static/mail/layout.jinja` bei `verein` und `anschrift` eintragen, das gilt für alle Vorlagen. `make prod-update` behält die Änderung.
- **Farben** von Header und Footer kommen aus `static/css/style.css` (`--primary-main` und `--primary-secondary`, als `#rrggbb`). Die Schriftfarbe passt sich an.
- **Logo:** `static/img/logo.png` steht links im Footer, wenn die Datei da ist. Nur über SMTP, die Brevo-API kann keine Bilder im Text. Es hängt an jeder Mail, also ein kleines Bild verwenden (etwa 200 Pixel breit).
- Jinja- und Brevo-Vorlagen bekommen dieselben Werte: `params.title`, `params.name`, `params.email`, `params.amount`, `params.message`, `params.verbrauch`, `params.gutschrift`, `params.abbuchung` und neu `params.qr`.
- In Brevo-Vorlagen brauchen `message`, `verbrauch` und `qr` den Zusatz `|safe`, z. B. `{{ params.verbrauch|safe }}`. Sie enthalten HTML.
- `static/` ist im LAN ohne Anmeldung abrufbar. Also keine Zugangsdaten in Vorlagen schreiben.

## Verhaltensänderungen

1. **Nächster Versand:** Maßgeblich ist der eingestellte Termin, nicht mehr der Abstand zur letzten Ausführung. Bestehende Aussendungen behalten ihren Abstand, das Update setzt den Termin in die Zukunft. „Senden“ verschickt sofort und lässt den Termin stehen.
2. **Verpasste Termine** werden einmal nachgeholt, z. B. wenn der Server aus war. Danach geht es im Rhythmus weiter.
3. **Neue Aussendungen** gehen nicht mehr sofort nach dem Speichern raus, sondern zum angezeigten Termin.
4. **Warteschlange:** Mails gehen innerhalb etwa einer Minute raus, über SMTP mit 5 Mails pro Minute. 100 Mails dauern so rund 20 Minuten.
   - Ist der Mailserver nicht erreichbar, bleiben die Mails offen und werden weiter versucht. Nach 24 Stunden verfallen sie.
   - Ist nach einem Abbruch unklar, ob eine Mail ankam, steht sie als unklar im Protokoll. Sie wird nicht noch einmal verschickt.
5. **HTML im Nachrichtentext wirkt nicht mehr.** `<b>Hallo</b>` erscheint genau so in der Mail. Formatierungen gehören in die Vorlage. Zeilenumbrüche bleiben erhalten.
6. **Aussendungen ohne Vorlage** nutzen `static/mail/standard.html`, wenn auch keine Standard-Vorlage eingestellt ist.
7. **Schwärzungsmail:** kommt einmal beim Wechsel auf geschwärzt, auch von Hand. Wer schon geschwärzt ist, bekommt keine.
8. **Aufbuchungsmail:** kommt bei automatischen und manuellen Aufbuchungen, nicht beim Excel-Import und nicht bei Abbuchungen.
9. **Protokoll und Backup:** Texte und Empfänger werden nach 90 Tagen gelöscht. Das Protokoll ist weder im Excel-Backup noch in `flask backup`. So verschickt eine Wiederherstellung keine alten Mails aus der Warteschlange.
10. **Barliste:** Je nach Bildschirm steht eine Kachelreihe weniger auf der Seite, weil jetzt nur ganze Reihen gezeigt werden.
11. **Alte Excel-Backups** lassen sich nach der Migration nicht mehr einspielen, weil die Datenbankversion nicht mehr übereinstimmt. Das gilt für jede Migration.

## Technische Änderung

- `d0e1f2a3b4c5`: neue Spalte `aussendung.next_run`. Der Termin ist letzte Ausführung plus Abstand, verschoben in die Zukunft.
- `e1f2a3b4c5d6`: neue Tabelle `mail`, Warteschlange und Protokoll in einem.
- `f2a3b4c5d6e7`: neue Spalte `aussendung.mail_vorlage`.
- `docker-compose.yml` bindet `./static/mail` in den Container ein.
- Neues Paket `segno` für den QR-Code.

## Checkliste pro Standort

**Vorher**
- [ ] `docker compose exec app /app/.venv/bin/flask backup` ausführen und die Datei aus `./backups/` zusätzlich extern sichern.
- [ ] Aktuelle Version notieren: `git log --oneline -n 1 | cat`
- [ ] Texte der Aussendungen auf HTML prüfen (Punkt 5).

**Nach dem Update**
- [ ] [Smoketest](#smoketest) durchgehen.
- [ ] Unter „Aussendungen“ bei jeder Zeile „Nächster Versand“ prüfen.
- [ ] Vereinsname und Anschrift in `static/mail/layout.jinja` eintragen.
- [ ] „Einstellungen“ → „Benachrichtigungen“: „Admin-Adressen“ eintragen, Mails bei Schwärzung und Aufbuchung nach Wunsch einschalten.
- [ ] Bei QR-Code: IBAN und Empfänger eintragen. Den Code mit einer Banking-App scannen, ohne zu überweisen, und Empfänger, IBAN, Betrag und Verwendungszweck vergleichen.
- [ ] Danach einen kleinen Betrag wirklich überweisen und prüfen, ob die Auto-Aufbuchung ihn beim richtigen Mitglied bucht.
- [ ] Am Kiosk das Pop-up am Touchscreen öffnen und schließen. Barliste ansehen: Sie darf nicht scrollen.

## Update einspielen

```bash
docker compose exec app /app/.venv/bin/flask backup   # Backup (App läuft noch)
make prod-update                        # Update + Migrationen
curl -s http://localhost/healthz        # Prüfen: DB ok
docker compose logs app | tail -50
```

Wer auf SMTP umsteigt, trägt die `SMTP_*`-Werte in die `.env` ein und startet mit `docker compose up -d` neu.

## Smoketest

Direkt nach dem Update, mit einem Testmitglied. Solange die Benachrichtigungen aus Schritt 4 an sind, bekommen auch echte Mitglieder bei Aufbuchung oder Schwärzung eine Mail. Also am besten außerhalb des Barbetriebs testen. Ohne eingerichteten Mailversand entfallen die Schritte 3 und 9 und die Mails in 5, 7 und 8.

1. [ ] `docker compose ps -a`: `db` und `app` laufen, `db-init` ist mit `Exited (0)` beendet. `curl -s http://localhost/healthz` meldet `"status":"ok"`, die Version steht dort auf `unknown`. `docker compose exec app grep ^version pyproject.toml` zeigt `2.4.0`.
2. [ ] Barliste öffnen, dann im Adminpanel jede Seite im Menü einmal anklicken. Keine zeigt einen Fehler, Farben und Logo stimmen.
3. [ ] „Aussendungen“: Betreff und Nachricht ausfüllen, bei „Test-Email“ die eigene Adresse eintragen und senden. Die Mail kommt an. Im Versandprotokoll steht sie nicht, Test-Mails gehen direkt raus.
4. [ ] „Mitglieder“: ein Testmitglied mit eigener E-Mail-Adresse und Schwärzungsgrenze 0 anlegen. Unter „Einstellungen“ → „Benachrichtigungen“ die Mails bei Schwärzung und Aufbuchung einschalten.
5. [ ] „Guthaben“: dem Testmitglied 10 € gutschreiben. Als Beschreibung „Smoketest“ eintragen, ohne Beschreibung lehnt das Formular ab. Das Guthaben ist 10 €. Nach ein bis zwei Minuten steht die Aufbuchung im Versandprotokoll unter „Gesendet“, und die Mail ist da.
6. [ ] Barliste: für das Testmitglied einen Artikel buchen, das Guthaben sinkt um den Preis. Unter „Buchungen“ diese Buchung stornieren, das Guthaben ist wieder 10 €.
7. [ ] „Guthaben“: das Testmitglied mit 11 € belasten. Es ist geschwärzt, „Buchen“ ist auf seiner Seite gesperrt, und die Mail zur Schwärzung kommt an.
8. [ ] 1 € gutschreiben. Das Guthaben ist 0 €, die Schwärzung ist aufgehoben, und die Mail nennt beides.
9. [ ] Versandprotokoll: drei Einträge für das Testmitglied, alle unter „Gesendet“, keiner unter „Wartet“ oder „Fehler“.
10. [ ] `docker compose logs app | grep -E "ERROR|Traceback"` gibt nichts aus.
11. [ ] Aufräumen: Testmitglied auf inaktiv stellen und die Benachrichtigungen wieder so einstellen, wie sie sein sollen.

Schlägt ein Schritt fehl: `docker compose logs app | tail -100` ansehen. Lassen sich Buchungen nicht richtig durchführen, zurück auf die alte Version, siehe [Rollback](#rollback).

## Backup einspielen

Ein Backup enthält die Termine von damals. **Ist einer davon inzwischen vorbei, geht die Aussendung nach dem Einspielen einmal raus**, auch wenn sie schon verschickt wurde. Deshalb:

1. In der `.env` `SMTP_HOST` und `BREVO_SECRET` leeren, dann `docker compose up -d`.
2. Backup einspielen.
3. Unter „Aussendungen“ bei jeder Zeile „Nächster Versand“ in die Zukunft setzen oder sie auf inaktiv stellen.
4. Steht im Versandprotokoll noch etwas unter „Wartet“, 24 Stunden warten. Danach ist es verfallen.
5. `SMTP_HOST` bzw. `BREVO_SECRET` wieder eintragen und neu starten.

## Rollback

Vorher im Adminpanel, solange v2.4 läuft:
- **Alle Aussendungen auf inaktiv stellen.** v2.3 rechnet wieder ab der letzten Ausführung und verschickt sonst womöglich sofort.
- Unter „Einstellungen“ bei „Standard-Vorlage“ auf „Zurücksetzen“ klicken, falls der Knopf da ist. v2.3 kennt dort nur Nummern.

Dann die Migrationen zurücknehmen, solange der neue Code noch im Container liegt:

```bash
docker compose exec app /app/.venv/bin/flask db downgrade c9d0e1f2a3b4
docker compose down
git reset --hard <notierte Version>
docker compose up --build -d
```

Was das Downgrade bewirkt:
- Versandprotokoll, Termine und gewählte Jinja-Vorlagen gehen verloren. Buchungen und Guthaben bleiben.
- Rhythmen nach Wochentag oder Monatstag kennt v2.3 nicht und behandelt sie als 7 Tage. Vor dem Aktivieren neu einstellen.

Alternativ die Datenbank aus dem Backup zurückspielen. Dann gehen die Buchungen seit dem Update verloren.
