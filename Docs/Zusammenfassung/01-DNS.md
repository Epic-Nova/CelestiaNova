# CoreDNS · Zonen, Verteilung und Plugins

[Gesamtüberblick](README.md) · [CLI und Record-Typen](../../Extensions/Orchestrators/Networking/CoreDNSOrchestrator/Content/README.md) · [Synchronisierung](../../Extensions/Orchestrators/Networking/CoreDNSOrchestrator/Content/SYNC.md)

## Festgelegter Betrieb

`mirai.epicnova.net` ist der erste und einzige Primary. Weitere [Standorte](12-Setup-und-Staging.md) erhalten im Setup eine eigene DNS-Identität, einen lokalen Listener und nur Lesezugriff auf Snapshots. Die Verbindung zu Redis läuft über ein privates Standortnetz. Der Endgerätezutritt zum Mail-Panel hat einen eigenen Tunnel. Öffentliche DNS-Anfragen erreichen die autoritativen Server direkt über TCP und UDP 53.

**MariaDB hält die Zonendefinitionen. CoreDNS bevorzugt gültige Antworten aus Redis. Bei einem Cache-Miss, einem abgelaufenen Eintrag oder einer Redis-Störung antwortet der Server aus der letzten gültigen lokalen Zone.** Für eine einzelne DNS-Anfrage müssen weder die Auth-API noch MariaDB erreichbar sein.

### Domains externer Kunden

Im [Third-Party-Beispiel](14-Netzbereiche-und-Webhosting.md) verwaltet Epic Nova zwei unabhängige Zonen. Nach dem Domainnachweis darf der zuständige Betreiber nur die eigene Zone bearbeiten. Alle Änderungen durchlaufen den First-Party-Primary. Beide Namen können per A und gegebenenfalls AAAA dieselbe öffentliche Gateway-Adresse erhalten. Der Gateway wählt danach anhand der bestätigten Domain das richtige HTTPS-Ziel. Private Dienst- und SQL-Adressen bleiben aus den öffentlichen Zonen heraus. Diese Projektberechtigungen sind eine Vorgabe für den weiteren Ausbau.

### Wenn jemand eine Domain abfragt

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
flowchart TD
    Q["Anfrage an einen autoritativen Nameserver"] --> C{"Redis-Antwort für diese Zone und aktive Revision gültig?"}
    C -->|"Ja"| H["Cache-Treffer"]
    C -->|"Nein, Zeitüberschreitung oder Ausfall"| F["CoreDNS file · letzte gültige lokale Zone"]
    H --> A["DNS-Antwort an den Client"]
    F --> A
    F -.->|"Wenn cachefähig und Redis erreichbar"| W["Antwort mit TTL in Redis ablegen"]
```

Beispiel für einen neuen MX-Eintrag, Revision 42. Nach erfolgreichem Reload verwendet der Server einen neuen Cache-Präfix. Auch eine frühere negative Antwort aus Revision 41 kann den Eintrag dann nicht verdecken. Beim ersten Abruf kann der Cache leer sein. Der Server liest die geladene lokale Zone und speichert eine geeignete Antwort im Hintergrund. Beim nächsten gültigen Treffer antwortet er über Redis. Der generierte Redis-Lesezeitrahmen beträgt 50 ms. Das ist keine Garantie für die gesamte Antwortzeit.

### Wenn jemand eine Zone ändert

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
flowchart TD
    E["CLI · FTXUI · später Dashboard"] --> P["DNS-Primary · einziger Schreiber"]
    P -->|"Mit Auth-Bindung"| API["Auth-API · Zonen-Attachment"]
    API <--> DB[("MariaDB · Zonendefinitionen und Generation")]
    API -->|"Speicherung bestätigt"| A["Primary prüft und aktiviert die Zone"]
    P -->|"Ohne Bindung · lokaler Plan"| A
    A --> L["Lokale Zonendateien des Primary"]
    L -->|"Versionierten Zonenstand veröffentlichen"| R["Redis · Zonenverteilung"]
    R -->|"Replica lädt und prüft"| F["Letzte gültige lokale Dateien der Replica"]
```

Für die [Hochverfügbarkeit](08-Datenbanken-und-HA.md) müssen die autoritativen Server auf getrennten Hosts laufen. Eine bereits geladene Zone beantwortet Anfragen auch bei gestörter Verteilung. Für neue Änderungen bleibt ein einzelner freigegebener Primary zuständig.

