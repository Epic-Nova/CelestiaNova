# Regionale Eingänge mit GeoDNS oder Anycast

**PROXY v1 ist für die mitgelieferte HAProxy-Konfiguration erforderlich.** In `pool.json` die tatsächlichen privaten Quelladressen der beiden lokalen HAProxy-Knoten unter `trusted_proxies` eintragen, etwa `["10.77.10.9","10.77.10.10"]` für Frankfurt. Der Rust-Eingang erwartet von diesen Adressen vor TLS eine PROXY-Zeile. Die Firewall lässt nur diese Peers zu. Die lokale Containerprüfung auf Loopback bleibt direkt über TLS erreichbar. Ein öffentlicher Rust-Eingang ohne HAProxy braucht eine leere Liste und gewöhnliches TLS. [ValveCore und Betrieb](../../../../../../../../Docs/REGIONALES-ROUTING.md).

Je Region nehmen zwei HAProxy-Instanzen Verbindungen aktiv an. Jede verteilt neue TCP-Verbindungen nach `leastconn` an die beiden **lokalen** privaten Rust-Eingänge. Das begrenzt zusätzliche Netzwege und vermeidet Schleifen zwischen öffentlichen Adressen. Die TLS-Sitzung des Clients endet in Rust. Dort gelten weiterhin die Regeln für Host, Token, Umgebung, Deployment, Shard und Updatezustand.

| Beispielregion | Öffentliche Knoten | Private Rust-Eingänge | Optional gemeinsame IPv4-VIP |
| --- | --- | --- | --- |
| Frankfurt | `fra-a` 192.0.2.10 und `fra-b` 192.0.2.11 | 10.77.10.11 und 10.77.10.12 | 203.0.113.10 |
| Virginia | `iad-a` 198.51.100.10 und `iad-b` 198.51.100.11 | 10.77.20.11 und 10.77.20.12 | 203.0.113.10 |

Alle Adressen und AS-Nummern sind Beispiele. Für einen öffentlichen Namen nur Regionen mit identischer Berechtigung und zulässiger Datenverarbeitung zusammenfassen. Für regional gebundene Dienste eigene Namen, DNS-Endpunktlisten und bei Anycast eigene VIPs verwenden. Ein DNS-Präfix ist keine Sicherheitsgrenze.

## 1. Lokales Paar einrichten

Linux, Python ab 3.11 mit OpenSSL und HAProxy 3.0 bereitstellen. Das [Manifest](regions.example.json) als `/etc/celestia-edge/regions.json` installieren. Alle Eingänge, Knoten und Vertrauensanker anpassen. Pro Knoten ist eine kanonische IPv4- oder IPv6-Unicast-Adresse zulässig. Die internen Ziele liegen im privaten IPv4-Netz. Für reinen GeoDNS-Betrieb sind die VIP und alle vier BGP-Felder je Knoten zusammen entfernbar.

1. Je Region den [Rust-Pool](../../gateway-pool.compose.yaml) zweimal mit unterschiedlichen privaten Host-Adressen starten. Beide brauchen ein gültiges Zertifikat für `gateway.api.epicnova.net` und `auth.api.epicnova.net`. Die [regionale Pool-Konfiguration](gateway-regional.example.json) setzt einen gemeinsamen Workload-Cluster voraus. Pro Standort `regional.local`, die erlaubten Regionen der Gruppe und die zulässigen Auth-Verifier anpassen. Für getrennte Sicherheitsbereiche eigene Verifier-Pools verwenden. Die Telemetrie benötigt das [Compose-Overlay](autoscale/ingress-telemetry.compose.yaml) und pro Eingang ein eigenes privates Verzeichnis. Ohne diese Ausgabe das optionale Feld `telemetry_dir` entfernen. TCP 443 an diesen Adressen nur für die lokalen HAProxys öffnen. Für Virginia die beiden privaten HAProxy-Quellen der Region als `trusted_proxies` einsetzen. Standortfremde Adressen bleiben gesperrt.
2. Auf jedem öffentlichen Knoten [regional_edge.py](regional_edge.py) unter `/opt/celestia-edge/` und [haproxy.cfg](haproxy.cfg) für einen dedizierten HAProxy installieren. Programme, Konfiguration und CA-Bundle sind nur durch Administratoren änderbar. Der Dienstbenutzer `celestia-edge` braucht Lesezugriff auf Manifest und CA-Bundle. Der HAProxy braucht den öffentlichen Vertrauensanker und die Erlaubnis zum Binden an TCP 443.
3. Je Knoten die HAProxy-Variablen erzeugen und prüfen. Für Anycast im folgenden Beispiel **zusätzlich** bei `env` und `check` jeweils `--anycast` anhängen und zuerst Abschnitt 3 beachten. Der Befehl `env` gibt nur geprüfte Zuweisungen aus. Er verändert keine Netzkonfiguration.

