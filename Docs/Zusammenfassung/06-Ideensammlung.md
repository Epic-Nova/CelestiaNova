# Weitere Ideen aus dem Chat und den Anhängen

[Gesamtüberblick](README.md) · [Sortierte Originalnotizen mit Zeilenverweisen](../Ideen/README.md)

Die Sammlung verbindet den 742-zeiligen Text, die Bildvorlagen und spätere Ergänzungen aus dem Chat.

## Ergänzungen aus dem Gespräch

- [Debug Assist Interface](../Ideen/GORGEOUS-THINGS.md) · Als offene SDK-Idee bei Gorgeous Things eingeordnet. Einzelne Debug-Funktionen sollen sich per Override ersetzen lassen. Ohne Override gilt das Standardverhalten.
- [Ashs Motivation in FH](../Ideen/PROJEKTE.md) · Ash sucht einen sicheren Ort, an dem er so sein kann, wie er wirklich ist.
- [Datenbanken und Hochverfügbarkeit](08-Datenbanken-und-HA.md) · Im Staging-Profil nutzen Mail und DNS getrennte Datenbanken und Rollen im selben PostgreSQL-Cluster. Die APIs behalten MariaDB. Die Abnahme über mehrere Hosts steht noch aus.

## Celestia Nova und Infrastruktur

- **Updates und isolierte Hosts.** Versionierte Containerpakete, RabbitMQ-Benachrichtigungen, Prüfung über ContentForge und signierte Updates über SyncForge prüfen. Der Primary könnte Hosts ohne Internet mit Paketen und Status versorgen. Vor einer SSH-Umstellung einen unabhängigen Wiederherstellungsweg testen.
- **Verfügbarkeit.** Gateway-Last und große Attachments messen. Für Websites einen optionalen Ruhezustand mit einmaligem Aufwecken, Warteseite und Bereitschaftsprüfung entwerfen. Statusabfragen dürfen keinen Start auslösen. DNS und Mail benötigen eigene Verfügbarkeitsregeln.
- **Architektur.** Wiederkehrende Skriptaufgaben gezielt in C++ übernehmen. GraphQL, gemeinsame Aktionen für Discord und Slack, n8n und Hosting außerhalb des Spielebereichs als getrennte Vorhaben prüfen.
- **Vertrauen und Hardware.** [PIV-Rotation und Ersatzgeräte](10-KeyForge-und-Hardware.md) wurden mit simulierten Karten geprüft. Die Abnahme mit echten Geräten steht aus. CA-Grenzen je Deployment, Austausch von Vertrauensankern und Code-Signatur getrennt prüfen. Der [QuickStart-Abgleich](01-DNS.md#abgleich-mit-coredns-quickstart) und der CA-Abgleich zeigen die übernommenen und offenen Funktionen.
- **Heimlabor.** Stirling PDF, Fotocloud, Jellyfin, NAS, Container und ein getrenntes IoT-Netz als optionale Profile sammeln.

[Infrastrukturideen im Detail](../Ideen/CELESTIA.md)

## Terminal und Entwicklungswerkzeuge

**FTXUI bleibt vorerst in CanvasCore.** Der vorhandene C++-Editor nutzt das Zonenschema. Ein separater Ratatui-Client in Rust wird interessant, wenn mehrere Oberflächen denselben stabilen Vertrag teilen oder ein messbarer Engpass auftritt. Der Vergleich beruht auf einer Quellcodeauswertung. Ein Leistungsvergleich mit identischen Daten und Terminalgrößen steht aus.

Für den bisherigen Lauf wurden `frontend-design`, `antialgorithm`, `cpp-pro`, `test-master` und `debugging-wizard` eingerichtet. In der Auth-API kamen die projektspezifischen Laravel- und Pest-Regeln hinzu.

[FTXUI und Ratatui im Vergleich](../FTXUI-RATATUI.md)

## Andere Projekte

| Bereich | Zusammengefasste Themen |
| --- | --- |
| [Gorgeous Things](../Ideen/GORGEOUS-THINGS.md) | Engine-unabhängigeres SDK, Unreal-Adapter, Blueprints, Inventar, Kampf und Eingaben, Tutorials, Story und Sequencer, Editor, Installer, Mods, Playtests und langfristige Spielbarkeit |
| [FH und Mr Dork](../Ideen/PROJEKTE.md) | Dramaturgie und Regie, Interaktionsprototypen, Weltbau, Browserdemo, DLC, Presseunterlagen, Tests und Rechteklärung |
| [Epic Nova, Studios und Web](../Ideen/PROJEKTE.md) | Partnerprogramme, Verträge, Finanzierung, Datenschutz, Astro-Auftritt, Login, gemeinsam genutzte Pakete, Barrierefreiheit, SEO, Support und Marketing |
| [Weitere Portalideen](../Ideen/DASHBOARD-IDEEN.md) | Entwicklerportal, öffentliche Statusseite, Infrastrukturgraph und Warteseite für ruhende Websites |

**Für später zurückgestellt** sind 139 Social-Media-Verweise mit möglichen Wiederholungen. Davon entfallen 96 auf TikTok, 40 auf Instagram und 3 auf YouTube. Die Inhalte wurden nicht ausgewertet. Private Chatverweise und persönliche Notizen bleiben in der Vorlage.

[Fundstellen und offene Zuordnungen](../Ideen/SICHTUNG.md)
