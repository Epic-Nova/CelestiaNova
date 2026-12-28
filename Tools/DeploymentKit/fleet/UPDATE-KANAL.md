# Update-Kanal einrichten

[Großes Beispiel](../../../Docs/Zusammenfassung/Diagramme/11-update-server-a.png) · [Rollen und Fristen](../../../Docs/Zusammenfassung/13-Paketserver-und-Updates.md) · [Tests](../../../Docs/Done.md)

Ein Publisher pro Umgebung sendet eine gemeinsame Liste an `celestia.fleet.releases`. RabbitMQ kopiert sie in die dauerhafte Queue jedes eingeschriebenen Abonnenten. Jeder Host filtert lokal. Nur der Primary darf über den Manager einen Abgleich ausführen lassen. Der Primary holt mit seinem Controllerzugang über `/v1/fleet/approve/<host>/<rolle>` den Digest der aktuell zugewiesenen Zielversion ab. Der Worker vergleicht diese Freigabe mit dem aktuellen Plan des Paketservers. Ein zwischenzeitlicher Versionswechsel bricht den alten Auftrag ab. Eine Nachricht allein berechtigt weder zum Download noch zum Austausch eines Dienstes.

## 1. Eigenes Brokerprofil

Die Vorlagen gelten für einen **dedizierten** RabbitMQ-4-Knoten mit systemd, WireGuard, iproute2 und nftables. Andere RabbitMQ-Dienste und gemeinsame Broker behalten ihre eigene Konfiguration. Für jede Umgebung einen getrennten vHost einrichten. Beispielwerte für das interne Netz sind `wg-updates`, `10.72.0.2`, `rabbit.internal` und `staging`.

1. Den Broker und jeden Abonnenten, Publisher, Relay und Sender als eigene WireGuard-Peers einschreiben. WireGuard verwendet eigene Schlüssel und ChaCha20-Poly1305. Nur die benötigten Tunneladressen als AllowedIPs zulassen. Der Broker muss vom Client über das gewählte Interface erreichbar sein. Für den Publisher auf derselben Maschine eine eigene Netzwerk-Namespace mit VPN-Peer verwenden. Eine lokale Route über `lo` wird abgewiesen.
2. Auf der geschützten CA mit dem [KeyForge-Aufruf](../../../Docs/KEYFORGE.md) je Identität ein separates Blatt ausstellen. Die CA einmalig initialisieren. Der CLI-Schalter `--keyforge-client` stellt nur Client-Zertifikate aus. Für den Broker `--keyforge-internal` verwenden. Beide Schlüssel sind ECDSA P-256.

```bash
pki_action --keyforge-internal rabbit.internal
pki_action --keyforge-client publisher.internal
pki_action --keyforge-client relay1.internal
pki_action --keyforge-client server-a.internal
pki_action --keyforge-ca certificate | jq -er .certificate > ca.pem
```

3. Über den geschützten Provisionierungsweg je Dienst nur dessen eigenes Paar aus `$KEYFORGE_PKI_ROOT/<id>/fullchain.pem` und `privkey.pem` sowie das öffentliche CA-Zertifikat zustellen. Den CA-Fingerabdruck unabhängig vergleichen. Auf dem Broker die Dateien als `/etc/rabbitmq/keyforge/{rabbit.pem,rabbit.key,ca.pem}` bereitstellen. Das Verzeichnis gehört dem RabbitMQ-Konto mit Modus 0700, der private Schlüssel hat Modus 0600. Die Clients verwenden die Pfade aus [host.example.json](host.example.json). Der CA-Schlüssel bleibt bei KeyForge.
4. [rabbitmq.conf](rabbitmq.conf), [advanced.config](advanced.config), [rabbitmq-env.conf](rabbitmq-env.conf) und [updates.nft](updates.nft) nach `/etc/rabbitmq/` übernehmen. [Das systemd-Drop-in](rabbitmq-server.service.conf) gehört nach `/etc/systemd/system/rabbitmq-server.service.d/celestia-updates.conf`. Vor dem ersten Start die IP, Interface- und Unit-Namen anpassen. Bei einer bestehenden Installation zuerst Bestand und Knotennamen prüfen. Eine Änderung des Erlang-Knotennamens würde einen anderen Datenpfad wählen.
5. Das Drop-in startet nach wg-quick und lädt die Regeln vor dem Broker. Die Regeln verwerfen eingehende Verbindungen zu 5671 außerhalb des Tunnels und sperren externe Standardports für Management, Metriken und Erlang. Nur AMQPS über die Tunneladresse zulassen. Keine öffentlichen Docker-Portfreigaben. Zusätzliche Plugins und eigene Ports gesondert absichern.
6. Mit `systemctl daemon-reload` und anschließend `systemctl start rabbitmq-server` starten. Mit `rabbitmq-diagnostics listeners`, `nft list table inet celestia_updates` und einem Verbindungsversuch außerhalb des VPN prüfen. Der AMQP-Listener muss ausschließlich an der VPN-IP auf 5671 erreichbar sein.

