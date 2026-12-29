# Datenbanken und Hochverfügbarkeit

[Gesamtüberblick](README.md) · [Mailaufbau und Zertifikate](02-Mail-und-Vertrauen.md) · [Nächste Schritte](07-Aktueller-Stand.md)

**Entscheidung** · Mail und DNS teilen sich einen PostgreSQL-Cluster. Getrennte Datenbanken, Rollen, Diensttunnel und Regeln in `pg_hba.conf` begrenzen den Zugriff. Dieselbe Clusterstörung kann beide Dienste treffen. MariaDB bleibt für die APIs zuständig.

Im [Staging-Profil](12-Setup-und-Staging.md) bilden nativ installierte Debian-12-Datenbanken die innere Netzebene. KeyForge bereitet je Dienst einen eingeschränkten Zugang vor. PostgreSQL erhält die getrennten Datenbanken `nova_mail_staging`, `nova_dns_staging` und bei Bedarf `nova_routing_staging`. Der Gateway verwendet weiterhin das Routenmanifest. Die Bereitstellung eines SQL-Kontos migriert seine Daten nicht. Der Aufbau der replizierten Cluster ist eine eigene Betriebsaufgabe.

## Wo welche Daten liegen

Der [Installationsablauf](../DATENBANKSTART.md) beschreibt Migrationen und Startwerte. Die [optionale PostgreSQL-Ablage](../../Extensions/Services/Infrastructure/NovaGatewayService/Content/Routing/README.md) liefert vor dem Start ein geprüftes Routenmanifest. Die Gateway-Prozesse nutzen die lokale Datei und prüfen die aktuellen Freigaben über die Registry.

| Daten | Aktueller Speicher | Was bei einem Ausfall wichtig ist |
| --- | --- | --- |
| Stalwart-Postfächer und Metadaten | PostgreSQL 15 nativ oder 17 im Docker-Labor | Beide Mailknoten benötigen denselben Datenbestand. Ein zweiter Mailprozess ersetzt die Datenbank nicht. |
| Nachrichten und Anhänge | Stalwart verwendet im Standardprofil den Hauptspeicher auch als Blob-Speicher. Damit liegen die Nachrichtendaten ebenfalls in PostgreSQL. | Ein später konfigurierter externer Blob-Speicher braucht eigene Verfügbarkeits- und Sicherungsregeln. |
| Koordination der Mailknoten | Privates Redis 7 der Mailgruppe | Bei Ausfall kann die Abstimmung der Knoten gestört sein. Das genaue Verhalten unter Last ist separat zu testen. |
| Auth-API und Konten | MariaDB, eigener Verbund | Ein Ausfall blockiert Anmeldungen und Freigaben. Der DNS-Leseweg bleibt davon unabhängig. |
| DNS-Zonen | `nova_dns_staging` in PostgreSQL. Nur der Veröffentlichungsauftrag auf mirai erhält Schreibrechte. Alle laufenden DNS-Prozesse verwenden die Leserolle. | Redis liefert gültige Antworten. Bei einem Miss und nicht erreichbarem PostgreSQL folgt `SERVFAIL`. |
| Kundenwebsites im [Third-Party-Modell](14-Netzbereiche-und-Webhosting.md) | Geplant ist ein getrennter First-Party-Datenbankdienst für Kunden. Die Buchungsanwendung von Pfotenpfad erhält ein eigenes MariaDB-Schema und Dienstkonto. Für Atelier Linde entfallen beide. | Ein Restore oder Widerruf für A darf B nicht beeinflussen. Zugriff auf die internen Mail-, Auth- und Routingdaten bleibt für beide gesperrt. |
| [Gateway-Koordination](../../Extensions/Services/Infrastructure/NovaLoadBalancerService/Content/Coordination/README.md) | Eigene PostgreSQL-Datenbank für Mitgliedschaft, Stimmen und Richtlinien. | Ohne Mehrheit bleiben bestehende lokale Grenzen aktiv. |
| Gateway | Im [gemeinsamen Modus](../../Extensions/Services/Infrastructure/NovaGatewayService/Content/Workload/README.md) teilen sich die Gateways eine Workload-Datenbank mit einem PostgreSQL-Writer. Bei lokalen Dateien bleibt ein Gateway für Änderungen zuständig. | Der Verlust eines Gateways wurde geprüft. Für den Datenbankwechsel den alten Writer sperren und den letzten synchron bestätigten Stand prüfen. Die Koordinatorwahl ist davon unabhängig. |