```sh
cd /opt/celestia-edge
python3 -B regional_edge.py env /etc/celestia-edge/regions.json fra-a > /etc/celestia-edge/bindings.env
set -a
. /etc/celestia-edge/bindings.env
set +a
haproxy -c -f /etc/haproxy/haproxy.cfg
```

Die geprüfte Datei über `EnvironmentFile=/etc/celestia-edge/bindings.env` im systemd-Dienst für HAProxy hinterlegen und diesen starten. Vor der ersten Freigabe beide privaten Ziele prüfen. Die lokale Einmalprüfung muss erfolgreich sein.

```sh
python3 -B /opt/celestia-edge/regional_edge.py check /etc/celestia-edge/regions.json fra-a
```

[celestia-edge@.service](celestia-edge@.service) unter `/etc/systemd/system/` installieren, systemd neu laden und pro Maschine nur die eigene Instanz wie `celestia-edge@fra-a.service` aktivieren. Der Dienst prüft über Loopback den **lokalen** Unicast-Listener und bei Anycast zusätzlich die lokale VIP. Er verlangt TLS 1.3, gültige Kette und Namen, HTTP 200 sowie ein eindeutiges JSON-Dokument mit `schema_version=1` und `status=ready` auf `/gateway/v1/status`. Jede Prüfung hat 1,5 Sekunden Zeit. Eine Sekunde später beginnt die nächste Runde.

Drei erfolgreiche Runden schalten den Knoten frei. Zwei aufeinanderfolgende Fehlschläge oder eine sechs Sekunden alte letzte Erfolgsmeldung nehmen ihn heraus. Die Datei `/run/celestia-edge/fra-a.json` wird atomar ersetzt. Auf dem Host läuft ein systemd-Watchdog. Der lokale Test deckt die Standardgruppe ab. Aus anderen Netzen zusätzlich die Erreichbarkeit beider Hostnamen, die Tokenprüfung, weitere Gruppen, Überlast und Zertifikatsablauf überwachen. Ein Defekt nur im öffentlichen Hinweg kann beim lokalen Test unbemerkt bleiben.

## 2. GeoDNS ohne eigenes BGP

[Das Zonenbeispiel](gateway-geodns.example.json) am DNS-Primary in die bestehende Konfiguration übernehmen. Die vier A-Records müssen zu den freigegebenen Endpunkten passen. Die Testpräfixe durch die tatsächlich gewünschten Resolvernetze ersetzen. Das [CoreDNS-Plugin](../../../../../../Networking/CoreDNSOrchestrator/Content/Plugins/geo.go) wählt nach Quelladresse des Resolvers und längstem Präfix. Bei Ausfall der lokalen Region oder unbekannter Quelle bleiben nur verfügbare, ausdrücklich eingetragene Alternativen. Fehlt für eine angeforderte Adressgruppe ein gültiger Eingang, folgt `SERVFAIL`. Signierte Antwortsätze können so nicht nachträglich regional gefiltert werden.

