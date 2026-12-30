# Celestia Nova · Ratatui

Eine eigenständige Offline-Demo zum Vergleich mit CanvasCore. Das Menü, die Farben, die Braille-Grafik und die vier Ebenen orientieren sich am nativen Client. Die Daten sind eine Momentaufnahme der zwölf Erweiterungen und der Ubuntu-Vorlage mit 22 Diensten. Mesh zeigt sechs Beispiele.

## Start

Im fertigen Mac-Paket öffnet **Celestia Demo.command** die Demo in Terminal. Für den direkten Einstieg in die Karte im entpackten Ordner `./celestia-ratatui --plan` ausführen. `--mesh` öffnet die Netzwerkansicht.

Im Quellordner mit Rust 1.88 oder neuer und den Apple Command Line Tools `bash Demo.command` starten. Der erste Build lädt die durch Cargo.lock festgelegten Abhängigkeiten. Mit `cargo test --locked` laufen die lokalen Tests. CMake, Node, Celestia-Erweiterungen und Docker sind für diese Demo unnötig.

## Vergleichen

Für die gesamte Karte empfehlen sich 112 × 31 Zeichen und ein Terminal mit Truecolor und Braille-Zeichen. In Apple Terminal nutzt die Demo standardmäßig die 256-Farben-Palette, wenn Truecolor nicht gemeldet wird. Schmale Fenster wechseln auf eine Liste.

| Eingabe | Wirkung |
| --- | --- |
| `3`, dann `Enter` | Plan öffnen |
| `→ ↓ ↓` | Auth API auswählen |
| `Tab`, `Leertaste` | Karte oder Liste wechseln, direkte Verbindungen filtern |
| `/`, `Enter` | Suchen und Treffer übernehmen |
| `!` | Unvollständige Einträge zeigen |
| `Enter`, `↑ ↓`, `→`, `←` | Details öffnen, Verbindung wählen, folgen und zurückgehen |
| `?` oder `F1`, `F2` | Hilfe, Plan-Aktionen |
| `Esc`, `Ctrl+C` | Zurück, sofort beenden |

Die Demo liest keine persönlichen Pläne, meldet sich nirgends an und schreibt keine Einstellungen. Import, Validierung und Serveraktionen illustrieren die Oberfläche mit Beispieldaten. Für echte Pläne den nativen Client über `bash Celestia.command` im Projektstamm starten.
