# Regionale Gateway-Reserve

Der Controller steuert die Anzahl der **aktiven, bereits gestarteten** Rust-Gateways je Region und Pool. Die Celestia Server Registry nimmt eine Reserve aus der Verteilung oder lässt sie nach einer erneuten Prüfung zu. Bestehende Anfragen laufen zu Ende. Die Prozesse bleiben warm und erhalten weiter Sicherheitsupdates. Neue Hosts, Container und Zertifikate müssen vorher über Fleet und KeyForge bereitgestellt sein. Der Controller startet keine Shell-Befehle und braucht keinen Docker-Socket.

| Signal | Reaktion mit den Standardwerten |
| --- | --- |
| Ein Beobachter misst mindestens 75 % Auslastung über drei neue Messungen, oder ein Basisziel verliert so lange seine HTTP- oder Workload-Verfügbarkeit | Ein gesundes Reserve-Gateway mit `standby` geht nach Prüfung auf `ready`. Die Registry fährt das Routinggewicht über 30 Sekunden hoch. |
| Alle Beobachter liegen 24 Messungen bei höchstens 25 % | Die am wenigsten beschäftigte aktive Reserve geht auf `standby`, wenn beide Basis-Hosts verfügbar sind und die verbleibende Kapazität unter der oberen Schwelle bleibt. |
| Keine freie Reserve bei anhaltender Last | `no-healthy-reserve` im Journal. Weitere Kapazität bereitstellen oder die gestörten Dienste prüfen. |
| Fehlende, mindestens zehn Sekunden alte, rückläufige oder widersprüchliche Daten, laufender Versionswechsel, ungültige Wahl oder nicht bestätigter Auftrag | Keine neue Skalierungsentscheidung. Bei unklarer Übertragung den Zustand erneut lesen. |
| Wiederholte Zeitstempel | `duplicate`. Dieselbe Messung zählt nur einmal. |

Pro Ziel zählt der höchste Wert aus belegten Plätzen, der Prognose des Rust-Eingangs und dem gemeldeten Auslastungsprozent des Gateways. Der Controller gewichtet nach Platzlimit und wertet jede Eingangsdatei separat aus. Ein stark belasteter Standort löst keine Skalierung für fremde Regionen aus. Das Wiederholungsintervall des Timers liegt bei zwei Sekunden nach Abschluss. Für jede Änderung wird vor dem Versand eine Sperrfrist von 60 Sekunden dauerhaft erfasst. Deshalb sind die Fenster in Messungen angegeben.

Jede Messung im ausgewählten Pool muss für `group`, `region`, `environment`, `deployment`, `shard` und `workload_cluster` mit der Controller-Konfiguration und der gewählten Registry übereinstimmen. Fehlt bei einem Ziel ein Pflichtfeld oder stammt es aus einem anderen Sicherheitsbereich, scheitert der Lauf. Ein gleichnamiger Staging-Pool darf keinen produktiven Dienst skalieren.

Ein Gateway kann reguläre HTTP-Anfragen bearbeiten, obwohl seine Datenbank keine Schreibzugriffe zulässt. Meldet ein Basisziel `workload_eligible=false`, zählt das als Lastsignal und blockiert die Verkleinerung. Ein geparktes Ziel ist erwartungsgemäß für beide Anfragearten aus der Verteilung genommen. Es muss bei allen Beobachtern die unabhängige Direktprüfung `workload_ready=true` bestehen, bevor der Controller seine Freigabe beantragt. Der Primary prüft das Ziel danach selbst. Bei dateibasierter Speicherung steht `workload_cluster` in Controller, Peer und Telemetrie explizit auf `null`. Der Rust-Eingang prüft in diesem Modus nur die normale Betriebsbereitschaft.

## Einrichtung

1. Alle Registry-Knoten, Fleet-Hosts, Rust-Eingänge und Messdienste auf den Stand mit `standby` und den vollständigen Messfeldern bringen. Erst danach die Skalierung aktivieren. Für die Basis zwei verschiedene Host-Manager und für jede Reserve eine eigene Fleet-Rolle auf einem zugelassenen Host vorsehen. Der [regionale Gateway-Pool](../gateway-regional.example.json) braucht für jeden Slot die zugehörige `region`. Sie muss dem Feld `registry.site` im Inventar entsprechen. Für alle Slots gelten `network=first`, `service=novagatewayservice`, `probe=gateway`, ein HTTPS-Upstream sowie derselbe Shard und dieselbe Betriebsart. Ein dateibasierter Primary gehört ausschließlich in die Basis.
2. Ein eigenes Clientzertifikat für diesen Pool und diese Region ausstellen. Unter `listener.peers` in der privaten [Registry-Konfiguration](../../../celestia/server_registry.py) den SHA-256-Fingerabdruck des DER-Zertifikats als 64 kleine Hex-Zeichen eintragen. Der Wert ist das angepasste [Peer-Beispiel](peer.example.json). Jede innere Liste bezeichnet die vorab registrierten Blue/Green-IDs einer Host-Rolle. Ausschließlich existierende Slots angeben. Die Beispiele verwenden gemeinsam den PostgreSQL-Cluster `live-shared`. Bei der Anpassung auf die exakte Cluster-ID sowie übereinstimmende Umgebung und Deployment achten. Dieser Peer hat nur Zugriff auf `GET` und `POST /v1/server-registry/capacity` beim aktuell gewählten Celestia-Primary über mTLS 1.3. Er kann die Basis, fremde Dienste und manuell gesperrte Instanzen nicht umschalten.
3. Pro Eingang ein eigenes Verzeichnis mit Modus `0700` für die UID des Ingress-Prozesses anlegen. Im Rust-Pool `regional.telemetry_dir` auf `/run/ingress-telemetry` setzen. Das [Compose-Overlay](ingress-telemetry.compose.yaml) ergänzt den [Basisdienst](../../../gateway-pool.compose.yaml) um genau ein beschreibbares Verzeichnis. Nach Setzen der üblichen Compose-Variablen die zusammengeführte Konfiguration prüfen.

