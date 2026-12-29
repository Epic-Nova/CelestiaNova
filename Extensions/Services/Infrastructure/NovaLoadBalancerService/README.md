# Gateway-Pool mit Rust und TLS 1.3

[Projektübersicht](../../../../Docs/Zusammenfassung/UEBERSICHT.md) · [Rust-SDK](../../../../Source/Rust/README.md) · [Server Registry](../../../Orchestrators/CoreOrchestrator/Content/InfrastructureBoot/deploy/celestia/SERVER-REGISTRY.md) · [Konfigurationsbeispiel](../../../Orchestrators/CoreOrchestrator/Content/InfrastructureBoot/deploy/network/gateway-pool.example.json)

## Zwei Ebenen der Verteilung

Der mehrthreadige Rust-Dienst nimmt HTTPS-Anfragen an. Für jeden autorisierten Kontext kennt er genau einen Gateway-Primary und optional mehrere Replikas. Alle dürfen veröffentlichte API-Routen bedienen. `/gateway/v1/query` und `/gateway/v1/command` verwenden die bestehende Workload-Authentifizierung und gehen nur an den Primary der Standardgruppe. Dort liegt der lokale Workload-Zustand. Eine Replika gibt dafür `503 primary_required` zurück. Ein Wechsel dieses Primary erfordert das Sperren des bisherigen Schreibers, die geprüfte Übernahme seines Zustands und eine neue Pool-Konfiguration. Diese Rolle ist unabhängig vom gewählten Celestia-Primary der Server Registry.

Der [native Gateway-Dienst](../NovaGatewayService/Source/WorkloadGatewayRuntime.cpp) prüft zusätzlich seine eigene Veröffentlichung und Autorisierung. Er verteilt Anfragen für gemeinsame Dienstnamen mit dem [Rust-Scheduler](../NovaGatewayService/Source/Rust/src/lib.rs) auf die freigegebenen Dienstinstanzen. Pro Instanz zählen Gewicht, belegte Plätze, geglättete Antwortzeit und aufeinanderfolgende Fehler. Die private Route einer einzelnen Instanz verlangt weiterhin `gateway_bypass`. Die existierenden nativen Workload-, Katalog- und Provider-Handler bleiben C++.

## Aufbau

1. Mit CMake ab 3.19, OpenSSL 3, Cargo und Rust ab 1.85 bauen. Vorab die im Lockfile festgelegten Abhängigkeiten per `cargo fetch --locked` im Verzeichnis `Source/Rust` dieser Extension bereitstellen. Für den MeshCore-Build unter Linux zusätzlich libcurl ab 7.84 mit TLS und asynchronem DNS installieren.
2. `-DNOVA_SHIPPING_EXTENSIONS="novaloadbalancerservice;novagatewayservice" -DNOVA_RUST_SERVICES=ON -DNOVA_GATEWAY_RUST=ON` setzen. Die Komponente `CelestiaRuntime` installieren. Der Rollenbau unterstützt `ingress`, `gateway`, `fleet` und `packages`. Beim Build gegen eine neuere OpenSSL-3-Version als im Zielimage die [Hinweise zur Laufzeitbibliothek](../../../Orchestrators/CoreOrchestrator/Content/InfrastructureBoot/README.md) beachten. Auf einem bestätigten, schreibgeschützten Installationsbaum als unprivilegierter Nutzer starten. Den zeitkritischen Eingang und die privaten Gateway-Prozesse auf getrennten Adressen betreiben.
3. Pro Gateway den privaten [TLS-Listener](../../../Orchestrators/CoreOrchestrator/Content/InfrastructureBoot/deploy/network/README.md) einrichten. `GATEWAY_ROLE=primary` oder `replica`, `GATEWAY_SHARD`, `GATEWAY_CATALOG_ENVIRONMENT` und `GATEWAY_CATALOG_DEPLOYMENT` passend zur Gruppe setzen. `GATEWAY_DEFAULT_HOST` und `CELESTIA_GATEWAY_PROBE_HOST` müssen zum ersten Namen aus `hosts` passen. Im Beispiel ist das `gateway.api.epicnova.net`. `GATEWAY_AUTH_PUBLISHED_ROUTING_ENABLED=1` und für den Registry-Betrieb `GATEWAY_ROUTING_REQUIRE_REVISION=1` setzen. Alle gemeinsamen API-Namen als `shared_routes` mit konkreten privaten Zielen eintragen. `GATEWAY_AUTHORITY_URL` ist der geprüfte HTTPS-Ursprung der Auth-API. Direkten Zugriff auf die Gateway-Ports per Firewall auf die vertrauenswürdigen Proxies und Prüfer beschränken.
4. Das Beispiel als `/etc/ingress/pool.json` anpassen. `id` und `host_id` müssen den freigegebenen Einträgen für `novagatewayservice` entsprechen. `origin` verwendet die interne HTTPS-Adresse mit gültigem Zertifikat und ohne Pfad. Der erste Name aus `hosts` ist der HTTP-Host der gemeinsamen Prüfroutine über `/gateway/v1/status`. Der erste Host muss in einer Standardgruppe erreichbar sein. Eine öffentliche Adresse kann je nach Token mehrere Gruppen erreichen. Die Kombination aus Host, Umgebung, Deployment und Shard muss eindeutig sein. Pro Host höchstens eine Standardgruppe für anonyme Anfragen.
5. Als `snapshot` die lokale, laufend erneuerte Datei `snapshot.json` des Celestia-Primary oder `replica.json` einer [MeshCore-Kopie](../../../Core/MeshCore/README-SYNC.md) freigeben. Pro Umgebung und Deployment eine eigene Kopie. Nur ein dediziertes Verzeichnis mit freigegebenen Daten schreibgeschützt einbinden. Bei atomarem Austausch den Ordner mounten. Alle privaten Pfade müssen absolut sein. Konfiguration, Schlüssel, Verifier-Token und Snapshots gehören der Dienst-UID, ohne Links, Modus `0600`. Niemals den gesamten KeyForge-Speicher in den Proxy einbinden.
6. `ca` enthält die Vertrauenskette für private Ziele und Verifier. `verifier_token_file` enthält die bei der Auth-API registrierte 43-stellige Verifier-Identität. Ein Blattzertifikat mit SAN für alle Eingangsnamen und zugehörigen Schlüssel über `certificate` und `key` bereitstellen. Alternativ beide Felder entfernen und über den geladenen KeyForge-Provider mit `NOVA_INGRESS_TLS_HOST` gleich dem ersten Namen sowie `NOVA_INGRESS_TLS_SCOPE=internal` oder `public` beschaffen. Vor dem Start die SANs prüfen. Bei Rotation die Eingänge einzeln ersetzen.
7. `NOVA_INGRESS_CONFIG=/etc/ingress/pool.json bin/CelestiaNova --service-mode --load-extension novaloadbalancerservice` ausführen. Ohne Konfigurationsvariable startet kein Listener. Für Docker gibt es ein separates [Compose-Profil](../../../Orchestrators/CoreOrchestrator/Content/InfrastructureBoot/deploy/gateway-pool.compose.yaml) mit `listener-ca.pem` für die Zustandsprüfung. Mit `docker compose -f deploy/gateway-pool.compose.yaml config` zuerst die Werte prüfen. Port 443 nur am Eingang öffentlich binden. Für mehrere Eingänge unabhängige Instanzen mit derselben freigegebenen Gruppenkonfiguration hinter einer verfügbaren L4-Verteilung betreiben.

