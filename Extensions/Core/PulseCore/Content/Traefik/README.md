# PulseCore für Traefik 3 · optionales Modul 2.0.2

**Dieses Modul setzt einen vorhandenen Traefik-Listener voraus.** Beim normalen Ubuntu-Owner mit NGINX bleibt der Einstieg unverändert. Dort meldet das Dashboard „Not configured“. Der Collector startet keinen Proxy. Weise dem Pilot-Host eine eigene freie IP zu und vermeide einen zweiten Listener auf derselben IP und Port 443.

## Messweg

```mermaid
flowchart LR
    Client -->|HTTPS| T[Traefik]
    T --> G[Rust Gateway]
    P[PulseCore] -->|GET 127.0.0.1:8082/metrics| T
    P -->|TelemetryStore, atomic| F[(samples-v1.json)]
    F -->|read only| C[Celestia Primary]
    C -->|operator session| D[Network Management · Gateways]
```

Der Container teilt den Netzwerk-Namespace des Proxys. Er öffnet keinen Port und erhält weder den Docker-Socket noch Schlüssel, Zertifikate oder den kompletten Secret-Ordner. Jede Instanz erhält ausschließlich ihren eigenen Ausgabeordner. Der C++-Reader verwendet die originale PulseCore-Klasse `TelemetryStore`. Pro Messreihe bleiben maximal 120 Punkte lokal. Die letzte vollständige Messung gelangt bei **Refresh** über das vorhandene Dashboard-Schema ins Portal und in den verbundenen Client.

Der Collector erfasst nur einen Entry Point pro Instanz. Router- und Servicezähler sowie der interne Probe-Port zählen nicht mit. Die HTTP-Werte enthalten alle Anfragen an den ausgewählten Listener, auch aktive Tests, sofern diese darüber laufen. Die gesonderten API-Tests messen weiterhin ihre eigenen Laufzeiten. Addiere die beiden Größen nicht.

## Archiv prüfen und exportieren

Der Owner-Client prüft die komplette Update-Datei, bevor er den separat nutzbaren Docker-Baukontext exportiert. Bei einem bereits separat geladenen Archiv kann man dessen Prüfsumme mit der exportierten Datei vergleichen.

```bash
cd ~/Documents/CelestiaNova
python3 -B -E -s Extensions/Orchestrators/CoreOrchestrator/Content/InfrastructureBoot/scripts/owner_release.py \
  --verify "$HOME/Downloads/Celestia-Nova-Owner-2.0.2.cnupdate" \
  --export-pulse "$HOME/Downloads/PulseCore-Traefik-2.0.2.tar.gz"
shasum -a 256 "$HOME/Downloads/PulseCore-Traefik-2.0.2.tar.gz"
```

Übertrage nur das geprüfte PulseCore-Archiv über deinen vorhandenen authentifizierten Administrationszugang zum Docker-Host. Auf dem Host im Ordner der Datei ausführen.

```bash
sha256sum PulseCore-Traefik-2.0.2.tar.gz
```

Vergleiche den SHA-256-Wert mit dem auf dem Mac. Bei Abweichung abbrechen. Zum Entpacken einen neuen Ordner verwenden.

```bash
mkdir -m 700 pulse-2.0.2 && tar -xzf PulseCore-Traefik-2.0.2.tar.gz -C pulse-2.0.2
export PULSE_DIR="$PWD/pulse-2.0.2"
docker build -t celestia/pulse-traefik:2.0.2 "$PULSE_DIR"
```

## Bestehenden Host-Proxy anschließen

Voraussetzung ist das bestehende Compose-Projekt mit `gateway-host-proxy` und dem zugehörigen Rust-Gateway. Der Primary muss den privaten Ausgabeordner lesen können. Beim aktualisierten Owner auf demselben Docker-Host ist das über den bestehenden Nur-Lese-Mount möglich.

```bash
export PULSE_SNAPSHOT_DIR=/etc/celestia-owner/secrets/celestia/pulse-traefik/local
sudo install -d -o 10001 -g 10001 -m 0700 /etc/celestia-owner/secrets/celestia/pulse-traefik "$PULSE_SNAPSHOT_DIR"
```

