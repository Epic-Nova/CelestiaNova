# Celestia Nova auf dem Mac · ein Ubuntu-Server

Das Paket enthält den InfraBoot-Controller, den Plan und den grafischen Projekteditor. Es gibt keine signierte macOS-App. Der Mac führt Git und SSH aus. Ubuntu 22.04 LTS baut die Container für die Prozessorarchitektur des Servers. Für den Editor braucht der Mac weder Docker noch die Linux-Binaries.

**Stand** · Die lokale Planung, beide Menüvarianten, Git-Abrufe, Zugriffsprüfungen und Teile der Serverkonfiguration wurden im Linux-Labor geprüft. Auf einem eigenen Testserver mit Provider-Konsole erst die Anmeldung, den Neustart und die Wiederherstellung abnehmen. Das Gesamtsetup mit physischem YubiKey, Mac und produktiven Images steht noch aus. Es ist eine Erstinstallation auf einer leeren Maschine. Keine Migration eines bestehenden Hosts starten.

## 1. Start auf dem Mac

1. Git, Node.js ab 22, Python ab 3.10, das zur Python-Version passende Tk, FIDO-fähiges OpenSSH und WireGuard-Tools installieren. Zusätzlich die WireGuard-App für den Import bereithalten. Mit Homebrew geht das zum Beispiel so.

   ```bash
   brew install git node python openssh wireguard-tools
   brew install "python-tk@$(python3 -c 'import sys; print("%d.%d" % sys.version_info[:2])')"
   ```

2. ZIP vollständig entpacken und im entpackten Hauptordner `Celestia.command` öffnen. Im Terminal lässt sich der geprüfte Starter auch mit `bash Celestia.command` ausführen. macOS-Schutzfunktionen eingeschaltet lassen. Der Starter legt `~/.celestia-owner/` mit Modus 0700 und private Dateien mit 0600 an. In einem Quellcheckout steht der Starter unter `Extensions/Orchestrators/CoreOrchestrator/Content/InfrastructureBoot/`.
3. **1 · Sites und Git bearbeiten** öffnet den Editor. **Use HEAD** übernimmt nach Prüfung die aktuelle Commit-ID. Speichern behält die konkrete Revision. Vor dem Installieren den Quellstand und die Dockerfiles überprüfen. Zugriffsrechte auf private GitHub-Repositories kommen vom Git-Client auf dem Mac. Eine Anmeldung über SSH oder den macOS-Schlüsselbund reicht aus.

Im nativen Celestia-Client ohne Netzwerkverbindung **Plan** wählen. Arbeitsverzeichnis und Datei als absolute Pfade angeben. **Trusted catalog** auf `owner` setzen. **Edit services** öffnet vorhandene Pläne. Bei einer neuen Datei **Offerings** leer lassen und **Create new plan** wählen. Die Datei enthält acht bearbeitbare Git-Quellen und die Infrastruktur für einen Server. Der lokale Dev-Katalog bleibt unabhängig.

| Im Projekteditor | Ausgangswert |
| --- | --- |
| Novaverse, Document Center, Auth-API, Netzwerkportal | Repos und feste Commits, Vorlagen für Ports und Domains |
| Everything Gorgeous API | Repo und Commit vorhanden, Domain fehlt |
| CTO-Portfolio API und Web, Studio-Website | Repo, Commit, Domain und Port ergänzen. Kontext und Dockerfile prüfen |

Für jede Quelle einen relativen Build-Kontext, einen relativen Dockerfile-Pfad oder die mitgelieferte Vorlage und einen eigenen `env/*.env`-Pfad eintragen. Private GitHub-Clone-URLs haben die Form `https://github.com/org/projekt.git` oder `git@github.com:org/projekt.git`. **2 · Git-Abruf prüfen** lädt die ausgewählten, ausgefüllten Quellen auf dem Mac und erzeugt temporäre TAR-Dateien. Der Operator lädt keine Submodule nach. Der bekannte Verwaltungsverweis der API wird ausgelassen. Bei anderen Submodulen oder symbolischen Links stoppt der Build. Nur eigene geprüfte Repositories verwenden. Ein Dockerfile führt Code auf dem Zielserver aus.

**Plan prüfen** akzeptiert Entwürfe. **3 · Konfiguration prüfen** erfordert alle aktivierten Quellen und die privaten Einstellungen. Optionale Websites können für eine Teilinstallation deaktiviert werden, solange keine aktivierte Abhängigkeit sie braucht. Vor der ersten Installation entscheiden, welche Dienste mitgehen. Ein erneuter Komplettlauf zur Aktualisierung ist gesperrt.

## 2. Private Einstellungen

