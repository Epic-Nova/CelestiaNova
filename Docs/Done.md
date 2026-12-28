# Done · Celestia Nova

[Projektübersicht](Zusammenfassung/README.md) · [Offene Arbeiten](Zusammenfassung/07-Aktueller-Stand.md) · [Staging-Abnahme](MAIL-DNS-STAGING.md) · [Dashboard](DASHBOARD-BACKLOG.md)

Hier stehen abgeschlossene Arbeitspakete und ihre Testgrenzen. Die Betriebsanleitungen bleiben bei den Extensions. Ein lokaler Test ist keine Produktionsfreigabe.

## PostgreSQL, Diensttunnel und Benutzerdownloads

| Im Labor nachgewiesen | Grenze des Nachweises |
| --- | --- |
| [Zwei CoreDNS-Instanzen](../Extensions/Orchestrators/Networking/CoreDNSOrchestrator/Tests/PostgresSmoke.py) mit Redis und PostgreSQL über TLS. Der Primary veröffentlicht atomar. Ein veralteter Schreibstand scheitert. Bei gestoppter Datenbank bleibt ein Cache-Treffer nutzbar und ein Miss liefert `SERVFAIL`. | Die Quelladressen für die Datenbankregeln wurden simuliert. Keine produktive Migration oder standortübergreifende Abnahme. |
| [Drei getrennte WireGuard-Tunnel](../Extensions/Orchestrators/Networking/CoreDNSOrchestrator/Content/POSTGRES.md) mit echten Linux-Peers im isolierten VM-Test. Die DB-Wege ließen TCP 5432, der KeyForge-Weg TCP 8070 zu. Der jeweils andere Port war gesperrt. Der [Regelprüfer](../Extensions/Core/KeyForge/Content/check-service-vpn-firewall) lehnte eine leere Tabelle und eine geleerte Forward-Kette ab. | Porttests mit Testdiensten. PostgreSQL und die realen Tunnel wurden getrennt geprüft. |
| [CoreDNS-Betrieb](../Extensions/Orchestrators/Networking/CoreDNSOrchestrator/Source/DnsOperations.cpp) mit Docker-Prüfung, aktuellem Plugin-Image, DNS über TLS mit Clientzertifikat, PulseCore und anonymisiertem Beispielexport. | Frische Installation auf leerem Debian-Host, produktive Zeitgeber und Wechsel zwischen zwei echten Plugin-Versionen noch abnehmen. |
| [Bestehende Test-CA übernommen](../Extensions/Core/KeyForge/Tests/AuthorityMigrationSmoke.py), Index, Widerrufe, neue Ausstellung und Archivierung geprüft. Falscher Fingerabdruck blockierte den Reset. | Test-CA und simulierte PIV-Karten. Hardware und bestehende Produktions-CA bleiben unverändert. |
| [Gemeinsamer APP_KEY](../Extensions/Core/KeyForge/Tests/AuthKeySmoke.py) aus KeyForge mit Neuaufbau, Wiederverwendung und Import geprüft. Zwei Laravel-Prozesse konnten dieselben Daten lesen. | Lokale Provisionierung. Keine Umstellung bestehender Auth-Instanzen. |
| [Geschützte Downloads](KEYFORGE-DOWNLOADS.md) für zwei Mail-Admins mit eigenen Peers und zwei Netzwerkadministratoren mit Zugriff auf das gleiche Zertifikat. [Test](../Extensions/Core/KeyForge/Tests/ProtectedDownloadSmoke.py) mit KeyForge-Verschlüsselung, Laravel und einer eigenen MariaDB-LONGTEXT-Tabelle. Falsches Gerät, falsche Rolle, veraltete 2FA, Wiederholung, Änderung der Daten und Widerruf wurden abgewiesen. | Die signierte Bestätigung kam von einem Testaussteller. Login-UI, Rollenabgleich, produktiver Auth-Seeder und Browserdownload stehen aus. |

## Diagramme und Developer-Dashboard

