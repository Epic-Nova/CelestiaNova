# Ubuntu-Base und Rollenbetrieb

[Gesicherter Update-Kanal](UPDATE-KANAL.md) · [Ablauf und Fristen](../../../Docs/Zusammenfassung/13-Paketserver-und-Updates.md) · [Diagramm](../../../Docs/Zusammenfassung/Diagramme/Paketfluss.svg) · [Signaturen](../README.md) · [KeyForge](../../../Docs/KEYFORGE.md)

Die folgenden Befehle laufen ab `Tools/DeploymentKit`. Die Rollen benötigen Linux amd64. Für die portable Batch-CLI genügt Python 3.10 oder neuer. Der Host benötigt zusätzlich `gpgv`. RabbitMQ-Prozesse verwenden die in [requirements.txt](requirements.txt) festgelegte Pika-Version. Beim Start sind alle Netzziele und Zertifikate bereits für die jeweilige Umgebung eingetragen. Die Beispielwerte sind Platzhalter.

## Barebone mit ausgehender Anmeldung auf Ubuntu 22.04

Auf einem frischen amd64-Host mit systemd die [Beispielidentität](identity.example.json) aus einer lokal geprüften Auslieferung anpassen. Hostname, Standort, Umgebung, Deployment, Ring und Zuordnung von Rolle zu Paket müssen zur Freigabe am Primary passen. Die drei privaten HTTPS-Ziele, die Zertifikatskette, den privaten mTLS-Schlüssel, den öffentlichen GPG-Schlüsselbund und den **echten** Signaturfingerabdruck vorab einrichten. Für Fleet Registry und NovaPackageService getrennte, auf den Host beschränkte Token-Dateien bereitstellen. Schlüssel, Token und JSON gehören root und benötigen Modus 0600. Die JSON-Datei darf kein Link sein. Die Zugangsdaten bleiben lokal.

Das Beispiel verwendet `bootstrap.tls` für die gesonderte mTLS-Identität am Primary auf TCP 19443. Dessen privaten DNS-Namen auf den Zertifikatsnamen der eigenen Installation setzen. Ohne diesen Abschnitt wird dasselbe Zertifikat wie für Fleet verwendet. `fleet-registry.internal:8444` und `package-service.internal:8443` müssen über das private Verwaltungsnetz erreichbar sein.

Ab `Tools/DeploymentKit` die bereits vorbereitete Identität installieren. Alternativ kann die Datei bereits unter `/etc/celestia-fleet/identity.json` liegen und direkt als Argument dienen.

```bash
sudo sh fleet/install-barebone.sh /root/identity.json
sudo systemctl start celestia-bootstrap.service
sudo journalctl -u celestia-bootstrap.service -n 20
```

Der Installer ergänzt fehlende Python-, TLS-, GPG- und Laufzeitpakete aus den konfigurierten Ubuntu-Quellen. Ohne mitgeliefertes `fleet/contentforge-bootstrap` baut er den Helfer aus den mitgelieferten ContentForge-Quellen und Headern. Nur dann benötigt er zusätzlich `g++` und `libssl-dev`. Der Timer prüft nach dem Boot und anschließend ungefähr alle zwei Minuten. Er öffnet keinen Serverport und kann den bisherigen Fleet-Daemon auf diesem Host ersetzen. Beide Varianten dürfen nicht parallel laufen.

`awaiting_recipe` bedeutet, dass die Anmeldung bestätigt wurde und die Zuweisung noch aussteht. Der Primary gibt die Rolle und das genaue Paket frei. Erst nach Signatur-, Versions- und SHA-256-Prüfung darf die lokale Laufzeit vorbereitet werden. Mit dem Standard `systemd` startet die Rolle unter einer dynamischen Benutzerkennung ohne Docker. Ein bereits bestätigtes Ziel wird bei Folgeprüfungen wiederverwendet.

### Docker gezielt erlauben

Die folgenden Felder in der Identität ersetzen oder ergänzen. Den Beispielwert durch das **lokal freigegebene** Image mit echtem Manifest-Digest ersetzen. Der Primary muss ebenfalls `docker` für die Rolle ausweisen.

```json
{
  "runtime": "docker",
  "image": "registry.example.org/nova/role-base@sha256:REPLACE_WITH_64_LOWERCASE_HEX_DIGITS",
  "prerequisites": {
    "allow_docker_install": true,
    "allow_image_pull": true
  }
}
```

