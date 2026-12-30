# Gateway-Pool mit Rust und TLS 1.3

[Gemeinsame ValveCore-Limits](../../../../Source/Rust/ValveCluster/README.md) · [Netzwerksteuerung per mTLS](../../../Orchestrators/CoreOrchestrator/Content/InfrastructureBoot/deploy/celestia/MESH-CONTROL.md)

[Regionen, ValveCore, PROXY-Protokoll und VPN-Seiten](../../../../Docs/REGIONALES-ROUTING.md) · [Limits pro Endpunkt](../../../Core/ValveCore/README.md) · [Betriebsdiagramm](../../../../Docs/Abbildungen/regionales-routing.png)

[Projektübersicht](../../../../Docs/Zusammenfassung/UEBERSICHT.md) · [Rust-SDK](../../../../Source/Rust/README.md) · [Server Registry](../../../Orchestrators/CoreOrchestrator/Content/InfrastructureBoot/deploy/celestia/SERVER-REGISTRY.md) · [Konfigurationsbeispiel](../../../Orchestrators/CoreOrchestrator/Content/InfrastructureBoot/deploy/network/gateway-pool.example.json)

[Diagramm mit zwei Eingängen](../../../../Docs/Abbildungen/gateway-routing.png) · [L4-Verteilung mit HAProxy](../../../Orchestrators/CoreOrchestrator/Content/InfrastructureBoot/deploy/network/ingress-ha/README.md) · [PostgreSQL und Mehrheitswahl](Content/Coordination/README.md) · [Compose-Profile](../../../Orchestrators/CoreOrchestrator/Content/InfrastructureBoot/deploy/REGISTRY-DEPLOYMENT.md)

## Zwei Ebenen der Verteilung

Der mehrthreadige Rust-Dienst nimmt HTTPS-Anfragen an. Jedes freigegebene Gateway der gewählten Gruppe kann veröffentlichte API-Routen bedienen. Für `/gateway/v1/query` und `/gateway/v1/command` gilt die Workload-Authentifizierung der Standardgruppe. Die Speicherung der Workload-Konfiguration bestimmt, welche Mitglieder diese beiden Routen bedienen dürfen.

| Speicher | Konfiguration im Eingang | Verhalten bei Ausfall eines Gateways |
| --- | --- | --- |
| Lokale Dateien | `workload_cluster` weglassen. Genau ein Ziel hat `"primary": true`. | Die Replikas bedienen weiterhin veröffentlichte APIs. Bei Ausfall des Primary liefern die Workload-Routen HTTP 503. Für den Wechsel den bisherigen Schreiber sperren, den Zustand geprüft übertragen und den Pool neu konfigurieren. |
| Gemeinsames PostgreSQL | Pro Gruppe einen eindeutigen `workload_cluster` setzen. Alle Ziele haben `"primary": false`. | Der Eingang verteilt neue Workload-Aufträge auf die übrigen gesunden Mitglieder. PostgreSQL prüft die erwartete Revision. Bei einem unklaren Schreibausgang den Stand per Query abgleichen, bevor ein weiterer Auftrag erteilt wird. |

Die Wahl des Celestia-Primary der Server Registry und die Wahl des Koordinators für Lastgrenzen bleiben unabhängig vom Speicherverfahren.

Der [native Gateway-Dienst](../NovaGatewayService/README.md) prüft zusätzlich seine eigene Veröffentlichung und Autorisierung. Er verteilt Anfragen für gemeinsame Dienstnamen mit dem [Rust-Scheduler](../NovaGatewayService/Source/Rust/src/lib.rs) auf die freigegebenen Dienstinstanzen. Pro Instanz zählen Gewicht, belegte Plätze, geglättete Antwortzeit und aufeinanderfolgende Fehler. Die private Route einer einzelnen Instanz verlangt weiterhin `gateway_bypass`. Workloads, Katalog, Provider, ausgehendes HTTPS und der lokale Entwicklungsproxy laufen ebenfalls in Rust. Die gemeinsame Modulfabrik verbindet das Rust-SDK mit dem Celestia-Host.

