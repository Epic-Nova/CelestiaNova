# NovaGatewayService

[Gemeinsame ValveCore-Limits](../../../../Source/Rust/ValveCluster/README.md) · [Netzwerksteuerung per mTLS](../../../Orchestrators/CoreOrchestrator/Content/InfrastructureBoot/deploy/celestia/MESH-CONTROL.md)

[Regionen, ValveCore, PROXY-Protokoll und VPN-Seiten](../../../../Docs/REGIONALES-ROUTING.md) · [Limits pro Endpunkt](../../../Core/ValveCore/README.md) · [Betriebsdiagramm](../../../../Docs/Abbildungen/regionales-routing.png)

[Öffentlicher Rust-Eingang](../NovaLoadBalancerService/README.md) · [Zwei unabhängige L4-Eingänge](../../../Orchestrators/CoreOrchestrator/Content/InfrastructureBoot/deploy/network/ingress-ha/README.md) · [Token und Gateway-Pools](../../../../Docs/NETWORK-ROUTING.md#token-und-gateway-pools) · [Gateway-Koordination](../NovaLoadBalancerService/Content/Coordination/README.md)

## Architektur

Der Gateway-Dienst läuft vollständig in Rust. Der Celestia-Host lädt die Erweiterung über die generische C++-Modulfabrik und stellt Abhängigkeiten über die Adapter des [Rust-SDK](../../../../Source/Rust/README.md) bereit. Dazu gehören die Beschreibung der Erweiterung, KeyForge für Zertifikate und der Firewall-Dienst für die lokale Integration. Es gibt keinen C++-Ersatzbetrieb des Gateways.

- Der öffentliche Eingang wählt anhand der Auth-API-Entscheidung den Pool für Host, Umgebung, Deployment und Shard. Veröffentlichte API-Anfragen können ein Primary oder eine Replika bearbeiten.
- Jeder Gateway prüft die [Veröffentlichung](Source/Rust/src/catalog.rs) und verteilt Anfragen für gemeinsame Dienstnamen auf [zugelassene Instanzen](Source/Rust/src/deployment.rs). Direkte Instanznamen verlangen eine gesonderte Berechtigung. Der [Scheduler](Source/Rust/src/lib.rs) berücksichtigt Gewicht, laufende Aufträge, gemessene Antwortzeiten und Fehler des Ziels.
- [Workload-Abfragen und -Befehle](Source/Rust/src/workload.rs) erfordern eine Freigabe der privaten Auth-API für die jeweilige Aktion und den Shard. Die Revision verhindert das Überschreiben konkurrierender Änderungen. Im Dateimodus verwaltet ein Primary den Zustand. Mit [gemeinsamem PostgreSQL-Speicher](Content/Workload/README.md) kann jedes freigegebene Gateway der Gruppe denselben bestätigten Stand lesen und aktualisieren.
- Die [Provider-Routen](Source/Rust/src/provider.rs) sind privat. Der Gateway prüft den Aufrufer und verwendet ausschließlich Ziele aus der lokalen Liste der Provider-Hosts.
- Für die [lokale Integration](Source/Rust/src/local.rs) aktiviert `CELESTIA_LOCAL_INTEGRATION=1` einen separaten Rust-Listener auf `127.0.0.1:9081`. Nach Freigabe durch den Firewall-Dienst gehen Anfragen unter `/api/v1/` an Loopback-Port 8000, die übrigen an Port 80. Die lokale Zustandsprüfung liegt auf `/_celestia/health`.

## Workload-Listener einrichten

1. `GATEWAY_STATE_DIRECTORY` auf allen Teilnehmern setzen, um den Listener zu aktivieren. Bei `GATEWAY_ROLE=primary` ist dieses Verzeichnis der dauerhafte Speicher. Bei `GATEWAY_ROLE=replica` öffnet der Prozess keinen Workload-Speicher. Den Pfad des Primary ausschließlich dessen Dienstkonto zugänglich machen.

   Für `GATEWAY_ROLE=shared` bleibt der Verzeichniseintrag als Schalter für den Listener gesetzt. Diese Rolle speichert den Zustand in PostgreSQL und verwendet keine lokalen Zustandsdateien. Im Dateimodus antwortet eine Replika auf Workload-Anfragen mit `503 primary_required`. Vor dem Wechsel eines dateibasierten Primary zuerst den alten Schreiber sperren und den letzten Stand sichern.
2. `GATEWAY_CATALOG_ENVIRONMENT`, `GATEWAY_CATALOG_DEPLOYMENT`, `GATEWAY_SHARD` und `GATEWAY_DEFAULT_HOST` auf die [Pool-Konfiguration](../../../Orchestrators/CoreOrchestrator/Content/InfrastructureBoot/deploy/network/gateway-pool.example.json) abstimmen. Der Standardhost ist der erste Prüfhostname des Eingangs. Für veröffentlichte Auth-Routen `GATEWAY_AUTH_PUBLISHED_ROUTING_ENABLED=1` setzen.
3. `GATEWAY_AUTHORITY_URL` auf den privaten HTTPS-Ursprung der Auth-API setzen. `INFRA_AUTHORITY_TOKEN_FILE` enthält die 43-stellige Verifier-Identität. Den Zugang nur für das Dienstkonto freigeben. `GATEWAY_PRIMARY_CATALOG_URL` verweist auf den bestätigten HTTPS-Katalog mit Endung `/catalog`.
4. Standardmäßig bindet der Dienst an `127.0.0.1:8090`. Bei getrennten Eingangsservern die private Adresse mit `GATEWAY_BIND_ADDRESS` und `GATEWAY_PORT` festlegen, die Firewall auf autorisierte Clients beschränken und TLS aktivieren.

Für ein von KeyForge verwaltetes Zertifikat `GATEWAY_TLS_SCOPE=internal` oder `public` und einen exklusiven `GATEWAY_DEFAULT_HOST` konfigurieren. Der Dienst fordert es beim Start mit `certificate.ensure.v1` an. Alternativ `GATEWAY_TLS_CERT_FILE` und `GATEWAY_TLS_KEY_FILE` als PEM bereitstellen und den Scope leer lassen. Der [Listener](Source/Rust/src/transport.rs) akzeptiert bei aktiviertem TLS ausschließlich TLS 1.3. Ungültiges oder unvollständiges Material verhindert den Start. Ohne Scope und ohne Dateien läuft HTTP im Klartext. Diesen Modus auf isolierte lokale Verbindungen begrenzen.

## Routing und Updates

Das [optionale PostgreSQL-Archiv](Content/Routing/README.md) stellt das freigegebene Inventar vor dem Start lokal bereit. Die aktuelle Freigabe für den Betrieb bleibt Aufgabe der Registry.

`GATEWAY_INSTANCE_ROUTES_FILE` enthält die freigegebenen Ziele und die gemeinsamen Namen unter `shared_routes`. Ein Hintergrundprozess liest für diese Routen `/routing/eligibility`. Erst eine gültige Freigabe lässt das Ziel am Verkehr teilnehmen. Ein Update-Hinweis in RabbitMQ allein genügt dafür nicht.

Ohne eigene Leserliste nutzt der Gateway den Ursprung des Primary-Katalogs. Für mehrere [Registry-Lesekopien](../../../Orchestrators/CoreOrchestrator/Content/InfrastructureBoot/deploy/celestia/SERVER-REGISTRY.md) bis zu acht verschiedene HTTPS-Ursprünge ohne Pfad oder Leerzeichen angeben.

```sh
export GATEWAY_ROUTING_READERS=https://registry-a.internal,https://registry-b.internal
export GATEWAY_ROUTING_REQUIRE_REVISION=1
```

Der Gateway wechselt die Leser ab. Pro Aktualisierung versucht er höchstens zwei Ziele und bevorzugt für den zweiten Versuch die zuletzt funktionierende Kopie. Bei mehreren Lesern erhält jeder Versuch höchstens die Hälfte des Zeitbudgets. Die Leserliste verlangt versionierte Antworten. Bei ungültigen oder abgelaufenen Freigaben sperrt der Gateway betroffene Routen, bis wieder eine gültige Antwort vorliegt.

| Einstellung | Vorgabe | Bedeutung |
| --- | ---: | --- |
| `GATEWAY_ROUTING_REFRESH_MS` | 250 | Abstand zwischen Aktualisierungen |
| `GATEWAY_ROUTING_TIMEOUT_MS` | 1000 | Gesamtbudget für einen Abruf |
| `GATEWAY_ROUTING_MAX_AGE_MS` | 1500 | Höchstalter, mindestens Intervall plus Zeitbudget. Die Frist der Registry gilt zusätzlich. |
| `GATEWAY_ROUTING_MAX_INFLIGHT` | 64 | Parallele Aufträge je Dienstziel |

## Lastgrenzen und Status

| Einstellung | Vorgabe | Wirkung |
| --- | ---: | --- |
| `GATEWAY_WORKLOAD_CONNECTIONS` | 4 je gemeinsamem Gateway | 1 bis 32 Datenbankverbindungen für Aufträge plus eine eigene Prüfverbindung |
| `GATEWAY_HTTP_THREADS` | automatisch 2 bis 16 | 2 bis 64 Tokio-Threads für Netzwerk und Anfragen |
| `GATEWAY_HTTP_MAX_WORKERS` | 64 | 8 bis 256 gleichzeitig bearbeitete Anfragen |
| `GATEWAY_HTTP_PENDING_CONNECTIONS` | 128 | 1 bis 1024 zusätzliche Verbindungsplätze über die Workerzahl hinaus |
| `GATEWAY_HTTP_KEEP_ALIVE_SECONDS` | 2 | 1 bis 5 Sekunden für HTTP-Header einschließlich der ersten Anfrage |

Der Listener begrenzt Handshake und Body jeweils auf vier Sekunden. Eine Verbindung erlaubt bis zu 100 Anfragen, jeweils höchstens 64 Header mit insgesamt 8 KiB und einen Body bis 16 KiB. Bei voller Verbindungskapazität schließt er weitere Sockets sofort. Wartet eine vollständige Anfrage länger als 250 ms auf einen freien Platz, folgt HTTP 503. Nach 120 Sekunden Verbindungsdauer oder beim Stoppen bleiben laufenden HTTP-Antworten bis zu 30 Sekunden.

Die [adaptive Begrenzung](../../../../Source/Rust/Admission/src/lib.rs) ist optional. Erst nach der ersten Veröffentlichung durch den [Koordinator](../NovaLoadBalancerService/Content/Coordination/README.md) die Variablen `NOVA_GATEWAY_CLUSTER` und `NOVA_GATEWAY_POLICY_FILE` setzen. Die Datei enthält die geprüften Grenzen des Pools. Der lokale Höchstwert bleibt verbindlich. Die Wahl des Koordinators ist unabhängig vom Speicherverfahren der Workload-Gruppe und von der MeshCore-Wahl.

- `GET /gateway/v1/status` meldet die Bereitschaft des Listeners. Mit gesetztem Shard enthalten die Antwortheader Rolle, Umgebung, Deployment und Shard. Bei gemeinsamen Routen erscheinen zusätzlich Zähler für Auswahl, fehlende Ziele, Fehler und Aktualisierungen. Die Freigabe jedes einzelnen Ziels separat überwachen.
- Der Celestia-Dienststatus zeigt Wahlperiode, Richtlinienrevision, belegte und erlaubte Plätze, Ablehnungen und den Zustand der letzten Aktualisierung. Bei fehlerhafter Aktualisierung bleibt die letzte geprüfte Richtlinie aktiv.
- `GET /gateway/v1/schema` liefert die Anforderungs- und Antwortschemas für Workload-Abfragen und -Befehle.

## Build und Tests

Für den Celestia-Build `-DNOVA_RUST_SERVICES=ON` setzen und `novagatewayservice` in die Auswahl der Shipping-Erweiterungen aufnehmen. [NovaRust.cmake](../../../../Source/Rust/NovaRust.cmake) baut die Rust-Bibliothek mit dem eingecheckten Lockfile und verknüpft sie mit der Modulfabrik. Vorab die Abhängigkeiten in den Cargo-Cache laden.

Aus diesem Verzeichnis unter Linux mit Rust ab 1.85, Cargo, CMake, OpenSSL und Python 3 ausführen.

```sh
(
  cd Source/Rust
  cargo fetch --locked
  cargo test --release --locked --lib
)
cmake -S Tests -B /tmp/gateway-tests
cmake --build /tmp/gateway-tests
ctest --test-dir /tmp/gateway-tests --output-on-failure
```

Die Rust-Tests prüfen unter anderem Schema, Revisionen, konkurrierende Schreibzugriffe und Zielauswahl. Das [CMake-Testprojekt](Tests/CMakeLists.txt) baut mit Cargo den [Rust-Testhost](Source/Rust/src/bin/gateway_test_host.rs) für die HTTP- und TLS-Integration. Die Abnahme mit echten Standorten, Schlüsselrotation und Produktionslast bleibt separat erforderlich.

Der [Test des installierten Dienstes](Tests/InstalledGatewayTests.py) startet den eigentlichen Celestia-Daemon und prüft das Zusammenspiel der Rust-Extension mit KeyForge und der Firewall. Die [SDK-Anleitung](../../../../Source/Rust/README.md#verträglichkeit-und-tests) beschreibt die isolierte Testumgebung.

Die beiden [PostgreSQL-Tests](Tests/SharedWorkloadTests.py) mit `-DNOVA_GATEWAY_POSTGRES_TESTS=ON` beim Konfigurieren aktivieren. Als unprivilegierter Benutzer `initdb`, `pg_ctl`, `psql` und `openssl` über den Suchpfad bereitstellen. Die Tests erzeugen temporäre Datenbanken, Zertifikate und Dienstkonten. Ein zusätzlicher [Ausfalltest mit dem Rust-Eingang](Tests/SharedIngressTests.py) verwendet denselben Testhost und die beiden Artefakte des [Linux-Tests](../NovaLoadBalancerService/README.md#linux-test-im-repository).

```sh
python3 -B Tests/SharedIngressTests.py /tmp/gateway-tests/rust/release/gateway_test_host \
  "$(command -v openssl)" NovaGatewayService.json "$INGRESS_HOST" "$INGRESS_LIBRARY"
```
