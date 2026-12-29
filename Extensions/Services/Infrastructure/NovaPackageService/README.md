# NovaPackageService

Der private Paketdienst nimmt signierte Releases entgegen, prüft Manifest, Archiv, Versionsfolge und festgelegten OpenPGP-Schlüssel und verwaltet den Katalog. Die [Fleet Registry](../NovaFleetRegistryService/README.md) entscheidet über den Zugriff auf ein konkretes Artefakt. Vor jedem Manifest- und ZIP-Abruf prüft sie Host, Rolle, Zuweisung, Version, Hash und den Paket-Token des Hosts. Für CDN- und GitHub-Rollen liefert dieser Dienst ausschließlich die signierten Metadaten. Bei fehlender Freigabe wird kein Archiv ausgeliefert.

## Betrieb

Es gelten [Installation, private Pfade, Transport und Migration der Fleet Registry](../NovaFleetRegistryService/README.md). Mit `NOVA_SHIPPING_EXTENSIONS=novapackageservice` bauen. Zusätzlich sind `gpgv` und der öffentliche Schlüssel des Release-Signierers erforderlich. Der optionale Pfad `gpgv` verweist standardmäßig auf `/usr/bin/gpgv`. Die Dienstkonfiguration mit passendem Fingerabdruck und lokalen Dateipfaden bereitstellen.

```json
{
  "bind": "10.72.0.5", "port": 8443, "workers": 32,
  "ca_file": "/run/packages/ca.pem", "cert": "/run/packages/tls.pem", "key": "/run/packages/tls.key",
  "fleet_registry": "https://fleet.internal:8444",
  "database": "/var/lib/nova-packages/packages.sqlite",
  "storage": "/var/lib/nova-packages/archives",
  "policy": "/etc/nova-packages/packages.json",
  "keyring": "/etc/nova-packages/release.gpg", "fingerprint": "REPLACE_WITH_SIGNING_KEY_FINGERPRINT",
  "upload_token_file": "/run/packages/upload",
  "catalog_token_file": "/run/packages/catalog",
  "artifact_token_file": "/run/packages/artifact",
  "base_token_file": "/run/packages/base",
  "publisher": "/etc/nova-packages/publisher.json"
}
```

Die Policy enthält nur die öffentliche Rollenzuordnung und die Namen der registrierten Subscriber. Die Intervalle sind `immediate`, `1m`, `5m`, `10m`, `30m` oder `1h`. Initialversionen und Patches werden sofort freigegeben. Die Ablösefristen verwaltet die Fleet Registry unabhängig davon.

```json
{
  "roles": {"dns": {"package": "net.epicnova.role.coredns", "channel": "stable", "update_window": "1h"}},
  "subscribers": ["mirai"]
}
```

```bash
export CELESTIA_PACKAGE_CONFIG=/etc/nova-packages/service.json
CelestiaNova --service-mode --load-extension novapackageservice \
  --status-file /run/nova-packages/status.json --package-serve
```

Der optionale `publisher` nutzt den in der Fleet-Doku beschriebenen gesicherten RabbitMQ-Kanal. Ohne dieses Feld läuft nur die HTTPS-API. Der optionale `base_token_file` erlaubt einem Provisionierungsclient ausschließlich die aktuelle stabile `net.epicnova.celestia-base`. Ohne dieses Feld ist der Erstabruf gesperrt. Die bestehenden Tools `base_image.py load` und `celestia_release.py upload` unterstützen für diesen Dienst zusätzlich die Umgebungsvariablen `CELESTIA_RELEASE_CA`, `CELESTIA_RELEASE_CERT`, `CELESTIA_RELEASE_KEY` mit absoluten Pfaden für mTLS. Den Basis-Token nur am Provisionierungsclient als `CELESTIA_RELEASE_READER_TOKEN` bereitstellen.

## Bedienung

Getrennte Client-Konfiguration mit `origin` (HTTPS-Ursprung), `ca_file`, `cert`, `key`, für Abfragen `catalog_token_file` und für Uploads `upload_token_file` plus privatem Verzeichnis `outbox`. Das [CanvasCore-Formular](Content/management.schema.json) und der JSON-Aufruf erlauben genau eine Aktion. Für `publish` entspricht `bundle` dem einfachen Namen eines Unterverzeichnisses von `outbox` mit `release.json`, `release.asc` und `package.zip`.

```bash
export CELESTIA_PACKAGE_CONFIG=/etc/nova-packages/client.json
printf '%s\n' '{"actions":[{"operation":"publish","bundle":"dns-1.0.0"}]}' > action.json
CelestiaNova --run-once --load-extension novapackageservice --package-admin action.json
printf '%s\n' '{"actions":[{"operation":"latest","role":"dns"}]}' > action.json
CelestiaNova --run-once --load-extension novapackageservice --package-admin action.json
CelestiaNova --run-once --load-extension novapackageservice --package-edit
```

[Integrationstests](../../../../Tools/DeploymentKit/tests/test_private_services.py) laufen über `python3 -B -m unittest discover -s Tools/DeploymentKit/tests -p test_private_services.py` mit OpenSSL, GnuPG und gpgv. `NOVA_SPLIT_RUNTIME` auf das absolute installierte Celestia-Verzeichnis setzen, um die nativen CLI-Clients zu prüfen. Zusätzlich `NOVA_SPLIT_DAEMONS=1` startet die Dienste über Celestia selbst und erfordert für den Testbenutzer schreibgeschützte Binärdateien, Extensions und alle Vorfahren des Installationspfades.
