# Portal und Dashboard aus den Notizen

[Zur Übersicht](README.md) · [DNS, Mail, VPN und Bildreferenzen](../DASHBOARD-BACKLOG.md) · [Voraussetzungen im Backend](CELESTIA.md)

Dieser Ausschnitt erfasst die Wünsche aus dem Text-Upload. Die eigentliche Oberfläche gehört in das Portal-Projekt. Die Punkte sind offen.

## Entwicklerportal

| Ansicht | Was soll sichtbar oder bedienbar werden? | Wann ist die Ansicht brauchbar? |
| --- | --- | --- |
| Dienstendpunkte, Z. 6–18 | Getrennte Zeilen für internes Netzwerk und öffentliche Erreichbarkeit, beginnend mit dem CoreDNS-Status. Pro Zeile die jeweilige Adresse mit allen Ports und Protokollen. VPN-Pflicht kennzeichnen. | Rein interne Dienste zeigen berechtigten Nutzern nur die interne Zeile. Öffentliche Antworten enthalten keine internen Adressen. Fehlende Zuordnungen sind erkennbar. |
| Zielauswahl, Z. 6–8, 26–27, 85–88 | Erlaubte Deployments, Umgebungen und Hosts auswählen. Eine aus der Sitzung bestimmte Auswahl von einer automatisch verteilten Anfrage unterscheiden. | Ein Wechsel in einen nicht freigegebenen Kontext scheitert serverseitig. Die UI erklärt den Konflikt ohne Tokeninhalte. |
| Infrastrukturgraph, Z. 20–24, 213–216 | Primary, erreichbare Dienste, Hosts ohne direkten Internetzugang, Verbindungszustand und Aktualität der letzten Rückmeldung anzeigen. Den Updatezustand pro Host verknüpfen. | Ein absichtlich isolierter Host mit aktueller Rückmeldung ist als erreichbar erkennbar. Bei ausbleibender Rückmeldung bleibt der Zeitpunkt des letzten bekannten Zustands sichtbar. |
| Betrieb einer Website, Z. 504 | Dauerbetrieb oder automatischen Ruhezustand konfigurieren. Letzte Prüfung, letzter Start, Bereitschaft und Störungen auf einer privaten Statusseite zusammenführen. | Die Statusseite löst keinen Start aus. Eine geplante Pause und ein Ausfall werden unterschiedlich dargestellt. Ein bewusst gestoppter Dienst bleibt gestoppt. |

## Für Besucher sichtbare Seiten

- [ ] **Öffentlicher Status** zeigt nur freigegebene Dienstnamen, Verfügbarkeit und Hinweise zu Störungen. Die interne Ansicht für den Betrieb darf zusätzliche Ursachen und Zustände zeigen. Die vorhandenen [Dienst-Snapshots](../LINUX_SERVICE_MODE.md) benötigen dafür eine gefilterte, autorisierte Schnittstelle. (Z. 504)
- [ ] **Warteseite** beim Aufwecken einer ruhenden Website einblenden. Bei Bereitschaft die ursprüngliche Seite öffnen. Bei Zeitüberschreitung einen klaren Fehler mit erneuter Versuchsmöglichkeit anzeigen. Keine internen Hostnamen, Ports oder Ausnahmetexte ausgeben. (Z. 504)

## Getrennte Portale

Nutzerkonten, Studio- und Partnerprogramme, Verträge und das Rollenmodell für Support-Chats gehören zu [Web und Unternehmensdiensten](PROJEKTE.md). Die Spielentwicklungs- und Playtest-Konsole gehört zu [Gorgeous Things](GORGEOUS-THINGS.md).
