# Paketserver, Rollen und Updatefristen

[Übersicht](README.md) · [Betriebsanleitung](../../Tools/DeploymentKit/fleet/README.md) · [Testnachweise](../Done.md) · [Dashboard-Aufgaben](../DASHBOARD-BACKLOG.md#pakete-und-serverrollen)

Das Ubuntu-24.04-Image startet mit einem leeren Daemon und dem C++-Bootstrap von ContentForge. Es enthält keine Rolle, Produktivschlüssel oder Broker-Passwörter. Die Base lädt die zugewiesene Rolle selbst. Jede Rolle enthält die gewählten C++-Extensions, ihre Abhängigkeiten, Bibliotheken, Schemas, Templates und den ausgewählten Content. Der erfolgreiche Start der Rolle bestätigt den Celestia-Dienst. Die Einrichtung einer konkreten Laravel-Anwendung, der DNS-Listener oder eines öffentlichen Mailservers gehört anschließend zum jeweiligen Orchestrator.

[Diagramm in voller Größe](Diagramme/Paketfluss.svg) · [Bearbeitbare Seite 06 in draw.io](Diagramme/Celestia-Netzwerk.drawio)

![Ablauf von der Anmeldung über die Rolleninstallation bis zur Stilllegung](Diagramme/Paketfluss.svg)

## Getrennte Dienste

[Gesamtplan für Serververwaltung und Updates](15-Serververwaltung.md) · [Versionswechsel als PNG](Diagramme/10-versionswechsel.png)

Der [Paketdienst](../../Extensions/Services/Infrastructure/NovaPackageService/README.md) prüft und liefert signierte Archive. Die [private Fleet Registry am Gateway](../../Extensions/Services/Infrastructure/NovaFleetRegistryService/README.md) verwaltet Hostzuweisungen, Freigaben und Fristen in einer eigenen SQLite-Datenbank. Beide Celestia-Dienste nutzen native Module, Python-Worker, mTLS, CLI und CanvasCore. Der [Migrationshelfer](../../Tools/DeploymentKit/split_registry.py) trennt einen gestoppten Altbestand, ohne die Quelle zu überschreiben. Bis zur bewussten Umstellung bleibt der kombinierte Betriebsmodus verfügbar. Das Deployment Kit enthält die kompatiblen Werkzeuge und Host-Clients.

Die [vier optionalen Compose-Dienste und ihre Betriebsgrenzen](../../Extensions/Orchestrators/CoreOrchestrator/Content/InfrastructureBoot/deploy/REGISTRY-DEPLOYMENT.md) beschreiben den eigenständigen Start der Server Registry mit PostgreSQL-Wahl, der privaten Fleet Registry, des Paketdiensts und des Rust-Eingangs. Die bisherigen Standardprofile bleiben verfügbar.

## Vom Boot bis zum Dienst

1. **Starten.** Der [Host](../../Tools/DeploymentKit/fleet/start-base.sh) startet das gepinnte Image. Die Umgebung stellt der Base die eigene mTLS-Identität, den öffentlichen Release-Keyring, die CA, das erneuerbare Workload-JWT und feste Adressen bereit. Der Container erhält keinen Docker-Socket.
2. **Anmelden.** Die Base meldet sich per mTLS mit der Host-ID und einer neuen Startkennung beim verwaltenden Host an. Die Anmeldung wird alle 30 Sekunden erneuert und läuft nach 90 Sekunden ab. Eine alte Startkennung kann nach einem Neustart keine neuen Aufträge ausführen.
3. **Zugang beschaffen.** [KeyForge](../KEYFORGE.md) liefert über `/v1/kvs/read` die Zugangsdaten für die eigene AMQPS-Queue. Beim Verbindungsaufbau und nach fünf Minuten werden sie neu angefordert. Das KVS-Profil begrenzt den Zugriff. Auf RabbitMQ muss zusätzlich die Queue-ACL gesetzt sein. Das jeweilige Lesekonto darf nur `celestia.fleet.host.<host>` lesen.
4. **Rolle bestimmen.** Der [Rollenplan](../../Tools/DeploymentKit/fleet/policy.example.json) begrenzt Zuweisungen und Paketabruf. Der Publisher bündelt die fälligen Paketversionen. Alle eingeschriebenen Hosts bekommen dieselbe Liste. Der Host oder die einzeln abonnierende Base filtert lokal anhand von Rolle, Paket, Kanal und gemeldeter Version.
5. **Auftrag weitergeben.** Ein Relay bündelt lokale Treffer ohne erneute Wartezeit. Die [Auftragsverarbeitung](../../Tools/DeploymentKit/fleet_node.py) liest die lokale Lease oder nutzt die konfigurierte Auth-Wahl. Nur der gewählte Primary beauftragt den zuständigen Host. Der Host prüft die Wahlperiode und übergibt den Auftrag per mTLS an die registrierte Base. Auch die Base prüft Wahl, Ziel und Freigabe. Bei nativen Diensten übernimmt der Host-Daemon diese letzte Prüfung selbst.
6. **Inhalte abrufen.** Die Base löst die freigegebene Version beim Paketserver auf. Signatur, exakte Version, Plattform, Clientversion, Paketgröße, SHA-256, eingebettetes Manifest, Dateiliste und Extension-Abhängigkeiten werden vor der Aktivierung geprüft. [ContentForge](../../Tools/DeploymentKit/fleet/ContentForgeBootstrap.cpp) übernimmt den authentifiziert geladenen Datenstrom in den schreibgeschützten Paketcache. Die Base speichert Rollen und Laufzeitdaten getrennt.
7. **Übernehmen.** Ein neuer Celestia-Prozess startet in einem eigenen Verzeichnis. Ein aktueller Heartbeat und alle erwarteten geladenen Extensions sind Pflicht. Ein optionaler örtlicher Hook prüft den eigentlichen Dienst, schaltet den Verkehr um und bestätigt das Auslaufen offener Verbindungen. Erst nach erfolgreichem Start speichert der Host die neue Instanz. [Die Rückmeldung](../../Tools/DeploymentKit/fleet_host.py) geht bei gesetztem `fleet_registry` an die Fleet Registry und im kombinierten Betrieb an den bisherigen Paketserver.

## Wo liegen die Pakete?

Die Auth-API erlaubt `mounted`, `cdn` und `s3` als Speicheranbieter. Die Auswahl ist installationsabhängig. Der TLS-Release-Server im Deployment Kit speichert seine Dateien lokal. Die Fleet-Richtlinie legt die Quelle der Nutzdaten pro Rolle fest. Signierte Metadaten bleiben beim Paketserver. Eine Veröffentlichung ins CDN oder zu GitHub muss gesondert erfolgen.

| `DownloadType` | Zugriff |
| --- | --- |
| `PackageServer` | Standard. Der Server prüft den Paketleser sowie Host, Rolle und freigegebene Version bei Metadaten und ZIP. |
| `CDN` | Geschützte NovaCDN-Application-Referenz. Die Base ruft die Auflösung und den Download mit eigenen Zugangsdaten ab und prüft Version, Umgebung, Deployment und Digest. |
| `GitHub` | Konfiguriertes Repository und exakte GitHub-Release-Asset-ID. Das Token bleibt auf dem API-Ursprung. Eine signierte Weiterleitung ist nur zum zugelassenen Asset-Host erlaubt. |

[Geschützte Ressourcen](../../Tools/DeploymentKit/fleet_download.py) verwenden auch außerhalb eines Rollenwechsels ein festes Ziel und einen erwarteten Hash. Zugriffsdaten verbleiben außerhalb der Nachricht. Ein abweichendes `DownloadType` in einem Hinweis überschreibt die Freigabe nicht.

## Warteschlangen und Clients

**Im Labor umgesetzt** · [Gemeinsamer Broadcast](15-Serververwaltung.md#3-vom-zeitfenster-zum-broadcast) · [Beispiel für Server A](Diagramme/11-update-server-a.png) · [WireGuard und gegenseitiges TLS einrichten](../../Tools/DeploymentKit/fleet/UPDATE-KANAL.md)

| Auftrag | Weg |
| --- | --- |
| Update | Paketserver → UTC-Fenster → Fanout-Exchange → eigene Queue pro Abonnent → lokaler Filter → Relay → `Updates` → Immediate → Primary. |
| Fristablauf | Fleet Registry → `Updates` → verfügbares Relay → Immediate → Primary → verwaltender Host → alte Dienstinstanz. |
| Allgemeiner Netzwerkauftrag | Authentifizierter Peer → `/network` → Relay → passende Zeitqueue → Primary. Zugelassen sind typisierte Aktionen. |
| Windows oder macOS | [Batch-CLI](../../Tools/DeploymentKit/celest_batch.py) ermittelt den Primary über die konfigurierte Wahl und sendet die geordnete Liste direkt dorthin. Ein Wechsel der Wahlperiode sperrt den alten Primary. |

Die sechs dauerhaften Zeitqueues sind `immediate`, `1m`, `5m`, `10m`, `30m` und `1h`. Die Zeitfenster schließen an festen UTC-Grenzen. Ein Auftrag um 12:04:50 in `5m` ist ab 12:05:00 fällig. Die Relays liefern Gruppen von bis zu 128 Jobs, fassen identische Aufträge pro Gruppe zusammen und bestätigen nach Antwort. Ausgefallene Verbindungen erlauben erneute Zustellung. Einzelfehler gehen in `celestia.fleet.rejected`. Der Publisher verwendet dieselben Fenster vor dem Versand der gemeinsamen Liste. Seine SQLite-Bestätigungen überstehen Neustarts. Für Feature- und Major-Versionen ist `update_window` je Rolle konfigurierbar, standardmäßig eine Stunde. Die Erstveröffentlichung und Patches gehen sofort hinaus.

`celest batch` unterstützt `new`, `add`, `show` und `run`. Eine Clientliste kann `assign`, `reconcile` und `status` verketten. Sie endet beim ersten Fehler. Eine Zuweisung ist nur für zugelassene direkte Clients möglich. Der interne Stoppauftrag heißt `retire` und adressiert immer die historische Instanz.

## Zeitregeln

| Änderung | Start der Frist | Verhalten |
| --- | --- | --- |
| Patch innerhalb gleicher Major- und Minor-Version | Erste Freigabe dieser Version für Host und Rolle | Sofort beginnen, maximal 300 Sekunden bis zur Übernahme. Bei früherer Bereitschaft kann die alte Instanz sofort auslaufen. |
| Feature oder Major-Wechsel | Erfolgreiche Aktivierung des neuen Dienstes | `feature_seconds` je Rollenpaket, 301 bis 31.536.000 Sekunden. Die Beispiele verwenden eine bis vier Stunden. |
| Fehlerhafte oder fehlende Ablösung | Keine gesunde Ersatzinstanz | Die letzte laufende Instanz bleibt erhalten. Der Publisher meldet einen überfälligen Patch. Späte Aktivierungen tragen ein `late`-Kennzeichen. |

Die Fristen sind absolute Zeitpunkte in der Host-Akte und der SQLite-Datenbank der Fleet Registry. Der Publisher prüft alle zwei Sekunden. Brokerlaufzeit, Drain und Ausfälle können die tatsächliche Beendigung verzögern. Das 300-Sekunden-Ziel löst keinen blinden Zwangsstopp aus. Vor dem Stopp prüft der Daemon die aktuelle Freigabe, die Wahl und die Gesundheit des Ersatzes erneut. Im Basiscontainer wird der alte Kindprozess beendet, im Docker-Einzelbetrieb der Container anhand seiner ID und im nativen Betrieb die zugehörige systemd-Instanz mit passender Invocation-ID. Andere Rollen und der Host bleiben erhalten.

## Lastverteilung beim Versionswechsel

Der Celestia-Primary übernimmt pro Host und Rolle die freigegebene Zielversion, Updateart und Frist aus der Fleet Registry. Er ergänzt die vom Host gemeldeten Instanz-IDs, Versionen, Startphase und Bereitschaft und verteilt diesen Stand über MeshCore mit der [Server Registry](03-Netzwerk.md#server-registry-in-celestia-nova). Bei Feature-Updates steht die absolute Frist erst nach erfolgreicher Aktivierung fest. Die Zeitqueues steuern die Auftragsbündelung und sind unabhängig von der Laufzeit alter Versionen.

Die [Host-Ereignisse](../../Tools/DeploymentKit/fleet_traffic.py) verbinden den Versionswechsel mit der Server Registry. Der [Gateway-Pool](../../Extensions/Services/Infrastructure/NovaLoadBalancerService/README.md) lässt aufwärmende Slots gesperrt. Erst nach bestandener Bereitschaftsprüfung darf die passende neue Instanz Anfragen übernehmen. Danach schrittweise Last verlagern und bestehende Verbindungen der alten Instanz auslaufen lassen. Die alte Dienstinstanz kann vor Fristablauf bei Ausfall der neuen wieder Last erhalten. Nach Ablauf bleibt bei fehlendem Ersatz der Prozess bestehen, die Route wird gesperrt. Die obigen Fristen gelten je Rolle. Der Ablaufauftrag betrifft ausschließlich die alte Version, der Server bleibt registriert.

## Laborpakete

[Cloud-Downloads](UEBERSICHT.md#downloads) · [Signieren und installieren](../../Tools/DeploymentKit/fleet/README.md)

Das ältere Laborarchiv 1.0.1 enthält den DNS-Stand vor der PostgreSQL-Umstellung. Für das aktuelle Staging die Rollen neu bauen. Das Archiv enthält das leere Ubuntu-Image und die Rollen für Laravel, CoreDNS und Stalwart als unsignierte Release-Paare, die Fleet-Werkzeuge und die Beispiele. Eine Prüfsumme schützt vor Übertragungsfehlern. Erst die vorgesehene OpenPGP-Signatur ermöglicht die Freigabe.

## Abgrenzung und offene Abnahme

- Der [Testbericht](../Done.md) trennt echte Broker-, Docker- und C++-Tests von simulierten Identitätsdiensten und der ausstehenden Bare-Metal-Abnahme.
- Die Fleet-Zuweisungen liegen aktuell in der lokalen Richtlinie und SQLite. Die ältere [Auth-Registry](https://github.com/Epic-Nova/Auth-API/blob/1e66a51c818be7313f857e92f5ffdcc7225bcd70/app/Services/PackageRegistryState.php) mit `grace` und `retireAt` sowie der bestehende [Replica-Worker](../../Tools/DeploymentKit/replica_runtime.py) bleiben getrennt. Dieselbe Instanz nur einem steuernden System zuweisen.
- Weiter offen sind die gemeinsame Auth-API-Verwaltung, ein echter Schlüssel- und Tokenwechsel, der neue Standort mit VPN, ein realer Traffic-Hook für exklusive Ports, eine native Failover-Probe und das Dashboard. Details im [Projektstand](07-Aktueller-Stand.md).
