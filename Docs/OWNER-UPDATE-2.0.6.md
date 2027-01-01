# Celestia Nova · Owner-Update 2.0.6

Das Update verbindet die Freigabe im Developer Portal mit der aktuellen Nova-ID-Sitzung. Es verhindert, dass der Browser ein bereits ausgestelltes WireGuard-Profil beim Ablauf der Freigabe verwirft. Das Paket enthält internen Quellcode. Behalte es auf dem Owner-Mac.

## 1 · Auf dem Mac aktualisieren

Plane ein Wartungsfenster. Pausiere Schreibzugriffe und Inbox-Jobs und prüfe eine wiederherstellbare Sicherung von MariaDB, Owner-Konfiguration, Zugangsdaten und Schlüsseln. Der Assistent kann Container neu bauen und ausstehende Migrationen ausführen. Ein Container-Rollback setzt diese Migrationen nicht zurück.

Verbinde den ursprünglichen Owner-Tunnel, stecke den registrierten YubiKey ein und halte die Provider-Konsole bereit. Speichere `Celestia-Nova-Owner-2.0.6.cnupdate` in Downloads. Führe im Terminal Folgendes aus.

```bash
cd ~/Documents/CelestiaNova
git switch feature/mail-dns-keyforge
git pull --ff-only
shasum -a 256 "$HOME/Downloads/Celestia-Nova-Owner-2.0.6.cnupdate"
```

Der SHA-256-Wert muss mit `37820ffdd86a638099b7afd83705d053e390b871f6a741b0558e787c4d12196a` übereinstimmen. Starte dann den Assistenten.

```bash
bash Celestia.command --update "$HOME/Downloads/Celestia-Nova-Owner-2.0.6.cnupdate"
```

Prüfe das Zielnetz und den Wartungsplan. Falls der persönliche VPN-Worker fehlt, wähle **Persönliche Profile aktivieren**. Das richtet eine separate WireGuard-Schnittstelle ein und ändert die Firewall. Für Verbindungen von außen muss der Provider UDP 51821 zum Server zulassen. Der Owner-Tunnel bleibt separat.

Aktualisiere Portal und Auth API zusammen. Warte auf die abschließende Dienstprüfung. Bei einem Abbruch steht der letzte Schritt in `~/.celestia-owner/update-37820ffdd86a6380.json`. Prüfe Server und Datenbank vor einem erneuten Start mit derselben Datei.

## 2 · Freigabe im Portal

Lade das Portal nach dem Update neu. Melde dich bei Bedarf erneut mit Nova ID an. Öffne [VPN access](https://dashboard.network.epicnova.net/network/control/vpn/) und wähle **Connect to Celestia**. Bestätige nur eine Verbindung, die du selbst gestartet hast.

- **Stay connected for one hour** ist im eigenen Netz bei geeigneten Nova-ID-Sitzungen vorausgewählt. Die Stunde beginnt mit deiner Freigabe und verlängert sich durch Benutzung nicht. Auf einem gemeinsam verwendeten Gerät kannst du den Schalter für eine fünfminütige Freigabe ausschalten.
- Das Portal erneuert kurze Zugriffstokens bei Bedarf. Abmeldung, **Disconnect** und ein Netzwechsel beenden die Freigabe. Für fremde Netze oder Sitzungen ohne erneuerbare Anmeldung gilt weiterhin die kurze Freigabe.
- Wenn das Umschalten fehlt, prüfe, ob beide Dienste aktualisiert wurden und du im eigenen Netz bist. Eine bereits laufende Freigabe bleibt auf ihre ursprüngliche Dauer begrenzt.

## 3 · Fehlenden Download prüfen und Profil ausstellen

1. Aktualisiere die Geräteliste. Prüfe, ob der frühere Versuch das Gerät bereits angelegt hat. Suche auch im Downloadordner des Browsers nach der zugehörigen Datei `vpn-*.conf`.
2. Falls das Gerät angelegt wurde und die Datei verloren ging, widerrufe **nur dieses Profil** mit **Revoke device**. Der Server speichert den privaten Geräteschlüssel nicht. Lasse den ursprünglichen Owner-Zugang unangetastet.
3. Lege das Gerät an. Wähle den Empfänger und gib einen neuen sechsstelligen Code aus **deinem Nova-ID-Authenticator** ein. Warte nach einer Anmeldung auf den nächsten Code. Verwende dafür weder die YubiKey-PIN noch einen Aktivierungscode.
4. Wähle **Create and download .conf** genau einmal. Importiere die private Datei auf dem vorgesehenen Gerät. Die Freigabe kann während des Downloads enden. Prüfe dann zuerst, ob der Download abgeschlossen wurde. Eine abgelehnte Anfrage wird nicht automatisch wiederholt.

Bei einem weiteren Fehler liefern diese Prüfungen auf dem Owner-Mac den Status des Authenticators und des persönlichen VPN-Workers.

```bash
cd ~/Documents/CelestiaNova/Extensions/Orchestrators/CoreOrchestrator/Content/InfrastructureBoot/scripts
python3 upgrade_auth.py --check-2fa
python3 enable_vpn.py --check
```

Teile nur die Statuszeilen. Behalte PIN, Einmalcodes, private Schlüssel, Konfigurationsdateien und Sitzungstokens für dich. Für ein anderes Teammitglied gilt weiterhin die [Anleitung zur verschlüsselten Übergabe über NovaVerse](https://github.com/Epic-Nova/CelestiaNova/blob/feature/mail-dns-keyforge/Docs/OWNER-UPDATE-2.0.5.md).
