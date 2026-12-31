# Vom Linux-Paket zum registrierten Mailserver

[Übersicht](README.md) · [Befehle und Voraussetzungen](../../Extensions/Orchestrators/Networking/StalwartOrchestrator/Content/README.md) · [Verwaltete Gruppe](../../Extensions/Orchestrators/Networking/StalwartOrchestrator/Content/MANAGED-REGISTRY.md) · [Diagramme 01 bis 12 bearbeiten](Diagramme/Celestia-Netzwerk.drawio)

**Stalwart ist bereits eine Orchestrator-Extension.** Sie fordert das interne Panelzertifikat bei KeyForge an und kann das öffentliche Mailzertifikat ebenfalls dort beziehen. Heute sind drei Schritte zu unterscheiden. Celestia reserviert den Hostnamen, Stalwart registriert den Knoten in seiner eigenen Datenbank, anschließend prüft der Betreiber die Serverdaten anhand einer Exportdatei und gibt DNS gesondert frei. Die neue Server Registry in Celestia ist geplant. Ein gestarteter Container bestätigt erst einen Teil davon.

| Diagramm | Inhalt |
| --- | --- |
| [1 · Installation](Diagramme/01-installation.svg) | Aufrufe der Extensions in der Reihenfolge des nativen Profils |
| [2 · Zweiter Knoten](Diagramme/02-cluster.svg) | Beitritt, Maildaten und Prüfungen vor dem zweiten MX |
| [3 · Öffentliches JMAP](Diagramme/03-jmap.svg) | Vorgeschlagene Trennung von Mailclient und privatem Panel |
| [4 · DNS](Diagramme/04-dns.svg) | Schreibweg über den Primary und Antwortweg bei Redis-Ausfall |
| [5 · Hardware-Schlüssel](Diagramme/05-hardware.svg) | Rotation von Haupt- und Ersatzgeräten |
| [6 · Ubuntu und Rollen](Diagramme/Paketfluss.svg) | Registrierung, Freigabe und Austausch von Diensten |
| [7 · Zwiebelmodell](Diagramme/07-netzbereiche.svg) | Zuständigkeiten von Epic Nova, Communitys, Partnern und externen Kunden |
| [8 · Zwei Websites](Diagramme/08-websites.svg) | Gemeinsames DNS und HTTPS mit getrennten Projektnetzen und optionalem Datenbankzugriff |
| [9 · Server Registry](Diagramme/09-server-registry.png) | MeshCore-Kopien im Celestia-Verbund und geplante Inventaransicht |
| [10 · Versionswechsel](Diagramme/10-versionswechsel.png) | Bereitschaft, Lastverteilung und Fristen |
| [11 · Update-Kanal](Diagramme/11-update-server-a.png) | Gemeinsamer Broadcast und lokaler Filter auf dem Host |
| [12 · Dashboard](Diagramme/12-developer-dashboard.png) | Geplanter Ablauf vom Schema zur freigegebenen DNS-Änderung |

## 1. Erster Knoten

Für [Staging mit nativen Debian-12-Datenbanken](12-Setup-und-Staging.md) den Modus `native` wählen. KeyForge bereitet Zugänge vor. Die Datenbankadministration richtet sie auf dem jeweiligen Writer ein. Die Mail-Extension initialisiert die erste Registry einmal über `--stalwart-registry-up first`. Mit `--stalwart-up first` starten nur die drei Profildienste. Jeder weitere Knoten meldet sich an der vorhandenen Registry an.

![Einrichtung, Zertifikate, Mitgliedschaft und gesonderte Aufnahme in das Netzwerk](Diagramme/01-installation.svg)

Die Grafik zeigt den nativen Weg. Die SQL- und Schlüsseldateien aus `--keyforge-seed` vor `prepare` an die jeweils vorgesehenen Empfänger übergeben. Die Tabelle ergänzt die jeweiligen Unterschiede zum Docker-Labor mit `managed` und folgt [Command, ManagedRegistry und Manifest](../../Extensions/Orchestrators/Networking/StalwartOrchestrator/Source/StalwartOrchestrator.cpp). Mit `--stalwart-up first` werden die nötigen Vorbereitungen erneut geprüft. `plan` und `prepare` lassen sich getrennt für die Vorschau und Vorbereitung aufrufen.