Beide Freigaben sind standardmäßig aus. Die erste erlaubt ausschließlich das Ubuntu-Paket `docker.io` auf Ubuntu 22.04, sofern keine alten Daemon-Overrides vorliegen. Die zweite erlaubt das Abrufen genau des angegebenen Images. Für eine private Registry das Image bei Bedarf lokal vorladen und `allow_image_pull` auf `false` setzen. Ein lokales `sha256:<Image-ID>` funktioniert ebenfalls mit deaktiviertem Abruf. Der Agent prüft das lokale Image vor dem Start über den Unix-Socket. Bei entzogener Freigabe, fehlenden Abhängigkeiten oder falschem Digest bricht der Versuch ab. Beim nächsten Lauf prüft der Timer die Zuweisung erneut.

Mit `sudo systemctl disable --now celestia-bootstrap.timer` künftige Prüfungen deaktivieren. Eine bereits gestartete Rolle läuft weiter.

## Getrennte private Dienste

Für Neuinstallationen stehen [NovaFleetRegistryService](../../../Extensions/Services/Infrastructure/NovaFleetRegistryService/README.md) und [NovaPackageService](../../../Extensions/Services/Infrastructure/NovaPackageService/README.md) mit mTLS, CLI und CanvasCore bereit. Dort sind der Offline-Umzug und die Konfiguration der beiden URL-Felder beschrieben. Die folgenden Aufrufe mit nur `registry`, `release_server.py` und kombiniertem Publisher betreffen den Kompatibilitätsbetrieb aus einem vollständigen Checkout.

## 1. Image und Rollen bauen

Auf einem Build-Host mit Docker BuildKit, Python, C++17 und den OpenSSL-Entwicklungsdateien der Zielplattform ausführen. Für die C++-Rollen die Build-Abhängigkeiten des Hauptprojekts bereitstellen. Auf Ubuntu 24.04 die Extensions gegen die dort verfügbare OpenSSL-3.0-API bauen. Gegen neuere APIs übersetzte Bibliotheken können dort beim Laden scheitern.

```bash
bash fleet/build-image.sh celestia-base:staging
python3 base_image.py pack celestia-base:staging 1.0.0 out/ubuntu
sh fleet/build-contentforge.sh
for role in laravel coredns stalwart; do
  dir="$PWD/out/profile-$role"
  NOVA_SHIPPING_EXTENSIONS="${role}orchestrator" PACKAGE_ROOT="$dir" \
    bash ../../Utilities/linux/build_and_package_linux.sh
  python3 role_bundle.py "$dir" "$dir/shipping-extensions.json" \
    "net.epicnova.role.$role" 1.0.0 "out/$role"
done
```

`build-contentforge.sh` erzeugt den nativen Helfer für den Host. Das Image baut denselben Helfer separat. `role_bundle.py` prüft die Extension-IDs und Abhängigkeiten vor dem Verpacken, legt die stabilen Bibliotheksnamen an und aktiviert alle Extensions des Profils. Der Paketinhalt umfasst `bin`, `Binaries`, `Content`, `Extensions` und `share`. Pro Rolle wird ein konsistentes Paket aktualisiert. Der CI-Build muss bei Änderungen einer gemeinsam genutzten Bibliothek alle betroffenen Rollen neu veröffentlichen.

## 2. Signieren und veröffentlichen

`package.zip` und `release.json` sind Build-Ergebnisse. Der vorgesehene OpenPGP-Schlüssel auf der Smartcard muss jedes Release signieren. Die folgenden Beispiele setzen gesetzte Variablen für den Release-Server, den Schlüssel und die Smartcard voraus. Der Upload-Token kommt aus `CELESTIA_RELEASE_TOKEN`, der Leser für das Basisimage aus `CELESTIA_RELEASE_READER_TOKEN`. Den allgemeinen Leser nur auf dem Provisionierungsrechner einrichten.

```bash
for role in ubuntu coredns stalwart laravel; do
  dir="out/$role"
  python3 celestia_release.py sign-yubikey "$dir/release.json" \
    --fingerprint "$FINGERPRINT" --card-serial "$CARD" --signature "$dir/release.asc"
  python3 celestia_release.py upload --server "$REGISTRY" \
    --manifest "$dir/release.json" --signature "$dir/release.asc" --package "$dir/package.zip"
done
python3 base_image.py load out/base-download 1.0.0 --server "$REGISTRY" \
  --keyring "$KEYRING" --fingerprint "$FINGERPRINT"
```

