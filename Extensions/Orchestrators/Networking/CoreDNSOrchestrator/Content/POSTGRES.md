# CoreDNS und Stalwart am selben PostgreSQL-Cluster

[Staging](../../../../../Docs/Zusammenfassung/12-Setup-und-Staging.md) · [KeyForge](../../../../../Docs/KEYFORGE.md) · [Dashboard](../../../../../Docs/Zusammenfassung/04-Dashboard.md#keyforge-katalog-und-vpn-downloads)

Im nativen Profil laufen PostgreSQL und MariaDB auf Debian 12. Der PostgreSQL-Writer stellt zwei getrennte Datenbanken bereit. Benutzer der Auth-API bleiben in MariaDB. Der DNS-Server braucht weder ein Auth-Token noch eine MariaDB-Verbindung.

| Verbindung | Ziel im Tunnel | Zutritt |
| --- | --- | --- |
| `wg-db-mail` über UDP 51840 | `10.76.10.1:5432` | Nur `nova_mail_staging` mit gleichnamiger Anwendungsrolle. TLS mit Namensprüfung. |
| `wg-db-dns` über UDP 51841 | `10.76.20.1:5432` | Nur `nova_dns_staging`. Reader auf allen Nameservern, Writer ausschließlich für den Veröffentlichungsauftrag auf `mirai`. |
| `wg-keyforge` über UDP 51842 | `10.76.30.1:8070` | Separater HTTPS-Zugang zum KeyForge-Workload-Dienst. Dessen Autorisierung bleibt erforderlich. |
| Benutzer-VPN | Stalwart-Panel des jeweiligen Knotens | Eigene Geräteidentität. Kein Zugriff auf die Diensttunnel. |

Jeder Knoten erhält je Tunnel einen eigenen Schlüssel und eine eigene /32. Ein gemeinsamer Host darf mehrere dieser Profile haben. Die Trennung auf demselben Host setzt zusätzlich isolierte Prozesse und getrennte Credentials voraus. Ein privilegierter Hostadministrator bleibt eine Vertrauensgrenze.

## 1. Auf dem geschützten KeyForge-Rechner vorbereiten

Aus einem aktuellen Linux-Build arbeiten. Die früheren ZIPs enthalten noch den vorherigen DNS-Treiber. Alle Pfade absolut angeben. `KEYFORGE_SEED_ROOT` und `KEYFORGE_PKI_ROOT` müssen bereits vorhanden sein und dem ausführenden Benutzer mit Modus 0700 gehören. Interne CA wie in der [PKI-Anleitung](../../../../../Docs/KEYFORGE.md#server-certificates-on-linux) initialisieren oder übernehmen. Die beiden TEST-NET-Adressen vor dem Einsatz ersetzen.

```bash
umask 077
kf() { ./bin/CelestiaNova --run-once --load-extension keyforge "$@"; }
kf --keyforge-internal pg.staging.epicnova.net
kf --keyforge-internal keyforge.staging.epicnova.net
printf '%s\n' '{"service":"mail","cluster":"staging","host":"pg.staging.epicnova.net","redisHost":"redis.staging.epicnova.net"}' > mail.json
printf '%s\n' '{"service":"dns","cluster":"staging"}' > dns.json
printf '%s\n' '{"service":"dnsdb","cluster":"staging"}' > dnsdb.json
printf '%s\n' '{"service":"dbvpn","cluster":"staging","endpoint":"192.0.2.10","dns":["mirai","ost"],"mail":["mlsrv1","mlsrv2"]}' > dbvpn.json
printf '%s\n' '{"service":"kfvpn","cluster":"staging","endpoint":"192.0.2.11","peers":["mirai","ost","mlsrv1","mlsrv2","pg"]}' > kfvpn.json
for kind in mail dns dnsdb dbvpn kfvpn; do
  kf --keyforge-seed "$PWD/$kind.json" || break
done
```

Die Beispielnamen im Seed gehen von getrennten Hosts aus. Bei gemeinsamem Staging-Host für mirai und mlsrv1 je ein Profil für `wg-db-dns` und `wg-db-mail` installieren. Für `wg-keyforge` nur einen Peer pro Netzwerk-Namensraum in `peers` eintragen. Das Installationsskript legt pro Schnittstellenname eine Konfiguration an.

Beim Mail-Seed denselben Hostnamen und Redis-Koordinator wie in `.derived.seed` des Stalwart-Setups verwenden. Jedes Bundle erhält einen `ready`-Marker. Derselbe Plan prüft die vorhandenen Dateien. Eine veränderte Peerliste erfordert eine geplante Umstellung. Die Reihenfolge bestimmt die /32-Adressen. Bereits verteilte Identitäten dürfen nicht durch Umordnen neu zugewiesen werden.

## 2. Diensttunnel und Datenbanken aufsetzen

Nur die jeweils benötigten Dateien über eine bereits authentifizierte Verbindung zustellen. Der erste VPN-Schlüssel muss über diesen unabhängigen Weg bereitgestellt werden. `applied:false` bedeutet, dass KeyForge die Dateien vorbereitet hat. Der Zielhost hat dadurch noch keine Änderung erhalten.

1. Auf den beteiligten Hosts `wireguard-tools`, `iproute2` und `nftables` bereitstellen. Auf dem Datenbankhost die geprüfte `database.nft` und auf dem KeyForge-Host `keyforge.nft` in den vorhandenen nftables-Regelsatz aufnehmen. Vor dem Laden mit `nft -c -f /etc/nftables.conf` prüfen. Die jeweiligen UDP-Ports nur für die vorgesehenen Peers erlauben. Die bestehenden Hostregeln müssen den vorgesehenen Tunnelverkehr zulassen. nftables beim Start laden.
2. [install-service-vpn](../../../../Core/KeyForge/Content/install-service-vpn) aus einem vertrauenswürdigen Paket als Administrator mit `bash` aufrufen. Das Eingabeprofil muss root gehören und Modus 0600 haben. Auf dem Datenbankhost `server /root/wg-db-dns.conf` und `server /root/wg-db-mail.conf` verwenden, auf dem KeyForge-Host `server /root/wg-keyforge.conf`. Auf mirai entsprechend `client /root/mirai.wg-db-dns.conf` und `client /root/mirai.wg-keyforge.conf`, auf mlsrv1 `client /root/mlsrv1.wg-db-mail.conf` und `client /root/mlsrv1.wg-keyforge.conf`. Beim Installer den [Firewall-Prüfer](../../../../Core/KeyForge/Content/check-service-vpn-firewall) im selben Verzeichnis belassen. Er gleicht auf dem Server die aktiven nftables-Regeln bei Installation und vor jedem Start mit dem Dienstprofil ab. Abweichungen sperren den Start. Änderungen an einer laufenden Firewall separat überwachen. Der Helfer akzeptiert nur die generierten Datenfelder und aktiviert jeweils `wg-quick@…`. Bestehende abweichende Profile werden abgelehnt. Nach dem ersten Zugriff Handshake, Route und Quell-IP prüfen.
3. PostgreSQL auf die beiden Dienstadressen binden. Die Parameter aus `dbvpn-staging/postgresql.conf` in die vorhandene Konfiguration integrieren. Den zertifizierten Namen `pg.staging.epicnova.net` für beide Wege verwenden. `ssl_cert_file` und `ssl_key_file` auf das passende KeyForge-Paar setzen, Schlüssel nur für den Server lesbar halten. Vor allgemeinen Freigaben die Regeln aus `pg_hba.conf` einfügen. Lokalen Adminzugang über Unix-Socket beibehalten. Die Tunnel müssen vor dem PostgreSQL-Start bereit sein. Replikation und HA-Endpunkt separat konfigurieren.
4. Über den lokalen PostgreSQL-Administratorzugang die beiden Dateien `mail-staging/postgresql.sql` und `dnsdb-staging/postgresql.sql` im frischen Cluster mit `psql -X -w -v ON_ERROR_STOP=1 -d postgres -f DATEI` ausführen. SQL enthält Geheimnisse. Passwortprotokollierung ausschließen. Nach Teilfehlern zuerst den Iststand prüfen. Bei bestehender Maildatenbank nur die neue DNS-Datenbank vorbereiten. `pg_hba_file_rules` auf Fehler prüfen, Kreuzanmeldungen explizit testen.
5. Die beiden Redis-Dienste getrennt mit TLS und jeweiliger ACL betreiben. Für DNS nur `keyforge_dns-cache` verteilen. Die alten Snapshot-Zugänge werden dafür nicht benötigt. Im Mailprofil `STALWART_REGISTRY=native` verwenden. Bootstrap und Netzcontainer ordnen dem geprüften PostgreSQL-Namen `10.76.10.1` zu. Die Docker-Bridge muss den Datenbankserver mit der vorgesehenen WireGuard-Quelladresse erreichen. Die native Datenbank wird außerhalb von Docker betrieben.
6. Den KeyForge-Listener mit `keyforge.env` und den im [Workload-Vertrag](../../../../../Docs/KEYFORGE.md) benötigten Startwerten betreiben. Die TLS-Dateien als systemd-Credentials für `keyforge.service` bereitstellen, ggf. den Unit-Namen anpassen. `keyforge.staging.epicnova.net` privat auf `10.76.30.1` auflösen. Das VPN eröffnet keine allgemeine Fernabfrage von Geheimnissen. Deployment-Credentials und TLS-Paare werden heute gezielt zugestellt. Der CA-Schlüssel verbleibt auf dem Signierhost.

### Migrationen und Startdaten

Aufträge mit der ersten Zeile `-- KeyForge PostgreSQL v2` enthalten die [SQL-Migrationen](../../../../Core/KeyForge/Content/PostgreSQL) und lassen sich mit demselben Bundle erneut ausführen. KeyForge prüft die Bundle-Kennung in den Rollenkommentaren und die erwarteten Berechtigungen. Die Passwörter bleiben beim Wiederholen erhalten. Bei einem Konflikt die Zuordnung zum Writer prüfen. Ältere SQL-Aufträge ohne diese Kennzeichnung nur einmal auf leeren Zielen ausführen.

Der Seed fügt die einzige Zeile in `dns.catalog` mit Revision 0, `zones = []` und `rendered = {}` ein. Eine vorhandene Zeile bleibt unverändert. Die erste Veröffentlichung in Schritt 3 setzt die standortspezifischen Werte. Für Mail legt SQL die Datenbank und den Zugang an. Die Registry und das erste Administratorkonto initialisiert [Stalwart](../../StalwartOrchestrator/Content/README.md) selbst.

Für einen isolierten Test mit PostgreSQL 15, OpenSSL und einem aktuellen Linux-Paket aus dem Repository heraus `python3 Extensions/Orchestrators/Networking/CoreDNSOrchestrator/Tests/PostgresSmoke.py /pfad/zum/paket --sql-only` als normaler Benutzer ausführen. Der Test prüft nach zwei Durchläufen die TLS-Anmeldungen für die verschiedenen Tunnel und verweigerte Schreibzugriffe.

## 3. DNS installieren und aktivieren

Die Befehle zeigen den ersten Start auf mirai im isolierten Staging. Die Standardwerte binden an `127.0.0.1:10553` und setzen die angekündigte A-Adresse ebenfalls auf Loopback. Vor einer öffentlichen Einrichtung die Listener-IP über `CELESTIA_DNS_ADDRESS` und die öffentliche IPv4-Adresse über `CELESTIA_DNS_RECORD_IP` festlegen. Der Assistent wählt bei externer Bindung Port 53. Die zugelassenen Zonen in `membership.json` und die Record-Werte in `initial.json` vor dem ersten Beitritt prüfen.

Auf jedem DNS-Host eine eigene Umgebung und eigene Verzeichnisse verwenden. Dateien für die Extension mit Modus 0600 und Verzeichnisse mit 0700 anlegen. `CREDENTIALS_DIRECTORY` enthält `keyforge_dns-cache` und `keyforge_postgresql-dns-staging-reader`. Nur der Primary erhält zusätzlich `keyforge_postgresql-dns-staging-writer`. Das dauerhaft laufende CoreDNS erhält immer nur den Reader. Bei privater Redis-CA auch `CELESTIA_DNS_REDIS_CA` setzen.

```bash
set -eo pipefail
umask 077
content=Extensions/Orchestrators/Networking/CoreDNSOrchestrator/Content
dns_action() { ./bin/CelestiaNova --run-once --load-extension corednsorchestrator "$@"; }
export CELESTIA_RUNTIME_ROOT=/var/lib/celestianova/runtime
export CELESTIA_COREDNS_RUNTIME_ROOT=/var/lib/celestianova/dns-mirai
export CELESTIA_DNS_POSTGRES_CA=/etc/celestianova/dns/pg-ca.pem
export CELESTIA_DNS_REDIS_CA=/etc/celestianova/dns/redis-ca.pem
export CELESTIA_DNS_REDIS_PASSWORD=keyforge://dns/cache
install -d -m 0700 "$CELESTIA_RUNTIME_ROOT" "$CELESTIA_COREDNS_RUNTIME_ROOT"
dns_action --coredns-setup mirai --configuration-depth auto | awk '/^\{/' > setup.json
jq -e '.derived.membership' setup.json > membership.json
jq -e '.derived.initialSpecification' setup.json > initial.json
dns_action --coredns-service install
dns_action --coredns-join "$PWD/membership.json"
dns_action --coredns-sync show | awk '/^\{/' | jq -e '.revision == 0 and .active == 0'
# Nur nach Prüfung des vollständigen Plans auf mirai
dns_action --coredns-publish "$PWD/initial.json" --coredns-expect 0
dns_action --coredns-service up
dns_action --coredns-service probe
dns_action --coredns-service telemetry
```

`install` nutzt DockerOrchestrator einschließlich des eingeschränkten [Bootstrap-Helfers](../../../../../Docs/LINUX_SERVICE_MODE.md) und baut das festgelegte Plugin-Image. Bei neuer Docker-Gruppenzugehörigkeit den Dienst neu starten. Für vorab geladene Images genügt `--coredns-service bootstrap` zur Laufzeitprüfung. Im automatischen Setup bleibt der DNS-Listener auf Loopback. Vor produktiver Freigabe Adressen, Ports, Redis-Namen, `domains` und Records anpassen. Auf dem zweiten Host ein eigenes Runtime-Verzeichnis wählen. Mit `--coredns-setup ost` die lokale Mitgliedschaft erzeugen. Die Schritte für `initial.json`, die Prüfung auf Revision 0 und `publish` auslassen. Nach dem Beitritt die gelesene Revision über `--coredns-sync show` mit der des Primary vergleichen. Die Domainliste ist eine lokale Freigabegrenze. Alle beteiligten Knoten müssen die veröffentlichten Zonen zulassen. Einen geänderten Listener oder eine erweiterte Liste `domains` vorab in einem neuen Runtime-Verzeichnis binden. Ein erneuter Beitritt mit abweichender Mitgliedschaft im alten Verzeichnis ist gesperrt.

## 4. Betrieb und Fehlerfälle

- Der Primary schreibt den validierten Gesamtplan und die gerenderten Zonen in einer einzigen SQL-Anweisung mit erwarteter Revision. Bei Konflikt `--coredns-sync show` lesen, Änderungen neu vergleichen und bestätigen. Nach unklarem Ausgang die Revision prüfen. Bei erfolgreichem Commit und fehlender lokaler Aktivierung `--coredns-sync refresh` ausführen. Für eine Rücknahme eine geprüfte ältere Spezifikation mit der aktuellen Revision neu veröffentlichen.
- Bei jedem Redis-Miss bestätigt PostgreSQL die Revision. Nur bei gleicher Revision darf der bereits geparste Zonenbaum erneut verwendet werden. Neue Daten werden aus PostgreSQL gelesen und geeignete Antworten in Redis gespeichert. Ist die Datenbank nicht erreichbar, führt der Miss zu `SERVFAIL`. Gültige Redis-Treffer bleiben bis zum Ablauf oder Präfixwechsel möglich. Ein Miss kann schon vor dem nächsten Refresh den neuen Datenbankstand lesen. Eine neue Zone benötigt den Refresh des Listeners. Mit `--coredns-sync show` die gespeicherte `revision` und die lokale `active` vergleichen und nach dem Reload `--coredns-service probe` ausführen. Positive und negative Antworten in externen Resolvern können bis zum TTL-Ablauf fortbestehen.
- `--coredns-service sanitize` liefert ein neues Beispiel mit synthetischen Namen und Dokumentationsadressen. Die Anzahl der Zonen und Record-Typen bleibt erkennbar. `--coredns-export active` erzeugt dagegen ein vertrauliches, portables Dateiformat. Im PostgreSQL-Profil werden diese Dateien nie als Notfallantwort geladen.
- `CELESTIA_DNS_DOT=on` ergänzt beim Setup einen TLS-Listener mit verpflichtendem Clientzertifikat der internen CA. `CELESTIA_DNS_DOT_PORT` ist standardmäßig 853. Zugriff per Firewall auf das private Netz begrenzen. Der Orchestrator holt das Serverpaar bei KeyForge und montiert nur dieses Paar und das öffentliche Root-PEM. Dafür muss der lokale KeyForge-Provider auf die benötigte PKI zugreifen können. Der Diensttunnel zu KeyForge allein stellt diese Dateien nicht bereit. Ein Austausch erfordert erneutes `up`. Vorhandene DNS-Ports bleiben erhalten.
- Prometheus, Health und Ready binden an `127.0.0.1`. Die Ports 9153, 8080 und 8181 lassen sich im Setup ändern. PulseCore erhält mit `telemetry` aggregierte Zähler und Gesundheitswerte. Abfragenamen und Client-IP-Adressen werden nicht weitergereicht.
- Für wiederkehrende Arbeit die [systemd-Vorlagen](Sync) und die [Umgebung](SYNC.md#zeitgeber-alle-30-minuten) vorbereiten. `sudo bash "$content/Sync/install-maintenance" mirai` aktiviert den halbstündlichen Refresh, minütliche Telemetrie und den wöchentlichen Versionsabgleich sonntags um 03:00 Uhr. Dieser übernimmt die Version des installierten Celestia-Pakets für laufende Instanzen. Er lädt keine beliebige neueste Version. Den gestaffelten Rollout und die Abnahme über zwei Standorte separat durchführen.

## Umstieg vom alten Betrieb

Zonenbearbeitung kurz sperren und den vollständigen Altstand sichern. Bei alten Auth-Attachments die maßgebliche Generation und die lokale Kopie vor dem Wechsel vergleichen. Die geprüften `zones` in die neue Listener-Spezifikation übernehmen, unter einem frischen Runtime-Pfad testen und bei leerem Katalog einmal über den Primary veröffentlichen. Die SOA-Seriennummer muss beim Wechsel für bestehende externe Sekundärserver vorwärtslaufen. Bei Bedarf vor der Erstpublikation unter administrativer Kontrolle die Startrevision im leeren Katalog anheben. In diesem Sonderfall die Prüfung auf Revision 0 und `--coredns-expect 0` im Beispiel durch die geprüfte Startrevision ersetzen. Der größte unterstützte Revisionswert ist 2.147.483.646. Alle Antworten, TTLs und den Ausfallpfad vor der Verkehrsumschaltung prüfen. Bis zur Abnahme bleibt die alte Umgebung für eine kontrollierte Rücknahme gesichert. Eine automatische Übernahme produktiver Daten erfolgt nicht.
