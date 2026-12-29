# Celestia Nova und Infrastruktur

[Zur Übersicht](README.md) · [Portal-Aufgaben](DASHBOARD-IDEEN.md) · [Infrastrukturkonzept](../DECLARATIVE_INFRASTRUCTURE_COMPOSITION.md)

Die folgenden Punkte verbinden die Notizen mit dem vorhandenen Code. Der jeweilige Prüfpunkt bezeichnet den nächsten offenen Schritt. Bei Versionsangaben und Produktnamen gilt der Stand der Notizen.

## Adressen, Routing und Verfügbarkeit

| Quelle | Ausgangspunkt | Offener Prüfpunkt |
| --- | --- | --- |
| Z. 6–18, 26–27 | [Dienst, Umgebung, Host und Deployment](../NETWORK-ROUTING.md) sind verbindlich festgelegt. Die lokale Weiterleitung prüft die Freigabe und das registrierte Command-Ziel. | Gemeinsame Einstiegspunkte im Staging mit gesunden und berechtigten Instanzen prüfen. Bei Mehrdeutigkeit ablehnen. |
| Z. 10–18, 215–216 | Der CLI-Status von CoreDNS ist der erste Anwendungsfall für getrennte interne und öffentliche Endpunkte. | Das Schema des DNS-Status auf weitere direkt gehostete Dienste übertragen. Adressen, Ports, Transport, Erreichbarkeit und VPN-Pflicht getrennt liefern. Prüfen, dass ein reiner VPN-Endpunkt in öffentlichen Antworten fehlt. |
| Z. 26–27, 85–88 | Der [Tokenkontext](../NETWORK-ROUTING.md#token-und-gateway-pools) bindet Deployment, Umgebung und Shard an die Auth-Freigabe. | Fehlende URL-Werte nur aus einem gültigen, eindeutigen Berechtigungskontext übernehmen. Explizite Werte mit den Freigaben abgleichen. Signatur, Aussteller, Zielgruppe, Gültigkeit, Konto, Rollen, Scopes und Berechtigungen prüfen. Konflikte und abgelaufene Tokens ablehnen. Zwischen signierten Angaben und nachgeladenen Redis-Metadaten entscheiden. Widerruf und Redis-Ausfall mitprüfen. |
| Z. 100–101, 109–110 | Der [Gateway-Dienst](../../Extensions/Services/Infrastructure/NovaGatewayService/Source/WorkloadGatewayRuntime.cpp) verwendet einen Threadpool und den Rust-Scheduler. Ein eigener Rust-Dienst verteilt Anfragen auf mehrere Gateways. | Latenz, Warteschlangentiefe, Fehlerquote und Speicher unter Last messen. Anfragen begrenzen und Überlast sichtbar machen. Mit kleinen und großen AttachableData-Datensätzen prüfen, ob Seitenaufteilung, Größenlimits oder getrennte Lesewege nötig sind. Rust erst mit Messwerten beurteilen. |
| Z. 502–504 | Die erzeugten Compose-Dienste für [DNS](../../Extensions/Orchestrators/Networking/CoreDNSOrchestrator/Source/CoreDNSOrchestrator.cpp) und [Mail](../../Extensions/Orchestrators/Networking/StalwartOrchestrator/Source/StalwartOrchestrator.cpp) enthalten `restart: unless-stopped`. | Weitere dauerhaft laufende Profile prüfen. Einmalige Migrationen und bewusst gestoppte Dienste ausnehmen. Neustart des Docker-Daemons und bewussten manuellen Stopp getrennt testen. |

### Websites bei Bedarf starten

- [ ] **Betriebsarten** je Website festlegen. Zur Auswahl stehen Dauerbetrieb und planmäßiger Ruhezustand nach Leerlauf. DNS und Mail benötigen eine eigene Verfügbarkeitsvorgabe. (Z. 504)
- [ ] **Erster Abruf** beim Proxy löst für einen bekannten, ruhenden Dienst genau einen Start aus. Parallele Abrufe warten auf denselben Zustand. Bis zur bestandenen Bereitschaftsprüfung eine zeitlich begrenzte Warteseite für Browser liefern. Bei einem Fehler eine eindeutige Störung melden. Schreibende Anfragen nicht blind wiederholen. (Z. 504)
- [ ] **Überwachung** muss Ruhe, Start, Bereit, gestört und manuell gesperrt unterscheiden. Sicherstellen, dass ein Statusabruf keine ruhende Website startet. (Z. 504)

## DNS, Mail und Vertrauensstellung

- [ ] **Gemeinsamer Abnahmelauf** für die [CoreDNS-Zonen](../../Extensions/Orchestrators/Networking/CoreDNSOrchestrator/Content/README.md) und das [Stalwart-Profil](../../Extensions/Orchestrators/Networking/StalwartOrchestrator/Content/README.md). In Staging eine zugeordnete Domain freigeben, MX und Adressen auflösen, Mail-TLS prüfen, den Zugang zum Panel ausschließlich über VPN nachweisen und die Änderung zurücknehmen. (Z. 31–32, 92–94)
[Abgeschlossener Referenzabgleich und Testnachweise](../Done.md)
- [ ] Vor einer möglichen Archivierung verbleibende Nutzer, Vertrauensanker, Laufzeiten, Wiederherstellung und Verweise klären. Hardware-Schlüssel und DNSSEC getrennt abnehmen.
- [ ] **Interne CA pro Deployment** als Vertrauensgrenze definieren. [KeyForge](../KEYFORGE.md#server-certificates-on-linux) übernimmt schon die lokale Ausstellung. Festlegen, wer im Namen des Gateways für welche Hostnamen anfordern darf. Verteilung öffentlicher Ketten, Widerrufsinformationen, Neuverladung und Austausch der Root-CA auf mehreren Hosts testen. (Z. 92–94)
- [ ] **Hardware-Schlüssel ab 2027** rechtzeitig inventarisieren. Ablauf, Verlängerungsfenster, Zweitgerät und Verlustfall für YubiKey-Zertifikate sowie die separate Code-Signatur des GT-Installers dokumentieren. PIV, Windows-Code-Signatur, Server-TLS und die vorhandene OpenPGP-Paketsignatur haben unterschiedliche Vertrauensketten. (Z. 94–98)

## Pakete, Updates und isolierte Server

[Zielablauf, Zeitregeln und heutige Grenzen](../Zusammenfassung/13-Paketserver-und-Updates.md)

Die Reihenfolge vermeidet eine Aussperrung auf Hosts mit eingeschränktem Netzwerk.

1. **Produktivfreigabe.** Die [Ubuntu-Base und Rollenpakete](../Zusammenfassung/13-Paketserver-und-Updates.md) mit Hardware-Signatur und den tatsächlichen Staging-Identitäten freigeben. Die zusätzliche native Zielumgebung Debian 12 separat abnehmen. (Z. 20–24)
2. **Zustellung überwachen.** Überfällige Updates, fehlende Berechtigungen und Rückstände pro Zeitqueue im Dashboard sichtbar machen. Die Bedeutung von `pagere` in Z. 20 bleibt offen. (Z. 20–24)
3. **Prüfung und Installation trennen.** [ContentForge](../../Extensions/Core/ContentForge/Content/README.md) mit gültigem Paket, falscher Prüfsumme, fehlendem Cache-Inhalt und reproduzierbarem Abruf testen. Daemon-Updates über [SyncForge](../SYNCFORGE_SIGNED_UPDATES.md) erst nach Prüfung gegen den vorgesehenen OpenPGP-Kanal freigeben. Fehlgeschlagene Aktualisierungen müssen rückgängig zu machen sein. (Z. 20–24, 115)
4. **Hosts ohne Internet anbinden.** Primary als erreichbaren Ansprechpartner für Status, signierte Metadaten und geprüfte Pakete erproben. Den letzten gültigen Zustand bei einem Ausfall beibehalten, fehlende Aktualität im Graphen kennzeichnen und nach Wiederverbindung abgleichen. (Z. 215–216)
5. **SSH absichern.** Erst nach getestetem Updateweg, VPN-Zugang, Wiederherstellung über eine unabhängige Konsole und expliziter Freigabe Root-Login abschalten und externes SSH schließen. Ausfall der Primary und verlorenen VPN-Zugang in einer isolierten Umgebung prüfen. (Z. 20, 215–216)

## Architektur und neue Profile

| Quelle | Zuständigkeit | Nächste Entscheidung |
| --- | --- | --- |
| Z. 90, 115, 134, 137–139 | NovaCore und Orchestratoren | Alte Docker-Skripte mit aktuellen Content-Paketen abgleichen und noch benötigte Aktionen typisiert nach C++ übernehmen. Die [Pfadauflösung für Docker und dig](../../Extensions/Orchestrators/Networking/Compose.h) bei den übrigen kritischen Programmaufrufen prüfen. Tests mit unerwarteten `PATH`-Einträgen ergänzen. Gemeinsam genutzte Betriebssystem- und JWT-Hilfen nach tatsächlich mehrfach auftretenden Aufgaben bündeln. |
| Z. 82, 100–101, 144 | Celestia, InfraBoot und CanvasCore | Der [Vergleich von FTXUI und Ratatui](../FTXUI-RATATUI.md) liegt vor. Den DNS-Editor für Vergleichsmessungen heranziehen und ein eingegrenztes Modul für einen C++/Rust-Prototyp auswählen. Community-Projekte, Sprachschnittstellen, Speicherbesitz, Fehlerverhalten und Buildaufwand prüfen. Spätere Bindings für Rust oder Laufzeitsprachen separat bewerten. |
| Z. 136, 141–144 | API und Bots | GraphQL anhand einer Portalabfrage gegen die bestehende API abwägen. Bot-Dienst mit gemeinsamen Aktionen für Discord und Slack sowie plattformspezifischen Ein- und Ausgabeschemata als eigenes Modul prüfen. Berechtigungen und Zugangsdaten pro Plattform trennen. |
| Z. 29–34, 60, 213 | Webhosting und Firmenbetrieb | Auch Websites außerhalb des Spielebereichs unterstützen. Die drei privat genannten Testseiten erst mit Freigabe zuordnen. Laravel Cloud als Referenz für Bedienung untersuchen. Für n8n Ablauf, Persistenz und Verbindung zu KeyForge festlegen. |
| Z. 3–4, 413, 474, 563 | Separates Heimlabor | Stirling PDF, private Fotocloud, Jellyfin, NAS und Containervirtualisierung als optionale Profile sammeln. Für IoT ein eigenes VLAN mit Subnetz und dokumentierten erlaubten Verbindungen vorsehen. Keine privaten Bestände oder Netzadressen in den allgemeinen Infrastrukturplan übernehmen. |

Technische Aufgaben nach Entscheidung in die [zentrale Aufgabenliste](../../TODO.md) übernehmen. Portalansichten und interne Betriebsdaten sind im [Dashboard-Backlog](DASHBOARD-IDEEN.md) getrennt erfasst.
