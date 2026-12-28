# Privates DNS für VPN und Standorte

Dieses Linux-Profil ist ein eigener Dienst neben dem [autoritativen CoreDNS](../SYNC.md). Der private Prozess nutzt die Host-Netzwerkschnittstellen. Er braucht eine eigene Adresse oder einen eigenen Port, eine restriktive ACL und eine Firewall für UDP **und** TCP. Er gehört auf einen VPN- oder Standortrechner. Öffentliche Nameserver erhalten weder die privaten Konfigurationen noch Zugriff auf das Management.

| Anfrage | Antwortweg |
| --- | --- |
| Freigegebener Command-Host | Private A-Adresse des registrierten Entwicklerhosts |
| `mlsrv1.epicnova.net` bei gesetztem `panels`-Eintrag | A-Adresse des WireGuard-Panels |
| Übrige Namen unter `epicnova.net` | Ausschließlich der konfigurierte autoritative Server |
| `app.west.home.arpa` | [recursor](https://github.com/kinjelom/coredns-recursor) mit privatem UDP-Upstream je Standort und 30 Sekunden TTL für den Alias |
| `mdns.home.arpa` bei aktivierter Suche | [mDNS](https://github.com/openshift/coredns-mdns) auf der konfigurierten Schnittstelle |
| Andere Namen | Separater [Unbound](https://unbound.docs.nlnetlabs.nl/) auf Loopback mit DNSSEC-Vertrauensanker |

## Start im isolierten Netz

Die Images mit `docker image load -i private-resolvers.tar.gz` laden. Alternativ aus diesem Verzeichnis bauen. Der Go-Build prüft die Modulversionen und wendet `mdns.patch` auf eine private Kopie an. Bei einer fehlenden Schnittstelle bricht die Suche ab. Die beiden Sammler müssen abgeschlossen sein, bevor Ergebnisse übernommen werden.

```bash
docker build -t celestia/private-dns:1.15.0-mdns-recursor-1.6.0-v2 .
docker build -t celestia/unbound:trixie unbound
```

Aus dem Linux-Paketverzeichnis mit demselben Dienstkonto wie für Docker starten. Das Beispiel reduziert die Konfiguration auf Loopback und deaktiviert die Gerätesuche. Vorausgesetzt ist ein isolierter autoritativer Server unter `127.0.0.1:10553`. Die Images müssen vorliegen, Compose lädt sie nicht automatisch.

```bash
set -eu
umask 077
export CELESTIA_DNS_PRIVATE_ROOT="$HOME/.local/state/celestia/resolver"
install -d -m 0700 "$CELESTIA_DNS_PRIVATE_ROOT"
content=Extensions/Orchestrators/Networking/CoreDNSOrchestrator/Content
profile="$CELESTIA_DNS_PRIVATE_ROOT/profile.json"
jq 'del(.mdns, .commands, .panels) | .sites=[]' "$content/Examples/private.json" >"$profile"
dns_action() {
  ./bin/CelestiaNova --run-once --load-extension corednsorchestrator "$@"
}
dns_action --coredns-private "$profile"
dns_action --coredns-resolver up
dns_action --coredns-resolver status
dig @127.0.0.1 -p 15553 localhost A
dig @127.0.0.1 -p 15553 epicnova.net SOA
dns_action --coredns-resolver down
```

## Konfiguration und Grenzen

* Die [Vorlage](../Examples/private.json) enthält ausschließlich Beispieladressen. Für ein VPN `bind` auf dessen lokale IPv4-Adresse setzen und `clients` auf die benötigten privaten Netze begrenzen. Zulässig sind RFC-1918-Netze und `127.0.0.1/32`. Der Prozess akzeptiert nur Ports ab 1024. Für normale DNS-Clients Port 53 ausschließlich am VPN-Interface auf den privaten Listener weiterleiten. Den Backend-Port auf Loopback belassen. Je Instanz ein eigenes Verzeichnis verwenden. Zum Wechsel des Frontend-Ports zuerst `down` und anschließend ein neues Verzeichnis benutzen.
* Die optionalen Listen `commands` und `panels` erzeugen eng begrenzte private Namensbereiche. Der Zielname entsteht aus `service` und `host_id` oder der positiven Nummer `node`. Die Zieladresse ist eine freigegebene VPN-Adresse. Bei Namenskonflikten mit öffentlichen Diensten beachten, dass im VPN **alle Protokolle** dieses Namens dieselbe IP sehen. Für Mailclients die Erreichbarkeit von SMTP und IMAP separat prüfen oder ein eigenes DNS-Profil für Panelzugriffe einsetzen. Private Overrides liefern A-Records ohne Reverse-Eintrag. Der öffentliche Zonenplan bleibt unverändert.
* `sites` verknüpft höchstens 16 verschiedene Namen unter `home.arpa` mit erreichbaren privaten Resolvern. A und AAAA sind die vorgesehenen Adresstypen. Für eine vollständige Zone mit SOA, MX und Delegation den autoritativen Dienst verwenden. Schleifen zwischen Standorten vermeiden.
* `mdns` ist optional. Die lokale IPv4-Adresse muss der gewünschten Schnittstelle gehören. Dieses Plugin sucht Dienste vom Typ `_workstation._tcp` und `_etcd-server-ssl._tcp`. Der Filter schränkt die Ergebnisse ein. Multicast bleibt auf dem lokalen Link. Eine gefundene Adresse beweist keine Identität. Für den Austausch mit Live weiterhin VPN, korrekte TLS-Namen und die reguläre Auth-API-Registrierung verwenden.
* Unbound verwendet `/usr/share/dns/root.key` aus `dns-root-data`. Das Image bei Aktualisierungen der Vertrauensanker neu bauen. Lokale Bereiche `local.`, `home.arpa.` und `epicnova.net.` sind im Backend gesperrt. Externe Rekursion benötigt ausgehenden DNS-Verkehr. Die Integrationstests verwenden ausschließlich lokale Testdaten.
* Nach einer Profiländerung `--coredns-private` und anschließend `--coredns-resolver up` ausführen. Die überschriebenen Dateien wirken erst nach dem Neuaufbau der Container. Für eine Rücknahme die vorherige Profilversion erneut anwenden. Alle privaten Adressen, ACLs und Rollout-Dateien außerhalb öffentlicher Repositories halten.
