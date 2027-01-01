# Storage, CDN und Paketdienst im gemeinsamen VPN

Dieses optionale Profil ergänzt einen eingerichteten Linux-Owner-Host. Die bestehende Entwicklungsumgebung bleibt unverändert. Ohne Aktivierung zeigt das Dashboard die Ziele als **Planned**. Ein installiertes Paket allein bestätigt keinen erreichbaren Dienst.

| Dienst | Öffentlich über den HTTPS-Gateway | Privat über das Profil `storage` |
| --- | --- | --- |
| Storage API | `storage.api.epicnova.net:443` akzeptiert ausschließlich `POST /storage/v1/objects/read`, `PUT /storage/v1/objects` und `POST /storage/v1/spds/grants` mit Workload-Bearer | `10.77.242.1:8075` einschließlich Bereitschaftsprüfung |
| CDN | `cdn.epicnova.net:443` nimmt nur GET und HEAD für `/v1/cdn/assets/<64 kleine Hexzeichen>` entgegen. Der Gateway setzt `production` und `release` fest und entfernt Anmeldedaten. Das CDN prüft Sichtbarkeit und Dateiinhalt. | `10.77.242.1:8091` für Status, Auflösung und autorisierte Inhalte |
| Paketdienst | Kein öffentlicher Listener | `package-service.internal:8443` über `10.77.242.1` mit gegenseitiger TLS-Prüfung und den bestehenden Paketberechtigungen |

Ein isoliertes Docker-Netz `172.30.247.0/28` verbindet Storage, CDN und den privaten Paketendpunkt. Der Paketdienst bleibt der einzige Schreiber seiner Datenbank. Zwei feste TCP-Weiterleitungen erhalten seine TLS-Verbindung durchgängig. Die Fleet Registry bleibt in ihrem eigenen Netz. Der WireGuard-Container akzeptiert einen eigenen Peer und leitet keine IP-Pakete weiter. Das Profil gibt ausschließlich `10.77.242.1/32` frei. „Shared“ beschreibt die drei Dienste. Den privaten Schlüssel behält genau ein Gerät.

## Voraussetzungen

- Einen abgeschlossenen Owner-Bootstrap mit unveränderter Firewall, funktionierendem SSH über `owner.conf`, Docker Compose ab 2.33.1 und aktivem WireGuard-Kernelmodul verwenden. Die Profile für SSH und Dashboard bleiben unabhängig. Vor Änderungen die Hostkonfiguration sichern und den Konsolenzugriff prüfen.
- Das bestehende Netz `cn-app` muss Auth auf `172.30.241.15:8080` und den Paketdienst auf `172.30.241.16:8443` bereitstellen. `172.30.241.247`, `172.30.247.0/27`, `10.77.242.0/24` und UDP 51822 müssen frei sein. Bei abweichendem Netzplan abbrechen. Die Prüfschritte setzen die unveränderten Namen des Compose-Projekts `cn-storage` voraus.
- Die aktuelle Auth-Version benötigt zwei unterschiedliche Verifier-Zugangsdaten. Der Owner stellt `infra_workload_verifier` und `infra_cdn_verifier` unter `/etc/celestia-owner/secrets/auth-api/` bereit. Auth liest die Kopien aus `/run/auth/workload-verifier.token` und `/run/auth/cdn-verifier.token`. Bei einem älteren Stand zuerst den Owner-Auth-Upgrade durchführen. Keine der Dateien in ein Git-Repository, eine Shellvariable oder ein Protokoll kopieren.
- Für echte Datenzugriffe benötigt der anfragende Dienst ein aktives KeyForge-Enrollment und einen aktuellen Workload-Bearer. Die Rolle muss den jeweiligen Scope `storage.objects.read`, `storage.objects.write` oder `storage.spds.grant` enthalten. Am gebundenen Application-Shard muss die Zielkonto-ID zusätzlich unter `InfrastructureBootstrap.access.storage` für `objects.read`, `objects.write` beziehungsweise `spds.grant` freigegeben sein. Die Installation vergibt keine solchen Rechte.
- An beiden öffentlichen Namen gültige TLS-Ketten und passende private Schlüssel bereitstellen. Den vorhandenen Gateway nicht durch einen weiteren öffentlich gebundenen Container ersetzen. Es gibt keinen HTTP-Fallback. Für die spätere Prüfung wird ein bereits veröffentlichtes, öffentliches Objekt aus dem Produktionsindex benötigt.
- Die geprüften Linux-Releases von [Storage](../Extensions/Services/NovaServices/NovaStorageService/README.md) und [CDN](../Extensions/Services/NovaServices/NovaCDNService/README.md), einen unabhängig bestätigten SHA-256 des CDN-Index und die passenden Item-Definitionen bereitstellen. Bei fehlenden Voraussetzungen das Profil im Planungszustand belassen.

