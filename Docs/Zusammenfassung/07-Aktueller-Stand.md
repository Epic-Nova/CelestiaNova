# Nächste Schritte

[Web und Client einrichten](../CONTROL-CENTER.md) · [Neue Website](../CONTROL-CENTER.md#eine-website-veröffentlichen) · [Arbeitsliste](../DASHBOARD-BACKLOG.md)

🟢 **Im Labor getestet** · Web und Client steuern freigegebene Netzressourcen. Statische Websites lassen sich mit DNS-Prüfung, optionalem Nova-Rechtshinweis und Kontolink veröffentlichen und zurückrollen.

🟡 **Einschätzung** · Bereit für isoliertes Staging. Echte Nova ID, produktive 2FA, öffentliche Domains und TLS stehen aus. PHP- und Laravel-Builds sind offen.

[Übersicht](README.md) · [Done und Nachweise](../Done.md) · [Staging-Anleitung](../MAIL-DNS-STAGING.md)

## Was jetzt belastbar ist

[Plan und Mesh als Karte oder Liste](../CLIENT-MODI.md#karte-und-liste) · [Abdeckung der Erweiterungen](../../Extensions/Core/CanvasCore/Tests/ExtensionExplorer.md) · [Testgrenzen](../Done.md#interaktive-dienstkarte)

Im Terminal ist der Weg von der Karte in den Diensteditor und zu freigegebenen Netzwerkaktionen geprüft. Die Rollen und Beobachtungen des Primary bestimmen die sichtbaren Ressourcen. Ein leerer Eintrag in einer Netzebene kann eine fehlende Freigabe bedeuten.

[Client-Modi und Plan](../CLIENT-MODI.md) · [Regionen und ValveCore](../REGIONALES-ROUTING.md) · [Vorlagen für echte Domainnamen](../../Extensions/Orchestrators/Networking/CoreDNSOrchestrator/Content/Presets/README.md) · [Backups und Staging](../../Extensions/Orchestrators/CoreOrchestrator/Content/InfrastructureBoot/deploy/data-protection/README.md)

[Menüwahl und Fernsteuerung](../Abbildungen/client-steuerung.png) · [Backups und Datenkopien](../Abbildungen/datensicherung.png) · [Gemeinsame Rate-Limits](../../Source/Rust/ValveCluster/README.md)

Die Gerätefreigabe lief mit dem gebauten Portal, Traefik und Chromium gegen eine simulierte Auth-API. Der separate Terminaltest verwendete ein simuliertes Gateway und die echte Registry. Für den Einsatz eines Mandanten muss der Betreiber die signierte Partnerliste, die privaten Identitäten und die erlaubten Ziele einrichten. Gemeinsame Limits sind je öffentlichem Eingang zu aktivieren. Vor Freigabe zusätzlich die Antwortzeit zum Redis-Writer unter WAN-Last messen.

Die reguläre CLI, der Menüeditor und die Rollenprüfung sind separat geprüft. Den echten Login mit Browser, Auth-API, HTTPS und Betriebssystem-Schlüsselbund im selben Lauf nachholen. Die Staging-Migrationen nur in der Zieldatenbank ausführen. Den ersten Test ohne Nutzerfelder durchführen. Für einen belastbaren Wiederherstellungsnachweis die Sicherungen von getrennten physischen Medien und am zweiten Standort lesen.

Der [Start mit leeren Datenbanken](../DATENBANKSTART.md) ist für die einzelnen Dienste geprüft. Für Staging die tatsächlichen Schlüssel, Dienstkonten, Shards, DNS-Zonen und freigegebenen Routen einsetzen. Der gemeinsame Durchlauf an zwei Standorten samt Restore bleibt offen.

[Gateway-Token](../NETWORK-ROUTING.md#token-und-gateway-pools) sind zusammen mit dem Laravel-Kernel und Redis geprüft. Der [Versionswechsel](15-Serververwaltung.md) lief vom Fleet-Ereignis über die Registry bis zur Antwort einer neuen Replika. Eine weitere Prüfung bestätigte die Übergabe der Server Registry mit PostgreSQL und MeshCore. Die Gateways wählen ihren Richtlinienkoordinator nach CPU und RAM. Im [gemeinsamen Speichermodus](../../Extensions/Services/Infrastructure/NovaGatewayService/Content/Workload/README.md) konnte das zweite Gateway nach dem Ausfall des ersten die nächste Workload-Revision schreiben. Der Wechsel vom lokalen Dateispeicher braucht eine Schreibpause. [Architektur](../Abbildungen/gateway-routing.png) Die Live-Umstellung steht aus.

[PostgreSQL für DNS und Mail](../../Extensions/Orchestrators/Networking/CoreDNSOrchestrator/Content/POSTGRES.md) und die [KeyForge-Freigabe](../KEYFORGE-DOWNLOADS.md) sind im Labor getestet. Der [gemeinsame Lauf von PostgreSQL und WireGuard](../../Tools/NetworkLab/README.md) war in einer VM erfolgreich. Es fehlen zwei echte Standorte mit laufenden Mailservern und der Nachweis der Wiederherstellung. Parallel fehlen für Benutzerdownloads noch Login-UI, Aussteller und Auth-API-Anbindung. Die [Testgrenzen](../Done.md) bleiben Teil der Freigabe.

## Zwei externe Websites vorbereiten

1. In der [Projektvorlage](14-Netzbereiche-und-Webhosting.md#2-zwei-austauschbare-beispiele) die Beispielnamen, Domains und Datenbankanforderungen ersetzen. Domaininhaber und Zielumgebung je Projekt bestätigen.
2. Die [zwei getrennten HTTPS-Routen](Diagramme/08-websites.svg), Netze und Dienstkonten in Staging bereitstellen. Optionalen Kunden-SQL-Zugang nur für die Anwendung einrichten, die ihn benötigt.
3. Vor dem DNS-Wechsel Zertifikate, Inhaltszuordnung, gesperrte Querzugriffe und die unabhängige Rücknahme prüfen. Beide Websites sind derzeit Planungsbeispiele.

## Jetzt mit der Ubuntu-Base

[Installationsanleitung](../../Tools/DeploymentKit/fleet/README.md) · [Anmeldung und Updatefluss](Diagramme/Paketfluss.svg) · [Testbericht](../Done.md)

Ubuntu-Image, Laravel-, CoreDNS- und Stalwart-Rollen liegen als unsignierte Laborpakete vor. Zur Freigabe die vorgesehenen Signaturen und standortspezifischen Identitäten bereitstellen. Den [gesicherten Update-Kanal](../../Tools/DeploymentKit/fleet/UPDATE-KANAL.md) an zwei Standorten abnehmen. Dabei die Zertifikate im Betrieb wechseln, die Firewall von außen prüfen und die Übernahme auf dem nativen Host testen.

## Jetzt mit dem Linux-Paket

1. [Setup](12-Setup-und-Staging.md) zuerst in `auto` für `mirai` und `first` ausgeben. Bei Bedarf mit `minimal`, `normal` oder `advanced` anpassen. Reale Adressen, Peer-Schlüssel und Datenbankendpunkte prüfen.
2. [KeyForge](../KEYFORGE.md) auf einer isolierten Maschine initialisieren und geschützte Zugangspakete erzeugen. Native Datenbankknoten und Redis auf privaten Adressen bereitstellen. SQL einmal auf dem jeweiligen Writer ausführen und Login über das Standort-VPN prüfen.
3. [DNS](01-DNS.md) mit der Testzone auf dem Primary starten. Über WireGuard an PostgreSQL anbinden. Refresh, Cache und Ausfall am zweiten Standort prüfen.
4. [Mail](09-Installation-und-Netzwerk.md) mit `STALWART_REGISTRY=native` einrichten. Eine gemeinsame Registry einmalig initialisieren. CLI und Terminaleditor mit beschränktem Dienstkonto verwenden. Zweiten Knoten vor MX-Freigabe prüfen.
5. [Inventar und Gateway](03-Netzwerk.md) mit dem mTLS-Export der Server Registry testen. Panel-Namen intern und extern abfragen. Die private IP darf nur im VPN erscheinen.
6. [PIV](10-KeyForge-und-Hardware.md) mit zwei echten Testgeräten und eigener Test-CA abnehmen. Zugriff auf Altbestände vor jeder Rotation nachweisen.

## Als Nächstes in Staging

1. **Zustellung und Wiederherstellung nachweisen.** Eine Testmail mit Anhang über Knoten 1 zustellen, über Knoten 2 vollständig abrufen und nach einer Wiederherstellung aus einem Backup erneut vergleichen. Der bisherige JMAP-Test verwendet einen lokal gespeicherten Entwurf und einen Datenbankneustart.
2. **Privaten Zugriff nachweisen.** Mit einem zweiten Gerät das Panel im VPN öffnen und [JMAP](02-Mail-und-Vertrauen.md#jmap-für-mailclients) mit einem normalen Postfach testen. Ohne Tunnel und nach Widerruf muss der Zugriff scheitern. Parallel von außen die gewünschten Mailprotokolle und ihre Zertifikate prüfen. In der isolierten Linux-VM erreichten zwei Geräte denselben HTTPS-Proxy mit einer Testseite. Das Entfernen eines aktiven Peers ließ den zweiten Zugang intakt.
3. **Ausfallziele vereinbaren.** Für Mail und API getrennt festlegen, wie lange ein Ausfall dauern darf und wie viel Datenverlust tolerierbar ist. Danach die [HA-Variante](08-Datenbanken-und-HA.md) im getrennten Testnetz prüfen.

## Noch zu entwickeln

[Gesamtplan für Serververwaltung und Updates](15-Serververwaltung.md)

- [Server Registry](../../Extensions/Orchestrators/CoreOrchestrator/Content/InfrastructureBoot/deploy/celestia/SERVER-REGISTRY.md) mit zwei Standorten und erzwungenem Primary-Wechsel abnehmen. Die letzte Revision sichern und den alten Writer sperren. Die verteilte Inventarsuche und das Operator-Dashboard bleiben offen.
- [Fleet-Bestand](../../Extensions/Services/Infrastructure/NovaFleetRegistryService/README.md) in Staging trennen und die privaten Endpunkte konfigurieren. Die [Gateway-Gruppe](../../Extensions/Services/Infrastructure/NovaLoadBalancerService/README.md) mit echten Auth-Replikas, Rollen und WAN-Latenzen prüfen.

- [Paketserver und Serverrollen](13-Paketserver-und-Updates.md) mit dem getrennten Fleet-Dienst und KeyForge-Identitäten verbinden. Echte YubiKey-Freigabe, CDN- und GitHub-Berechtigungen, Wahlwechsel über VPN, native systemd-Ablösung, Traffic-Hooks und Bereinigung ausgedienter Versionen abnehmen.

- Nativen Verbund mit Failover, WAL-Sicherung, Restore und Umschaltung mehrerer DB-Knoten automatisieren. Den PostgreSQL-Export für die Routingkonfiguration in Staging abnehmen. Authentisierte Übernahme von freigegebenen Setupwerten aus einem Live-Deployment ergänzen.
- Mail-Aliase, Kontosperren und delegierte Rechte für die Verwaltung prüfen.
- [Öffentliches JMAP](11-JMAP-oeffentlich.md) mit eigenem Eingang, Anmeldung, Methodenprüfung und konsistenten öffentlichen Adressen abnehmen.
- [KeyForge](10-KeyForge-und-Hardware.md) um Attestierung, kontrollierte Migration und Verteilung der Sperrlisten ergänzen. Über die Verwahrung alter Entschlüsselungsschlüssel entscheiden.
- [QuickStart](01-DNS.md#abgleich-mit-coredns-quickstart) um zusätzliche Masterfile-Syntax und DNSSEC-Lebenszyklus erweitern.
- [Infrastructure Boot](../MAIL-DNS-STAGING.md) für den vollständigen Aufbau aus einer Datei mit mehreren Hosts und Rücknahme.
- [VPN-Profile und Zertifikate](04-Dashboard.md#keyforge-katalog-und-vpn-downloads) mit dem Auth-Seeder, frischer rollenbezogener 2FA und Einmaldownload verbinden.
- [Web und Client](../CONTROL-CENTER.md) mit denselben persönlichen Konten in Staging abnehmen. Besonders prüfen, dass ein entzogener Zugriff einen vorbereiteten Auftrag sperrt und die andere Kundenseite von einer Rücknahme unberührt bleibt.
- [Weitere Projektideen](06-Ideensammlung.md) mit dem Debug Assist Interface und Ashs Motivation in FH.
