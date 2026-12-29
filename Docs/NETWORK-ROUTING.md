# Von der registrierten Instanz zum richtigen Host

Für einzelne Deployments gilt `SER_ID.ENVIRONMENT.HOST_ID.DEPLOYMENT.epicnova.net`. `SER_ID` ist die Dienstkennung (`service`). `HOST_ID` ist die eindeutige Maschinenkennung (`host_id`). Die getrennte Instanzkennung `id` dient der Autorisierung und der Zuordnung zu Gesundheitsprüfungen. Namen bestehen aus DNS-Labels mit Kleinbuchstaben, Ziffern und Bindestrichen. Der Präfix `cmd-` ist für private Ziele reserviert.

| Art | Konfigurationswert | DNS-Label |
| --- | --- | --- |
| Umgebung | `development` | `sakuras-playtime` |
| Umgebung | `staging` | `akiras-harbor` |
| Umgebung | `production` | `yukichans-empire` |
| Deployment | `testing` | `satorus-laboratory` |
| Deployment | `alpha` | `akitos-genesis` |
| Deployment | `beta` | `satoshis-venture` |
| Deployment | `release` | `hikarukuns-path` |

Die Bezeichnungen stammen aus dem bestehenden Katalog und dem Topologieprüfer. C++-Katalog, Gateway, die mitgelieferte Infrastructure-Boot-Vorlage und der frühere Inventarexport der Auth-API verwenden diese Zuordnung. Gemeinsame Einstiegspunkte wie `auth.api.epicnova.net` sowie MX-Ziele wie `mlsrv1.epicnova.net` bleiben eigenständige Namen.

## Token und Gateway-Pools

Der [Rust-Eingang](../Extensions/Services/Infrastructure/NovaLoadBalancerService/README.md) kann mehrere Deployments hinter `auth.api.epicnova.net` bedienen. Die Signaturprüfung übernimmt die private Auth-API. Der Eingang sendet den Bearer über verifiziertes HTTPS an eine vorab eingetragene Prüfstelle. Er wertet nur dessen Freigabe aus. Ein URL-Parameter, ein Client-Header oder ein ausgelesener JWT-Inhalt allein legt kein Backend fest.