## Aufbau

1. Mit CMake ab 3.19, OpenSSL 3, Cargo und Rust ab 1.85 bauen. Vorab die im Lockfile festgelegten Abhängigkeiten per `cargo fetch --locked` im jeweiligen Verzeichnis `Source/Rust` beider Extensions bereitstellen. Für den MeshCore-Build unter Linux zusätzlich libcurl ab 7.84 mit TLS und asynchronem DNS installieren.
2. `-DNOVA_SHIPPING_EXTENSIONS="novaloadbalancerservice;novagatewayservice" -DNOVA_RUST_SERVICES=ON` setzen. Die Komponente `CelestiaRuntime` installieren. Der Rollenbau unterstützt `ingress`, `gateway`, `fleet` und `packages`. Beim Build gegen eine neuere OpenSSL-3-Version als im Zielimage die [Hinweise zur Laufzeitbibliothek](../../../Orchestrators/CoreOrchestrator/Content/InfrastructureBoot/README.md) beachten. Auf einem bestätigten, schreibgeschützten Installationsbaum als unprivilegierter Nutzer starten. Den zeitkritischen Eingang und die privaten Gateway-Prozesse auf getrennten Adressen betreiben.
3. Pro Gateway den privaten [TLS-Listener](../../../Orchestrators/CoreOrchestrator/Content/InfrastructureBoot/deploy/network/README.md) einrichten. `GATEWAY_ROLE` (`primary`, `replica` oder `shared`), `GATEWAY_SHARD`, `GATEWAY_CATALOG_ENVIRONMENT` und `GATEWAY_CATALOG_DEPLOYMENT` passend zur Gruppe setzen. `GATEWAY_DEFAULT_HOST` und `CELESTIA_GATEWAY_PROBE_HOST` müssen zum ersten Namen aus `hosts` passen. Im Beispiel ist das `gateway.api.epicnova.net`. `GATEWAY_AUTH_PUBLISHED_ROUTING_ENABLED=1` und für den Registry-Betrieb `GATEWAY_ROUTING_REQUIRE_REVISION=1` setzen. Alle gemeinsamen API-Namen als `shared_routes` mit konkreten privaten Zielen eintragen. `GATEWAY_AUTHORITY_URL` ist der geprüfte HTTPS-Ursprung der Auth-API. Direkten Zugriff auf die Gateway-Ports per Firewall auf die vertrauenswürdigen Proxies und Prüfer beschränken.
4. Das Beispiel als `/etc/ingress/pool.json` anpassen. `id` und `host_id` müssen den freigegebenen Einträgen für `novagatewayservice` entsprechen. `origin` verwendet die interne HTTPS-Adresse mit gültigem Zertifikat und ohne Pfad. Der erste Name aus `hosts` ist der HTTP-Host der gemeinsamen Prüfroutine über `/gateway/v1/status`. Der erste Host muss in einer Standardgruppe erreichbar sein. Eine öffentliche Adresse kann je nach Token mehrere Gruppen erreichen. Die Kombination aus Host, Umgebung, Deployment und Shard muss eindeutig sein. Pro Host höchstens eine Standardgruppe für anonyme Anfragen.
5. Als `snapshot` die lokale, laufend erneuerte Datei `snapshot.json` des Celestia-Primary oder `replica.json` einer [MeshCore-Kopie](../../../Core/MeshCore/README-SYNC.md) freigeben. Pro Umgebung und Deployment eine eigene Kopie. Nur ein dediziertes Verzeichnis mit freigegebenen Daten schreibgeschützt einbinden. Bei atomarem Austausch den Ordner mounten. Alle privaten Pfade müssen absolut sein. Konfiguration, Schlüssel, Verifier-Token und Snapshots gehören der Dienst-UID, ohne Links, Modus `0600`. Niemals den gesamten KeyForge-Speicher in den Proxy einbinden.
6. `ca` enthält die Vertrauenskette für private Ziele und Verifier. `verifier_token_file` enthält die bei der Auth-API registrierte 43-stellige Verifier-Identität. Ein Blattzertifikat mit SAN für alle Eingangsnamen und zugehörigen Schlüssel über `certificate` und `key` bereitstellen. Alternativ beide Felder entfernen und über den geladenen KeyForge-Provider mit `NOVA_INGRESS_TLS_HOST` gleich dem ersten Namen sowie `NOVA_INGRESS_TLS_SCOPE=internal` oder `public` beschaffen. Vor dem Start die SANs prüfen. Bei Rotation die Eingänge einzeln ersetzen.
7. `NOVA_INGRESS_CONFIG=/etc/ingress/pool.json bin/CelestiaNova --service-mode --load-extension novaloadbalancerservice` ausführen. Ohne Konfigurationsvariable startet kein Listener. Für Docker gibt es ein separates [Compose-Profil](../../../Orchestrators/CoreOrchestrator/Content/InfrastructureBoot/deploy/gateway-pool.compose.yaml) mit `listener-ca.pem` für die Zustandsprüfung. Mit `docker compose -f deploy/gateway-pool.compose.yaml config` zuerst die Werte prüfen. Port 443 nur am Eingang öffentlich binden. Für mehrere Eingänge unabhängige Instanzen mit derselben freigegebenen Gruppenkonfiguration hinter einer verfügbaren L4-Verteilung betreiben.