TLS 1.3, `TLS_AES_256_GCM_SHA384`, ECDSA P-256 und ein gültiges Clientzertifikat sind im Brokerprofil verpflichtend. Der Client prüft die interne CA und den DNS-SAN, verwendet für TCP die explizite VPN-IP, prüft die Route und bindet den TLS-Socket an das WireGuard-Interface. Eine abweichende Cipher Suite stoppt den Handshake vor dem AMQP-Login. Es gibt keinen Klartext- oder Internet-Ersatzweg.

## 2. Konten und Berechtigungen

Je Prozess ein Brokerkonto mit starkem eigenem Kennwort über den geschützten Administrationsweg anlegen, den Gastzugang entfernen und den passenden KeyForge-KVS-Eintrag vorbereiten. Der mTLS-Nachweis und das KVS-Konto werden getrennt geprüft. Das Beispiel trennt Publisher, Relay, Sender und Leser. Nur der Publisher bindet die Host-Queues. Bei Bedarf die Namen in den Ausdrücken zusätzlich auf konkrete Hosts einschränken.

```bash
rabbitmqctl add_vhost staging
rabbitmqctl set_permissions -p staging mirai-reader '^$' '^$' '^celestia\.fleet\.host\.mirai$'
rabbitmqctl set_permissions -p staging server-a-reader '^$' '^$' '^celestia\.fleet\.host\.server-a$'
rabbitmqctl set_permissions -p staging sender '^$' '^amq\.default$' '^$'
work='^(Updates|celestia\.fleet\.(immediate|1m|5m|10m|30m|1h|rejected))$'
rabbitmqctl set_permissions -p staging relay "$work" '^amq\.default$' "$work"
rabbitmqctl set_permissions -p staging publisher \
  '^(Updates|celestia\.fleet\.(immediate|1m|5m|10m|30m|1h|rejected|releases|host\.[a-z0-9.-]+))$' \
  '^(amq\.default|celestia\.fleet\.(releases|host\.[a-z0-9.-]+))$' '^celestia\.fleet\.releases$'
```

Die private Auftragsqueue `Updates` und der öffentliche Hinweis-Exchange im VPN erfüllen unterschiedliche Aufgaben. Der Standard-Exchange erlaubt internen Sendern die Zustellung an Queues des vHosts. Solche Konten gehören ausschließlich auf vertrauenswürdige Controller. Leser erhalten keinerlei Schreib- oder Konfigurationsrecht. Beim Entfernen eines Hosts den Zugang in RabbitMQ und KeyForge sperren, offene Sitzungen schließen, die Bindung und die verwaiste Queue entfernen und den VPN-Peer austragen. Die Liste im Publisher entzieht allein keine Rechte. Für Zertifikatswechsel neue Paare ausrollen, danach den TLS-Cache des Brokers leeren und Verbindungen erneuern. Ein KeyForge-Widerruf allein beendet keine aktiven Sitzungen.

## 3. Abonnent und lokale Auswahl

`subscribers` in [policy.example.json](policy.example.json) enthält die Empfänger des gesamten Kanals. Die Zuordnung von Rollen zu regulären Zielinstanzen bleibt bei `hosts`. Jeder Abonnent braucht den vollständigen `broker`-Block, `keyforge`, `relays`, eine eigene `host`-ID und seine lokalen `subscriptions`. Die VPN-IP wird unabhängig von der TLS-Identität festgelegt. Die Konfiguration vor dem Start des Publishers und der Daemons verteilen.

