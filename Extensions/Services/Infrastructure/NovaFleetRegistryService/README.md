# NovaFleetRegistryService

Privater Dienst am Gateway für Rollen, Zuweisungen, Zielversionen, Rückmeldungen und Stilllegungsfristen. Der [Paketdienst](../NovaPackageService/README.md) hält das signierte Archiv und sendet gemeinsame Release-Hinweise. Jeder Host filtert lokal. Der Primary genehmigt die konkrete Zielrevision. Diese Fleet-Datenbank ersetzt weder MeshCore noch die operative Server Registry.

## Installation und Betrieb

Linux mit Python ≥3.10 unter `/usr/bin/python3`, Celestia mit `NOVA_SHIPPING_EXTENSIONS=novafleetregistryservice` bauen und die Komponente `CelestiaRuntime` installieren. Die Extension lädt CanvasCore und bringt ihre Python-Dateien im eigenen Content-Verzeichnis mit. Der Dienstbenutzer braucht einen schreibgeschützten Installationsbaum, einen separaten privaten Statuspfad und Schreibrecht auf das eigene SQLite-Verzeichnis. Die Extension startet den Worker bei explizitem Aufruf. Der Worker beendet sich beim Ende des Celestia-Prozesses. Für die Dienstüberwachung zusätzlich `GET /healthz` mit Clientzertifikat prüfen.

Alle Konfigurationen, Policy- und Token-Dateien über absolute Pfade referenzieren. Eigentümer ist der Dienstbenutzer oder root, Modus 0600. Getrennte zufällige ASCII-Tokens mit mindestens 32 Zeichen aus KeyForge bereitstellen, pro Zweck und Host verschieden. Private TLS-Schlüssel wie Zugangsdaten behandeln. Bindung nur an Loopback oder eine explizite RFC1918-Adresse. TLS 1.3 und ein von der konfigurierten CA bestätigtes Clientzertifikat sind erforderlich. Am Gateway nur über das private Netz freigeben, niemals öffentlich weiterleiten. Die Dateipfade unten sind Beispiele.

```json
{
  "bind": "10.72.0.4", "port": 8444, "workers": 32,
  "ca_file": "/run/fleet/ca.pem", "cert": "/run/fleet/tls.pem", "key": "/run/fleet/tls.key",
  "registry": "https://packages.internal:8443",
  "database": "/var/lib/nova-fleet/fleet.sqlite",
  "policy": "/etc/nova-fleet/policy.json",
  "catalog_token_file": "/run/fleet/catalog",
  "artifact_token_file": "/run/fleet/artifact",
  "view_token_file": "/run/fleet/view",
  "publisher": "/etc/nova-fleet/publisher.json"
}
```

Die [Fleet-Policy](../../../../Tools/DeploymentKit/fleet/policy.example.json) bleibt führend für Hostberechtigungen. Die Token in `catalog_token_file` und `artifact_token_file` stimmen jeweils mit denen des Paketdienstes überein. Für ausgehende Dienstaufrufe müssen die TLS-Identitäten auch als Clientzertifikat verwendbar sein. Nach Credential-Rotation beide Dienste neu starten.

```bash
export CELESTIA_FLEET_REGISTRY_CONFIG=/etc/nova-fleet/service.json
CelestiaNova --service-mode --load-extension novafleetregistryservice \
  --status-file /run/nova-fleet/status.json --fleet-serve
```

Für den privaten RabbitMQ-Kanal enthält die optionale Publisher-Datei die Felder `broker`, `ca_file` und `keyforge` aus dem [Hostbeispiel](../../../../Tools/DeploymentKit/fleet/host.example.json). Je Dienst eigene Identität mit passenden Brokerrechten einsetzen. Das System-Python braucht [Pika](../../../../Tools/DeploymentKit/fleet/requirements.txt) und `iproute2`. Der bestehende [WireGuard- und mTLS-Transport](../../../../Tools/DeploymentKit/fleet/UPDATE-KANAL.md) gilt weiterhin. Ohne `publisher` läuft ausschließlich die HTTPS-API. Mit Publisher sendet die Fleet Registry fällige private Stilllegungen, der Paketdienst sendet die zeitlich gebündelten Hinweise. Die Verarbeitung der Aufträge bleibt bei Relay, Primary und Host.

## Bedienung

