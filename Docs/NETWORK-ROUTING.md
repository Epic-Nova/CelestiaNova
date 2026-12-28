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

Die Bezeichnungen stammen aus dem bestehenden Katalog und dem Topologieprüfer. C++-Katalog, Gateway, die mitgelieferte Infrastructure-Boot-Vorlage und der Inventarexport der Auth-API verwenden diese Zuordnung. Gemeinsame Einstiegspunkte wie `auth.api.epicnova.net` sowie MX-Ziele wie `mlsrv1.epicnova.net` bleiben eigenständige Namen.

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

## Vom Auth-Inventar zur DNS-Vorschau

Die Auth-API stellt die versionierten Bestände unter `/api/v1/network-admin/inventory` bereit. Das zugehörige Repository beschreibt die Migration und den POST-Vertrag in `docs/NETWORK-INVENTORY.md`. Inventar und Zonen haben getrennte Versionszähler. Der Primary ist der einzige Schreiber der DNS-Zonen. Die Übernahme der geprüften Inventarantwort geschieht derzeit ausdrücklich durch den Betreiber.

Voraussetzungen sind ein [eingerichteter Primary](../Extensions/Orchestrators/Networking/CoreDNSOrchestrator/Content/SYNC.md), eine bereits aktive Zone `epicnova.net` und ein unabhängig konfiguriertes Gateway-Ziel. Den Export als vertrauliche Datei behandeln. Der CLI-Befehl liest maximal 256 KiB. Zum isolierten Test kann die [Beispieldatei](../Extensions/Orchestrators/Networking/CoreDNSOrchestrator/Content/Examples/inventory.json) direkt als `export.json` verwendet werden.

```bash
set -euo pipefail
umask 077
work=$(mktemp -d)
jq -e '.export | select(.schema_version == 1)' "$ADMIN_RESPONSE" >"$work/export.json"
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
* **Primary mit Auth-Bindung** benötigt die separat gelesene Auth-Generation für `dns_action --coredns-publish "$work/plan.json" --coredns-expect "$GENERATION"`. Vorab die Domainfreigaben und die Größenbeschränkung der Server-Attachments prüfen.
* **Replikate** beziehen den veröffentlichten Stand über Redis. `--coredns-sync refresh` stößt die Übernahme sofort an. Bei einer Störung bleibt die letzte gültige lokale Datei aktiv.

## Migration und Rücknahme

Alte Routen nach dem früheren Schema aus Instanz, Deployment, Umgebung und Service-Domain vor dem Umschalten erfassen. `host_id` in Inventar und Health-Daten ergänzen. Origin, Proxyregeln, DNS und Zertifikate gemeinsam vorbereiten. Eine Instanz pro Dienst, Host, Umgebung und Deployment ist eindeutig adressierbar. Doppelte Zuordnungen vorab auflösen. Das bisherige Cloudflare-Rollout-Skript nur für separat durch diesen Anbieter verwaltete Zonen verwenden. Für die von Celestia verwalteten Zonen immer den Primary verwenden.

Vor dem Wechsel die letzte gültige DNS-Revision, Inventarversion, Gateway-Konfiguration und Zertifikate sichern. Umstellung zuerst mit einer abgeschotteten DNS-Sicht und Test-Clients prüfen. Auflösung, TLS-Namen, Berechtigungsfehler, Mailzugang, Rücknahme und Ablauf der TTL protokollieren. Bei einer Rücknahme die dazu passende Gateway-Version und die gesicherten Routen sowie Zertifikate gemeinsam zurückspielen. Alte DNS-Daten als neue Revision veröffentlichen. Die automatische Veröffentlichung, Live-Domain und echte VPN-Geräte sind Teil der späteren Staging-Abnahme.
