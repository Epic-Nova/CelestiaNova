# Celestia Nova · Owner-Update 2.0.3

## Nach einem Abbruch bei NovaVerse

Für einen bestehenden Ubuntu-22.04-Owner mit registriertem Mac. Der korrigierte Client kann die unveränderte Datei aus 2.0.2 verwenden. Wer sie bereits hat, braucht keinen zweiten Download.

Ältere Installationen melden `CpuShares=0`, wenn beim Start keine CPU-Gewichtung angegeben wurde. Der Updater hat den Ersatzcontainer mit dem Planwert `1024` gestartet und anschließend mit `0` verglichen. Die Prüfung konnte dadurch nach einer erfolgreichen Migration abbrechen. Jetzt prüft der Updater genau den Wert, mit dem er den Container gestartet hat. Eine bereits gesetzte Gewichtung von 128 bis 8192 bleibt bestehen. Einen unerwarteten Wert verweigert er weiterhin.

Ein Eintrag `export` im alten Journal bezeichnet den letzten gemeldeten Build-Schritt. Er verrät weder die Ursache noch den Stand der Datenbank. Wenn ein Wechsel abgebrochen ist, kann wieder der alte Webcontainer laufen, obwohl Laravel bereits Migrationen verbucht hat. Das Wiederherstellen eines Containers macht keine Datenbankänderungen rückgängig.

1. Lass den bisherigen Owner-Arbeitsordner, das Journal und die Docker-Images bestehen. Beende keinen laufenden Migrationsjob. Prüfe, dass der bisherige Dienst läuft und kein anderer Updatevorgang aktiv ist. Halte die Provider-Konsole bereit.
2. Plane ein kurzes Wartungsfenster. Pausiere Schreibzugriffe und Inbox-Jobs und prüfe eine wiederherstellbare Sicherung von MariaDB, Owner-Dateien, KeyForge, Laravel-Schlüsseln und Client-Zugangsdaten. Bewahre die Sicherung vor dem ersten Versuch auf.
3. Aktiviere auf dem Mac das ursprüngliche Owner-VPN, stecke den registrierten YubiKey ein und starte im vertrauten Checkout den Assistenten.

```bash
cd ~/Documents/CelestiaNova
git switch feature/mail-dns-keyforge
git pull --ff-only
bash Celestia.command --update
```

4. Wähle im Dateidialog `Celestia-Nova-Owner-2.0.2.cnupdate` oder das neue `Celestia-Nova-Owner-2.0.3.cnupdate`. Mit der alten Datei prüft der Client die vollständige alte Prüfsumme, setzt im Arbeitsspeicher den korrigierten NovaVerse-Updater ein und prüft das vollständige Ergebnis gegen die Freigabe für 2.0.3. Die Originaldatei bleibt unverändert. Bei einem Paketfehler die originale 2.0.3-Datei verwenden und den Checkout prüfen.
5. Wähle **Mit Owner-Netz verbinden**. Prüfe bei **Wartung** die Domain, Umgebung und das Deployment. Die Anzeige muss `owner-2.0.3` und `85ffa83f0377acec` enthalten. Erst nach Bestätigung der Sicherung starten.
6. Nach einem 2.0.2-Abbruch bei `novaverse` übernimmt der Client die Bestätigungen für Portal und Auth API nur für denselben Host. Er prüft die aktiven Image-IDs und Quellrevisionen erneut. Stimmen sie, zeigt er bei beiden ein Häkchen. Die Menüprüfung `auth-menus` bleibt vorgesehen. Sie baut kein Auth-Image. Für NovaVerse prüft der Server separat das Archiv, das Build-Rezept und das gespeicherte Image. Erst danach kann er den Build überspringen.
7. Der Assistent kontrolliert Migrationen, Container, Nova ID und Inbox, aktualisiert anschließend Primary und konfigurierte Worker und prüft Gateway und Discovery. Erst nach erfolgreichem Abschluss die Jobs fortsetzen, neu anmelden und den Website-Login prüfen.

## Diagnose

Das neue Journal liegt auf dem Mac unter `~/.celestia-owner/update-85ffa83f0377acec.json`. Bei einem Abbruch enthalten `stage`, `phase` und `reason` den Dienst, Arbeitsschritt und Fehlercode. `rollback=started` meldet den Beginn einer Wiederherstellung. `rollback=container-restored` bestätigt den Start und die Bereitschaft des bisherigen Containers. Beides sagt nichts über die Rücknahme von Migrationen aus. Bei einem Migrationsfehler können zusätzlich die Migrationskennung und der SQLSTATE vorliegen. Für Support genügen diese Felder. Bewahre Zugangsdaten, PINs und Umgebungsdateien privat auf.

Der folgende Aufruf prüft die Website über den Owner-Zugang. Nach einem Rückwechsel sind `upgrade required` und `missing` für die neue Konfiguration möglich. Diese Befunde allein belegen keinen unabhängigen DNS- oder Login-Fehler.

```bash
python3 Extensions/Orchestrators/CoreOrchestrator/Content/InfrastructureBoot/scripts/upgrade_novaverse.py --check
```

## Paketstand

SHA-256 von `Celestia-Nova-Owner-2.0.3.cnupdate` ist `85ffa83f0377acecc0ae87a341291581cb2b812cc9ea55911bb28ccfa6d4e070`. Das Paket enthält privaten Quellcode. Bewahre es intern auf.

Die drei Anwendungsarchive, der Worker 2.0.1 und PulseCore für Traefik 2.0.2 sind bytegleich mit [Owner 2.0.2](OWNER-UPDATE-2.0.2.md). Die Anleitung zu Netzwerken und optionalen Komponenten dort gilt weiter. Für den separaten Export mit `owner_release.py --verify` verwendet der aktuelle Client ausschließlich die 2.0.3-Datei. Der direkte Wechsel mit einer 2.0.2-Datei steht im Update-Assistenten zur Verfügung.
