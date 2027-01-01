# 🌌 Celestia Nova · Projektübersicht

[Arbeitsplan und Abnahme der Plattform](../PLATFORM-ETAPPEN.md)

🔐 [Erstanmeldung, Admin-Rolle und DNS-Umzug](../../Extensions/Orchestrators/CoreOrchestrator/Content/InfrastructureBoot/FIRST-LOGIN.md) · Plan zeigt den Einmalcode nach der Installation. VPN-Downloads benötigen den separaten KeyForge-Dienst.

📦 **[Portfolio im Monorepo](../../Extensions/Orchestrators/CoreOrchestrator/Content/InfrastructureBoot/MAC-SETUP.md#portfolio-aus-einem-monorepo)** · In **Plan → F2 → F3 Pin Git** den gemeinsamen Commit prüfen. Laravel und Astro erhalten je einen Build-Ordner, eine Domain und eine eigene Laufzeitdatei. [Testumfang](../Done.md#portfolio-im-monorepo)

[💻 Mac-Build](../../Celestia.command) · [Plan → Ubuntu 22.04](../../Extensions/Orchestrators/CoreOrchestrator/Content/InfrastructureBoot/MAC-SETUP.md) · [InfraBoot-Plan](../../Extensions/Orchestrators/CoreOrchestrator/Content/InfrastructureBoot/examples/ubuntu22-owner.infraboot) · [Natives Plan-Menü](../CLIENT-MODI.md#ubuntu-server-vom-mac-aus-planen) · [YubiKey und WireGuard](../../Extensions/Orchestrators/CoreOrchestrator/Content/InfrastructureBoot/scripts/mac-bootstrap/README.md)

🖥️ **Terminal** · [CanvasCore mit Ratatui](../FTXUI-RATATUI.md) · [Startmenü](../Abbildungen/celestia-menu.png) · [Extensions](../Abbildungen/ext.png) · [Planformular](../Abbildungen/controls.png) · [Dienstkarte](../Abbildungen/plan-topologie.png) · [Abhängigkeiten](../Abbildungen/plan-details.png) · [Netzkarte](../Abbildungen/mesh-topologie.png) · [Serverliste](../Abbildungen/mesh-serverliste.png) · [Bedienung](../CLIENT-MODI.md#karte-und-liste)

🟢 **Linux** · [55 Extensions geprüft](../Done.md#canvascore-mit-ratatui), davon [18 mit eigenen Menüdateien und 37 mit dynamischer Ansicht](../../Extensions/Core/CanvasCore/Tests/ExtensionExplorer.md). Der installierte Clienttest umfasste zwölf Extensions. Plan und Mesh zeigen interaktive Karten, Listen und Vollbildansichten. Der [Mesh-Test](../Done.md#canvascore-mit-ratatui) prüfte die Freigabe und bestätigte Änderungen über ein lokales Test-Gateway. Einzelne Aktionen bleiben der CLI vorbehalten.

**Bedienung** · `3` und Eingabe öffnen Plan. `Tab` wechselt die Ansicht, die Leertaste isoliert direkte Verbindungen und `F2` öffnet die Steuerung. Nach der Netzanmeldung öffnet **Dashboard** den freigegebenen Bestand. [Tests und Grenzen](../Done.md#canvascore-mit-ratatui)

**macOS** · Die Rust-Bibliothek baut für Apple Silicon und Intel. Der vollständige Client wartet auf einen Test am Mac. [Mac-Prüfungen auf GitHub](https://github.com/Epic-Nova/CelestiaNova/actions/workflows/macos-client.yml?query=branch%3Afeature%2Fmail-dns-keyforge) · [Lauf vor der neuen Kartenansicht](https://github.com/Epic-Nova/CelestiaNova/actions/runs/52831862394)

Im Projektordner prüft `bash Celestia.command --check` die Toolchain und die TLS-Verknüpfung. `bash Celestia.command --test` baut zusätzlich den Client und prüft die Menüs an einer isolierten Installation. Der Test endet vor SSH.

🟡 **Einzelserver** · Mit `bash Celestia.command` bauen und starten. In **Plan → F2** die Datei importieren, Dienste bearbeiten und lokale Vorlagen ergänzen. **Set up server** startet den geführten Ablauf. Die Abnahme mit eigenem Mac, YubiKey, Zielserver, Rollenimages und produktiven Zugangsdaten steht aus. Für Mail vorab die [Versand-IP und den PTR](../MAIL-DNS-STAGING.md#reverse-dns-für-den-versand) abstimmen.

[🖥️ Network management](../Abbildungen/network-management.jpg) · [APIs](../Abbildungen/network-apis.jpg) · [🔐 VPN](../Abbildungen/network-vpn.png) · [Menü-Schemas](../CONTROL-CENTER.md#vpn-und-weitere-menüs) · [📱 Mobil](../Abbildungen/network-preferences.jpg) · [🚀 Website veröffentlichen](../CONTROL-CENTER.md#eine-website-veröffentlichen) · [Schalter](../Abbildungen/network-onboarding.png) · [Steuerweg](../CONTROL-CENTER.md#steuerweg) · [Einrichtung](../CONTROL-CENTER.md#einrichtung-im-testnetz) · [Portal-Code](https://github.com/Epic-Nova/Nova-Web-Foundation/tree/feature/celestia-control/apps/network-portal)

[🔧 Bestehenden Server aktualisieren](../../Extensions/Orchestrators/CoreOrchestrator/Content/InfrastructureBoot/scripts/OWNER-CONTROLS.md) · [☰ Control depth und Settings](../CONTROL-CENTER.md#navigation-und-control-depth) · [Cloudflare](../CONTROL-CENTER.md#öffentliches-dns-mit-cloudflare) · [KeyForge und Auth-Rotation](../CONTROL-CENTER.md#container-und-anwendungsschlüssel)

🟢 **Im Labor getestet** · Web und Client steuern freigegebene Netzressourcen. Statische Websites lassen sich mit DNS-Prüfung, optionalem Nova-Rechtshinweis und Kontolink veröffentlichen und zurückrollen.

🟡 **Einschätzung** · Bereit für isoliertes Staging. Echte Nova ID, produktive 2FA, öffentliche Domains und TLS stehen aus. PHP- und Laravel-Builds sind offen.

[🌙 12 Hauptdiagramme und 4 Detailansichten](#diagramme) · [📦 Downloads im Cloud-Arbeitsbereich](#downloads) · [🧭 Übergabe für den nächsten Chat](UEBERGABE.md)

[🎯 Dein Auftrag](#dein-auftrag) · [📍 Projektstand](#stand-der-umsetzung) · [📚 Alle 15 Themen](#themen) · [🛠️ Technische Anleitungen](#betriebsanleitungen) · [🧪 Code und Tests](#code-und-tests) · [💡 Ideen](#ideen) · [🐙 GitHub](#github) · [🗃️ Frühere Downloads](#frühere-downloads)

**Direkt ansehen** · [Client und Fernsteuerung](../Abbildungen/client-steuerung.png) · [Backups und Staging](../Abbildungen/datensicherung.png) · [Ausfallseite animiert](../Abbildungen/gateway-503.gif) · [VPN-Hinweis animiert](../Abbildungen/gateway-vpn.gif) · [Beide ohne Bewegung](../REGIONALES-ROUTING.md#ausfall-und-private-portale) · [Regionale Eingänge](../Abbildungen/regionales-routing.png) ([SVG](../Abbildungen/regionales-routing.svg)) · [Gateway im Detail](../Abbildungen/gateway-routing.png) ([SVG](../Abbildungen/gateway-routing.svg)) · [Developer-Dashboard](Diagramme/12-developer-dashboard.png) · [Updateverteilung](Diagramme/11-update-server-a.png) · [Versionswechsel](Diagramme/10-versionswechsel.png) · [Server Registry](Diagramme/09-server-registry.png)

[🦀 Gateway und Lastverteilung](../../Extensions/Services/Infrastructure/NovaLoadBalancerService/README.md) · [🔑 Token und Rollen](../NETWORK-ROUTING.md#token-und-gateway-pools) · [Rust-SDK](../../Source/Rust/README.md) · [Registry und Updateablauf](15-Serververwaltung.md)

## Stand der Umsetzung

**Bestehende Auth-API aktualisieren** · [Änderung für den Mesh-Client](https://github.com/Epic-Nova/Auth-API/commit/fd61a081b018145959e2846ea034351b97ea23fe) übernehmen und `php artisan nova:publish-api-schema` ausführen. Für den Zugang muss ein Administrator die Netzwerkrolle vergeben. Die Erstinstallation vergibt keine Administratorrechte.

🟢 **Im Labor bestanden** · Automatische Menüwahl, signierte Partnerlisten, Mesh-Steuerung, gemeinsame ValveCore-Limits, DNS-Profile, Staging-Abgleich und Backup-Wiederherstellung.

[🖥️ Client und Plan](../CLIENT-MODI.md) · [🌐 Routing und Limits](../REGIONALES-ROUTING.md) · [📡 Domainvorlagen](../../Extensions/Orchestrators/Networking/CoreDNSOrchestrator/Content/Presets/README.md) · [🛟 Backups und Staging](../../Extensions/Orchestrators/CoreOrchestrator/Content/InfrastructureBoot/deploy/data-protection/README.md)

[🗄️ Neues Netzwerk einrichten](../DATENBANKSTART.md) · [🔑 Auth-API installieren](https://github.com/Epic-Nova/Auth-API/blob/fd61a081b018145959e2846ea034351b97ea23fe/README.md#initialize-auth-on-a-fresh-network) · [🧪 Testnachweise](../Done.md)

🟡 **Meine Einschätzung** · Bereit für isoliertes Staging. Offen bleiben der Gesamttest mit echter Nova ID, zwei Standorte, WAN-Last, physisches XDP und externe Alarmempfänger.

**Im Ausfalltest** · Ein Administrator bereitete eine Änderung am ersten Gateway vor. Nach dessen Abmeldung bestätigte der Primary die Änderung über das zweite Gateway genau einmal. Eine Wiederholung des Auftrags wurde abgelehnt. [Testprotokoll und Grenzen](../Done.md#client-betrieb-und-zugriffsschutz)

**Grenzen** · Die gemeinsame Begrenzung und die Fernsteuerung müssen ausdrücklich aktiviert werden. Bei aktiviertem Redis-Budget kostet eine normale Anfrage einen zusätzlichen Netzweg. Bei Ausfall des Writers antwortet der Eingang mit `503`. Der Mesh-Client darf das Gewicht ändern und Ziele herausnehmen oder wieder zulassen. Der Primary prüft Rolle und Einzelberechtigung. Staging erhält zeitgesteuerte Snapshots freigegebener Tabellen. Nutzerfelder benötigen eine eigene Freigabe. Das [Webprojekt und der Client](../CONTROL-CENTER.md) lesen den gemeinsamen Aktionskatalog. Öffentliche DNS-Änderungen und produktive Datenübernahmen wurden nicht ausgeführt. Die Laborpakete bleiben unsigniert.

**Tests** · 159 Auth-Tests, 44 DeploymentKit-Tests und fünf Tests für den PostgreSQL-Start mit KeyForge bestanden. Die Auth-API hat 43 Auth- und 22 Restrictions-Migrationen auf einer leeren MariaDB ausgeführt. Nach Entzug der temporären Migrationsrechte startete der Installer zweimal mit normalen Dienstkonten. Die Seeds erzeugten keine Benutzerkonten oder VPN-Schlüssel.

Der Gateway-Dienst läuft vollständig in Rust. Das [SDK](../../Source/Rust/README.md) verbindet ihn über die generische C++-Modulfabrik mit Celestia. Rust-Extensions können über das SDK freigegebene Operationen ihrer deklarierten Abhängigkeiten aufrufen. Bestehende C++-Methoden brauchen dafür einen Adapter. Die [Mehrheitswahl](../../Extensions/Services/Infrastructure/NovaLoadBalancerService/Content/Coordination/README.md) bestimmt den Koordinator für Lastgrenzen. Seine Wahl überträgt keinen lokalen Workload-Zustand.

Im [gemeinsamen PostgreSQL-Modus](../../Extensions/Services/Infrastructure/NovaGatewayService/Content/Workload/README.md) kann jedes freigegebene Gateway die letzte bestätigte Workload-Revision lesen und die nächste schreiben. Im [Ausfalltest](../../Extensions/Services/Infrastructure/NovaGatewayService/Tests/SharedIngressTests.py) blieb derselbe HTTPS-Eingang nach dem erzwungenen Stopp eines Gateways nutzbar. Die [Erstübernahme lokaler Dateien](../../Extensions/Services/Infrastructure/NovaGatewayService/Content/Workload/README.md#dateibestand-einmalig-übernehmen) braucht eine Schreibpause. Eine Live-Umstellung wurde nicht vorgenommen.

[Zwei aktive Eingänge](../../Extensions/Orchestrators/CoreOrchestrator/Content/InfrastructureBoot/deploy/network/ingress-ha/README.md) · [Gateway einrichten](../../Extensions/Services/Infrastructure/NovaGatewayService/README.md) · [Neue Rollen installieren](../../Extensions/Orchestrators/CoreOrchestrator/Content/InfrastructureBoot/deploy/REGISTRY-DEPLOYMENT.md) · [Messwerte](../../Extensions/Orchestrators/CoreOrchestrator/Content/InfrastructureBoot/benchmarks/GATEWAY-BENCHMARK.md)

[🔐 KeyForge-Freigabe und Testgrenzen](../KEYFORGE-DOWNLOADS.md) · [🧪 Netzlabor](../../Tools/NetworkLab/README.md) · [📋 Staging-Checkliste](../MAIL-DNS-STAGING.md)

[🗄️ PostgreSQL und Dienst-VPN](../../Extensions/Orchestrators/Networking/CoreDNSOrchestrator/Content/POSTGRES.md) · [🔑 KeyForge und APP_KEY](../KEYFORGE.md#gemeinsamer-laravel-schlüssel-je-auth-umgebung) · [🔐 VPN-Explorer, Zertifikate und 2FA](04-Dashboard.md#keyforge-katalog-und-vpn-downloads)

Die aktuelle Linux-Laborversion enthält die Datenbankwerkzeuge, den erweiterten QuickStart-Import, den PostgreSQL-Treiber, die KeyForge-Freigabe und die Verwaltung mehrerer Geräte am Mailportal. Die älteren Ubuntu-Rollenpakete 1.0.1 enthalten den früheren DNS-Stand. Sämtliche Laborpakete sind unsigniert.

- 🟢 **Im Labor getestet** · [DNS, Mail, KeyForge, Rolleninstallation und Updates](../Done.md). Der [gesicherte Update-Kanal](../../Tools/DeploymentKit/fleet/UPDATE-KANAL.md) läuft über WireGuard und RabbitMQ mit gegenseitigem TLS.
- 🟡 **Nächste Abnahme** · [Staging an zwei Standorten](../MAIL-DNS-STAGING.md). Zuerst eine Testzone über `mirai.epicnova.net` veröffentlichen, die SOA-Seriennummer auf beiden Hosts vergleichen und den Datenbankzugriff bei Redis-Ausfall prüfen.
- 🔵 **Geplant** · Standortübergreifende Abnahme, mandantenfähige Inventarsuche und [weitere Dashboard-Funktionen](../DASHBOARD-BACKLOG.md).

[📋 Nächste Schritte](07-Aktueller-Stand.md) · [✅ Abgeschlossene Arbeiten](../Done.md) · [🖥️ Dashboard-Backlog](../DASHBOARD-BACKLOG.md)

| Bereich | Ergebnis | Was noch aussteht |
| --- | --- | --- |
| [Client und Plan](../CLIENT-MODI.md) | Fleet, installierte Rollen und aktuelle Dienstmeldungen steuern das Menü. Signierte Partnerlisten, lokale Gerätefreigabe und [Mesh-Befehle](../../Extensions/Orchestrators/CoreOrchestrator/Content/InfrastructureBoot/deploy/celestia/MESH-CONTROL.md) sind geprüft. | Produktive Partneradressen signieren. Echte Nova ID und native Schlüsselbünde mit dem gesamten Entwicklungsnetz testen. |
| [Regionen und ValveCore](../REGIONALES-ROUTING.md) | Zwei Eingänge teilen optional ein [Redis-Budget](../../Source/Rust/ValveCluster/README.md) per mTLS. Die lokale Vorprüfung bleibt aktiv. | Redis bereitstellen, Latenz und NAT-Effekte messen und die gewünschten [Schutzfunktionen beim Zertifikatswechsel](../../Extensions/Orchestrators/CoreOrchestrator/Content/InfrastructureBoot/deploy/network/GATEWAY_ROLLOUT.md) festlegen. |
| [DNS-Profile](../../Extensions/Orchestrators/Networking/CoreDNSOrchestrator/Content/Presets/README.md) | Getrennte Sichten, eigene Subzonen, gemeinsame Website-Ziele, SRV, SPF, DKIM und DMARC. Die Prüfung umfasst Delegation, Glue und PTR. | Echte IPs und öffentliche DKIM-Schlüssel bereitstellen. Registrar und Adressanbieter müssen die externen Einträge übernehmen. |
| [3-2-1 und Staging](../../Extensions/Orchestrators/CoreOrchestrator/Content/InfrastructureBoot/deploy/data-protection/README.md) | Zwei verschlüsselte Ziele, HTTPS-Tresor, Restore, Fehlerüberwachung und wiederkehrende Kopien aller freigegebenen Tabellen. Nutzerdaten erfordern eine gesonderte Freigabe. | Getrennte physische Medien, zweiten Standort und Empfänger einrichten. Staging braucht eigene Migrationen und ein geprüftes Manifest. |
| [Update-Kanal](../../Tools/DeploymentKit/fleet/UPDATE-KANAL.md) | Alle Abonnenten erhalten dieselbe Liste über WireGuard und RabbitMQ mit gegenseitigem TLS 1.3. Jeder Host filtert lokal. Der Primary gibt die Zielversion frei. | Releases signieren und den Betrieb an zwei Standorten abnehmen. |
| [Labor](../Done.md) | Alle 44 DeploymentKit-Tests bestanden mit einem isolierten RabbitMQ-Broker über mTLS auf Loopback. Im vorherigen Lauf wurden KeyForge, WireGuard und ein Patchwechsel mit zwei Celestia-Prozessen geprüft. | Produktividentitäten, Hardwarekarte und Wechsel auf Bare Metal abnehmen. |
| [Datenbankstart](../DATENBANKSTART.md) | Eigene Logins, Startwerte und Wiederholungsprüfungen für die ausgewählten Dienste. | Produktive Identitäten, echte Routen und DNS-Zonen vor Ort bereitstellen. |
| [DNS und Mail](../MAIL-DNS-STAGING.md) | CoreDNS, Stalwart und Laravel liefen als Ubuntu-Rollenpakete. Die aktuelle CLI und der Terminaleditor verwalten Aliase und sperren neue Anmeldungen. | DNS-Verteilung über zwei Standorte, Redis-Ausfall und gemeinsame Maildaten im Staging prüfen. |
| [Diensttunnel](../../Extensions/Orchestrators/Networking/CoreDNSOrchestrator/Content/POSTGRES.md) | Mail und DNS nutzen getrennte Datenbanken, Rollen und WireGuard-Zugänge im selben PostgreSQL-Cluster. Der dritte Tunnel führt zu KeyForge. Die VM bestätigte vier Datenbankzugänge über TLS und WireGuard. Der KeyForge-Port wurde separat geprüft. | PostgreSQL, TLS und Tunnel zusammen über zwei Standorte prüfen. |
| [Zertifikate und VPN](../KEYFORGE-DOWNLOADS.md) | Zwei Testkonten erhielten nach eigener TOTP-Bestätigung getrennte Geräteprofile. Ein Peer ließ sich einzeln am aktiven Tunnel entfernen. Geschützte Serverzertifikate erfordern `network-admin`. Zwei Laravel-Prozesse und eine temporäre MariaDB bestätigten die zusätzliche Verschlüsselung des KeyForge-Umschlags. | Den Testaussteller durch die Login-UI mit separatem Aussteller ersetzen. Rollen und Widerrufe synchronisieren, die vorinstallierte Profildefinition mit der Ausgabe im Dashboard verbinden. |
| [Gateway-Pool](../../Extensions/Services/Infrastructure/NovaLoadBalancerService/README.md) | Zwei Rust-Eingänge, TLS 1.3, dynamische Parallelität und mehrere Gateways. [Tokenkontext](../NETWORK-ROUTING.md#token-und-gateway-pools) im Token oder in Redis. Redis verfolgt in beiden Fällen die Token-ID. | Rollen veröffentlichen und die echte Auth-API über den Eingang unter WAN-Last prüfen. |
| [Serververwaltung](15-Serververwaltung.md) | [Server Registry](../../Extensions/Orchestrators/CoreOrchestrator/Content/InfrastructureBoot/deploy/celestia/SERVER-REGISTRY.md), [MeshCore](../../Extensions/Core/MeshCore/README-SYNC.md) und [PostgreSQL-Wahl](../../Extensions/Core/MeshCore/Content/RegistryLease/README.md) sind verfügbar. Der Host meldet den Versionswechsel an den Primary. | Reale Netztrennung, Übergabe und standortspezifische Zuordnung der Dienste testen. |
| [Paketdienst](../../Extensions/Services/Infrastructure/NovaPackageService/README.md) und [Fleet Registry](../../Extensions/Services/Infrastructure/NovaFleetRegistryService/README.md) | Zwei private Celestia-Dienste mit mTLS, separatem SQLite-Speicher und Übernahmewerkzeug. | Altdaten nach Sicherung in Staging übernehmen und den gemeinsamen Brokerpfad freigeben. |
| [Developer-Dashboard](../CONTROL-CENTER.md) | Web und Terminal lesen dasselbe Schema. Die getesteten Aktionen umfassen Dienstgewicht, Website-Releases, DNS, PostgreSQL-Poolgrenzen und KeyForge. | Echte Nova-ID-Sitzung, privater Aussteller, alle Dienstprofile im Zielnetz und [weitere Ansichten](../DASHBOARD-BACKLOG.md). |
| [Netzbereiche](14-Netzbereiche-und-Webhosting.md) | Vier filterbare Ebenen mit freigegebenen Projekten. HTML und ZIP lassen sich für eigene Domains und Subdomains veröffentlichen. | Reale Registrar-Delegation, TLS und die beiden Kundenprojekte abnehmen. |

## Dein Auftrag

Diese Liste fasst die Entscheidungen zusammen. Welche Teile schon geprüft sind, steht in den [Testnachweisen](../Done.md). Die [offenen Arbeiten](07-Aktueller-Stand.md) bleiben separat sichtbar.

| Bereich | Ziel |
| --- | --- |
| [Bedienung](../CLIENT-MODI.md) | Bei einer Aufgabe direkt ins Dienstmenü starten, bei mehreren eine Auswahl zeigen. Ohne Verbindung Extensions durchsuchen, Netze auswählen und die Anmeldung auf Wunsch sicher speichern. Mesh erfordert Login und Netzwerk-Adminrolle. Mit **Plan** ein lokales Netzwerk mit gewählten APIs vorbereiten. |
| [Gateway](../REGIONALES-ROUTING.md) | Mehrere Rust-Gateways sollen Anfragen parallel übernehmen. Der gewählte Primary koordiniert. Region, Latenz, Last, Gesundheitsprüfung und Updatefristen steuern die Verteilung. ValveCore schützt Endpunkte unterschiedlich. Bei Ausfall oder VPN-Pflicht sieht der Browser eine passende Seite. |
| [Identität und Routing](../NETWORK-ROUTING.md#token-und-gateway-pools) | Die Auth-API prüft Signatur und Rechte für Umgebung, Deployment und Shard. Mit `bMinimizeTokenSize` liegt der Kontext in Redis. Beim vollständigen Token reicht dort die Zuordnung der Token-ID zum Konto. |
| [DNS und Mail](09-Installation-und-Netzwerk.md) | Zonen nur am Primary ändern, Redis vor PostgreSQL abfragen und regionale Ziele nach Verfügbarkeit auswählen. Interne Zonen, First-, Second- und Third-Party-Domains sowie Unterzonen verwalten. Stalwart-Knoten erhalten eine eigene Datenbank im gleichen Cluster. Die Mailports bleiben öffentlich, das Management liegt im VPN. |
| [KeyForge und Portal](04-Dashboard.md#keyforge-katalog-und-vpn-downloads) | Interne Zertifikate, öffentliche Downloads und individuelle WireGuard-Profile trennen. Rollen und persönliche Zwei-Faktor-Bestätigung sollen die Freigabe steuern. Das spätere Dashboard nutzt Schemas und freigegebene Commands. |
| [Betrieb und Updates](15-Serververwaltung.md) | Celestia verwaltet den Serverbestand, die Fleet Registry die Softwarezuordnung. Ein minimales System erhält Rollen, Schemas und Inhalte. Alle Hosts empfangen die gesicherten Updatehinweise und filtern lokal. Sammelzeit und Ablauffrist der alten Version bleiben getrennt. |
| [Daten und Wiederanlauf](../DATENBANKSTART.md) | Neue Installationen mit Migrationen und Startwerten vorbereiten. Für Staging nur zugelassene Daten übernehmen, Benutzerfelder ausdrücklich freigeben. PostgreSQL und MariaDB nach der 3-2-1-Regel sichern, Ausfälle melden und Wiederherstellungen prüfen. |

## Downloads

Die Versionsverwaltung enthält die [Quellen](../../), [Betriebsanleitungen](#betriebsanleitungen) und [Diagramme](#diagramme). Für die ausführbaren Laborpakete und die ZIP-Dateien gibt es im Cloud-Workspace einen eigenen Download-Index. Die Chat-Zusammenfassung verlinkt ihn direkt. Im Checkout liegt er unter `Artifacts/Releases/gateway-rust/DOWNLOADS.md`. Diese lokalen Dateien sind kein GitHub-Release.

| Vorhaben | Im Cloud-Workspace | Einstieg auf GitHub |
| --- | --- | --- |
| Dashboard und Client | `Celestia-Control.zip` mit beiden Quellständen und unsignierter Linux-x86_64-Laufzeit in `Artifacts/Releases/network-control/` | [Einrichtung](../CONTROL-CENTER.md) · [Testgrenzen](../CONTROL-CENTER.md#abnahmegrenzen) |
| Erste Website | `Beispielsite.zip` direkt im Projekt hochladen. Beide optionalen Einfügepunkte sind enthalten. | [HTML](../Beispielsite/index.html) · [Onboarding](../Abbildungen/network-onboarding.png) |
| Gateway im Labor prüfen | `CelestiaNova-Gateway-Linux.tar.gz` und `Auth-API-Gateway.zip`, separat zu konfigurieren | [Betriebsanleitung](../../Extensions/Services/Infrastructure/NovaLoadBalancerService/README.md) |
| Früheres Linux-Labor prüfen | `CelestiaNova-Linux-Labor.zip` mit Laufzeit und CoreDNS-Image für Linux amd64 | [Staging](../MAIL-DNS-STAGING.md) |
| In einem neuen Chat fortsetzen | `CelestiaNova-Uebergabe.zip` mit Dokumenten und Diagrammen | [Übergabe](UEBERGABE.md) |
| Lokal entwickeln | `CelestiaNova-Quellcode.zip` mit dem vollständigen versionierten Quellstand | [Build](../../README.md#mail-authoritative-dns-and-server-certificates) |
| Gateway-Seiten ausprobieren | `gateway-503.html` und `gateway-vpn.html` im Browser öffnen. Die Beispiele enthalten Testdomains. | [Vorlagen und Test](../../Source/Rust/GatewayPages/README.md) |
| Grafiken öffnen | `CelestiaNova-Diagramme.zip` mit SVG, PNG, GIF, HTML und draw.io | [Diagramme](#diagramme) |
| Skill installieren | `chat-handoff.zip` | [Skill und Anleitung](../../Tools/Skills/README.md) |
| Integrität prüfen | `SHA256SUMS` im selben Ordner | [Prüfung und Abnahme](../MAIL-DNS-STAGING.md) |

## Themen

[Entscheidungen im Überblick](README.md) · [Projekt-README](../../README.md) · [Aufgaben im Repository](../../TODO.md)

| Nr. | Thema | Worum es geht |
| --- | --- | --- |
| 01 | [CoreDNS](01-DNS.md) | Primary, Zonenverwaltung, Redis und PostgreSQL |
| 02 | [Stalwart, WireGuard und KeyForge](02-Mail-und-Vertrauen.md) | Mailports, privates Panel und Vertrauenskette |
| 03 | [Netzwerk und Gateway](03-Netzwerk.md) | Hostnamen, Umgebungen, Deployments und Auth-API |
| 04 | [Developer-Dashboard](04-Dashboard.md) | Schemas, Commands, VPN-Explorer, Zertifikate und CDN-Dateibrowser |
| 05 | [Staging](05-Staging.md) | Testumfang, Grenzen und nächste Abnahme |
| 06 | [Ideensammlung](06-Ideensammlung.md) | Notizen aus dem Gespräch und den Anhängen |
| 07 | [Aktueller Stand](07-Aktueller-Stand.md) | Offene Aufgaben und nächste Schritte |
| 08 | [Datenbanken und Hochverfügbarkeit](08-Datenbanken-und-HA.md) | PostgreSQL, MariaDB, Redis und Ausfallziele |
| 09 | [Installation und Netzwerkbeitritt](09-Installation-und-Netzwerk.md) | Vom Linux-Paket zum registrierten Mailserver |
| 10 | [KeyForge und Hardware](10-KeyForge-und-Hardware.md) | Interne CA, Hauptgerät, Reserve und Rotation |
| 11 | [Öffentliches JMAP](11-JMAP-oeffentlich.md) | Vorschlag für den Mailclient-Zugang |
| 12 | [Setup und Debian 12](12-Setup-und-Staging.md) | Konfigurationstiefe, mirai und native Datenbanken |
| 13 | [Paketserver und Updates](13-Paketserver-und-Updates.md) | Rolleninstallation, Bezugsquellen und Ablauffristen |
| 14 | [Netzbereiche und Webhosting](14-Netzbereiche-und-Webhosting.md) | Drei Netzbereiche und zwei Third-Party-Projekte |
| 15 | [Serververwaltung](15-Serververwaltung.md) | Server Registry, Fleet Registry, MeshCore und Lastverteilung |

## Diagramme

Die zwölf Hauptdiagramme, vier Detailansichten und die interaktive Mailansicht verwenden eine feste dunkle Farbpalette. PNG und SVG lassen sich direkt im Browser öffnen.

| Nr. | Ansicht | Weitere Formate |
| --- | --- | --- |
| Detail | [Client, Mesh-Zugang und bestätigte Änderungen](../Abbildungen/client-steuerung.png) | [SVG](../Abbildungen/client-steuerung.svg) |
| Detail | [Datensicherung und Staging](../Abbildungen/datensicherung.png) | [SVG](../Abbildungen/datensicherung.svg) |
| Detail | [Regionale Gateways und GeoDNS](../Abbildungen/regionales-routing.png) | [SVG](../Abbildungen/regionales-routing.svg) |
| Detail | [Gateway und Zielauswahl](../Abbildungen/gateway-routing.png) | [SVG](../Abbildungen/gateway-routing.svg) |
| 12 | [Developer-Dashboard · vom Schema zum Celestia-Command](Diagramme/12-developer-dashboard.png) | [SVG](Diagramme/12-developer-dashboard.svg) |
| 11 | [Zeitfenster, Broadcast und lokaler Filter auf Server A](Diagramme/11-update-server-a.png) | [SVG](Diagramme/11-update-server-a.svg) |
| 10 | [Versionswechsel und Load Balancing](Diagramme/10-versionswechsel.png) | [SVG](Diagramme/10-versionswechsel.svg) |
| 09 | [Server Registry, Fleet Registry und MeshCore](Diagramme/09-server-registry.png) | [SVG](Diagramme/09-server-registry.svg) |
| 01 | [Installation und Netzwerkregistrierung](Diagramme/01-installation.svg) | [Interaktiver Stalwart-Aufbau](Diagramme/stalwart-aufbau.html) |
| 02 | [Zweiter Mailserver und Cluster](Diagramme/02-cluster.svg) | |
| 03 | [JMAP und privates Management](Diagramme/03-jmap.svg) | |
| 04 | [CoreDNS, Redis und PostgreSQL](Diagramme/04-dns.svg) | |
| 05 | [Hardware-Schlüssel](Diagramme/05-hardware.svg) | |
| 06 | [Ubuntu-Base und Rolleninstallation](Diagramme/Paketfluss.svg) | |
| 07 | [Zwiebelmodell der drei Netzbereiche](Diagramme/07-netzbereiche.svg) | |
| 08 | [Zwei Third-Party-Websites](Diagramme/08-websites.svg) | |

[Seiten 01 bis 12 zum Bearbeiten in draw.io](Diagramme/Celestia-Netzwerk.drawio)

## Betriebsanleitungen

| Bereich | Dokumente |
| --- | --- |
| DNS | [CoreDNS-Orchestrator und CLI](../../Extensions/Orchestrators/Networking/CoreDNSOrchestrator/Content/README.md) · [Zonenabgleich](../../Extensions/Orchestrators/Networking/CoreDNSOrchestrator/Content/SYNC.md) · [Private Resolver](../../Extensions/Orchestrators/Networking/CoreDNSOrchestrator/Content/Private/README.md) |
| CoreDNS-Erweiterungen | [Alle 44 Entscheidungen](../COREDNS-PLUGINS.md) · [Interaktiver Fragebogen](../COREDNS-AUSWAHL.html) |
| Mail | [Stalwart-Orchestrator und CLI](../../Extensions/Orchestrators/Networking/StalwartOrchestrator/Content/README.md) · [Gemeinsame Registry](../../Extensions/Orchestrators/Networking/StalwartOrchestrator/Content/MANAGED-REGISTRY.md) |
| Identitäten und Netzwerk | [KeyForge](../KEYFORGE.md) · [Routing und Gateway](../NETWORK-ROUTING.md) · [Server-Login in der Auth-API](https://github.com/Epic-Nova/Auth-API/blob/1e66a51c818be7313f857e92f5ffdcc7225bcd70/docs/SERVER-LOGIN-TODO.md) |
| Bereitstellung | [Deployment Kit](../../Tools/DeploymentKit/README.md) · [Ubuntu-Base und Rollen](../../Tools/DeploymentKit/fleet/README.md) · [Linux-Dienst](../LINUX_SERVICE_MODE.md) · [Infrastrukturplanung](../DECLARATIVE_INFRASTRUCTURE_COMPOSITION.md) |
| Updates | [VPN, Zertifikate und Brokerrechte](../../Tools/DeploymentKit/fleet/UPDATE-KANAL.md) · [ContentForge](../../Extensions/Core/ContentForge/Content/README.md) · [Signaturen](../SYNCFORGE_SIGNED_UPDATES.md) · [Storage und CDN](../STORAGE_AND_CDN.md) |
| Bedienung und Tests | [CanvasCore mit Ratatui](../FTXUI-RATATUI.md) · [Lokale Integration](../LOCAL_INTEGRATION.md) · [Staging-Abnahme](../MAIL-DNS-STAGING.md) |

## Code und Tests

[Partnerliste signieren](../../Extensions/Orchestrators/CoreOrchestrator/Content/InfrastructureBoot/deploy/discovery/publish_networks.py) · [Browserfreigabe](../../Extensions/Orchestrators/CoreOrchestrator/Content/InfrastructureBoot/scripts/test-dev-approval.cjs) · [Terminal und Mesh](../../Extensions/Core/AegisCore/Tests/MeshClientPty.py) · [Gateway-Wechsel](../../Extensions/Services/Infrastructure/NovaLoadBalancerService/Tests/test_ingress.py) · [Verteilte Limits](../../Extensions/Services/Infrastructure/NovaLoadBalancerService/Tests/cluster_limits.py)

- **Gateway und Replikation** · [Test mit Laravel und Redis](../../Extensions/Services/Infrastructure/NovaLoadBalancerService/Tests/test_auth_exchange.py) · [Versionswechsel bis zur ersten Antwort](../../Extensions/Services/Infrastructure/NovaLoadBalancerService/Tests/test_update_flow.py) · [Latenzmessung](../../Extensions/Orchestrators/CoreOrchestrator/Content/InfrastructureBoot/benchmarks/GATEWAY-BENCHMARK.md) · [Rust-Eingang](../../Extensions/Services/Infrastructure/NovaLoadBalancerService/Tests/test_ingress.py) · [Scheduler](../../Extensions/Services/Infrastructure/NovaGatewayService/Source/Rust/src/lib.rs) · [Hostereignisse](../../Tools/DeploymentKit/fleet_traffic.py) · [Migrationshelfer](../../Tools/DeploymentKit/split_registry.py) · [Nachweise](../Done.md#gateway-server-registry-und-paketdienste)

- **Netzlabor** · [Aufbau und Grenzen](../../Tools/NetworkLab/README.md) · [VM-Ablauf](../../Tools/NetworkLab/guest.sh) · [Mehrere Geräte](../KEYFORGE-DOWNLOADS.md#derselbe-dienst-für-zwei-persönliche-peers)
- **Mailverwaltung** · [Alias und Anmeldesperre](../../Extensions/Orchestrators/Networking/StalwartOrchestrator/Content/README.md#aliases-and-account-login) · [JMAP-Test](../../Extensions/Orchestrators/Networking/StalwartOrchestrator/Tests/MailAdminSmoke.py)
- **DNS und Dienstzugänge** · [PostgreSQL-Plugin](../../Extensions/Orchestrators/Networking/CoreDNSOrchestrator/Content/Plugins/postgres.go) · [Integrationstest](../../Extensions/Orchestrators/Networking/CoreDNSOrchestrator/Tests/PostgresSmoke.py) · [KeyForge-Seeds](../../Extensions/Core/KeyForge/Source/ServiceSeed.cpp) · [Firewall-Prüfer](../../Extensions/Core/KeyForge/Content/check-service-vpn-firewall)
- **KeyForge** · [Download-Prüfung](../../Extensions/Core/KeyForge/Source/ProtectedDownload.cpp) · [Rollen und Verschlüsselung](../../Extensions/Core/KeyForge/Tests/ProtectedDownloadSmoke.py) · [Laravel-Schlüssel](../../Extensions/Core/KeyForge/Tests/AuthKeySmoke.py) · [CA-Übernahme](../../Extensions/Core/KeyForge/Tests/AuthorityMigrationSmoke.py)

- **Updateverteilung** · [Broker](../../Tools/DeploymentKit/fleet_broker.py) · [Zeitfenster und lokale Filter](../../Tools/DeploymentKit/fleet_updates.py) · [VPN und TLS](../../Tools/DeploymentKit/fleet_tls.py)
- **Freigabe** · [Fleet Registry](../../Tools/DeploymentKit/fleet_registry.py) · [Primary und Manager](../../Tools/DeploymentKit/fleet_node.py) · [Host-Daemon](../../Tools/DeploymentKit/fleet_host.py) · [Batch-CLI](../../Tools/DeploymentKit/celest_batch.py)
- **Konfiguration** · [Host](../../Tools/DeploymentKit/fleet/host.example.json) · [Rollen](../../Tools/DeploymentKit/fleet/policy.example.json) · [RabbitMQ](../../Tools/DeploymentKit/fleet/rabbitmq.conf) · [TLS-Profil](../../Tools/DeploymentKit/fleet/advanced.config) · [Firewall](../../Tools/DeploymentKit/fleet/updates.nft)
- **Prüfungen** · [Update-Kanal](../../Tools/DeploymentKit/tests/test_update_channel.py) · [Rollout mit mTLS](../../Tools/DeploymentKit/tests/test_fleet_tls.py) · [KeyForge-Zertifikate und PIV](../../Extensions/Core/KeyForge/Tests/PivSmoke.py)

## Ideen

[Nach Zuständigkeit](../Ideen/README.md) · [Infrastruktur](../Ideen/CELESTIA.md) · [Portal und Dashboard](../Ideen/DASHBOARD-IDEEN.md) · [Gorgeous Things und Debug Assist](../Ideen/GORGEOUS-THINGS.md) · [FH, Ash, Studios und Web](../Ideen/PROJEKTE.md) · [Spätere Sichtung und Social Media](../Ideen/SICHTUNG.md)

## GitHub

[Web Foundation und Portal · `b9afa34`](https://github.com/Epic-Nova/Nova-Web-Foundation/commit/b9afa34a659d7a5d8cd1080a0fc5ad2674799733) · [Portal einrichten](https://github.com/Epic-Nova/Nova-Web-Foundation/blob/feature/celestia-control/apps/network-portal/README.md#celestia-network-control)

Aktuelle Feature-Branches für [Celestia Nova](https://github.com/Epic-Nova/CelestiaNova/tree/feature/mail-dns-keyforge) und die [Auth-API mit Tokenvertrag](https://github.com/Epic-Nova/Auth-API/blob/feature/gateway-token-context/docs/ECOSYSTEM.md#gateway-deployment-tokens). Beide Quellstände liegen auch im [Cloud-Paket](#downloads).

[Datenbankstart in Celestia · `50c65a7`](https://github.com/Epic-Nova/CelestiaNova/commit/50c65a7ab5feea43a18f33f93a40b197bdc88a0b) · [Auth-API mit Datenbankstart · `247018f`](https://github.com/Epic-Nova/Auth-API/commit/247018f4f19897cc6fea7ed9894d507a08ae4a36) · [Gateway-Ausfalltest · `e2bc83e`](https://github.com/Epic-Nova/CelestiaNova/commit/e2bc83e3044f256019be4b43520257da9173ea97)

Frühere Veröffentlichungen und Vorlagen

- [Geräteprofile, Mailverwaltung, DNS-Import und Netzlabor · `5055771`](https://github.com/Epic-Nova/CelestiaNova/commit/5055771bebdd2f2f96695a488607669cac02b6b4)
- [PostgreSQL, WireGuard und KeyForge · `0f61e47`](https://github.com/Epic-Nova/CelestiaNova/commit/0f61e47ff470e3921704da92f9952adaf4a99324)

- [Erste Dark-Mode-Fassung und Mailansicht](https://github.com/Epic-Nova/CelestiaNova/commit/c0862a2ae77302aef126890c0d7cd2937397e357) · [Dashboard-Konzept](https://github.com/Epic-Nova/CelestiaNova/commit/ff35cc295c4a2de1a927b87eb27b802ed4644b5e) · [Gesicherter Update-Kanal](https://github.com/Epic-Nova/CelestiaNova/commit/4d68a57cc3b9babef913c93a263f02e79ed3f11a)
- [Auth-API · Rücknahme des Netzwerk-Inventars](https://github.com/Epic-Nova/Auth-API/commit/1e66a51c818be7313f857e92f5ffdcc7225bcd70) · [Historischer Inventarvertrag](https://github.com/Epic-Nova/Auth-API/blob/7e438d8/docs/NETWORK-INVENTORY.md)
- [CoreDNS QuickStart](https://github.com/Epic-Nova/CoreDNS-QuickStart) · [Internal CA Authority](https://github.com/Epic-Nova/Internal-CA-Authority) · [CoreDNS-Plugin-Katalog](https://coredns.io/explugins/)

## Frühere Downloads

Der [Cloud-Index](#downloads) enthält zusätzlich die früheren Ubuntu-Rollen, die alten Staging- und Fleet-Pakete, die ursprünglichen Diagramme, den Handoff-Skill, Patches und Git-Bundles. Das Linux-Paket aus `staging-native` enthält einen später zurückgenommenen Inventarpatch für die Auth-API. Es dient ausschließlich der Nachvollziehbarkeit. Neue Installationen mit dem aktuellen Laborstand testen.