**Zustand sicher übertragen.** Auf jedem DNS-Host [pull_health.py](pull_health.py) und `regional_edge.py` unter `/opt/celestia-edge/` installieren. Das identische Manifest und die angepasste [Peer-Liste](dns-peers.example.json) unter `/etc/celestia-dns-edge/regions.json` und `/etc/celestia-dns-edge/peers.json` bereitstellen. Jeder Knoten hat eine eigene WireGuard-Adresse. Die Uhren synchronisieren. Der Collector prüft den Interface-Typ, den Zustand und die Route über `wg-edge` und verwendet SSH mit fest hinterlegten Hostschlüsseln. Die Firewall lässt TCP 22 für diesen Transfer nur über das private Interface zwischen den festgelegten Adressen zu.

- Pro DNS-Host ein eigenes Schlüsselpaar aus dem verwalteten Schlüsselspeicher bereitstellen. Der private SSH-Schlüssel `/etc/celestia-dns-edge/ssh_client` gehört ausschließlich `celestia-dns-edge` mit Modus 0600. Die Datei `known_hosts` im gleichen Verzeichnis enthält einen unabhängig verifizierten Eintrag pro Host nach dem Muster `celestia-edge-fra-a ssh-ed25519 <HOST_PUBLIC_KEY>`.
- Auf dem Edge nur den öffentlichen DNS-Schlüssel für den dedizierten SSH-Account `celestia-edge` erlauben. Passwort- und interaktive Anmeldung sperren, eine administrativ geschützte Schlüsseldatei verwenden und pro DNS-Host die passende Tunneladresse und den festen Dateinamen vorgeben. Für `fra-a` mit DNS-Quelle `10.92.0.53` sähe der Eintrag so aus.

```text
restrict,from="10.92.0.53",command="/usr/bin/cat /run/celestia-edge/fra-a.json" ssh-ed25519 <DNS_PUBLIC_KEY>
```

- [celestia-dns-edge.service](celestia-dns-edge.service) als systemd-Unit auf dem DNS-Host einrichten. Für `Group=celestia-dns` die tatsächliche, auf dem Host abgebildete **primäre GID des DNS-Prozesses** einsetzen. Bei Rootless Docker das UID/GID-Mapping des Containers prüfen. Die Verzeichnisrechte 0750 und Dateirechte 0640 erlauben dem DNS-Prozess das Lesen. Keine Schreibrechte für CoreDNS. Den Collector vor dem DNS-Dienst starten. Das Verzeichnis `/run/celestia-dns-edge` als Ganzes schreibgeschützt an denselben Pfad einbinden. Der Orchestrator legt diesen Mount bei aktivierter GeoDNS-Konfiguration an.
- Pro Knoten prüft der Collector unabhängig die Zuordnung von Identität, Region und Adresse sowie die sechs Sekunden gültige Meldung. Er verlängert bei Ausfall keine Gültigkeit. Ein DNS-Server braucht keinen eingehenden Dienst für die Meldungen und keine SSH-Verbindung pro Anfrage. Das Plugin liest seine lokalen Dateien im Hintergrund. Die Antwort-TTL beträgt höchstens die konfigurierte TTL und die verbleibende Gültigkeit.

## 3. Anycast im eigenen Routingnetz

Diese Option erfordert einen Netzbetreiber, der den öffentlichen Adressblock routet. Nur mit seiner Freigabe aktivieren. Der Dienst setzt **keine** IP-Adresse und ändert keine Kernel-Routen.

