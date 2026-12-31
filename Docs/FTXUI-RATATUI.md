# CanvasCore mit Ratatui

**Entscheidung** · Die Terminaloberfläche läuft in Rust mit Ratatui und Crossterm.
Das Menü bleibt durch die JSON-Definitionen der Extensions steuerbar. Der Host,
der C++-Adapter von CanvasCore und die Fachlogik der Extensions bleiben erhalten.
FTXUI entfällt als Build-Abhängigkeit. Die [Offline-Demo](../Tools/RatatuiDemo/README.md)
bleibt ein separater Entwurf mit Beispieldaten.

## Neu bauen

Für den nativen Host werden **Rust ab 1.88 und Cargo** benötigt. Auch der
Fortschrittsbildschirm vor dem Laden der Extensions nutzt die Bibliothek.
Unter macOS mit Apple Command Line Tools und Homebrew im Quellverzeichnis starten.

```bash
bash Celestia.command --build-only
bash Celestia.command
```

Der [Launcher](../Celestia.command) installiert fehlende Werkzeuge über Homebrew.
Bei einer bereits vorhandenen Rust-Installation die Version mit `rustc --version`
prüfen. [CMake](../Extensions/Core/CanvasCore/Rust/Canvas.cmake) baut
`nova-canvas` mit `cargo build --lib --release --locked` und bindet die Bibliothek
privat in `NovaCore` ein. Die Versionen stehen im
[Cargo.lock](../Extensions/Core/CanvasCore/Rust/Cargo.lock).

**Host und Extensions zusammen neu bauen und in ein frisches Ziel installieren.**
Die Schnittstelle [ICanvasMenuBodyProvider](../Source/Public/ExtensionSpecific/ICanvasMenuBodyProvider.h)
verwendet jetzt den Typ `ICanvasMenuBodyProviderV2`. Ein altes Plugin, das eine FTXUI-Komponente zurückgibt,
ist mit dem neuen Host inkompatibel. Die vorhandenen JSON-Menüs benötigen keine
eigene Rust-Implementierung.

## Aufruf und Rückgabe

```mermaid
flowchart TD
    S["Extension · Descriptor und Menü-JSON"] --> A["CanvasCore · Menü auflösen und Aktionen zuordnen"]
    P["Plan und Mesh · freigegebene Daten"] --> B["C++-Adapter · Ansichtsmodell"]
    A --> B
    B -->|"Core::RunCanvas · JSON"| F["NovaCore · C-Schnittstelle"]
    F --> R["Rust · Ratatui und Crossterm"]
    R --> T["Terminal · Farben, Fokus, Hilfe, Karte und Eingabe"]
    T -->|"Auswahl und Werte"| R
    R -->|"Ereignis als JSON"| F
    F --> V["Aufrufende Extension · Ziel, Sitzung und Werte prüfen"]
    V -->|"zulässige Aktion"| E["Fachlogik · Vorschau oder Ausführung"]
    E -->|"neuer Stand"| B
```

- Der [Schema-Editor](../Extensions/Core/CanvasCore/Source/SchemaEditor.cpp)
  und die [Navigation](../Extensions/Core/CanvasCore/Source/ClientNavigation.cpp)
  bereiten die Daten für das Terminal auf. Der [Rust-Editor](../Extensions/Core/CanvasCore/Rust/src/collection.rs)
  navigiert durch Listen und Objekte. Zum Prüfen des gesamten Entwurfs ruft
  er den Validator der Extension auf. Ein Modul mit eigener Ansicht
  implementiert `RunCanvasMenuBody`. Beispiel ist die
  [Netzanmeldung in AegisCore](../Extensions/Core/AegisCore/README.md).
- [Core::RunCanvas](../Source/Public/Utils/CanvasTerminal.h) übergibt das
  Modell über [nova_canvas_run](../Source/Private/Utils/CanvasTerminal.cpp).
  Der Aufrufer erhält Aktions-ID, Auswahl und Feldwerte. Die
  [Rust-Schnittstelle](../Extensions/Core/CanvasCore/Rust/src/bridge.rs)
  stellt `nova_canvas_free` zur Freigabe des Ergebnisses bereit.
- Die [Ereignisschleife](../Extensions/Core/CanvasCore/Rust/src/lib.rs) kann
  auf demselben Thread ungefähr alle 150 ms eine Aktualisierung abfragen.
  Der Rückruf kann Status oder Fortschritt ändern und die aktuelle Ansicht
  beenden. Lange Arbeiten gehören in die zuständige Extension.
- Die anfragende Extension prüft zurückgegebene Kennungen und Werte erneut.
  Bei einer verbundenen Sitzung zählen die aktuell erteilten Berechtigungen.
  Eine Menüauswahl alleine erteilt keine Freigabe. Das gilt auch für das
  [Developer-Dashboard](Zusammenfassung/04-Dashboard.md).

## Was ist im Menü verfügbar?

`canvas.menuDefinitions` verweist im jeweiligen Descriptor auf eigene
Menüs. Ohne eigene Definition entscheidet die registrierte Funktion des
Moduls, ob ein lokaler Editor, eine Verwaltungsaktion oder ausschließlich
Modulinformationen bereitstehen. Die Sichtbarkeit im Explorer garantiert
keine Schreibaktion. Welche Module installiert sind, hängt vom Paket ab.

Der [Abdeckungstest](../Extensions/Core/CanvasCore/Tests/ExtensionExplorer.md)
findet 55 Extensions im Quellbaum. 18 deklarieren eigene Menüdateien mit
zusammen 36 Menüeinträgen. Für 37 baut der Explorer die Ansicht aus den
verfügbaren Funktionen und Metadaten auf. Ein Beispiel ist NovaAPIService.
Sein Descriptor verweist derzeit auf kein eigenes Menü. Die Datei eines
Beispielmenüs allein aktiviert keine Aktion.

[Bedienung, Plan und Netzkarte](CLIENT-MODI.md) · [DNS-Verwaltung](Zusammenfassung/01-DNS.md) · [Web-Dashboard und gemeinsame Aktionen](Zusammenfassung/Diagramme/12-developer-dashboard.svg)

## Prüfen

```bash
cargo test --locked --manifest-path Extensions/Core/CanvasCore/Rust/Cargo.toml
```

Die Rust-Tests prüfen die Oberfläche ohne Server. Für den Ablauf über die
Modulgrenze gibt es gesonderte Terminaltests mit gebautem Host und passenden
Extensions, darunter [Client und Plan](../Extensions/Core/CanvasCore/Tests/ClientMenuPty.py),
[Mesh mit lokalem Test-Gateway](../Extensions/Core/AegisCore/Tests/MeshClientPty.py)
und [DNS](../Extensions/Orchestrators/Networking/CoreDNSOrchestrator/Tests/CanvasSmoke.py).
Auf einem echten Mac bleiben Farben, Sondertasten und Wiederherstellung des
Terminals einzeln zu prüfen. Aus der Umstellung folgt keine gemessene Aussage
über einen Geschwindigkeitsvorteil.

[Ratatui](https://ratatui.rs/) · [Crossterm](https://docs.rs/crossterm/0.29.0/crossterm/)