[Gateway im Detail](Abbildungen/gateway-routing.png) · [Serverbetrieb](../Extensions/Services/Infrastructure/NovaGatewayService/README.md) · [Auth-API und Rollenregeln](https://github.com/Epic-Nova/Auth-API/blob/feature/gateway-token-context/docs/ECOSYSTEM.md#gateway-deployment-tokens)

Über `verifier_replicas` sind weitere private Auth-API-Instanzen möglich. Eine zweite Anfrage ist nur für die Kontextprüfung bei einem vorübergehenden Verbindungsfehler, einem Timeout oder HTTP 502, 503 oder 504 vorgesehen. Eine Ablehnung bleibt endgültig. Alle Prüfstellen müssen dieselben Schlüssel, Daten, Regeln und Redis-Sitzungen verwenden.

### Ein Token erhalten

Bei einem neuen Netzwerk die [Auth-API mit dem Dienstprofil einrichten](DATENBANKSTART.md#2-mariadb-und-auth-api). Der Installer setzt für den neuen Auth-Shard `PublicRoutePrefix=auth` und veröffentlicht die Verträge. Bei einer manuellen Änderung den Präfix prüfen und `php artisan nova:publish-api-schema` ausführen. Die Betriebsanleitung steht dort in `docs/ECOSYSTEM.md` im Abschnitt „Gateway deployment tokens“. Für einen Nova-ID-Portalzugang beim Codeaustausch `include_portal_access=true` setzen und `portal_access.access_token` verwenden. Eine reguläre Account-Sitzung mit Refresh-Zuordnung ist ebenfalls möglich. Der Austausch erfolgt mit dem ursprünglichen Bearer über die Standardgruppe.

```http
POST /api/auth/v1/authentication/deployment-token HTTP/1.1
Host: auth.api.epicnova.net
Authorization: Bearer <account-access-token>
Content-Type: application/json
Accept: application/json

{"environment":"development","deployment":"testing","shard":"com.epicnova.shard.core","bMinimizeTokenSize":true}
```

Der neue Bearer gilt höchstens fünf Minuten und endet spätestens mit der Elternsitzung. Ein Portal-Token behält dessen Einschränkungen. Der Account braucht `com.epicnova.permissions.environments.development` und `com.epicnova.permissions.deployments.testing`. Für das Portal kommt `com.epicnova.permissions.shards.com.epicnova.shard.core` hinzu. Eine reguläre Account-Sitzung muss den Shard als Zielgruppe haben. Zusätzlich lassen sich je Umgebung und Deployment Rollen und Berechtigungen verlangen. Beispielwerte für die private Auth-Konfiguration sind `INFRA_GATEWAY_ENVIRONMENT_DEVELOPMENT_ROLES` und `INFRA_GATEWAY_DEPLOYMENT_TESTING_PERMISSIONS`. Alle konfigurierten Einträge müssen sowohl im signierten als auch im aktuellen Berechtigungsumfang vorliegen.

| `bMinimizeTokenSize` | PS512-signierter JWT | Redis beim Ausstellen und Lesen |
| --- | --- | --- |
| `false` oder ausgelassen | Umgebung, Deployment, Shard, Rollen, Scopes, Berechtigungen und Sitzung | `gateway:token:<jti>` enthält die Konto-ID mit Ablaufzeit. Kein Kontextabruf zum Lesen. |
| `true` | Sitzung und SHA-256-Prüfsumme des Kontextes | Derselbe Schlüssel enthält zusätzlich JTI und Kontext. Die signierte Prüfsumme bindet die Daten an das Token. Fehlt der Kontext oder weicht er ab, bleibt der Zugriff gesperrt. |

Beide Modi erfordern beim Ausstellen einen erfolgreichen Redis-Schreibvorgang. Die signierten Freigaben können durch Entzug einer Rolle, Sperre des Kontos oder Widerruf der Elternsitzung ungültig werden. Verifier-Replikas brauchen gemeinsame Schlüssel, Berechtigungsdaten und IssuedToken-Register sowie für kurze Tokens denselben Redis-Namensraum. Separate Vertrauensbereiche erhalten getrennte Namensräume und Verifier.

### Zielauswahl bei jeder Anfrage

1. Der Rust-Dienst prüft TLS-Servername und HTTP-Host. Öffentliche Anfragen ohne Bearer gehen ausschließlich in die registrierte Standardgruppe und unterliegen weiter der veröffentlichten API-Operation. Der Tokenaustausch ist eine eigene POST-Route. Workload-Aufträge am ersten Gateway-Host erhalten eine eigene Prüfung von Shard und Aktion durch die Auth-API.
2. Für einen Deployment-Bearer sendet der Eingang `POST /api/v1/internal/deployment/context` mit `{}`, Bearer und `X-Infra-Authority` an die konfigurierte Auth-API. Die Auth-API prüft unter anderem Signatur, Sitzung, Ablauf, Client und aktuelle Rechte. Nur HTTP 200 und `allowed=true` geben die Kombination aus `environment`, `deployment` und `shard` frei.
3. Der Host muss mit dieser exakten Kombination in der [lokalen Konfiguration](../Extensions/Orchestrators/CoreOrchestrator/Content/InfrastructureBoot/deploy/network/gateway-pool.example.json) stehen. Ein falscher oder unberechtigter Kontext führt zu 401 bzw. 403. Ein ausgefallener Verifier oder ein leerer Pool führt zu 503. Eine Überschreitung des gesamten Zeitbudgets kann 504 liefern.
4. Der Eingang wählt nur freigegebene, frisch geprüfte Gateways. Der native Handler prüft die Veröffentlichung über `/api/v1/discovery/endpoints/resolve`. Die interne Identität sendet er hierfür nur an den exakten HTTPS-Ursprung des Verifiers. Die Ziel-API bleibt für die konkrete Operation verantwortlich. Direkte Instanznamen verlangen zusätzlich die Bypass-Berechtigung über `/api/v1/internal/deployment/verify`.
5. Die [Server Registry](../Extensions/Orchestrators/CoreOrchestrator/Content/InfrastructureBoot/deploy/celestia/SERVER-REGISTRY.md) veröffentlicht die aktuelle Dienstfreigabe. Der Hintergrundabgleich berücksichtigt Versionswechsel, Gesundheit und Last. Ein Fehler führt zu keiner automatischen Wiederholung eines Schreibzugriffs.

### Workload-Zugriff bei Ausfällen

Bei lokalem Dateispeicher gehen `/gateway/v1/query` und `/gateway/v1/command` an den registrierten Gateway-Primary. Im [gemeinsamen PostgreSQL-Modus](../Extensions/Services/Infrastructure/NovaGatewayService/Content/Workload/README.md) bedient jedes dafür freigegebene Gateway beide Routen. Neue Leseanfragen können nach einem Verbindungsfehler einmal innerhalb desselben Zeitlimits auf einen anderen Knoten ausweichen. Eine abgebrochene Änderung kann bereits bestätigt worden sein. Deshalb den Zustand erneut lesen und vor einem weiteren Schreibversuch auf einen Revisionskonflikt prüfen.

Bei einem Verlust des Datenbankzugangs bleiben normale API-Routen erreichbar, sofern ihre eigenen Abhängigkeiten verfügbar sind. Der Eingang lässt nur Mitglieder mit gültigem Cluster und frischer Prüfung auf Workload-Aufträge zugreifen. Ein zeitweise nicht erreichbarer PostgreSQL-Writer ergibt für diese Aufträge HTTP 503. Die [Wahl des Richtlinienkoordinators](../Extensions/Services/Infrastructure/NovaLoadBalancerService/Content/Coordination/README.md) bleibt unabhängig davon.

## Öffentliche Kundendomains

Das [Zielbild für die drei Netzbereiche](Zusammenfassung/14-Netzbereiche-und-Webhosting.md) unterscheidet den öffentlichen Namen einer Website vom technischen Instanznamen. Ein Kunde kann seinen eigenen Hostnamen auf eine von Epic Nova betriebene Gateway-Adresse führen. Die zugehörige Freigabe muss Domainnachweis, Projekt, Umgebung, Deployment, TLS-Zertifikat und genau das erlaubte Ziel verbinden. Der interne `cmd-`-Mechanismus bleibt Entwicklungsmaschinen vorbehalten.

Für den geplanten Kunden-Ingress müssen TLS-Servername und HTTP-Host dieselbe Freigabe ergeben. Unbekannte oder widersprüchliche Namen werden abgewiesen. Die Projektnetze erhalten keine allgemeine Route ins Verwaltungsnetz und keinen gegenseitigen Zugriff. Der [Ablauf für zwei Websites](Zusammenfassung/Diagramme/08-websites.svg) zeigt die optionale SQL-Freigabe. Die automatische Durchsetzung und die Staging-Abnahme sind offen.

## Entwicklungsmaschine über den Live-Gateway öffnen

Eine Entwicklungsmaschine meldet sich mit ihrer regulären Serveridentität an. Nur freigegebene lokale Dienste erhalten eine Weiterleitung. Beispiel für eine Datei unter `GATEWAY_INSTANCE_ROUTES_FILE` auf dem Gateway. Bei bestehender Konfiguration ausschließlich die geprüfte Liste `local_commands` ergänzen. Die vorhandenen `instances` mit `route`, Probes, Upstreams und `shared_routes` beibehalten.

```json
{
  "schema_version": 1,
  "instances": [],
  "local_commands": [
    {"id":"auth-1","service":"auth-api","host_id":"workstation","command_host_id":"cmd-workstation"}
  ]
}
```

1. `auth-api.sakuras-playtime.workstation.satorus-laboratory.epicnova.net` zeigt per CNAME auf `gateway-ingress.api.epicnova.net`. Der Ingress muss für diesen Namen TLS terminieren und den Original-Host an den Gateway durchreichen. Ein Wildcard-Zertifikat für `*.epicnova.net` deckt diese Tiefe nicht ab.
2. Der Gateway liest das Manifest beim Start. Er prüft für den expliziten Namen das Bearer-Token über die Auth-API gegen development/testing, auch wenn der Gateway selbst auf production/release läuft. Die aktuelle Auth-API prüft Bypass-, Umgebungs- und Deployment-Rechte. Die Eingrenzung auf registrierte Ziele geschieht im Gateway-Manifest. Individuelle Nutzerfreigaben pro Gerät bleiben offen.
3. Nur `GET /` und `HEAD /` ohne Query erhalten nach erfolgreicher Prüfung HTTP 302 auf `https://auth-api.sakuras-playtime.cmd-workstation.satorus-laboratory.epicnova.net/`. Es gibt keine freie Ziel-URL. Die Antwort unterbindet Caching und Referrer. Clients dürfen den Bearer-Header beim Wechsel des Ursprungs nicht übernehmen. Das Ziel verlangt eigene Authentifizierung.
4. Der [private DNS-Dienst](../Extensions/Orchestrators/Networking/CoreDNSOrchestrator/Content/Private/README.md) beantwortet den Command-Namen aus `commands`. VPN-Route, geöffnetes privates HTTPS und ein passendes internes Zertifikat für den vollständigen Zielnamen vorsehen. Der Endpunkt muss von dem Rechner erreichbar sein, auf dem der Client läuft. Ein Prozess, der ausschließlich auf localhost lauscht, benötigt dafür einen privaten Proxy.
5. Als negativer Test müssen fehlende oder unzureichende Rechte, nicht registrierte Namen, Schreibzugriffe und URLs mit Queryparametern scheitern. Bei Entzug zuerst die lokale Freigabe und das private Ziel sperren und anschließend DNS bereinigen.

## Vom Inventarexport zur DNS-Vorschau

Der [Gegencommit](https://github.com/Epic-Nova/Auth-API/commit/1e66a51c818be7313f857e92f5ffdcc7225bcd70) entfernt den Inventar-Endpunkt. Der Celestia-Primary liefert jetzt einen eingeschränkten Export aus seiner [Server Registry](Zusammenfassung/15-Serververwaltung.md). Mit einem dedizierten mTLS-Zertifikat der Rolle `dns-reader` die bestätigten First-Party-Routen auf dem privaten Listener abrufen. Dafür `REGISTRY_ORIGIN` auf den vorab geprüften HTTPS-Ursprung des Celestia-Primary setzen. `REGISTRY_CA`, `DNS_READER_CERT` und `DNS_READER_KEY` bezeichnen geschützte lokale Dateien. Diese Abfrage ersetzt im folgenden Beispiel die Zeile mit `cp`.

```bash
curl --proto '=https' --tlsv1.3 --fail --silent --show-error --max-time 5 \
  --cacert "$REGISTRY_CA" --cert "$DNS_READER_CERT" --key "$DNS_READER_KEY" \
  "$REGISTRY_ORIGIN/v1/server-registry/dns-inventory" -o "$work/export.json"
jq -e '{term,revision,instances}' "$work/export.json"
```

Vor dem Einspielen die Vorschau und den Stand der freigegebenen Namen prüfen. Die Vorschau ergänzt fehlende CNAMEs. Ein kurzzeitig nicht erreichbarer Server löst keine automatische DNS-Löschung aus. Die DNS-Zonen bleiben separat versioniert und werden allein am DNS-Primary geschrieben.

Voraussetzungen sind ein [eingerichteter Primary](../Extensions/Orchestrators/Networking/CoreDNSOrchestrator/Content/SYNC.md), eine bereits aktive Zone `epicnova.net` und ein unabhängig konfiguriertes Gateway-Ziel. Den Export als vertrauliche Datei behandeln. Der CLI-Befehl liest maximal 256 KiB. Zum isolierten Test kann die [Beispieldatei](../Extensions/Orchestrators/Networking/CoreDNSOrchestrator/Content/Examples/inventory.json) direkt als `export.json` verwendet werden.

```bash
set -euo pipefail
umask 077
work=$(mktemp -d)
cp Extensions/Orchestrators/Networking/CoreDNSOrchestrator/Content/Examples/inventory.json "$work/export.json"
dns_action() {
  ./bin/CelestiaNova --run-once --load-extension corednsorchestrator "$@"
}
dns_action --coredns-inventory "$work/export.json" | awk '/^\{/' >"$work/preview.json"
jq -e '{revision,added,zones:[.specification.zones[].name]}' "$work/preview.json"
jq -e '.specification' "$work/preview.json" >"$work/plan.json"
dns_action --coredns-validate "$work/plan.json"
```

Die Vorschau übernimmt bestehende Zonen und ergänzt CNAMEs mit TTL 60. Sie schreibt weder Adressen der Schnittstellen noch Command-Ziele. Die Instanznamen selbst können öffentlich lesbare Infrastrukturinformationen enthalten. Deshalb nur freigegebene Dienste auswählen und die Diff-Ansicht vor einer Veröffentlichung prüfen. Bestehende CNAMEs mit demselben Ziel bleiben erhalten. Bei einem Konflikt bricht der Vorgang ab. Entfernte Instanzen werden nicht automatisch gelöscht. Für die spätere Bereinigung die aktiven Namen mit dem bestätigten Bestand vergleichen.

* **Lokaler Primary** übernimmt einen geprüften Plan mit `dns_action --coredns-apply "$work/plan.json" --coredns-expect "$(jq -r .revision "$work/preview.json")"`.
* **PostgreSQL-Primary** verwendet `dns_action --coredns-publish "$work/plan.json" --coredns-expect N` mit der aktuellen geprüften Datenbankrevision.
* **Replikate** erhalten einen Nur-Lese-Zugang. `--coredns-sync refresh` aktiviert den aktuellen Stand. Bei Redis-Miss und fehlender Datenbank folgt `SERVFAIL`.

## Migration und Rücknahme

Alte Routen nach dem früheren Schema aus Instanz, Deployment, Umgebung und Service-Domain vor dem Umschalten erfassen. `host_id` in Inventar und Health-Daten ergänzen. Origin, Proxyregeln, DNS und Zertifikate gemeinsam vorbereiten. Eine Instanz pro Dienst, Host, Umgebung und Deployment ist eindeutig adressierbar. Doppelte Zuordnungen vorab auflösen. Das bisherige Cloudflare-Rollout-Skript nur für separat durch diesen Anbieter verwaltete Zonen verwenden. Für die von Celestia verwalteten Zonen immer den Primary verwenden.

Vor dem Wechsel die letzte gültige DNS-Revision, Inventarversion, Gateway-Konfiguration und Zertifikate sichern. Umstellung zuerst mit einer abgeschotteten DNS-Sicht und Test-Clients prüfen. Auflösung, TLS-Namen, Berechtigungsfehler, Mailzugang, Rücknahme und Ablauf der TTL protokollieren. Bei einer Rücknahme die dazu passende Gateway-Version und die gesicherten Routen sowie Zertifikate gemeinsam zurückspielen. Alte DNS-Daten als neue Revision veröffentlichen. Die automatische Veröffentlichung, Live-Domain und echte VPN-Geräte sind Teil der späteren Staging-Abnahme.
