# CoreDNS · Zonen, Verteilung und Plugins

[Domainvorlagen und Subzonen](../../Extensions/Orchestrators/Networking/CoreDNSOrchestrator/Content/Presets/README.md) · [GeoDNS mit Gesundheitsprüfung](../REGIONALES-ROUTING.md)

Der Primary erzeugt getrennte Pläne für private und öffentliche Namen. GeoDNS verändert die Auswahl der Adressen pro Antwort. Die gemeinsame Datenbank und Redis enthalten weiterhin den vollständigen zugelassenen Adresssatz.

[Gesamtüberblick](README.md) · [CLI und Record-Typen](../../Extensions/Orchestrators/Networking/CoreDNSOrchestrator/Content/README.md) · [Synchronisierung](../../Extensions/Orchestrators/Networking/CoreDNSOrchestrator/Content/SYNC.md)

## Festgelegter Betrieb

**`mirai.epicnova.net` ist der einzige Schreiber.** Im [PostgreSQL-Profil](../../Extensions/Orchestrators/Networking/CoreDNSOrchestrator/Content/POSTGRES.md) liegen die autoritativen Zonendefinitionen in `nova_dns_staging`. Stalwart verwendet denselben Cluster mit eigener Datenbank. Jeder Nameserver liest über den eigenen WireGuard-Peer und TLS. Die öffentlichen DNS-Listener bleiben auf UDP und TCP 53.

**Redis liefert gültige Treffer.** Bei einem Miss prüft CoreDNS die aktuelle PostgreSQL-Revision und lädt die Zone bei Bedarf aus der Datenbank. Ist PostgreSQL nicht erreichbar, erhält der Client bei einem Miss `SERVFAIL`. Es gibt im gebundenen Profil keinen Rückgriff auf alte Zonendateien.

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
    C -->|"Nein, Zeitüberschreitung oder Ausfall"| F["PostgreSQL über wg-db-dns und TLS"]
    H --> A["DNS-Antwort an den Client"]
    F -->|"Gültige Zone"| A
    F -->|"Datenbankfehler"| E["SERVFAIL"]
    F -.->|"Wenn cachefähig und Redis erreichbar"| W["Antwort mit TTL in Redis ablegen"]
```

Beispiel für einen neuen MX-Eintrag, Revision 42. Nach erfolgreichem Reload verwendet der Server einen neuen Cache-Präfix. Auch eine frühere negative Antwort aus Revision 41 kann den Eintrag dann nicht verdecken. Beim ersten Abruf kann der Cache leer sein. Der Server fragt PostgreSQL ab und speichert eine geeignete Antwort im Hintergrund. Beim nächsten gültigen Treffer antwortet er über Redis. Der generierte Redis-Lesezeitrahmen beträgt 50 ms. Das ist keine Garantie für die gesamte Antwortzeit.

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
    E["CLI · Ratatui · später Dashboard"] --> P["DNS-Primary · einziger Schreiber"]
    P -->|"Erwartete Revision und vollständiger Plan"| DB[("PostgreSQL · dns.catalog")]
    DB -->|"Konflikt"| E
    DB -->|"Commit bestätigt"| A["Primary aktiviert die Revision"]
    DB -->|"Refresh per CLI oder Timer"| R["Replica prüft ihre Domainfreigaben"]
    A --> C["CoreDNS lädt den neuen Cache-Präfix"]
    R --> C
```