Der Import prüft die erwartete stabile Version, das signierte Manifest, die Paketgröße, den Hash und die Image-ID. Die ausgegebene ID `sha256:…` für den Containerstart übernehmen. Für das erste Abrufen muss der Provisionierungsrechner der TLS-CA des Release-Servers vertrauen. Bei einem privaten Truststore `SSL_CERT_FILE` setzen.

## 3. Identitäten und Rechte

- Eine eigene mTLS-Identität pro Dienst und Base ausstellen. Die Gegenstelle muss über den in der URL verwendeten DNS-Namen oder die IP im SAN prüfbar sein. In `peers` den SHA-256-Wert des DER-Zertifikats als 64 kleine Hexzeichen ohne Trennzeichen verwenden. `openssl x509 -in node.pem -outform DER | sha256sum` liefert den Wert. Während einer Rotation beide gültigen Fingerabdrücke für dieselbe Berechtigung eintragen.
- Das Verzeichnis mit [host.json](host.example.json), Vertrauenskette, Clientzertifikat, privatem Schlüssel, öffentlichem Release-Keyring und dem erneuerbaren Workload-JWT als `0700` bereitstellen. Das JWT braucht `keyforge.kvs.read` und ein auf die eigene Instanz begrenztes Profil. KeyForge prüft Netzadresse, Shard, Instanz und aktiven Schlüssel. Die Umgebung muss den Token vor Ablauf erneuern. Er liegt außerhalb des Images.
- Für `rabbitmq` einen KeyForge-KVS-Wert mit `username` und `password` bereitstellen. Der Login wird beim Aufbau der AMQPS-Verbindung, nach Fehlern und nach fünf Minuten neu angefordert. Für `election`, `host`, `package`, gegebenenfalls `cdn`, `github` und `controller` jeweils einen eigenen Wert mit Feld `token` hinterlegen. Ein fehlender KeyForge-Wert bricht den Zugriff ab. Nur die autorisierten Controller erhalten `controller`. Die Base braucht kein Administrationsrecht am Broker.
- Der Paketserver vergleicht `host` und `package` mit getrennten lokalen Token-Dateien in [policy.example.json](policy.example.json). Jede Datei enthält genau den jeweiligen Token, mindestens 32 druckbare Zeichen und ist nur für die zuständige Dienstidentität lesbar. Für `controller` gilt dasselbe. Kein Produktionsschlüssel steht in dieser Anleitung.
- [Update-Kanal einrichten](UPDATE-KANAL.md) beschreibt die WireGuard-Peers, das verpflichtende mTLS-Profil, die RabbitMQ-Konfiguration, Firewall und getrennte Rechte für Publisher, Relay, Sender und Leser. Die alte Klartextoption `broker_file` wurde entfernt.

## 4. Dienste verbinden

[Die Beispielkonfiguration](host.example.json) enthält alle Felder der Base. Für die übrigen Prozesse getrennte Dateien anlegen und ausschließlich die jeweils benötigten Schlüssel vergeben. Gemeinsame Felder für HTTPS sind `ca_file`, `cert` und `key`. Wahlabfragen verwenden `auth_origin`, `primaries` und den KeyForge-Eintrag `election`. Ein Peer-Eintrag hat zum Beispiel diese Form.

```json
{
  "peers": {
    "FINGERPRINT_DES_CLIENTS": {"kind":"client","hosts":["mirai"],"actions":["assign","reconcile","status"]},
    "FINGERPRINT_DES_RELAYS": {"kind":"relay","hosts":["mirai"],"actions":["reconcile","retire","status"]},
    "FINGERPRINT_DER_BASE": {"kind":"network","hosts":["mirai"],"actions":["reconcile"]}
  }
}
```

