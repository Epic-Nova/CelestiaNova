# Developer-Dashboard · Celestia über Schemas und Commands steuern

[Gesamtüberblick](README.md) · [Ausführliche Aufgabenliste](../DASHBOARD-BACKLOG.md) · [Weitere Portalideen](../Ideen/DASHBOARD-IDEEN.md)

Der Celestia-Terminaleditor und das private Stalwart-Panel existieren bereits. Die folgenden Aufgaben gehören zum künftigen Web-Dashboard. Die Reihenfolge ist ein Vorschlag für die Umsetzung.

[Steuerung](#vom-schema-zum-command) · [DNS-Beispiel](#beispiel-für-eine-änderung-am-mx-eintrag) · [Funktionsumfang](#welche-funktionen-diesen-weg-nutzen-sollen)

Die [Paketverwaltung und Serverrollen](../DASHBOARD-BACKLOG.md#pakete-und-serverrollen) umfassen Zuweisungen, Downloadquellen, geordnete Auftragslisten und die Prüfung laufender Versionswechsel. Das [Ablaufdiagramm](Diagramme/Paketfluss.svg) trennt die Aufgaben von Client, Primary, Host und Base.

## Vom Schema zum Command

**Ziel für das Developer-Dashboard.** Jede Celestia-Extension soll beschreiben können, welche Daten sie braucht und welche Aktionen sie anbietet. Das Dashboard baut daraus Formulare, Tabellen und Schaltflächen. Für dieselbe Aktion sollen Web, CLI und CanvasCore mit FTXUI dieselben fachlichen Regeln und Ergebnisse verwenden. Die gemeinsame Webschnittstelle für Commands und das Dashboard sind noch offen.

[Diagramm als PNG](Diagramme/12-developer-dashboard.png) · [SVG](Diagramme/12-developer-dashboard.svg) · [Aktionskatalog von CoreDNS](../../Extensions/Orchestrators/Networking/CoreDNSOrchestrator/Content/Actions/coredns-zone-management.json) · [Zonenschema](../../Extensions/Orchestrators/Networking/CoreDNSOrchestrator/Content/Schemas/coredns-zone-management.schema.json)

![Das Developer-Dashboard erstellt ein Formular aus dem Schema. Celestia prüft den Auftrag und meldet das Ergebnis zurück.](Diagramme/12-developer-dashboard.png)

### Zuständigkeiten

1. **Extension.** Das Eingabeschema legt Felder, Pflichtangaben, Datentypen und Grenzen fest. Der versionierte Aktionskatalog ordnet erlaubte Aktionen den Celestia-Commands zu. Beim DNS-Editor existieren bereits die Definition `coredns-zone-management`, ihr `inputSchema` und die Zuordnungen unter `execution`. Die Felder für die Webdarstellung und die Freigabe je Rolle sind noch festzulegen.
2. **Developer-Dashboard.** Die angemeldete Person sieht die unterstützten Aktionen für ihre Organisation, ihren Netzbereich und ihr Ziel. Ein Auftrag enthält Aktions-ID, Aktion, Vertragsversion, Ziel-ID, Eingaben und bei Änderungen den erwarteten Stand. Die Oberfläche zeigt eine Vorschau und holt bei Bedarf die Bestätigung ein. Der Browser erhält weder Schlüsselmaterial noch Zugriff auf eine Shell.
3. **Serverseitige Prüfung.** Der geschützte Zugang prüft Identität und Rechte für die jeweilige Organisation. Celestia prüft erneut das Ziel, den aktuellen Stand, das installierte Schema und die erlaubte Aktion. Nur die serverseitige Zuordnung wählt den Command. Unbekannte Versionen, fremde Ziele und freie Befehle werden abgewiesen. Die Auth-API kann die Berechtigungen prüfen. Die geplante [Server Registry](15-Serververwaltung.md) bleibt bei Celestia.
4. **Ausführung.** Lesezugriffe auf das Inventar sollen aktuelle Lesekopien nutzen können. Der Celestia-Primary autorisiert Änderungen und beauftragt bei Bedarf den zuständigen Host-Daemon. Zonenänderungen gehen immer an den DNS-Primary. Diese beiden Rollen können auf unterschiedlichen Maschinen laufen. Die Browseranwendung spricht weder direkt mit MeshCore noch mit der Update-Queue.
5. **Rückmeldung.** Das Dashboard zeigt Auftrags-ID, Ziel, Status und Ergebnis je Schritt. Ein wiederholter Klick mit derselben Auftrags-ID darf dieselbe Änderung nur einmal auslösen. Bei Ablehnung oder Versionskonflikt zeigt die Oberfläche den Grund und bietet eine neue Vorschau an. Im Protokoll stehen Akteur, Ziel, Aktion, Zeitpunkt und Ergebnis ohne Geheimnisse.

### Beispiel für eine Änderung am MX-Eintrag

Eine Betreiberin ändert die TTL von 300 auf 600 Sekunden. Das Dashboard zeigt die Änderung für die ausgewählte Domain. Die freigegebene Aktion bestimmt, wie der DNS-Primary den vollständigen Zonenplan prüft und speichert. Die Zuordnung zu den Befehlen bleibt in Celestia.

```mermaid
---
config:
  theme: base
  themeVariables:
    darkMode: true
    background: '#081320'
    primaryColor: '#142539'
    primaryTextColor: '#F1F7FF'
    primaryBorderColor: '#75B1FA'
    lineColor: '#66E0C1'
    edgeLabelBackground: '#102D46'
    clusterBkg: '#0F2E2D'
    clusterBorder: '#43BDA1'
  themeCSS: '& { background-color: #081320; }'
---
flowchart TD
    Form["Developer-Dashboard · TTL von 300 auf 600 Sekunden"] --> Gate{"Aktion, Schema, Ziel und Rechte gültig?"}
    Gate -->|Nein| Deny["Ablehnen und Grund anzeigen"]
    Gate -->|Ja| Plan["CoreDNS · validieren und Änderung anzeigen"]
    Plan -->|Bestätigt| Target{"DNS-Primary · Auth-Bindung aktiv?"}
    Target -->|Nein| Local["apply · lokale Revision prüfen"]
    Target -->|Ja| Auth["publish · Auth-Generation prüfen"]
    Local --> Compare{"Erwarteter Stand aktuell?"}
    Auth --> Compare
    Compare -->|Nein| Reload["Aktuellen Stand laden und Unterschiede zeigen"]
    Reload -.-> Form
    Compare -->|Ja| Save["Speichern und aktive Zone prüfen"]
    Save --> Result["Dashboard · Speicherung, lokale Aktivierung und Verteilung"]
```

| Betriebsart | Bestehender Celestia-Command | Was bei einem Konflikt zu tun ist |
| --- | --- | --- |
| Lokaler Zonenbestand | `--coredns-apply` mit `--coredns-expect` und der lokalen Revision | Aktuellen lokalen Plan neu laden und die Änderung erneut prüfen. |
| Zone mit Auth-Bindung | `--coredns-publish` mit `--coredns-expect` und der Auth-Generation | Die neue Generation laden und die Vorschau erneut bestätigen. Alle Schreibzugriffe laufen über denselben DNS-Primary mit seiner lokalen Schreibsperre. |

Ist die Zone gespeichert, aber die Redis-Verteilung fehlgeschlagen, zeigt das Dashboard diesen Teilerfolg. Nach Abgleich des Stands kann der Betreiber die [Verteilung wiederholen](../../Extensions/Orchestrators/Networking/CoreDNSOrchestrator/Content/SYNC.md). Er muss die Zone dafür nicht erneut schreiben.

### Welche Funktionen diesen Weg nutzen sollen

| Bereich | Geplante Aktionen und Grenzen |
| --- | --- |
| DNS und verbundene Domains | Zonen, SOA, NS, TTL und Records bearbeiten, Replikate abgleichen und Veröffentlichungen prüfen. Der vorhandene DNS-Katalog dient als erstes Beispiel. |
| Stalwart, WireGuard und KeyForge | Profile, Domains und Postfächer verwalten, Peers freigeben, Zertifikate anfordern und öffentliche Bestandteile herunterladen. Das private Stalwart-Panel bleibt für erweiterte Funktionen zuständig. Hardwareaktionen erfordern einen autorisierten lokalen Client. |
| Server und Netzbereiche | First, Second und Third Party nach Leserecht anzeigen. Hosts, Adressen und Routen versioniert ändern. Offline-Status und den gesondert bestätigten Auftrag „Kill Instance“ unterscheiden. |
| Pakete, Rollen und Betrieb | Setup-Tiefe auswählen, Rollen zuweisen, Updates freigeben, Aufträge verketten und den Status pro Host verfolgen. [Update-Broadcast](Diagramme/11-update-server-a.png), lokale Filterung und Freigabe durch den Primary bleiben getrennte Schritte. |

**Erste Abnahme im Webprojekt.** Dieselbe DNS-Eingabe muss für dieselbe Revision im Dashboard und im Terminal denselben Änderungsplan ergeben. Einen fremden Mandanten, eine unbekannte Command-ID und eine veraltete Revision jeweils ablehnen. Zwei Bestätigungen desselben Auftrags dürfen nur eine neue Revision erzeugen. Einen Redis-Ausfall nach erfolgreichem Speichern als Teilerfolg anzeigen.

## Netzbereiche und Kundenprojekte

- [ ] In der [gemeinsamen Netzwerkübersicht](../DASHBOARD-BACKLOG.md#netzbereiche-und-kundenwebsites) **First Party, Second Party und Third Party** gemäß [Zwiebelmodell](Diagramme/07-netzbereiche.svg) gleichzeitig anzeigen. Die Ansicht „Alle Netzbereiche“ auf die Leserechte des Kontos begrenzen und nach Bereich filtern können.
- [ ] Für jeden Dienst die verantwortliche Organisation, das Projekt, den Status, die erlaubten Ziele und die tatsächlich wirksamen Regeln darstellen. Verbindungen zwischen den Bereichen sichtbar machen.
- [ ] Beim Anlegen einer [Kundenwebsite](14-Netzbereiche-und-Webhosting.md) Domain, Zertifikat, Routenziel und optionalen SQL-Zugang zusammen prüfen. Betreiber sehen nur ihre eigenen Ressourcen. Der Zugriff auf Geheimnisse bleibt den zuständigen Diensten vorbehalten.

## 1. Domainverwaltung und DNS

- [ ] `mirai.epicnova.net` als Primary zeigen. Weitere Nameserver mit eigenem Standort, eigener Listener-IP und eigenen Leserechten hinzufügen. Vor NS-Freigabe die Erreichbarkeit über TCP und UDP, die aktive SOA und den Abgleich über das Standort-VPN prüfen.
- [ ] Die vier Konfigurationstiefen und eine Vorschau der übernommenen Einstellungen anzeigen. Kein Export von Zugangsdaten zwischen Deployments.

- [ ] Organisationsrechte und Eigentum an verbundenen Domains beim Lesen, Ändern und Entfernen prüfen.
- [ ] Zonen, SOA, Nameserver, TTL und Records aus dem vorhandenen Schema bearbeiten. Änderungen vor dem Speichern zeigen und Löschungen bestätigen.
- [ ] Jeden Schreibauftrag an den Primary senden. Bei Versionskonflikten den aktuellen Stand laden und Unterschiede zeigen.
- [ ] Auth-Generation, lokale Revision, Redis-Veröffentlichung und Stand je Replica getrennt anzeigen. „Jetzt synchronisieren“ und „Veröffentlichung wiederholen“ als eigene Aktionen anbieten.
- [ ] Treffer des Redis-Antwortcaches, fehlende Einträge und Redis-Störungen getrennt zählen. Je Knoten die aktive lokale Revision und ihr Alter anzeigen, auch wenn MariaDB oder die Verteilung unerreichbar sind.
- [ ] Cache, RRL, private Resolver, Standorte und mDNS verwalten. Die 44 Plugin-Entscheidungen von der tatsächlich laufenden Konfiguration unterscheiden.

## 2. Mail, VPN und Zertifikate

- [ ] JMAP-Zugänge pro Profil mit Sitzungsadresse, VPN-Pflicht und TLS-Status ausweisen. Den [vorgeschlagenen öffentlichen Eingang](11-JMAP-oeffentlich.md) nur nach Freigabe und unabhängiger Prüfung als erreichbar anzeigen. Verwaltung bleibt privat.
- [ ] [Mailverwaltung](09-Installation-und-Netzwerk.md#4-was-in-cli-ftxui-und-portal-gehört) für Domains, Postfächer, Aliase und Quoten auf dieselben autorisierten Celestia-Aktionen wie CLI und FTXUI stützen. Erweiterte Konfiguration im privaten Stalwart-Panel verlinken.
- [ ] [Hardware-Geräte](10-KeyForge-und-Hardware.md) mit Konto, Zweck, Haupt- oder Ersatzrolle, Fingerabdruck, Gültigkeit und Rotationsstatus anzeigen. Geräteaktionen nur an einen autorisierten lokalen Client delegieren. Keine PINs oder privaten Schlüssel über das Portal übertragen.
- [ ] Pro [Mailprofil](02-Mail-und-Vertrauen.md) die öffentliche Mailadresse, das private Panelziel und die jeweilige Zertifikatskette getrennt anzeigen. Die gemeinsame Datenbank als Abhängigkeit beider Knoten darstellen. Den letzten erfolgreichen Wiederherstellungstest gesondert ausweisen.

- [ ] Mailprofile anlegen, den nächsten freien Hostnamen anzeigen und Clusterzugehörigkeit, Listener und Zustand prüfen. Den Zugang zum Stalwart-Panel nach erfolgreicher VPN- und TLS-Prüfung anbieten.
- [ ] WireGuard-Geräte registrieren, erlaubte Netze wählen, letzten Handshake anzeigen und Peers widerrufen. Private Schlüssel möglichst auf dem Endgerät erzeugen. Profile und QR-Codes schützen.
- [ ] Zertifikate nach Aussteller, Namen, Gültigkeit und Fingerabdruck durchsuchen. Öffentlichen Schlüssel, Zertifikatskette und CA-Zertifikat getrennt anbieten.
- [ ] Vertrauensanker und Zertifikate auf ausgewählten Servern installieren. Zielvorschau, erneute Anmeldung, Ergebnis, Rücknahme, Erneuerung und Widerruf vorsehen.

## 3. Netzwerk, Betrieb und Kontosicherheit

- [ ] In der geplanten Server Registry von Celestia das Inventar mit Revisionen bearbeiten. Umgebung, Deployment und Host auswählen. Private Command-Ziele mit Ablauf und Widerruf freigeben.
- [ ] Interne und öffentliche Endpunkte einschließlich Ports, Protokollen und VPN-Pflicht getrennt anzeigen. Im Infrastrukturgraphen Erreichbarkeit, letzte Rückmeldung und Updates sichtbar machen.
- [ ] Für Websites Dauerbetrieb, Ruhezustand, Aufwecken und Störungen darstellen. Öffentliche Statusseiten dürfen keine privaten Adressen zeigen.
- [ ] Neue Anmeldungen melden, Geräte und Sitzungen verwalten sowie MFA und Kontowiederherstellung anbieten.
- [ ] Änderungen mit Akteur, Zeitpunkt, Ziel und Revision protokollieren. Redis-Zugangsdaten, privilegierte Auth-Sitzungen und private Server- oder CA-Schlüssel bleiben außerhalb des Browsers.

Die Bildvorlagen liefern Gestaltungsideen für gruppierte Einstellungen, sichtbare Auslastung, verständliche Warnungen und das Zurücksetzen einzelner Gruppen. Persönliche Daten aus den Vorlagen gehören nicht in die Oberfläche.