**Docker-Labor `west`** · Der PostgreSQL-Orchestrator legt das Projekt `celestia-postgres-mail-west` an. Die Datenbank heißt `celestia`. Das Docker-Volume `celestia-postgres-mail-west_data` ist im Datenbankcontainer unter `/var/lib/postgresql/data` eingebunden. Für die Wiederherstellung auch Konfiguration, Inventar, Zugangsdaten und PKI geschützt sichern. Eine Kopie des laufenden Datenverzeichnisses ohne konsistentes Sicherungsverfahren genügt nicht.

Das gilt für `STALWART_REGISTRY=managed` mit unverändertem Blob-Standard. Im Einzelbetrieb bestimmt der Einrichtungsassistent die Speicherwahl. Bei einer externen Registry gilt deren tatsächliche Konfiguration.

[Lokale Testnachweise](../Done.md). Writer-Wechsel und Restore müssen gesondert geprüft werden.

## Zielbild für getrennte Hosts

```mermaid
---
config:
  theme: base
  themeVariables:
    darkMode: true
    background: '#081320'
    primaryColor: '#142539'
    primaryTextColor: '#F1F7FF'
    primaryBorderColor: '#75B1FA'
    lineColor: '#66E0C1'
    edgeLabelBackground: '#102D46'
    clusterBkg: '#0F2E2D'
    clusterBorder: '#43BDA1'
  themeCSS: '& { background-color: #081320; }'
---
flowchart TB
    SMTP["Mailverkehr"] --> M1["Stalwart 1 · Host A"]
    SMTP --> M2["Stalwart 2 · Host B"]
    M1 -->|"wg-db-mail · TLS"| W["PostgreSQL · Mail-Datenbank"]
    M2 -->|"wg-db-mail · TLS"| W
    W --> PG[("PostgreSQL · Primary")]
    PG -->|"WAL-Replikation"| SB[("PostgreSQL · Standby")]
    M1 --> RC["Mail-Redis · Koordination"]
    M2 --> RC
    WEB["API-Anfragen"] --> G["Gateway A und B"]
    G --> API["Auth-API A und B"]
    API --> DB[("MariaDB · eigener HA-Verbund")]
    DP["mirai · einziger Schreiber"] -->|"wg-db-dns · TLS"| Z["PostgreSQL · DNS-Datenbank"]
    Z --> PG
    Q["DNS-Anfragen an CoreDNS A oder B"] --> C{"Redis-Antwortcache"}
    C -->|"Gültiger Treffer"| H["Antwort aus Redis"]
    C -->|"Miss oder Redis gestört"| R["Nur-Lese-Zugang · wg-db-dns · TLS"]
    R --> Z
    Z -->|"Datenbankfehler"| E["SERVFAIL"]
    Z -->|"Gültige Antwort"| H2["Antwort liefern und cachen"]
```

Ein privates Mesh kann die Verbindungen zwischen Standorten absichern. Die vorhandenen WireGuard-Tunnel für das Panel sind auf den jeweiligen Admin-Peer begrenzt. Die [Diensttunnel für PostgreSQL und KeyForge](../../Extensions/Orchestrators/Networking/CoreDNSOrchestrator/Content/POSTGRES.md) haben eigene WireGuard-Schlüssel und Quelladressen. Für Replikation und Dienstverkehr braucht es eigene Routen, Identitäten und Zugriffsregeln. Ein Mesh entscheidet weder über Schreibrechte noch über die Aktualität einer Replik.

### Sinnvoller Ausbau