| Prozess | Konfiguration und Start |
| --- | --- |
| Release-Server | `python3 release_server.py --storage /srv/releases --database /srv/fleet.db --keyring "$KEYRING" --fingerprint "$FINGERPRINT" --tls-cert "$CERT" --tls-key "$KEY" --bind "$VPN_IP" --fleet /etc/celestia-fleet/policy.json`. Der Prozess braucht beide Release-Token-Variablen. |
| Publisher am Paketserver | `python3 fleet_broker.py publish publisher.json` mit `database` und `policy` als denselben lokalen Pfaden sowie `ca_file`, `broker` und `keyforge`. |
| Relay | `python3 fleet_broker.py relay relay.json` mit mTLS, Wahlabfrage, `broker` und `keyforge`. Mehrere Relays dürfen konkurrieren. |
| Celestia-Knoten | `python3 fleet_node.py node.json` mit `bind`, `port`, `instance`, `workers` als Zuordnung von Host-ID zu Manager-HTTPS-Origin, `registry`, Wahlabfrage, mTLS und den oben gezeigten Peer-Typen. Für `/network` auch `broker` und einen Login zum Publizieren hinterlegen. Nur der aktuelle Primary führt `/batch` aus. |
| Verwaltender Host | Dieselbe Node-Anwendung mit `containers` als Zuordnung von Host-ID zu lokalem Base-HTTPS-Origin, etwa `{"mirai":"https://127.0.0.1:19443"}`. `peers` enthält für jeden möglichen Primary `{"kind":"primary","instance":"nova1"}` sowie pro Base `{"kind":"base","host":"mirai"}`. Der Host prüft die Wahl erneut. |
| Native Installation | `sudo sh fleet/install-host.sh` installiert Helfer und systemd-Units. Erst die eingeschränkte `/etc/celestia-fleet/host.json` bereitstellen, dann `sudo systemctl enable --now celestia-fleet`. Der Host kann gleichzeitig Manager und nativer Worker sein. |
| Windows/macOS-Client | mTLS, Wahlabfrage und die Liste der zugelassenen Primary-Adressen. Auf dem verwalteten Desktop ist alternativ zur KVS-Abfrage `reader_bearer_file` für den Wahl-Lesezugang möglich. |

Für eine **leere Docker-Base mit eigenem Abonnement** den Netzwerk-Namespace des vorbereiteten VPN-Sidecars nutzen. Die Alternative mit dem Host als einzigem Abonnenten steht in der [Anleitung](UPDATE-KANAL.md).

```bash
bash fleet/start-base.sh "$IMAGE_ID" mirai /etc/celestia-bases/mirai 19443 container:vpn-mirai
```

Der Port für die Verwaltung wird ausschließlich an Host-Loopback gebunden. Die Base muss den Manager über eine eigens freigegebene Netzadresse erreichen können. Sie sendet ihre Startkennung alle 30 Sekunden, der Manager verwirft veraltete Anmeldungen nach 90 Sekunden. `/execute` ist für eine verwaltete Base gesperrt. Nur der eingetragene Manager darf `/delegate` für die aktuelle Startkennung verwenden. Kein Docker-Socket und kein Rollenverzeichnis werden in die Base durchgereicht.

Für **Bare Metal** `runtime` auf `systemd` setzen, `manager` entfernen und die Primary-Zertifikate als Peers mit Instanznamen eintragen. Das Datenverzeichnis muss `/var/lib/celestia-fleet` sein. `celestia-role@.service` nutzt DynamicUser, ein eigenes Zustandsverzeichnis und SIGTERM. Die alternative Betriebsart `docker` auf dem Host startet pro Version einen eigenen Container aus der lokal gepinnten `image`-ID mit einem schreibgeschützten Rollenverzeichnis. In `embedded` bleibt der Basiscontainer über den Versionswechsel hinweg bestehen und die darin laufenden Celestia-Dienste werden abgelöst.

## 5. Rollen zuweisen und aktualisieren

`initial` aktiviert erlaubte Rollen ab dem ersten verfügbaren Release. `allowed` begrenzt zusätzliche Zuweisungen. `subscribers` nennt die Empfänger des gemeinsamen Broadcasts. Die lokale Auswahl und die Zuordnung zu den Containern stehen in den `subscriptions` des jeweiligen Daemons. Ein explizites Stilllegen des letzten aktiven Dienstes benötigt einen eigenen Betriebsentscheid. Die Fleet-Datenbank synchronisiert sich derzeit nicht automatisch mit der Auth-API.

```bash
python3 celest_batch.py new deploy.json
python3 celest_batch.py add deploy.json assign api-staging laravel
python3 celest_batch.py add deploy.json reconcile api-staging laravel
python3 celest_batch.py add deploy.json status api-staging laravel
python3 celest_batch.py show deploy.json
python3 celest_batch.py run deploy.json --config client.json
```

