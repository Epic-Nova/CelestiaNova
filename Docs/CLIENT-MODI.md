# Celestia Nova am Terminal

**Lokal planen, einen Host verwalten oder ein Netz öffnen.** Der Startmodus bestimmt die Aktionen von CanvasCore. Die Beispiele verwenden einen Linux-Production-Build im Celestia-Verzeichnis.

| Start | Erste Ansicht | Verfügbare Aktionen |
|---|---|---|
| `./Binaries/CelestiaNova` ohne Zuweisung und ohne aktive Verbindung | Local workspace | Connect to network, Extensions, Plan, Options und Quit |
| Eine zugewiesene Extension | Direkt das Menü der Extension | Eigenes Schema oder Status und angebotene CLI-Befehle |
| Mehrere zugewiesene Extensions | Responsibilities | Pro Aufgabe ein Menüeintrag |
| Netzwerk ausgewählt, verbundener Mesh-Client oder `CELESTIA_LOCAL_UI_CLIENT=1` | Netzauswahl bzw. Nova-ID-Anmeldung | Geschützte Ansichten erst nach bestätigter Administratorrolle |

## Navigation

![Lokaler Celestia-Client mit dem violetten Epic-Nova-Orbit und fünf Aktionen](Abbildungen/celestia-menu.png)

Terminalausgabe des lokalen Clients mit 104 Spalten. Der Orbit folgt der Auswahl. Unter 74 Spalten steht die Beschreibung unter der Liste. Bei wenig Höhe entfällt die Grafik. Der Pfeil › markiert die Auswahl auch ohne Farbdarstellung.

| Ansicht | Tastatur |
|---|---|
| Local workspace | 1–5 wählen einen Eintrag, Enter öffnet ihn. Esc beendet den lokalen Client. |
| Listen | ↑ und ↓, Tab und Shift+Tab wechseln den Eintrag. Home, End und die Bildtasten springen durch lange Listen. Die Maus zeigt die Vorschau, ein Klick öffnet den Eintrag. |
| Plan | Tab und Shift+Tab führen durch die Felder und beide Aktionszeilen. Im Diensteditor verwirft Esc die Änderungen am Entwurf. |
| Mesh | F6 wechselt zwischen Inhalt und Verbindungsaktionen. Nach bestätigter Rolle ist dort das Dashboard erreichbar. |
| Kommandozeile | `--celest` öffnet die Konsole. Tab übernimmt einen Vorschlag. `--celest progress` zeigt den Fortschritt ohne Erweiterungsstart. Esc schließt beide Ansichten. |

## Host zuweisen

```bash
./Binaries/CelestiaNova --load-extension dockerorchestrator
./Binaries/CelestiaNova --load-extension dockerorchestrator --load-extension stalwartorchestrator
```

Dauerhafte Zuweisungen stehen in `Configs/responsibilities.json`. Das [Beispiel](../Configs/responsibilities.example.json) enthält Docker und Stalwart. Zusätzliche `--load-extension`-Angaben werden einmalig ergänzt. Abhängigkeiten und allgemeine Autostarts zählen nicht als zugewiesene Dienste. Bei einer unbekannten oder fehlerhaften Zuweisung bricht der Start ab. Ein Dienst mit `--service-mode` oder ein Auftrag mit `--run-once` bleibt ohne interaktives Menü.

### Aufgaben automatisch erkennen

Beim interaktiven Start liest CanvasCore zusätzlich die lokalen Zuweisungen. Eine einzelne Aufgabe öffnet das zugehörige Menü. Bei mehreren Aufgaben erscheint **Responsibilities**. Die Erkennung erfolgt einmal beim Start. Änderungen an Zuweisungen werden beim nächsten Start sichtbar. Der reine Netzwerkclient überspringt diese Erkennung.

