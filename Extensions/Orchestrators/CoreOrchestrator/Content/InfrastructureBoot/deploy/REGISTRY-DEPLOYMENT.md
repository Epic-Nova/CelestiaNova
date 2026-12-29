# Server Registry, Fleet, Paketdienst und Gateway getrennt starten

Für ein neues Netzwerk den [Datenbankstart mit KeyForge](../../../../../../Docs/DATENBANKSTART.md) verwenden.

[Server Registry](celestia/SERVER-REGISTRY.md) · [Service-Zuordnung](infrastructure-bindings.json) · [Versionswechsel](../../../../../../Docs/Zusammenfassung/13-Paketserver-und-Updates.md)

Die vier Compose-Dateien sind einzeln nutzbar. Die vorhandenen Profile `native` und `packages` bleiben im bisherigen Modus verfügbar. Bei einer Migration die bisherige Instanz anhalten, den Bestand sichern und vor der Aktivierung den neuen Zustand prüfen. Den alten und den neuen Writer niemals parallel starten. Der Planer lehnt beide Betriebsarten im selben Plan ab.

| Lokales Angebot in einem v2-Katalog | Build-Rolle | Laufzeitverzeichnis | Compose |
| --- | --- | --- | --- |
| `mesh-registry` | `primary` | `CELESTIA_MESH_RELEASE_DIRECTORY` | [MeshCore und PostgreSQL-Wahl](mesh-registry.compose.yaml) |
| `fleet-registry` | `fleet` | `CELESTIA_FLEET_RELEASE_DIRECTORY` | [Fleet Registry](fleet-registry.compose.yaml) |
| `package-service` | `packages` | `CELESTIA_PACKAGES_RELEASE_DIRECTORY` | [Paketdienst](package-service.compose.yaml) |
| `gateway-pool` | `ingress` | `CELESTIA_INGRESS_RELEASE_DIRECTORY` | [Rust-Eingang](gateway-pool.compose.yaml) |

Der [Gateway-Katalog](../../../../../Services/Infrastructure/NovaGatewayService/NovaGatewayService.json) belässt `celestia` und `registry` an erster Stelle der Pflichtgruppen. In einem neuen v2-Plan kann der Betreiber stattdessen `mesh-registry` und unabhängig davon `package-service` auswählen. Letzteres zieht `fleet-registry` als Abhängigkeit nach. `gateway-pool` ergänzt den Gateway. Bei geändertem Katalog zuerst den neuen Fingerabdruck prüfen und den Plan neu exportieren.

[control.mjs](../scripts/control.mjs) lädt die jeweiligen Dateien für explizit ausgewählte Angebote. Die lokalen Standardpfade liegen unter `.runtime/celestia-<Build-Rolle>-shipping`. Für einen unabhängigen Start ohne laufende Auth-API oder Katalog die passende Datei direkt mit Docker Compose v2 verwenden.

Im **kombinierten v2-Plan mit MeshCore und Gateway** die private HTTPS-Freigabe des lokalen Katalogs vorab einrichten. `GATEWAY_PRIMARY_CATALOG_URL` bezeichnet den vollständigen HTTPS-Endpunkt mit Pfad `/catalog`, `CELESTIA_GATEWAY_CA_BUNDLE` das vertrauenswürdige PEM-Bündel. Den [privaten Lesezugriff](gateway-mesh.compose.yaml) für den Gateway auf Katalog und `/routing/eligibility` einschränken. Der Gateway erwartet versionierte Freigaben. Über `GATEWAY_ROUTING_READERS` können bis zu acht private HTTPS-Ursprünge ohne Pfad, durch Kommas getrennt, eingerichtet werden. Die lokale Statusbrücke des Mesh-Knotens bleibt an Loopback gebunden. Die bisherige Traefik-Route `/status` verweist auf den alten Compose-Dienst und ist nur für das Profil `native` vorgesehen.

