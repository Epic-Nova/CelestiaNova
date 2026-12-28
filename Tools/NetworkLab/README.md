# Isoliertes Netzlabor für Celestia Nova

[Projektübersicht](../../Docs/Zusammenfassung/UEBERSICHT.md) · [Testgrenzen](../../Docs/Done.md) · [Abnahme an zwei Standorten](../../Docs/MAIL-DNS-STAGING.md)

Dieses Labor startet PostgreSQL 15, zwei CoreDNS-Prozesse, Redis und einen privaten HTTPS-Proxy in einer kurzlebigen Linux-VM. Sechs WireGuard-Clients laufen mit getrennten Netzwerkschnittstellen. Alle Prozesse und Namen gehören zum Test. Es gibt keine öffentliche Netzwerkkarte, keinen veröffentlichten Port und keinen Zugriff auf Staging.

## Wiederholen

Auf Linux amd64 als normaler Benutzer ein frisch installiertes Celestia-Laufzeitpaket und die zugehörigen Quellen verwenden. Docker muss auf demselben Rechner laufen und das temporäre Verzeichnis lesen können. Der Test braucht Python 3, `ldd`, PostgreSQL 15 mit dem Debian-Verzeichnislayout, Redis 7 und die Zeitzonendaten für UTC. Die echten Programme `psql`, `postgres`, `pg_ctl`, `initdb` und `redis-server` müssen im Suchpfad stehen. Debian liefert für `psql` auch einen Wrapper. Daher den Binärpfad der Datenbank voranstellen.

Vorab das [CoreDNS-Image](../../Extensions/Orchestrators/Networking/CoreDNSOrchestrator/Content/Plugins/README.md) für den Quellstand bauen oder aus dem Linux-Laborpaket laden. Die Test-VM verwendet QEMU mit Softwareemulation, etwa 2,2 GB Gastspeicher und zwei temporäre Dateisysteme. Ein privilegierter Container oder KVM ist dafür nicht erforderlich.

```bash
export PATH="/usr/lib/postgresql/15/bin:$PATH"
package=/absoluter/pfad/runtime
docker build --tag celestia-netlab:test Tools/NetworkLab
python3 -B Tools/NetworkLab/run.py "$package"
```

Der [Testtreiber](run.py) erzeugt eine eigene CA, Zugangsdaten, SQL und WireGuard-Profile in einem privaten temporären Verzeichnis. Er benutzt dafür KeyForge und `--stalwart-prepare` aus dem angegebenen Paket. Der [Start im Container](boot.sh) lädt die VM mit einem flüchtigen Dateisystem. Die Datenbank erlaubt dem lokalen Testadministrator Zugriff über den Unix-Socket. Die Netzwerkzugriffe unterliegen den [erzeugten Dienstregeln](../../Extensions/Orchestrators/Networking/CoreDNSOrchestrator/Content/POSTGRES.md). Keine Testschlüssel oder Datenbankdateien in eine andere Umgebung übernehmen.

## Was ein erfolgreicher Lauf belegt

Der [Ablauf im Gast](guest.sh) muss `LAB PASSED` ausgeben und der Testtreiber mit Status 0 enden.

| Prüfung | Erwartung |
| --- | --- |
| DNS und Mail | Zwei DNS- und zwei Mail-Peers verbinden sich über getrennte WireGuard-Netze mit einem PostgreSQL-Server. Jede über TLS geprüfte Quelladresse stimmt mit dem Peer überein. |
| Rechte | Falscher Dienstzugang, Schreibzugriff der DNS-Replica, UPDATE mit Leserechten, Klartext und falscher TLS-Hostname scheitern. Beide Mail-Peers können dieselbe Testzeile lesen. |
| DNS | Der Primary publiziert zwei Revisionen. Beide CoreDNS-Instanzen erhalten auf einen Cache-Miss die zweite Revision, eine davon bei abgeschaltetem Redis. Ohne PostgreSQL bleibt der gültige Cache-Treffer verfügbar. Beide ungepufferten Anfragen liefern `SERVFAIL`. Nach dem Neustart antwortet der Server wieder. |
| Firewall | Der Regelprüfer erkennt die im Gast geleerte Weiterleitungskette. |
| Portal | Ohne Benutzer-VPN scheitert HTTPS. Zwei Geräte erreichen mit getrennten Schlüsseln denselben Nginx-Proxy und prüfen die interne Zertifikatskette und den Hostnamen. Nach dem Entfernen eines Peers im laufenden Tunnel bleibt nur das andere Gerät verbunden. |

**Grenzen.** Es gibt nur einen VM-Host und einen PostgreSQL-Prozess. Die Mailclients verwenden `psql`, hinter dem HTTPS-Proxy läuft eine statische Testseite. Der Entzug im laufenden Tunnel ändert keine gespeicherte Richtlinie. Redis lauscht nur lokal im jeweiligen Netzwerk-Namespace. Datenbank-HA, echte Standorte, Mailzustellung, dauerhafter automatischer Widerruf und Anmeldungen im Web bleiben gesonderte Abnahmen.

[Stalwart mit JMAP](../../Extensions/Orchestrators/Networking/StalwartOrchestrator/Tests/MailAdminSmoke.py) und [persönliche 2FA mit verschlüsselten Profilen](../../Docs/KEYFORGE-DOWNLOADS.md) haben jeweils eigene Tests.
