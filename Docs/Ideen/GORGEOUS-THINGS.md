# Gorgeous Things und Unreal-Werkzeuge

[Zur Übersicht](README.md) · [Projekte und Vermarktung](PROJEKTE.md)

Alle Einträge betreffen Produkt- und Werkzeugentwicklung außerhalb des Celestia-Dienstes. `GT` steht für Gorgeous Things. Die Versionsangaben sind Vorschläge aus der Vorlage.

## SDK, Core und Blueprints

- [ ] **Debug Assist Interface** mit überschreibbaren Debug-Funktionen vorsehen. Eine eigene Implementierung kann das Standardverhalten gezielt per Override ersetzen. Ohne Override bleibt das bisherige Verhalten erhalten. Beim Test beide Fälle abdecken. (Ergänzung aus dem Chat)
- [ ] **GT 3.0** von direkten Unreal-Abhängigkeiten lösen. Gemeinsame Aufrufe über ein SDK beschreiben und mit einem Unreal-Adapter beginnen. Unity, eigenständige Anwendungen und eine eigene Engine sind spätere Optionen. (Z. 37–38)
- [ ] **Blueprint-Anbindung** für jedes installierte System automatisch erzeugen. Eigene K2-Knoten sollen Manager und Interactor liefern. Für C++ Aufrufe mit typisierten Eingaben und Ausgaben sowie bei Bedarf ein vom Installer ergänztes Interface vorsehen. (Z. 119–120, 489, 515, 574)
- [ ] **Gemeinsame Hilfen** für die Ermittlung des Player Controllers und Schleifen über Maps bündeln. Sichtbarkeit der `IS_GORGEOUS_*_MODULE`-Definitionen prüfen. Öffentliche Header aus einer gemeinsamen Vorlage dokumentieren, interne Header knapp halten. Veraltete Hilfsskripte im Quellbaum und lokale Werkzeugverzeichnisse überprüfen. (Z. 171, 175–176, 491, 506–508)
- [ ] **Module auffinden** über Systemmanifeste oder einen expliziten Eintrag im Plugin statt über feste Verzeichnisnamen. Dieselbe Erkennung für generierte Makros, Integrationen und nicht standardmäßig benannte Ordner verwenden. (Z. 493–496)
- [ ] **Lose Kopplung** über UObject-Erweiterungen und die gemeinsame Basis-API prüfen. Wenn ein zweites System installiert wird, passende Funktionalität registrieren. Offen ist die Ablage im System selbst oder in separat installierbaren Verbindungspaketen mit ausgewiesenen Voraussetzungen. (Z. 514–517)
- [ ] **Projektkonfiguration prüfen** und fehlende Registrierungen für vorhandene Systeme erkennen, etwa UI-Zustände, Datenquellen und Kollisionskanäle. Aktivierung von Game-Feature-Plugins und eine explizite Validierungsaktion für Interaction Foundation prüfen. Bei Deinstallation nur selbst verwaltete Einträge bereinigen. Playlist-Datenquelle und [GameplayLint](https://github.com/KrishGangani/UE5-GameplayLint) als Kandidaten für GT 2.0 bewerten. (Z. 547–549, 561, 565, 571–572)

## Inventar, Kampf und Eingaben

- [ ] **Inventar** in Gegenstände, Körper und eigene primäre sowie sekundäre Behälter gliedern. Handplätze über Tags zuordnen und Anzahl sowie Kapazität konfigurierbar machen. Mehr als zwei Hände testen. In Mr Dork erproben. (Z. 40, 202)
- [ ] **Kampfadapter** mit auswählbaren Schadensberechnungen und eigener Formel planen. Eine belegte Taste kann gezielt eine Aktion einer zweiten, gerade nicht gesteuerten Figur auslösen. (Z. 268, 440–441)
- [ ] **Rückmeldung** für Interaktionen wie das Platzieren von Gegenständen nach Effekt und Ort konfigurieren. Effekt im Editor vorab anzeigen. (Z. 449)
- [ ] **Einstellungen** als erweiterbares Menü mit Beiträgen aus Inventar und weiteren Plugins entwerfen. Endfield, Fortnite mit seitlicher Vorschau und Satisfactory als Bedienreferenzen prüfen. Unveränderbare Tastenbelegungen kenntlich machen und Barrierefreiheit testen. (Z. 422–424, 555–556)
- [ ] **Tutorial-Editor** mit gesperrten Tasten, zeitweise verborgenen Funktionen, erklärenden Widgets und markierten Bedienelementen umsetzen. Zeitlupe oder Pause bis zur erwarteten Eingabe erlauben. Nach dem Schritt den vorherigen Spielzustand wiederherstellen. (Z. 443–446)

### Slot-Belegung und optionale Daten

1. **Eignung vorab prüfen.** Bei dynamischen Eigenschaften den vorgesehenen Inhalt und dessen Ausrichtung prüfen. Bei nicht unterstützter Ausrichtung die Belegung ablehnen. Die Bedeutung von `VDG` und `HA` im Quellprojekt bestätigen. (Z. 521–523)
2. **Schema deklarieren.** Pro Slot zwei benannte Mengen für erforderliche und optionale Werte vorsehen. Jeder Eintrag besitzt eine Objektvariablenklasse, Sichtbarkeit (privat, Team oder öffentlich), Eindeutigkeit und Änderbarkeit nach dem Sperren. Eine Eigenschaft darf die Slot-Regel nur mit expliziter Freigabe überschreiben. (Z. 525–526, 531–537)
3. **Prüfen und verteilen.** Bei falschem Typ einen erforderlichen Wert ablehnen, bei einem optionalen Wert warnen. Client und Server erhalten einen Spielerkontext. Den Erfassungsfortschritt anderer Spieler sichtbar machen, ohne deren private Inhalte freizugeben. (Z. 525–526, 541)
4. **Datenzugriff migrieren.** Gesetzte Eigenschaften in einem eigenen Datenregister neben dem Variablenregister halten. Für die spätere Ablösung fester Objektvariablenklassen einen K2-Knoten zum Umwandeln in einen auswählbaren Typ prüfen. (Z. 543–545)

## Entertaining, Story und Sequencer

- [ ] Eigenschaften von Graphknoten einzeln als Pins freigeben. Ein allgemeines Metadatensystem in Core an Actors, Blueprint-Variablen und replizierte Eigenschaften anbinden. Im Entertaining-Viewport nur Objekte mit passendem Metadatenstamm annehmen und Einzelspieler- sowie synchronisierte Mehrspielerzustände unterscheiden. (Z. 42, 106–107)
- [ ] Pro Sequenz eine Kamera übernehmen oder mit `bSwitchCamera` eine neue Referenz anfordern. Kameratracks, Transform und Effektvoreinstellungen samt Farbanpassung bearbeiten. Beim Laden die Kameras auf den Zeitpunkt null setzen. Die [Gameplay-Cameras-Quelle](https://git.sr.ht/~ludovicchabant/ue-gameplay-cameras) und den [zugehörigen Artikel](https://ludovic.chabant.com/blog/2026/03/30/ue5-gameplay-cameras-coda/) vor einer Übernahme auf Eignung und Lizenz prüfen. (Z. 44–46, 56, 484, 553)
- [ ] Ein Sequencer-Asset je Sequenz einem übergeordneten Asset pro Akt zuordnen. Relevante Tracks für Dialog, VFX und Motion Capture automatisch belegen. (Z. 47–49)
- [ ] Mit `AStoryActor` Sichtbarkeit und Eigenschaften an den Storyfortschritt binden. Im Editor nach Abschnitt filtern. Kameras und Actors je Handlungsort gruppieren, einen nur im Editor sichtbaren Aufstellbereich prüfen und auslösbare Dialoge zum Ort laden. Offen bleibt, ob die Bindung an einen Ort zwingend sein soll. (Z. 50–58)
- [ ] Sprecher mit NPCs und den Audiodateien ihrer Dialogzeilen verbinden. Eine Bibliothek mit NPC-Einstellungen und Graphknoten für Begleiter vorsehen. Handlungen während des Wegs zum Ziel ermöglichen. (Z. 103–104, 470–472)

## Editor, Inhalte und Distribution

- [ ] Editor-Toolkits über gemeinsame UI-Themen gestalten. Beispielpakete in der Bibliothek mit Einstieg in die zugehörige Map anzeigen. Mehr Standardinhalte für Plugins liefern. (Z. 62–64, 72)
- [ ] **Loading Studio** für Laufzeit-Ladebildschirme prüfen. Für Version 2.0 animierten Windows-Startbildschirm, WebView, laufende Slate-Aktualisierung, UI-Material als Ladeanzeige und Startton evaluieren. Releases für Loading Screen, GT Events, Core und Dokumentation abstimmen. (Z. 72–73, 117, 148–150)
- [ ] **Installer** unter Windows auf vollständige Neuinstallation, Aktualisierung und zusätzliche Systeme testen. Bei der EXE-Erstellung Integrationspakete aus optionalen Manifestabhängigkeiten einbeziehen und fehlende Manifestpfade abfragen. Installer und Plugin sollen unabhängig prüfen, ob fehlende harte Referenzen ein Speichern gefährden. Signatur der EXE mit dem [Schlüsselkonzept](CELESTIA.md) abstimmen. (Z. 79–80, 95–98, 498–500, 519)
- [ ] **Mods** nach Wertänderungen und neuen Inhalten unterscheiden. Für eine spätere Verwaltung über den Epic-Nova-Launcher Metadaten und erforderliche Werkzeuge ausliefern. Bei aktiven Mods oder Cheats Erfolge deaktivieren. (Z. 451–454, 558, 567–569)
- [ ] **Playtest-Konsole** für Berechtigungen, Replays, Platzierung von Gegenständen, Projektdateien und Tests auf Konsolen skizzieren. Lesezugriff, Schreibfreigabe und Verteilung der Testversionen getrennt erproben. Die genauen Bezeichnungen der KVS- und Entwicklungsplugins sind offen. (Z. 126–128)
- [ ] **Vertrieb und Rechte** mit externen Plugin-Anbietern planen. Umgang mit Lizenzentzug, Begründung und Warnbanner vor dem Ausliefern klären. Beta- und Partnerprogramm mit [Epic Nova](PROJEKTE.md) abstimmen. (Z. 68–70, 130–131)
- [ ] **DRM und Integrität** als Produktentscheidung behandeln. Für den Veröffentlichungszeitraum zwischen Kaufhinweis und Startsperre abwägen. Servervalidierung und Meldungen an einen Anti-Cheat-Anbieter wie EAC im Zusammenhang mit GT Vault prüfen. Fehlalarme und Offline-Nutzung berücksichtigen. (Z. 405, 539)
- [ ] **Langfristige Spielbarkeit** von Einzelspielerinhalten nach dem Abschalten der Onlinedienste sichern. Dafür mit dem Entwickler einen unterstützten Offline-Betrieb des Online-Subsystems definieren und testen. (Z. 577)
