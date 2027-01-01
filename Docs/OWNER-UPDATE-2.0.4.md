# Celestia Nova · Owner-Update 2.0.4

## Gateway-Berichte für NovaVerse

Die Seite [Celestia Gateway](https://epicnova.net/status/celestia-gateway) zeigt den Zustand der privaten HTTPS-Verbindung von NovaVerse zum Rust-Gateway. Die Prüfung erwartet HTTP 200 und die Bereitschaftsantwort der Gateway-API unter `/gateway/v1/status`. Sie misst die Dauer der HTTPS-Anfrage. Sie macht keine Aussage über die Antwortzeiten aller Kunden, die Erreichbarkeit aller dahinterliegenden Dienste oder den öffentlichen Cloudflare-Pfad.

Supervisor startet den Reporter im NovaVerse-Container. Zwischen den Prüfungen wartet er 30 Sekunden. Die letzten 60 Prüfungen stehen in der Detailansicht, ältere Messungen lassen sich für bis zu 30 Tage nachladen. Eine fehlgeschlagene Prüfung erscheint als Ausfall ohne neuen Latenzwert. Bleiben die Berichte länger als 90 Sekunden aus, gilt der letzte Wert als veraltet. Manuelle Statusvorgaben bleiben erhalten. Es gibt keine nachträglich erzeugten Messdaten.

## Nur NovaVerse aktualisieren

Für eine bestehende Einrichtung mit der Auth API aus Owner 2.0.2 oder 2.0.3. Prüfe vor dem Wechsel, dass dein Backup von Datenbanken und Owner-Konfiguration wiederherstellbar ist. Plane ein kurzes Wartungsfenster und pausiere Schreibzugriffe und Inbox-Jobs. Verbinde auf dem Mac das Owner-VPN und stecke den registrierten YubiKey ein. Der Mac benötigt Lesezugriff auf das private NovaVerse-Repository.

```bash
cd ~/Documents/CelestiaNova
git switch feature/mail-dns-keyforge
git pull --ff-only
cd Extensions/Orchestrators/CoreOrchestrator/Content/InfrastructureBoot/scripts
python3 upgrade_novaverse.py --apply
```

Der Server baut das neue Website-Image, führt die Migrationen aus und wechselt den Container. Die bestehenden Team-Freigaben werden übernommen. Wenn die Auth-Version abweicht, verwende den vollständigen Paketweg. Ein Rückwechsel des Containers setzt Datenbankmigrationen nicht zurück.

## Vollständiges Paket

Als Alternative zum Einzelupdate öffnest du das neue Paket auf dem Mac. Die früheren Paketdateien enthalten den Gateway-Reporter noch nicht. Halte auch bei diesem Vorgehen ein geprüftes Backup und ein Wartungsfenster bereit.

```bash
cd ~/Documents/CelestiaNova
git switch feature/mail-dns-keyforge
git pull --ff-only
bash Celestia.command --update
```

Wähle `Celestia-Nova-Owner-2.0.4.cnupdate`, verbinde dich mit dem Owner und prüfe Netzwerk, Domain, Umgebung und Deployment. Bestätige erst dann das Update. Der Assistent aktualisiert neben NovaVerse auch die Primary-Steuerung und konfigurierte Worker. Portal und Auth API können ihre Images behalten, wenn das lokale Journal aus 2.0.2 oder 2.0.3 den Abschluss oder einen Abbruch bei NovaVerse dokumentiert und Host, Git-Stand und laufende Image-ID übereinstimmen.

Das Paket enthält privaten Quellcode. Bewahre es intern auf. Die SHA-256-Prüfsumme ist `c684d2b0bacaa9c78ebd0453ed4bc1a39969174f1828de8407b95f925b3cbfe4`. Der Assistent schreibt sein Journal unter `~/.celestia-owner/update-c684d2b0bacaa9c7.json`.

## Prüfung nach dem Update

Warte etwa eine Minute und lade die [Statusseite](https://epicnova.net/status/celestia-gateway) neu. Für eine Diagnose kannst du auf dem Mac im Ordner `InfrastructureBoot/scripts` den folgenden Befehl ausführen.

```bash
python3 repair_portal.py --check-services
```

- **Live Gateway HTTPS** zeigt das Ergebnis einer neuen Prüfung. Diese Diagnose speichert keine Messung.
- **Last saved Gateway report** zeigt die letzte gespeicherte Messung mit Zeitstempel und Aktualität.
- **Recent history samples** zählt bis zu 60 Einträge aus der Verlaufstabelle. Der Zähler sollte zu Beginn steigen. Danach zeigt der fortschreitende Zeitstempel den Betrieb an.

Wenn die Live-Prüfung erfolgreich ist und der Zeitstempel stehen bleibt, prüfe den Supervisor-Prozess `gateway-status` und die Verbindung zu `NovaverseStatus`. Wenn die Live-Prüfung selbst scheitert, kontrolliere das private Netzwerk und die Vertrauenskette im Container. Der Reporter ruft den Gateway unter `172.30.240.17` mit dem TLS-Namen `auth.api.epicnova.net` auf. Die getrennte Nova-ID-Zuordnung bleibt unverändert. Es werden weder öffentliche DNS-Änderungen noch zusätzliche API-Schlüssel benötigt.

Direkt auf dem Ubuntu-Host ist die gleiche lesende Prüfung möglich.

```bash
sudo docker exec --user www-data cn-owner-novaverse php artisan status:report-gateway --check
```
