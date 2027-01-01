# Celestia Nova · Owner-Update 2.0.5

Dieses Paket verbindet die Nova-ID-Anmeldung auf epicnova.net mit dem Team-Dashboard. Ein eingeladenes Teammitglied kann dort ein persönlich zugewiesenes WireGuard-Profil abholen, bevor es das private Netzwerk-Dashboard zum ersten Mal öffnet. Das Paket enthält internen Quellcode. Behalte die Datei auf dem Owner-Mac. Teammitglieder erhalten ausschließlich ihr eigenes verschlüsseltes Gerätepaket.

## 1 · Update auf dem Mac

Plane ein Wartungsfenster. Pausiere Schreibzugriffe und Inbox-Jobs und prüfe eine wiederherstellbare Sicherung von MariaDB, Owner-Konfiguration, Zugangsdaten und Schlüsseln. Ein Container-Rollback setzt Datenbankmigrationen nicht zurück. Verbinde den ursprünglichen Owner-Tunnel, stecke den registrierten YubiKey ein und halte die Provider-Konsole bereit.

Speichere `Celestia-Nova-Owner-2.0.5.cnupdate` in Downloads. Vergleiche die SHA-256-Prüfsumme mit `2fb2cdc0ad413324f9f18408d100fdee13886b817ac2ff509feb201b55267ed2`.

```bash
cd ~/Documents/CelestiaNova
git switch feature/mail-dns-keyforge
git pull --ff-only
shasum -a 256 "$HOME/Downloads/Celestia-Nova-Owner-2.0.5.cnupdate"
bash Celestia.command --update "$HOME/Downloads/Celestia-Nova-Owner-2.0.5.cnupdate"
```

Der Assistent prüft das Paket vor dem Verbindungsaufbau. Kontrolliere Ziel, Umgebung und Deployment. Wenn der Worker für persönliche VPN-Profile fehlt, wähle **Persönliche Profile aktivieren**. Das richtet eine separate WireGuard-Schnittstelle mit Firewall-Regeln ein. Erlaube im Provider-Netz für diese Schnittstelle eingehend UDP 51821. Der Owner-Tunnel bleibt separat. Bestätige den angezeigten Plan erst nach der Sicherung. Bei einem Abbruch steht der letzte Schritt in `~/.celestia-owner/update-2fb2cdc0ad413324.json`. Prüfe den Zustand des Servers und der Datenbank vor dem erneuten Öffnen derselben Datei.

## 2 · Anmeldemethoden und VPN prüfen

Im Repository auf dem Mac ausführen. Die folgenden Python-Befehle verwenden dieses Skriptverzeichnis.

```bash
cd Extensions/Orchestrators/CoreOrchestrator/Content/InfrastructureBoot/scripts
python3 upgrade_auth.py --check-2fa
python3 enable_vpn.py --check
```

Bei fehlendem Eintrag schaltet das Update die Einrichtung per Authenticator frei. Eine explizite Deaktivierung bleibt bestehen. Nur bei `Portal Authenticator enrollment: disabled` und gewollter Freigabe den folgenden Befehl ausführen. Er startet die Auth API mit demselben Image und angepasster Einstellung neu.

```bash
python3 upgrade_auth.py --enable-2fa
```