## Authentifizierung und Updates

[Token-Ausstellung und Routing](../../../../Docs/NETWORK-ROUTING.md#token-und-gateway-pools) laufen über die private Auth-API. Der Proxy akzeptiert ausschließlich TLS 1.3 und HTTP/1.1 mit passendem SNI und Host. Er entfernt unter anderem weitergereichte Proxy- und interne Autorisierungsheader. Der Verifier sieht das Bearer-Token und die eigene Gateway-Identität. Eine fehlende oder unzulässige Entscheidung hat keinen Rückfall auf die öffentliche Standardgruppe. Interne Schlüssel und Hostinventare bleiben außerhalb der Antworten.

Die [Host-Ereignisse](../../../../Tools/DeploymentKit/fleet_traffic.py) melden Vorbereitung, Aktivierung und Ablösung. Das Gateway reagiert auf die daraus abgeleiteten Freigaben. Der RabbitMQ-Hinweis allein kann kein Ziel aktivieren. Der Eingang liest seinen lokalen Stand alle 200 ms, MeshCore aktualisiert Replikas separat. Zusätzlich prüft der Eingang jeden Prozess alle 750 ms nach Abschluss der vorherigen Prüfung. HTTP 200, Schema 1, Bereitschaft sowie Rolle, Umgebung, Deployment und Shard müssen passen. Die Versionsprüfung sperrt zurückliegende Revisionen im laufenden Prozess. Die dauerhafte Sicherung der Revision liegt bei der Registry. Ein Snapshot gilt höchstens 15 Sekunden. Ungültige Kopien, neue Ziele ohne Bestätigung und abgelaufene Einträge sind gesperrt. Bei Replikas sinkt das Gewicht nach Freigabe des Nachfolgers. Bis zur Auslauffrist kann ein gesunder Vorgänger bei dessen Ausfall wieder übernehmen. Ein ersetzter Primary bleibt für neue Aufträge gesperrt, damit zwei Schreiber ausgeschlossen sind. Die Betriebsgrenze der Altversion wird zusätzlich durch den Host geprüft.

Für die Verteilung **innerhalb** des Gateway aktualisiert ein eigener Worker `/routing/eligibility`. Die Standardwerte sind `GATEWAY_ROUTING_REFRESH_MS=250`, `GATEWAY_ROUTING_TIMEOUT_MS=1000`, `GATEWAY_ROUTING_MAX_AGE_MS=1500` und `GATEWAY_ROUTING_MAX_INFLIGHT=64`. Bei hoher Netzlaufzeit möglichst die lokale bestätigte Kopie nutzen. Ein Fehler schließt die betroffenen Routen bis zur nächsten gültigen Antwort. Das Gewicht neuer Dienste steigt über 30 Sekunden, wenn die betreffende Rolle einen parallelen Betrieb zulässt.

## Auslastung und Grenzen

- Der Eingang limitiert offene Verbindungen und parallele Aufträge pro Ziel. Er bevorzugt die erwartete kürzeste Bearbeitungszeit anhand der belegten Plätze und der geglätteten Latenz, gewichtet mit der Freigabe. Jede 32. Auswahl prüft auch freie, bisher langsame Ziele. Fehler lösen eine Pause von 1 bis 16 Sekunden aus. Keine automatische Wiederholung von Schreibzugriffen.
- `timeout_ms` umfasst Anfrage, Verifikation und Antwort. Begrenzung auf 16 KiB Anfrage und 2 MiB Antwort, keine WebSockets oder Streaming-Routen. Große Downloads, JMAP und Maildaten gehören auf eigene Listener. Der gemeinsame HTTPS-Verifier liegt für private Anfragen auf dem kritischen Pfad und muss selbst redundant, mit kurzen Wegen und Zugriff auf dieselben Schlüssel und Sitzungsdaten betrieben werden.
- Für den Celestia-Status reicht pro Gruppe mindestens ein erreichbares freigegebenes Ziel. Die Sperre einer einzelnen Replika lässt die übrigen Ziele verfügbar. Die Schreibberechtigung bleibt beim Primary. Im Celestia-Status stehen Bereitschaft, aktive Anfragen, zugelassene und fehlgeschlagene Anfragen sowie die höchste geglättete Latenz. Am internen Gateway liefert `/gateway/v1/status` zusätzlich Routingzähler. Im Staging p50, p95, p99, Fehlerquote, belegte Plätze, Alter der Revision und Verifier-Laufzeit je Standort messen. Bei Überlast keine weiteren Replikas aktivieren, bis Prüfer, Datenbank und Redis genügend Reserve haben.
- Vor der Freigabe einzelne Gateways, Verifier und Primaries separat ausfallen lassen. Die lokale Integration prüft den Parallelbetrieb und gezieltes Sperren, liefert keine garantierte Produktionskapazität. Bei Fehlern den Eingang aus der L4-Verteilung nehmen, vorherigen geprüften Build und konsistente Konfiguration wiederherstellen. Keine Wahlperiode zurückdrehen.

[Lokaler Latenzvergleich und Überlasttest](../../../Orchestrators/CoreOrchestrator/Content/InfrastructureBoot/benchmarks/GATEWAY-BENCHMARK.md)

## Linux-Test im Repository

Aus dem Projektstamm nach dem Shipping-Build, mit dem ausführbaren Testhost aus `NovaGatewayService/Tests` und OpenSSL im Pfad ausführen.

```sh
service=Extensions/Services/Infrastructure/NovaLoadBalancerService
c++ -std=c++17 -I Source/Public "$service/Tests/IngressHost.cpp" -ldl -o /tmp/nova-ingress-test
LD_LIBRARY_PATH="$PWD/Binaries/Libraries" python3 "$service/Tests/test_ingress.py" \
  /tmp/nova-ingress-test "$PWD/Binaries/Libraries/libNovaLoadBalancerService-Production.so" \
  build/gateway-tests/WorkloadGatewayHttpTestHost
```

## Integration mit der Auth-API

Den [gemeinsamen Test](Tests/test_auth_exchange.py) mit einem separaten Checkout der Auth-API auf `feature/gateway-token-context` ausführen. Er benötigt die Composer-Abhängigkeiten, PHP 8.4 mit SQLite, Redis, OpenSSL und dieselben nativen Testprogramme wie oben. Bei Bedarf `PHP` und `REDIS_SERVER` auf die absoluten Pfade der Programme setzen. Die [PHP-Testumgebung](Tests/AuthKernelFixture.php) nutzt einen eigenen privaten Ordner, eine SQLite-Datenbank im Speicher, einen Unix-Socket für Redis und temporäre Anmeldedaten.

```sh
LD_LIBRARY_PATH="$PWD/Binaries/Libraries" python3 -B "$service/Tests/test_auth_exchange.py" \
  /tmp/nova-ingress-test "$PWD/Binaries/Libraries/libNovaLoadBalancerService-Production.so" \
  build/gateway-tests/WorkloadGatewayHttpTestHost ../Auth-API
```

Ein lokaler TLS-Adapter übergibt die Anfragen an den Laravel-HTTP-Kernel. Der Test veröffentlicht die Endpunkte, tauscht ein Account-Token gegen beide Varianten und überprüft Widerruf sowie die Isolation von zwei Gruppen. Fällt die Zielgruppe aus, darf der Bearer auch bei erreichbarer Standardgruppe keinen Zugriff erhalten. Die externe Lastverteilung, PHP-FPM und echte Standortlatenzen sind separat abzunehmen.