| Phase | Wer fragt wen? | Ergebnis und Verhalten bei Fehlern |
| --- | --- | --- |
| Installation | Betreiber richtet Linux, lokale Images, Docker Compose, WireGuard, nftables, geschützte Verzeichnisse und Credentials ein. KeyForge initialisiert die interne CA einmal über `--keyforge-ca init`. | Im Staging `STALWART_REGISTRY=native` und `STALWART_CLUSTER=staging` vor der ersten Reservierung setzen. Die vollständige Automation per Infrastructure Boot ist offen. |
| Laden | Die ExtensionRegistry löst die [Abhängigkeiten](../../Extensions/Orchestrators/Networking/StalwartOrchestrator/StalwartOrchestrator.json) von `stalwartorchestrator` auf. | `keyforge`, `wireguardorchestrator` und `postgresqlorchestrator` stellen die Provider bereit. CoreDNS und Server Registry sind keine direkten Mail-Abhängigkeiten. |
| Vorschau | `--stalwart-plan first` ruft `TunnelFor("mail-first", false)` auf und prüft das lokale Inventar. | VPN-Parameter, Profil, Modus und möglicher Name. Die Nummer ist noch frei. |
| Native Daten | `--keyforge-seed` erstellt geschützte SQL-, Registry- und Redis-Dateien. Die Datenbankadministration wendet das SQL auf Debian 12 an. | Maildatenbank `nova_mail_staging` und separater Mail-Koordinator. Keine Datenbankcontainer. |
| Reservierung | `--stalwart-prepare first` oder `up` reserviert unter Sperre den nächsten Namen in `stalwart/nodes.json`. Der [WireGuardOrchestrator](../../Extensions/Orchestrators/Networking/WireGuardOrchestrator/Source/WireGuardOrchestrator.cpp) fordert via `TunnelFor(..., true)` den Server-Schlüssel über den KeyForge-Broker an. | `mlsrv1.epicnova.net` und geschützte `wg0.conf`. Der Peer liefert nur seinen öffentlichen Schlüssel. Nach einem späteren Fehler das gleiche Profil erneut verwenden. |
| Panel-TLS | StalwartOrchestrator ruft `ICertificateProvider::EnsureCertificate("internal", node.host)` bei KeyForge auf. | Die interne Kette und der Dienstschlüssel werden dem Panel-Proxy zugeordnet. Ohne gültiges Paar stoppt die Vorbereitung. Der CA-Schlüssel bleibt bei KeyForge. |
| Nur im Docker-Labor | [PostgreSQLOrchestrator](../../Extensions/Orchestrators/Database/PostgreSQLOrchestrator/Source/PostgreSQLOrchestrator.cpp) bereitet `mail-west` vor und bezieht getrennte Kennwörter über KeyForge. StalwartOrchestrator holt das Anwendungskennwort und den Koordinatorzugang. | PostgreSQL 17 mit Datenbank `celestia` und ein privater Redis-7-Dienst. Den Koordinator verwaltet die Mail-Extension selbst. Der DNS-Cache bleibt separat. |
| Erstinitialisierung | Nativ genau einmal `--stalwart-registry-up first` auf der leeren Datenbank ausführen. Im Docker-Labor kann auch `up` initialisieren. [Temporäre Container](../../Extensions/Orchestrators/Networking/StalwartOrchestrator/Content/bootstrap-registry) verwenden `x:Bootstrap/set` und anschließend `x:Coordinator/set`. | Einmalig Domain `epicnova.net`, Admin, Store und Koordination einrichten. `prepare` alleine startet keine Container. `registry-up` startet das dauerhafte Mailprofil noch nicht. |
| Mail-TLS | Bei `STALWART_MAIL_TLS=public` fordert `Manifest` zusätzlich `EnsureCertificate("public", node.host)` an. | KeyForge prüft einen Import oder nutzt den konfigurierten Aussteller. Stalwart muss die Dateien unter `/run/mail-tls/` den Listenern zuweisen. Standard `native` verwendet Stalwarts eigene Konfiguration. |
| Start | `--stalwart-up first` startet über Compose zuerst Firewall und WireGuard, dann Stalwart, dann den privaten nginx-Proxy. | Stalwart erhält eine eigene Registrierung mit begrenzter Laufzeit in der gemeinsamen Registry. `--stalwart-status first` prüft Dienststatus und den letzten Handshake. Der VPN-Client selbst benötigt ein eigenes Profil. |

