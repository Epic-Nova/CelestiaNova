# Developer-Dashboard · Celestia über Schemas und Commands steuern

🔐 [Erstanmeldung, Admin-Rolle und DNS-Umzug](../../Extensions/Orchestrators/CoreOrchestrator/Content/InfrastructureBoot/FIRST-LOGIN.md) · Plan zeigt den Einmalcode nach der Installation. Für ein neues Gerät des Betreibers gibt es die [persönliche VPN-Ausgabe](../../Extensions/Orchestrators/CoreOrchestrator/Content/InfrastructureBoot/scripts/OWNER-VPN.md). Separat zugewiesene bestehende Profile benötigen den KeyForge-Download-Dienst.

[Gesamtüberblick](README.md) · [Ausführliche Aufgabenliste](../DASHBOARD-BACKLOG.md) · [Weitere Portalideen](../Ideen/DASHBOARD-IDEEN.md)

[**Heute nutzbar**](../CONTROL-CENTER.md) · [Weboberfläche](../Abbildungen/network-management.jpg) · [Upload mit Nova-Ergänzungen](../Abbildungen/network-onboarding.png) · [Aktueller Steuerweg](../CONTROL-CENTER.md#steuerweg)

Web und Terminal erhalten das Schema vom Celestia-Primary. Im Labor sind Netzfilter, Dienststeuerung, Website-Releases, KeyForge und die Dienstprofile verfügbar. Der folgende Entwurf bleibt als Ziel für zusätzliche Komponenten, dynamisch entdeckte Extensions und die vollständige Anbindung der Auth-API erhalten. Diagramm 12 zeigt diesen Entwurf.

[Steuerung](#vom-schema-zum-command) · [DNS-Beispiel](#beispiel-für-eine-änderung-am-mx-eintrag) · [Funktionsumfang](#welche-funktionen-diesen-weg-nutzen-sollen)

Die [Paketverwaltung und Serverrollen](../DASHBOARD-BACKLOG.md#pakete-und-serverrollen) umfassen Zuweisungen, Downloadquellen, geordnete Auftragslisten und die Prüfung laufender Versionswechsel. Das [Ablaufdiagramm](Diagramme/Paketfluss.svg) trennt die Aufgaben von Client, Primary, Host und Base.

[VPN-Explorer und Zertifikate](#keyforge-katalog-und-vpn-downloads) · [Auth-Seed und Download](#auth-api-und-geschützte-wireguard-profile) · [Rollen und 2FA](#rollen-und-zwei-verschlüsselungsschichten)

## Vom Schema zum Command

**Ziel für das Developer-Dashboard.** Jede Celestia-Extension soll beschreiben können, welche Daten sie braucht und welche Aktionen sie anbietet. Das Dashboard baut daraus Formulare, Tabellen und Schaltflächen. Für dieselbe Aktion sollen Web, CLI und CanvasCore mit Ratatui dieselben fachlichen Regeln und Ergebnisse verwenden. Für den aktuellen Katalog läuft die gemeinsame Schnittstelle über `POST /gateway/v1/mesh/control` mit der Aktion `dashboard`. Die Dienstprofile begrenzen Ziele und Befehle.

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
    Plan -->|Bestätigt| Target{"DNS-Primary · PostgreSQL aktiv?"}
    Target -->|Nein| Local["apply · lokale Revision prüfen"]
    Target -->|Ja| Pg["publish · PostgreSQL-Revision prüfen"]
    Local --> Compare{"Erwarteter Stand aktuell?"}
    Pg --> Compare
    Compare -->|Nein| Reload["Aktuellen Stand laden und Unterschiede zeigen"]
    Reload -.-> Form
    Compare -->|Ja| Save["Speichern und aktive Zone prüfen"]
    Save --> Result["Dashboard · Speicherung, lokale Aktivierung und Verteilung"]
```

| Betriebsart | Bestehender Celestia-Command | Was bei einem Konflikt zu tun ist |
| --- | --- | --- |
| Lokaler Zonenbestand | `--coredns-apply` mit `--coredns-expect` und der lokalen Revision | Aktuellen lokalen Plan neu laden und die Änderung erneut prüfen. |
| PostgreSQL-Zone | `--coredns-publish` mit `--coredns-expect` und der PostgreSQL-Revision | Die neue Revision laden und die Vorschau erneut bestätigen. Alle Schreibzugriffe laufen über denselben DNS-Primary mit seiner lokalen Schreibsperre. |

Ist die Zone gespeichert, aber die lokale Aktivierung fehlgeschlagen, zeigt das Dashboard diesen Teilerfolg. Nach Abgleich des Stands kann der Betreiber die [Verteilung wiederholen](../../Extensions/Orchestrators/Networking/CoreDNSOrchestrator/Content/SYNC.md). Er muss die Zone dafür nicht erneut schreiben.

### Welche Funktionen diesen Weg nutzen sollen

| Bereich | Geplante Aktionen und Grenzen |
| --- | --- |
| DNS und verbundene Domains | Zonen, SOA, NS, TTL und Records bearbeiten, Replikate abgleichen und Veröffentlichungen prüfen. Der vorhandene DNS-Katalog dient als erstes Beispiel. |
| Stalwart, WireGuard und KeyForge | Profile, Domains und Postfächer verwalten, Peers freigeben, Zertifikate anfordern und öffentliche Bestandteile herunterladen. Das private Stalwart-Panel bleibt für erweiterte Funktionen zuständig. Hardwareaktionen erfordern einen autorisierten lokalen Client. |
| Server und Netzbereiche | First, Second und Third Party nach Leserecht anzeigen. Hosts, Adressen und Routen versioniert ändern. Offline-Status und den gesondert bestätigten Auftrag „Kill Instance“ unterscheiden. |
| Pakete, Rollen und Betrieb | Setup-Tiefe auswählen, Rollen zuweisen, Updates freigeben, Aufträge verketten und den Status pro Host verfolgen. [Update-Broadcast](Diagramme/11-update-server-a.png), lokale Filterung und Freigabe durch den Primary bleiben getrennte Schritte. |

**Erste Abnahme im Webprojekt.** Dieselbe DNS-Eingabe muss für dieselbe Revision im Dashboard und im Terminal denselben Änderungsplan ergeben. Einen fremden Mandanten, eine unbekannte Command-ID und eine veraltete Revision jeweils ablehnen. Zwei Bestätigungen desselben Auftrags dürfen nur eine neue Revision erzeugen. Bei erfolgreichem SQL-Commit und gescheitertem Reload den Teilerfolg anzeigen.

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
- [ ] PostgreSQL-Revision, lokale Revision, Cachezustand und Stand je Replica getrennt anzeigen. „Jetzt synchronisieren“ und „Veröffentlichung wiederholen“ als eigene Aktionen anbieten.
- [ ] Treffer des Redis-Antwortcaches, fehlende Einträge und Redis-Störungen getrennt zählen. Je Knoten die aktive lokale Revision und ihr Alter anzeigen, auch bei Ausfall von PostgreSQL.
- [ ] Cache, RRL, private Resolver, Standorte und mDNS verwalten. Die 44 Plugin-Entscheidungen von der tatsächlich laufenden Konfiguration unterscheiden.

## 2. Mail, VPN und Zertifikate

- [ ] JMAP-Zugänge pro Profil mit Sitzungsadresse, VPN-Pflicht und TLS-Status ausweisen. Den [vorgeschlagenen öffentlichen Eingang](11-JMAP-oeffentlich.md) nur nach Freigabe und unabhängiger Prüfung als erreichbar anzeigen. Verwaltung bleibt privat.
- [ ] [Mailverwaltung](09-Installation-und-Netzwerk.md#4-was-in-cli-ratatui-und-portal-gehört) für Domains, Postfächer, Aliase und Quoten auf dieselben autorisierten Celestia-Aktionen wie CLI und Ratatui stützen. Erweiterte Konfiguration im privaten Stalwart-Panel verlinken.
- [ ] [Hardware-Geräte](10-KeyForge-und-Hardware.md) mit Konto, Zweck, Haupt- oder Ersatzrolle, Fingerabdruck, Gültigkeit und Rotationsstatus anzeigen. Geräteaktionen nur an einen autorisierten lokalen Client delegieren. Keine PINs oder privaten Schlüssel über das Portal übertragen.
- [ ] Pro [Mailprofil](02-Mail-und-Vertrauen.md) die öffentliche Mailadresse, das private Panelziel und die jeweilige Zertifikatskette getrennt anzeigen. Die gemeinsame Datenbank als Abhängigkeit beider Knoten darstellen. Den letzten erfolgreichen Wiederherstellungstest gesondert ausweisen.

- [ ] Mailprofile anlegen, den nächsten freien Hostnamen anzeigen und Clusterzugehörigkeit, Listener und Zustand prüfen. Den Zugang zum Stalwart-Panel nach erfolgreicher VPN- und TLS-Prüfung anbieten.
- [ ] WireGuard-Geräte registrieren, erlaubte Netze wählen, letzten Handshake anzeigen und Peers widerrufen. Private Schlüssel möglichst auf dem Endgerät erzeugen. Profile und QR-Codes schützen.
- [ ] Zertifikate nach Aussteller, Namen, Gültigkeit und Fingerabdruck durchsuchen. Öffentlichen Schlüssel, Zertifikatskette und CA-Zertifikat getrennt anbieten.
- [ ] Vertrauensanker und Zertifikate auf ausgewählten Servern installieren. Zielvorschau, erneute Anmeldung, Ergebnis, Rücknahme, Erneuerung und Widerruf vorsehen.

### KeyForge-Katalog und VPN-Downloads

[VPN-Menü](../Abbildungen/network-vpn.png) · [Freigaben und Einrichtung](../CONTROL-CENTER.md#vpn-und-weitere-menüs)

Web und Terminal zeigen zugewiesene Bereiche auch vor der ersten Registrierung. Die Menüliste, Hilfetexte und Bedingungen für Eingabefelder liegen im versionierten Menükatalog. Netzrechte und Gerätezugänge prüft der Primary bei jeder Aktion.

**Ziel für das separate Webprojekt.** Die Netzwerkansicht zeigt in jeder Schicht der Zwiebel alle für den Betrachter freigegebenen Server und je Server die einzelnen Verbindungen. Das gilt für First, Second und Third Party. Ein öffentlich erreichbarer Maildienst kann gleichzeitig ein privates Verwaltungsportal haben.

| Beispiel auf `mlsrv1.epicnova.net` | Anzeige und Aktion |
| --- | --- |
| Öffentliche Mail-Listener | Erreichbarkeit, Port, Transport, öffentliche TLS-Kette und Ablaufdatum. Kein VPN-Profil erforderlich. |
| Privates Mailportal | **VPN-Profil erforderlich** · Gerät auswählen, **Profil herunterladen**, in WireGuard importieren und aktivieren. Nach geprüftem Handshake und privater Namensauflösung **Portal öffnen**. |
| Internes HTTPS | **Interne CA erforderlich** · Öffentliches Root-PEM und Fingerabdruck abrufen. Den Fingerabdruck unabhängig vergleichen und das Zertifikat im lokalen Vertrauensspeicher installieren. |
| PostgreSQL und KeyForge | Berechtigte Betreiber sehen den Zustand der Diensttunnel. Die Clientprofile für `wg-db-mail`, `wg-db-dns` und `wg-keyforge` sind keine Benutzerdownloads. |

Der Browser prüft den DNS-Namen des Portals, die Gültigkeit und die von KeyForge ausgestellte TLS-Kette. WireGuard begrenzt die Netzreichweite. Ein importierter Vertrauensanker gewährt weder VPN-Zugang noch eine Stalwart-Anmeldung. Der Browser kann den lokalen Truststore nicht zuverlässig auslesen. „Ungeprüft“ bleibt sichtbar, bis ein geeigneter Client die Verbindung bestätigt. Bei fehlender Verbindung gibt es keinen automatischen Wechsel auf einen öffentlichen Admin-Pfad.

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
  themeCSS: '& { background-color: #081320; }'
---
flowchart TD
    O["Netzwerkansicht · mlsrv1"] --> M["Öffentliche Mailports"]
    O --> P["Privates Portal · Profil erforderlich"]
    O --> K["Zertifikate · KeyForge"]
    K --> R["Root-PEM prüfen und lokal vertrauen"]
    P --> V["VPN-Explorer · Mail-Rolle, Konto und Gerät prüfen"]
    V --> F{"Frische 2FA in der Login-UI bestanden?"}
    F -->|Nein| X["Kein Download"]
    F -->|Ja| A["Signierte Freigabe für Sitzung und Gerät"]
    A --> B["Laravel öffnet die äußere Schicht"]
    B --> C{"KeyForge prüft Rolle, Peer und Einmal-ID"}
    C -->|Abgelehnt| X
    C -->|Erlaubt| D["Geräteprofil entschlüsseln · .conf herunterladen"]
    D --> W["WireGuard importieren und verbinden"]
    W --> T["Privates DNS und HTTPS prüfen"]
    R --> T
    T --> H["Stalwart-Portal öffnen und anmelden"]
```

**Zertifikatsansicht.** Wahlweise alle freigegebenen Zertifikate oder Server → Dienst → Zertifikate anzeigen. Filter betreffen Netzwerk, Organisation, Host, DNS-Namen, Aussteller, Verwendungszweck, Gültigkeit, Seriennummer, SHA-256-Fingerabdruck und Widerruf. Die Übersicht enthält reine Metadaten. Die aktuellen Quellen sind `--keyforge-ca list`, `--keyforge-ca certificate` und `--keyforge-export internal/mlsrv1.epicnova.net`. Das Backend projiziert nur erlaubte Felder und ergänzt fehlende Metadaten aus dem öffentlichen PEM. Nie den ungefilterten CA-Index an Browser liefern.

Für freigegebene öffentliche Teile getrennte Downloads für Blattzertifikat, Kette, öffentlichen Schlüssel und Root-PEM anbieten. Eine zusätzliche 2FA ist für diese öffentlichen Teile bei entsprechender Richtlinie entbehrlich. Private Server-, Root-, PIV- und Dienstschlüssel erscheinen in keiner Downloadliste. Installation auf Zielhosts ist ein eigener autorisierter Celestia-Auftrag mit Vorschau, Bestätigung und Rückmeldung.

### Auth-API und geschützte WireGuard-Profile

Der [Auth-Installer](../DATENBANKSTART.md) legt die Definition beim ersten Start an. Die Schritte 2 bis 6 beschreiben die noch ausstehende Integration von Auth-API, Login und Portal.

1. **Profiltyp eingerichtet.** Der [Seeder](https://github.com/Epic-Nova/Auth-API/blob/247018f4f19897cc6fea7ed9894d507a08ae4a36/database/seeders/VpnProfileDefinitionSeeder.php) reserviert `auth.credential.vpn-profile-v1`. Die Kategorie lautet `VPN Profiles` mit `AttachableForType=Account`, `bCanHaveMultiple=true`, `AccessType=NoAccess`, `AuthenticationType=NeedsAuthentication` und `MultiFactorAuthenticationType=ForceMultiFactor`. Er begrenzt den verschlüsselten Umschlag auf 65.536 Zeichen. Eine abweichende Schutzregel blockiert den erneuten Seed. Die Definition enthält keine Schlüssel.
2. **Gerät zuordnen.** Nach der Freigabe je Konto, Gerät und Verbindung einen Eintrag anlegen. Stabile Profil-, Geräte-, Server- und Mandanten-ID, Peer-Public-Key, Richtlinie, Status, Revision und KeyForge-Schlüsselreferenz zuordnen. Keine Wiederverwendung des Serverschlüssels. Die Geräteidentität lässt sich einzeln sperren.
3. **Vollständige Datei sichern.** Soll das Profil erneut herunterladbar sein, verpackt KeyForge die unveränderten Bytes der WireGuard-Clientdatei einschließlich `[Interface]`, `PrivateKey` und `[Peer]` authentifiziert verschlüsselt. Den versionierten Umschlag nach zusätzlicher Laravel-Verschlüsselung als Text in `AttachedData.AttachedData` speichern. Die Identität und Revision in die Authentizitätsprüfung einbeziehen. Der Entschlüsselungsschlüssel bleibt bei KeyForge. Das Mapping enthält weder eine lesbare Kopie noch einen dauerhaften Downloadlink. Bei ausschließlich lokal erzeugtem Schlüssel ist ein erneuter Komplettdownload unmöglich. Dann einen neuen Peer registrieren.
4. **Jeden geschützten Export autorisieren.** Ein eigener Download-Command prüft Mandant, Konto, Dienst, Gerät, Peerstatus und Berechtigung. Die Login-UI fordert eine frische 2FA. Eine aktive Sitzung oder die Typdefinition allein reichen dafür nicht. Die Bestätigung kurzzeitig an Sitzung, Profil-ID, Revision und Aktion binden, einmalig einlösen und beim Abruf die Rechte erneut prüfen. Abbruch, fehlender Faktor, gesperrte Identität oder Wiederholung liefern keine Datei.
5. **Direkt importierbar ausgeben.** Erst nach Freigabe entschlüsseln und als `Content-Disposition: attachment; filename="mail-mlsrv1.conf"` mit `Content-Type: application/octet-stream`, `Cache-Control: no-store` und `X-Content-Type-Options: nosniff` streamen. Sicherer kurzer Dateiname mit höchstens 15 Zeichen vor `.conf`. Kein JSON, kein Base64-Text, keine `.txt`-Endung. Das Profil enthält nur die freigegebenen privaten Ziele. Kein Vorschaufenster, CDN-Cache, URL-Token oder Protokoll mit Schlüsselinhalt.
6. **Widerrufen und prüfen.** Bei Verlust den Peer am VPN-Server entfernen, ausstehende Bestätigungen entwerten und das Attachment sperren. Nur Akteur, Profil-ID, Zeitpunkt und Ergebnis protokollieren. Mit echten WireGuard-Clients den Import, den Zugriff auf genau das Portal und die Sperre nach Widerruf testen. Fremde Konten, alte Bestätigungen und Dienstprofile müssen abgewiesen werden.

### Welche Ansichten das Schema künftig beschreiben muss

Das Dashboard benötigt zusätzlich zu Formularen und Tabellen einen Katalog zugelassener Ansichten. Das Schema referenziert Komponente, Datenabfrage, Felder, Filter, Seitenwechsel, Beziehungen, Aktionen und Berechtigungen. Die Komponenten führen nur registrierte Commands aus. Status, Ladefehler, fehlende Rechte und veraltete Daten erhalten eigene Zustände. Die folgenden Komponenten sind Vorschläge für das Webprojekt.

| Ansicht | Kontext und Bedienung |
| --- | --- |
| Netzdiagramm | Zwiebel mit drei Netzbereichen, Knoten, Verbindungen und Schutzstatus. Auswahl öffnet eine Serverdetailansicht. |
| Server- und VPN-Explorer | Von Standort und Server bis zum Dienst, Benutzerprofil und Gerät navigieren. Profil anfordern, herunterladen, erneuern oder sperren. |
| Zertifikatskatalog | Gruppieren nach Server oder Aussteller, Zertifikat prüfen, öffentliche Teile laden oder Installation beauftragen. |
| CDN-Dateibrowser | Nur autorisierte Buckets und Objekte mit Pfadnavigation, Seitenwechsel, Metadaten und zeitlich begrenztem Abruf. Kein Zugriff auf KeyForge-Geheimnisse oder VPN-Profile. |
| Betriebsdiagramme | Messreihen aus PulseCore, DNS-Revision pro Knoten, Clusterzustand und Updatefristen mit Zeitfilter. |

### Rollen und zwei Verschlüsselungsschichten

**In Celestia umgesetzt.** [KeyForge prüft den Download](../KEYFORGE-DOWNLOADS.md) mit einem eigenen Schutzschlüssel pro VPN-Zugang und verschlüsselten Geräteprofilen. Der Rollenkatalog kommt im Labor aus einer lokalen Richtlinie. Der Testaussteller prüft im Integrationstest persönliche TOTP-Codes für zwei Konten. Die reale Login-Oberfläche und die Anbindung des Auth-Providers stehen aus.

**Gerätestatus im Explorer.** [Der Portalhost unterstützt mehrere Peers](../KEYFORGE-DOWNLOADS.md#derselbe-dienst-für-zwei-persönliche-peers). Die Oberfläche soll die aktuelle Download-Erlaubnis, den letzten Handshake des konkreten Geräts sowie den aktiven und gespeicherten Peerstatus einzeln anzeigen. Beim Sperren den Entzug erst nach Bestätigung durch KeyForge und den zuständigen Host als dauerhaft melden. Ein Sammelstatus des Tunnels reicht dafür nicht.

**Gemeinsamer Zugang.** Alle berechtigten `mail-admin` des jeweiligen Netzes wählen dasselbe Mailportal und erhalten jeweils die Verbindung für ihr eigenes Gerät. Geschützte Serverzertifikate dürfen ausschließlich Personen mit `network-admin` im betreffenden Netz nach frischer persönlicher 2FA herunterladen. Zwei solche Personen dürfen dasselbe freigegebene Blattzertifikat abrufen. Jede bestätigt die eigene Sitzung mit dem eigenen zweiten Faktor. Das Hinzufügen einer Person verlangt keine Neuverschlüsselung aller Dateien. Für das Mailportal dürfen beide das gleiche Ziel erreichen, erhalten aber je Gerät eine eigene WireGuard-Identität. Auf einem Gerät können mehrere Zugänge liegen, jeder mit eigenem Schlüsselpaar, eigener Route und einzeln widerrufbarer Profil-ID.

**Ablauf im Zielsystem**

1. KeyForge verschlüsselt jedes Geräteprofil mit einem eigenen zufälligen Datenschlüssel. Die Integritätsprüfung bindet Netzwerk, Ressource, Revision, Konto, Gerät und Profilparameter ein. Der Schlüssel wird unter einem getrennten KeyForge-Schlüssel verpackt. Die Anwendung darf diesen nur über die geschützte Freigabeoperation benutzen.
2. Laravel verschlüsselt den resultierenden Umschlag vor dem Schreiben ins LONGTEXT-Feld mit `Crypt::encryptString` und dem [gemeinsamen APP_KEY der Umgebung](../KEYFORGE.md#gemeinsamer-laravel-schlüssel-je-auth-umgebung). Die [bestehende Credential-Implementierung](https://github.com/Epic-Nova/Auth-API/blob/1e66a51/app/Services/Authentication/ProviderCredentialAttachments.php) zeigt das Laravel-Muster. Das Modell `AttachedData` allein bietet diese Verschlüsselung nicht.
3. Der Explorer fragt die aktuelle Zugriffsregel für Netzwerk, Dienst und Ressource ab. Die Login-UI prüft den persönlichen TOTP-Code. Ein Hardwarefaktor benötigt später eine eigene Freigaberichtlinie. Die Freigabe ist kurzlebig, signiert, nur einmal verwendbar und an die konkrete Person, Sitzung, Aktion und Dateiversion gebunden. Der TOTP-Code löst die Entschlüsselung aus. Er wechselt und eignet sich nicht als Dateischlüssel. TOTP-Geheimnisse bleiben beim Authentifizierungsdienst.
4. Eine beliebige berechtigte Auth-Instanz öffnet die äußere Schicht mit `Crypt::decryptString`. KeyForge prüft die Freigabe und die aktuelle Berechtigung vor der inneren Entschlüsselung unabhängig. Das allgemeine Dienstkonto darf die 2FA-Freigabe weder selbst ausstellen noch umgehen. Dem Browser wird allein die autorisierte Datei ausgeliefert. Der innere Schlüssel verbleibt im Dienst.
5. Nach dem Rollenabgleich verliert die betroffene Person den Zugriff auch mit einer noch offenen Bestätigung. Bei veraltetem Rollenstand muss das Webprojekt die Freigabe sperren. Beim VPN außerdem die zugehörigen Peers deaktivieren. Eine bereits heruntergeladene Datei lässt sich nicht zurückholen. Bei einem kompromittierten Profil muss der zugehörige Schlüssel gewechselt werden. Die 2FA schützt den Download. Ein bereits importiertes Profil kann sich bis zum Widerruf ohne erneute Dashboard-Anmeldung verbinden.

**Abnahme.** Benutzer A und B mit der gleichen Rolle erhalten getrennte Bestätigungen. A darf die Bestätigung von B nicht verwenden. Benutzer C aus einem anderen Netzwerk wird abgewiesen. Fehlende 2FA, Wiederholung, Rollenentzug zwischen Anforderung und Download sowie ein Austausch des verschlüsselten Inhalts führen zur Ablehnung. Bei Ausfall von KeyForge bleiben geschützte Downloads gesperrt. Freigegebene öffentliche Zertifikatsteile folgen weiterhin ihrer eigenen Richtlinie.

## 3. Netzwerk, Betrieb und Kontosicherheit

- [ ] In der Server Registry von Celestia das Inventar mit Revisionen bearbeiten. Umgebung, Deployment und Host auswählen. Private Command-Ziele mit Ablauf und Widerruf freigeben.
- [ ] Interne und öffentliche Endpunkte einschließlich Ports, Protokollen und VPN-Pflicht getrennt anzeigen. Im Infrastrukturgraphen Erreichbarkeit, letzte Rückmeldung und Updates sichtbar machen.
- [ ] Für Websites Dauerbetrieb, Ruhezustand, Aufwecken und Störungen darstellen. Öffentliche Statusseiten dürfen keine privaten Adressen zeigen.
- [ ] Neue Anmeldungen melden, Geräte und Sitzungen verwalten sowie MFA und Kontowiederherstellung anbieten.
- [ ] Änderungen mit Akteur, Zeitpunkt, Ziel und Revision protokollieren. Redis-Zugangsdaten, privilegierte Auth-Sitzungen und private Server- oder CA-Schlüssel bleiben außerhalb des Browsers.

Die Bildvorlagen liefern Gestaltungsideen für gruppierte Einstellungen, sichtbare Auslastung, verständliche Warnungen und das Zurücksetzen einzelner Gruppen. Persönliche Daten aus den Vorlagen gehören nicht in die Oberfläche.
