# Celestia Nova in Staging prüfen

## Aufbau

Im Paket liegen die Linux-Binärdateien und die Erweiterungen mit ihren Anleitungen. Das CoreDNS-Image wird separat ausgeliefert. Weitere Images und Zugangsdaten müssen auf den Zielhosts bereitstehen. Für Staging eine eigene Testdomain, Testpostfächer und ein isoliertes Netz einplanen.

1. Prüfsummen mit `sha256sum -c SHA256SUMS` prüfen. Laufzeitpaket in ein neues Verzeichnis entpacken. CoreDNS mit `docker image load -i celestia-dns-image.tar.gz` laden. WireGuard nach der [Mail-Anleitung](../Extensions/Orchestrators/Networking/StalwartOrchestrator/Content/README.md) bauen. Linux auf WireGuard, nftables, Docker Compose v2 und die benötigten Ports prüfen.
2. [KeyForge](KEYFORGE.md#server-certificates-on-linux) konfigurieren, internen Aussteller sichern und Vertrauensanker getrennt verteilen. `GATEWAY_TLS_SCOPE` explizit auf `internal` oder `public` setzen. Hinter NAT kann der Listener seine Außenwirkung nicht zuverlässig erkennen. Für öffentliche Mailprotokolle eine öffentlich vertrauenswürdige Kette hinterlegen. Das private Panel erhält ein internes Zertifikat.
3. [PostgreSQL für DNS und Mail](../Extensions/Orchestrators/Networking/CoreDNSOrchestrator/Content/POSTGRES.md) mit getrennten Diensttunneln und einer DNS-Replica einrichten. Zugriffsmatrix und Veröffentlichung über mirai prüfen.
4. Vor der ersten Reservierung für Staging [native Datenbanken](Zusammenfassung/12-Setup-und-Staging.md) mit `STALWART_REGISTRY=native` wählen. Für separate Labortests [verwaltete Mailgruppe](../Extensions/Orchestrators/Networking/StalwartOrchestrator/Content/MANAGED-REGISTRY.md) oder externen Cluster wählen. `STALWART_REGISTRY=managed` und `STALWART_CLUSTER=west` aktivieren die Verwaltung auf einem Docker-Host. Bestehende Standalone-Datenbanken werden nicht automatisch migriert. Jeder Knoten braucht eine eigene Bind-Adresse, eigene WireGuard-Schlüssel und ein eigenes Tunnelnetz.
5. Die Beispielnamen `mlsrv1.epicnova.net` und `mlsrv2.epicnova.net` werden im lokalen Inventar reserviert. Daraus entstehen keine öffentlichen DNS-Einträge. Den öffentlichen Maildienst und die interne Auflösung zum VPN-Panel getrennt prüfen.

### Reverse DNS für den Versand

Für den ersten Mailserver empfiehlt sich `mlsrv1.epicnova.net` als stabiler SMTP-Name. Der Provider setzt den PTR der tatsächlichen öffentlichen **Versand-IP** auf diesen Namen. Der öffentliche A-Eintrag muss wieder diese IPv4-Adresse liefern. Für ausgehendes IPv6 auch PTR und AAAA prüfen. Den ausgehenden SMTP-Client mit demselben EHLO-Namen konfigurieren. Der MX der Empfängerdomain bestimmt unabhängig davon, wo eingehende Mail ankommt.

Ein gemeinsamer Host darf für Web und Mail dieselbe IP verwenden. Auch `gateway.epicnova.net` kann als PTR dienen, wenn der Name stabil auf die Versand-IP zurückzeigt und der SMTP-Versender dazu passt. Bei GeoDNS, wechselnden Adressen oder einem vorgeschalteten Web-CDN einen eigenen Mailnamen vorziehen. Port 25 per TCP an Stalwart zustellen. HTTPS-Routing allein transportiert kein SMTP. Bei einem Proxy die ursprüngliche Client-IP über eine beidseitig unterstützte, vertrauenswürdige Konfiguration erhalten. Das private Verwaltungsportal bleibt im VPN.

Vor der Freigabe den PTR beim Provider und die öffentliche Vorwärtsauflösung von außerhalb des VPN prüfen. Die Versand-IP und den EHLO-Namen beim empfangenden Testserver kontrollieren. Für den Empfang einen MX-Zielnamen mit direktem A- oder AAAA-Eintrag verwenden und dessen TLS-Zertifikat testen.

## Netzwerkinventar und privater Resolver

Die [Namens- und Routinganleitung](NETWORK-ROUTING.md) enthält den Test mit einem Offline-Export am Primary. Für interne Auflösung das zweite Image-Archiv mit `docker image load -i private-resolvers.tar.gz` laden und das [private Profil](../Extensions/Orchestrators/Networking/CoreDNSOrchestrator/Content/Private/README.md) einrichten. Die [Plugin-Liste](COREDNS-PLUGINS.md) dokumentiert alle Entscheidungen. Der mDNS-Browser ist optional und auf eine lokale Schnittstelle beschränkt.

## Tests wiederholen

Die [bisherigen Testnachweise](Done.md) stehen getrennt von dieser Abnahme. Für das aktuelle Ziel zuerst den [nativen Aufbau unter Debian 12](Zusammenfassung/12-Setup-und-Staging.md) lesen. Schritt 4 oben beschreibt zusätzlich das lokale Docker-Labor. Für den PIV-Test die libykpiv-Header bereitstellen. Für den nativen Test als normaler Benutzer `initdb`, `pg_ctl`, `psql`, `mariadb-install-db`, `mariadbd`, `mariadb` und `redis-server` im Suchpfad vorhalten.

Zum Wiederholen im Quellrepository unter Linux ein installiertes Paket als `package` einstellen. Die Tests brauchen die in den Anleitungen genannten Images, Python 3 mit `pexpect` und `cryptography`, Node.js, Docker-Zugang, `dig` und OpenSSL. Für die optionalen Laravel-Prüfungen bei den beiden KeyForge-Tests als zweites Argument `../Auth-API` mit vorhandenen Composer-Abhängigkeiten angeben. Sie benötigen ein lokal verfügbares `laravelsail/php84-composer:latest` oder `CELESTIA_TEST_PHP` mit dem Pfad zu einem lokalen PHP 8.4 mit mbstring. Der kombinierte Profiltest verwendet eine eigene MariaDB ohne Netzwerkzugriff. Für die DNS-Tests einen Host mit lokalem Docker und freiem Loopback-Netz verwenden.

```bash
dns=Extensions/Orchestrators/Networking/CoreDNSOrchestrator/Tests
mail=Extensions/Orchestrators/Networking/StalwartOrchestrator/Tests
python3 Extensions/Core/KeyForge/Tests/PivSmoke.py "$package"
python3 Extensions/Core/KeyForge/Tests/NativeSeedSmoke.py "$package" --native --redis
python3 "$dns/QuickStartSmoke.py" "$package"
python3 "$dns/CanvasSmoke.py" "$package"
python3 "$dns/PluginSmoke.py"
python3 "$dns/PrivateSmoke.py" "$package"
python3 "$dns/PostgresSmoke.py" "$package"
python3 Extensions/Core/KeyForge/Tests/AuthorityMigrationSmoke.py "$package"
python3 Extensions/Core/KeyForge/Tests/AuthKeySmoke.py "$package"
python3 Extensions/Core/KeyForge/Tests/ProtectedDownloadSmoke.py "$package"
# Erweiterter Test mit zwei persönlichen TOTP-Faktoren und den Laravel-Abhängigkeiten
python3 Extensions/Core/KeyForge/Tests/ProtectedDownloadSmoke.py "$package" ../Auth-API --totp
python3 "$dns/ReplicationSmoke.py" "$package"
python3 "$mail/HostingTests.py" "$package" --docker-dns
python3 "$mail/MailAdminSmoke.py" "$package" --canvas
python3 "$mail/ClusterSmoke.py" "$package"
python3 "$mail/ManagedRegistrySmoke.py" "$package" --canvas
```

### Datenbank, VPN und privates Portal zusammen prüfen

Das [isolierte Netzlabor](../Tools/NetworkLab/README.md) startet mit `docker build --tag celestia-netlab:test Tools/NetworkLab` und `python3 -B Tools/NetworkLab/run.py "$package"`. Zuvor den Binärpfad von PostgreSQL 15 voranstellen und das CoreDNS-Image laden. Vier Dienst-Peers verbinden sich über WireGuard und TLS mit PostgreSQL. Gegen den privaten HTTPS-Proxy prüfen zwei weitere Peers getrennte Gerätezugänge und den Entzug eines Zugangs. Für den Maildatenbanktest wird `psql` verwendet, für das Portal eine statische Testseite. Die JMAP-Anmeldung prüft `MailAdminSmoke.py` gegen einen eigenen Stalwart-Prozess.

## Vor Freigabe offen

- [ ] Native Registry mit PostgreSQL über `hostssl` und privatem Redis über `rediss` vom Staging-Host aus initialisieren. DNS, Zertifikatsketten, falschen Hostnamen, Firewall, Failover und Wiederanmeldung beider Mailknoten prüfen.
- [ ] Zwei physische PIV-Geräte mit Testidentität, Berührung, PIN und CRL-Prüfung am Dienst abnehmen.

Die folgenden Zugriffsprüfungen gelten für das [aktuelle VPN-Profil](Zusammenfassung/09-Installation-und-Netzwerk.md). Ein [öffentlicher Mailzugang über JMAP](Zusammenfassung/11-JMAP-oeffentlich.md) braucht einen eigenen Testlauf. Das Panel bleibt in beiden Varianten auf das VPN begrenzt.

- [ ] [JMAP](../Extensions/Orchestrators/Networking/StalwartOrchestrator/Content/README.md#jmap-mail-clients) über WireGuard und HTTPS mit einem normalen Testkonto öffnen. Sitzung, private Endpunkte, Postfachabgleich und Anhänge auf beiden Knoten prüfen. Mailversand mit `EmailSubmission/set` an ein Testpostfach separat abnehmen. Ohne VPN müssen JMAP und Panel unerreichbar sein.

- [ ] Bis zur Server Registry in Celestia mit einem geprüften Offline-Inventar testen. DNS-Namen, Proxy und Zertifikate gemeinsam umstellen. Den privaten Resolver mit echten VPN-Clients prüfen, besonders Panelzugriff, getrenntes Mailrouting, mDNS auf dem Entwicklernetz und externe DNSSEC-Auflösung.

- [ ] Rollen und 2FA mit der echten Auth-API prüfen. Fremde Netze, gesperrte Geräte und erneut verwendete Freigaben müssen abgewiesen werden.
- [ ] WireGuard-Handshake vom zweiten Gerät herstellen. Von dort `https://mlsrv1.epicnova.net/admin/` mit gültiger interner Kette öffnen. Von außen und nach Entzug des Peers darf kein Zugriff auf Management und API möglich sein.
- [ ] Eingehende und ausgehende Testmail, STARTTLS und implizites TLS prüfen. Listener in Stalwart passend aktivieren. SPF, DKIM, DMARC, MX, NS und PTR vor einer Delegation kontrollieren. Für ACME zuerst den Staging-Aussteller nutzen.
- [ ] Den Austausch eines Knotens, Wiederherstellung aus Sicherungen sowie Ausfall der Datenbank und des Koordinators testen. Ein lokaler verwalteter Cluster bietet keine automatische Übernahme beim Verlust des Hosts.
- [ ] Profile und Timer in Infrastructure Boot verdrahten und den ersten echten Staging-Lauf mit Rücknahmeprotokoll durchführen. Das Dashboard bleibt ein eigener Arbeitsschritt.
