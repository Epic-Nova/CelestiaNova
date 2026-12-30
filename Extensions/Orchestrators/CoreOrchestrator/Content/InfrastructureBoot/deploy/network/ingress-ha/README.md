# Öffentliche Eingänge vor den Rust-Gateways

**PROXY v1 ist für die mitgelieferte HAProxy-Konfiguration erforderlich.** In `pool.json` die tatsächlichen privaten Quelladressen der beiden lokalen HAProxy-Knoten unter `trusted_proxies` eintragen, etwa `["10.77.10.9","10.77.10.10"]` für Frankfurt. Der Rust-Eingang erwartet von diesen Adressen vor TLS eine PROXY-Zeile. Die Firewall lässt nur diese Peers zu. Die lokale Containerprüfung auf Loopback bleibt direkt über TLS erreichbar. Ein öffentlicher Rust-Eingang ohne HAProxy braucht eine leere Liste und gewöhnliches TLS. [ValveCore und Betrieb](../../../../../../../../Docs/REGIONALES-ROUTING.md).

Für mehrere Standorte das [regionale Betriebsmodell mit GeoDNS oder Anycast](REGIONS.md) verwenden. Darin hat jede Region zwei öffentliche HAProxy-Knoten und zwei lokale Rust-Eingänge. [GeoDNS](gateway-geodns.example.json) nutzt kurzlebige Zustandsmeldungen. [XDP für ein gemeinsames L2-Segment](xdp/README.md) und die [Skalierung der Gateway-Pools](autoscale/README.md) sind separate Optionen.

## Kleine Installation mit statischen DNS-Einträgen

Jeder HAProxy nimmt TCP 443 an einer eigenen öffentlichen Adresse an und kann beide privaten [Rust-Eingänge](../../gateway-pool.compose.yaml) erreichen. Der öffentliche TLS-Datenstrom bleibt bis zum gewählten Rust-Prozess verschlüsselt. Dort erfolgen die Prüfung von Servername, Host und Token und die Auswahl des passenden Gateway-Pools.

| Ebene | Standort A | Standort B |
| --- | --- | --- |
| HAProxy, öffentliche Beispieladresse | `192.0.2.10:443` | `198.51.100.10:443` |
| Rust-Eingang, private Beispieladresse | `10.77.10.11:443` | `10.77.20.11:443` |

1. Auf zwei unabhängigen Maschinen den [Pool](../gateway-pool.example.json) mit denselben veröffentlichten Namen und jeweils eigenen lokalen Registry-Kopien einrichten. Die Compose-Rolle bindet Hostport 443 an die private Adresse und leitet ihn an Containerport 8443 weiter. Die Firewall lässt dort nur die zwei HAProxy-Quellen zu. Externe Prüfer nutzen den öffentlichen Listener. Jede Rust-Instanz braucht ein gültiges Zertifikat für `gateway.api.epicnova.net` und `auth.api.epicnova.net`.
2. Auf beiden öffentlichen Maschinen [haproxy.cfg](haproxy.cfg) verwenden. Die unten stehenden Umgebungsvariablen auch im Dienstmanager hinterlegen. Die Adressen ersetzen, den öffentlichen CA-Vertrauensanker für das Listener-Zertifikat bereitstellen und HAProxy über den Dienstmanager mit minimalen Rechten starten. Keine privaten TLS-Schlüssel auf den L4-Maschinen ablegen.

```sh
export CELESTIA_L4_LISTEN=192.0.2.10:443  # Standort B verwendet 198.51.100.10:443
export CELESTIA_RUST_INGRESS_A=10.77.10.11:443
export CELESTIA_RUST_INGRESS_B=10.77.20.11:443
export CELESTIA_L4_CA=/etc/haproxy/listener-ca.pem
haproxy -c -f haproxy.cfg
```

3. Vor der Freigabe und bei jedem Neustart die ersten erfolgreichen Prüfungen beider Ziele abwarten. Die HTTPS-Prüfung verlangt TLS 1.3, gültige Kette und Namen, HTTP 200 sowie `"status": "ready"` auf `/gateway/v1/status`. Je zwei Fehlschläge oder Erfolge ändern den Zustand. Dieser Test prüft die Standardgruppe. Verifier, weitere Gruppen und die zwei öffentlichen Adressen separat überwachen.
4. Die zwei A-Records und den Alias aus dem [DNS-Beispiel](gateway-dns.example.json) am DNS-Primary in die bestehende Zone übernehmen. Das Beispiel enthält Dokumentationsadressen. Bei Ausfall eines öffentlichen Standorts dessen A-Record über den Primary entfernen. DNS-Caches und die Wiederholungslogik des Clients beeinflussen die Umschaltzeit. Für einen stabilen einzelnen Zielwert kann der Netzbetreiber alternativ dieselbe Anycast-Adresse an beiden Standorten mit unabhängigen Zustandsprüfungen ankündigen.

`leastconn` verteilt neue TCP-Verbindungen. Die beiden HAProxys reservieren zusammen höchstens 448 Plätze pro Rust-Eingang, bei 512 konfigurierten Plätzen bleiben 64 für Prüfungen und Reserve. Beim Hinzufügen weiterer L4-Knoten das Limit pro Backend entsprechend senken. Warteschlangen sind auf 250 ms begrenzt. Bestehende Verbindungen bleiben an ihrem Ziel. Rust übernimmt die Verteilung einzelner HTTP-Anfragen und die Reaktion auf Registry-Updates. HAProxy übermittelt die ursprüngliche Client-IP vor dem TLS-Handshake mit PROXY v1. ValveCore kann damit Regeln pro Client durchsetzen. Der private Transportweg muss gegen fremde Einspeisung geschützt sein. Die PROXY-Zeile selbst ist unverschlüsselt und trägt keine Signatur. Den öffentlichen Listener ohne `accept-proxy` betreiben. Ein vom Client mitgeschicktes HTTP-Headerfeld dient nie als Adressnachweis.

## Lokaler Test

Mit HAProxy 3.0, OpenSSL und Python 3 auf Linux aus diesem Ordner starten. Optional den Pfad zum gebauten `CoreDNSPlanTestHost` als erstes Argument anhängen.

```sh
python3 test_ingress_ha.py
```

Der Test startet zwei unabhängige HAProxy-Prozesse auf Loopback und simuliert zwei Rust-Eingänge mit TLS 1.3. Er prüft den PROXY-v1-Präfix einschließlich der ursprünglichen Client-IP, SNI, Verteilung, Ausfall eines Backends trotz HTTP 200 und das Abschalten einer öffentlichen Instanz. Die zwei Meldungen über einen fehlgeschlagenen Inhaltstest gehören zum simulierten Ausfall.

[Zusätzlicher Test mit Rust und ValveCore](REGIONS.md#labortests)