**Verwaltender Host als Abonnent.** Für mehrere Container auf Server A nur `server-a` als Empfänger eintragen. Im Manager zum Beispiel diese Felder mit der übrigen [Node-Konfiguration](README.md) kombinieren.

```json
{
  "host": "server-a",
  "containers": {
    "mirai": "https://127.0.0.1:19443",
    "api-staging": "https://127.0.0.1:19444"
  },
  "subscriptions": [
    {"host":"mirai","role":"dns","package":"net.epicnova.role.coredns","channel":"stable"},
    {"host":"api-staging","role":"laravel","package":"net.epicnova.role.laravel","channel":"stable"}
  ]
}
```

Der Manager darf beim Relay nur für diese Ziel-IDs `reconcile` anfordern. Für die beiden Bases `updates_via_manager: true` setzen und deren eigene `subscriptions`, `broker` und RabbitMQ-Zugangsdaten weglassen. Die Bases melden über ihre mTLS-Anmeldung alle 30 Sekunden laufende Pakete und Versionen. Eine fehlende oder über 90 Sekunden alte Registrierung sperrt den Container. Die nächste Wiederholung oder ein manueller Abgleich holt ihn nach.

**Eigenes Abo der Base.** Alternativ verwendet die Base [host.example.json](host.example.json) mit eigener Queue, KVS-Identität und einem im Container sichtbaren WireGuard-Interface. Für einen VPN-Sidecar dessen Netzwerk-Namespace über `container:<name>` als fünftes Argument von `start-base.sh` wählen. Der Sidecar muss Port 9443 nur an den angegebenen Loopback-Port des Hosts veröffentlichen. Die Base benötigt keine Rechte zur Konfiguration des Tunnels. Ein einfaches Bridge-Netz genügt nur bei Verwaltung durch den Host. Für Bare Metal entfallen Manager und Containerliste. Die lokale Rolle benötigt ebenfalls eine Subscription.

## 4. Versand, Wiederholung und Frist

- Die Freigabezeit des Paketservers bestimmt das nächste feste UTC-Fenster. `update_window` unterstützt `immediate`, `1m`, `5m`, `10m`, `30m`, `1h`. Bei fehlender Vorgabe gilt eine Stunde für Feature- und Major-Wechsel. Erstveröffentlichungen und Patches der gleichen Major-/Minor-Linie gehen sofort hinaus.
- Der Publisher prüft alle zwei Sekunden und fasst bis zu 128 Freigaben zusammen. Die SQLite-Tabelle `fleet_broadcast` speichert den letzten bestätigten Versand je Rolle, Paket und Kanal. Zwischenstände derselben Rolle werden durch die jüngste fällige Version ersetzt. Ein Absturz vor der Bestätigung kann den Hinweis wiederholen.
- Spätere Zeitfenster wiederholen den aktuellen Stand. Sofortige Hinweise werden in den ersten fünf Minuten frühestens nach 30 Sekunden und danach frühestens nach fünf Minuten wiederholt. Lokale Versionsprüfung und der Rollout-Zustand verhindern die erneute Installation. Veraltete, nicht passende und fremde Rollen lösen keinen Download aus.
- Der Host sendet lokale Treffer sofort zum Relay. Die Auslauffrist bleibt separat. Für Patches zählt die erste Rollenfreigabe plus 300 Sekunden, bei Feature-Wechseln die erfolgreiche Aktivierung plus `feature_seconds`. Ein gezielter Stopp läuft ausschließlich über den privaten Auftragsweg und setzt einen gesunden Ersatz voraus.

Bei der Umstellung zuerst Release-Server und Primary mit dem neuen Freigabe-Endpunkt aktualisieren. Danach Publisher starten, die Bindungen prüfen und dann die Abonnenten starten. Alte Host-Nachrichten mit direkten Jobs werden verworfen. Laufende Zuweisungen nach dem Wechsel über die Batch-CLI prüfen. Erst nach Staging-Abnahme die Produktionsidentitäten und signierten Artefakte einspielen.
