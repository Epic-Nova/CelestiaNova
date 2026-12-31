# Terminaloberfläche von Celestia Nova

**Entscheidung** Für CanvasCore und den Zonen-Editor bleibt FTXUI die erste
Wahl. Ein eigener Rust-Client mit Ratatui ist sinnvoll, sobald mehrere
Oberflächen denselben stabilen Vertrag für Daten, Aktionen und Fehler nutzen.

## Ratatui ausprobieren

Die [eigenständige Offline-Demo](../Tools/RatatuiDemo/README.md) zeigt das
neue Startmenü mit animiertem Planeten, die Plan-Karte mit gerichteten
Abhängigkeiten und die Mesh-Ansicht. Sie verwendet Beispieldaten. Mit
`C` lässt sich die Farbpalette wechseln und mit `M` die Animation
pausieren. Apple Terminal erhält standardmäßig 256 Farben.
Der Leistungsvergleich mit dem produktiven Zonen-Editor steht weiter aus.

## Befunde im Repository

* [CMake](../CMakeLists.txt) lädt FTXUI per FetchContent und verlinkt
  `screen`, `dom` und `component` öffentlich mit NovaCore. Der untersuchte
  Build enthält FTXUI 7.1.0. Der Verweis auf `main` kann sich ändern. Für
  reproduzierbare Builds empfiehlt sich ein geprüfter Commit mit Prüfsumme.
* [CanvasCore](../Extensions/Core/CanvasCore/Source/CanvasCore.cpp)
  hält ein Vollbildterminal über Menüwechsel hinweg. Die Ereignisschleife
  verarbeitet Fokus, Navigation, Escape, Mausereignisse und asynchrone
  Neuzeichnung. Das stabile Fenster schützt unter Windows vor verschobenen
  Mauskoordinaten.
* [ICanvasMenuBodyProvider](../Source/Public/ExtensionSpecific/ICanvasMenuBodyProvider.h)
  liefert ein `ftxui::Component` über die C++-Modulgrenze.
  [AegisCore](../Extensions/Core/AegisCore/Source/AegisCore.cpp) nutzt diesen
  Vertrag. Auch [Fortschrittsansicht](../Source/Private/CelestiaNova.cpp)
  und [Logansicht](../Source/Public/Utils/ScrollableLog.h) hängen an FTXUI.
* [ICanvasMenuService](../Extensions/Core/CanvasCore/Source/CanvasMenuService.h)
  trennt Menüdefinition, Feldauflösung, Status und Übermittlung bereits
  teilweise vom Zeichnen. Hier kann später ein versionierter Datenvertrag
  ansetzen. Die C++-Strukturen enthalten STL-Typen und benötigen für einen
  externen Client eine explizite Serialisierung.

Der neue [Schema-Editor](../Extensions/Core/CanvasCore/Source/SchemaEditor.h)
liefert dafür eine erste fachliche Grenze. Die Erweiterung übergibt JSON-Schema,
Ausgangsdokument, Feldnamen und Validierung an CanvasCore. Sie übernimmt
anschließend den bestätigten Entwurf. Für einen Rust-Client ließen sich
Schema und Dokument direkt übertragen. Der C++-Rückruf zur Validierung
müsste durch einen eigenen Aufruf mit strukturierten Fehlern ersetzt werden.
Die Versionsprüfung beim Speichern bleibt beim zuständigen Orchestrator.

## Aufwand und Nutzen

| Bereich | FTXUI in CanvasCore | Ratatui als eigener Client |
| --- | --- | --- |
| Formulare | Vorhandene Komponenten und Eingabeereignisse weiterverwenden | Ansicht aus dem Zustand zeichnen, Eingabe, Fokus und Ereignisschleife z. B. mit Crossterm implementieren |
| Daten | Extension liefert Schema, Validierung und Aktionen | Versionierte Anfragen, Ergebnisse, Fortschritt und Abbruch über eine Prozessgrenze definieren |
| Tests | CLI-Verträge und Terminalabläufe im Pseudoterminal prüfen | Zusätzlich deterministische Bildschirmpuffer mit `TestBackend` vergleichen |
| Auslieferung | Bestehende CMake- und Rollenkonfiguration | Rust-Toolchain, Cargo-Lockdatei, weitere CI-Jobs, Signierung und Paketpflege für Linux und Windows |

Der größte Aufwand entsteht durch die Kopplung der Erweiterungen an
FTXUI-Komponenten. Ein Austausch im Hauptprozess würde die öffentliche
Schnittstelle und die Steuerung des Terminals betreffen. Für eine erste
Erprobung reicht ein separater, lesender Ratatui-Client mit synthetischen
DNS-Daten. Er benötigt keine Datenbankzugänge und keine KeyForge-Schlüssel.
Eine vollständige Migration umfasst danach mindestens Aktionsverträge,
native Sonderansichten, Funktionstests und Auslieferung. Eine belastbare
Zeitangabe setzt Ergebnisse aus diesem Prototyp voraus.

## Wann neu entscheiden

1. Einen konkreten Engpass reproduzieren, etwa langsames Scrollen bei 4.096
   Records, Fokusverlust bei Größenwechseln oder fehlende Testabdeckung.
2. Dieselben Daten in beiden Varianten bei 80 × 24 und 160 × 48 Zeichen
   testen. Zeit bis zur ersten Anzeige, Eingabelatenz, Speicherbedarf,
   Terminalwiederherstellung nach Abbruch und Wartungsaufwand vergleichen.
3. Einen Wechsel erst erwägen, wenn der Prototyp den Engpass messbar behebt,
   der gemeinsame Vertrag ohne geheime Werte auskommt und der zusätzliche
   Build- und Releaseaufwand dauerhaft getragen werden kann.

Der [Terminaltest](../Extensions/Orchestrators/Networking/CoreDNSOrchestrator/Tests/CanvasSmoke.py) durchläuft mit der gebauten C++-Anwendung das Anlegen einer Zone samt Record, den Abbruch eines Löschvorgangs und die bestätigte Löschung. Die Ratatui-Einschätzung beruht auf dem Quellcode. Vergleichsmessungen stehen aus.

## Quellen

* [FTXUI-Komponenten und Plattformen](https://github.com/ArthurSonzogni/FTXUI)
* [Ratatui 0.30.2 – Rendering und Ereignisse](https://github.com/ratatui/ratatui/blob/6db589aae4b03d43382bbebc1c85b706ca4a25a6/ratatui/src/lib.rs)
* [Ratatui TestBackend](https://github.com/ratatui/ratatui/blob/6db589aae4b03d43382bbebc1c85b706ca4a25a6/ratatui-core/src/backend/test.rs)
* [Cargo-Workspace mit Rust 1.88 als Mindestversion im untersuchten Stand](https://github.com/ratatui/ratatui/blob/6db589aae4b03d43382bbebc1c85b706ca4a25a6/Cargo.toml)