### Gemeinsame Workload-Konfiguration

Für eine Gruppe mit mehreren Gateways zuerst den [PostgreSQL-Zugang der Gateways](../NovaGatewayService/README.md) und die Verfügbarkeit des Datenbankservers prüfen. In der betroffenen Gruppe unter `groups` das Feld `"workload_cluster": "live-eu"` ergänzen. Der Name umfasst 1 bis 63 Zeichen, beginnt mit Kleinbuchstabe oder Ziffer und erlaubt danach zusätzlich Punkt und Bindestrich. Er darf in der gesamten Konfiguration nur einmal vorkommen. Für andere Umgebungen und Deployments getrennte Clusterkennungen und Datenbankzugänge verwenden. Die Wahl der Richtlinien für Lastgrenzen hat einen eigenen Geltungsbereich.

Die zugehörigen Ziele in `targets` müssen alle `"primary": false` setzen. In der Server Registry pro Instanz beispielsweise `"gateway": {"role":"shared","shard":"core","workload_cluster":"live-eu"}` angeben. Eine leere Gruppe, ein explizites `null` für den Clusternamen und gemischte Betriebsarten verhindern den Start.

Die Statusprüfung verlangt die Rolle `shared` und genau einmal `X-Nova-Workload-Cluster` mit der konfigurierten Kennung. Im Dateibetrieb muss der Header fehlen. Vom Client eingesandte Werte werden immer entfernt. Für Workload-Routen im gemeinsamen Modus setzt der Eingang selbst die erwartete Kennung. Das Gateway kann dadurch auch beim Wechsel der Instanz zwischen zwei Prüfungen eine falsche Speicherzuordnung ablehnen. Andere Routen erhalten keinen solchen Header. Der Datenbankzugang bleibt auf die Gateways beschränkt.

Für Workload-Aufträge braucht der Eingang zusätzlich genau einen Header `X-Nova-Workload-Ready: 1` in der letzten erfolgreichen Statusantwort. Die Freigabe gilt höchstens vier Sekunden. Fehlt diese Bestätigung, ist die Datenbank nicht erreichbar oder meldet ein Gateway einen Schreibfehler, bleiben die übrigen API-Routen dieses Gateways weiterhin nutzbar. Für Workload-Fehler gibt es eine eigene Wartezeit. Fehlt allen Mitgliedern die Freigabe, erhält der Aufrufer für die Workload-Routen HTTP 503. Eine abweichende Clusterkennung sperrt das gesamte Ziel.

