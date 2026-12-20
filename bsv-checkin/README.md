# BSV Check-in für OpenSlides

Kleiner Zusatzdienst für die BDK der BSV Herford. Er läuft neben einem
**unveränderten** OpenSlides 4 und nutzt nur dessen offizielle API.

- **QR-Login:** Jede*r Delegierte bekommt einen persönlichen QR-Code. Scannen
  mit Handy/iPad → automatisch in OpenSlides eingeloggt, direkt in der BDK und
  als anwesend markiert. Kein Benutzername, kein Passwort, keine E-Mail nötig.
- **Druckpaket:** `/__checkin/helfer/druck.pdf` erzeugt pro Person eine A4-Seite
  mit Mandat (inkl. QR-Code) und Namensschild (90 × 55 mm zum Ausschneiden),
  sortiert nach Schule.
- **Einlass-Seite für Helfer:** `/__checkin/helfer` – Liste mit Suche,
  „QR zeigen“ (Code am Bildschirm scannen lassen, ohne Drucker),
  „Drucken“, Anwesenheit umschalten und Nachmeldungen anlegen.

## Warum `/__checkin/`?

Der OpenSlides-Client installiert im Browser einen Service Worker, der jede
Seitenaufruf-Navigation auf derselben Domain abfängt und die OpenSlides-App
ausliefert (die dann auf die Startseite umleitet). Pfade mit `__` lässt der
Angular-Service-Worker standardmäßig durch. Deshalb liegt der Dienst unter
`/__checkin/` und funktioniert auch auf Geräten, die OpenSlides schon kennen.

- **Veranstaltung einrichten:** `/__checkin/einrichtung` (eigenes `ADMIN_PASSWORD`,
  Helfer kommen nicht hinein). Bringt eine Veranstaltung auf den BSV-Standard aus
  `checkin/data/vorlage.json`:
  - Gruppen Standard, Admin, Delegierte, Vorstand, Gäste mit den Rechten der 22. BDK
  - eine Gliederungsebene pro Schule in Regionsfarbe (+ Bezirkssekretariat);
    ähnliche Schreibweisen werden erkannt und vereinheitlicht
  - Einstellungen der 22. BDK (ohne öffentlichen Zugang), Antragseinleitung „Die N. BDK möge beschließen:“,
    Startseitentitel/-text mit der Nummer aus dem Namen
  - Vorstand anhand des Titels (BeVoMi, BeSek, BSSP, Stellv. BSSP, Koop. BeVoMi, STSP, LaDel),
    Account „Anmeldung“ → Admin, „BSV-Vorstand“ → Vorstand (nur hinzufügen)

  Vor dem Ausführen zeigt eine Vorschau alle Änderungen zum Abhaken; gelöscht wird
  nur, was ausdrücklich angehakt ist. Mehrfach ausführen ist unschädlich.
  „+ Neue BDK“ legt Nummer/Datum/Ort/Gremium an und führt danach in die Vorschau.
  „Tagesordnung“: Punkte als Liste eintippen (eingerückt = Unterpunkt, `| 15` = Minuten)
  oder aus einer früheren BDK übernehmen.

## Verwaltung: Login-Link für jeden Account

`/__checkin/verwaltung` (nur Organisations-Admins/Superadmins oder `ADMIN_PASSWORD`)
listet alle Accounts der Organisation mit **QR zeigen** und **Link kopieren**.

- Der Link meldet mit Benutzername + **Initialpasswort** an und funktioniert,
  solange das Passwort noch das initiale ist.
- **Auf initiales zurücksetzen** (`user.reset_password_to_default`) macht einen
  Link wieder gültig, nachdem jemand sein Passwort geändert hat. Accounts ohne
  Initialpasswort bekommen über **Initialpasswort erzeugen** eins.
- Der Link enthält einen Fingerabdruck des Initialpassworts: ein neues
  Initialpasswort macht alte Links ungültig.
