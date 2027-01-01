# Arbeitsplan für das Developer Portal

Die Etappen werden anhand von Tests und überprüfbaren Artefakten abgeschlossen. Ein lokaler Test ist keine Produktionsabnahme. Das gemeinsame Celestia-Update wartet auf die Freigabe des Betreibers.

| Etappe | Prüfkriterium | Stand |
|---|---|---|
| 1 Bestand | Controller, veröffentlichte Operationen, Rollen, Ansichten, Storage, Paketdienst und Fleet abgleichen | [geprüft](AUTH-ABGLEICH.md) |
| 2 Auth | Katalog synchronisieren, Zugriffe auf Felder und Ressourcen prüfen, eigene OAuth-Clients verwalten | 26 Tests, 431 Prüfungen |
| 3 Portal | Aufgabenbezogene Auth-Ansichten, anpassbare Übersicht, reale Kennzahlen und Netzfilter | 43 Portaltests bestanden |
| 4 Erweiterungen | Private Einzelrepos, Komponenten, TypeScript-Hooks, isolierte Ausführung, Paketprüfung, Partnergrenzen | 5 hochgeladene Repos erreichbar, Isolation lokal geprüft |
| 5 Veröffentlichung | Storage-Steuerung, direkte Übertragung, CDN, Freigabe, Signatur und Package-CLI | CLI, Signatur und Transfer lokal geprüft |
| 6 Provisionierung | Manuelle und automatische Platzierung, Provider, Limits, Vorschau, Bereitstellung und Status | [38 lokale Tests](../Tools/DeploymentKit/PLACEMENT.md), Provider simuliert |
| 7 Abnahme | Integrationsprüfungen, Anleitung, Git-Abgleich, getrennte Liste offener Live-Tests | lokal geprüft, Live-Abnahme offen |

## Kurzfassung