1. **Schreiben** geht immer an den Primary. Das gilt für CLI, CanvasCore und das spätere [Developer-Dashboard](04-Dashboard.md#vom-schema-zum-command).
2. **Speichern** erfolgt in einer SQL-Anweisung mit erwarteter Revision. Die Datenbank enthält die bearbeitbaren Zonen und ihre DNS-Darstellung. Die Listener bleiben pro Host konfigurierbar.
3. **Verteilen** erfolgt über den Datenbankstand. `--coredns-sync refresh` aktiviert ihn auf einem Knoten. Der optionale Timer läuft alle 30 Minuten. Bei bestehenden Zonen liest ein Cache-Miss schon vor dem Refresh den aktuellen Datenbankstand. Vorhandene Treffer können bis zum TTL-Ablauf oder Präfixwechsel gültig bleiben. Für eine neue Zone müssen alle Knoten den Namen in `domains` zulassen und ihren Listener aktualisieren.
4. **Prüfen** mit `--coredns-service probe` über TCP und UDP. Der Test vergleicht die SOA mit der lokalen Revision. Zusätzlich die Datenbankrevision aus `--coredns-sync show` mit `active` vergleichen und eine Änderung direkt abfragen. Nach unklarem Speicherausgang zuerst `--coredns-sync show` lesen. Nach erfolgreichem Commit und fehlender lokaler Aktivierung nur den Refresh wiederholen.

## Was im Paket aktiviert werden muss

Die [Installationsanleitung](../../Extensions/Orchestrators/Networking/CoreDNSOrchestrator/Content/POSTGRES.md) beschreibt KeyForge-Seeds, PostgreSQL, Diensttunnel und systemd-Timer. Der [Plugin-Build](../../Extensions/Orchestrators/Networking/CoreDNSOrchestrator/Content/Plugins/README.md) enthält den PostgreSQL-Treiber. `redis_cache` bleibt der Antwortcache. Die alten lokalen und Redis-Snapshot-Profile laufen weiterhin isoliert für Bestandsinstallationen und Laborversuche.

## Bedienung

[Schreibweg und DNS-Anfrage nebeneinander](Diagramme/04-dns.svg) · [Aufteilung zwischen Celestia und Portal](09-Installation-und-Netzwerk.md#4-was-in-cli-ratatui-und-portal-gehört)

CLI und Ratatui bleiben für Zonen, SOA, Nameserver, TTL und die unterstützten Record-Typen zuständig. Für das Portal sind zusätzlich organisationsbezogene Freigaben, Versionsvergleich, Verteilung, Cache- und RRL-Diagnose geplant. Alle Änderungen durchlaufen denselben Primary. Die Verwaltung auf Replikaten bleibt schreibgeschützt.

| Aufgabe | Celestia-Aktion |
| --- | --- |
| Zonen und Records im Terminal bearbeiten | `--coredns-edit` |
| Aktiven Plan anzeigen und exportieren | `--coredns-show active` und `--coredns-export active` |
| Plan prüfen und im eigenständigen Betrieb lokal übernehmen | `--coredns-validate` und `--coredns-apply` mit erwarteter lokaler Revision |
| Den vollständigen Plan auf mirai in PostgreSQL veröffentlichen | `--coredns-publish` mit `--coredns-expect` und erwarteter Datenbankrevision |
| Inventaränderungen vorab prüfen | `--coredns-inventory` |
| Privaten Resolver konfigurieren und betreiben | `--coredns-private` und `--coredns-resolver up/status/down` |

Der Editor unterstützt SOA-Einstellungen und 13 Record-Typen, darunter A, AAAA, MX, CNAME, TXT, SRV und CAA. Der lokale Plan erlaubt 32 Zonen und 4.096 Records. Das Eingabeformat ist auf 1 MiB begrenzt. Bei PostgreSQL-Bindung erfolgt die Rücknahme durch erneutes Veröffentlichen des früheren Zonenstands. Automatische DNSSEC-Signierung und Registrar-Delegation bleiben offen.

## Abgleich mit CoreDNS-QuickStart

Der Vergleich bezieht sich auf [QuickStart a54e803](https://github.com/Epic-Nova/CoreDNS-QuickStart/tree/a54e803955b3c69ca201357d1293580283006346). Die C++-Extension steuert den DNS-Dienst. CoreDNS, seine Plugins und der [PostgreSQL-Treiber](../../Extensions/Orchestrators/Networking/CoreDNSOrchestrator/Content/Plugins/postgres.go) laufen weiterhin als Go-Programme.

| QuickStart | Stand in Celestia Nova |
| --- | --- |
| `SanitizedDNS/Corefile`, `Zones/net/example.zone` und `generate_all_zones.sh` | [CoreDNSPlan.cpp](../../Extensions/Orchestrators/Networking/CoreDNSOrchestrator/Source/CoreDNSPlan.cpp) erzeugt aus validiertem JSON das Corefile. Im PostgreSQL-Profil liegt die gerenderte Zone in der Datenbank. Lokaler Betrieb und Export verwenden Zonendateien. [mail.json](../../Extensions/Orchestrators/Networking/CoreDNSOrchestrator/Content/Examples/mail.json) zeigt MX, NS, SPF und DMARC. [QuickStart.cpp](../../Extensions/Orchestrators/Networking/CoreDNSOrchestrator/Source/QuickStart.cpp) liest über `--coredns-import DATEI --coredns-origin example.net` auch mehrzeilige SOA- und TXT-Einträge, übernommene Namen und kombinierte TTL-Einheiten. `normalizedTXT` zeigt geänderte Segmentgrenzen in der Vorschau. `$INCLUDE` und `$GENERATE` sind gesperrt. Allgemeine BIND-Syntax und automatische DNSSEC-Schlüsselverwaltung bleiben offen. |
| `update_soa_serials.sh`, `zone_watcher.sh`, `install-watcher-service.sh` und `setup_watcher.sh` | Revisionen, SOA-Serial, atomare Aktivierung und CoreDNS-Reload übernehmen die Aktualisierung. Der Timer synchronisiert veröffentlichte Stände. Externe Dateiänderungen sind kein unterstützter Schreibweg. |
| `Setup/install_docker.sh` und `Setup/update_coredns.sh` | [CoreDNSOrchestrator.cpp](../../Extensions/Orchestrators/Networking/CoreDNSOrchestrator/Source/CoreDNSOrchestrator.cpp) startet und prüft versionierte Container. `--coredns-service install` nutzt DockerOrchestrator und baut das Plugin-Image. Ein optionaler systemd-Timer gleicht sonntags die freigegebene Version ab. |
| `sanitize_dns_config.sh` und optionale Corefile-Funktionen | `--coredns-service sanitize` erzeugt synthetische Beispiele. KeyForge liefert das optionale TLS-Paar. PulseCore erhält über `telemetry` aggregierte Prometheus-Zähler und Statuswerte. Private Resolver haben ein separates Profil. |

## Alle 44 Entscheidungen

**Fünf Funktionen sind ausgewählt.** Öffentlich gehören `01 redis_cache` und `02 rrl` ins autoritative Image. Für RRL zuerst den Beobachtungsmodus nutzen. Intern laufen `09 mdns` und `22 recursor` im privaten CoreDNS-Profil. `23 unbound` läuft als eigener Dienst auf Loopback. mDNS entdeckt ausgewählte lokale Dienste. Für eine Registrierung bleiben VPN, TLS und Authentifizierung erforderlich.

| Später prüfen · 29 | Namen aus dem Fragebogen |
| --- | --- |
| CDN, Ausfallsicherung, VPN und Monitoring | 03 alias, 04 gslb, 05 wgsd, 06 warnlist |
| Standorte und privater Resolver | 10 gathersrv, 11 finalize, 20 alternate, 21 fanout |
| Fremde Daten, Testzonen und kontrollierter Import | 13 redis, 16 records, 17 git, 19 json |
| etcd, Kubernetes und mehrere Cluster | 24 idetcd, 25 k8s_cache, 26 k8s_dns_chaos, 27 k8s_event, 28 k8s_gateway, 29 kubeforward, 30 kubenodes, 31 kubernetai, 32 lighthouse, 33 multicluster |
| Diagnose, Labor und Mesh-Netze | 34 dump, 35 gravwell, 36 ebpf, 38 ipecho, 39 ipin, 40 meship, 41 meshname |

**Zehn Plugins bleiben aus.** 07 docker, 08 netbox, 12 dynapi, 14 mysql und 37 on bleiben deaktiviert. Die Server Registry läuft in Celestia. Ihr DNS-Export bleibt getrennt. DNS-Änderungen laufen über den Primary und PostgreSQL. Dynamische IP-Updates sind als eingeschränkte Primary-Aktion vorgemerkt. 15 pdsql, 18 amazondns, 42 ens, 43 demo und 44 example sind nicht vorgesehen. Die spätere Auswahl schließt damit auch die zunächst erwogene AWS-Anbindung aus.

[Einzelbegründungen zu allen 44 Plugins](../COREDNS-PLUGINS.md) · [Privates DNS](../../Extensions/Orchestrators/Networking/CoreDNSOrchestrator/Content/Private/README.md) · [Referenz CoreDNS-QuickStart](https://github.com/Epic-Nova/CoreDNS-QuickStart)