1. **Mail zuerst absichern.** PostgreSQL auf getrennten Ausfallbereichen betreiben, beispielsweise mit einem Primary und zwei Standbys. Ein stabiler Schreibendpunkt folgt dem aktiven Primary. Für automatisches Failover kommen ein verwalteter Dienst oder Patroni mit einem unabhängigen Quorum infrage. Vor der Umschaltung den alten Schreiber zuverlässig ausschließen. Synchrone Replikation erhöht die Sicherheit bestätigter Schreibvorgänge, kann aber die Latenz erhöhen oder bei fehlenden Standbys Schreibzugriffe blockieren.
2. **API getrennt halten.** Einen eigenen MariaDB-Verbund mit definiertem Schreibweg wählen. Beispielsweise einen Primary mit Replik und kontrolliertem Failover oder drei Galera-Knoten mit Mehrheitsentscheidung in einem Netz mit geringer Latenz. Vor der Wahl Transaktionskonflikte und das Verhalten der Laravel-Anwendungen messen.
3. **DNS und Gateway verteilen.** Autoritative Nameserver auf getrennten Hosts betreiben. Einen einzigen DNS-Schreiber beibehalten, den alten vor einem Rollenwechsel sperren und den letzten Zonenstand prüfen. Gateways hinter einem redundanten Einstiegspunkt betreiben und geschützte Aufrufe bei Ausfall der Auth-API testen.
4. **Gemeinsame Abhängigkeiten prüfen.** Für beide Redis-Aufgaben getrennt feststellen, welche Failover-Endpunkte die eingesetzten Clients unterstützen. PostgreSQL samt WAL für zeitpunktgenaue Wiederherstellung sichern. Auch MariaDB separat sichern. Wiederherstellung und Ausfälle ganzer Hosts regelmäßig unter Testlast prüfen.

Zwei Prozesse auf derselben Docker Engine teilen sich weiterhin Host, Netzwerk und Stromversorgung. Bei mehreren Hosts den [externen Stalwart-Speicher](../../Extensions/Orchestrators/Networking/StalwartOrchestrator/Content/README.md#multiple-nodes) vor der ersten Reservierung planen. Ein bestehendes verwaltetes Profil lässt sich nicht durch bloßes Umschalten einer Umgebungsvariable migrieren.

## Kann SurrealDB PostgreSQL ersetzen?

Stalwart **v1.4.0** kennt als primäre Speicher RocksDB, SQLite, FoundationDB, PostgreSQL und MySQL. Celestias externer Clusterpfad akzeptiert davon PostgreSQL, MySQL und FoundationDB. SurrealDB ist in dieser Version kein direkt nutzbares Backend. Ein Wechsel würde eine eigene Integration mit Wartung, Migration und Ausfalltests erfordern. Für eine spätere reine Leseansicht von Netzwerkbeziehungen könnte ein isolierter Versuch sinnvoll sein, falls konkrete Abfragen mit dem vorhandenen Inventar schlecht funktionieren.

## Belege und weiterführende Dokumentation

- Celestia · [Stalwart-Orchestrator](../../Extensions/Orchestrators/Networking/StalwartOrchestrator/Source/StalwartOrchestrator.cpp), [Bootstrap ohne abweichenden Blob-Speicher](../../Extensions/Orchestrators/Networking/StalwartOrchestrator/Content/bootstrap-registry), [PostgreSQL-Orchestrator](../../Extensions/Orchestrators/Database/PostgreSQLOrchestrator/Source/PostgreSQLOrchestrator.cpp).
- Stalwart 1.4.0 · [Unterstützte Datenspeicher](https://github.com/stalwartlabs/stalwart/blob/v1.4.0/crates/registry/src/schema/structs.rs#L2078-L2084), [Bootstrap-Vorgaben](https://github.com/stalwartlabs/stalwart/blob/v1.4.0/crates/jmap/src/registry/mapping/bootstrap/mod.rs#L100-L105), [Auswahl des Blob-Speichers](https://github.com/stalwartlabs/stalwart/blob/v1.4.0/crates/store/src/build/blob.rs#L11-L15).
- Betrieb · [PostgreSQL 17 und Replikation](https://www.postgresql.org/docs/17/warm-standby.html), [Wiederherstellung mit WAL](https://www.postgresql.org/docs/17/continuous-archiving.html), [Patroni](https://patroni.readthedocs.io/en/latest/), [MariaDB Galera Cluster](https://mariadb.com/docs/galera-cluster).
