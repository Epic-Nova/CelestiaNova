# Gemeinsame ValveCore-Limits für Rust-Gateways

Das [lokale Regelwerk](../../../Extensions/Core/ValveCore/ValveCore.json) gilt immer. Jeder öffentliche Listener kann zusätzlich ein gemeinsames Budget buchen. Die aktivierten Eingänge verwenden dazu denselben Redis-Writer, denselben Namespace, denselben HMAC-Schlüssel und dieselben Richtlinien. Ohne Konfigurationsdatei bleiben alle Zähler lokal.

## Einrichten

1. Einen privaten Redis-Writer mit TLS 1.3, Clientzertifikatspflicht und einem gültigen Servernamen einrichten. Ein Verbindungsziel im WireGuard-Netz mit kurzer Latenz wählen. Eine eigene Redis-Instanz mit `maxmemory-policy noeviction`, Speicherüberwachung und der gewünschten Persistenz einrichten. Verlorene Redis-Daten setzen globale Budgets zurück. Bei HA muss die konfigurierte Adresse zum aktuellen Writer führen. Der Client folgt keinen Redis-Cluster-Umleitungen.
2. Pro Listener ein Clientzertifikat aus KeyForge und einen Redis-Benutzer nur für die vorgesehenen Schlüssel vergeben. Die folgende ACL ist ein Muster für Redis 7. `<Passworthash>` durch den SHA-256-Hash des echten, zufälligen Passworts ersetzen. Auf einer eigenen Instanz den Standardzugang deaktivieren.

```text
user ingress01 on #<Passworthash> ~valve:staging:* -@all +evalsha +script|load +time +get +set
```

3. Je Listener ein privates Verzeichnis mit `0700` bereitstellen. Alle Dateien als reguläre, einzeln verlinkte Dateien mit `0600` für die Dienst-UID bereitstellen. Passwort und unabhängigen HMAC-Schlüssel als zwei zufällige Zeichenfolgen mit jeweils 32 bis 256 druckbaren ASCII-Zeichen ablegen. Private Schlüssel gehören außerhalb von Git und Image.
4. Eine `cluster.json` im Verzeichnis anlegen. Die Adresse im Beispiel gehört zu einem isolierten Labor.

```json
{
  "namespace": "staging",
  "address": "10.44.0.8:6380",
  "hostname": "valve.network.epicnova.net",
  "ca_file": "/run/valve/ca.pem",
  "cert_file": "/run/valve/client.pem",
  "key_file": "/run/valve/client-key.pem",
  "username": "ingress01",
  "password_file": "/run/valve/redis-password",
  "identity_key_file": "/run/valve/source-key",
  "timeout_ms": 150,
  "max_pending": 256
}
```

5. In InfrastructureBoot `CELESTIA_VALVE_DIRECTORY` auf das Verzeichnis des Hosts setzen. Bei einer Rolle `gateway-pool` gilt die [Pool-Ergänzung](../../../Extensions/Orchestrators/CoreOrchestrator/Content/InfrastructureBoot/deploy/gateway-pool-valve.compose.yaml). Ohne Pool gilt die [Direkt-Ergänzung](../../../Extensions/Orchestrators/CoreOrchestrator/Content/InfrastructureBoot/deploy/gateway-direct-valve.compose.yaml) für den öffentlichen `gateway-runtime`. Bei direktem Compose-Aufruf die jeweilige Datei mit `-f` nach den Basisdateien übergeben. Im nativen Betrieb `NOVA_VALVE_CLUSTER_FILE` auf den absoluten Dateinamen setzen. Ein privater Worker akzeptiert die Kombination mit `GATEWAY_PRIVATE_POOL_WORKER=1` nicht. Bei vorgeschaltetem HAProxy die [Vertrauensgrenze für PROXY v1](../../../Docs/REGIONALES-ROUTING.md#valvecore-einstellen) beachten.

## Betrieb und Fehlerfälle

- ValveCore prüft zuerst lokal. Bei Erfolg bucht das [Lua-Skript](src/bucket.lua) mit der Redis-Uhr atomar die Endpunktklasse und bei hoher Last gegebenenfalls das strengere Zusatzbudget. Bei einer zentralen Ablehnung bleibt die lokale Buchung bestehen. Ein erschöpftes Budget liefert `429` und `Retry-After`. Als Redis-Schlüssel dient ein gekürzter HMAC der Quell-IP bzw. des IPv6-/64-Präfixes. Der Inhalt enthält Regelwerte, Zeitpunkt und Guthaben.
- Der Listener verwendet eine multiplexierte TLS-Verbindung. `max_pending` begrenzt gleichzeitige Buchungen je Prozess auf 1 bis 4096. `timeout_ms` begrenzt die Wartezeit einschließlich Verbindungsaufbau auf 10 bis 2000 ms. Der zusätzliche Netzweg betrifft jede lokal zugelassene normale Anfrage. Die Werte anhand gemessener Last und Latenz wählen.
- Bei Überlastung, ungültigem Redis-Ergebnis oder Verbindungsverlust folgt `503`. Es gibt keinen Wiederholungsversuch einer möglicherweise bereits gebuchten Anfrage. Nach einem Verbindungsfehler wartet der Listener vor der nächsten Verbindung eine halbe Sekunde. Eine Anfrage auf `GET /gateway/v1/status` am Standardhost ohne Token und Query bleibt lokal begrenzt. Die Erreichbarkeit dieses Endpunkts allein belegt daher keine erfolgreiche Redis-Buchung. Einen regulären Testabruf zusätzlich überwachen.
- Regelabweichungen an einer vorhandenen Quelle sperren deren betroffene Klasse bis zum Ablauf des alten Schlüssels. Für geänderte Limits eine koordinierte Umstellung und den Abbau der alten Buckets einplanen. Der Wechsel des Namespace oder des HMAC-Schlüssels erzeugt frische Budgets. Beim Rollout keine alten und neuen Schlüssel mischen.

## Nachweis

Im [Integrationstest](../../../Extensions/Services/Infrastructure/NovaLoadBalancerService/Tests/cluster_limits.py) teilen sich zwei unabhängige Celestia-Eingänge das Login-Budget. Nach fünf Anfragen auf wechselnden Eingängen muss die sechste scheitern, während Lesezugriffe weiter funktionieren. Der Test beendet ausschließlich seinen temporären Redis-Server, prüft den Ausfall und startet ihn erneut.

```sh
export NOVA_TEST_REDIS="$(command -v redis-server)"
python3 -B Extensions/Services/Infrastructure/NovaLoadBalancerService/Tests/test_ingress.py \
  "$INGRESS_HOST" "$INGRESS_LIBRARY" "$GATEWAY_TEST_HOST"
```

Der Test verwendet dieselbe isolierte Prüfidentität auf beiden Eingängen. Im Betrieb pro Listener eigene Schlüssel und Zertifikate ausstellen. Die [Testanleitung](../../../Extensions/Services/Infrastructure/NovaLoadBalancerService/README.md) beschreibt den Bau der Programme.