| Quelle | Was zählt |
|---|---|
| Rolleninstallation unter `share/celestianova/shipping-extensions.json` im Arbeitsverzeichnis | Die ausdrücklich unter `requested` installierten Erweiterungen. `extensions` enthält zusätzlich die Abhängigkeiten. |
| [Fleet-Journal](../Tools/DeploymentKit/fleet/README.md) unter `/var/lib/celestia-fleet/journal/*.json` auf Linux | Die aktive Rollen-ID und ihre zugehörige Versandliste unter `instances/<id>/share/celestianova/shipping-extensions.json`. Das Journal muss dieselben installierten IDs enthalten. Ausgemusterte und noch ausstehende Versionen bleiben außen vor. |
| Dienststatus unter `Runtime/status/service-status.json` | Aktive, noch gültige `managed`-Meldungen eines Dienstes mit `--service-mode --load-extension …`. Nur explizit angeforderte und tatsächlich geladene Module zählen. Beim sauberen Stoppen endet die Meldung direkt, sonst nach zwei Intervallen plus zehn Sekunden. Alte Statusdateien und `--run-once` ohne `managed` tragen keine Aufgaben bei. |

`CELESTIA_FLEET_ROOT` und `CELESTIA_DISCOVERY_STATUS_FILE` erlauben abweichende absolute Pfade. Unter Linux müssen die erkannten Dateien und ihre direkten Verzeichnisse dem aktuellen Benutzer oder root gehören und vor Gruppen- und Fremdschreibzugriff geschützt sein. Bei einer fehlerhaften oder unlesbaren Zuweisung den lokalen Startfehler beheben. Der Fleet-Host verwendet für Docker, eingebettete Prozesse und systemd dieselbe aktive Rolle. Das Menü lädt die passende **lokal installierte** Extension. Das Vorhandensein eines Docker-Sockets allein stellt keine Zuweisung dar. Canvas öffnet weder ungeprüfte Bibliotheken aus dem Rollenverzeichnis noch eine Shell in einem Container.

**Extensions** erscheint nur im lokalen Arbeitsbereich. Mit der Maus oder den Pfeiltasten zeigt die Liste Beschreibung, Version und Ladestatus an. Eingabe öffnet das Menü. Ein noch inaktives Modul erfordert standardmäßig eine Bestätigung. Fehlt ein eigenes Menüschema, zeigt CanvasCore den Laufzeitstatus und die CLI-Befehle. **Install Docker** ruft nach separater Bestätigung den lokalen Docker-Helfer auf. Andere Befehle in dieser Ersatzansicht sind eine Referenz für die CLI. AegisCore und MeshCore führen zur Anmeldung. Die Esc-Taste führt zurück.

[Diagramm der Menüwahl und Netzwerksteuerung](Abbildungen/client-steuerung.png) · [Berechtigungen und Aktionen einrichten](../Extensions/Orchestrators/CoreOrchestrator/Content/InfrastructureBoot/deploy/celestia/MESH-CONTROL.md)

## Mit einem Netzwerk verbinden

1. **Connect to network** öffnen. Voreingestellt sind **Epic Nova** über `https://gateway.api.epicnova.net` und **Local development** über `https://localhost:8443`. Weitere vertrauenswürdige Second-Party-Netze lassen sich über [Configs/networks.example.json](../Configs/networks.example.json) als `Configs/networks.json` hinterlegen. Die Adresse muss einen HTTPS-Ursprung ohne Pfad angeben. Der lokale Eintrag erlaubt nur `localhost` oder `127.0.0.1` mit passendem TLS-Zertifikat.
2. Das Netz auswählen und die Geräteanmeldung im Browser abschließen. Erst die serverseitige Bestätigung der Rolle **Network Administrator** schaltet die Mesh-Liste und **Dashboard** frei. AegisCore prüft die Rolle regelmäßig neu. Abgelaufene oder abgelehnte Freigaben sperren die Ansicht. Die Dienste prüfen weiterhin die Rechte für jeden geschützten Aufruf.
3. **Disconnect** beendet die Sitzung und löscht die gespeicherte Anmeldung. **Quit** verlässt den Client. Mit `CELESTIA_LOCAL_UI_CLIENT=1 ./Binaries/CelestiaNova` startet ein reiner Netzwerkclient. Dieser akzeptiert keine lokalen CLI-Argumente, bietet keinen Extension-Explorer an und lädt nur Clientmodule samt Abhängigkeiten. Auch nach dem Trennen bleibt er in der Netzauswahl.