Unter Linux bietet der installierte Wrapper `celest batch` dieselben Befehle. Windows und macOS nutzen das Python-CLI. Eine Liste umfasst höchstens 128 Aktionen, läuft der Reihe nach und endet beim ersten Fehler. Bereits bestätigte Schritte bleiben bestehen. Relays verarbeiten unabhängige Aufträge auch bei Einzelfehlern weiter. Der lokale Betreiber kann `traffic_hook` auf ein vertrauenswürdiges Programm setzen. Es erhält `probe`, `activate` oder `drain`, gefolgt von Rollenname, Instanz-ID und lokalem Handle. Exitcode 0 bestätigt den Schritt. Für gemeinsam genutzte öffentliche Ports muss dieses Programm das reale Routing und den Abschluss laufender Verbindungen bestätigen. Ohne Hook prüft Celestia den eigenen Heartbeat und die geladenen Extensions.

## 6. Geschützte Quellen

`DownloadType` in der Rollenrichtlinie hat drei Werte. Signierte Release-Metadaten kommen immer vom Paketserver. Eine Nachricht mit einem abweichenden Hinweis ändert die Freigabe nicht.

| Quelle | Voraussetzung |
| --- | --- |
| `PackageServer` | Der Standard liefert das ZIP über eine an Host, Rolle und exakte Version gebundene HTTPS-Route. |
| `CDN` | `cdn` in der Base enthält `origin`, die Application-UUID unter `application` sowie `environment` und `deployment`. Das ZIP muss unter `cdn:Protected:Application/<UUID>/packages/<packageId>.zip` in [NovaCDN](../../../Extensions/Services/NovaServices/NovaCDNService/README.md) für die konkrete Version veröffentlicht sein. Auflösung und Download erhalten jeweils ein Zugriffstoken. |
| `GitHub` | `repositories` in der Base ordnet der Paket-ID ein festes `Owner/Repo` zu. `asset_ids` in der Rollenrichtlinie ordnet jeder freigegebenen Version eine numerische Release-Asset-ID zu. Der API-Aufruf nutzt ein eng begrenztes Token. Beim einmaligen Wechsel auf die signierte GitHub-Asset-Adresse wird der Bearer nicht weitergegeben. |

Für die direkte Nutzung durch andere Ressourcen stellt [fleet_download.py](../fleet_download.py) den geprüften Abruf bereit. Den erwarteten Hash immer aus einer vertrauenswürdigen Freigabe beziehen. Für Rollen gelangen die Daten über den C++-Adapter in den privaten ContentForge-Cache. Der Host verifiziert das eingebettete Manifest, den Dateiinhalt und die Abhängigkeiten nochmals vor dem Start.

## 7. Prüfung und offene Grenzen

`python3 -m unittest discover -s tests` prüft die lokale Logik. `FLEET_TEST_CONTENTFORGE` wählt den gebauten Helfer. Tests mit Broker legen dauerhafte Queues an und löschen Testqueues. Dafür ausschließlich einen leeren, kurzlebigen Testbroker auf Loopback verwenden. `FLEET_TEST_BROKER_TLS` ist ein geschütztes Verzeichnis mit Testdateien `ca.pem` und je einem Paar `.pem` und `.key` für `rabbit`, `publisher` und `mirai`. Der DNS-SAN des Brokers ist `rabbit.internal`. Die Tests brauchen `FLEET_TEST_AMQP` als Pfad zur privaten AMQPS-URL des Testkontos mit Administrationsrechten im Test-vHost `/`, `FLEET_TEST_AMQPS_PORT` und `FLEET_TEST_READER_PASSWORD` als Pfad zum Kennwort von `mirai-reader`. Nur im Test ersetzt die Fixture die Routenprüfung durch Loopback. `FLEET_TEST_ROLE` aktiviert im isolierten Ubuntu-Labor den Test zweier echter Celestia-Prozesse mit dem angegebenen Rollen-ZIP. Für diesen Test im Ubuntu-Image `TMPDIR=/var/lib/celestia-fleet` setzen. Der gesamte Verzeichnispfad muss für die untergeordnete Dienst-UID schreibgeschützt sein.

Die Laborergebnisse und offenen Abnahmen stehen in [Done](../../../Docs/Done.md) und im [Projektstand](../../../Docs/Zusammenfassung/07-Aktueller-Stand.md). Für Produktionsbetrieb bleiben unter anderem das Einrichten der Workload-Identitäten, das Signieren auf der echten Karte, native Host-Abnahme, Routing-Hooks, Überwachung der Queue `celestia.fleet.rejected` und eine Aufbewahrungsregel für alte Volumes, Cache-Dateien und Release-Versionen erforderlich.
