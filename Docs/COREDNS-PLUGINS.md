# Auswahl der externen CoreDNS-Plugins

Quelle ist der [Katalog](https://coredns.io/explugins/) im [offiziellen Website-Repository, Stand ac92d6b](https://github.com/coredns/coredns.io/tree/ac92d6b/content/explugins). Die Auswahl ist eine Funktionsübersicht. Vor der Aktivierung weiterer Plugins sind Versionsprüfung, Rechteprüfung und ein Test im gemeinsamen Build erforderlich.

Im [Fragebogen für alle 44 Plugins](COREDNS-AUSWAHL.html) kannst du die Einsatzfälle einzeln prüfen, die Auswahl im Browser speichern und deine Antworten kopieren. Änderungen dort wirken sich erst nach einer separaten Freigabe und Implementierung auf laufende Server aus.

**01 redis_cache** ist gesetzt. **02 rrl** ist im Image und mit Grenzwerten getestet. Für öffentliche Server zuerst im Beobachtungsmodus auswerten. **03 alias** wird bei einem konkreten CDN-Ziel erneut geprüft, **05 wgsd** im privaten VPN. **18 amazondns** bleibt aus. Weitere Plugins bleiben bis zur jeweiligen Entscheidung aus. Die [Redis-Verteilung](../Extensions/Orchestrators/Networking/CoreDNSOrchestrator/Content/SYNC.md) läuft getrennt vom Antwortcache. Die eingebauten Plugins wie `file` und `reload` gehören zu einem anderen Katalog.


## Betrieb, Schutz und interne Dienste

- [x] 01 [redis_cache](https://coredns.io/explugins/redis_cache/) – Gemeinsamer Cache für DNS-Antworten. Entlastet Primary und Replikate, Zonendateien bleiben verfügbar.
- [x] 02 [rrl](https://coredns.io/explugins/rrl/) – Begrenzt wiederholte Antworten. Schutz vor DNS-Amplifikation auf öffentlichen Nameservern.
- [ ] 03 [alias](https://coredns.io/explugins/alias/) – Ersetzt CNAME am Zonenanfang. Interessant für die Hauptdomain eines CDN.
- [ ] 04 [gslb](https://coredns.io/explugins/gslb/) – Verteilt DNS-Antworten auf Standorte. Option für regionale Gateway-Pools.
- [ ] 05 [wgsd](https://coredns.io/explugins/wgsd/) – Veröffentlicht WireGuard-Peer-Endpunkte über DNS-SD. Nur im geschützten VPN prüfen.
- [ ] 06 [warnlist](https://coredns.io/explugins/warnlist/) – Protokolliert Treffer einer Domainliste und liefert Prometheus-Metriken. Für interne Warnungen.
- [ ] 07 [docker](https://coredns.io/explugins/docker/) – Liest Containerdaten über den Docker-Daemon. Für interne Dienstenamen, Socketzugriff kritisch.
- [ ] 08 [netbox](https://coredns.io/explugins/netbox/) – Bezieht Zonen aus NetBox. Für ein zukünftiges IP- und Geräteinventar.
- [ ] 09 [mdns](https://coredns.io/explugins/mdns/) – Macht lokale mDNS-Namen per klassischem DNS erreichbar. Für ein isoliertes Homelab.
- [ ] 10 [gathersrv](https://coredns.io/explugins/gathersrv/) – Bündelt SRV-Antworten mehrerer Domains. Für gemeinsame Service-Suche mehrerer Standorte.
- [ ] 11 [finalize](https://coredns.io/explugins/finalize/) – Löst CNAME-Ketten bis zur IP auf. Für interne Alias-Endpunkte.

## Quellen und Schreibwege

- [ ] 12 [dynapi](https://coredns.io/explugins/dynapi/) – Bearbeitet A und AAAA per HTTP. Würde einen zweiten Schreibweg schaffen.
- [ ] 13 [redis](https://coredns.io/explugins/redis/) – Liest Zonen direkt aus einem Redis-Schema. Alternative zu den lokalen Zonendateien.
- [ ] 14 [mysql](https://coredns.io/explugins/mysql/) – Liest DNS-Daten direkt aus MySQL. Erfordert DB-Zugriff auf den DNS-Hosts.
- [ ] 15 [pdsql](https://coredns.io/explugins/pdsql/) – Nutzt das generische SQL-Schema von PowerDNS. Für eine Migration von PowerDNS.
- [ ] 16 [records](https://coredns.io/explugins/records/) – Definiert einfache Records im Corefile. Für kleine statische Testzonen.
- [ ] 17 [git](https://coredns.io/explugins/git/) – Holt Git-Repositories. Alternative Verteilung für versionierte Konfigurationen.
- [ ] 18 [amazondns](https://coredns.io/explugins/amazondns/) – Nutzt den Amazon-DNS-Server als Quelle. Für AWS-Netze, hier abgewählt.
- [ ] 19 [json](https://coredns.io/explugins/json/) – Fragt einen DNS-Dienst mit JSON-Antworten ab. Für einen internen HTTP-Resolver.

## Auflösung und Cluster

- [ ] 20 [alternate](https://coredns.io/explugins/alternate/) – Wählt je nach DNS-Antwortcode einen anderen Upstream. Für internen Resolver-Fallback.
- [ ] 21 [fanout](https://coredns.io/explugins/fanout/) – Fragt mehrere Resolver parallel ab. Für Latenztests in privaten Netzen.
- [ ] 22 [recursor](https://coredns.io/explugins/recursor/) – Löst anhand zugeordneter Namen und Resolver auf. Für private Weiterleitungsregeln.
- [ ] 23 [unbound](https://coredns.io/explugins/unbound/) – Führt rekursive Anfragen mit libunbound aus. Separater interner Resolver.
- [ ] 24 [idetcd](https://coredns.io/explugins/idetcd/) – Identifiziert Clusterknoten über etcd. Für eindeutige Namen in verteilten Umgebungen.
- [ ] 25 [k8s_cache](https://coredns.io/explugins/k8s_cache/) – Aktualisiert den Cache bestimmter Pods frühzeitig. Für häufig genutzte Kubernetes-Dienste.
- [ ] 26 [k8s_dns_chaos](https://coredns.io/explugins/k8s_dns_chaos/) – Simuliert DNS-Störungen. Nur in getrennten Kubernetes-Testumgebungen.
- [ ] 27 [k8s_event](https://coredns.io/explugins/k8s_event/) – Meldet CoreDNS-Status als Kubernetes-Events. Für Cluster-Monitoring.
- [ ] 28 [k8s_gateway](https://coredns.io/explugins/k8s_gateway/) – Löst extern erreichbare Kubernetes-Ressourcen auf. Für Ingress und LoadBalancer.
- [ ] 29 [kubeforward](https://coredns.io/explugins/kubeforward/) – Aktualisiert Forwarder nach Änderungen eines Kubernetes-Service. Für dynamische Resolver-Pools.
- [ ] 30 [kubenodes](https://coredns.io/explugins/kubenodes/) – Erstellt DNS-Einträge für Kubernetes-Nodes. Für private Betriebsnamen.
- [ ] 31 [kubernetai](https://coredns.io/explugins/kubernetai/) – Bedient mehrere Kubernetes-Cluster in einem Server. Für zentrale Cluster-Auflösung.
- [ ] 32 [lighthouse](https://coredns.io/explugins/lighthouse/) – Ermöglicht Service Discovery zwischen verbundenen Clustern. Für Submariner-Netze.
- [ ] 33 [multicluster](https://coredns.io/explugins/multicluster/) – Setzt die Multi-Cluster-DNS-Spezifikation um. Für exportierte Kubernetes-Dienste.

## Diagnose, Spezialnetze und Beispiele

- [ ] 34 [dump](https://coredns.io/explugins/dump/) – Schreibt alle Anfragen auf die Standardausgabe. Kurzzeitige Fehlersuche mit Testdaten.
- [ ] 35 [gravwell](https://coredns.io/explugins/gravwell/) – Leitet Auditdaten an Gravwell. Für bestehende Gravwell-Installationen.
- [ ] 36 [ebpf](https://coredns.io/explugins/ebpf/) – Bindet ein XDP-Programm an eine Schnittstelle. Für separate Linux-Netzwerktests mit hohen Rechten.
- [ ] 37 [on](https://coredns.io/explugins/on/) – Startet Befehle bei Ereignissen. Für isolierte Versuche, im DNS-Dienst ein zusätzliches Risiko.
- [ ] 38 [ipecho](https://coredns.io/explugins/ipecho/) – Extrahiert IP-Adressen aus Subdomains. Für temporäre Adressierung in Testnetzen.
- [ ] 39 [ipin](https://coredns.io/explugins/ipin/) – Ermittelt IP und Port anhand des Namens. Für Endpunkt-Tests im Labor.
- [ ] 40 [meship](https://coredns.io/explugins/meship/) – Löst dezentrale .meship-Namen auf. Für ein kompatibles Mesh-Netz.
- [ ] 41 [meshname](https://coredns.io/explugins/meshname/) – Löst dezentrale .meshname-Namen auf. Für dezentrale Dienstsuche.
- [ ] 42 [ens](https://coredns.io/explugins/ens/) – Liest Einträge aus dem Ethereum Name Service. Nur für ENS-Anwendungen.
- [ ] 43 [demo](https://coredns.io/explugins/demo/) – Liefert feste Testantworten abhängig vom Quellnetz. Für Schulungen.
- [ ] 44 [example](https://coredns.io/explugins/example/) – Protokolliert pro Anfrage eine Beispielmeldung. Vorlage für eigene Plugin-Entwicklung.
