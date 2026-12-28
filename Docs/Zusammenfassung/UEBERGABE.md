# Celestia Nova · Übergabe

## Starttext für den nächsten Chat

> Wir arbeiten an Celestia Nova. Lies zuerst die Gesamtübersicht, den aktuellen Stand und Done.md aus dem Abschnitt Einstieg. Vergleiche die Angaben mit dem aktuellen Checkout von CelestiaNova und Auth-API. Berücksichtige bestätigte Entscheidungen und unterscheide Laborergebnisse, Staging und Produktivbetrieb. Aktualisiere die zugehörigen Markdown-Dateien und Diagramme bei Änderungen. Verschiebe nachweislich Erledigtes nach Done.md und lasse ausstehende Abnahmen offen. Das Web-Dashboard ist ein eigenes Projekt. Zeige mir als Erstes, welcher Schritt für die isolierte Staging-Abnahme als Nächstes ansteht und woran wir seinen Erfolg erkennen.

## Arbeitsstand

- **CelestiaNova** auf `feature/mail-dns-keyforge`. `4ebcf23` erweitert KeyForge, CoreDNS, Stalwart und das Setup. `945fadb` enthält den Ubuntu-Rollenbetrieb und die Updateverteilung. `d0d26b2` enthält den wiederverwendbaren Codex-Skill.
- **Auth-API** auf `feature/network-inventory` bei `7e438d8`. Das Inventar ist vorhanden. Dienstberechtigungen und die automatische Übergabe an DNS und Gateway sind offen.
- **Abnahme** im lokalen Labor siehe Done.md. Beim jüngsten Lauf bestanden vier Skill-Tests und 19 Deployment-Kit-Tests. Drei weitere benötigen einen isolierten Broker oder ein eigenes Lesekonto. Der vollständige standortübergreifende Staging-Lauf steht aus.

## Nächster gemeinsamer Test

Den DNS-Primary `mirai.epicnova.net` im isolierten Staging vorbereiten. Echte Testadressen, WireGuard-Peers, Dienstkonten und native Debian-12-Datenbanken prüfen. Eine Testzone über den Primary veröffentlichen und am zweiten Standort dieselbe SOA-Seriennummer nachweisen. Beim Redis-Ausfall muss die letzte gültige Zone weiter antworten. Danach die Rücknahme testen. Für die spätere Mailabnahme müssen beide Knoten dieselbe Testmail samt Anhang lesen können.

## Festgehaltene Entscheidungen

- **DNS** schreibt ausschließlich am Primary. Zonen liegen über die Auth-API in MariaDB. Redis verteilt die Daten und puffert Antworten. Ein manueller Abgleich ergänzt den regelmäßigen 30-Minuten-Lauf.
- **Mail** verwendet im Staging PostgreSQL für die gemeinsame Stalwart-Registry und Maildaten. Die öffentlichen Mailprotokolle und das private Panel haben getrennte Zertifikatswege über KeyForge. Das Panel bleibt im WireGuard-Netz. Öffentliches JMAP ist ein Vorschlag. Die Abnahme mit echten Hardware-Keys ist offen.
- **Deployment** beginnt mit einer leeren Ubuntu-Base. Primary und Host weisen Rollen zu. KeyForge, AMQPS und ContentForge schützen Zugriff und Paketbezug. Die fünfminütige Patchfrist und die konfigurierbaren Feature-Fristen sind im Labor geprüft. Die produktive Ablösung auf Bare Metal steht aus.
- **Netze** im künftigen Dashboard gemeinsam oder gefiltert anzeigen. First Party umfasst Epic Nova, Second Party eigenständig verwaltete Partner, Third Party externe Kundenprojekte. Rechte begrenzen die Sicht. Pfotenpfad und Atelier Linde sind fiktive Beispiele. Es wurde keine der beiden Websites veröffentlicht.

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
- [04 · Dashboard · Was später ins Web gehört](04-Dashboard.md)
- [05 · Tests, Grenzen und nächster Staging-Lauf](05-Staging.md)
- [06 · Weitere Ideen aus dem Chat und den Anhängen](06-Ideensammlung.md)
- [08 · Datenbanken und Hochverfügbarkeit](08-Datenbanken-und-HA.md)
- [09 · Vom Linux-Paket zum registrierten Mailserver](09-Installation-und-Netzwerk.md)
- [10 · KeyForge · CA-Abgleich und Hardware-Schlüssel](10-KeyForge-und-Hardware.md)
- [11 · Öffentliches JMAP für Mailclients](11-JMAP-oeffentlich.md)
- [12 · Staging mit mirai und nativen Datenbanken](12-Setup-und-Staging.md)
- [13 · Paketserver, Rollen und Updatefristen](13-Paketserver-und-Updates.md)
- [14 · Drei Netzbereiche und zwei externe Websites](14-Netzbereiche-und-Webhosting.md)

## Diagramme

- [Alle acht Seiten in draw.io](Diagramme/Celestia-Netzwerk.drawio)
- [01 · Installation und Registrierung](Diagramme/01-installation.svg)
- [02 · Zweiter Mailknoten](Diagramme/02-cluster.svg)
- [03 · JMAP und privates Panel](Diagramme/03-jmap.svg)
- [04 · DNS und Redis](Diagramme/04-dns.svg)
- [05 · Hardware-Schlüssel](Diagramme/05-hardware.svg)
- [06 · Ubuntu-Base, Rollen und Updates](Diagramme/Paketfluss.svg)
- [07 · Zwiebelmodell der drei Netzbereiche](Diagramme/07-netzbereiche.svg)
- [08 · Zwei Kundenwebsites](Diagramme/08-websites.svg)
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
- [FTXUI und Ratatui](../FTXUI-RATATUI.md)

## Inventar und Bereitstellung

- [Routing und Gateway](../NETWORK-ROUTING.md)
- [Auth-API und Inventar](../../../Auth-API/docs/NETWORK-INVENTORY.md)
- [Auth-API und Server-Login](../../../Auth-API/docs/SERVER-LOGIN-TODO.md)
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