- Accounts mit Organisationsrolle (Account-Admin und höher) bekommen nur von
  Superadmins einen Link (angemeldet über OpenSlides). Der Link enthält die Rolle:
  nach einem Rollenwechsel braucht es einen neuen.
- Inaktive und SSO-Accounts bekommen keinen Link.
- Der Einlass-QR nutzt ebenfalls zuerst das Initialpasswort und setzt bei Bedarf
  darauf zurück (nur Accounts ohne Initialpasswort bekommen ein Zufallspasswort),
  damit beide Wege nebeneinander funktionieren.

## Knöpfe in OpenSlides und Anmeldung ohne Passwort

- In der OpenSlides-Kopfzeile erscheinen Knöpfe (öffnen einen neuen Tab):
  **Einlass** für Account-Admins und höher, **Einrichtung** für
  Organisations-Admins und Superadmins.
- Wer so in OpenSlides angemeldet ist, kommt ohne Passwort hinein. Der Dienst
  fragt dazu mit dem OpenSlides-Cookie beim Auth-Dienst nach (`who-am-i`) und
  liest die Organisationsrolle. Abmelden oder Kontowechsel in OpenSlides beendet
  auch die Check-in-Sitzung; Rollen werden spätestens nach einer Minute neu geprüft.
- Die Passwörter (`HELPER_PASSWORD`, `ADMIN_PASSWORD`) bleiben als Ersatzweg für alle
  anderen (z. B. Helfer ohne Admin-Rechte).
- Technik: nginx hängt per `sub_filter` ein kleines Skript
  (`/__checkin/os-knoepfe.js`) an die OpenSlides-Seite, siehe
  `deploy/nginx-openslides-knoepfe.conf`. OpenSlides selbst bleibt unverändert.
  Weil der Service Worker des Clients die `index.html` per Hash prüft, liefert
  `/__checkin/ngsw.json` dessen Manifest mit dem passenden Hash aus.

## Sicherheit

- QR-Code = HMAC(`CHECKIN_SECRET`, Meeting + User). Nichts wird gespeichert.
  `CHECKIN_SECRET` ändern macht alle gedruckten Codes ungültig.
- QR-Login nur für Mitglieder der Gruppen Delegierte/Gäste der konfigurierten
  BDK, nie für Admin-Accounts.
- Beim Scan wird mit dem Initialpasswort angemeldet; passt es nicht mehr, wird
  das Passwort darauf zurückgesetzt (ohne Initialpasswort: Zufallspasswort, das
  niemand sieht). Ein selbst geändertes Passwort gilt danach nicht mehr.
- Helfer-Bereich mit eigenem Passwort, CSRF-Schutz, Sitzung 12 h.

## Installation (Server)

```bash
sudo mkdir -p /opt/bsv-checkin && sudo cp -r checkin deploy wsgi.py requirements.txt /opt/bsv-checkin/
cd /opt/bsv-checkin
sudo python3 -m venv venv && sudo venv/bin/pip install -r requirements.txt
sudo cp deploy/config.env.example config.env && sudo chmod 600 config.env  # ausfüllen
sudo chown www-data config.env
sudo cp deploy/bsv-checkin.service /etc/systemd/system/
sudo systemctl daemon-reload && sudo systemctl enable --now bsv-checkin
```

Dann `deploy/nginx-location.conf` in den nginx-Serverblock der Domain
einfügen, `nginx -t` und `systemctl reload nginx`.

Für eine neue BDK auf der Einrichtungsseite „Als aktuelle BDK setzen“ klicken.
Das schreibt `ACTIVE_MEETING_FILE` (Standard `/var/lib/bsv/aktuelle-bdk.json`),
das Einlass und Anmelde-Webhook bei jeder Anfrage lesen. `MEETING_ID`,
`GROUP_DELEGATES` und `GROUP_GUESTS` in `config.env` sind nur der Fallback.

## Entwicklung

```bash
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt pytest
.venv/bin/python -m pytest -q tests
```