**Options** bietet Mausnavigation, Startbestätigung und **Remember login**. Lediglich die ersten beiden Schalter stehen in `Configs/client-options.json`. Für die Anmeldung nutzt AegisCore den geschützten KeyForge-Speicher. Beim Wiederherstellen müssen Netzwerk-ID und Ursprung weiterhin zum vertrauenswürdigen Katalog passen. Eine gespeicherte Sitzung behält ihr Ablaufdatum und braucht eine neue Rollenprüfung. Ist der geschützte Speicher nicht verfügbar, bleibt die Sitzung im Arbeitsspeicher. Das Anmeldekennwort wird nicht gespeichert.

### Signiertes Verzeichnis für Second-Party-Netze

Ein Netzwerkbetreiber kann die Liste unabhängig von Client-Releases veröffentlichen. Das [Publikationswerkzeug](../Extensions/Orchestrators/CoreOrchestrator/Content/InfrastructureBoot/deploy/discovery/publish_networks.py) benötigt Python ab 3.10 und OpenSSL 3. Die Beispieldomain vor dem Einsatz ersetzen. Ein lokaler Test kann die Verzeichnisadresse `https://localhost:<port>` mit gültigem Zertifikat verwenden. Für veröffentlichte Second-Party-Gateways ist weiterhin ein eigener DNS-Name erforderlich. Der private Ed25519-Schlüssel bleibt beim Herausgeber außerhalb des Webverzeichnisses. Nur für die erste Einrichtung einen neuen Schlüssel erzeugen.

```bash
umask 077
mkdir -p "$HOME/.local/share/celestia-signing"
key="$HOME/.local/share/celestia-signing/networks.pem"
test -e "$key" || openssl genpkey -algorithm Ed25519 -out "$key"
publisher=Extensions/Orchestrators/CoreOrchestrator/Content/InfrastructureBoot/deploy/discovery/publish_networks.py
python3 "$publisher" --key "$key" --origin https://directory.example \
  --networks Configs/networks.example.json --revision 1 --ttl 3600 \
  --output public/.well-known/celestia-networks.json > network-directory.json
```

1. Die erzeugte Datei `public/.well-known/celestia-networks.json` per HTTPS an genau der angegebenen Domain unter `/.well-known/celestia-networks.json` bereitstellen. Auf dem Webserver müssen die Verzeichnisse für den ausliefernden Prozess lesbar sein. Bei jeder erneuten Publikation die Revision erhöhen, auch wenn lediglich der Gültigkeitszeitraum verlängert wird. Vor Ablauf erneuern, höchstens 24 Stunden Gültigkeit. Ein leeres `networks`-Array entfernt alle dynamischen Einträge.
2. `network-directory.json` enthält den öffentlichen Schlüssel, den festen HTTPS-Ursprung und die Mindestrevision. Diese Datei über einen unabhängig vertrauenswürdigen Weg in `Configs/network-directory.json` installieren. Den Schlüssel vorab mit dem Herausgeber vergleichen. Die letzten 32 Bytes aus `openssl pkey -in "$key" -pubout -outform DER` entsprechen dem Feld `public_key` in Hexadezimaldarstellung. Niemals den privaten Schlüssel verteilen.
3. Im Client **Connect to network → Refresh trusted networks** auswählen. HTTPAgent lädt die Liste ohne Anmeldedaten. Die erfolgreiche Prüfung zeigt die Revisionsnummer. Der Client startet auch offline und lädt nur auf Anforderung nach. Canvas und Aegis prüfen bei jedem Lesen Signatur, Ursprung, Zeit und Mindestrevision. Nur Einträge mit `party: "second"` sind zulässig. Verwende eindeutige IDs, druckbare ASCII-Namen und HTTPS-Adressen. Lokal konfigurierte Netzwerke dürfen sich mit keinem Eintrag überschneiden.
4. Eine fehlgeschlagene Aktualisierung belässt die letzte verwertbare Liste bis zum Ablauf. Frühere Revisionen oder geänderte Inhalte unter derselben Revision dürfen den lokalen Stand nicht ersetzen. Der lokale Cache unter `Runtime/network-directory/catalogue.json` enthält ausschließlich öffentliches Verzeichnis-Material. Bei einem Schlüsselwechsel zuerst über einen vertrauenswürdigen Kanal die neue Konfiguration und Mindestrevision installieren, den bisherigen Cache im geschlossenen Client entfernen und die Liste neu abrufen. Bei einem verlorenen Cache sichert nur die konfigurierte Mindestrevision gegen ältere gültig signierte Listen ab.

