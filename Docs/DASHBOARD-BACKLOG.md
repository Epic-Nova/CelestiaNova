# Was im Dashboard noch fehlt

## Schemabasierte Steuerung als Grundlage

[Vom Schema zum Command](Zusammenfassung/04-Dashboard.md#vom-schema-zum-command) · [Ablaufdiagramm](Zusammenfassung/Diagramme/12-developer-dashboard.png)

- [ ] Versionierte Schemas und freigegebene Aktionen pro Extension, Ziel und Rolle abrufen. Mit dem DNS-Editor beginnen und dieselben Aktionen in CLI, CanvasCore und Developer-Dashboard prüfen.
- [ ] Formulare und Bestätigungen aus der Definition erzeugen. Den Auftrag mit Aktions-ID, Vertragsversion, Ziel und erwarteter Revision an Celestia senden. Serverseitig Berechtigungen und Eingaben prüfen. Keine frei eingegebenen Shell-Befehle ausführen.
- [ ] Vorschau, Konflikte, Teilerfolge und Auftragsstatus je Schritt anzeigen. Wiederholungen anhand derselben Auftrags-ID erkennen. Aktionen ohne Geheimnisse protokollieren.
- [ ] Die übrigen Bereiche über diesen Weg anbinden. Für jede Funktion das Schema, die erlaubten Commands und die Grenzen der jeweiligen Berechtigung dokumentieren.

## Nameserver und Staging

- [ ] `mirai.epicnova.net` als einzigen Primary führen. Standort und Namen einer Replica wählen. VPN-Verbindung, letzte Revision und Cache prüfen. NS und A/AAAA nur über den Primary ergänzen, Glue beim Registrar getrennt behandeln.
- [ ] Die [Setup-Stufen](Zusammenfassung/12-Setup-und-Staging.md) aus den Orchestratoren übernehmen. Quelle jedes übernommenen Wertes und neue lokale Identität getrennt anzeigen.
- [ ] Zustand der nativen PostgreSQL- und MariaDB-Cluster, letzten Restore, Writer und angeschlossene Dienste anzeigen. Passwörter, SQL-Seeds und private Schlüssel bleiben bei KeyForge.

Hier stehen die Aufgaben für Portal, Auth-API und Infrastructure Boot. Die [übrigen Portal-Ideen](Ideen/DASHBOARD-IDEEN.md) und die [kategorisierten Notizen](Ideen/README.md) ergänzen diese Liste. Die lokale Terminaloberfläche läuft schon in Celestia Nova.

## Gateway-Pools und Freigaben

- [ ] Je Pool das [Speicherverfahren](../Extensions/Services/Infrastructure/NovaGatewayService/Content/Workload/README.md), die registrierte Clusterkennung und die Bereitschaft für Workload-Befehle getrennt vom allgemeinen API-Status anzeigen. Bei 409 die bestätigte Revision neu laden. Nach einem Verbindungsabbruch eine Änderung vor erneutem Absenden abgleichen. Zugangsdaten bleiben im privaten Dienstkonto.

- [ ] [Richtlinien und Wahl](../Extensions/Services/Infrastructure/NovaLoadBalancerService/Content/Coordination/README.md) nach Umgebung, Deployment und Pool anzeigen. Koordinator, Wahlperiode, Stimmen, CPU, RAM und bestätigte Revision von den lokalen Workload-Schreibrechten unterscheiden.
- [ ] Grenzen für Parallelität und Zielzeit als Schema anbieten. Nur autorisierte Pool-Administratoren dürfen Änderungen mit erwarteter Revision einreichen. Bei Konflikten neu laden und erneut bestätigen. Die Datenbank-Identität bleibt im Backend. Persönliche Freigabe und Zeitpunkt protokollieren.
- [ ] Pro Eingang aktuelle Auslastung, Wartezeiten, Ablehnungen und Richtlinienfehler anzeigen. Neustartpflichtige Threadzahl getrennt von laufend wirksamen Grenzen darstellen. [Architektur](Abbildungen/gateway-routing.png)

- [ ] Die [kombinierten Zielwerte](NETWORK-ROUTING.md#token-und-gateway-pools) aus Shard, Umgebung und Deployment anzeigen. Nur autorisierte Kombinationen zur Auswahl anbieten. Das Formular beantragt ein Deployment-Token. Keine Tokenwerte oder internen Verifier-Schlüssel im Dashboard protokollieren.
- [ ] Pro Gruppe Primary, Replikas, aktive Anfragen, Freigabestatus, Revision und letzte gültige Prüfung anzeigen. Für Änderungen am Gewicht und Stilllegungen die aktuelle Instanzrevision verlangen. Eine überfällige Route und den tatsächlichen Prozesszustand getrennt anzeigen.
- [ ] Den Status veralteter Lesekopien, den Grund einer gesperrten Übernahme und die Freigabe der letzten Revision im Operator-Menü erklären. Die Leserechte je Netzwerk und Mandant serverseitig durchsetzen.

## Pakete und Serverrollen

- [ ] [Anmeldung und Rollenwechsel](Zusammenfassung/Diagramme/Paketfluss.svg) als Zustandsansicht mit registriertem Host, letzter Bestätigung, aktuellem Primary und Wahlperiode anzeigen. Fehlende KeyForge-Rechte melden, ohne Zugangsdaten offenzulegen.
- [ ] Auswahl zwischen Paketserver, geschütztem NovaCDN und festem GitHub-Release-Asset je Rolle verwalten. Freigabe, Hash, Signatur und berechtigte Zielhosts vor der Veröffentlichung prüfen.
- [ ] Auftragslisten mit Reihenfolge, Ergebnis je Schritt und kontrollierter Wiederholung erstellen. Die sechs Zeitqueues, letzte Leerung, Rückstände und abgewiesene Jobs sichtbar machen.

- [ ] [Serverrollen](Zusammenfassung/13-Paketserver-und-Updates.md) zuweisen, abhängige Extensions, Schemas und Content vor Freigabe auflisten. Soll- und Ist-Version je Host anzeigen.
- [ ] Paketversionen veröffentlichen und für die gewählten Umgebungen freigeben. Die feste Patchfrist von fünf Minuten anzeigen. Die längere Feature-Frist je Paket editierbar machen.
- [ ] Erfolgreichen Start, Übernahme, Auslaufen alter Instanzen, Fristüberschreitung und bestätigten Stopp einzeln verfolgen. Freigaben nachvollziehbar zurücknehmen und unbefristete Bestandszuweisungen kennzeichnen.

## Netzwerkinventar und lokale Entwicklung

- [ ] **Inventar-Editor** für die [geplante Server Registry](Zusammenfassung/15-Serververwaltung.md) mit Standorten, VRFs, VLANs, IPv4/IPv6-Präfixen, Hosts, Schnittstellen, Serverprofilen und Ports. Revisionen vergleichen, bei HTTP 409 neu laden, historische Stände gezielt wiederherstellen und sensible Daten im Audit begrenzen.
- [ ] **Deployment-Namen** aus dem [festen Schema](NETWORK-ROUTING.md) anzeigen. Namen und Konflikte vor der Freigabe prüfen. Die Inventarvorschau am Primary anfordern und einen geprüften Unterschied anzeigen. Ausgeschiedene Instanzen gesondert bereinigen. Es fehlt noch die automatisierte, authentifizierte Übergabe zwischen Server Registry, Primary und Gateway.
- [ ] **Lokale Dienste** mit expliziter Freigabe und Ablaufdatum verknüpfen. Command-Name, privates Ziel, gültige TLS-Kette und VPN-Verfügbarkeit prüfen. Kein Token an das Ziel übertragen. Widerruf auf Gateway, VPN und DNS abstimmen.
- [ ] **Private Resolver** mit erlaubten Clientnetzen, Standorten, Command-Adressen, VPN-Panels und optionaler mDNS-Schnittstelle verwalten. Ergebnisse der Gerätesuche vor einer Registrierung bestätigen. Ausfall und letzte erfolgreiche Aktualisierung sichtbar machen.
- [ ] **Plugin-Übersicht** aus den [44 Entscheidungen](COREDNS-PLUGINS.md) ableiten. Zwischen eingebaut, aktiviert, später prüfen und ausgelassen unterscheiden. Änderungen am Offline-Fragebogen alleine verändern keine Server.
- [ ] **Ausbau der Server Registry** für weitergehende NetBox-Funktionen planen. Noch offen sind reservierbare freie Adressen, differenzierte Mandanten- und Standortrechte, Suche und Filter, Freigaben, Geräte- und VM-Typen, Racks, Verkabelung, Stromversorgung und Provider-Leitungen. Der frühere Inventar-Endpunkt wurde zurückgenommen.

## Netzbereiche und Kundenwebsites

- [ ] **Gemeinsame Netzwerkübersicht** nach dem [Zwiebelmodell](Zusammenfassung/Diagramme/07-netzbereiche.svg) anzeigen. In der Ansicht „Alle Netzbereiche“ sehen berechtigte Personen gleichzeitig die Infrastruktur von Epic Nova (First Party), Community- und Partnernetze (Second Party) sowie externe Kundenprojekte (Third Party). Jeden Bereich einzeln filtern können.
- [ ] Für jedes Netz Betreiber, Organisation, Projekte, Dienste und Status zeigen. Bereichsübergreifende Verbindungen kenntlich machen, etwa die DNS- und HTTPS-Dienste von Epic Nova für eine Kundenwebsite. Bei einem Wechsel von Second zu First Party alle Freigaben separat überprüfen und protokollieren.
- [ ] Die API begrenzt Netze, Verbindungen und Zähler auf die jeweiligen Leserechte. Zur Abnahme mit einem berechtigten Plattformkonto alle drei Bereiche gemeinsam prüfen. Ein Kundenkonto für Pfotenpfad darf weder Atelier Linde noch interne Netze über Filter, Zähler oder Detailansichten entdecken.
- [ ] Für [zwei getrennte Kundenwebsites](Zusammenfassung/14-Netzbereiche-und-Webhosting.md) jeweils eigene Domainbestätigung, Zertifikat, Gateway-Route, Netz und Dienstidentität verwalten. Konflikte zwischen Mandanten vor der Freigabe anzeigen und blockieren.
- [ ] Datenbanken nur auf ausdrückliche Auswahl einrichten. Je Projekt das erlaubte Schema, das Kontingent, den letzten Sicherungsstand und den Entzug anzeigen. Die Oberfläche darf keine fremden Daten oder Schlüssel offenlegen.
- [ ] Eine Website sperren und Zugänge widerrufen können, während die übrigen Projekte weiterlaufen. DNS-Revision, TTL, letzte Zertifikatsprüfung und Rücknahme einer Freigabe sichtbar machen.

## Zonen und verbundene Domains

- [ ] **Berechtigungen** aus der angemeldeten Organisation und nachgewiesenen Domain-Zuordnung ableiten. Dem Primary nur die freigegebenen Namen übergeben. Domainwechsel, Entzug, Subdomains und zwei Mandanten mit ähnlichen Namen testen. Die lokale `domains`-Liste ersetzt keine Eigentumsprüfung.
- [ ] **Zoneneditor** aus [Schema und Aktionen](../Extensions/Orchestrators/Networking/CoreDNSOrchestrator/Content/Actions/coredns-zone-management.json) aufbauen. SOA, NS, TTL und Records bearbeiten, validieren, Änderungen vor dem Speichern anzeigen. Gelöschte Zonen und Rücknahmen ausdrücklich bestätigen. Pro Auftrag Benutzer, Zeit, Ziel und Revision protokollieren.
- [ ] **Alle Schreibaufträge** an mirai senden. Nur der Primary erhält den PostgreSQL-Writer. Der Browser erhält keine Datenbankzugänge.
- [ ] **Synchronisierung** zeigt PostgreSQL-Revision, lokalen Stand, Redis-Treffer und Fehler pro Knoten. Bei konfligierendem Stand neu vergleichen. Nach Commit und fehlender Aktivierung nur den Refresh wiederholen.
- [ ] **Betriebsansicht** mit getrennten internen und öffentlichen Endpunkten, DNS-Proben über TCP und UDP, Alter des letzten gültigen Stands sowie Cache- und RRL-Metriken. Diagnose nur im privaten Netz. Vor `enforce` Grenzwerte gegen normalen Spitzenverkehr prüfen.
- [ ] [Plugin-Fragebogen](COREDNS-AUSWAHL.html) bei Bedarf mit den freigegebenen Profilen verbinden. `alias` bei CDN-Einsatz und `wgsd` im VPN erneut bewerten. AWS bleibt aus.

## VPN-Explorer, Zertifikate und Rollen

[Die lokale KeyForge-Freigabe](KEYFORGE-DOWNLOADS.md) ist implementiert. Die folgenden Aufgaben betreffen das Webprojekt und die Auth-API.

- [ ] Pro Gerät den [Zugriff am Portalhost](KEYFORGE-DOWNLOADS.md#derselbe-dienst-für-zwei-persönliche-peers) und die Download-Erlaubnis getrennt anzeigen. Beim Widerruf das Ergebnis der laufenden und der gespeicherten WireGuard-Konfiguration prüfen. Ausstehende Bestätigung nach einem Hostausfall sichtbar lassen.
- [ ] Für `mail-admin` denselben Portalzugang mit einzelnen Geräteprofilen anbieten. Pro Download TOTP des aktuellen Kontos prüfen und eine signierte, kurzlebige Freigabe mit Gerätebindung ausstellen. Für geschützte Serverzertifikate ausschließlich `network-admin` des jeweiligen Netzes mit frischer 2FA zulassen.
- [ ] Das versiegelte Profil in der Auth-API zusätzlich mit dem umgebungsspezifischen APP_KEY verschlüsseln. Rollenwechsel und Peer-Sperren an alle zuständigen Instanzen übertragen. Vor parallelem Betrieb eine gemeinsame Einmalprüfung bereitstellen.

- [ ] [Schema-Ansichten](Zusammenfassung/04-Dashboard.md#welche-ansichten-das-schema-künftig-beschreiben-muss) für die Netzwerkzwiebel, Server, Diagramme, den CDN-Dateibrowser und die VPN-Verbindungen ergänzen.
- [ ] [Zertifikatskatalog und VPN-Explorer](Zusammenfassung/04-Dashboard.md#keyforge-katalog-und-vpn-downloads) pro Netzwerk und Server anzeigen. Beim Mailportal Profilpflicht, Root-Vertrauen und privaten Link zusammen zeigen.
- [ ] [Vorinstallierten Profiltyp verwenden](Zusammenfassung/04-Dashboard.md#auth-api-und-geschützte-wireguard-profile), verschlüsselte WireGuard-Datei zuordnen und als importierbare `.conf` ausgeben. Nur Benutzerprofile freigeben.
- [ ] [Rollen und persönliche 2FA](Zusammenfassung/04-Dashboard.md#rollen-und-zwei-verschlüsselungsschichten) serverseitig durchsetzen. Getrennte Freigaben, aktiver Rollenentzug und Gerätewiderruf müssen auch bei mehreren Auth-Instanzen funktionieren.

## Stalwart, WireGuard und KeyForge

- [ ] **JMAP** mit Sitzungsadresse und TLS-Status je Knoten anzeigen. Einen [öffentlichen Mailzugang](Zusammenfassung/11-JMAP-oeffentlich.md) erst nach Freigabe und Prüfungen aus dem Internet anzeigen. Das Panel und alle administrativen Aufrufe bleiben privat.
- [ ] **Mailverwaltung** für Domain, Postfach, Alias, Kontosperre und Quote über [gemeinsame Basisaktionen](Zusammenfassung/09-Installation-und-Netzwerk.md) aufbauen. Erweiterte Regeln, Speichereinstellungen und Zustellung im privaten Stalwart-Panel belassen.
- [ ] **Hardware-Schlüssel** mit Hauptgerät, mehreren Ersatzgeräten und Status je Slot erfassen. [Rotation und Verlust](Zusammenfassung/10-KeyForge-und-Hardware.md) mit Bestätigung und gesondertem Nachweis des neuen Zugangs begleiten. PIN und privates Material bleiben außerhalb des Browsers.

- [ ] **Mailserver** mit stabilem Profil, reserviertem Hostnamen, IP, Ports, Registry, Koordinator und Zustand anzeigen. Clusterbeitritt, Neustart und Entfernen mit Rollen und Bestätigung anbieten. Eine Änderung der gemeinsamen Datenbank braucht Sicherung und einen eigenen Migrationsablauf.
- [ ] **Zugang zum Management** nur aus dem VPN verlinken. Vorher Tunnel, internes DNS, TLS-Vertrauenskette und Erreichbarkeit prüfen. `mlsrv1.epicnova.net` soll im VPN auf die private Panel-Adresse auflösen. Öffentliche MX- und Adress-Records bleiben auf den Maildienst gerichtet.
- [ ] **VPN-Bereich** für Geräte, Peer-Freigaben, erlaubte Netze, letzten Handshake und Widerruf. WireGuard verwendet Schlüsselpaare. Den privaten Geräteschlüssel möglichst auf dem Endgerät erzeugen, nur den öffentlichen Schlüssel registrieren. Profile und QR-Codes als sensible Daten behandeln. Kein Download von Server- oder CA-Geheimnissen.
- [ ] **Zertifikate** mit Aussteller, DNS-Namen, Ablaufdatum, Status und Fingerabdruck anzeigen. Getrennte Downloads für öffentlichen Schlüssel (SPKI), Zertifikatskette und öffentliches CA-Zertifikat anbieten. Zum Einrichten des Vertrauens wird das CA-Zertifikat benötigt. Den Fingerabdruck über einen unabhängigen Kanal bestätigen.
- [ ] **Installation auf ausgewählten Servern** mit Zielvorschau, Autorisierung, erneuter Anmeldung, Ergebnis und Rollback. Interne CA für das private Panel, öffentliche Zertifikate für öffentlich erreichbare TLS-Dienste. Erneuerung, Import externer Ketten, Widerruf und CRL-Verteilung nachverfolgen. ACME-DNS-01 nur mit eng begrenzten DNS-Rechten.
- [ ] **Neue Anmeldung** mit Zeitpunkt, Gerät, grober Region und optional gekürzter IP melden. Bekannte Geräte verwalten, Sitzungen beenden, MFA aktivieren und Konto wiederherstellen. Keine Anmeldedaten oder persönlichen Bildinhalte in Testdaten übernehmen.

## Abhängigkeiten vor Staging

1. **Auth-API** hat den VPN-Profiltyp und benötigt die persönliche 2FA-Freigabe für den geschützten Export. DNS-Zonen liegen im eigenen PostgreSQL-Schema.
2. **Infrastructure Boot** soll die Profile, privaten Credentials, Redis-ACLs, Zeitgeber, Netzregeln und Startreihenfolge aus einer Infraboot-Datei anlegen. Getrennte Docker-Hosts benötigen externe gemeinsame Daten- und Koordinationsdienste. Automatische Provisionierung über Hostgrenzen, ausfallsichere Primärwahl, Backup und Wiederherstellung in Staging testen.
3. **Abnahme** mit einer freigegebenen Testdomain durchführen. DNS-Verteilung und Ausfall, externes Mail-TLS, Empfang und Versand, DKIM/SPF/DMARC, private Panel-Anmeldung, gesperrten Zugang ohne VPN und Zertifikatswechsel prüfen. DNSSEC-Signierung und Delegation beim Registrar separat planen.

## Hinweise aus den Bildvorlagen

Das Einstellungsfoto liefert eine Anregung für gruppierte Eingabefelder, direkt sichtbare Auslastung und ein Zurücksetzen je Gruppe. Kritische Zustände zusätzlich in Text ausgeben. Die Anmeldemail liefert die Idee für den Sicherheitshinweis. Die Übersicht zu Mechanismen für Anweisungen und Arbeitsabläufe ist eine separate Arbeitsnotiz. Sie ändert keine Berechtigungen oder persönlichen Einstellungen.
