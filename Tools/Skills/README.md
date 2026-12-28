# Chat Handoff für Codex

Mit [`$chat-handoff`](chat-handoff/SKILL.md) kannst du einen langen Chat als Projektübergabe speichern oder im nächsten Chat damit weiterarbeiten. Der Skill ist projektunabhängig. Nur der optionale ZIP-Export benötigt Python ab 3.9 und verwendet die Standardbibliothek.

## Lokal installieren

Entpacke `chat-handoff.zip` in den Ordner `skills` deines Codex-Profils. Alternativ kopiere aus diesem Repository den Ordner `Tools/Skills/chat-handoff` dorthin. Falls `CODEX_HOME` gesetzt ist, liegt der Zielordner unter `$CODEX_HOME/skills`. Die Standardpfade nach der Installation sind

- macOS und Linux — `~/.codex/skills/chat-handoff/SKILL.md`
- Windows — `%USERPROFILE%\.codex\skills\chat-handoff\SKILL.md`

Der Unterordner `chat-handoff` ist in der ZIP schon enthalten. Vor einer Aktualisierung eigene Anpassungen sichern. Öffne anschließend einen neuen Codex-Chat. Falls der Skill noch fehlt, starte Codex neu.

## Beispielaufrufe

> $chat-handoff Fasse unseren Stand für einen neuen Chat zusammen. Erstelle eine Übergabe mit Startprompt, getesteten Änderungen, offenen Punkten, allen relevanten Links und einer ZIP.

> $chat-handoff Aktualisiere die bestehende Übergabe. Gib mir nur die Links zu Markdown und ZIP.

> $chat-handoff Lies START-HIER.md im angehängten Archiv. Gleiche die Angaben mit dem aktuellen Checkout ab und zeige mir die nächste offene Aufgabe.

Im Projekt bleiben die ursprünglichen Dokumente maßgeblich. Eine Übergabe ist eine Momentaufnahme. Die ZIP enthält die gezielt verlinkten Dokumente und Diagramme. Wer am Code weiterarbeiten will, benötigt zusätzlich den passenden Checkout. Prüfe vor dem Weitergeben die enthaltenen Projektinformationen.

## Tests

Aus dem Wurzelverzeichnis des Repositorys prüft `python3 -B -m unittest discover -s Tools/Skills/tests` den ZIP-Export, verschobene Archive, fehlende Dateien und die Begrenzung auf den gewählten Projektordner.
