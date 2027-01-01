# Bestehende Installation aktualisieren

**Aktuelles Paket für den Mac** · [Owner-Update 2.0.7 mit VPN-Geräteliste und Installationsskripten im Team-Dashboard](OWNER-UPDATE-2.0.7.md). Bei Verwendung des Pakets entfällt der manuelle Updateablauf unten.

**Für die aktuelle Version zuerst [Owner-Portal und Zugänge aktualisieren](OWNER-CONTROLS-UPDATE.md).** Die Reihenfolge für Portal und Auth hat sich mit dem größeren Operationskatalog geändert. Die folgenden Abschnitte dienen als Referenz für DNS, Team-Inbox und Mail.

Gilt für den Ubuntu-22.04-Owner mit dem Mac als Verwaltungsgerät. Die fünf Dashboard-Repos sind bereits auf GitHub erreichbar. Dieses Update verwendet die in [InfrastructureBoot](../Extensions/Orchestrators/CoreOrchestrator/Content/InfrastructureBoot/examples/ubuntu22-owner.infraboot) festgelegten Commits. Es braucht keinen erneuten Repo-Import und keine neue Serverinstallation.

## Kurzfassung

- 🌐 [DNS-Zonen](https://dashboard.network.epicnova.net/network/control/dns/) haben eine eigene Seite mit Feldern je Record-Typ. Von Cloudflare verwaltete Einträge sind schreibgeschützt.
- 🔐 [Kontoeinstellungen](https://dashboard.network.epicnova.net/network/settings/) nutzen die aktive Portal-Sitzung. [NovaVerse](https://epicnova.net/login) bekommt einen eigenen Nova-ID-Client.
- 📬 Die [Team-Inbox](https://epicnova.net/inbox) speichert Nachrichten verschlüsselt als Attachable Data in MariaDB. Nach Freigabe versendet Stalwart Antworten und Benachrichtigungen.
- 🟡 Lokal geprüft und auf GitHub veröffentlicht. Server-Update, Postfachfreigabe und echter Mailversand stehen aus.

## 1 · Auf dem Mac prüfen

Aktiviere das Owner-WireGuard-Profil und stecke den registrierten YubiKey ein. Die Befehle laufen im Terminal auf dem Mac mit dem bisherigen Arbeitsordner `~/.celestia-owner`. Die PIV-PIN gehört nur in die lokale Abfrage. Git benötigt Lesezugriff auf die geprüften Quellen.

```sh
cd ~/Documents/CelestiaNova
git switch feature/mail-dns-keyforge
git pull --ff-only
cd Extensions/Orchestrators/CoreOrchestrator/Content/InfrastructureBoot/scripts
python3 repair_portal.py --check-services
python3 upgrade_auth.py
```

Der letzte Befehl überprüft den installierten Auth-Container gegen seine lokale Konfiguration. Er baut kein Image und startet keine Migration. Bei abweichenden Quellen, geänderten Mounts oder unbekannter Konfiguration zuerst den gemeldeten Unterschied klären. Bei einem Fehler jeweils anhalten.

**Vor dem ersten `--apply`** ein Wartungsfenster einplanen, Schreibzugriffe und vorhandene Inbox-Jobs pausieren und eine wiederherstellbare, zusammengehörige Sicherung der MariaDB-Datenbanken, des geschützten Owner-Verzeichnisses auf dem Server und der KeyForge-Schlüssel prüfen. Das gilt auch für bisherige Laravel-Schlüssel. Konsole des Providers verfügbar halten. Das Update startet Auth, Website, Portal und Primary nacheinander neu. Sitzungen können dabei enden.

## 2 · Nova ID und Team-Inbox aktualisieren

```sh
python3 upgrade_auth.py --apply
python3 upgrade_novaverse.py --apply --include-owner
python3 upgrade_novaverse.py --check
```

**`--include-owner` gewährt dem ursprünglichen Installationskonto Zugriff auf die Team-Inbox.** Bestehende Freigaben bleiben erhalten. Lass den Schalter weg, wenn dieses Konto keine Korrespondenz lesen soll. Zur ausdrücklichen Ersetzung der gesamten UUID-Liste und zur Wiederherstellung siehe [NovaVerse-Upgrade](../Extensions/Orchestrators/CoreOrchestrator/Content/InfrastructureBoot/scripts/OWNER-NOVAVERSE.md).

Auth richtet den Zugriff für die Website ein und migriert seine Datenbanken. NovaVerse prüft den privaten HTTPS-Weg zu Auth, registriert den Client, übernimmt bestehende Nachrichten und prüft die Anmeldung bis zum Code-Austausch mit einer ungültigen Testanforderung. Der Client ist an die Website gebunden. Die Zugangsdaten des Portals bleiben getrennt.

Melde dich als berechtigtes Mitglied auf [epicnova.net](https://epicnova.net/login) an und öffne die [Team-Inbox](https://epicnova.net/inbox). Prüfe einen bestehenden Verlauf, Suche und Zuweisung. Ein gewöhnliches Konto darf keine fremden Tickets sehen. Eine übereinstimmende E-Mail-Adresse allein verknüpft keine alten lokalen Konten. Bei einem Konflikt die Zuordnung unabhängig prüfen.

Gesprächsinhalte liegen verschlüsselt am privaten OAuth-Client in der Auth-MariaDB. Ticketnummer, Status, Zuordnung und Zustellreferenzen verbleiben bei NovaVerse. Neue Nachrichten bekommen keine Klartextkopie in den alten Feldern. **Alte Klartextfelder bleiben bis zur gesonderten Bereinigung erhalten.** Erst nach Prüfung, erneuter Sicherung und bei pausierten Schreibzugriffen die [optionale Bereinigung](../Extensions/Orchestrators/CoreOrchestrator/Content/InfrastructureBoot/scripts/OWNER-NOVAVERSE.md#grant-team-access) erwägen. Sie ist irreversibel.

## 3 · Portal und DNS aktualisieren

```sh
python3 upgrade_portal.py
python3 upgrade_controls.py --management
python3 repair_portal.py --check-services
```

Das Portal wird als Image auf dem Server gebaut. Der bestehende Primary erhält geprüfte Moduländerungen mit Sicherungen. Diese Übergangslösung muss nach einem Neubau aus einem älteren Image erneut angewendet werden. Das gemeinsame Update-Paket wartet weiter auf Freigabe.

Öffne über das VPN **Menü → Settings → Epic Nova**. Nach einmaligem Login muss sich die Kontoverwaltung aus der aktiven Sitzung öffnen. Sensible Änderungen können eine frische Bestätigung verlangen. Unter **Network management → DNS** die gewünschte Zone und Quelle auswählen.

**Wenn der Cloudflare-DNS-Broker bereits installiert ist**, aktualisiere ihn mit seiner bisherigen Zonenliste und seinen bisherigen Berechtigungen.

```sh
python3 enable_dns.py --upgrade
```

**Wenn bisher nur die Delegation oder ein Zertifikat eingerichtet wurde**, braucht die Datensatzliste eine eigene Cloudflare-Freigabe. Die [DNS-Anleitung](../Extensions/Orchestrators/CoreOrchestrator/Content/InfrastructureBoot/scripts/OWNER-DNS.md) erklärt die erstmalige Einrichtung. Für einen reinen Lesezugang im Mac-Terminal den Platzhalter durch die 32-stellige Zonen-ID ersetzen. Den Token nur in der verdeckten Abfrage eingeben.

```sh
python3 enable_dns.py --zone epicnova.net=DEINE_ZONEN_ID --read-only
```

In [DNS](https://dashboard.network.epicnova.net/network/control/dns/) **Refresh** wählen. Prüfe einen MX- oder SRV-Eintrag, die getrennte Liste **Managed by Cloudflare** und den SOA-Eintrag. Cloudflare bleibt öffentlich zuständig. Änderungen im CoreDNS-Katalog wechseln die Delegation nicht. Für die spätere Übernahme muss der CoreDNS-Worker mit einem eigenen Zonenprofil aktiv sein.

## 4 · Stalwart bewusst freischalten

Im [Mail-Dashboard](https://mlsrv1.epicnova.net/admin/) ein eigenes Absenderpostfach ohne Adminrechte und ein App-Passwort dafür anlegen. Prüfe Absender-Domain, Zertifikat und DNS nach der [Stalwart-Anleitung](../Extensions/Orchestrators/CoreOrchestrator/Content/InfrastructureBoot/scripts/OWNER-SUBMISSION.md). Die ersten beiden Befehle senden keine Mail.

```sh
python3 check_submission.py
python3 enable_novaverse_mail.py --queue
```

Der erste Test prüft aus dem Website-Container die private Auflösung, die TLS-Zertifikatskette und den SMTP-Dienst auf Port 465. Der zweite zählt wartende Antworten, Teamhinweise und ausgeschöpfte Wiederholungen. Bei einem Zertifikatsfehler zuerst die Stalwart-Konfiguration prüfen. Die Zertifikatsprüfung bleibt aktiv.

**Der nächste Schritt aktiviert echten Versand, auch für noch zustellbare Einträge in der Warteschlange.** Ersetze die Beispieladresse durch das eingerichtete Postfach. Das App-Passwort ausschließlich in die verdeckte Abfrage eingeben.

```sh
python3 enable_novaverse_mail.py --mailbox support@epicnova.net --apply
python3 enable_novaverse_mail.py
```

NovaVerse antwortet an den Kontakt. Bei neuen Anfragen und eingehenden Antworten erhalten berechtigte Teammitglieder einen Link. Änderungen an Status oder Zuständigkeit benachrichtigen die aktuell zuständigen Personen. Eigene Aktionen erzeugen für den Bearbeiter keinen Teamhinweis. Der Systemd-Timer prüft jede Minute fällige Zustellungen. Nach Fehlern wird nach 1, 5, 15, 60 und 240 Minuten erneut versucht. Ein Abbruch nach SMTP-Annahme kann zu einer doppelten Zustellung führen. Der SMTP-Zugang aktiviert keinen IMAP-Import.

Teste erst mit einer eigenen Empfängeradresse. Prüfe eine Antwort und eine Statusänderung durch ein anderes Teammitglied. Kontrolliere die Empfängerpostfächer und danach `python3 enable_novaverse_mail.py --queue`. SMTP-Annahme allein bestätigt keine Zustellung beim Empfänger.

## Datenwege und Rückweg

```mermaid
flowchart LR
  P[Portal über VPN] -->|Sitzung und befristete Freigabe| A[Auth API]
  P -->|Operatorfreigabe| D[Primary]
  D -->|Zonenrechte| C[Cloudflare]
  D -->|Eigener Katalog| K[CoreDNS]
  N[NovaVerse] -->|Privater Client über HTTPS| A
  A -->|Verschlüsselte Inhalte| M[(MariaDB AttachedData)]
  N -->|Ticketstatus und Referenzen| Q[(NovaVerse Outbox)]
  Q -->|Fällige Einträge| W[NovaVerse Mail-Worker]
  W -->|SMTP über TLS auf Port 465| S[Stalwart]
```

Bei einem Fehler keine weiteren Schritte ausführen. Auth- und Website-Skripte stellen bei einem fehlgeschlagenen Wechsel den vorherigen Container und seine Konfiguration soweit möglich wieder her. Erfolgreich ausgeführte Datenbankmigrationen bleiben bestehen. Für eine vollständige Rückkehr nach neuen Nachrichten oder Bereinigung alle zusammengehörigen Daten und Schlüssel aus der Sicherung wiederherstellen und neuere Änderungen zuvor abgleichen. Halte die Client-ID und die zugehörigen Schlüssel über Updates hinweg stabil. Bei Fehlern am Primary gilt die [Anleitung zur Wiederherstellung](../Extensions/Orchestrators/CoreOrchestrator/Content/InfrastructureBoot/scripts/OWNER-CONTROLS.md#retry-after-a-management-socket-failure).