Für geschützte Fernaktionen gelten die [Regeln für Mesh-Zugriff](../Extensions/Orchestrators/CoreOrchestrator/Content/InfrastructureBoot/deploy/celestia/MESH-CONTROL.md). Die Aufnahme ins Verzeichnis gewährt keine Administratorrechte.

## Plan erstellen und prüfen

[CoreOrchestrator](../Extensions/Orchestrators/CoreOrchestrator/Content/InfrastructureBoot/README.md) und Node.js ab Version 22 werden benötigt. **Plan** öffnet einen Editor für Arbeitsverzeichnis, Zieldatei, Katalog und Auswahl. Beide Pfade müssen absolut sein. Das Arbeitsverzeichnis muss bereits existieren. `INFRA_CELESTIA_WORKSPACE` setzt den Vorgabewert. Unter **Trusted catalog** ist `local` voreingestellt. Dieser Katalog ist im Paket enthalten. Der erste Plan funktioniert damit ohne laufendes Gateway.

- **Create new plan** speichert eine neue `.infraboot`-Datei. Vorhandene Dateien bleiben unverändert. Ohne Auswahl enthält der lokale Plan KeyForge, MariaDB, Redis, RabbitMQ, Auth-API, Gateway, Celestia und Registry.
- **Offerings** akzeptiert IDs wie `cdn,storage-api`. Die Auswahl `storage-api` zieht das CDN als Abhängigkeit nach. Für weitere Angebote ist ein vertrauenswürdiger API-Katalog nötig. Die Schreibweise `gateway@host.example@native` plant einen externen Rechner. Der lokale Compose-Auftrag akzeptiert ausschließlich lokale Container.
- **Validate plan** prüft unter anderem die Version, den Katalog-Fingerabdruck, erforderliche Dienste und Abhängigkeiten. Die Vorschau zeigt die gewählten Dienste. Die Ausführung erfolgt separat.

Der gleiche Ablauf über die CLI erzeugt einen Plan für die lokale Entwicklung mit Storage und CDN.

```bash
export INFRA_CELESTIA_WORKSPACE="$HOME/celestia-lab"
mkdir -p "$INFRA_CELESTIA_WORKSPACE"
plan="$INFRA_CELESTIA_WORKSPACE/dev.infraboot"
./Binaries/CelestiaNova --run-once --load-extension coreorchestrator \
  --create-infrastructure-plan "$plan" --infrastructure-catalog-base local \
  --infrastructure-offerings storage-api
./Binaries/CelestiaNova --run-once --load-extension coreorchestrator \
  --validate-infrastructure-plan "$plan" --infrastructure-catalog-base local
```

## Ubuntu-Server vom Mac aus planen

Im Quellordner [`bash Celestia.command`](../Celestia.command) ausführen. Im unverbundenen Client **Plan → Import .infraboot** öffnen. Der Import setzt den Katalog `owner` und erzeugt eine private Arbeitskopie. **Edit services** bearbeitet Git-Quellen, Revision, Build-Kontext, Dockerfile, Port, Domain und den lokalen Pfad zur Umgebungsdatei. Fehlende Werte sind als Entwurf zulässig. **Prepare files** legt die lokalen Vorlagen an. **Set up server** startet die Einrichtung mit YubiKey, WireGuard und geschütztem SSH aus demselben Menü.

[Anleitung](../Extensions/Orchestrators/CoreOrchestrator/Content/InfrastructureBoot/MAC-SETUP.md) · [Native Menübedienung](../Extensions/Core/CanvasCore/Tests/ServicePlan.md) · [Plan](../Extensions/Orchestrators/CoreOrchestrator/Content/InfrastructureBoot/examples/ubuntu22-owner.infraboot)

[Optionaler separater Tk-Editor mit Testprojekten](Abbildungen/mac-editor.png)

