# Paketserver, Rollen und Updatefristen

[Übersicht](README.md) · [Betriebsanleitung](../../Tools/DeploymentKit/fleet/README.md) · [Testnachweise](../Done.md) · [Dashboard-Aufgaben](../DASHBOARD-BACKLOG.md#pakete-und-serverrollen)

Das Ubuntu-24.04-Image startet mit einem leeren Daemon und dem C++-Bootstrap von ContentForge. Es enthält keine Rolle, Produktivschlüssel oder Broker-Passwörter. Die Base lädt die zugewiesene Rolle selbst. Jede Rolle enthält die gewählten C++-Extensions, ihre Abhängigkeiten, Bibliotheken, Schemas, Templates und den ausgewählten Content. Der erfolgreiche Start der Rolle bestätigt den Celestia-Dienst. Die Einrichtung einer konkreten Laravel-Anwendung, der DNS-Listener oder eines öffentlichen Mailservers gehört anschließend zum jeweiligen Orchestrator.

[Diagramm in voller Größe](Diagramme/Paketfluss.svg) · [Bearbeitbare Seite 06 in draw.io](Diagramme/Celestia-Netzwerk.drawio)

![Ablauf von der Anmeldung über die Rolleninstallation bis zur Stilllegung](Diagramme/Paketfluss.svg)

## Vom Boot bis zum Dienst

1. **Starten.** Der [Host](../../Tools/DeploymentKit/fleet/start-base.sh) startet das gepinnte Image. Die Umgebung stellt der Base die eigene mTLS-Identität, den öffentlichen Release-Keyring, die CA, das erneuerbare Workload-JWT und feste Adressen bereit. Der Container erhält keinen Docker-Socket.
2. **Anmelden.** Die Base meldet sich per mTLS mit der Host-ID und einer neuen Startkennung beim verwaltenden Host an. Die Anmeldung wird alle 30 Sekunden erneuert und läuft nach 90 Sekunden ab. Eine alte Startkennung kann nach einem Neustart keine neuen Aufträge ausführen.
3. **Zugang beschaffen.** [KeyForge](../KEYFORGE.md) liefert über `/v1/kvs/read` die Zugangsdaten für die eigene AMQPS-Queue. Beim Verbindungsaufbau und nach fünf Minuten werden sie neu angefordert. Das KVS-Profil begrenzt den Zugriff. Auf RabbitMQ muss zusätzlich die Queue-ACL gesetzt sein. Das Konto der Base darf nur `celestia.fleet.host.<host>` lesen.
4. **Rolle bestimmen.** Der Paketserver hält im [Rollenplan](../../Tools/DeploymentKit/fleet/policy.example.json) die zulässigen Rollen je Host fest. `initial` ist die automatische Erstzuweisung. Eine berechtigte Person kann über den Primary weitere erlaubte Rollen zuweisen. Der Publisher gleicht den freigegebenen Kanal mit den Zuweisungen ab. Bei einer langen Liste erhält `mirai` nur die vorgesehenen Rollen. Rollen verwenden vollständige Pakete mit ihrer Abhängigkeitsmenge.
5. **Auftrag weitergeben.** Ein Relay bündelt die Hinweise. Die [Auftragsverarbeitung](../../Tools/DeploymentKit/fleet_node.py) fragt die Wahl bei der Auth-API ab. Nur der gewählte Primary beauftragt den zuständigen Host. Der Host prüft die Wahlperiode und übergibt den Auftrag per mTLS an die registrierte Base. Auch die Base prüft Wahl, Ziel und Freigabe. Bei nativen Diensten übernimmt der Host-Daemon diese letzte Prüfung selbst.
6. **Inhalte abrufen.** Die Base löst die freigegebene Version beim Paketserver auf. Signatur, exakte Version, Plattform, Clientversion, Paketgröße, SHA-256, eingebettetes Manifest, Dateiliste und Extension-Abhängigkeiten werden vor der Aktivierung geprüft. [ContentForge](../../Tools/DeploymentKit/fleet/ContentForgeBootstrap.cpp) übernimmt den authentifiziert geladenen Datenstrom in den schreibgeschützten Paketcache. Die Base speichert Rollen und Laufzeitdaten getrennt.
7. **Übernehmen.** Ein neuer Celestia-Prozess startet in einem eigenen Verzeichnis. Ein aktueller Heartbeat und alle erwarteten geladenen Extensions sind Pflicht. Ein optionaler örtlicher Hook prüft den eigentlichen Dienst, schaltet den Verkehr um und bestätigt das Auslaufen offener Verbindungen. Erst nach erfolgreichem Start wird die neue Instanz gespeichert und dem Paketserver gemeldet.

## Wo liegen die Pakete?

Die Auth-API erlaubt `mounted`, `cdn` und `s3` als Speicheranbieter. Die Auswahl ist installationsabhängig. Der TLS-Release-Server im Deployment Kit speichert seine Dateien lokal. Die Fleet-Richtlinie legt die Quelle der Nutzdaten pro Rolle fest. Signierte Metadaten bleiben beim Paketserver. Eine Veröffentlichung ins CDN oder zu GitHub muss gesondert erfolgen.

| `DownloadType` | Zugriff |
| --- | --- |
| `PackageServer` | Standard. Der Server prüft den Paketleser sowie Host, Rolle und freigegebene Version bei Metadaten und ZIP. |
| `CDN` | Geschützte NovaCDN-Application-Referenz. Die Base ruft die Auflösung und den Download mit eigenen Zugangsdaten ab und prüft Version, Umgebung, Deployment und Digest. |
| `GitHub` | Konfiguriertes Repository und exakte GitHub-Release-Asset-ID. Das Token bleibt auf dem API-Ursprung. Eine signierte Weiterleitung ist nur zum zugelassenen Asset-Host erlaubt. |

[Geschützte Ressourcen](../../Tools/DeploymentKit/fleet_download.py) verwenden auch außerhalb eines Rollenwechsels ein festes Ziel und einen erwarteten Hash. Zugriffsdaten verbleiben außerhalb der Nachricht. Ein abweichendes `DownloadType` in einem Hinweis überschreibt die Freigabe nicht.

## Warteschlangen und Clients

| Auftrag | Weg |
| --- | --- |
| Update | Paketserver → eigene Host-Queue → Base → erreichbares Relay → `Updates`. Ohne Host-Abonnement direkt an `Updates`. |
| Fristablauf | Paketserver → `Updates` → verfügbares Relay → Immediate → Primary → verwaltender Host → alte Dienstinstanz. |
| Allgemeiner Netzwerkauftrag | Authentifizierter Peer → `/network` → Relay → passende Zeitqueue → Primary. Zugelassen sind typisierte Aktionen. |
| Windows oder macOS | [Batch-CLI](../../Tools/DeploymentKit/celest_batch.py) ermittelt den Primary über Auth und sendet die geordnete Liste direkt dorthin. Ein Wechsel der Wahlperiode sperrt den alten Primary. |

Die sechs dauerhaften Zeitqueues sind `immediate`, `1m`, `5m`, `10m`, `30m` und `1h`. Die Zeitfenster schließen an festen UTC-Grenzen. Ein Auftrag um 12:04:50 in `5m` ist ab 12:05:00 fällig. Die Relays liefern Gruppen von bis zu 128 Jobs, fassen identische Aufträge pro Gruppe zusammen und bestätigen nach Antwort. Ausgefallene Verbindungen erlauben erneute Zustellung. Einzelfehler gehen in `celestia.fleet.rejected`. Der Publisher meldet ausstehende Änderungen erneut und stößt regelmäßige Abgleiche an.

`celest batch` unterstützt `new`, `add`, `show` und `run`. Eine Clientliste kann `assign`, `reconcile` und `status` verketten. Sie endet beim ersten Fehler. Eine Zuweisung ist nur für zugelassene direkte Clients möglich. Der interne Stoppauftrag heißt `retire` und adressiert immer die historische Instanz.

## Zeitregeln

| Änderung | Start der Frist | Verhalten |
| --- | --- | --- |
| Patch innerhalb gleicher Major- und Minor-Version | Erste Freigabe dieser Version für Host und Rolle | Sofort beginnen, maximal 300 Sekunden bis zur Übernahme. Bei früherer Bereitschaft kann die alte Instanz sofort auslaufen. |
| Feature oder Major-Wechsel | Erfolgreiche Aktivierung des neuen Dienstes | `feature_seconds` je Rollenpaket, 301 bis 31.536.000 Sekunden. Die Beispiele verwenden eine bis vier Stunden. |
| Fehlerhafte oder fehlende Ablösung | Keine gesunde Ersatzinstanz | Die letzte laufende Instanz bleibt erhalten. Der Publisher meldet einen überfälligen Patch. Späte Aktivierungen tragen ein `late`-Kennzeichen. |

Die Fristen sind absolute Zeitpunkte in der Host-Akte und der SQLite-Datenbank des Paketservers. Der Publisher prüft alle zwei Sekunden. Brokerlaufzeit, Drain und Ausfälle können die tatsächliche Beendigung verzögern. Das 300-Sekunden-Ziel löst keinen blinden Zwangsstopp aus. Vor dem Stopp prüft der Daemon die aktuelle Freigabe, die Wahl und die Gesundheit des Ersatzes erneut. Im Basiscontainer wird der alte Kindprozess beendet, im Docker-Einzelbetrieb der Container anhand seiner ID und im nativen Betrieb die zugehörige systemd-Instanz mit passender Invocation-ID. Andere Rollen und der Host bleiben erhalten.

## Laborpakete

[Gesamtdownload](../../Artifacts/Releases/fleet-staging/CelestiaNova-Fleet-Labor.zip) · [Prüfsumme](../../Artifacts/Releases/fleet-staging/CelestiaNova-Fleet-Labor.zip.sha256) · [Signieren und installieren](../../Tools/DeploymentKit/fleet/README.md)

Das Archiv enthält das leere Ubuntu-Image und die Rollen für Laravel, CoreDNS und Stalwart als unsignierte Release-Paare, die Fleet-Werkzeuge und die Beispiele. Eine Prüfsumme schützt vor Übertragungsfehlern. Erst die vorgesehene OpenPGP-Signatur ermöglicht die Freigabe.

## Abgrenzung und offene Abnahme

- Der [Testbericht](../Done.md) trennt echte Broker-, Docker- und C++-Tests von simulierten Identitätsdiensten und der ausstehenden Bare-Metal-Abnahme.
- Die Fleet-Zuweisungen liegen aktuell in der lokalen Richtlinie und SQLite. Die ältere [Auth-Registry](../../../Auth-API/app/Services/PackageRegistryState.php) mit `grace` und `retireAt` sowie der bestehende [Replica-Worker](../../Tools/DeploymentKit/replica_runtime.py) bleiben getrennt. Dieselbe Instanz nur einem steuernden System zuweisen.
- Weiter offen sind die gemeinsame Auth-API-Verwaltung, ein echter Schlüssel- und Tokenwechsel, der neue Standort mit VPN, ein realer Traffic-Hook für exklusive Ports, eine native Failover-Probe und das Dashboard. Details im [Projektstand](07-Aktueller-Stand.md).
