# Celestia Nova am Terminal

**Lokal planen, einen Host verwalten oder ein Netz öffnen.** Der Startmodus bestimmt die Aktionen von CanvasCore. Die Beispiele verwenden einen Linux-Production-Build im Celestia-Verzeichnis.

| Start | Erste Ansicht | Verfügbare Aktionen |
|---|---|---|
| `./Binaries/CelestiaNova` ohne Zuweisung und ohne aktive Verbindung | Local workspace | Connect to network, Extensions, Plan, Options und Quit |
| Eine zugewiesene Extension | Direkt das Menü der Extension | Eigenes Schema oder Status und angebotene CLI-Befehle |
| Mehrere zugewiesene Extensions | Responsibilities | Pro Aufgabe ein Menüeintrag |
| Netzwerk ausgewählt, verbundener Mesh-Client oder `CELESTIA_LOCAL_UI_CLIENT=1` | Netzauswahl bzw. Nova-ID-Anmeldung | Geschützte Ansichten erst nach bestätigter Administratorrolle |

## Host zuweisen

```bash
./Binaries/CelestiaNova --load-extension dockerorchestrator
./Binaries/CelestiaNova --load-extension dockerorchestrator --load-extension stalwartorchestrator
```

Dauerhafte Zuweisungen stehen in `Configs/responsibilities.json`. Das [Beispiel](../Configs/responsibilities.example.json) enthält Docker und Stalwart. Zusätzliche `--load-extension`-Angaben werden einmalig ergänzt. Abhängigkeiten und allgemeine Autostarts zählen nicht als zugewiesene Dienste. Bei einer unbekannten oder fehlerhaften Zuweisung bricht der Start ab. Ein Dienst mit `--service-mode` oder ein Auftrag mit `--run-once` bleibt ohne interaktives Menü.

**Extensions** erscheint nur im lokalen Arbeitsbereich. Mit der Maus oder den Pfeiltasten zeigt die Liste Beschreibung, Version und Ladestatus an. Eingabe öffnet das Menü. Ein noch inaktives Modul erfordert standardmäßig eine Bestätigung. Fehlt ein eigenes Menüschema, zeigt CanvasCore den Laufzeitstatus und die CLI-Befehle. **Install Docker** ruft nach separater Bestätigung den lokalen Docker-Helfer auf. Andere Befehle in dieser Ersatzansicht sind eine Referenz für die CLI. AegisCore und MeshCore führen zur Anmeldung. Die Esc-Taste führt zurück.

## Mit einem Netzwerk verbinden

1. **Connect to network** öffnen. Voreingestellt sind **Epic Nova** über `https://gateway.api.epicnova.net` und **Local development** über `https://localhost:8443`. Weitere vertrauenswürdige Second-Party-Netze lassen sich über [Configs/networks.example.json](../Configs/networks.example.json) als `Configs/networks.json` hinterlegen. Die Adresse muss einen HTTPS-Ursprung ohne Pfad angeben. Der lokale Eintrag erlaubt nur `localhost` oder `127.0.0.1` mit passendem TLS-Zertifikat.
2. Das Netz auswählen und die Geräteanmeldung im Browser abschließen. Erst die serverseitige Bestätigung der Rolle **Network Administrator** schaltet die Mesh-Liste und **Dashboard** frei. AegisCore prüft die Rolle regelmäßig neu. Abgelaufene oder abgelehnte Freigaben sperren die Ansicht. Die Dienste prüfen weiterhin die Rechte für jeden geschützten Aufruf.
3. **Disconnect** beendet die Sitzung und löscht die gespeicherte Anmeldung. **Quit** verlässt den Client. Mit `CELESTIA_LOCAL_UI_CLIENT=1 ./Binaries/CelestiaNova` startet ein reiner Netzwerkclient. Dieser akzeptiert keine lokalen CLI-Argumente, bietet keinen Extension-Explorer an und lädt nur Clientmodule samt Abhängigkeiten. Auch nach dem Trennen bleibt er in der Netzauswahl.

**Options** bietet Mausnavigation, Startbestätigung und **Remember login**. Lediglich die ersten beiden Schalter stehen in `Configs/client-options.json`. Für die Anmeldung nutzt AegisCore den geschützten KeyForge-Speicher. Beim Wiederherstellen müssen Netzwerk-ID und Ursprung weiterhin zum vertrauenswürdigen Katalog passen. Eine gespeicherte Sitzung behält ihr Ablaufdatum und braucht eine neue Rollenprüfung. Ist der geschützte Speicher nicht verfügbar, bleibt die Sitzung im Arbeitsspeicher. Das Anmeldekennwort wird nicht gespeichert.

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