```mermaid
flowchart TD
    B["bash Celestia.command"] --> M["Celestia Nova · Plan"]
    M --> I["Import .infraboot · private Kopie"]
    I --> E1["Edit services · Git und Domains"]
    E1 --> V["Prepare files · private Einstellungen ergänzen"]
    V --> S["Set up server · Plan prüfen"]
    S -->|Unvollständig| E1
    S -->|Freigabe| Y["YubiKey · PIN und Berührung"]
    Y --> W["WireGuard auf dem Mac aktivieren"]
    W --> T["Zwei unabhängige SSH-Verbindungen"]
    T -->|Bestätigt| L["Nur SSH im VPN · Eigentümer"]
    T -->|Frist abgelaufen| R["Bisherigen SSH-Zugang wiederherstellen"]
    L --> D["Geschützte Erstinstallation"]
    D --> DB["MariaDB und PostgreSQL · nativ"]
    D --> C["Dienstimages und Git-Builds"]
    C --> E["Öffentliche Websites, API, Mail und DNS"]
    C --> P["Dashboard · internes HTTPS"]
    W --> P
```

## Lokale Entwicklungsumgebung

Das Starten benötigt Docker Compose, die vorbereiteten Rollenpakete, die passenden Auth-API- und AuthenticationProviders-Checkouts neben dem Arbeitsverzeichnis und für die gewählten Zusatzdienste deren Releases und Publikationsdaten. Die [Installationsanleitung](../Extensions/Orchestrators/CoreOrchestrator/Content/InfrastructureBoot/README.md) beschreibt die Voraussetzungen. Die Entwicklungsumgebung verwendet lokale Testberechtigungen.

Für den lokalen Plan sind unter `$INFRA_CELESTIA_WORKSPACE/.runtime/dev-client-tls/` zwei Dateien erforderlich. `localhost-chain.pem` enthält zuerst das derzeit gültige Serverzertifikat mit DNS-SAN `localhost`, danach die Ausstellerkette. `localhost-key.pem` enthält den passenden privaten Schlüssel mit Dateimodus `0600`. Der Client muss dem Aussteller vertrauen. Die Vorprüfung lehnt falsche Hostnamen, fremde Schlüssel und zu weit geöffnete Schlüsseldateien vor dem Docker-Start ab. Die [Compose-Erweiterung](../Extensions/Orchestrators/CoreOrchestrator/Content/InfrastructureBoot/deploy/dev-client.compose.yaml) bindet das Gateway für den Client an `127.0.0.1:8443`. Der [TLS-Listener](../Extensions/Orchestrators/CoreOrchestrator/Content/InfrastructureBoot/deploy/network/dev-client.yml) erwartet TLS 1.3 und SNI `localhost`.

```bash
./Binaries/CelestiaNova --run-once --load-extension coreorchestrator \
  --apply-infrastructure-plan "$plan" --infrastructure-catalog-base local
node Extensions/Orchestrators/CoreOrchestrator/Content/InfrastructureBoot/scripts/start-network-portal.mjs \
  "$INFRA_CELESTIA_WORKSPACE"
```

Der zweite Befehl startet das bereits gebaute Portal aus `../Nova-Web-Foundation/apps/network-portal/dist/server/entry.mjs` relativ zum Entwicklungsarbeitsverzeichnis. Alternativ erkennt der Starter auch den bisherigen Ordnernamen `EpicNovaWebFoundation`. Die lokale Browserfreigabe nutzt standardmäßig `http://127.0.0.1:4321/network/device/`. Die [lokale Freigaberoute](../Extensions/Orchestrators/CoreOrchestrator/Content/InfrastructureBoot/deploy/network/dev-approval.yml) lässt beim Entwicklungsplan `POST http://127.0.0.1:18080/api/v1/native-login/decision` zu. `INFRA_GATEWAY_PORT` kann den Standardport 18080 ersetzen. Im zweiten Terminal den Netzwerkclient starten.

```bash
  CELESTIA_LOCAL_UI_CLIENT=1 ./Binaries/CelestiaNova
```

Standardmäßig bestätigt das Network Portal die Geräteanmeldung. Sollen auch genehmigte Novaverse-Testkonten die Anmeldung bestätigen, beim Anwenden des Plans ausdrücklich `CELESTIA_DEV_NOVAVERSE_APPROVAL=1` setzen. Das erfordert eine registrierte Client-ID in `.runtime/novaverse-nova-id-dev/client-id`. Die Browser-Adresse für den lokalen Client bleibt unverändert.

