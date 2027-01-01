# Celestia Nova · Owner-Update 2.0.7

Das [Team-Dashboard in NovaVerse](https://epicnova.net/dashboard) zeigt unter **Netzwerkzugang** die zugewiesenen WireGuard-Geräte mit ihrer Tunneladresse. Die Einträge bleiben nach der Abholung und nach Ablauf einer Downloadfreigabe sichtbar. **Status prüfen** liest den aktuellen Stand. Eine Zuweisung sagt nichts darüber aus, ob der Tunnel gerade verbunden ist.

| Was du brauchst | Wo du es bekommst |
| --- | --- |
| Skripte für Windows, macOS und Linux | **Installationsskripte laden (ZIP)** im Team-Dashboard. Wiederholbar, auch ohne offene Profilfreigabe. |
| Ein persönliches Profil mit Zertifikat und Skripten | **VPN-Paket herunterladen** nach separater Freigabe durch die Netzwerkleitung. Einmalig, 30 Minuten ab Freigabe. |
| Das Owner-Update | Nur für den Owner-Mac. Die Datei enthält internen Quellcode. |

## 1 · Installation auf dem Owner-Mac starten

Sichere MariaDB, Owner-Konfiguration und Schlüssel. Prüfe die Wiederherstellung, pausiere Schreibzugriffe und Inbox-Jobs und halte die Provider-Konsole bereit. Das Update kann Container ersetzen und Migrationen ausführen. Die Wiederherstellung eines Containers macht Datenbankänderungen nicht rückgängig.

Speichere `Celestia-Nova-Owner-2.0.7.cnupdate` in Downloads. Verbinde den ursprünglichen Owner-Tunnel, stecke den registrierten YubiKey ein und aktualisiere den Client.

```bash
cd ~/Documents/CelestiaNova
git switch feature/mail-dns-keyforge
git pull --ff-only
shasum -a 256 "$HOME/Downloads/Celestia-Nova-Owner-2.0.7.cnupdate"
```

Der erwartete SHA-256-Wert ist `a0b0fe24ca23eb3bd80add786527fe03c008d668a2d525cf4fb88f23d98c46fb`. Bei Abweichung abbrechen. Bei Übereinstimmung den Assistenten starten.

```bash
bash Celestia.command --update "$HOME/Downloads/Celestia-Nova-Owner-2.0.7.cnupdate"
```

Prüfe das Zielnetz und bestätige das Wartungsfenster. Bestehende Geräte bleiben erhalten. Falls der Assistent einen fehlenden persönlichen VPN-Worker meldet, benötigst du **Persönliche Profile aktivieren** für die Geräteverwaltung. Das öffnet den WireGuard-Port UDP 51821. Die Skripte lassen sich auch bei deaktiviertem Worker abrufen.

Der Schritt `team-vpn` installiert die geschützte CDN-Veröffentlichung und den lokalen Lesedienst. Er prüft beide Abfragen im laufenden NovaVerse-Container. Nach erfolgreicher Abschlussprüfung die Jobs fortsetzen.

## 2 · Geräte und Download testen

Öffne das [Team-Dashboard](https://epicnova.net/dashboard) mit der Nova ID des Empfängers. Das Konto benötigt die beiden Berechtigungen `com.epicnova.permissions.novaverse.team-dashboard` und `com.epicnova.permissions.novaverse.vpn.download-assigned`. Bei geänderten Rollen einmal neu anmelden.

- Ein zugewiesenes Gerät gehört zum Empfängerkonto. Ein für dich selbst erzeugtes Gerät erscheint in deinem Konto. Der separate Owner-Tunnel bleibt privat.
- Die Website liest die Zuweisungen bei jedem Abruf aus dem aktuellen Geräteverzeichnis. Nach einem Widerruf verschwindet das Gerät bei **Status prüfen**. Ein nicht erreichbares Verzeichnis wird eigens gemeldet.
- **Installationsskripte laden (ZIP)** liefert `CelestiaVPN-Setup-2.0.7.zip`. Seine SHA-256-Prüfsumme ist `6803f51a9d628d4bad3bac3b0d65dc967f3f68d1637d216b50a1ed7c64f63ba4`. Der Abruf verbraucht keine persönliche Freigabe.
- Das Skript-ZIP enthält die drei Starter, `setup.py` und eine Anleitung. Für die Einrichtung müssen `CelestiaVPN.conf` und `CelestiaCA.crt` im selben privaten Ordner liegen. Das vollständige persönliche Paket enthält bereits alle Dateien.

## 3 · Eine vorhandene persönliche Datei freigeben

Nur bei Bedarf ausführen. Verwende die unveränderte Datei aus **VPN access**, die ausdrücklich der gewünschten Nova ID zugewiesen wurde. Ersetze den Beispielnamen durch den eigenen Dateinamen.

```bash
cd ~/Documents/CelestiaNova/Extensions/Orchestrators/CoreOrchestrator/Content/InfrastructureBoot/scripts
python3 publish_vpn.py "$HOME/Downloads/vpn-DEVICE.conf"
```

Prüfe die ausgegebene Konto-ID. Die neue Freigabe ersetzt ein eventuell noch offenes Angebot für dieses Konto. Übermittle **Handoff key**, die individuelle **ZIP SHA-256** und **CA SHA-256** über einen getrennten sicheren Kanal direkt an die verifizierte Person. Die Prüfsumme des persönlichen Pakets ist für jede Freigabe individuell. Teile niemals `owner.conf`, Zugangscodes oder private Schlüssel im Chat.

Das Teammitglied meldet sich auf dem vorgesehenen Gerät mit Nova ID an. Für die Abholung darf die Anmeldung höchstens zehn Minuten zurückliegen. Unter **Netzwerkzugang → Status prüfen** den Freigabeschlüssel eintragen und **VPN-Paket herunterladen** wählen. Das persönliche Paket wird lokal entschlüsselt. Nach Prüfung des Downloads und erfolgreichem Import die Kopie auf dem Übergaberechner sicher entfernen.

Bei bereits funktionierendem Tunnel ist keine neue Freigabe nötig. Fehlt die Datei und kann das Gerät nicht mehr eingerichtet werden, nur das betroffene Gerät widerrufen und ersetzen. Der Server speichert keinen wiederherstellbaren privaten Geräteschlüssel.

## 4 · Installation auf dem Teamgerät

Prüfe die richtige ZIP-Prüfsumme vor dem Entpacken. Installiere Python ab 3.9 und WireGuard. Die plattformspezifischen Voraussetzungen stehen in `README.txt`. Die Skripte ändern die Tunnelroute, die lokale Namensauflösung und den Zertifikatsspeicher. Bestätige den unabhängig geprüften Fingerabdruck der internen Stammzertifizierungsstelle nur auf freigegebenen Geräten.

| System | Start im entpackten Ordner | Trennen |
| --- | --- | --- |
| Windows | `Windows.cmd` als Administrator | `.\Windows.cmd disconnect` |
| macOS | `sh macOS.command` | `sh macOS.command disconnect` |
| Linux | `sh Linux.sh` | `sh Linux.sh disconnect` |

Öffne anschließend das [Netzwerk-Dashboard](https://dashboard.network.epicnova.net/network/). Die Route gilt nur für `10.77.240.1/32`. Der persönliche Tunnel ermöglicht Dashboard-HTTPS. Die Owner-Zugänge bleiben separat.

## 5 · Technische Prüfung

Das Team-Dashboard autorisiert jeden Abruf erneut bei der Auth API. Über den lokalen Unix-Socket `/run/secrets/team-vpn.sock` erhält NovaVerse entweder die gefilterte Geräteliste oder das geprüfte Skript-ZIP. Der Lesedienst hat keine Berechtigung zur Netzwerkkonfiguration. Die Website erhält keinen Docker-Socket und keinen Zugriff auf die WireGuard-Konfiguration.

Die Veröffentlichung registriert `cdn:Protected/novaverse/team/vpn/setup.zip` für `production/release`, Version `2.0.7`. In der Standardinstallation liegt sie unter `/etc/celestia-owner/storage/work/.runtime/cdn-publication`. Bei einem vorhandenen eigenen Katalog liegt sie daneben unter `cdn-team-vpn-2.0.7`. Der bestehende Index und dessen Pin bleiben unverändert. NovaVerse liest das geprüfte Objekt direkt aus der lokalen Veröffentlichung. Ein separater, bereits laufender CDN-Prozess lädt diesen zweiten Index nicht automatisch. Für die Teamseite ist keine öffentliche DNS- oder Cloudflare-Änderung nötig.

Die SHA-256-Prüfsumme des eigenständigen Index ist `66accffa11bab29571bffaaead49a7d354b99c3ea790d1175e29155273cdd7b8`. Sie gilt ausschließlich für diesen Index. Für einen separat betriebenen CDN-Dienst gilt die [Storage-Anleitung](https://github.com/Epic-Nova/CelestiaNova/blob/feature/mail-dns-keyforge/Docs/STORAGE-VPN.md).

Bei einer Fehlermeldung im Schritt `team-vpn` auf dem Ubuntu-Host prüfen.

```bash
sudo systemctl is-active celestia-vpn-team.socket
sudo journalctl -u celestia-vpn-team.socket -n 25 --no-pager
```

Auf dem Owner-Mac im Ordner `InfrastructureBoot/scripts` prüft `python3 enable_vpn.py --check` den persönlichen VPN-Worker. Teile nur die Statusmeldungen.
