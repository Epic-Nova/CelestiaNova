# Dashboard · Was später ins Web gehört

[Gesamtüberblick](README.md) · [Ausführliche Aufgabenliste](../DASHBOARD-BACKLOG.md) · [Weitere Portalideen](../Ideen/DASHBOARD-IDEEN.md)

Der Celestia-Terminaleditor und das private Stalwart-Panel existieren bereits. Die folgenden Aufgaben gehören zum künftigen Web-Dashboard. Die Reihenfolge ist ein Vorschlag für die Umsetzung.

Die [Paketverwaltung und Serverrollen](../DASHBOARD-BACKLOG.md#pakete-und-serverrollen) umfassen Zuweisungen, Downloadquellen, geordnete Auftragslisten und die Prüfung laufender Versionswechsel. Das [Ablaufdiagramm](Diagramme/Paketfluss.svg) trennt die Aufgaben von Client, Primary, Host und Base.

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

- [ ] Netzwerk-Inventar mit Revisionen bearbeiten. Umgebung, Deployment und Host auswählen. Private Command-Ziele mit Ablauf und Widerruf freigeben.
- [ ] Interne und öffentliche Endpunkte einschließlich Ports, Protokollen und VPN-Pflicht getrennt anzeigen. Im Infrastrukturgraphen Erreichbarkeit, letzte Rückmeldung und Updates sichtbar machen.
- [ ] Für Websites Dauerbetrieb, Ruhezustand, Aufwecken und Störungen darstellen. Öffentliche Statusseiten dürfen keine privaten Adressen zeigen.
- [ ] Neue Anmeldungen melden, Geräte und Sitzungen verwalten sowie MFA und Kontowiederherstellung anbieten.
- [ ] Änderungen mit Akteur, Zeitpunkt, Ziel und Revision protokollieren. Redis-Zugangsdaten, privilegierte Auth-Sitzungen und private Server- oder CA-Schlüssel bleiben außerhalb des Browsers.

Die Bildvorlagen liefern Gestaltungsideen für gruppierte Einstellungen, sichtbare Auslastung, verständliche Warnungen und das Zurücksetzen einzelner Gruppen. Persönliche Daten aus den Vorlagen gehören nicht in die Oberfläche.