Im Arbeitsordner `owner.json`, `env/` und `secrets/` lokal ergänzen. Der Plan enthält Pfade und Git-Informationen. Er gehört nur in vertrauenswürdige Hände. Es werden weder Passwörter noch ganze Umgebungsdateien in den Plan übernommen. Eine eigene private Arbeitskopie je Server verwenden. Keine Zugangsdaten per Chat übermitteln.

- In `owner.json` stehen `identity` für das lokale OpenSSH-SK-Handle und `host_key` für die öffentliche Pin-Datei. Der Starter trägt die gewählte Identität bei Schritt 4 ein.
- Unter `images` werden zehn freigegebene, für den Server gebaute Rollenimages benötigt. Eintrag je Rolle im Format `registry.example.test/team/rolle@sha256:<64 Hexzeichen>`. Die Server-Registry muss diese Images ausliefern können. Bei privaten Images zuerst über die abgesicherte Konsole am Server anmelden. Der Operator überträgt keinen Docker- oder Git-Login. Ein leeres Basisimage allein enthält keinen Dienststart. Jedes Rollenimage braucht den richtigen Startbefehl, eine funktionsfähige Docker-HEALTHCHECK-Anweisung und schreibbare Datenverzeichnisse für seinen Benutzer.
- `env/<dienst>.env` enthält pro Zeile `NAME=Wert` in Docker-env-file-Syntax. Keine Shell-Auswertung oder Weitervererbung lokaler Variablen. Kommentare mit `#` sind erlaubt. Leere Pflichtwerte ergänzen. Der Server erhält die Dateien ausschließlich über die gepinnte SSH-Sitzung im VPN. Betreiber mit Root- oder Docker-Rechten können Laufzeitvariablen lesen. Für Schlüssel private Dateien benutzen.
- Die geschützte Eingabe `secrets/<dienst>/` wird nur diesem Dienst als `/run/secrets` lesbar eingehängt. Einfache Dateinamen ohne Unterordner benutzen. Die Standardvorlagen schließen `.env*`, private Schlüsseldateien und bekannte Credential-Dateien aus dem Git-Build aus. Kein Geheimnis in Git ablegen.
- `secrets/auth-api/` benötigt `infra_auth_jwk`, `infra_keyforge_authority`, `infra_auth_profile` als öffentlichen PEM-Schlüssel, `infra_workload_verifier` als 43 Zeichen Base64url, `infra_portal_client_id` als UUID und `infra_portal_client_secret`. Auth-APP_KEY aus dem passenden KeyForge-Bestand und zu Redis passendes Passwort ergänzen. Der Starter erzeugt einen eigenen Sitzungsschlüssel für das Portal. Der Installer übernimmt dessen Client-ID und Secret aus der Auth-Konfiguration.
- `secrets/gateway/` enthält `ca.pem`, `client.pem` und `client-key.pem` für den internen mTLS-Weg zum Primary. Den Operator in Nova ID, Mesh und Dashboard zuweisen. Das Gateway benötigt eine passende Auth-Veröffentlichung. Das Celestia-Image braucht den Listener auf 19444, eine vertrauenswürdige Zertifikatskette und den korrekten Fingerabdruck des Gateway-Clients. Das private Auth-Prüfziel auf der internen Bridge ist auf die Validierung des Primary beschränkt.
- `secrets/edge/<id>.crt` enthält die PEM-Kette und `<id>.key` den zugehörigen TLS-Schlüssel je aktivem Webziel. Für `auth-api` heißen beide Dateien `gateway.crt` und `gateway.key`. Dafür ist eine öffentlich vertrauenswürdige Kette mit passendem Hostnamen nötig. Für `network-portal` das interne KeyForge-Zertifikat verwenden. Der Signaturschlüssel der CA bleibt bei der CA. Bei Änderungen der Domains die URLs in den jeweiligen env-Dateien anpassen.
- `secrets/database/` erlaubt vorab bereitgestelltes KeyForge-Material. Bei eigenen TLS-Dateien das vollständige Set `db-ca.crt`, `db-server.crt`, `db-server.key` mit Server-SAN `IP:172.30.240.1` hinterlegen. Ohne dieses Set erzeugt der Bootstrap lokal eine DB-CA. Die optionalen Rollenkennwörter und Pfade stehen in `scripts/owner_databases.py`. Nach der Ersteinrichtung werden die Zugangsdaten auf dem Host wiederverwendet.

## 3. Zugriff einrichten

Einen frischen Ubuntu-Server 22.04 mit direkt zugewiesener öffentlicher IPv4 und eigener Provider-Konsole verwenden. Bei vorgeschaltetem NAT, aktiver UFW oder einem vorhandenen Datenbankserver stoppen. Für die Erstverbindung TCP 22 auf die eigene Quelladresse beschränken und UDP 51820 zulassen. Der SSH-Hostschlüssel muss unabhängig von dieser Verbindung bestätigt werden.