Separates Client-JSON mit `fleet_registry` (HTTPS-Ursprung), `ca_file`, `cert`, `key` und `view_token_file` für die Ansicht. Zum Zuweisen oder Abgleichen die vorhandene Batch-Client-Konfiguration mit `auth_origin`, `primaries` und KeyForge-Berechtigung für die Wahlabfrage verwenden. Diese Aufträge gehen an den gewählten Primary. Die Oberfläche benötigt keinen Controller-Token. Ohne separat konfigurierten lokalen Primary-Lease verwendet die Wahlabfrage des DeploymentKit die Auth-API.

```bash
export CELESTIA_FLEET_REGISTRY_CONFIG=/etc/nova-fleet/client.json
printf '%s\n' '{"actions":[{"operation":"list","host":"mirai"}]}' > action.json
CelestiaNova --run-once --load-extension novafleetregistryservice --fleet-admin action.json
CelestiaNova --run-once --load-extension novafleetregistryservice --fleet-edit
```

Das [CanvasCore-Formular](Content/management.schema.json) und der JSON-Aufruf unterstützen eine Aktion. `list` ohne Host zeigt alle erlaubten Rollen. Für `assign` und `reconcile` sind `host` und `role` erforderlich. Für große Listen pro Host abfragen. Die Antwort ist auf 1 MiB begrenzt.

## SQLite beim ersten Start

Beide Dienste legen ihr Datenbankverzeichnis bei Bedarf an und führen die [Migrationen](../../../../Tools/DeploymentKit/registry_migrations.py) vor dem ersten API-Aufruf aus. Fleet verwaltet `fleet` und `fleet_latest`, der Paketdienst `releases`, `nonces`, `audit` und `fleet_broadcast`. Jede Datenbank hält die angewandten Versionen in `registry_migrations` fest. Der kombinierte DeploymentKit-Dienst verwendet beide Schemata in derselben Datei.

Die Fachtabellen starten leer. Für die ersten Hosts `allowed` und `initial` in der Fleet-Policy festlegen und die zugehörigen signierten Pakete über den [Paketdienst](../NovaPackageService/README.md#bedienung) veröffentlichen. Die Policy bleibt bei jedem Start maßgeblich. Eine Rolle aus `initial` erhält dadurch keine dauerhafte manuelle Zuweisung.

Vor einem Upgrade die Datenbank sichern. Die Migration übernimmt vorhandene Tabellen, ergänzt fehlende optionale Felder und bewahrt die Einträge. Bei unbekannten Versionen, fehlenden Pflichtspalten oder ungeeigneten Primärschlüsseln bricht der Start ab und SQLite rollt die Migration zurück.

## Bestehenden DeploymentKit-Bestand übernehmen

1. Bisherigen Co-Hosting-Dienst und Publisher anhalten. Vollständiges Backup von SQLite, Rollen-Policy und Archiv erstellen.
2. Aus dem Repository heraus `python3 Tools/DeploymentKit/split_registry.py /alt/release.sqlite /alt/policy.json /privat/neu` ausführen. Das Ziel muss neu sein. Die Quelle bleibt unverändert. Nur einen Lauf mit `COMPLETE.json` und geprüften Zeilenzahlen übernehmen.
3. `fleet.sqlite` und bisherige private Policy nur zum Fleet-Dienst übertragen. `packages.sqlite`, `packages.json` und den bisherigen signierten Archivbaum nur zum Paketdienst übertragen. Der Split kopiert den Archivbaum selbst nicht.
4. Beide Dienste mit passenden Rollen, Paketnamen, Kanälen und Zeitfenstern starten. Auf Primary, Host und verwalteter Base `registry` auf die Paket-URL und zusätzlich `fleet_registry` auf die Fleet-URL setzen. Ohne das zweite Feld bleibt die bisherige kombinierte API aktiv.
5. Leere und zugewiesene Rollen, gültige und verweigerte Downloads, Rückmeldungen und Brokerzustand prüfen. SQLite ist lokal pro Dienst. Keine parallelen schreibenden Replikate starten. Für eine Rückkehr vor dem ersten neuen Schreibvorgang die getrennten Dienste anhalten und den gesicherten alten Dienst mit alter Konfiguration starten. Nach neuen Schreibvorgängen zunächst die Änderungen abgleichen.