## Lokale Entwicklungsumgebung

Das Starten benötigt Docker Compose, die vorbereiteten Rollenpakete, die passenden Auth-API- und AuthenticationProviders-Checkouts neben dem Arbeitsverzeichnis und für die gewählten Zusatzdienste deren Releases und Publikationsdaten. Die [Installationsanleitung](../Extensions/Orchestrators/CoreOrchestrator/Content/InfrastructureBoot/README.md) beschreibt die Voraussetzungen. Die Entwicklungsumgebung verwendet lokale Testberechtigungen.

Für den lokalen Plan sind unter `$INFRA_CELESTIA_WORKSPACE/.runtime/dev-client-tls/` zwei Dateien erforderlich. `localhost-chain.pem` enthält zuerst das derzeit gültige Serverzertifikat mit DNS-SAN `localhost`, danach die Ausstellerkette. `localhost-key.pem` enthält den passenden privaten Schlüssel mit Dateimodus `0600`. Der Client muss dem Aussteller vertrauen. Die Vorprüfung lehnt falsche Hostnamen, fremde Schlüssel und zu weit geöffnete Schlüsseldateien vor dem Docker-Start ab. Die [Compose-Erweiterung](../Extensions/Orchestrators/CoreOrchestrator/Content/InfrastructureBoot/deploy/dev-client.compose.yaml) bindet das Gateway für den Client an `127.0.0.1:8443`. Der [TLS-Listener](../Extensions/Orchestrators/CoreOrchestrator/Content/InfrastructureBoot/deploy/network/dev-client.yml) erwartet TLS 1.3 und SNI `localhost`.

```bash
./Binaries/CelestiaNova --run-once --load-extension coreorchestrator \
  --apply-infrastructure-plan "$plan" --infrastructure-catalog-base local
node Extensions/Orchestrators/CoreOrchestrator/Content/InfrastructureBoot/scripts/start-network-portal.mjs \
  "$INFRA_CELESTIA_WORKSPACE"
```

Der zweite Befehl startet das bereits gebaute Portal aus dem benachbarten Projekt `EpicNovaWebFoundation/apps/network-portal`. Es muss die Freigabeseite `/network/device/` anbieten. In einem zweiten Terminal ist ausschließlich für diese lokale Browserfreigabe die Loopback-Adresse erlaubt.

```bash
CELESTIA_NOVA_ID_PORTAL_ORIGIN=http://127.0.0.1:4321 \
  CELESTIA_LOCAL_UI_CLIENT=1 ./Binaries/CelestiaNova
```

Standardmäßig bestätigt das Network Portal die Geräteanmeldung. Sollen auch genehmigte Novaverse-Testkonten die Anmeldung bestätigen, beim Anwenden des Plans ausdrücklich `CELESTIA_DEV_NOVAVERSE_APPROVAL=1` setzen. Das erfordert eine registrierte Client-ID in `.runtime/novaverse-nova-id-dev/client-id`. Die Browser-Adresse für den lokalen Client bleibt unverändert.

**Local development** auswählen. Die Gateway-Verbindung bleibt HTTPS. Der lokale Katalog setzt die installierten Anwendungsstandards voraus. Eigene Knotenkonfigurationen, Ferninstallation und produktive Endpunkte gehören in einen getrennt geprüften Plan.

## Nachweise und Grenzen

Die Modus- und Katalogtests prüfen Zuweisungen, Ursprungsbindung und Menüschema. Der Linux-Test nutzt ein temporäres Terminal mit den kompilierten Erweiterungen. Die Plantests prüfen die lokale Dateierzeugung, die zusammengesetzte Compose-Konfiguration und den TLS-Abbruch bei ungültigem Material.

```bash
canvas=Extensions/Core/CanvasCore
c++ -std=c++17 -Wall -Wextra -Wpedantic -fsanitize=address,undefined \
  -fno-omit-frame-pointer -no-pie -I Source/Public -I Source/ThirdParty \
  "$canvas/Tests/ClientModeTests.cpp" -o /tmp/celestia-mode-tests
/tmp/celestia-mode-tests
python3 "$canvas/Tests/ClientMenuPty.py" --planner
node --test Extensions/Orchestrators/CoreOrchestrator/Content/InfrastructureBoot/scripts/{planner,overlays}.test.mjs
```

Ein vollständiger Start aller Container mit echtem Browser-Login, den externen Provider-Projekten und einer freigegebenen Netzwerkrolle ist ein eigener Integrationstest.