1. Vergleiche `$PULSE_DIR/host-proxy.yml` mit der eingebundenen statischen Konfiguration `deploy/network/host-proxy.yml`. Übernimm aus dem Update den Block `metrics.prometheus`, sofern er noch fehlt. Der Entry Point `probe` muss ausschließlich auf `127.0.0.1:8082` innerhalb des Containers lauschen. Die öffentlichen Routen dürfen keinen Zugriff auf `prometheus@internal` erlauben. Die bestehenden TLS- und Routing-Einstellungen beibehalten.
2. Nutze das bisherige Compose-Projekt samt Namen, Arbeitsordner, Umgebungsdatei und allen Overlays weiter. Ergänze als letzte Datei `-f "$PULSE_DIR/pulse.compose.yaml"`. Prüfe zuerst `config --quiet`. Beim unveränderten Standardprojekt im InfrastructureBoot-Ordner kann man die folgenden Befehle verwenden. Der Projektname muss bereits dem laufenden Projekt entsprechen.
3. Der Neustart des Proxys nach einer Änderung der statischen Konfiguration unterbricht Verbindungen. Plane ein Wartungsfenster. Wenn die Metriken bereits aktiv sind, genügt `up -d --no-deps pulse-traefik`.

```bash
pulse_compose() {
  docker compose -f compose.yaml -f deploy/gateway-runtime.compose.yaml \
    -f deploy/gateway-production.compose.yaml -f deploy/gateway-host-proxy.compose.yaml \
    -f "$PULSE_DIR/pulse.compose.yaml" "$@"
}
pulse_compose config --quiet
pulse_compose ps gateway-host-proxy
```

Nur wenn der erwartete laufende Proxy angezeigt wird und die statische Konfiguration geändert wurde, im Wartungsfenster ausführen.

```bash
pulse_compose up -d --no-deps --force-recreate gateway-host-proxy pulse-traefik
pulse_compose ps gateway-host-proxy pulse-traefik
```

Bei einem Proxy-Neubau den Collector ebenfalls neu erstellen, damit dessen Netzwerk-Namespace stimmt. Für das Entwicklungsprojekt mit `gateway` und `celestia-primary` stattdessen `pulse-network.compose.yaml` an den vorhandenen Compose-Aufruf hängen. Das Modul verwendet dort den Listener `gateway`, die Datei `traefik.yml` und einen separaten Nur-Lese-Mount am Primary. Wähle dafür einen eigenen leeren Ausgabeordner für UID 10001.

## Im Dashboard prüfen

- Beim Owner erhält nur das konfigurierte Owner-Konto das Leserecht. In einer eigenen Primary-Konfiguration benötigt der Operator das Netzwerk `internal`, `packages: true`, `ingress: true` und den Menüeintrag `gateways`. Die Ansicht hat keine Steuerbefehle.
- Öffne **Network Management → Gateways → Traefik · local**. Rufe eine reguläre Route über den Traefik-Listener auf. Warte 15 bis 30 Sekunden und klicke **Refresh**. Ohne erste HTTP-Anfrage bleibt der Zustand „Waiting for the first HTTP request“. Ohne Traffic im beobachteten Zeitraum sind die Latenzen leer.
- Die Messung erfolgt alle 15 Sekunden über die letzten vier Intervalle, maximal rund eine Minute. Die Raten verwenden die tatsächlich verstrichene Zeit. p95 ist eine Histogrammgrenze. Über dem letzten Bucket erscheint eine Untergrenze. Ein Wechsel der Prozess-ID über die Startzeit, ein Zählerrückgang oder eine Messlücke verwirft den bisherigen Vergleich. Nach 45 Sekunden verfallen die Werte. Ein Fehler im Collector ist keine Ausfallmeldung für die Auth API.
- Ein entfernter Docker-Host meldet sich durch dieses Archiv allein nicht am Primary an. Pro Quelle muss der aktuelle Snapshot vertrauenswürdig unter `/run/secrets/pulse-traefik/<host>/samples-v1.json` im Primary erscheinen, mit UID 10001 und Modus 0600. Die Implementierung liest bis zu 16 getrennte Quellen. Für den ersten Pilot müssen Proxy und Primary denselben Host oder bereits einen geschützten Snapshot-Transport nutzen. Niemals den Probe-Port ins Netz veröffentlichen.
- Zum Abschalten `pulse_compose stop pulse-traefik` und das Overlay aus dem Projekt entfernen. Das Portal blendet die Messwerte nach spätestens 45 Sekunden aus. Ein bestehender NGINX-Listener, der Rust-Gateway und DNS bleiben unverändert.