Im Beispiel nutzt das Panel intern `10.72.30.1` und HTTPS über WireGuard. Die Freigabe am Docker-Host für Mailports erfolgt beim Start. Ungeprüfte Dienste bis zur Abnahme mit einer vorgeschalteten Firewall begrenzen. Ein fehlender MX verhindert keinen direkten Verbindungsversuch. [Portliste und Zertifikatsprüfung](02-Mail-und-Vertrauen.md#welche-ports-wohin-gehören)

## 2. Wie der Knoten ins Netzwerk kommt

**Heute führt der Betreiber diese Übergabe durch.** Geplant ist ein wiederaufnehmbarer Auftrag von Infrastructure Boot mit getrennten Bestätigungen für Profil, Stalwart, Inventar und DNS.

1. Mailprofil, Serverprofil-ID, Standort, Netz, Schnittstelle, IP und veröffentlichte Ports prüfen. Einträge aus `endpoints.local` bleiben lokal. Interne Panelziele ausschließlich im privaten Resolver führen. Den privaten Dienstnamen gemäß [Namensschema](03-Netzwerk.md) vom öffentlichen Mailnamen unterscheiden.
2. Die Inventar-API ist seit dem Gegencommit nicht mehr verfügbar. Für die Vorschau weiterhin eine geprüfte Exportdatei verwenden. Die neue [Server Registry](15-Serververwaltung.md) erhält Zustandsmeldungen. Der automatische Stalwart- und DNS-Abgleich bleibt offen.
3. `--coredns-inventory` erzeugt eine Vorschau für Gateway-Namen. Mailziele brauchen separat direkte A- und gegebenenfalls AAAA-Einträge. Ein MX muss auf einen Host mit Adress-Records zeigen. PTR beim IP-Anbieter setzen. DKIM im privaten Panel vorbereiten, SPF und DMARC am DNS-Primary prüfen. Für DNS-01 die benötigten TXT-Einträge bereits vor Zertifikatsanforderung über einen freigegebenen Primary-Weg ermöglichen. Eine automatische Certbot-Anbindung an diesen Primary fehlt.
4. Über `--coredns-edit` oder `--coredns-publish` mit PostgreSQL-Bindung die geprüfte Zone am Primary veröffentlichen. Die PostgreSQL-Revision ist unabhängig von der Inventarrevision. Aktive Revision je Replica, öffentliches Mail-TLS, Empfang, Versand, VPN und private Auflösung prüfen. Erst dann MX freigeben. Änderungen bei Bedarf mit der vorherigen Zone als neuer Revision zurücknehmen.
5. Scheitert ein Schritt, die letzte Bestätigung behalten. Keine zweite Hostnummer ziehen oder einen bereits initialisierten Cluster neu erzeugen. Bei unklarem PostgreSQL-Ergebnis `--coredns-sync show` prüfen. Wenn die neue Revision bereits gespeichert ist, `--coredns-sync refresh` ausführen. Andernfalls den Stand erneut vergleichen und die Änderung mit der aktuellen Revision bestätigen. Ein Entfernen aus dem Inventar beendet weder den Dienst noch bestehende Sitzungen.

## 3. Zweiter Knoten

![Zweiter Mailserver mit eigener Netzwerkidentität und gemeinsamem Speicher](Diagramme/02-cluster.svg)

`second` erhält eine eigene Bind-IP, eigene Schlüssel, eine eigene Liste [berechtigter Geräte](../KEYFORGE-DOWNLOADS.md#derselbe-dienst-für-zwei-persönliche-peers) und ein eigenes Subnetz. Bei einer eindeutigen nativen Gruppe im gemeinsamen Inventar übernimmt Celestia diese automatisch. Im Docker-Labor gilt das für die verwaltete Gruppe `west`. Bei mehreren Gruppen ist eine Auswahl erforderlich. `--stalwart-plan second` und `--stalwart-up second` führen die Vorbereitung für `mlsrv2.epicnova.net` aus. Der Knoten registriert sich separat. Eine bereits initialisierte Gruppe behält ihre Administration, Domains und Postfächer.

Beide Knoten lesen dieselben [Nachrichten und Anhänge in PostgreSQL](08-Datenbanken-und-HA.md). Redis koordiniert sie. Die gemeinsame Datenbank ist weiterhin ein einzelner Ausfallpunkt. Vor dem zweiten MX die Schritte zur Netzwerkaufnahme wiederholen und die wechselseitige Lesbarkeit prüfen. Über Hostgrenzen hinweg `native` oder `external` mit gemeinsamem gesperrtem Inventar und privaten verschlüsselten Verbindungen einsetzen.

## 4. Was in CLI, Ratatui und Portal gehört

[Mailverwaltung](../../Extensions/Orchestrators/Networking/StalwartOrchestrator/Content/README.md#domain-and-mailbox-management) verwendet denselben [C++-Dienst](../../Extensions/Orchestrators/Networking/StalwartOrchestrator/Source/MailAdmin.cpp) für `--stalwart-admin /privat/auftrag.json` und `--stalwart-edit first`. KeyForge liefert die Anmeldung. Die Anfrage geht an die lokale Stalwart-Instanz. `--stalwart-setup first` ist der separate Einrichtungsdialog.

| Bereich | CLI und Ratatui | Erweiterte Bedienung |
| --- | --- | --- |
| Mail | Domains auflisten, anlegen, deaktivieren, aktivieren und entfernen. Normale Konten auflisten, anlegen, umbenennen, quotieren und entfernen. [Aliase derselben Domain und Anmeldesperren](../../Extensions/Orchestrators/Networking/StalwartOrchestrator/Content/README.md#aliases-and-account-login) verwalten. | Privates Panel für fremde Alias-Domains, individuelle Berechtigungen, Rollen, Listener, DKIM, Zustellregeln, Spamfilter, Warteschlangen und Speicher. |
| DNS | [CoreDNSOrchestrator](01-DNS.md) mit CLI, schemabasiertem Ratatui-Editor, SOA, NS, TTL und Records. Änderungen immer am Primary. | Späteres Portal für verbundene Domains, Freigaben, Versionsvergleich, Verteilung, Cache, RRL und Diagnose. |

Vor der Dashboard-Anbindung Akteur, Berechtigungen je Domain, Anzeige von Revisionskonflikten und den Ablauf zur Wiederherstellung ergänzen. Das [öffentliche JMAP](11-JMAP-oeffentlich.md) bleibt ein eigener Freigabeschritt.
