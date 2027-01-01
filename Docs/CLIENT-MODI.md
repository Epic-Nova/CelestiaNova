# Celestia Nova am Terminal

**Lokal planen, einen Host verwalten oder ein Netz öffnen.** Der Startmodus bestimmt die Aktionen von CanvasCore. Die Beispiele verwenden einen Linux-Production-Build im Celestia-Verzeichnis.

| Start | Erste Ansicht | Verfügbare Aktionen |
|---|---|---|
| `./Binaries/CelestiaNova` ohne Zuweisung und ohne aktive Verbindung | Local workspace | Connect to network, Extensions, Plan, Options und Quit |
| Eine zugewiesene Extension | Direkt das Menü der Extension | Eigenes Schema oder Modulansicht mit den lokal verfügbaren Aktionen |
| Mehrere zugewiesene Extensions | Responsibilities | Pro Aufgabe ein Menüeintrag |
| Netzwerk ausgewählt, verbundener Mesh-Client oder `CELESTIA_LOCAL_UI_CLIENT=1` | Netzauswahl bzw. Nova-ID-Anmeldung | Geschützte Ansichten erst nach bestätigter Administratorrolle |

## Desktop für die Entwicklung

Mit `bash Celestia.command --desktop` öffnet sich die Menüleisten-App für macOS ab Version 13. Ein eingeschriebener Client braucht ein eigenes Entwicklungsprofil. Die [Anleitung](../Tools/DeploymentKit/workspace/README.md) beschreibt lokale Projekte, den privaten VPN-Zugang, Gastrechte und Datenbankzugriffe. Der [Freigabeweg](../Tools/DeploymentKit/PROMOTION.md) gilt pro Dienst.

## Navigation

