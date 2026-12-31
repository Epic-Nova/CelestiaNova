# Celestia Nova · Ratatui

Die farbige Offline-Demo zeigt eine Alternative zum Menü des nativen Clients. Der Planet wird direkt aus Terminalzeichen gezeichnet. Bei der Auswahl eines Menüpunkts ändern sich die Lichtfarben. Auf der Plan-Karte zeigen vier Ringe die Ebenen der Infrastruktur. Türkis führt zu benötigten Diensten, Rosa zu den Diensten, die vom ausgewählten Eintrag abhängen. Die Detailansicht beschreibt beide Richtungen auch in Worten.

## Auf dem Mac starten

Im fertigen Mac-Paket **Celestia Demo.command** öffnen. Das Universal Binary ist für Apple Silicon und Intel ab macOS 12 gebaut. Die Vorschau ist nicht von Apple notarisiert. Alternativ die Demo aus diesem Verzeichnis mit Rust ab 1.88 und den Apple Command Line Tools selbst bauen.

```sh
bash Demo.command
```

Beim ersten lokalen Build lädt Cargo die in `Cargo.lock` festgelegten Abhängigkeiten. Die Demo benötigt keine weiteren Laufzeitpakete, Spezialfonts oder Grafikprotokolle. Mit `cargo test --locked` laufen die lokalen Tests.

## Farben und Bewegung

Für die große Ansicht empfehlen sich 112 × 31 Zeichen. Bei wenig Platz wird die Karte zur Liste. Apple Terminal erhält standardmäßig 256 Farben. Terminals mit gemeldeter Truecolor-Unterstützung bekommen RGB. **C** schaltet die Palette um. **M** pausiert die Animation und setzt sie an derselben Stelle fort.

Für diese Farbvorführung bleibt die Palette auch bei gesetztem `NO_COLOR` aktiv. Mit `--color=never` startet die Demo explizit ohne Farbe. Weitere Werte sind `rgb`, `256` und `16`. Alle Optionen lassen sich kombinieren. Im entpackten Mac-Paket funktionieren zum Beispiel diese Aufrufe.

```sh
./celestia-ratatui --plan --color=256
./celestia-ratatui --mesh --still
```

## Ausprobieren

| Eingabe | Wirkung |
| --- | --- |
| `3`, dann `Enter` | Plan öffnen |
| `→ ↓ ↓` | Auth API auswählen |
| `Tab`, `Leertaste` | Zwischen Karte und Liste wechseln oder direkte Verbindungen filtern |
| `/`, dann `Enter` | Suchen und Treffer übernehmen |
| `!` | Unvollständige Einträge zeigen |
| `Enter`, `↑ ↓`, `→`, `←` | Details öffnen, Verbindung wählen, folgen und zurückgehen |
| `?` oder `F1`, `F2` | Hilfe oder Plan-Aktionen öffnen |
| `Esc`, `Ctrl+C` | Zurück oder sofort beenden |

Auch die Maus funktioniert. Über einen Menüpunkt fahren, zum Öffnen klicken und in der Karte eine Ebene oder einen Dienst auswählen.

Die zwölf Erweiterungen, 22 Dienste der Ubuntu-Vorlage und sechs Mesh-Einträge sind Beispieldaten. Die Demo liest keine persönlichen Pläne, meldet sich nirgends an und speichert keine Einstellungen. Import, Validierung und Serveraktionen illustrieren den Ablauf. Für echte Pläne den nativen Client über `bash Celestia.command` im Projektstamm starten.

## Gestaltung

Aus der [Ratatui-Community](https://github.com/ratatui/awesome-ratatui) dienten [bottom](https://github.com/ClementTsang/bottom) und [Trippy](https://github.com/fujiapple852/trippy) als Referenzen für dichte Übersichten, [GitUI](https://github.com/gitui-org/gitui) für die Fokusführung und [TachyonFX](https://github.com/ratatui/tachyonfx) für Bewegung im Terminal. Planet und Karte sind eigene Renderer. Die Demo verwendet weiterhin nur Ratatui und Crossterm als direkte Abhängigkeiten.