## 1. Profil auf dem Owner-Arbeitsplatz vorbereiten

Die Befehle gehen vom Verzeichnis `Extensions/Orchestrators/CoreOrchestrator/Content/InfrastructureBoot` aus. `PUBLIC_IP` steht für die tatsächlich registrierte öffentliche IPv4-Adresse. `wg` muss installiert sein.

```bash
umask 077
python3 scripts/storage_access.py prepare --public-ip "$PUBLIC_IP" --output "$HOME/storage-setup"
```

Der Befehl legt ein neues Verzeichnis an und überschreibt keine Profile. `storage.conf` bleibt auf dem Arbeitsplatz. Nur die beiden Dateien aus `server/` über den bestehenden Owner-SSH-Zugang in das root-eigene Verzeichnis `/etc/celestia-owner/storage/` auf dem Host übertragen. Das Verzeichnis benötigt Modus 0700 und die Dateien Modus 0600. Einen vorhandenen Satz Schlüssel niemals unbemerkt ersetzen.

## 2. Private Seite auf dem Host einrichten

Eine geprüfte, root-eigene Kopie dieser Version von CelestiaNova verwenden. In der Owner-SSH-Sitzung zunächst den Istzustand prüfen. Der Firewall-Befehl benötigt den echten angemeldeten Owner über sudo.

```bash
sudo python3 scripts/storage_access.py firewall --public-ip "$PUBLIC_IP"
```

In einer geschützten Administrationsshell die lokalen Eingaben vorbereiten. Das Verzeichnis `work` erhält die beiden Unterverzeichnisse `.runtime/celestia-storage-shipping` und `.runtime/celestia-cdn-shipping` für die Releases. Unter `.runtime/cdn-publication` liegen `index.json` und `objects/` mit den geprüften Objekten. Der CDN-Prozess muss diese schreibgeschützten Daten lesen können. Die Datei `.runtime/storage-item-definitions.json` muss die vorgesehenen Definitionen enthalten.

```bash
export CELESTIA_INFRASTRUCTURE_ASSETS="$PWD"
export CELESTIA_EXTENSIONS_DIRECTORY="$(realpath ../../../..)"
export CELESTIA_STORAGE_VPN_ADDRESS="$PUBLIC_IP"
export CELESTIA_CDN_INDEX_SHA256="${APPROVED_INDEX_SHA256:?}"
export INFRA_RUN_UID=10001 INFRA_RUN_GID=10001
ROOT=/etc/celestia-owner/storage
WORK="$ROOT/work"
AUTH=/etc/celestia-owner/secrets/auth-api
install -d -m 0700 "$WORK/.runtime"
install -m 0600 "$AUTH/infra_workload_verifier" "$WORK/.runtime/workload-verifier.token"
install -m 0600 -o "$INFRA_RUN_UID" -g "$INFRA_RUN_GID" "$AUTH/infra_cdn_verifier" "$WORK/.runtime/cdn-verifier.token"

storage_compose() {
    docker compose -p cn-storage --profile storage --project-directory "$WORK" \
      -f "$CELESTIA_INFRASTRUCTURE_ASSETS/deploy/storage.compose.yaml" \
      -f "$CELESTIA_INFRASTRUCTURE_ASSETS/deploy/storage-vpn.compose.yaml" "$@"
}
storage_compose config --format json | python3 scripts/storage_access.py validate --public-ip "$PUBLIC_IP"
```

Bei einer abgelehnten Prüfung abbrechen. Den Overlay ausschließlich mit diesen zwei Dateien starten. Die lokalen Entwicklungsrouten, die Registry-CDN-Erweiterung und andere Gateway-Profile gehören nicht in dieses Projekt. Nach erfolgreicher Prüfung in der Owner-SSH-Sitzung ausführen.

```bash
sudo python3 scripts/storage_access.py firewall --public-ip "$PUBLIC_IP" --apply
```

Damit wird die gesperrte Bootstrap-Konfiguration geprüft und ein eng begrenzter Satz von Forward-Regeln eingespielt. Er erlaubt eingehend nur DNAT von UDP 51822 am angegebenen öffentlichen Host auf `172.30.247.18:51822` und die festen privaten Verbindungen. Bei fehlgeschlagener Nachprüfung wird die vorherige Konfiguration wiederhergestellt. Auf der vorgelagerten Firewall UDP 51822 möglichst auf die Adresse des verwalteten Geräts beschränken. Die öffentlichen TCP-Ports 8075, 8080, 8091, 8443 und 8444 bleiben geschlossen.

Danach in derselben Administrationsshell wie bei der Konfigurationsprüfung starten.

