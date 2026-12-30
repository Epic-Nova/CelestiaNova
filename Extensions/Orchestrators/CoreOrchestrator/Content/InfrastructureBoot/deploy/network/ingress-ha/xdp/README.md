# Optionale XDP-Verteilung für ein regionales HAProxy-Paar

Der [regionale Eingang](../README.md) läuft ohne XDP. Bei nachgewiesenem Engpass kann der Linux-Treiber neue IPv4-TCP-Verbindungen an die gemeinsame VIP auf Port 443 bereits vor dem Host-Netzwerkstack auf zwei lokale HAProxy-Knoten verteilen. Das ist Direct Server Return (DSR). Der ausgewählte Knoten antwortet dem Client direkt.

Auf `fra-a` entscheidet das eBPF-Programm beim ersten SYN zwischen dem eigenen HAProxy und der MAC-Adresse von `fra-b`. Beim Weiterleiten ersetzt es beide Ethernet-Adressen und gibt `XDP_TX` zurück. Die IP-, TCP- und TLS-Daten bleiben unverändert. `fra-b` erkennt den Absender am Ethernet-Header und übergibt das Paket seinem eigenen HAProxy. In Gegenrichtung gilt dasselbe. Token, Deployment, Benutzerrechte, Lastwerte und Updatezustände wertet weiterhin der Rust-Pfad aus. Die statischen Gewichte in XDP gelten für neue TCP-Verbindungen und sind keine Messung der einzelnen HTTP-Anfragen.

## Voraussetzungen vor jeder Aktivierung

1. Zwei eigenständige HAProxy-Knoten aus derselben Region und demselben vertrauenswürdigen Ethernet-Segment. Jeder besitzt eine eigene Unicast-IP und die regionale VIP als lokal konfigurierte /32, typischerweise auf Loopback. Beide Listener müssen an beiden Adressen bereit sein. Die private Rust-Adresse ist kein DSR-Ziel.
2. Die Upstream-Router liefern die VIP per Route an die Unicast-Next-Hops. Kein konkurrierendes ARP für die VIP. Stabiler ECMP-Hash pro TCP-Verbindung, direkte Rückroute mit der VIP als Quelladresse und eine bestätigte, feste Peer-MAC. Die BIRD-Ankündigung und ihr Gesundheitscheck bleiben vom XDP-Prozess unabhängig.
3. Das Segment erlaubt den direkten Versand zum Peer und die ursprüngliche Client-IP. Beide Knoten brauchen identische Zugriffsregeln, Firewall und SNI-Auswahl. `XDP_TX` läuft vor der lokalen Firewall. Quellvalidierung, Schutz gegen MAC-Spoofing, Filter für unzulässige Pakete und Schutz vor SYN-Fluten deshalb bereits am vorgelagerten Netz durchsetzen. Der Peer prüft anschließend selbst seinen zugelassenen Verkehr.
4. Eine dedizierte, ungetaggte Ethernet-Schnittstelle mit geprüftem XDP-TX-Support und passender MTU. Offloads und VLAN-Verhalten am echten Treiber testen. Ein anderer XDP-Link auf derselben Schnittstelle verhindert den Start. Für geroutete Peer-Verbindungen, nur DNS-basierte Eingänge ohne gemeinsame VIP oder ungeeignete Cloud-Netze bleibt der normale regionale Eingang aktiv.
5. Beide Knoten können über ihre Unicast-IP per TCP 443 mit dem Namen `gateway.api.epicnova.net` geprüft werden. Der lokale Test bindet an Loopback, der Peer-Test nutzt die Route zur dedizierten Unicast-IP. Die TLS-1.3-Prüfung validiert Zertifikatskette, Hostname und die begrenzte JSON-Antwort auf `/gateway/v1/status`. Vor dem Einsatz außerdem den echten Pfad über beide MAC-Adressen, Paketverlust, VIP, Zertifikatswechsel, Lastspitzen und Rückwege im eigenen Netz abnehmen.

## Bauen und prüfen

Linux mit BPF-Link-Unterstützung, libbpf 1.x, Clang mit BPF-Backend, C-Compiler, Make, Python ab 3.11 und OpenSSL verwenden. Unter Debian etwa `clang build-essential linux-libc-dev libbpf-dev python3 openssl` installieren. Aus diesem Ordner als normaler Benutzer ausführen.

```sh
make check
```

Der Build erzeugt `director.bpf.o` und bettet dieses Objekt in `nova-xdp` ein. Die Tests prüfen unter anderem TLS auf Loopback, fehlerhafte Statusmeldungen, Gewichte, Ausfall und unzulässige Regionskombinationen. Es erfolgt keine Aktivierung am Host.

Für einen echten Kernel-Test auf Debian x86-64 mit glibc zusätzlich `qemu-system-x86 busybox-static cpio gzip xz-utils` sowie ein lesbares Linux-Kernelimage und sein passendes komprimiertes Dummy-Modul bereitstellen.

```sh
bash test_vm.sh /boot/vmlinuz-VERSION /lib/modules/VERSION/kernel/drivers/net/dummy.ko.xz
```