**Local development** auswählen. Die Gateway-Verbindung bleibt HTTPS. Der lokale Katalog setzt die installierten Anwendungsstandards voraus. Eigene Knotenkonfigurationen, Ferninstallation und produktive Endpunkte gehören in einen getrennt geprüften Plan.

Die Freigabe eines Gerätecodes läuft über die Sitzung des Network Portals. Nur der lokale Entwicklungsplan bindet die [zusätzliche Traefik-Regel](../Extensions/Orchestrators/CoreOrchestrator/Content/InfrastructureBoot/deploy/network/dev-approval.yml) ein. Sie lässt am Loopback-Host `127.0.0.1` ausschließlich `POST /api/v1/native-login/decision` mit Bearer, ohne Browser-Origin und mit höchstens 1024 Byte zu. Die Auth-API entscheidet über die Berechtigung. Der Terminalclient erreicht weiterhin `https://localhost:8443`. Die Portal-Anmeldung nutzt `http://127.0.0.1:4321/network/device/`. Bei geändertem `INFRA_GATEWAY_PORT` denselben Wert beim Portalstart setzen.

Der [Test der Browserfreigabe](../Extensions/Orchestrators/CoreOrchestrator/Content/InfrastructureBoot/scripts/test-dev-approval.cjs) benötigt das gebaute Netzwerkportal, Node.js mit Playwright, Chromium, einen freien Port 4321 und Traefik 3.7.19. Er verwendet ein temporäres Arbeitsverzeichnis und eine simulierte Auth-API.

```sh
node Extensions/Orchestrators/CoreOrchestrator/Content/InfrastructureBoot/scripts/test-dev-approval.cjs /absoluter/Pfad/Nova-Web-Foundation /absoluter/Pfad/traefik
```

## Nachweise und Grenzen

Im Projektordner startet `bash Celestia.command --check` die SDK- und Linkprüfungen. Für einen vollständigen lokalen Test inklusive Installation `bash Celestia.command --test` verwenden. Der [Terminaltest](../Extensions/Core/CanvasCore/Tests/ClientMenuPty.py) arbeitet in einer temporären Kopie. Er prüft die Startansichten der zwölf mitgelieferten Erweiterungen, die Netzwerkauswahl, lokale Einstellungen, Zuweisungen, Konsole und Fortschrittsanzeige sowie Planimport, Bearbeitung und Setup-Abbruch vor SSH. Das deckt die Einstiegspunkte ab. Einzelne Provider-Aktionen benötigen eigene Integrationstests.

Der [Mesh-Test](../Extensions/Core/AegisCore/Tests/MeshClientPty.py) verwendet getrennt davon lokale Testdienste für Auth und Gateway. Er prüft unter anderem die Navigation bei verzögerten Antworten. Nach dem Wechsel einer Aktion darf ein verspätetes Ergebnis kein altes Formular öffnen.

Die Modus- und Katalogtests prüfen Zuweisungen, Ursprungsbindung und Menüschema. Der Offline-Test signiert echte Verzeichnisdaten und prüft Manipulation, Ablauf und Rollback mit dem C++-Client. Der Linux-Terminaltest nutzt vorbereitete Status- und Fleet-Dateien und die kompilierten Erweiterungen. `--directory` prüft den HTTPS-Abruf von einem temporären lokalen Server und die Ablehnung einer manipulierten Antwort. Die Plantests prüfen die lokale Dateierzeugung, die zusammengesetzte Compose-Konfiguration und den TLS-Abbruch bei ungültigem Material.

```bash
canvas=Extensions/Core/CanvasCore
c++ -std=c++17 -Wall -Wextra -Wpedantic -fsanitize=address,undefined \
  -fno-omit-frame-pointer -no-pie -I Source/Public -I Source/ThirdParty \
  "$canvas/Tests/ClientModeTests.cpp" -lcrypto -o /tmp/celestia-mode-tests
python3 "$canvas/Tests/NetworkDirectory.py" /tmp/celestia-mode-tests
python3 "$canvas/Tests/ClientMenuPty.py" --planner --directory
node --test Extensions/Orchestrators/CoreOrchestrator/Content/InfrastructureBoot/scripts/{planner,overlays}.test.mjs
```

Ein vollständiger Start aller Container mit echtem Browser-Login, den externen Provider-Projekten und einer freigegebenen Netzwerkrolle ist ein eigener Integrationstest.
