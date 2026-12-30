# Tests, Grenzen und nächster Staging-Lauf

[Sichern, wiederherstellen und Daten gezielt nach Staging übernehmen](../../Extensions/Orchestrators/CoreOrchestrator/Content/InfrastructureBoot/deploy/data-protection/README.md) · [Lokalen Entwicklungsplan erstellen](../CLIENT-MODI.md)

[Gesamtüberblick](README.md) · [Ausführliche Staging-Anleitung](../MAIL-DNS-STAGING.md) · [Downloads und Paketstand](../Zusammenfassung/UEBERSICHT.md#downloads)

[Abgeschlossene Tests und Grenzen](../Done.md) · [Nativer Aufbau](12-Setup-und-Staging.md)

## Was die Staging-Abnahme noch zeigen muss

Die [Arbeitsliste](07-Aktueller-Stand.md) trennt sofort mögliche Prüfungen von Tests auf echten Hosts. Für die spätere [Hochverfügbarkeit](08-Datenbanken-und-HA.md) zählen die gemessene Wiederanlaufzeit und der nachweisbare Datenverlust.

1. **Infrastructure Boot** soll aus einer Datei Testdomain, Rollen, Netzregeln, Credentials, Images, Timer und Startreihenfolge einrichten. Für PostgreSQL den aktuellen [Plugin-Build](../../Extensions/Orchestrators/Networking/CoreDNSOrchestrator/Content/Plugins/README.md) verwenden. Ältere Laborpakete enthalten den früheren DNS-Treiber. Die übrigen Images und Zugangsdaten müssen auf den Zielhosts bereitstehen.
2. **DNS und Mail** über die getrennten Diensttunnel mit demselben PostgreSQL-Cluster verbinden. Der [gemeinsame VM-Test](../../Tools/NetworkLab/README.md) verwendet vier Dienst-Peers auf einem Rechner, darunter zwei SQL-Clients für Mail. Im Staging die tatsächlichen Quelladressen in PostgreSQL prüfen. Kreuzanmeldungen, Schreibversuche der Replica und veraltete Revisionen müssen scheitern.
3. **Zonenwechsel** vom Primary zur Replica verfolgen. Ohne Redis muss PostgreSQL liefern. Bei einem Miss ohne PostgreSQL darf nur `SERVFAIL` zurückkommen.
4. **Mail und VPN** von einem zweiten Gerät testen. Anmeldung am Panel darf nur im VPN funktionieren und muss nach Widerruf scheitern. Öffentliche Mailzustellung, STARTTLS, implizites TLS, MX, PTR, SPF, DKIM und DMARC prüfen.
5. **Versand und Empfang** mit `EmailSubmission/set` und einem freigegebenen Testpostfach prüfen. Eine Testnachricht mit bekanntem Anhang über Knoten 1 zustellen, über Knoten 2 per JMAP lesen und den Anhang vergleichen. Dann aus einem isoliert wiederhergestellten Backup erneut abrufen.
6. **Ausfallsicherheit** auf mehreren Hosts testen. Knoten ersetzen, Datenbank und Koordinator wiederherstellen, Zertifikate wechseln und die Rücknahme dokumentieren. Auch echte mDNS-Geräte sowie externe DNSSEC-Auflösung stehen noch aus.
7. **Zwei Kundenwebsites auf demselben Host prüfen.** Die [Abnahmetabelle](14-Netzbereiche-und-Webhosting.md#4-checkliste-für-die-freigabe) mit ersetzten Domainnamen abarbeiten. Die erfolgreiche Buchung bei A, der verweigerte DB-Zugriff bei B und die Sperrung einer einzelnen Website bei laufender zweiter Website benötigen eigene Nachweise.

Eine mögliche [öffentliche JMAP-Freigabe](11-JMAP-oeffentlich.md#bedingungen-für-die-freigabe) braucht eine zusätzliche Abnahme. Für [PIV](10-KeyForge-und-Hardware.md) stehen der Test mit echten Geräten sowie die Prüfung des Widerrufs am Zielsystem aus. Eine produktive Freigabe und ein durchgängiger Live-Test stehen aus.
