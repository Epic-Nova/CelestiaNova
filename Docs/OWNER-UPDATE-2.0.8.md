# Celestia Nova · Owner-Update 2.0.8

## 1 · Auf dem Owner-Mac aktualisieren

Dieses Paket enthält interne Quellen. Bewahre es auf dem Owner-Mac auf. Sichere Datenbank, Konfiguration, Schlüssel und Peer-Daten. Prüfe die Wiederherstellung, pausiere Schreibzugriffe und Inbox-Jobs und halte die Provider-Konsole bereit. Das Update kann Container ersetzen und Migrationen ausführen.

Lade `Celestia-Nova-Owner-2.0.8.cnupdate` nach Downloads. Verbinde den ursprünglichen Owner-Tunnel, stecke den YubiKey ein und öffne das Terminal.

```bash
cd ~/Documents/CelestiaNova
git switch feature/mail-dns-keyforge
git pull --ff-only
shasum -a 256 "$HOME/Downloads/Celestia-Nova-Owner-2.0.8.cnupdate"
```

Der erwartete SHA-256-Wert ist `fda62acdda62bc45e55d29cb680545a561047aea2197b41e36e3fbdbffb57a8d`. Bei Abweichung abbrechen. Bei Übereinstimmung den Assistenten starten.

```bash
bash Celestia.command --update "$HOME/Downloads/Celestia-Nova-Owner-2.0.8.cnupdate"
```

Bestätige das Zielnetz und das Wartungsfenster. Falls der Assistent fragt, aktiviere persönliche VPN-Profile. Der Server benötigt UDP 51821 am Provider und Zugriff auf die Ubuntu-Paketquellen für `dnsmasq-base`. Der Resolver lauscht auf der privaten VPN-Adresse. Öffne dafür keine zusätzlichen öffentlichen Ports. Der Schritt `team-vpn` installiert die geschützte CDN-Version der Setup-Skripte.

Prüfe nach dem Update mit dem Owner-Tunnel auf dem Mac

```bash
python3 Extensions/Orchestrators/CoreOrchestrator/Content/InfrastructureBoot/scripts/enable_vpn.py --check
```

Wenn die Prüfung erfolgreich ist, nimm die Jobs wieder auf. Bei einem Fehler prüfe die fehlgeschlagene Etappe und die Sicherung. Bestehende Geräte und der ursprüngliche Owner-Tunnel bleiben erhalten.

## 2 · Bereits importiertes iPhone-Profil

Für persönliche Profile mit einer Adresse aus `10.77.241.0/24` und dem Serverport 51821 gilt der folgende Ablauf. Den separaten Owner-Tunnel unverändert lassen.

1. Öffne in WireGuard das Profil und tippe auf **Bearbeiten**. Trage unter **Schnittstelle → DNS-Server** nur `10.77.240.1` ein. Prüfe beim Peer, dass **Zulässige IPs** den Eintrag `10.77.240.1/32` enthält. Lasse Adresse, Endpunkt und Schlüssel unverändert.
2. Speichere und schalte den Tunnel aus und wieder ein. Prüfe, ob nach einem Seitenaufruf ein aktueller Handshake und empfangene Daten angezeigt werden. Bei aktivem Tunnel können auch andere DNS-Anfragen über den Netzwerkserver laufen.
3. Öffne in Safari das [NovaVerse-Team-Dashboard](https://epicnova.net/dashboard). Unter **Netzwerkzugang** kannst du die interne Stamm-CA herunterladen. Falls sie bereits installiert ist, vergleiche zuerst die Fingerabdrücke. Auf der vertrauenswürdigen Serverkonsole zeigt dieser Befehl den SHA-256-Fingerabdruck an.

```bash
sudo openssl x509 -in /etc/celestia-owner/trust/keyforge.crt -noout -fingerprint -sha256
```

4. Installiere nur die unabhängig verifizierte CA auf einem freigegebenen Gerät. Eine Stamm-CA kann auch andere Websites authentifizieren. Öffne **Einstellungen → Allgemein → VPN und Geräteverwaltung**, installiere das geladene Profil und aktiviere unter **Allgemein → Info → Zertifikatsvertrauenseinstellungen** das volle Vertrauen für die geprüfte CA.
5. Öffne [das Dashboard](https://dashboard.network.epicnova.net/network/auth/) in einem neuen Safari-Tab. Bei einer TLS-Warnung abbrechen und die CA, den Hostnamen und die Gültigkeit des Serverzertifikats prüfen.

## 3 · Neues Gerät anlegen

Wähle im [Portal](https://dashboard.network.epicnova.net/network/control/vpn/) **New VPN profile → Another account**. Trage die bestätigte Hauptadresse oder Konto-ID und einen eindeutigen Gerätenamen ein. Wähle **Download later → Create profile** und bestätige mit einem frischen Authenticator-Code. Der Eintrag bleibt bis zur Abholung auf **Pending**.

Die empfangende Person benötigt die Berechtigungen `com.epicnova.permissions.novaverse.team-dashboard` und `com.epicnova.permissions.novaverse.vpn.download-assigned`. Innerhalb von zehn Minuten nach der Nova-ID-Anmeldung auf dem Zielgerät unter **Netzwerkzugang → Profil abholen** die Datei speichern. Der Browser muss WebCrypto X25519 unterstützen. Nur der öffentliche Geräteschlüssel wird übertragen. Importiere die Datei in WireGuard. Die DNS-Einstellung ist bereits enthalten.

Für Windows, macOS und Linux die Setup-Skripte im Team-Dashboard separat herunterladen. Der SHA-256-Wert des ZIP ist `43d38a1f78c745f49c180c4b63c207700c659af7ed889caa35a45a2e832e7dfa`. Lege `CelestiaVPN.conf` und `CelestiaCA.crt` in den entpackten Ordner und folge der README. Die Desktop-Skripte verwenden einen lokalen Hosts-Eintrag.

**Download now** gibt die private Datei sofort im Portal aus. Bereits ausgegebene Profile lassen sich auf dem Server nicht erneut erzeugen. Falls die Datei verloren ging, widerrufe ausschließlich das betroffene Gerät und reserviere ein neues.

## 4 · Öffentliche und private Adresse prüfen

Der öffentliche DNS-Eintrag bleibt bei Cloudflare als **DNS only** auf der öffentlichen IPv4 des Gateways. Veröffentliche die private IP dort nicht. Die private Auflösung erfolgt im Tunnel. Der Gateway aktualisiert eine vorhandene Standard-Hinweisseite. Falls diese noch nicht eingerichtet wurde, folge `scripts/OWNER-DASHBOARD-NOTICE.md` in InfrastructureBoot.

Wenn Safari zunächst den öffentlichen Listener erreicht, prüft die Seite maximal dreimal den privaten Zugang ohne Cookies. Bei Erfolg lädt sie dieselbe URL erneut. Bei fehlendem Zugang zeigt sie die VPN-Hilfe. Nach einem DNS-Wechsel kann Safari noch die öffentliche Adresse zwischenspeichern. Öffne nach dem erneuten Verbinden einen neuen Tab und wähle gegebenenfalls **Erneut verbinden**. Die Seite kann WireGuard nicht selbst einschalten.