Bei einer Meldung zu Provider, QR-Unterstützung, Schlüssel oder Passwort-Richtlinie zuerst die genannte Voraussetzung beheben. Melde dich anschließend im Portal ab und neu an. Öffne [Nova ID → Kontoeinstellungen](https://dashboard.network.epicnova.net/network/settings/?account-settings=open) und wähle unter **Sign-in methods** bei **Authenticator app** die Aktion **Set up**. Das graue **Available** ist eine Statusanzeige. Bestätige dein Nova-ID-Passwort, scanne den QR-Code in deiner Authenticator-App und bestätige einen neuen sechsstelligen Code. QR-Code, PIN und Einmalcodes bleiben privat.

Fehlt nur der optionale Worker, richte ihn mit `python3 enable_vpn.py` ein und wiederhole die Prüfung. Für die Zuweisung eines Geräts benötigt der ausstellende Admin einen eingerichteten Authenticator.

## 3 · Wer darf ins Team-Dashboard?

Die Auth API legt mit der Migration zwei getrennte Berechtigungen an.

| Berechtigung | Wirkung |
| --- | --- |
| `com.epicnova.permissions.novaverse.team-dashboard` | Öffnet den Team-Arbeitsbereich und die Team-Check-ins. |
| `com.epicnova.permissions.novaverse.vpn.download-assigned` | Erlaubt zusammen mit dem Teamzugang die Abholung eines persönlich zugewiesenen Profils nach frischer Nova-ID-Anmeldung. |

Beide Rechte gehen bei der ersten Anlage an folgende 17 interne Rollen mit dem Präfix `com.epicnova.roles.`.

| Bereich | Rollen |
| --- | --- |
| Team und Leitung | `admin`, `network-administrator`, `employee`, `lead-developer`, `release-manager`, `support` |
| Betrieb | `network-operator`, `infrastructure-administrator`, `deployment-manager`, `monitoring-operator` |
| Sicherheit | `security-administrator`, `vpn-administrator`, `keyforge-administrator` |
| Dienste | `storage-administrator`, `cdn-manager`, `dns-administrator`, `mail-administrator` |

`developer`, `trusted-developer`, `auditor`, `partner` und `contractor` bleiben ohne automatische Freigabe. Bei internen Entwicklern kann zusätzlich die Rolle `employee` zugewiesen werden. Wiederholtes Seeding erhält entzogene Rechte. Bestehende lokale Freigaben für den Arbeitsbereich bleiben gültig. Für den Download prüft NovaVerse immer beide Auth-Rechte. Team-Inbox, private Portalaktionen, Geräteausstellung und Adminrechte behalten ihre eigenen Zugriffsprüfungen.

## 4 · Ein Teammitglied einladen und ein Gerät zuweisen

1. Im privaten Portal unter **Auth API → Invitations** die E-Mail-Adresse und passende Rolle hinterlegen. Den zehnstelligen Aktivierungscode vertraulich übergeben.
2. Das Teammitglied öffnet auf [epicnova.net](https://epicnova.net/login#activate) **Du hast einen Aktivierungscode?**, verwendet die eingeladene Adresse, setzt sein Passwort und meldet sich anschließend mit Nova ID an. Das gilt für Einladungen. Die erste Aktivierung des Netzwerk-Owners bleibt im privaten Portal.
3. Der Owner öffnet [VPN access](https://dashboard.network.epicnova.net/network/control/vpn/) und wählt **New VPN profile → Another account**. Verifizierte E-Mail oder Account-UUID und einen eindeutigen Gerätenamen eintragen. Mit einem frischen sechsstelligen Code des ausstellenden Admins bestätigen. Die einmalig gelieferte Datei privat speichern und den angezeigten Empfänger prüfen.
4. Auf dem Mac die soeben erhaltene `vpn-….conf` angeben. Den Dateinamen unten ersetzen. Der Ubuntu-Owner benötigt `python3-cryptography`.

```bash
python3 publish_vpn.py "$HOME/Downloads/vpn-GERAETEID.conf"
```

Der Befehl prüft über die bestehende Owner-Verbindung die aktive Peer-Zuordnung und bestätigt die Empfänger-UUID. Er akzeptiert nur ein unverändertes, ausdrücklich zugewiesenes Profil. Die persönliche Owner-Datei `owner.conf` ist ausgeschlossen. Eine neue Freigabe ersetzt das offene Angebot für dieses Konto.

5. Prüfe die UUID. Übermittle **Handoff key**, **ZIP SHA-256** und **CA SHA-256** direkt an die verifizierte Person über einen separaten vertrauenswürdigen Kanal. Weder die Konfiguration noch den Schlüssel in Tickets oder Team-Chats ablegen.
6. Das Teammitglied öffnet auf dem Zielgerät [Team-Dashboard → Netzwerkzugang](https://epicnova.net/dashboard). Die Anmeldung muss jünger als zehn Minuten sein. Gegebenenfalls abmelden und erneut mit Nova ID anmelden. Den Freigabeschlüssel einfügen und **VPN-Paket herunterladen** wählen. Das Angebot gilt 30 Minuten und kann einmal abgerufen werden. Der Browser entschlüsselt die Datei lokal. Bei einem abgebrochenen Download zuerst den Downloadordner prüfen, dann ggf. erneut freigeben.

## 5 · Auf dem Zielgerät installieren

Prüfe **vor dem Ausführen** die SHA-256-Prüfsumme von `CelestiaVPN.zip`. Unter Windows verwende `Get-FileHash -Algorithm SHA256 .\CelestiaVPN.zip`, unter macOS `shasum -a 256 CelestiaVPN.zip`, unter Linux `sha256sum CelestiaVPN.zip`. Nur bei Übereinstimmung in einen privaten Ordner entpacken. Python 3.9 oder neuer und WireGuard werden vorausgesetzt. Trenne andere Tunnel zum selben Ziel.

| System | Voraussetzung | Start im entpackten Ordner | Trennen |
| --- | --- | --- | --- |
| Windows | WireGuard für Windows, Python mit `py` | `Windows.cmd` als Administrator | `.\Windows.cmd disconnect` als Administrator |
| macOS | `brew install python wireguard-tools wireguard-go` | `sh macOS.command` | `sh macOS.command disconnect` |
| Ubuntu | `sudo apt install python3 wireguard-tools ca-certificates` | `sh Linux.sh` | `sh Linux.sh disconnect` |

Füge den unabhängigen **CA SHA-256**-Fingerabdruck ein. Das Skript richtet nur die Route `10.77.240.1/32` und einen markierten Hosts-Eintrag für `dashboard.network.epicnova.net` ein. Es prüft die private HTTPS-Verbindung, bevor es die CA als systemweit vertrauenswürdig installiert. Ein Systemzertifikat kann auch für andere Websites Vertrauen herstellen. Nur auf autorisierten Geräten installieren. Im Browser [das Netzwerk-Dashboard öffnen](https://dashboard.network.epicnova.net/network/control/).

Nutze zum Trennen den jeweiligen Befehl, damit auch der Hosts-Eintrag entfernt wird. Profil und Systemzertifikat bleiben installiert. Bei Verlust, Austritt oder versehentlicher Weitergabe im Portal **Revoke device** ausführen. Ein Rollenentzug sperrt neue Downloads, beendet aber keinen bestehenden WireGuard-Tunnel. Geschützte Übertragungskopien nach erfolgreicher Installation entfernen. Für die CA-Entfernung die Hinweise in `README.txt` im Gerätepaket beachten.

## 6 · Öffentliche VPN-Hinweisseite in Cloudflare

Diesen Schritt brauchst du nur, wenn Besucher außerhalb des VPN die Hinweisseite erhalten sollen. Über das Owner-VPN im Skriptverzeichnis zuerst den öffentlichen Listener mit eigener Zertifikatsprüfung einrichten.

```bash
python3 cloudflare_tls.py --dashboard
```

Der Cloudflare-Token braucht **Zone Read** und **DNS Edit** ausschließlich für die zuständige Zone. Gib ihn nur in der versteckten Abfrage ein. Teste anschließend mit der echten öffentlichen IPv4 des Owners anstelle von `PUBLIC_IPV4`.

```bash
curl -sS --noproxy '*' --resolve 'dashboard.network.epicnova.net:443:PUBLIC_IPV4' -D - -o /dev/null https://dashboard.network.epicnova.net/network/auth/
```

Erwartet werden **HTTP 403** und `X-Nova-Error: vpn_profile_required`. Erst dann in der Zone `epicnova.net` einen **A**-Eintrag mit Name `dashboard.network` und der öffentlichen Owner-IPv4 anlegen. **DNS only** wählen. Dafür sind weder ein NS-Wechsel noch ein AAAA-Eintrag noch ein URL-Pfad im DNS nötig. Die private IP `10.77.240.1` bleibt ausschließlich im VPN. Von einem Gerät außerhalb des VPN ohne lokale Zuordnung erneut prüfen. Der öffentliche Listener zeigt nur den Hinweis und begrenzt die Anfragerate.