1. Die gemeinsame VIP als lokale /32 auf jedem teilnehmenden Knoten vorbereiten. Eindeutige private Quell-IP und private AS-Nummern pro Peering konfigurieren. Ein vertrauenswürdiges, isoliertes Netz oder WireGuard und eine Firewall auf beiden Seiten erzwingen. Eingehende BGP-Verbindungen nur vom konfigurierten Peer auf TCP 1179 zulassen. Der Nachbar lauscht auf TCP 179.
2. BIRD 2 und `setpriv` aus util-linux bereitstellen. Keine konkurrierende Instanz auf dem gleichen Port. Beim Nachbarn ausschließlich die konkrete VIP /32 aus dem vereinbarten privaten AS annehmen, keine Routen an den Edge senden, Graceful Restart deaktivieren und Mehrwege-Routing mit stabiler Zuordnung je TCP-Verbindung konfigurieren. Die einzelne /32 ist eine interne Route. Die öffentliche Ankündigung eines geeigneten Aggregats und die Erreichbarkeit über andere Standorte bleiben Aufgabe des Betreibers.
3. Die HAProxy-Bindings mit `--anycast` erzeugen und beide lokalen Listener prüfen. Erst dann im Drop-in der Edge-Unit unter `[Service]` die Zeile `Environment=CELESTIA_ANYCAST=--anycast` setzen. Nach dem Neustart `birdc -s /run/celestia-edge/bird.ctl show protocols` sowie die angenommene Route **beim Nachbarn** prüfen. Für den Anycast-Namen nur die VIP veröffentlichen. Die vier GeoDNS-Unicast-Adressen sind eine separate Wahl.
4. Der Supervisor startet die dedizierte BIRD-Instanz erst nach erfolgreicher Prüfung. Die Konfiguration importiert keine Routen und exportiert genau die statische VIP aus der internen BIRD-Tabelle. Beim Entzug endet die BGP-Sitzung. Der Nachbar hat eine Hold-Time von höchstens neun Sekunden bei entsprechender Aushandlung. Zum geplanten Rückzug zuerst den Supervisor stoppen und die Entfernung beim Nachbarn prüfen. Bereits aufgebaute Verbindungen können bei einer Umleitung abbrechen.

[XDP mit Direct Server Return](xdp/README.md) ist eine zusätzliche Option für zwei Knoten im selben L2-Netz mit geprüften Peer-MACs, unterdrücktem ARP für die VIP und direktem Rückweg. Bei anderer Topologie bleibt HAProxy der Einstieg. Die [Skalierung der Rust-Pools](autoscale/README.md) bleibt unabhängig davon.

## Labortests

Aus diesem Verzeichnis mit `bird`, `birdc`, `setpriv`, HAProxy, Python und OpenSSL im Suchpfad ausführen. Die BGP-Gegenstelle bindet ausschließlich Loopback auf dynamischen hohen Ports. Kein Kernel-Protokoll wird aktiviert.

```sh
python3 -B test_regional_edge.py -v
python3 -B test_ingress_ha.py
```

Für die zusätzliche Prüfung mit zwei echten Rust-Ingress-Prozessen den [Testhost](../../../../../../../Services/Infrastructure/NovaLoadBalancerService/Tests/IngressHost.cpp) bauen und die Produktionsbibliothek angeben.

```sh
repo=$(git rev-parse --show-toplevel)
# FTXUI_INCLUDE muss auf den Include-Ordner des verwendeten FTXUI-Builds zeigen.
c++ -std=c++17 -I "$repo/Source/Public" -I "$repo/Source/ThirdParty" \
  -isystem "$FTXUI_INCLUDE" \
  "$repo/Extensions/Services/Infrastructure/NovaLoadBalancerService/Tests/IngressHost.cpp" \
  -L "$repo/Binaries/Libraries" -lNovaCore-Production -ldl -o /tmp/nova-ingress-test
LD_LIBRARY_PATH="$repo/Binaries/Libraries" python3 -B test_ingress_ha.py --rust \
  /tmp/nova-ingress-test "$repo/Binaries/Libraries/libNovaLoadBalancerService-Production.so"
```

Die Gateway-Gegenstellen sind TLS-Testdienste. Die echte Rust-Variante benötigt ValveCore im selben Celestia-Build und prüft zusätzlich, dass eine private Proxy-Adresse ohne PROXY-v1-Präfix keinen direkten TLS-Zugriff erhält. Die Tests belegen die BGP-Ankündigung und den Rückzug im Labor sowie SNI, Gesundheitsprüfung und Ausfälle der lokalen Eingänge. Provider-Routing, die echten WireGuard-Pfade, externe Last, DNS-Caches und die Umschaltzeiten unter Produktionsbedingungen separat abnehmen.