1. **Schreiben** geht immer an den Primary. Das gilt für CLI, CanvasCore und das spätere [Developer-Dashboard](04-Dashboard.md#vom-schema-zum-command). Replikate lehnen Änderungen ab.
2. **Speichern** erfolgt ohne Bindung lokal. Mit Auth-Bindung sichert der Primary die Zonen über ein Server-Attachment wie `dns.zones.west` in MariaDB. Nur der Primary bekommt Zugang zur Auth-API. Gespeichert werden Schema, Generation und Zonen einschließlich SOA, TTL und Records. Die Listener und Zugangsdaten bleiben außerhalb des Attachments.
3. **Verteilen** geschieht beim Speichern über einen vollständigen, versionierten Zonenstand in Redis. Replikate prüfen ihn vor der Übernahme. Der Redis-Antwortcache arbeitet davon getrennt und verwendet eigene Rechte.
4. **Aktualisieren** ist alle 30 Minuten über systemd-Vorlagen vorgesehen. Für sofortige Übernahme zuerst auf dem Primary, danach auf den Replikaten `--coredns-sync refresh` ausführen. Die Timer müssen auf den Zielhosts noch aktiviert werden.
5. **Bei Ausfall** liefern die Server die letzten gültigen Zonendateien weiter aus. Wenn der Primary schon gespeichert hat, die Veröffentlichung mit `--coredns-sync retry` nachholen. Externe Caches folgen weiterhin der TTL.

## Was im Paket aktiviert werden muss

Der Code unterstützt beide Wege. Für das gewünschte Profil muss die [Auth-Bindung](../../Extensions/Orchestrators/Networking/CoreDNSOrchestrator/Content/Examples/dns-binding.json) am Primary eingerichtet und `redisCache` auf jedem autoritativen Knoten mit dem gemeinsamen Redis-Endpunkt konfiguriert werden. Die lokale Betriebsart bleibt für isolierte Tests verfügbar. Bei Ausfall der Auth-API werden keine neuen Zonen an ihr vorbei gespeichert.

| Redis-Aufgabe | Inhalt | Zugriffsregel |
| --- | --- | --- |
| Antwortcache | Kurzlebige Antworten einschließlich negativer Treffer, getrennt nach Namespace, Zone und Revision | Eigener Cache-Zugang pro Dienst. Ein leerer Cache ist zulässig. |
| Zonenverteilung | Vollständiger geprüfter Stand mit Revisionsnummer | Nur der Primary veröffentlicht. Replikate lesen. Getrennte Rechte und Schutz vor Verdrängung durch Cache-Einträge vorsehen. |

Der direkte Record-Treiber `redis` bleibt zurückgestellt. Der ausgewählte `redis_cache` beantwortet häufige Anfragen zuerst. Ein neuer Knoten ohne gültige Dateien braucht vor der ersten Freigabe einen vollständigen Zonenstand. Bei einem Verteilungsfehler können bestehende Knoten vorübergehend unterschiedliche Revisionen ausliefern.

[Redis-Konfiguration und Rollen](../../Extensions/Orchestrators/Networking/CoreDNSOrchestrator/Content/SYNC.md) · [Generierung des Corefile](../../Extensions/Orchestrators/Networking/CoreDNSOrchestrator/Source/CoreDNSPlan.cpp) · [Cache-Verhalten](https://github.com/dragoangel/coredns-redis-cache-plugin/blob/v1.3.2/handler.go)

## Bedienung

[Schreibweg und DNS-Anfrage nebeneinander](Diagramme/04-dns.svg) · [Aufteilung zwischen Celestia und Portal](09-Installation-und-Netzwerk.md#4-was-in-cli-ftxui-und-portal-gehört)

CLI und FTXUI bleiben für Zonen, SOA, Nameserver, TTL und die unterstützten Record-Typen zuständig. Für das Portal sind zusätzlich organisationsbezogene Freigaben, Versionsvergleich, Verteilung, Cache- und RRL-Diagnose geplant. Alle Änderungen durchlaufen denselben Primary. Die Verwaltung auf Replikaten bleibt schreibgeschützt.

| Aufgabe | Celestia-Aktion |
| --- | --- |
| Zonen und Records im Terminal bearbeiten | `--coredns-edit` |
| Aktiven Plan anzeigen und exportieren | `--coredns-show active` und `--coredns-export active` |
| Plan prüfen und lokal übernehmen | `--coredns-validate` und `--coredns-apply` mit erwarteter lokaler Revision |
| In Auth speichern und verteilen | `--coredns-publish` mit erwarteter Auth-Generation |
| Inventaränderungen vorab prüfen | `--coredns-inventory` |
| Privaten Resolver konfigurieren und betreiben | `--coredns-private` und `--coredns-resolver up/status/down` |

Der Editor unterstützt SOA-Einstellungen und 13 Record-Typen, darunter A, AAAA, MX, CNAME, TXT, SRV und CAA. Der lokale Plan erlaubt 32 Zonen und 4.096 Records. Für das Auth-Attachment gelten 65.535 Bytes. Bei Auth-Bindung erfolgt die Rücknahme durch erneutes Veröffentlichen des früheren Zonenstands. Automatische DNSSEC-Signierung und Registrar-Delegation bleiben offen.

## Abgleich mit CoreDNS-QuickStart

Der Vergleich bezieht sich auf [QuickStart a54e803](https://github.com/Epic-Nova/CoreDNS-QuickStart/tree/a54e803955b3c69ca201357d1293580283006346). Die C++-Extension steuert den DNS-Dienst. CoreDNS, seine Plugins und der [Redis-Helfer](../../Extensions/Orchestrators/Networking/CoreDNSOrchestrator/Content/Plugins/snapshot.go) laufen weiterhin als Go-Programme.

| QuickStart | Stand in Celestia Nova |
| --- | --- |
| `SanitizedDNS/Corefile`, `Zones/net/example.zone` und `generate_all_zones.sh` | [CoreDNSPlan.cpp](../../Extensions/Orchestrators/Networking/CoreDNSOrchestrator/Source/CoreDNSPlan.cpp) erzeugt aus validiertem JSON Corefile und Zonendateien. [mail.json](../../Extensions/Orchestrators/Networking/CoreDNSOrchestrator/Content/Examples/mail.json) zeigt MX, NS, SPF und DMARC. [QuickStart.cpp](../../Extensions/Orchestrators/Networking/CoreDNSOrchestrator/Source/QuickStart.cpp) liest das einzeilige QuickStart-Format über `--coredns-import DATEI --coredns-origin example.net` zur Vorschau. Allgemeine BIND-Syntax und automatische DNSSEC-Schlüsselverwaltung bleiben offen. |
| `update_soa_serials.sh`, `zone_watcher.sh`, `install-watcher-service.sh` und `setup_watcher.sh` | Revisionen, SOA-Serial, atomare Aktivierung und CoreDNS-Reload übernehmen die Aktualisierung. Der Timer synchronisiert veröffentlichte Stände. Externe Dateiänderungen sind kein unterstützter Schreibweg. |
| `Setup/install_docker.sh` und `Setup/update_coredns.sh` | [CoreDNSOrchestrator.cpp](../../Extensions/Orchestrators/Networking/CoreDNSOrchestrator/Source/CoreDNSOrchestrator.cpp) startet und prüft versionierte Container. Docker und Compose sind Voraussetzungen. Automatische Installation und Cron-Updates auf die neueste Version sind nicht enthalten. |
| `sanitize_dns_config.sh` und optionale Corefile-Funktionen | Kein allgemeiner Anonymisierer. Den Export als vertraulich behandeln. Beispielschlüssel, öffentliche Weiterleitung und die komplette TLS- und Metrikkonfiguration werden nicht übernommen. Private Resolver haben ein separates Profil. |

## Alle 44 Entscheidungen

**Fünf Funktionen sind ausgewählt.** Öffentlich gehören `01 redis_cache` und `02 rrl` ins autoritative Image. Für RRL zuerst den Beobachtungsmodus nutzen. Intern laufen `09 mdns` und `22 recursor` im privaten CoreDNS-Profil. `23 unbound` läuft als eigener Dienst auf Loopback. mDNS entdeckt ausgewählte lokale Dienste. Für eine Registrierung bleiben VPN, TLS und Authentifizierung erforderlich.

| Später prüfen · 29 | Namen aus dem Fragebogen |
| --- | --- |
| CDN, Ausfallsicherung, VPN und Monitoring | 03 alias, 04 gslb, 05 wgsd, 06 warnlist |
| Standorte und privater Resolver | 10 gathersrv, 11 finalize, 20 alternate, 21 fanout |
| Fremde Daten, Testzonen und kontrollierter Import | 13 redis, 16 records, 17 git, 19 json |
| etcd, Kubernetes und mehrere Cluster | 24 idetcd, 25 k8s_cache, 26 k8s_dns_chaos, 27 k8s_event, 28 k8s_gateway, 29 kubeforward, 30 kubenodes, 31 kubernetai, 32 lighthouse, 33 multicluster |
| Diagnose, Labor und Mesh-Netze | 34 dump, 35 gravwell, 36 ebpf, 38 ipecho, 39 ipin, 40 meship, 41 meshname |

**Zehn Plugins bleiben aus.** Bei 07 docker, 08 netbox, 12 dynapi, 14 mysql und 37 on übernehmen Primary, Auth-API oder Celestia die jeweiligen Aufgaben. Dynamische IP-Updates sind als eingeschränkte Primary-Aktion vorgemerkt. 15 pdsql, 18 amazondns, 42 ens, 43 demo und 44 example sind nicht vorgesehen. Die spätere Auswahl schließt damit auch die zunächst erwogene AWS-Anbindung aus.

[Einzelbegründungen zu allen 44 Plugins](../COREDNS-PLUGINS.md) · [Privates DNS](../../Extensions/Orchestrators/Networking/CoreDNSOrchestrator/Content/Private/README.md) · [Referenz CoreDNS-QuickStart](https://github.com/Epic-Nova/CoreDNS-QuickStart)