`POST /gateway/v1/query` und `POST /gateway/v1/command` gehören zum ersten Eintrag der globalen Liste `hosts`. Bei einem Transportfehler auf der gemeinsamen Leseroute darf der Eingang innerhalb desselben Zeitlimits einen anderen freigegebenen Gateway einmal versuchen. Eine HTTP-Antwort, ein Schreibbefehl oder ein abgelaufenes Zeitbudget schließt den zweiten Versuch aus. Fehler und Wartezeiten des gemeinsamen Speichers senken die adaptive Obergrenze für normale APIs nicht. Die globalen Kapazitätsgrenzen gelten weiterhin.

Nach dem 30-Sekunden-Übergang bleibt der noch freigegebene Vorgänger als Reserve für gemeinsame Workload-Aufträge verfügbar, falls der Nachfolger den Datenbankzugang verliert. Snapshot, Beobachtung und eigener Datenbankzugang müssen gültig sein. Die im Inventar gesetzte Frist und ein früherer Entzug gelten immer. [Einrichtung, Migration und Störungen](../NovaGatewayService/Content/Workload/README.md)

## Authentifizierung und Updates

[Token-Ausstellung und Routing](../../../../Docs/NETWORK-ROUTING.md#token-und-gateway-pools) laufen über die private Auth-API. Der Proxy akzeptiert ausschließlich TLS 1.3 und HTTP/1.1 mit passendem SNI und Host. Er entfernt unter anderem weitergereichte Proxy- und interne Autorisierungsheader. Der Verifier sieht das Bearer-Token und die eigene Gateway-Identität. Eine fehlende oder unzulässige Entscheidung hat keinen Rückfall auf die öffentliche Standardgruppe. Interne Schlüssel und Hostinventare bleiben außerhalb der Antworten.

Die [Host-Ereignisse](../../../../Tools/DeploymentKit/fleet_traffic.py) melden Vorbereitung, Aktivierung und Ablösung. Das Gateway reagiert auf die daraus abgeleiteten Freigaben. Der RabbitMQ-Hinweis allein kann kein Ziel aktivieren. Unter Linux meldet inotify den Austausch der Datei im eingebundenen Verzeichnis. Der Worker fasst Änderungen über 5 ms zusammen und prüft zusätzlich nach spätestens 200 ms Wartezeit. MeshCore aktualisiert Replikas separat. Zusätzlich prüft der Eingang jeden Prozess alle 750 ms nach Abschluss der vorherigen Prüfung. HTTP 200, Schema 1, Bereitschaft sowie Rolle, Umgebung, Deployment und Shard müssen passen. Die Versionsprüfung sperrt zurückliegende Revisionen im laufenden Prozess. Die dauerhafte Sicherung der Revision liegt bei der Registry. Ein Snapshot gilt höchstens 15 Sekunden. Ungültige Kopien, neue Ziele ohne Bestätigung und abgelaufene Einträge sind gesperrt. Bei Replikas und Gateways mit gemeinsamem Speicher sinkt das Gewicht nach Freigabe des Nachfolgers. Bis zur Auslauffrist kann ein gesunder Vorgänger bei dessen Ausfall wieder übernehmen. Ein ersetzter Primary mit lokalem Speicher bleibt für neue Aufträge gesperrt, damit zwei Schreiber ausgeschlossen sind. Die Betriebsgrenze der Altversion wird zusätzlich durch den Host geprüft.

Für die Verteilung **innerhalb** des Gateway aktualisiert ein eigener Worker `/routing/eligibility`. Die Standardwerte sind `GATEWAY_ROUTING_REFRESH_MS=250`, `GATEWAY_ROUTING_TIMEOUT_MS=1000`, `GATEWAY_ROUTING_MAX_AGE_MS=1500` und `GATEWAY_ROUTING_MAX_INFLIGHT=64`. Bei hoher Netzlaufzeit möglichst die lokale bestätigte Kopie nutzen. Ein Fehler schließt die betroffenen Routen bis zur nächsten gültigen Antwort. Das Gewicht neuer Dienste steigt über 30 Sekunden, wenn die betreffende Rolle einen parallelen Betrieb zulässt.

### Mehrere Prüfstellen

Im [Beispiel](../../../Orchestrators/CoreOrchestrator/Content/InfrastructureBoot/deploy/network/gateway-pool.example.json) neben `verifier` optional `"verifier_replicas": ["https://auth-b.internal", "https://auth-c.internal"]` und `"verifier_timeout_ms": 250` eintragen. Bis zu sieben weitere HTTPS-Ursprünge sind möglich. Sie benötigen dieselben Freigaben, Identitäten, Schlüssel und Sitzungsdaten. Keiner darf ein Gateway-Ziel sein. Der Eingang bevorzugt freie Prüfstellen mit kurzer Antwortzeit und fragt bei Transportfehler, Timeout oder HTTP 502, 503 und 504 höchstens eine zweite. Der fehlerhafte Knoten pausiert eine Sekunde. Eine Sperre, HTTP 429 oder eine ungültige Antwort beenden die Prüfung. Keine Wiederholung einer Benutzeraktion. Bei mehreren Prüfstellen ist je Versuch höchstens ein Drittel des Gesamtbudgets zulässig. Die Vorgabe liegt bei diesem Drittel, gedeckelt auf eine Sekunde.

### Steuerung und Lastgrenzen

Auf jedem Eingang nimmt Tokio Verbindungen unabhängig an. `workers` legt beim Start die Größe des Threadpools fest. Warten auf Authentifizierung oder Netzwerk blockiert keinen Thread. Mit `max_connections` und `max_per_target` setzt der Betreiber die harten Grenzen. Bei aktivierter [Wahl](Content/Coordination/README.md) veröffentlicht der Koordinator versionierte Richtlinien für die parallelen Aufträge. Er leitet keine Benutzeranfragen weiter. Die Datenbank enthält die Sollwerte und ihre bestätigte Version. Jeder Prozess hält eine lokale Kopie und lädt sie außerhalb der Anfragebearbeitung. Der zulässige Arbeitsumfang ändert sich im Betrieb. Eine Änderung der Zahl der Tokio-Threads erfordert einen rollierenden Neustart.

Der [lokale Regler](../../../../Source/Rust/Admission/src/lib.rs) beobachtet belegte Plätze, Fehleranteil und Überschreitungen der Zielzeit. Unter Last reduziert er bei gehäuften Problemen die Parallelität auf drei Viertel und erhöht sie bei gesunder Auslastung schrittweise. Ein verspäteter Stand setzt die Grenzen nicht zurück. Bei fehlender gültiger Startdatei im aktivierten Modus bleibt der Listener aus. Ohne Richtlinie gelten die statischen Limits. Zur Abnahme in jedem Netzbereich getrennt messen. Vor Wartung erst den Eingang aus der L4-Verteilung nehmen und die Bearbeitung laufender Anfragen abwarten.

## Auslastung und Grenzen

- Der Eingang limitiert offene Verbindungen und parallele Aufträge pro Ziel. Er bevorzugt die erwartete kürzeste Bearbeitungszeit anhand der belegten Plätze und der geglätteten Latenz, gewichtet mit der Freigabe. Jede 32. Auswahl prüft auch freie, bisher langsame Ziele. Fehler lösen eine Pause von 1 bis 16 Sekunden aus. Keine automatische Wiederholung von Schreibzugriffen.
- `timeout_ms` umfasst Anfrage, Verifikation und Antwort. Begrenzung auf 16 KiB Anfrage und 2 MiB Antwort, keine WebSockets oder Streaming-Routen. Große Downloads, JMAP und Maildaten gehören auf eigene Listener. Der gemeinsame HTTPS-Verifier liegt für private Anfragen auf dem kritischen Pfad und muss selbst redundant, mit kurzen Wegen und Zugriff auf dieselben Schlüssel und Sitzungsdaten betrieben werden.
- Für den Celestia-Status reicht pro Gruppe mindestens ein erreichbares freigegebenes Ziel. Die Sperre einer einzelnen Replika lässt die übrigen Ziele verfügbar. Beim lokalen Dateispeicher bleibt die Schreibberechtigung beim Primary. Im Celestia-Status stehen Bereitschaft, aktive Anfragen, zugelassene und fehlgeschlagene Anfragen sowie die höchste geglättete Latenz. Am internen Gateway liefert `/gateway/v1/status` zusätzlich Routingzähler. Im Staging p50, p95, p99, Fehlerquote, belegte Plätze, Alter der Revision und Verifier-Laufzeit je Standort messen. Bei Überlast keine weiteren Replikas aktivieren, bis Prüfer, Datenbank und Redis genügend Reserve haben.
- Vor der Freigabe einzelne Gateways, Verifier und Primaries separat ausfallen lassen. Die lokale Integration prüft den Parallelbetrieb und gezieltes Sperren, liefert keine garantierte Produktionskapazität. Bei Fehlern den Eingang aus der L4-Verteilung nehmen, vorherigen geprüften Build und konsistente Konfiguration wiederherstellen. Keine Wahlperiode zurückdrehen.

[Lokaler Latenzvergleich und Überlasttest](../../../Orchestrators/CoreOrchestrator/Content/InfrastructureBoot/benchmarks/GATEWAY-BENCHMARK.md)

## Linux-Test im Repository

Aus dem Projektstamm nach dem Shipping-Build, mit dem ausführbaren Testhost aus `NovaGatewayService/Tests` und OpenSSL im Pfad ausführen.

```sh
service=Extensions/Services/Infrastructure/NovaLoadBalancerService
c++ -std=c++17 -I Source/Public -I Source/ThirdParty "$service/Tests/IngressHost.cpp" -L Binaries/Libraries -lNovaCore-Production -ldl -o /tmp/nova-ingress-test
export LD_LIBRARY_PATH="$PWD/Binaries/Libraries"
python3 "$service/Tests/test_ingress.py" \
  /tmp/nova-ingress-test "$PWD/Binaries/Libraries/libNovaLoadBalancerService-Production.so" \
  build/gateway-tests/rust/release/gateway_test_host
```

Mit `python3 -B "$service/Tests/test_update_flow.py" /tmp/nova-ingress-test "$PWD/Binaries/Libraries/libNovaLoadBalancerService-Production.so"` den Wechsel vom Fleet-Ereignis bis zur ersten Antwort des neuen Ziels prüfen. Dazu benötigt Python auch Pika. Der Test verwendet lokale HTTPS-Ziele. Er prüft die Bindung an den Primary im Dateibetrieb und die Übergabe zwischen zwei Gateways im gemeinsamen Modus. Er kontrolliert die Clusterkennung und die Ablaufzeit während eines laufenden Schreibauftrags. Der Test simuliert den Datenbankstatus über die Antwortheader der Testdienste.

## Integration mit der Auth-API

Den [gemeinsamen Test](Tests/test_auth_exchange.py) mit einem separaten Checkout der Auth-API auf `feature/gateway-token-context` ausführen. Er benötigt die Composer-Abhängigkeiten, PHP 8.4 mit SQLite, Redis, OpenSSL und dieselben nativen Testprogramme wie oben. Bei Bedarf `PHP` und `REDIS_SERVER` auf die absoluten Pfade der Programme setzen. Die [PHP-Testumgebung](Tests/AuthKernelFixture.php) nutzt einen eigenen privaten Ordner, eine SQLite-Datenbank im Speicher, einen Unix-Socket für Redis und temporäre Anmeldedaten.

```sh
LD_LIBRARY_PATH="$PWD/Binaries/Libraries" python3 -B "$service/Tests/test_auth_exchange.py" \
  /tmp/nova-ingress-test "$PWD/Binaries/Libraries/libNovaLoadBalancerService-Production.so" \
  build/gateway-tests/rust/release/gateway_test_host ../Auth-API
```

Ein lokaler TLS-Adapter übergibt die Anfragen an den Laravel-HTTP-Kernel. Der Test veröffentlicht die Endpunkte, tauscht ein Account-Token gegen beide Varianten und überprüft Widerruf sowie die Isolation von zwei Gruppen. Fällt die Zielgruppe aus, darf der Bearer auch bei erreichbarer Standardgruppe keinen Zugriff erhalten. Die externe Lastverteilung, PHP-FPM und echte Standortlatenzen sind separat abzunehmen.