```sh
export CELESTIA_INGRESS_TELEMETRY_DIRECTORY=/run/celestia-scale/fra-a
docker compose -f ../../../gateway-pool.compose.yaml -f ingress-telemetry.compose.yaml config
```

4. Für entfernte Eingänge den [Messdienst](observer.py) pro privatem Host einrichten. Er liest ausschließlich die atomar publizierte Datei `ingress.json`. Das Dienstkonto `celestia-ingress` muss dieselbe effektive Host-UID wie der Container haben. Die [Observer-Konfiguration](observer.example.json) unter `/etc/celestia/observer/fra-a.json` mit Modus `0600` für das Dienstkonto installieren. Nur auf der eigenen privaten WireGuard-Adresse oder Loopback lauschen und die Firewall auf den Controller begrenzen. Pro Eingang ein eigenes Serverzertifikat mit passendem DNS-Namen verwenden. Für die Abfragen ein eigenes Clientzertifikat ausstellen und dessen SHA-256-Fingerabdruck als `peer_sha256` eintragen. Das Zertifikat für die Registry bleibt getrennt. Der [Dienst](celestia-observer@.service) gibt nur Lastwerte per `GET /v1/ingress/load` über mTLS 1.3 aus. Uhren synchronisieren.

```sh
install -m 0644 celestia-observer@.service /etc/systemd/system/
systemctl daemon-reload
systemctl enable --now celestia-observer@fra-a.service
```

5. Pro Pool und Region einen Controller auf einem vertrauenswürdigen Rechner mit Python ab 3.10 betreiben. Unter `observers` die HTTPS-Ursprünge aller zugehörigen Eingänge mit Port angeben. Der Abruf erfolgt parallel mit bis zu acht Verbindungen. Bei lokaler Auswertung dürfen die Einträge alternativ absolute Pfade auf `ingress.json` mit Modus `0600` unter der UID des Controllers sein. Sind alle Quellen lokal, entfällt `observer_client`. Die Ingress-Container dürfen keine privaten Schlüssel des Controllers lesen können.
6. Die [Controller-Konfiguration](controller.example.json) anpassen und als `/etc/celestia/autoscale/live-fra.json` mit Modus `0600` für das eigene Dienstkonto `celestia-scale` installieren. Die Registry-Adresse muss dem gewählten Primary folgen und zum TLS-Zertifikat passen. Für jeden Controller ein eigenes Zustandsverzeichnis nutzen. Der [Dienst](celestia-autoscale@.service) erwartet den Deployment-Baum unter `/opt/celestia/deploy`, legt sein Zustandsverzeichnis mit Modus `0700` an und läuft einmal je Aufruf. Der [Timer](celestia-autoscale@.timer) bleibt bis zur ausdrücklichen Aktivierung aus.

```sh
install -m 0644 celestia-autoscale@.service celestia-autoscale@.timer /etc/systemd/system/
systemctl daemon-reload
systemctl start celestia-autoscale@live-fra.service
journalctl -u celestia-autoscale@live-fra.service -n 10
```

7. Das Beispiel meldet `disabled`. Nach Prüfung der Zuordnungen `enabled` auf `true` setzen und mit `systemctl enable --now celestia-autoscale@live-fra.timer` aktivieren. Je Auftrag prüft der Primary die Wahlperiode und die höchste Instanzrevision des Pools erneut. Vor dem Parken müssen die Basisziele einschließlich der gemeinsamen Workload-Datenbank die direkte HTTPS-Prüfung bestehen. Beim Reaktivieren gilt diese Prüfung für das Reserve-Gateway. Ein Update mit zwei gleichzeitig belegten Slots blockiert Entscheidungen bis zur abgeschlossenen Übergabe. Die neue Version startet nach erfolgreicher Freigabe aktiv.

Zum Abschalten den Timer deaktivieren, den letzten Dienstlauf abwarten und `enabled` auf `false` setzen. Geparkte Instanzen bleiben geparkt. Um alle Reserven freizugeben, mit derselben mTLS-Identität den aktuellen Kapazitätsstand abrufen und je gesundem `standby`-Ziel einmal ein JSON-Objekt mit `action=resume`, `id`, `term` und `generation` an denselben Pfad senden. Vor jedem weiteren Auftrag den Stand neu laden. Vor einem Rollback auf eine ältere Registry-Version alle geparkten Reserven reaktivieren und die replizierten Snapshots prüfen.

## Isolierte Tests

Aus diesem Ordner mit Python und OpenSSL starten. Der erste Lauf verwendet synthetische Eingangsdateien und echte lokale TLS-Verbindungen. Der zweite benötigt den gebauten Rust-Dienst mit seinem Testhost. Er prüft den Abruf der tatsächlichen Messdatei über mTLS, offene Anfragen während einer Umschaltung, Last einer anderen Region, den Verlust der Datenbankbereitschaft bei weiterhin gesunden HTTP-Routen und die erneute Freigabe per mTLS.

```sh
python3 -IB test_autoscale.py -v
LD_LIBRARY_PATH="$LIBDIR" python3 -IB live_ingress.py "$INGRESS_TEST_HOST" "$LIBDIR/libNovaLoadBalancerService-Production.so"
```