Die kurzlebige VM nutzt TCG ohne Netzwerkkarte oder Hostlaufwerk. Darin prüft `BPF_PROG_TEST_RUN` das echte Programm mit Testframes, einschließlich Zielauswahl, unveränderter Nutzdaten, Rückfall, TCP-Bindung und Drain. Der Controller wird nur in der VM an `dummy0` gebunden. Der Test prüft dort Exklusivität, geordnetes Entfernen und abgelaufene Eingangsdaten. Alternativ führt `make check-kernel` mit BPF-Berechtigung in einem eigenen isolierten Labor nur die Frame-Tests und die normalen Tests aus.

## Kontrollierter Betrieb

Die [Beispielkonfiguration](../regions.example.json) enthält reservierte Beispieladressen. Die Zuordnung von Interface, VIP, beiden Unicast-Adressen und Peer-MAC vorab gegen das eigene Inventar und die Nachbartabelle prüfen. Die Werkzeuge konfigurieren weder Adressen noch Routen. Das geprüfte Controller-Binary an einem nur durch die Administration beschreibbaren Ort installieren. Auch `health.py` und das zusammen mit ihm verwendete `../regional_edge.py` schreibgeschützt bereitstellen.

Das folgende Beispiel dient ausschließlich dem vorbereiteten Paar in Frankfurt. Es aktiviert den Link ausdrücklich. Platzhalter zuerst ersetzen. Der TLS-Prüfer läuft ohne BPF-Rechte. Nur der Controller erhält die benötigten Netzwerk- und BPF-Rechte auf einem dedizierten Host. Keinem Benutzer pauschale sudo-Rechte zum Ändern der Argumente einräumen.

```sh
VIP=203.0.113.10
IFACE=ens5
PEER_MAC=02:00:00:00:00:02
python3 -I -B health.py --config /etc/celestia-edge/regions.json \
  --local fra-a --peer fra-b --vip "$VIP" --local-weight 100 --peer-weight 100 |
  sudo /usr/local/sbin/nova-xdp --attach "$IFACE" "$VIP" "$PEER_MAC"
```

Auf `fra-b` beide Namen und die Gewichte tauschen und die MAC von `fra-a` einsetzen. Der Prüfer übermittelt über die private Pipe nur einen monotonen Zeitstempel und zwei Gewichte von 0 bis 1000. Ein Erfolgspaar aktiviert einen Eingang. Ein Fehlschlag setzt sein Gewicht sofort auf null. Ein Check dauert maximal 1,5 Sekunden, danach folgt eine Sekunde Pause. Nach sechs Sekunden ohne aktuelle Messung bleiben neue Verbindungen lokal. Bei zwei Nullgewichten greift ebenfalls der lokale HAProxy. Das ist ein Rückfall auf die reguläre Fehlerbehandlung. Eine verlorene regionale Route ersetzt er nicht.

- Bestehende Verbindungen bleiben anhand von Quell-IP und Quellport an ihren ursprünglichen Knoten gebunden. Der Zielport und die VIP sind pro Link fest. Der Controller entfernt Bindungen nach mindestens 180 Sekunden Inaktivität. Die HAProxy-Timeouts müssen darunter liegen. Knotenverlust, lange Leerlaufphasen oder geänderte ECMP-Pfade können einen erneuten TCP-Aufbau erfordern.
- Die Map hält höchstens 262144 Bindungen. Pro Sekunde prüft der Controller bis zu 4096 Einträge auf Ablauf. Bei voller Map fallen neue Verbindungen lokal an. Die Größe anhand der tatsächlichen Rate neuer Verbindungen und der Haltedauer dimensionieren. Auch das lokale System muss genügend Reserve für den Rückfall haben.
- Fremde Ziele, IPv6, UDP, sichtbare VLAN-Tags, Fragmente, IPv4-Optionen und nicht erkannte Pakete verbleiben im normalen Stack. Die regulären Firewall- und HAProxy-Regeln gelten dort weiterhin.
- Bei Wartung `SIGTERM` gezielt an den eigenen `nova-xdp`-Prozess senden. Der Controller setzt den Peer für neue Verbindungen auf null und wartet auf den Ablauf aller bestehenden Peer-Bindungen. Ein defekter oder geschlossener Eingabekanal löst denselben Drain mit Fehlerstatus aus. Der Dienstmanager muss dafür genügend Zeit lassen. Aktive Verbindungen können den Abschluss verlängern.
- Bei `SIGINT` oder Prozessabbruch schließt der unpersistierte BPF-Link sofort. Bestehende Peer-Verbindungen können dabei abbrechen. Vor einem Neustart mittels `ip -details link show dev "$IFACE"` prüfen, dass der eigene Link entfernt wurde. Niemals pauschal einen fremden XDP-Link ablösen.

Der isolierte Kernel-Test belegt die Programmfunktion. Durchsatz, Treiberverhalten, Quellfilter und Failover unter realer Last müssen je Standort gesondert gemessen werden.