[CanvasCore mit Ratatui](FTXUI-RATATUI.md) setzt Rust ab 1.88 und Cargo zum Bauen voraus. Für die neue Schnittstelle Host und Extensions gemeinsam neu bauen. Anleitungen für [macOS](../Extensions/Orchestrators/CoreOrchestrator/Content/InfrastructureBoot/MAC-SETUP.md) und [Linux](../README.md#linux-production-package-vmstaging).

![Lokaler Celestia-Client mit dem violetten Epic-Nova-Orbit und fünf Aktionen](Abbildungen/celestia-menu.png)

Unter 40 Spalten oder 16 Zeilen zeigt CanvasCore einen Größenhinweis und sperrt verdeckte Aktionen. Esc bleibt verfügbar.

Im [Hauptmenü](Abbildungen/celestia-menu.png) folgt die Animation der Auswahl. Der Pfeil › markiert die Auswahl auch ohne Farbdarstellung. Apple Terminal startet mit 256 Farben. Außerhalb von Textfeldern wechselt `C` zwischen RGB, 256 und 16 Farben. `M` pausiert die Animation oder setzt sie fort.

| Ansicht | Tastatur |
|---|---|
| Local workspace | 1–5 wählen einen Eintrag, Enter öffnet ihn. Esc beendet den lokalen Client. |
| Listen | ↑ und ↓, Tab und Shift+Tab wechseln den Eintrag. Home, End und die Bildtasten springen durch lange Listen. Die Maus zeigt die Vorschau, ein Klick öffnet den Eintrag. |
| Plan | Die Karte zeigt die Vorlage oder den gewählten Entwurf. F2 öffnet die Planung. Tab und Shift+Tab führen durch Felder und Schaltflächen. Im Diensteditor verwirft Esc die Änderungen am Entwurf. |
| Mesh | Nach der Anmeldung öffnet **Dashboard** oder F6 die Netzkarte. F2 wechselt zur Steuerung. F6 ruft dort **Auth & CDN** auf. |
| Formulare | Mit Tab zum nächsten Feld wechseln. In einer Auswahlliste ändern die Pfeiltasten oder ein Klick auf ‹ und › den Wert. Strg+↑ und Strg+↓ blättern durch längere Hinweise. |
| Kommandozeile | `--celest` öffnet die Konsole. Tab übernimmt einen Vorschlag. `--celest progress` zeigt den Fortschritt ohne Erweiterungsstart. Esc schließt beide Ansichten. |

## Karte und Liste

![Plan mit 22 Einträgen in vier Ringen und ausgewählter Auth-API](Abbildungen/plan-topologie.png)

**Plan** öffnet die lokale Karte. Ist kein Plan ausgewählt, erscheint das Ubuntu-Beispiel mit dem Hinweis **Preview only**. Die Ringe gruppieren Daten und Schlüssel, Steuerung, Dienste und öffentliche Endpunkte. Kurze Lichtimpulse zeigen die Beziehungen des ausgewählten Eintrags. Die Linien stammen aus der Datei. Die Zustände beziehen sich auf die Konfiguration. Die Karte misst weder den tatsächlichen Datenverkehr noch die Erreichbarkeit.

**Zum Ausprobieren** im Hauptmenü `3` und Eingabe drücken. Mit `/auth-api` und Eingabe suchen. Die Leertaste zeigt nur die Auth-API und ihre zehn direkten Verbindungen. Eingabe öffnet die Details. Unter **Requires** steht beispielsweise MariaDB. **Used by** zeigt unter anderem das Gateway. Mit → der ausgewählten Verbindung folgen und mit ← zurückgehen.

![Vollbild mit Abhängigkeiten und Nutzern der Auth-API](Abbildungen/plan-details.png)

| Taste oder Maus | In der Karte und Liste |
|---|---|
| ↑ ↓, Mausrad, Home, End, Bildtasten | Eintrag auswählen oder durch lange Listen blättern |
| ← →, Klick auf eine Ebene | Zum vorherigen oder nächsten belegten Ring springen |
| Tab | Zwischen Karte und Tabelle wechseln. Schmale Fenster zeigen die Tabelle. |
| Leertaste | Den ausgewählten Eintrag mit seinen direkten Verbindungen isolieren oder den Filter entfernen |
| `/` und Eingabe | Nach Name, Kennung, Typ, Host, Ebene oder Status filtern |
| `!` | Unvollständige oder gestörte Einträge anzeigen |
| Maus über einem Eintrag, dann Klick | Auswahl hervorheben und Details öffnen |
| Eingabe | Details öffnen. Eine weitere Eingabe löst die ausdrücklich angezeigte Aktion aus. |
| F1 oder `?` | Vollbildhilfe öffnen, mit ↑ und ↓ blättern |
| R | Quelle erneut lesen und Auswahl nach Kennung erhalten, wenn möglich |
| F2 | **Actions** öffnet das Planformular, **Tools** die Netzwerksteuerung. |
| Esc | Dialog schließen, Filter aufheben oder Ansicht verlassen |

**Entwurf bearbeiten** · In der Beispielansicht übernimmt **Import example** den Plan als private Kopie. Aus dem Entwurf öffnet **Edit service** den passenden Eintrag. Esc im Diensteditor verwirft die Änderungen seit dem Öffnen. Speichern aktualisiert die Karte. Nur Dienste mit einem bearbeitbaren Quellblock bieten diese Aktion an. Die Einrichtung des Servers beginnt separat unter **F2 → Set up server**.

### Verbundene Infrastruktur

![Mesh mit vier Netzebenen und einem freigegebenen Server im isolierten Testnetz](Abbildungen/mesh-topologie.png)

Über **Connect to network → Anmeldung → Dashboard** öffnet sich die Karte des freigegebenen Bestands. Hier bedeuten die vier Ringe **Internal**, **First party**, **Second party** und **Third party**. Die Aufnahme stammt aus dem lokalen Test mit einem simulierten Gateway und Beispieldaten.

- Ein Netzwerk öffnet seine Ressourcen, ein Server die zugeordneten Dienste. Server werden anhand von Netzwerk, Standort und Host unterschieden. Ohne gemeldete Hostzuordnung hängt eine Ressource direkt am Netzwerk.
- [Die Tabelle](Abbildungen/mesh-serverliste.png) enthält Typ, Host und Zustand. `unknown` bedeutet, dass für den betreffenden Knoten keine eigene Beobachtung vorliegt. Der Zustand eines einzelnen Dienstes wird nicht auf den ganzen Server übertragen.
- **Open controls** führt zur freigegebenen Aktion. Änderungen durchlaufen weiterhin Vorschau und Bestätigung. Die Suche arbeitet ausschließlich auf der berechtigten Antwort. Ein erneuter Abruf mit R holt den aktuellen Stand. F6 öffnet aus der Karte oder der Ressourcenliste **Auth & CDN**. Ein weiteres F6 lädt die Infrastruktur erneut. Esc verlässt die Netzkarte zunächst zur Ressourcenliste.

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

[**Extensions**](Abbildungen/ext.png) erscheint nur im lokalen Arbeitsbereich. Mit der Maus oder den Pfeiltasten zeigt die Liste Beschreibung, Version und Ladestatus an. Eingabe öffnet das Menü. Ein noch inaktives Modul erfordert standardmäßig eine Bestätigung. Bei einem eigenen Menü öffnet CanvasCore dessen Schema. Sonst baut der Client die Ansicht aus den gemeldeten Funktionen auf. AegisCore und MeshCore führen zur Anmeldung. CanvasCore öffnet die Optionen.

Der [Menütest](../Extensions/Core/CanvasCore/Tests/ExtensionExplorerTests.cpp) erfasst 55 Erweiterungen im Quellbaum. 18 deklarieren ein Menü. Für 37 prüft er die dynamische Ansicht mit einem Testmodul. Das Mac-Paket installiert zwölf Erweiterungen. Der Funktionsumfang hängt von den installierten Modulen, dem Betriebssystem und den Berechtigungen ab.

- **Connections** zeigt Abhängigkeiten in beide Richtungen. **Configuration inputs** beschreibt Felder und Schutzstatus ohne gespeicherte Werte. **CLI reference** zeigt nur Hilfe.
- [Lokale Editoren](../Extensions/Core/CanvasCore/Tests/ExtensionExplorer.md) gibt es je nach Provider für CoreDNS, Stalwart, Fleet Registry und Pakete. In den Sammlungen zeigt die obere Zeile den Pfad. Eingabe öffnet einen Eintrag, Esc geht zurück, `s` prüft den Entwurf und `q` leitet das Verwerfen ein. Ein eigener Vollbilddialog verlangt die Bestätigung.
- **Install Docker** ruft nach separater Bestätigung den lokalen Helfer auf. Die lokale Erweiterungsliste ist während einer Netzwerksitzung gesperrt.

[Diagramm der Menüwahl und Netzwerksteuerung](Abbildungen/client-steuerung.png) · [Berechtigungen und Aktionen einrichten](../Extensions/Orchestrators/CoreOrchestrator/Content/InfrastructureBoot/deploy/celestia/MESH-CONTROL.md)

## Mit einem Netzwerk verbinden

1. **Connect to network** öffnen. Voreingestellt sind **Epic Nova** über `https://gateway.api.epicnova.net` und **Local development** über `https://localhost:8443`. Weitere vertrauenswürdige Second-Party-Netze lassen sich über [Configs/networks.example.json](../Configs/networks.example.json) als `Configs/networks.json` hinterlegen. Die Adresse muss einen HTTPS-Ursprung ohne Pfad angeben. Der lokale Eintrag erlaubt nur `localhost` oder `127.0.0.1` mit passendem TLS-Zertifikat.
2. Das Netz auswählen und die Geräteanmeldung im Browser abschließen. Erst die serverseitige Bestätigung der Rolle **Network Administrator** schaltet die Mesh-Liste und **Dashboard** frei. AegisCore prüft die Rolle regelmäßig neu. Abgelaufene oder abgelehnte Freigaben sperren die Ansicht. Die Dienste prüfen weiterhin die Rechte für jeden geschützten Aufruf.
3. **Disconnect** beendet die Sitzung und löscht die gespeicherte Anmeldung. **Quit** verlässt den Client. Mit `CELESTIA_LOCAL_UI_CLIENT=1 ./Binaries/CelestiaNova` startet ein reiner Netzwerkclient. Dieser akzeptiert keine lokalen CLI-Argumente, bietet keinen Extension-Explorer an und lädt nur Clientmodule samt Abhängigkeiten. Auch nach dem Trennen bleibt er in der Netzauswahl.

**Options → Language** wechselt mit Enter zwischen Englisch (Standard) und Deutsch. Zurück geht es über **Optionen → Sprache**. Die Auswahl gilt für das Hauptmenü, die wichtigsten Planaktionen und den Serverassistenten einschließlich FIDO2. Einzelne Erweiterungen und externe Werkzeuge liefern eigene Texte. Der Client speichert die Sprache (`en` oder `de`), Mausnavigation und Startbestätigung in `Configs/client-options.json`. **Remember login** bleibt davon getrennt. Für die Anmeldung nutzt AegisCore den geschützten KeyForge-Speicher. Beim Wiederherstellen müssen Netzwerk-ID und Ursprung weiterhin zum vertrauenswürdigen Katalog passen. Eine gespeicherte Sitzung behält ihr Ablaufdatum und braucht eine neue Rollenprüfung. Ist der geschützte Speicher nicht verfügbar, bleibt die Sitzung im Arbeitsspeicher. Das Anmeldekennwort wird nicht gespeichert.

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

[CoreOrchestrator](../Extensions/Orchestrators/CoreOrchestrator/Content/InfrastructureBoot/README.md) und Node.js ab Version 22 werden benötigt. **Plan → F2** öffnet einen Editor für Arbeitsverzeichnis, Zieldatei, Katalog und Auswahl. Beide Pfade müssen absolut sein. Das Arbeitsverzeichnis muss bereits existieren. `INFRA_CELESTIA_WORKSPACE` setzt den Vorgabewert. Unter **Trusted catalog** ist `local` voreingestellt. Dieser Katalog ist im Paket enthalten. Der erste Plan funktioniert damit ohne laufendes Gateway.

- **Create new plan** speichert eine neue `.infraboot`-Datei. Vorhandene Dateien bleiben unverändert. Ohne Auswahl enthält der lokale Plan KeyForge, MariaDB, Redis, RabbitMQ, Auth-API, Gateway, Celestia und Registry.
- **Offerings** akzeptiert IDs wie `cdn,storage-api`. Die Auswahl `storage-api` zieht das CDN als Abhängigkeit nach. Für weitere Angebote ist ein vertrauenswürdiger API-Katalog nötig. Die Schreibweise `gateway@host.example@native` plant einen externen Rechner. Der lokale Compose-Auftrag akzeptiert ausschließlich lokale Container.
- Für bearbeitete Ubuntu-Pläne zeigen **Validate plan** und **Set up server** die betroffene Quelle und eine Korrektur an. [Git, Domains und abhängige Dienste prüfen](../Extensions/Orchestrators/CoreOrchestrator/Content/InfrastructureBoot/MAC-SETUP.md#wenn-validate-plan-oder-set-up-server-abbricht).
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

Im Quellordner [`bash Celestia.command`](../Celestia.command) ausführen. Im unverbundenen Client **Plan → F2 → Import .infraboot** öffnen. Der Import setzt den Katalog `owner` und erzeugt eine private Arbeitskopie. **Edit services** bearbeitet Git-Quellen, Revision, Build-Kontext, Dockerfile, Port, Domain und den lokalen Pfad zur Umgebungsdatei. Fehlende Werte sind als Entwurf zulässig. **Prepare files** legt die lokalen Vorlagen an. **Set up server** startet die Einrichtung mit YubiKey, WireGuard und geschütztem SSH aus demselben Menü.

[Anleitung](../Extensions/Orchestrators/CoreOrchestrator/Content/InfrastructureBoot/MAC-SETUP.md) · [Native Menübedienung](../Extensions/Core/CanvasCore/Tests/ServicePlan.md) · [Plan](../Extensions/Orchestrators/CoreOrchestrator/Content/InfrastructureBoot/examples/ubuntu22-owner.infraboot)

**F3 Pin Git** im [Planformular](Abbildungen/controls.png) löst offene Git-Revisionen im gespeicherten Entwurf auf. Im [Portfolio-Beispiel](../Extensions/Orchestrators/CoreOrchestrator/Content/InfrastructureBoot/MAC-SETUP.md#portfolio-aus-einem-monorepo) werden `Backend` und `Frontend` aus demselben Commit separat gebaut. Nach der Prüfung in **Edit services** die beiden Domains ergänzen.

**[Edit services](Abbildungen/services.png)** gruppiert die Eingaben nach Git, Build, Laufzeit und Netzwerk. Auf großen Terminals zeigt der rechte Bereich zusätzlich die Belegung jeder Gruppe. Der Zähler sagt, welche Felder ausgefüllt sind. Die inhaltliche Prüfung erfolgt über **Validate plan**.

**[Set up server](Abbildungen/yubikey.png)** führt durch Plan, YubiKey, Hostschlüssel, Servervorbereitung, VPN, SSH und Installation. Im [Mac-Leitfaden](../Extensions/Orchestrators/CoreOrchestrator/Content/InfrastructureBoot/MAC-SETUP.md#welche-pin-brauche-ich) stehen die PIN-Typen und Schritte bei einem fehlgeschlagenen Import.

[Optionaler separater Tk-Editor mit Testprojekten](Abbildungen/mac-editor.png)

```mermaid
flowchart TD
    B["bash Celestia.command"] --> M["Celestia Nova · Plan"]
    M --> K["Karte · Vorlage oder eigener Entwurf"]
    K -->|F2| I["Import .infraboot · private Kopie"]
    K -->|Import example| I
    K -->|Edit service im Entwurf| E1
    I --> E1["Edit services · Git und Domains"]
    E1 -->|Offene Revisionen| G1["F3 Pin Git · Commit prüfen und bestätigen"]
    G1 --> V["Prepare files · private Einstellungen ergänzen"]
    E1 -->|Bereits festgelegt| V
    V --> S["Set up server · Plan prüfen"]
    S -->|Unvollständig| E1
    S -->|Freigabe| Y["YubiKey · FIDO2-PIN und Berührung"]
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