1. In der Provider-Konsole `cat /etc/ssh/ssh_host_ed25519_key.pub` ausführen und nur die öffentliche Zeile als `~/.celestia-owner/host.pub` speichern. Fingerabdruck mit der Provider-Konsole abgleichen.
2. **4 · YubiKey einlesen** importiert auf Wunsch vorhandene residente FIDO2-SSH-Handles. Das Signaturgeheimnis bleibt auf dem Gerät. Für einen neuen Schlüssel siehe die [Anleitung für den YubiKey](scripts/mac-bootstrap/README.md#use-your-own-yubikey). FIDO2-PIN und Berührung sind erforderlich.
3. **5 · WireGuard einrichten** fragt die IPv4 und den Startbenutzer ab. Das Passwort ausschließlich in der lokalen OpenSSH-Eingabe eingeben. Ein anderer Startbenutzer als root benötigt `sudo -n`. Die neue Datei `~/.celestia-owner/owner.conf` enthält den privaten Geräte-Schlüssel. Auf diesem Mac in WireGuard mit **⌘⇧G** im Dateidialog auswählen und aktivieren.
4. **6 · SSH über VPN absichern** bei offener Provider-Konsole starten. Die erste Login-Prüfung über den Tunnel startet die Umschaltung. Die zweite unabhängige Verbindung muss innerhalb von 120 Sekunden gelingen. Bei einem Fehler greift der Rückweg aus der [Serveranleitung](scripts/server-bootstrap/README.md). Danach mit **8 · SSH als Eigentümer** erneut anmelden, die Wiederherstellung testen und öffentliches TCP 22 auch beim Provider entfernen. Bei verlorenem YubiKey oder Mac ist die unabhängige Konsole nötig. Das Verfahren schützt die SSH-Anmeldung. Provider-Konsolen und lokale Systemkonten bleiben separat.
5. **7 · Server installieren** erst nach erfolgreicher Vorprüfung ausführen. Die Freigabe mit `INSTALL` startet den Lauf. Der Server prüft den gesperrten SSH-Zustand, baut die Quellen, installiert native Datenbanken, startet die Rollen und veröffentlicht nach den Dienstprüfungen die HTTPS-Konfiguration. Fehlgeschlagene Läufe entfernen nur die eigenen neu gestarteten Container. Paketinstallation, DB-Migrationen, Daten und Firewall bleiben erhalten. Vor einem Wiederanlauf die Ursache und den Datenbestand kontrollieren.

## 4. Betrieb und Abnahme

| Dienst | Erreichbarkeit und Voraussetzungen |
| --- | --- |
| Portal | `https://dashboard.network.epicnova.net/network/control/` nur im VPN. Über privates DNS oder in der lokalen Hosts-Datei auf `10.77.240.1` auflösen. Das öffentliche CA-Zertifikat nach Prüfung des Fingerabdrucks im macOS-Schlüsselbund installieren. |
| Öffentliche Webziele | Eigene A-Einträge auf die öffentliche IPv4 und passende Zertifikate. Nginx wählt die Website nach Host und TLS aus. Die Auth-Route geht zum Rust-Gateway. |
| Infrastruktur | KeyForge, Redis, RabbitMQ, Celestia Primary, Auth-Provider, Paketdienst, Fleet Registry, CoreDNS, Stalwart, Rust-Gateway als rollenfertige Images. Broker, Admin-UI und Datenbanken haben keine öffentliche Docker-Freigabe. |
| Mail und DNS | Stalwart veröffentlicht die Mailports. CoreDNS erhält TCP und UDP 53. Die passenden Zonen, Delegationen, SPF, DKIM, DMARC, MX und Reverse DNS separat prüfen. |
| Daten | MariaDB und PostgreSQL 15 laufen nativ auf Ubuntu. Getrennte Datenbanken und Rollen mit TLS und festen Bridge-Adressen. Ein Einzelserver hat keinen HA-Failover. Die Gateway-Datenbank ist vorbereitet. Der einzelne Gateway arbeitet standardmäßig lokal. |
| Betriebsgrenzen | KeyForge-Richtlinien und Secrets, Broker-mTLS, DNS- und Stalwart-Konfiguration, Datensicherung, Update- und Zertifikatsrotation liegen in den jeweiligen Rollen. Beliebige Standardimages reichen dafür nicht aus. |

Vor der Freigabe zuerst ohne VPN prüfen, dass SSH und Dashboard gesperrt bleiben. Anschließend WireGuard aktivieren, SSH mit dem richtigen und einem anderen Schlüssel testen, das Portal anmelden und einen Neustart prüfen. Die Tests im Projekt ersetzen diese Prüfung auf der Zielmaschine nicht.
