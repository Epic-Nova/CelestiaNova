# Celestia Nova · Übergabe

[PostgreSQL und Dienst-VPN](../../Extensions/Orchestrators/Networking/CoreDNSOrchestrator/Content/POSTGRES.md) · [KeyForge und Auth-Schlüssel](../KEYFORGE.md#gemeinsamer-laravel-schlüssel-je-auth-umgebung) · [VPN-Explorer und 2FA](04-Dashboard.md#keyforge-katalog-und-vpn-downloads)

## Starttext für den nächsten Chat

> Wir arbeiten an Celestia Nova. Lies zuerst die Gesamtübersicht, den aktuellen Stand und Done.md aus dem Abschnitt Einstieg. Vergleiche die Angaben mit dem aktuellen Checkout von CelestiaNova und Auth-API. Berücksichtige bestätigte Entscheidungen und unterscheide Laborergebnisse, Staging und Produktivbetrieb. Aktualisiere die zugehörigen Markdown-Dateien und Diagramme bei Änderungen. Verschiebe nachweislich Erledigtes nach Done.md und lasse ausstehende Abnahmen offen. Das Web-Dashboard ist ein eigenes Projekt. Zeige mir als Erstes, welcher Schritt für die isolierte Staging-Abnahme als Nächstes ansteht und woran wir seinen Erfolg erkennen.

## Arbeitsstand

- [Menüwahl und Steuerung](../Abbildungen/client-steuerung.png) zeigen die neue Aufgaben- und Netzwerkauswahl. Für [Änderungen an freigegebenen Instanzen](../../Extensions/Orchestrators/CoreOrchestrator/Content/InfrastructureBoot/deploy/celestia/MESH-CONTROL.md) den mTLS-Zugang zum Primary, die Rolle und die Kontofreigaben einrichten. Mit zwei Zugangsknoten das [optionale gemeinsame Budget](../../Source/Rust/ValveCluster/README.md) prüfen.
- [Datensicherung und Staging](../Abbildungen/datensicherung.png) mit zwei getrennten Medien und einem externen Empfänger abnehmen. Die wiederkehrende Übernahme benötigt ein genehmigtes Tabelleninventar.
- [CanvasCore und Plan](../CLIENT-MODI.md) erkennen zugewiesene Aufgaben und den Netzwerkmodus. Der [Auth-Stand `fd61a08`](https://github.com/Epic-Nova/Auth-API/commit/fd61a081b018145959e2846ea034351b97ea23fe) ergänzt die Rollenprüfung und die lesende Mesh-Ansicht. Bestehende Installationen brauchen `php artisan nova:publish-api-schema`.
- [Rust-Eingang und Gateway](../REGIONALES-ROUTING.md) verwenden den v2-Adapter und ValveCore. Bei HAProxy die Quelladressen für PROXY v1 ausdrücklich zulassen. Das private Worker-Profil ausschließlich hinter dem geschützten Pool aktivieren.
- [Domainvorlagen](../../Extensions/Orchestrators/Networking/CoreDNSOrchestrator/Content/Presets/README.md) und [GeoDNS](../../Extensions/Orchestrators/CoreOrchestrator/Content/InfrastructureBoot/deploy/network/ingress-ha/REGIONS.md) im getrennten Netz prüfen. Die Beispieladressen ersetzen und die privaten und öffentlichen Sichten getrennt halten.
- [Datenübernahme](../../Extensions/Orchestrators/CoreOrchestrator/Content/InfrastructureBoot/deploy/data-protection/README.md) auf einer leeren Staging-Datenbank mit dem vorgesehenen Schema beginnen. Die frühere Kopierdatei war in den verfügbaren Vorlagen nicht auffindbar. Das neue Werkzeug verwendet eine Positivliste für Tabellen und Spalten.

- **[Ersteinrichtung](../DATENBANKSTART.md)** mit dem [Auth-Installer `fd61a08`](https://github.com/Epic-Nova/Auth-API/commit/fd61a081b018145959e2846ea034351b97ea23fe) durchführen. Das neue Celestia-Startskript benötigt diese Version. Für das erste Quorum startet die vorgeschlagene Gateway-Richtlinie bei Revision 1. Keine Demo-Freigaben außerhalb des Entwicklungsprofils voraussetzen.

- **[Projektübersicht](UEBERSICHT.md)** mit [zwölf Hauptdiagrammen und vier Detailansichten](UEBERSICHT.md#diagramme), [technischen Anleitungen](UEBERSICHT.md#betriebsanleitungen) und [Downloads im Cloud-Arbeitsbereich](UEBERSICHT.md#downloads). Die frühere Dark-Mode-Fassung ist in [`c0862a2`](https://github.com/Epic-Nova/CelestiaNova/commit/c0862a2ae77302aef126890c0d7cd2937397e357) enthalten. Das [Developer-Dashboard](04-Dashboard.md) ist als Architektur beschrieben.

- **CelestiaNova** auf `feature/mail-dns-keyforge`. Aktuell sind die [Rust-Gateways](../Abbildungen/gateway-routing.png), getrennte Paket- und Fleet-Dienste sowie die Registry-Übernahme im Labor geprüft. Die Schritte für den Zielbetrieb stehen in der [Übersicht](UEBERSICHT.md). [`5055771`](https://github.com/Epic-Nova/CelestiaNova/commit/5055771bebdd2f2f96695a488607669cac02b6b4) ergänzt mehrere Geräte am Portal, Aliasverwaltung, Anmeldesperren, mehrzeilige Zoneneinträge und das [isolierte Netzlabor](../../Tools/NetworkLab/README.md). [`0f61e47`](https://github.com/Epic-Nova/CelestiaNova/commit/0f61e47ff470e3921704da92f9952adaf4a99324) enthält PostgreSQL für DNS, die Diensttunnel und die rollenbasierte KeyForge-Freigabe. `4ebcf23` erweitert KeyForge, CoreDNS, Stalwart und das Setup. `945fadb` enthält den Ubuntu-Rollenbetrieb und die Updateverteilung. `d0d26b2` enthält den wiederverwendbaren Codex-Skill.
- **Auth-API** auf `feature/gateway-token-context` ab dem Inventar-Revert `1e66a51`. Die Token-Erweiterung liegt in `bfc7724`. Die Server Registry gehört jetzt zu Celestia. Im Auth-Checkout steht der Betriebsvertrag in `docs/ECOSYSTEM.md` unter „Gateway deployment tokens“.
- **Abnahme** im lokalen Labor siehe [Done](../Done.md). 44 DeploymentKit-Tests mit RabbitMQ auf Loopback, der KeyForge-Test und ein separater WireGuard-Test mit zwei Peers waren erfolgreich. Der gesicherte Update-Kanal ist in [`4d68a57`](https://github.com/Epic-Nova/CelestiaNova/commit/4d68a57cc3b9babef913c93a263f02e79ed3f11a) auf `feature/mail-dns-keyforge` enthalten. Der standortübergreifende Staging-Lauf steht aus.

## Zuletzt nachgewiesen

Der Rust-Eingang, die getrennten Dienste, die MeshCore-Replikation und die Auth-API sind in [Done](../Done.md) mit ihren Testgrenzen erfasst. Die aktuelle Fassung ersetzt keine vorhandenen Installationen automatisch.

In einer Linux-VM erreichten vier Dienst-Peers denselben PostgreSQL-Server über getrennte WireGuard-Tunnel und TLS. Zwei CoreDNS-Prozesse prüften den Ausfall von Redis und PostgreSQL. Die Mail-Peers waren SQL-Clients. Zwei weitere Geräte nutzten denselben privaten HTTPS-Proxy mit einer Testseite. Nach dem Entfernen eines aktiven Peers funktionierte nur der zweite Zugang. Aliase und Anmeldesperren liefen separat gegen Stalwart 1.4.0 mit JMAP, CLI und CanvasCore.

Der [persönliche Freigabetest](../KEYFORGE-DOWNLOADS.md#4-auth-api-und-abnahme) hat gültige TOTP-Codes für zwei Konten geprüft. Ein fremder, abgelaufener oder wiederverwendeter Code und eine erneut vorgelegte signierte Freigabe wurden abgelehnt. Die Anbindung des echten Auth-Providers, die Anmeldung im Browser und die dauerhafte Synchronisierung der Peer-Liste sind weiter offen.

## Nächster gemeinsamer Test

Den DNS-Primary `mirai.epicnova.net` im isolierten Staging vorbereiten. Echte Testadressen, WireGuard-Peers, Dienstkonten und native Debian-12-Datenbanken prüfen. Eine Testzone über den Primary veröffentlichen und am zweiten Standort dieselbe SOA-Seriennummer nachweisen. Bei Redis-Ausfall muss PostgreSQL liefern. Bei gleichzeitigem Datenbankausfall muss ein Miss mit `SERVFAIL` enden. Danach die Rücknahme testen. Für die spätere Mailabnahme müssen beide Knoten dieselbe Testmail samt Anhang lesen können.

## Festgehaltene Entscheidungen

- **[VPN und Zertifikate](../KEYFORGE-DOWNLOADS.md)** mit freigegebenen Rollen, persönlicher TOTP-Bestätigung und separatem Geräteprofil. Der KeyForge-Umschlag wurde im Labor zusätzlich durch Laravel verschlüsselt und in einer MariaDB-Testtabelle gespeichert. Der Auth-Seeder reserviert den geschützten Profiltyp. Produktiver Aussteller, Rollenabgleich beim Abruf und Weboberfläche bleiben offen.

- **[Developer-Dashboard](../CONTROL-CENTER.md)** liegt auf `Nova-Web-Foundation/feature/celestia-control`. Web und Terminal verwenden den Aktionskatalog des Primary. Statische Uploads funktionieren im Labor mit optionalem Rechtshinweis und Konto-Link. Für Staging noch reale Anmeldung, 2FA, DNS, TLS und Worker-Profile verbinden.

- **[Update-Kanal im Deployment Kit](../../Tools/DeploymentKit/fleet/UPDATE-KANAL.md)** · Alle berechtigten Hosts erhalten denselben RabbitMQ-Broadcast. Die Verbindung nutzt WireGuard, TLS 1.3, AES-256-GCM und gegenseitige ECDSA-P-256-Zertifikate von KeyForge. Der Host filtert lokal vor seinen Containern. Erst der Primary autorisiert die Ausführung.

- **[Server Registry](03-Netzwerk.md#server-registry-in-celestia-nova)** und [Gateway-Pools](../NETWORK-ROUTING.md#token-und-gateway-pools) sind implementiert. Die Mesh-Replikas holen den Stand des Primary. Wahl und Datenübergabe getrennt testen. Die standortübergreifende Umschaltung und die verteilte Inventarsuche stehen aus.

- **[Gateway-Ausfall](../../Extensions/Services/Infrastructure/NovaGatewayService/Content/Workload/README.md)** ist im gemeinsamen PostgreSQL-Modus lokal geprüft. In Staging Dienstkonten, VPN und DNS-Ziel des Datenbank-Writers bereitstellen und die Migration mit einer eingefrorenen Kopie pro Cluster üben. Den PostgreSQL-Wechsel separat abnehmen.

- **DNS** schreibt ausschließlich am Primary in PostgreSQL. Bei Cache-Miss fragt der jeweilige DNS-Dienst selbst die Datenbank ab. Bei Ausfall gibt es ohne Treffer `SERVFAIL`. Lokale Dateiprofile sind getrennte Altmodi.
- **Mail** verwendet im Staging PostgreSQL für die gemeinsame Stalwart-Registry und Maildaten. Die öffentlichen Mailprotokolle und das private Panel haben getrennte Zertifikatswege über KeyForge. Das Panel bleibt im WireGuard-Netz. Öffentliches JMAP ist ein Vorschlag. Die Abnahme mit echten Hardware-Keys ist offen.
- **Deployment** beginnt mit einer leeren Ubuntu-Base. Primary und Host weisen Rollen zu. KeyForge, AMQPS und ContentForge schützen Zugriff und Paketbezug. Die fünfminütige Patchfrist und die konfigurierbaren Feature-Fristen sind im Labor geprüft. Die produktive Ablösung auf Bare Metal steht aus.
- **Netze** sind im Dashboard gemeinsam oder gefiltert sichtbar. First Party umfasst Epic Nova, Second Party eigenständig verwaltete Partner, Third Party externe Kundenprojekte. Rechte begrenzen die Sicht. Pfotenpfad und Atelier Linde sind fiktive Beispiele. Es wurde keine der beiden Websites veröffentlicht.

Die ZIP enthält die hier verlinkte Dokumentation und die Diagramme. Für Verweise in den Fachtexten auf Code, Installationspakete oder Ursprungsdateien werden zusätzlich die passenden Checkouts, Downloads oder Anhänge benötigt. Social-Media-Inhalte bleiben zur späteren Sichtung vorgemerkt.

## Einstieg

- [Gesamtüberblick und Entscheidungen](README.md)
- [Offene Arbeiten und nächste Schritte](07-Aktueller-Stand.md)
- [Erledigt, Testnachweise und Testgrenzen](../Done.md)
- [Dashboard-Backlog mit gemeinsamer Ansicht aller drei Netzbereiche](../DASHBOARD-BACKLOG.md)
- [Projekt-README](../../README.md)
- [Aufgaben im Repository](../../TODO.md)

## Themen aus dem Gespräch

- [01 · CoreDNS · Zonen, Verteilung und Plugins](01-DNS.md)
- [02 · Stalwart, WireGuard und KeyForge](02-Mail-und-Vertrauen.md)
- [03 · Hostnamen, Gateway und Auth-API](03-Netzwerk.md)
- [04 · Dashboard · Stand und Ausbau](04-Dashboard.md)
- [05 · Tests, Grenzen und nächster Staging-Lauf](05-Staging.md)
- [06 · Weitere Ideen aus dem Chat und den Anhängen](06-Ideensammlung.md)
- [08 · Datenbanken und Hochverfügbarkeit](08-Datenbanken-und-HA.md)
- [09 · Vom Linux-Paket zum registrierten Mailserver](09-Installation-und-Netzwerk.md)
- [10 · KeyForge · CA-Abgleich und Hardware-Schlüssel](10-KeyForge-und-Hardware.md)
- [11 · Öffentliches JMAP für Mailclients](11-JMAP-oeffentlich.md)
- [12 · Staging mit mirai und nativen Datenbanken](12-Setup-und-Staging.md)
- [13 · Paketserver, Rollen und Updatefristen](13-Paketserver-und-Updates.md)
- [14 · Drei Netzbereiche und zwei externe Websites](14-Netzbereiche-und-Webhosting.md)
- [15 · Serververwaltung und Updates](15-Serververwaltung.md)

## Diagramme

- [12 · Developer-Dashboard und Celestia-Commands](Diagramme/12-developer-dashboard.png) · [Vektorgrafik](Diagramme/12-developer-dashboard.svg)
- [11 · Zeitfenster und Broadcast für Server A](Diagramme/11-update-server-a.png) · [Vektorgrafik](Diagramme/11-update-server-a.svg)
- [10 · Versionswechsel](Diagramme/10-versionswechsel.png) · [Vektorgrafik](Diagramme/10-versionswechsel.svg)
- [09 · Server Registry](Diagramme/09-server-registry.png) · [Vektorgrafik](Diagramme/09-server-registry.svg)
- [08 · Zwei Kundenwebsites](Diagramme/08-websites.svg)
- [07 · Zwiebelmodell der drei Netzbereiche](Diagramme/07-netzbereiche.svg)
- [06 · Ubuntu-Base, Rollen und Updates](Diagramme/Paketfluss.svg)
- [05 · Hardware-Schlüssel](Diagramme/05-hardware.svg)
- [04 · DNS und Redis](Diagramme/04-dns.svg)
- [03 · JMAP und privates Panel](Diagramme/03-jmap.svg)
- [02 · Zweiter Mailknoten](Diagramme/02-cluster.svg)
- [01 · Installation und Registrierung](Diagramme/01-installation.svg)

- [Seiten 01 bis 12 in draw.io](Diagramme/Celestia-Netzwerk.drawio)
- [Stalwart-Aufbau als HTML](Diagramme/stalwart-aufbau.html)

## DNS, Mail und Identitäten

- [CoreDNS-Orchestrator und CLI](../../Extensions/Orchestrators/Networking/CoreDNSOrchestrator/Content/README.md)
- [Zonenabgleich](../../Extensions/Orchestrators/Networking/CoreDNSOrchestrator/Content/SYNC.md)
- [Private Resolver](../../Extensions/Orchestrators/Networking/CoreDNSOrchestrator/Content/Private/README.md)
- [44 Plugin-Entscheidungen](../COREDNS-PLUGINS.md)
- [Interaktiver Plugin-Fragebogen](../COREDNS-AUSWAHL.html)
- [Stalwart-Orchestrator und CLI](../../Extensions/Orchestrators/Networking/StalwartOrchestrator/Content/README.md)
- [Gemeinsame Stalwart-Registry](../../Extensions/Orchestrators/Networking/StalwartOrchestrator/Content/MANAGED-REGISTRY.md)
- [KeyForge](../KEYFORGE.md)
- [CanvasCore mit Ratatui](../FTXUI-RATATUI.md)

## Inventar und Bereitstellung

- [Routing und Gateway](../NETWORK-ROUTING.md)
- [Historischer Inventarvertrag vor dem Revert](https://github.com/Epic-Nova/Auth-API/blob/7e438d8/docs/NETWORK-INVENTORY.md)
- [Auth-API und Server-Login auf GitHub](https://github.com/Epic-Nova/Auth-API/blob/1e66a51c818be7313f857e92f5ffdcc7225bcd70/docs/SERVER-LOGIN-TODO.md)
- [Lokale Integration](../LOCAL_INTEGRATION.md)
- [Staging-Abnahme](../MAIL-DNS-STAGING.md)
- [Zielbild für deklarative Infrastruktur](../DECLARATIVE_INFRASTRUCTURE_COMPOSITION.md)
- [Deployment Kit](../../Tools/DeploymentKit/README.md)
- [Ubuntu-Base und Rollenbetrieb](../../Tools/DeploymentKit/fleet/README.md)
- [Linux-Dienst](../LINUX_SERVICE_MODE.md)
- [ContentForge](../../Extensions/Core/ContentForge/Content/README.md)
- [Signierte Updates](../SYNCFORGE_SIGNED_UPDATES.md)
- [Storage und CDN](../STORAGE_AND_CDN.md)

## Übergabe fortführen

- [Chat Handoff lokal installieren und nutzen](../../Tools/Skills/README.md)

## Notizen und weitere Projekte

- [Nach Zuständigkeit](../Ideen/README.md)
- [Infrastrukturideen](../Ideen/CELESTIA.md)
- [Portal und Dashboard](../Ideen/DASHBOARD-IDEEN.md)
- [Gorgeous Things und Debug Assist](../Ideen/GORGEOUS-THINGS.md)
- [FH, Ash, Studios und Web](../Ideen/PROJEKTE.md)
- [Spätere Sichtung und Social Media](../Ideen/SICHTUNG.md)

## Externe Referenzen

[CoreDNS QuickStart](https://github.com/Epic-Nova/CoreDNS-QuickStart) · [Internal CA Authority](https://github.com/Epic-Nova/Internal-CA-Authority) · [CoreDNS-Plugin-Katalog](https://coredns.io/explugins/)