- [x] Dunkle Darstellung für alle zwölf Diagramme einschließlich draw.io und PNG-Exporten, neun Mermaid-Abläufe und die [interaktive Mailansicht](Zusammenfassung/Diagramme/stalwart-aufbau.html) umgesetzt. Bestehende Dateipfade bleiben erhalten.

- [x] [Diagramme 01 bis 12](Zusammenfassung/UEBERSICHT.md#diagramme) mit bearbeitbaren Seiten, SVG-Ansichten und den zugehörigen Markdown-Abläufen abgeglichen. Der Installationsweg verwendet eine geprüfte Exportdatei. Das Inventar in Celestia und die Lastverteilung sind als Planung gekennzeichnet.
- [x] [Vom Schema zum Command](Zusammenfassung/04-Dashboard.md#vom-schema-zum-command) anhand des CoreDNS-Aktionskatalogs beschrieben. Fertig ist die Dokumentation. Weboberfläche und allgemeine Command-Schnittstelle bleiben im [Backlog](DASHBOARD-BACKLOG.md).

## Privater RabbitMQ-Update-Kanal

- [x] [Zeitfenster und lokale Filterung](Zusammenfassung/15-Serververwaltung.md#3-vom-zeitfenster-zum-broadcast) implementiert. Die gleiche Liste ergab im [Dreihosttest](../Tools/DeploymentKit/tests/test_update_channel.py) zwei, einen und keinen Auftrag. Ein Neustart vor der Publisher-Bestätigung verlor keine Nachricht. Der Primary holt je Auftrag die freigegebene Zielrevision ab. Nach einem zwischenzeitlichen Versionswechsel bricht der Worker den alten Auftrag vor dem Download ab. Vor Fälligkeit blieb die bisherige Version abrufbar.
- [x] 32 Deployment-Kit-Tests mit RabbitMQ 4 und C++-ContentForge bestanden. Die AMQPS-Tests verwendeten Loopback im Testadapter. Geprüft wurden auch das eingeschränkte Lesekonto, Fremdqueues, Publikationsverbote, der falsche DNS-Name, ein fehlendes bzw. falsch verwendetes Zertifikat, TLS 1.2 und AES-128-GCM. Das [Profil](../Tools/DeploymentKit/fleet/UPDATE-KANAL.md) lässt nur TLS 1.3 mit AES-256-GCM zu.
- [x] C++-KeyForge neu gebaut. Der [Zertifikatstest](../Extensions/Core/KeyForge/Tests/PivSmoke.py) prüfte die Trennung von Client und Server, P-256, Erneuerung und Widerruf. Die CA stellte die Laborzertifikate aus. Die Hardwarekarte und die HTTPS-Dienste für KVS und Wahl waren Testadapter.
- [x] In einer separaten Linux-6.8-VM zwei echte WireGuard-Peers und die nftables-Regeln gestartet. Der Client erreichte den Testbroker über den Tunnel und einen TCP-Weiterleiter am VPN-Endpunkt. Beide Queues erhielten die Nachricht. Bei abgeschaltetem VPN brach der Client vor dem Abruf der Login-Daten ab.
- [x] Neues leeres Ubuntu-Image und unsignierte Rollenpakete 1.0.1 gebaut. CoreDNS lud 13, Laravel 17 und Stalwart 15 Extensions. Alle drei Celestia-Prozesse wurden kontrolliert gestoppt. Im neuen Ubuntu-Image lief zusätzlich der vollständige Patchtest mit zwei echten Celestia-Prozessen, der CoreDNS-Rolle, ContentForge und dem Testbroker. Ein Versuch unter dem allgemein beschreibbaren Verzeichnis `/tmp` wurde von der Extension-Prüfung abgewiesen. Mit dem geschützten Basispfad `/var/lib/celestia-fleet` bestand der Test. Öffentliche Dienste, Produktionsidentitäten und ein echter Standortwechsel waren kein Teil dieses Tests.

## Projektübergabe und Codex-Skill

- [x] [Chat Handoff](../Tools/Skills/README.md) unter `d0d26b2` versioniert. Die Codex-Skillliste führt den Skill im Cloud-Profil und nach dem Entpacken der ZIP in einem leeren Testprofil als aktiv. Die Formatprüfung und vier [Archivtests](../Tools/Skills/tests/test_handoff.py) bestanden.
- [x] [Übergabeindex](Zusammenfassung/UEBERGABE.md) mit Starttext, Projektentscheidungen, Aufgaben, Diagrammen und Dokumentation für den nächsten Chat erstellt. Der [interaktive Mailaufbau](Zusammenfassung/Diagramme/stalwart-aufbau.html) zeigt die Varianten des Docker-Labors.

## Netzbereiche und Webhosting

- [x] [First, Second und Third Party](Zusammenfassung/14-Netzbereiche-und-Webhosting.md) im [Zwiebelmodell](Zusammenfassung/Diagramme/07-netzbereiche.svg) dokumentiert. Die beiden fiktiven [Kundenwebsites](Zusammenfassung/Diagramme/08-websites.svg) haben getrennte Projektnetze. Nur die Buchungsanwendung hat im Zielbild eine Datenbankfreigabe. Die neuen Seiten 07 und 08 sind in [draw.io](Zusammenfassung/Diagramme/Celestia-Netzwerk.drawio) bearbeitbar.
- [x] Staging-Diagramm, Domainregeln, Datenbankgrenzen und [Abnahmekriterien](Zusammenfassung/14-Netzbereiche-und-Webhosting.md#4-checkliste-für-die-freigabe) ergänzt. Die praktische Umsetzung, echte Domains und die technische Prüfung der Mandantentrennung bleiben offen. Es wurde keine Website veröffentlicht.

## C++ und Bedienung

- [x] [CoreDNS-QuickStart](Zusammenfassung/01-DNS.md#abgleich-mit-coredns-quickstart) und [Internal-CA-Authority](Zusammenfassung/10-KeyForge-und-Hardware.md) mit dem Quellstand verglichen. Die Referenzrepos bleiben unverändert.
- [x] CoreDNSOrchestrator rendert Corefile, SOA und Zonen. CLI und CanvasCore verwalten Zonen und Records mit Prüfung, Revision, Rücknahme und Reload. [QuickStart-Import](../Extensions/Orchestrators/Networking/CoreDNSOrchestrator/Source/QuickStart.cpp) liefert eine Vorschau. Die Originalvorlage `example.net` ergibt 21 zusätzliche Records und eine Warnung wegen verschiedener TTLs im RRset `@ A`.
- [x] Alle [44 Plugin-Entscheidungen](COREDNS-PLUGINS.md) dokumentiert. Redis-Antwortcache und RRL für autoritative Server, mDNS und recursor für private Standortauflösung sowie Unbound als getrennter Prozess. Redis-Snapshots, letzter gültiger Dateistand und Vorlagen für 30-Minuten-Abgleich und manuelle Aktualisierung.
- [x] StalwartOrchestrator verwaltet nummerierte Profile, private Panel-Zertifikate, WireGuard- und Mailkonfiguration sowie eine gemeinsame PostgreSQL-Registry. [Domain- und Kontoverwaltung](../Extensions/Orchestrators/Networking/StalwartOrchestrator/Source/MailAdmin.cpp) über `--stalwart-admin` und `--stalwart-edit`. Getestet wurden Anlegen, Listen, Domainstatus, Umbenennen, Quote, Löschbestätigung und Entfernen. Der Terminaleditor hat über das Schema eine echte Testdomain angelegt.
- [x] KeyForge stellt unter Linux mit OpenSSL interne Server- und PIV-Zertifikate aus. Import, Export öffentlicher Bestandteile, externer DNS-01-Helfer, Widerruf und signierte CRL sind vorhanden. Keine Übernahme der privaten Beispielschlüssel oder des alten CA-Index.
- [x] [PIV-Adapter](../Extensions/Core/KeyForge/Source/PivDevice.cpp) mit libykpiv, Gerätezuordnung und Schutz vor dem Überschreiben belegter Slots. [Test mit simulierten Geräten](../Extensions/Core/KeyForge/Tests/PivSmoke.py) umfasst alle vier Slots, CSR-Prüfung, Erneuerung, unabhängige Reserve, Rotation, Abbruch, Wiederaufnahme und zwei identische Kopien aus verschlüsseltem Import mit Gruppensperre. Der echte Treiber meldete erwartungsgemäß ein fehlendes Lesegerät. Ein physischer Token war nicht verfügbar.
- [x] Optionale private Bibliotheken und zugehörige Lizenzen in den Linux-Paketbau aufgenommen. `libykpiv.so.2` liegt in `Binaries/deps/keyforge`, OpenSSL kommt vom System. Drei Tests zur Extension-Auswahl bestanden.
- [x] Historischer Inventarversuch in der Auth-API mit `1e66a51` zurückgenommen. Autorisierte Gateway-Weiterleitung und private Auflösung für Entwicklungsmaschinen vorbereitet. Die Berechtigungen der Auth-API wurden mit SQLite geprüft. Die produktive Verbindung der Komponenten ist eine eigene Abnahme.
- [x] [Ablaufdiagramme](Zusammenfassung/Diagramme/Celestia-Netzwerk.drawio) als bearbeitbare Seiten und SVG, Entscheidung zu FTXUI und Ratatui sowie [Ideensammlung](Zusammenfassung/06-Ideensammlung.md) strukturiert.

## Staging und Konfiguration

- [x] Setup über die vier ContentForge-Stufen `auto`, `minimal`, `normal` und `advanced`. `mirai.epicnova.net` als Primary, weitere DNS-Profile als Reader. Geprüfte gemeinsame Einstellungen können aus einem privaten Setup-Kontext übernommen werden.
- [x] [KeyForge-Zugangspakete](../Extensions/Core/KeyForge/Source/ServiceSeed.cpp) für native PostgreSQL- und MariaDB-Dienste, getrennte Redis-ACLs und individuelle WireGuard-Schlüssel. Der [native Test](../Extensions/Core/KeyForge/Tests/NativeSeedSmoke.py) verwendet direkt ausgeführte Debian-12-Pakete in einem temporären Verzeichnis auf dem Debian-13-Host. PostgreSQL 15.18 akzeptierte das neue SCRAM-Kennwort, lehnte ein falsches ab und trennte Mail- und Routing-Rollen. MariaDB 10.11.18 setzte die drei Schemarechte, Quell-IP und TLS-Pflicht. Beide Clients verweigerten das erneute Anlegen bestehender Konten.
- [x] Redis 7.0.15 mit beiden generierten ACL-Dateien über private Unix-Sockets getestet. Der Writer konnte den Snapshot speichern. Der Reader durfte ihn lesen und konnte ihn nicht verändern. Auch Zugriffe auf andere Namespaces und über den Cache auf den Snapshot wurden abgewiesen. Der Mail-Koordinator durfte veröffentlichen und kein `FLUSHALL` ausführen.
- [x] Im Pseudoterminal beide Kurzbefehle in `advanced` geprüft. CoreDNS stellte sieben Fragen, Stalwart neun. Die beiden Formate lassen sich auch über `--describe-parameters` abfragen.
- [x] Zwei native Mailprofile mit eigener WireGuard-Identität, gemeinsamem Registry-Zugang und TLS-Parametern vorbereitet. Beide erzeugten Compose-Dateien enthalten ausschließlich Mail, Panel und WireGuard. Die Tests des kompletten Mailverkehrs zwischen zwei laufenden Instanzen nutzten bisher das separate Docker-Labor.

## Ubuntu-Base, Rollen und Betrieb über RabbitMQ

- [x] [Ablaufdiagramm](Zusammenfassung/Diagramme/Paketfluss.svg) und [Betriebsanleitung](../Tools/DeploymentKit/fleet/README.md) für die Anmeldung der leeren Ubuntu-Base, Verwaltung über den Host und geschützte Paketzustellung erstellt. Ein Linux-amd64-Image auf Ubuntu 24.04 wurde gebaut, als Release verpackt und mit derselben Image-ID wieder geladen.
- [x] Drei vollständige Rollenpakete erstellt und im Ubuntu-Container gestartet. Laravel lud 17 Extensions, CoreDNS 13, Stalwart 15. Alle drei Celestia-Prozesse ließen sich gezielt mit SIGTERM beenden. Die OpenSSL-3.0-Kompatibilität von HTTP-Transport und KeyForge wurde beim realen Start geprüft. Das ist der Nachweis für die Rollenlaufzeit. Der öffentliche Anwendungsbetrieb wird separat abgenommen.
- [x] Im [Deployment Kit](../Tools/DeploymentKit/tests) bestanden 22 Tests einschließlich der bestehenden Release- und Replikattests. Ein echter RabbitMQ-4-Broker verarbeitete alle sechs Zeitstufen mit simulierter Uhr. Die AMQPS-Verbindung verwendete ein Laborzertifikat. Ein separates Lesekonto durfte die eigene Queue lesen. Die gemeinsame `Updates`-Queue zu lesen und Nachrichten zu senden wurde jeweils mit 403 abgewiesen.
- [x] [Integrationstest](../Tools/DeploymentKit/tests/test_fleet_tls.py) über HTTPS, mTLS, AMQPS und den nativen C++-ContentForge-Cache. Host-Anmeldung, Freigabe, ungültige Signatur, verweigerter Abruf vor Zuweisung, Patch, doppelte Zustellung, Ablaufauftrag und veraltete Wahlperiode geprüft. Ein weiterer isolierter Lauf im Ubuntu-Image mit zwei echten CoreDNS-Celestia-Prozessen prüfte die Ablösung von 1.0.0 durch 1.0.1. Die alte Instanz wurde beendet, die neue blieb aktiv. In diesem zweiten Lauf war kein Broker eingebunden.
- [x] Desktop-Listen, Abbruch beim ersten Fehler, Ausfall der Bereitschaft, Fehlschlag nach Drain, Rücknahme, Neustart der Registry, Feature-Frist und Patchgrenzen 299/300/301 Sekunden geprüft. Beide systemd-Units bestanden `systemd-analyze verify`. Die Invocation-ID wurde mit simuliertem `systemctl` geprüft.
- [x] [Geschützte Downloads](../Tools/DeploymentKit/tests/test_fleet_download.py) mit simulierten CDN- und GitHub-Antworten geprüft. Ein öffentlicher CDN-Eintrag, eine ungültige Quelle oder veränderte Bytes berechtigen nicht zur Installation.

**Testgrenzen** · Auth-Wahl und KeyForge-KVS liefen als lokale HTTPS-Testdienste mit dem vorgesehenen Protokoll. Für die Release-Signatur wurde der vorhandene Testprüfer eingesetzt. Die [damaligen Laborartefakte](Zusammenfassung/UEBERSICHT.md#frühere-downloads) enthalten keine Produktionssignatur, Brokerzugänge oder privaten Schlüssel. Die reale Bare-Metal-Ablösung, Produktionsidentitäten, öffentliche Zielsysteme und das Web-Dashboard stehen im [Projektstand](Zusammenfassung/07-Aktueller-Stand.md).

## Versionswechsel bei Development-Replikaten

- [x] Die fünf [Tests für Docker-Replikate](../Tools/DeploymentKit/tests/test_replicas.py) bestanden lokal. Sie prüfen den Gesundheitszustand vor der Freigabe, endliche und unbefristete Fristen, Rücknahme während einer laufenden Anfrage, Wechsel des gewählten Primary und die eindeutige Image-Referenz. Externe Systeme werden im Test simuliert. Die [allgemeine Updateverteilung](Zusammenfassung/13-Paketserver-und-Updates.md) hat einen separaten Fleet-Pfad.

## Frühere lokale Prüfergebnisse

Für den aktuellen PostgreSQL-Pfad gelten die Nachweise oben. Das frühere DNS-Attachment in MariaDB ist entfernt. Der lokale Dateibetrieb mit Redis-Abgleich bleibt ein separates Profil.

| Prüffall | Ergebnis |
| --- | --- |
| DNS-Renderer mit AddressSanitizer und UndefinedBehaviorSanitizer | Gültige Pläne, Fehlereingaben, Serial, Rollback und Reload mit CoreDNS bestanden |
| Schema-Editor im Pseudoterminal | Zone und A-Record angelegt, Löschen verworfen und bestätigt |
| Zwei DNS-Prozesse und TLS-Redis | Primary schreibt, Replica verweigert direkte Änderungen, lokale Antworten bei Ausfall und Wiederanlauf bestanden |
| MariaDB 11.4 und HTTP-Testadapter | Publizieren, aktualisieren, Konflikte, Domainbindung und Verteilung bis zur Replica bestanden. Die echten Laravel-Berechtigungen sind gesondert zu prüfen |
| Redis-Antwortcache und RRL | Treffer, Versionswechsel, UDP-Grenzwerte, TCP-Fallback und Beobachtungsmodus bestanden |
| Stalwart 1.4 und PostgreSQL 17 | Zwei Profile, getrennte Leases, Admin-Anmeldung, zwei aktive Redis-Abonnements und Neustart bestanden |
| JMAP Mail | Temporärer Admin legte Testdomain und Postfach an. Normales Konto speicherte Entwurf und Anhang auf Knoten 1 und las sie auf Knoten 2 sowie nach PostgreSQL-Neustart bytegleich. Zugriff auf den Koordinator wurde verweigert. Das Backend behielt die konfigurierte Sitzungsadresse bei geändertem Host-Header. Isolierter Test ohne öffentlichen Port |
| Gateway und KeyForge | Protokoll-, HTTPS-, Zertifikats- und Pakettests bestanden. Für öffentliche Ausstellung kam ein lokaler Testanbieter zum Einsatz |
| WireGuard | Image gebaut, nftables-Regeln in eigenem Netzwerk-Namensraum geladen. Der Kernel meldet für WireGuard `Unknown device type`. Kein `/dev/net/tun` im Testcontainer |
| Private DNS-Dienste | Loopback, getrenntes Unbound, Standortauflösung, Command- und Panel-Adressen, Client-ACL und Vorschau auf dem Primary bestanden |
| Instanznamen | Gateway-HTTP-Tests einschließlich Production nach Development mit Test-Autorisierung, Topologie und Rollout bestanden |
| Historisches Netzwerk-Inventar in Auth, zurückgenommen | 31 Laravel-Tests mit SQLite für Inventar, Eigentümer, Deployment-Zugriff, Attachments und Endpoint-Katalog bestanden |
| Zeitgeber | Syntax und Kalender geprüft. Auf keinem Zielhost aktiviert |

Das frühere [Staging-Paket](Zusammenfassung/UEBERSICHT.md#frühere-downloads) ließ sich entpacken. Die äußere Prüfsumme, alle 41 enthaltenen Dateiprüfsummen und die Anwendbarkeit der drei Quellcode-Patches auf den angegebenen Basisständen wurden geprüft. `celest setup coredns mirai auto` meldete aus dem entpackten Verzeichnis `mirai.epicnova.net`. Zum damaligen Stand wurden acht draw.io-Seiten, acht SVG-Grafiken und sieben Mermaid-Graphen auf Struktur oder Darstellung kontrolliert.

Die früheren Prüfungen umfassen 483 Assertions in den 31 Laravel-Tests, drei Gateway-Tests, zwölf Topologie- und Daemon-Tests, sieben Rollout-Tests sowie den Offline-Fragebogen mit allen 44 Entscheidungen und zehn Fensterbreiten. Der Test mit `Host: jmap.example.test` zeigte, dass Stalwart die eingestellte Sitzungsadresse beibehält. Ein öffentlicher Eingang braucht eigene Adressen und eine eigene Berechtigungskontrolle.