```bash
storage_compose up -d --build --wait
storage_compose ps
python3 scripts/storage_access.py authorities
```

Der letzte Befehl prüft die beiden privaten Auth-Verbindungen aus den jeweiligen Containern. Ein absichtlich leeres JSON-Dokument muss nach erfolgreicher Verifier-Prüfung den Status 422 liefern. Die Zugangsdaten bleiben im Container. Bei jeder anderen Antwort den öffentlichen Zugang geschlossen lassen. Nach einem Verifier-Wechsel die entsprechenden Kopien aktualisieren, Storage und CDN neu erstellen und alle Prüfungen wiederholen.

## 3. Öffentliche HTTPS-Regeln erst nach den privaten Prüfungen laden

Die öffentlichen DNS-Namen auf die geprüfte Adresse legen. Volle Zertifikatsketten unter `/etc/celestia-owner/storage/tls/<Hostname>.crt` und die Schlüssel unter `<Hostname>.key` ablegen. Die privaten Dateien müssen ausschließlich für root lesbar sein. Beide DNS-Namen und die zugehörigen Zertifikatsnamen müssen genau mit der Tabelle übereinstimmen.

Im bestehenden `http`-Block von `/etc/celestia-owner/nginx.conf` genau einmal diese Zeile ergänzen.

```nginx
include /etc/celestia-owner/storage/storage-ingress.conf;
```

```bash
sudo nginx -t -c /etc/celestia-owner/nginx.conf &&
sudo systemctl kill --kill-who=main --signal=HUP celestia-portal.service
```

Nginx erhält keine pauschale Weiterleitung. Die Freigabe gilt ausschließlich für die oben genannten Methoden und Pfade. Die CDN-Regeln entfernen Cookies, Bearer und interne Verifier-Header. Private und geschützte Objekte bleiben beim anonymen Abruf gesperrt.

## 4. Zugriff vom Arbeitsplatz prüfen und registrieren

`storage.conf` auf dem vorgesehenen Gerät in WireGuard importieren und aktivieren. Für den Paketclient den Namen `package-service.internal` innerhalb des Profils auf `10.77.242.1` auflösen. Das Prüfwerkzeug verbindet direkt mit dieser Adresse und prüft das Zertifikat auf den internen Namen. Die Dateien in `PACKAGE_CA`, `PACKAGE_CERT` und `PACKAGE_KEY` stammen aus der genehmigten Client-Identität. Der Owner-SSH-Zugang für den nächsten Schritt muss weiterhin aktiv sein.

```bash
python3 scripts/storage_access.py check --public-ip "$PUBLIC_IP" \
  --asset "$PUBLIC_CDN_ASSET_ID" --ca "$PACKAGE_CA" --cert "$PACKAGE_CERT" --key "$PACKAGE_KEY" \
  --receipt "$HOME/storage-setup/receipt.json"
```

Die Prüfung testet öffentliche Sperren, GET und HEAD sowie die ausgelieferten Bytes gegen den ETag, beide privaten Bereitschaftsprüfungen und den Paketdienst mit gegenseitigem TLS. Sie macht keine Schreibanfrage auf Nutzerdaten. Vor Freigabe des Dienstes zusätzlich einen autorisierten Lesezugriff mit einem dafür vorgesehenen Testkonto aus der Anwendung durchführen. Die Prüfdaten enthalten nur Version, IP und Unix-Zeitpunkt. Einen neuen Dateinamen pro Wiederholungsprüfung wählen.

Den Nachweis innerhalb von 15 Minuten auf dem Owner-Arbeitsplatz registrieren.

```bash
python3 scripts/upgrade_controls.py --storage-receipt "$HOME/storage-setup/receipt.json"
```

Die Registrierung vergleicht den Nachweis mit dem Owner-Host und den laufenden Containern. Die Anzeige **Configured** bezeichnet die geprüfte Konfiguration zum Zeitpunkt der Registrierung. Aktuelle Laufzeit- und Zustandsprüfungen sind separat ausgewiesen.

## Rücknahme

Zuerst die Include-Zeile entfernen, Nginx prüfen und wie oben neu laden. Die vorgelagerte UDP-Freigabe schließen. Mit derselben Projektdefinition `storage_compose down` ausführen und die Datenvolumes für eine spätere Wiederherstellung behalten. In der Owner-SSH-Sitzung `sudo python3 scripts/storage_access.py firewall --public-ip "$PUBLIC_IP" --remove` ausführen. Anschließend `python3 scripts/upgrade_controls.py` auf dem Arbeitsplatz ohne Nachweis aufrufen. Bei fehlenden oder geänderten Containern fällt die Anzeige auf **Planned** zurück. Den WireGuard-Zugang auf dem Gerät deaktivieren.