- 🌐 [DNS-Zonen](https://dashboard.network.epicnova.net/network/control/dns/) haben eine eigene Seite mit Feldern je Record-Typ. Von Cloudflare verwaltete Einträge sind schreibgeschützt.
- 🔐 [Kontoeinstellungen](https://dashboard.network.epicnova.net/network/settings/) nutzen die aktive Portal-Sitzung. [NovaVerse](https://epicnova.net/login) bekommt einen eigenen Nova-ID-Client.
- 📬 Die [Team-Inbox](https://epicnova.net/inbox) speichert Nachrichten verschlüsselt als Attachable Data in MariaDB. Nach Freigabe versendet Stalwart Antworten und Benachrichtigungen.
- 🟡 Lokal geprüft und auf GitHub veröffentlicht. Server-Update, Postfachfreigabe und echter Mailversand stehen aus.

[Update auf einem bestehenden Server](OWNER-UPDATE.md) · [Prüfungen](#prüfungen-dieser-änderung)

## Frühere Plattformetappen

- ✅ Auth, Portal und Celestia sind auf den Feature-Branches. 222 Tests bestanden, 5 RabbitMQ-Tests übersprungen.
- 🖥️ [Mac-Client](../Tools/DeploymentKit/workspace/README.md) mit `bash Celestia.command --desktop` starten. Entwicklungsprofil erforderlich. Pause nach 30 Minuten Inaktivität, neue Testdaten alle sieben Tage.
- 🔐 [Freigabe](../Tools/DeploymentKit/PROMOTION.md) für genau einen Dienst pro Schritt. Nach einem gesunden Canary muss ein Release Manager zustimmen, der das Paket nicht hochgeladen hat.
- 🟡 Offen sind der Mac-Test, das echte VPN, der vollständige Docker-Start, die Live-Anbindung der Anbieter und die Paketfreigabe. Kein Produktions-Rollout.

## Entscheidungen

- Eine Dashboard-Erweiterung hat ein eigenes privates Repository. Ein versioniertes Extension-Paket enthält zugehörige Inhalte und separat ladbare Webartefakte.
- Developer veröffentlichen privat. Trusted Developer benötigen eine Umgebungsfreigabe. Produktion braucht Release Manager und Signatur. Neue Rollen werden ohne implizite zusätzliche Rechte angelegt.
- Berechtigungen berücksichtigen Netzwerk, Umgebung, Deployment und Ressource. Leserechte, Schreibrechte und Ausführung sind unabhängig. Discovery schlägt Rechte vor und erteilt keine.
- Entwickler verwalten ihre eigenen OAuth-Clients innerhalb einer Positivliste. Sensible Scopes brauchen eine ausdrückliche Freigabe.
- Autoscaling ist aus. Bei expliziter Freigabe gelten harte Planlimits, vor AWS zuerst vorhandene Hosts und Proxmox prüfen. EC2 stellt Rechenleistung bereit, S3 speichert Objekte.
- Second-Party-Erweiterungen laufen nur in den freigegebenen Netzen. Auch signierte Skripte erhalten keine Bearer-Tokens, Cookies oder beliebigen API-Zugriff.
- Die Oberfläche verwendet die NovaVerse-Typografie und gibt der Aufgabe den Platz. Eine Kontenverwaltung, ein Zonen-Editor und eine Deployment-Ansicht sollen sich unterschiedlich bedienen lassen.

## Auth

Die [Anleitung für Entwicklerzugriff](https://github.com/Epic-Nova/Auth-API/blob/feature/gateway-token-context/DEVELOPER-ACCESS.md) enthält die Reihenfolge für Migration, Katalog und Schema. Der Discovery-Befehl ermittelt 244 Routeneinträge und 926 Rechte. Die Feldrichtlinien sind zusätzliche Einschränkungen auf Bearer-Routen und müssen pro Operation eingerichtet werden. Für Trusted Developer gelten bis zur Freigabe weiterer Scopes dieselben OAuth-Grenzen wie für Developer. 20 neue Rollen werden angelegt, ohne sie Konten zuzuweisen.

## Web-Erweiterungen

Jede Erweiterung hat eine eigene Git-Historie. Die fünf hochgeladenen Repos sind erreichbar. [Nova-Dashboard-Auth](https://github.com/Epic-Nova/Nova-Dashboard-Auth) · [Nova-Dashboard-DNS](https://github.com/Epic-Nova/Nova-Dashboard-DNS) · [Nova-Dashboard-VPN](https://github.com/Epic-Nova/Nova-Dashboard-VPN) · [Nova-Dashboard-Sites](https://github.com/Epic-Nova/Nova-Dashboard-Sites) · [Nova-Dashboard-Services](https://github.com/Epic-Nova/Nova-Dashboard-Services). Das Archiv mit den Quellbundles enthält import_dashboard_repos.sh. Der Aufruf ohne Parameter stellt die Repos lokal wieder her. Mit --publish legt der Import die Repos privat in Epic-Nova an und prüft die Sichtbarkeit vor dem Push. Dem Cloud-GitHub-Zugang fehlt das Recht, Repos anzulegen.

Die Web Foundation stellt die Funktionen defineDashboard und runDashboardHook bereit. Ein Hook erhält ausschließlich IDs, Anzahlen und Auswahlzustände für seine Oberfläche. Er liefert Hinweise, Balken, Kennzahlen oder fokussierbare Verweise. Weder HTML noch frei ausführbare Aktionen werden übernommen. Die Browserprüfung läuft mit node scripts/check-dashboard-isolation.mjs. Verbindungsfehler lassen die Standardansicht bedienbar.

## Auslieferung

[Pakete, Storage, KeyForge und CDN](../Tools/DeploymentKit/DASHBOARD-RELEASE.md) beschreiben den privaten Rollout. Der lokale Test verwendet echte TLS-Verbindungen mit simuliertem Objektspeicher. Öffentliche DNS-Einträge, produktive Schlüssel und Cloudzugänge wurden nicht verändert.

## Desktop und Freigabeweg

**A · Desktop.** Das [Menü für macOS](../Tools/DeploymentKit/workspace/README.md) zeigt lokale Dienste, VPN-Status, Gastzugänge, die nächste Rücksetzung und den Freigabeschritt. Die lokale Agentensoftware prüft nur konfigurierte Ports. Bei paralleler Arbeit an Auth und Gateway werden beide Dienste im privaten Testnetz ausgelassen. Die übrigen Abhängigkeiten laufen auf dem Entwicklungshost. Bei einem Ausfall bleibt der betroffene lokale Weg gesperrt, bis der Dienst zurückkehrt oder aus dem Profil entfernt wird.

**B · Daten und Zugriff.** Eine zusammengehörige Projektgruppe hat eine eigene Sieben-Tage-Frist. Nach 30 Minuten ohne aktive Nutzung pausiert die Umgebung und behält ihre Daten. Bei Fristablauf werden die privaten Volumes entfernt. Die nächste Generation bezieht Testdaten aus geprüften, versionierten SQL-Dateien und führt für die Auth API die Laravel-Migrationen und Seeder aus. Eine pausierte Umgebung wird beim nächsten Start neu befüllt. Der Assistent lädt zu genau einem Dienst für eine Stunde ein. Der PostgreSQL-Lesezugriff ist optional. MariaDB-Zugangsdaten für Auth bleiben beim Eigentümer. Die Gastberechtigung ersetzt keine API-Anmeldung.

**C · Freigabe.** Die [Paketdienste mit aktiver Freigaberichtlinie](../Tools/DeploymentKit/PROMOTION.md) prüfen den vorherigen Schritt, dasselbe Paket, denselben Hash und die aktuellen Testnachweise. Die Stufen auf Testing verwenden das bestehende Environment staging. Production Canary ist eine isolierte Zielgruppe innerhalb der Produktion. Der Paketstatus allein stellt keinen gültigen Gateway-Token aus und schaltet keinen Live-Traffic um.

~~~mermaid
flowchart LR
  Dev["Dev Testing"] --> DA["Dev Alpha"] --> DB["Dev Beta"] --> DR["Dev Release"]
  DR --> TT["Testing · Testing"] --> TA["Testing · Alpha"] --> TB["Testing · Beta"] --> TR["Testing · Release"]
  TR --> C["Production Canary"]
  C --> H{"Canary gesund und durch einen vom Uploader unabhängigen Release Manager freigegeben?"}
  H -->|Ja| R["Production Release"]
  H -->|Nein| S["Veröffentlichung gesperrt"]
~~~

## Prüfungen dieser Änderung

| Bereich | Ergebnis |
|---|---|
| [NovaVerse](https://github.com/Epic-Nova/Novaverse-Website/commit/0b3c6ca61dee68dc5990f9b05133b3ed08aed69f) | 122 PHP-Tests und 83 Frontend-Tests. TypeScript, Produktionsbuild und npm-Audit der Laufzeitabhängigkeiten bestanden. Packagist lehnte die PHP-Sicherheitsabfrage mit HTTP 403 ab. |
| [Auth API](https://github.com/Epic-Nova/Auth-API/commit/9a07d85bc4a6af5bd46d3d1d966d9789d79553cf) | Portal-Sitzung, Einstellungen und privater Zugriff auf Attachable Data geprüft. Die isolierte MariaDB-Migration übernahm zwei Tickets und eine Antwort. |
| [Portal](https://github.com/Epic-Nova/Nova-Web-Foundation/commit/7e2edc98eb571dc1f482592d068e4de4182b2679) | 53 Tests und Astro-Build mit 114 geprüften Dateien. Chromium hat den Zonen-Editor mit Testdaten und simulierter Cloudflare-Verbindung bedient. |
| Celestia | 245 Skripttests, ein separater Starttest aus einem schreibgeschützten Installationspfad und 45 Tests für Primary und Dienste bestanden. Alle drei Git-Quellen für den Docker-Build wurden mit den festgelegten Commits abgerufen. |
| Mail | Lokaler SMTP-Test mit TLS, Ablehnung bei falschem Passwort oder ungültiger Vertrauenskette und Zustellung eines Statushinweises bei zweimaliger Verarbeitung. Zusätzlich ein isolierter Test mit MariaDB, NovaVerse, Auth und simuliertem Mailserver. |

Die Freigabe am echten Stalwart, der Mac mit YubiKey, ein neuer Docker-Build auf dem Zielserver und der externe Empfang stehen aus.

## Frühere Plattformabnahme und verbleibende Schritte

| Testauswahl | Bestanden | Übersprungen |
|---|---:|---:|
| [Auth API](https://github.com/Epic-Nova/Auth-API/commit/a22dd7068a618c77130bd21fae0ff6551c66398b) mit 431 Assertions | 26 | 0 |
| [Web Foundation und Portal](https://github.com/Epic-Nova/Nova-Web-Foundation/commit/5f0e081f540ae72470150ebf7eda9b23e40f20e7) | 43 | 0 |
| Dashboard einschließlich isoliertem KeyForge-Worker und Chromium | 39 | 0 |
| Installation, Plan, Controls, Migration und Platzierung | 60 | 0 |
| Deployment Kit einschließlich Entwicklungsnetz und Freigabe | 54 | 5 |
| Gesamt | 222 | 5 |

Zusätzlich hat der Browser den Weg von der Anmeldung über die vier Netztypen, die Git-Zuweisung und den VPN-Download bis zur Abmeldung durchlaufen. Der Primary und der KeyForge-Worker liefen mit einer Test-PKI. Auth, DNS und Hostbeobachtungen waren in diesem Test simuliert. Das Portal wurde mit und ohne VPN-Profil geprüft. Der separate Agententest prüft die Verbindung mit gegenseitiger TLS-Authentifizierung und die TCP-Weiterleitung über Loopback. PostgreSQL hat die Pause, Rücksetzung, erneute Befüllung und den verweigerten Schreibzugriff eines Gasts bestätigt. Der Auth-Installer lief zweimal mit einer temporären MariaDB und erzeugte 39 Tabellen in Auth und 20 in Restrictions.

- **Mac und VPN** – Swift-Syntax und Shell geprüft. Die native App benötigt noch einen Build auf macOS, ein eingeschriebenes Gerät und einen realen WireGuard-Test mit zwei Personen.
- **Compute** – Docker Compose hat die Konfiguration mit null, einem und zwei lokalen Diensten akzeptiert. Der vollständige Containerstart scheiterte am Speicherplatz des Cloud-Rechners. Die Datenbanktests liefen deshalb direkt. Der Betreiber muss die freigegebenen Images, die anwendungsspezifischen Testdaten, die Verbindungsdaten und die Dienstkonfigurationen einsetzen. Das enthaltene Beispiel allein bildet keine ganze Firma ab.
- **Veröffentlichung** – Die Broker-Tests brauchen eine isolierte RabbitMQ-Instanz mit den passenden Identitäten. Die CI muss Tests ausführen, der Monitor die Canary-Gesundheit melden und der Publisher freigegebene Pakete in das nächste isolierte Register übertragen. Die Richtlinie ist pro Paketdienst einzurichten. Das Desktop-Programm lehnt ungeschützte Upload-Ziele ab.
- **Live-Betrieb** – Die Inventarquelle, die CDN-Domain, Zertifikate, Signaturfreigaben, Storage und produktiven Provider-Zugänge sind noch einzurichten. Automatische Skalierung bleibt deaktiviert. Für die spätere Paketfreigabe sind auch die Abhängigkeitswarnungen des Standardbranches zu prüfen.

Das gemeinsame Update-Paket und die Umstellung des laufenden Netzes warten weiterhin auf die Freigabe des Betreibers.
