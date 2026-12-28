# Celestia Nova · Gespräch und Projektstand

**Ziel** ist ein reproduzierbares Deployment von CoreDNS und Stalwart aus einer Infrastructure-Boot-Datei. Celestia Nova übernimmt den Betrieb und bietet eine CLI sowie einen schemabasierten Terminaleditor. Das geplante [Developer-Dashboard](04-Dashboard.md#vom-schema-zum-command) nutzt Schemas und dieselben freigegebenen Celestia-Aktionen. Der Staging-Primary heißt `mirai.epicnova.net`. Der vollständige Staging-Lauf steht aus.

**Direkter Einstieg** · [Alle Links und Downloads](UEBERSICHT.md) · [Gesamtplan für Serververwaltung und Updates](15-Serververwaltung.md) · [Done](../Done.md) · [Setup und Debian 12](12-Setup-und-Staging.md) · [Was wir jetzt tun können](07-Aktueller-Stand.md) · [Von der Installation bis zur Netzwerkfreigabe](09-Installation-und-Netzwerk.md) · [Netzbereiche und zwei Websites](14-Netzbereiche-und-Webhosting.md) · [Zwölf editierbare Diagramme](Diagramme/Celestia-Netzwerk.drawio)

| Thema | Wichtigste Entscheidung | Noch offen |
| --- | --- | --- |
| [Netzbereiche und Webhosting](14-Netzbereiche-und-Webhosting.md) · [Zwiebelmodell](Diagramme/07-netzbereiche.svg) · [Zwei Websites](Diagramme/08-websites.svg) | Epic Nova betreibt DNS und Gateway. Partner und externe Projekte erhalten getrennte Rechte. Pfotenpfad nutzt im Beispiel eine Datenbank, Atelier Linde bleibt statisch. | Echte Domains, Projektzuordnung, Netztrennung und Abnahme |
| [Paketserver und Updates](13-Paketserver-und-Updates.md) · [Ablaufdiagramm](Diagramme/Paketfluss.svg) | Ubuntu-Base, Host-Anmeldung, ContentForge, KeyForge-Zugriff, AMQPS, Batch-CLI und Updatefristen im Labor geprüft. | Produktividentitäten, systemd-Wechsel, Routing-Hooks und Dashboard |
| [Vier Stufen im Setup](12-Setup-und-Staging.md) | `auto`, `minimal`, `normal` und `advanced` bestimmen die Zahl der Fragen. Gemeinsame Angaben stammen bei Bedarf aus einem geprüften Kontext. | Authentisierte Live-Abfrage und Staging über mehrere Standorte |
| [CoreDNS und 44 Plugins](01-DNS.md) | Der Primary speichert Zonendefinitionen über die Auth-API in MariaDB. Anfragen nutzen zuerst Redis, bei fehlendem Treffer die letzte gültige lokale Zone. | Dienstzugang zur Auth-API und Abnahme mit einer echten Testdomain |
| [Mail, JMAP, VPN und Zertifikate](02-Mail-und-Vertrauen.md) | Das aktuelle Profil trennt öffentliche Mailports von JMAP und dem Stalwart-Panel im VPN. Im Staging-Profil liegen die Nachrichten in PostgreSQL. | Betrieb über mehrere Docker-Hosts und Abnahme von einem zweiten Gerät |
| [Installation und Netzwerk](09-Installation-und-Netzwerk.md) | StalwartOrchestrator fragt KeyForge, WireGuard und PostgreSQL ab. Die Staging-Gruppe nutzt native Datenbanken. | Server Registry und DNS anbinden. Native Datenbanken über das Standortnetz abnehmen. |
| [KeyForge und Hardware](10-KeyForge-und-Hardware.md) | Server- und PIV-PKI in C++. Für Hauptgerät und Reserve sind getrennte Schlüssel am gleichen Konto empfohlen. | Geräteablauf mit echten Token abnehmen. Über Wiederherstellung von Entschlüsselungsschlüsseln entscheiden. |
| [Öffentliches JMAP](11-JMAP-oeffentlich.md) | Vorschlag für `jmap.epicnova.net` als gemeinsamen Clientzugang. Die Verwaltung bleibt im VPN. | Methoden- und Kontoprüfung, Sitzungsadressen, Anmeldung und externe Abnahme. Kein öffentlicher Listener aktiviert. |
| [Datenbanken und HA](08-Datenbanken-und-HA.md) | Empfohlen sind PostgreSQL für Stalwart und MariaDB für APIs und Zonendefinitionen. | Ausfallziele festlegen und den Wechsel des schreibenden Datenbankknotens testen |
| [Gateway und Inventar](03-Netzwerk.md) | Der Auth-Inventarversuch wurde zurückgenommen. Geplant ist die Server Registry in Celestia Nova. | Primary-Abgleich, MeshCore-Verteilung, Lastverteilung für Lesezugriffe und Kill Instance |
| [Dashboard](04-Dashboard.md) | Alle drei Netzbereiche gemeinsam und einzeln nach Leserechten anzeigen. Die Weboberfläche folgt später. | Zonen, Mail, VPN, Zertifikate, Netzwerk und Berechtigungen |
| [Tests und Staging](05-Staging.md) | Lokale Tests und herunterladbares Paket liegen vor. | Gesamtablauf über Infrastructure Boot und Rücknahme testen |
| [Weitere Notizen](06-Ideensammlung.md) | Enthält jetzt das Debug Assist Interface und Ashs Suche nach einem sicheren Ort in FH. | Priorisierung und spätere Sichtung der Social-Media-Verweise |

## Arbeitsstand

Die Commits `4ebcf23` und `945fadb` enthalten die Erweiterungen und den Rollenbetrieb auf `feature/mail-dns-keyforge`. Der [gesicherte Update-Kanal](../../Tools/DeploymentKit/fleet/UPDATE-KANAL.md) ist in [`4d68a57`](https://github.com/Epic-Nova/CelestiaNova/commit/4d68a57cc3b9babef913c93a263f02e79ed3f11a) enthalten. Zur Auth-API gehört der Gegencommit `1e66a51` auf `feature/network-inventory`. Der [Übergabeindex](UEBERGABE.md) enthält den Starttext für einen neuen Chat. Den aktuellen Stand jedes Checkouts mit `git status -sb` und `git log -1 --oneline` prüfen. Die [lokale Abnahme](../Done.md) und die [offenen Arbeiten](07-Aktueller-Stand.md) werden getrennt geführt.

Nächster gemeinsamer Meilenstein ist ein isoliertes Deployment mit DNS-Primary, Standort-Replica, zwei Mailprofilen und nativen Datenbanken. Die Rücknahme gehört zur Abnahme.

[Linux-Paket mit DNS-Images und Patches](../../Artifacts/Releases/staging-native/CelestiaNova-Staging-Linux-x86_64.zip) · [Prüfsumme](../../Artifacts/Releases/staging-native/CelestiaNova-Staging-Linux-x86_64.zip.sha256)

[Ubuntu-Base und drei Rollen als lokales Laborpaket 1.0.1](../../Artifacts/Releases/secure-updates/CelestiaNova-Updates-1.0.1.zip) · [SHA-256](../../Artifacts/Releases/secure-updates/CelestiaNova-Updates-1.0.1.zip.sha256) · [Betriebsanleitung](../../Tools/DeploymentKit/fleet/README.md) · [Ablaufdiagramm](Diagramme/Paketfluss.svg)