Für mehrere Gateways mit gemeinsamem Zustand den [PostgreSQL-Speicher](../../../../../Services/Infrastructure/NovaGatewayService/Content/Workload/README.md) pro Gruppe bereitstellen. [Gateway-Overlay](gateway-workload.compose.yaml), [Pool](../../../../../Services/Infrastructure/NovaLoadBalancerService/README.md#gemeinsame-workload-konfiguration) und [Server Registry](celestia/SERVER-REGISTRY.md) müssen dieselbe Clusterkennung verwenden. Bei einer Erstübernahme der lokalen Dateien die Schreibpause einplanen.

## Unabhängiger MeshCore-Knoten

Linux mit eingerichtetem privaten WireGuard-Netz und lokaler Firewall vorausgesetzt. Vorher die [Datenbank und den Login je Knoten](../../../../../Core/MeshCore/Content/RegistryLease/README.md) einrichten. Für den Build die geprüfte Quellversion und [build-native-role.sh](../scripts/build-native-role.sh) verwenden. Beispiel aus dem Ordner InfrastructureBoot mit einem vorbereiteten Operator-Arbeitsbereich.

```bash
export CELESTIA_INFRASTRUCTURE_ASSETS="$PWD"
export CELESTIA_EXTENSIONS_DIRECTORY="$(realpath ../../../..)"
export CELESTIA_MESH_RELEASE_DIRECTORY=/srv/operator/.runtime/celestia-primary-shipping
export CELESTIA_MESH_DIRECTORY=/srv/operator/private/mesh-p1
export CELESTIA_CATALOG_ENVIRONMENT=staging CELESTIA_CATALOG_DEPLOYMENT=beta
export CELESTIA_GATEWAY_PROBE_HOST=gateway.api.epicnova.net
docker compose -p nova-mesh -f deploy/mesh-registry.compose.yaml config --quiet
```

Unter `CELESTIA_MESH_DIRECTORY` vier getrennte Verzeichnisse bereitstellen. Sie gehören UID 10001 mit Modus 0700. Private Dateien benötigen Modus 0600. Keine Symlinks verwenden.

- `voter/` enthält `mesh-lease.json`, Passwortdatei und Datenbank-CA für TLS mit Hostnamenprüfung. Im JSON die Pfade unter `/etc/voter/` eintragen. Nur der Wahlprozess sieht dieses Verzeichnis.
- `lease/` liegt im Container unter `/var/lib/celestia/mesh`. Der Wahlprozess veröffentlicht atomar `lease.json`. Der Celestia-Prozess liest das gesamte Verzeichnis schreibgeschützt. Die Datei mit der höchsten bestätigten Amtszeit muss Neustarts überstehen.
- `node/` enthält `instances.json`, [mesh-sync.json](../../../../../Core/MeshCore/README-SYNC.md), [server-registry.json](celestia/SERVER-REGISTRY.md), `internal-ca.pem`, die Client- und Listener-Zertifikate sowie ihre Schlüssel. Im Container alle Pfade unter `/etc/celestia/` eintragen, auch `listener.cert` und `listener.key`. Für die Registry und MeshCore dieselbe Knoten-ID wie beim Wähler, dieselbe Umgebung und dasselbe Deployment wählen. Beide Konfigurationen verwenden `state_dir=/var/lib/celestia/registry` und `lease_file=/var/lib/celestia/mesh/lease.json`.
- `registry/` hält den dauerhaften Zustand dieses Knotens. Die Erstfreigabe und jede spätere Übergabe nach der [Anleitung zur Server Registry](celestia/SERVER-REGISTRY.md) durchführen. Eine Wahl allein reicht dafür nicht.

Die private mTLS-Adresse des Listeners muss zum VPN des Hosts gehören. Nur autorisierte Peers zulassen. Der Statusdienst bindet in diesem Modus lokal an 9080 und 19080. Je Host nur einen solchen Knoten starten. Die Healthchecks prüfen die Gültigkeitszeit der Lease und die geladenen Dienste. Für die Routing-Freigabe zusätzlich `/routing/eligibility` und die aktuelle Revision prüfen.

## Fleet, Pakete und Eingang

Die [Migration](../../../../../Services/Infrastructure/NovaFleetRegistryService/README.md#bestehenden-deploymentkit-bestand-übernehmen) vor dem ersten Start durchführen. Auf dem jeweiligen Zielhost `CELESTIA_FLEET_DIRECTORY` oder `CELESTIA_PACKAGES_DIRECTORY` als eigenen absoluten Pfad setzen. Unter jedem Pfad drei Verzeichnisse vorbereiten.

| Ordner | Fleet | [Pakete](../../../../../Services/Infrastructure/NovaPackageService/README.md) |
| --- | --- | --- |
| `config/` mit `service.json`, Policy und optionaler Publisher-Konfiguration | `/etc/nova-fleet` | `/etc/nova-packages` |
| `credentials/` mit mTLS-Schlüsseln und KeyForge-Tokens | `/run/fleet` | `/run/packages` |
| `state/` mit SQLite und ggf. signierten Archiven | `/var/lib/nova-fleet` | `/var/lib/nova-packages` |

Nur `state/` wird schreibbar eingebunden. Die Dienstkennung ist per Vorgabe 1000:1000, einstellbar über `INFRA_RUN_UID` und `INFRA_RUN_GID`. Beide Prozesse nutzen das Hostnetz für die WireGuard-Routenprüfung. Private Listenadresse und Firewall pro Host vorab kontrollieren. Für die gegenseitige TLS-Prüfung benötigt das Dienstzertifikat Client- und Server-Eignung. Falls das Zertifikat nur DNS-Namen enthält, `CELESTIA_FLEET_HEALTH_HOST` bzw. `CELESTIA_PACKAGES_HEALTH_HOST` auf den passenden SAN setzen. Die Prüfung verbindet sich direkt mit der gebundenen IP und prüft das Zertifikat gegen diesen Namen.

Für den [Gateway-Pool](../../../../../Services/Infrastructure/NovaLoadBalancerService/README.md) die private Konfiguration und freigegebenen Snapshot-Verzeichnisse gemäß dessen Anleitung bereitstellen. Nur dieser Eingang veröffentlicht Port 443.

Je Zielhost erst `docker compose -p <Projekt> -f deploy/<Angebot>.compose.yaml config --quiet` prüfen. Erst nach Freigabe mit demselben Projekt und Dateinamen `up -d --build --wait` ausführen. Für Status und Stopp dieselben Argumente mit `ps` bzw. `stop` verwenden. Der [Konfigurationstest](../scripts/overlays.test.mjs) prüft Bindings und die aufgelöste Compose-Konfiguration ohne Build oder Deployment. Ein echter Rollout und die Prüfung der Freigaben im privaten Zielnetz stehen aus.


## Optionale lokale Gateway-Richtlinien

Den [Koordinationsagenten](../../../../../Services/Infrastructure/NovaLoadBalancerService/Content/Coordination/README.md) pro Dienst-UID einrichten. Die erste bestätigte `policy.json` muss vor dem Start des Lesers vorliegen. `NOVA_GATEWAY_CLUSTER` benennt den zugelassenen Cluster. Beide Ausgabeverzeichnisse unabhängig von Agenten-Konfiguration, Datenbankzugang und privaten TLS-Schlüsseln halten.

- Für den Gateway `CELESTIA_GATEWAY_POLICY_DIRECTORY` auf dessen Ausgabeordner setzen und beim direkten Start [gateway-policy.compose.yaml](gateway-policy.compose.yaml) nach `gateway-production.compose.yaml` laden.
- Für den Eingang `CELESTIA_INGRESS_POLICY_DIRECTORY` auf seinen eigenen Ausgabeordner setzen und [ingress-policy.compose.yaml](ingress-policy.compose.yaml) nach `gateway-pool.compose.yaml` laden.

Bei einem v2-Plan lädt der lokale Controller diese Dateien für die ausgewählten Dienste und gesetzten Ordner automatisch. Beide Dienste lesen `/run/gateway-policy/policy.json` aus einem schreibgeschützten Verzeichnis. Ein fehlender Cluster oder ein fehlender Ausgabeordner blockiert den Start. Ohne diese beiden Ordner bleibt der bisherige Betrieb mit statischen Grenzen erhalten.
