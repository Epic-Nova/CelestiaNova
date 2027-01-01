# Celestia Nova auf dem Mac · ein Ubuntu-Server

🔐 [Erstanmeldung, Admin-Rolle und DNS-Umzug](FIRST-LOGIN.md) · Plan zeigt den Einmalcode nach der Installation. VPN-Downloads benötigen den separaten KeyForge-Dienst.

Der [Build-Befehl](../../../../../Celestia.command) kompiliert Celestia Nova, NovaCore und die zwölf benötigten Erweiterungen für die Architektur des Macs. CanvasCore zeigt das lokale Terminalmenü. CoreOrchestrator verwendet die mitgelieferten Node.js- und Python-Werkzeuge für die Planprüfung und den Serverzugriff. Git und SSH laufen auf dem Mac. Ubuntu 22.04 LTS baut die Container für die Prozessorarchitektur des Servers. Der Mac benötigt kein Docker und kein Tk.

**Stand** · Die lokale Planung, Git-Abrufe, Zugriffsprüfungen und Teile der Serverkonfiguration wurden im Linux-Labor geprüft. Die Abnahme mit echtem Mac, YubiKey und produktiven Images steht aus. Die Einrichtung ist für einen leeren Ubuntu-Server mit unabhängiger Provider-Konsole vorgesehen. Eine bereits abgeschlossene Erstinstallation wird nicht wiederholt.

## 1. Bauen und Plan öffnen

Quellpaket vollständig entpacken und im Ordner mit der obersten `Celestia.command` ein Terminal öffnen. Voraussetzung sind die [Apple Command Line Tools](https://developer.apple.com/xcode/resources/) und [Homebrew](https://brew.sh/). Bei fehlenden Apple-Werkzeugen zuerst `xcode-select --install` abschließen. Für Apple Silicon ein natives Terminal verwenden.

```bash
bash Celestia.command
```

Der Starter prüft das SDK und den Linker zuerst mit einem C- und einem C++17-Programm. Er nutzt bevorzugt die aktive Apple-Entwicklungsumgebung und ein ausdrücklich gesetztes `SDKROOT`. Bei einem Fehler prüft er weitere installierte macOS-SDKs, die Command Line Tools und Xcode unter `/Applications`. Für jede passende Kombination aus Compiler und SDK wird ein eigener CMake-Build unter `Intermediate/client-Darwin-<Architektur>/` verwendet. Die systemweite Xcode-Auswahl und die SDK-Dateien bleiben unverändert.

**Falls `ld: tapi error` mit `arm64e.x1` erscheint**, kann der Linker die Architekturangabe in einer SDK-Datei nicht lesen. Wenn danach eine Zeile mit **macOS SDK** und dem gewählten Pfad erscheint, hat der Starter eine funktionierende Alternative gefunden. Scheitern alle Versuche, unter **Systemeinstellungen → Allgemein → Softwareupdate** die Command Line Tools aktualisieren oder ein kompatibles Xcode installieren und den Befehl wiederholen. Ein separat installiertes Xcode lässt sich für einen einzelnen Lauf mit `DEVELOPER_DIR="/Pfad/zu/Xcode.app/Contents/Developer" bash Celestia.command` auswählen.

Der erste Lauf installiert über Homebrew fehlende Pakete für CMake, Ninja, OpenSSL 3, Node, Python, OpenSSH, WireGuard und bei Bedarf Rust mit Cargo. Eine vorhandene Rust-Installation muss mindestens Version 1.88 haben (`rustc --version`). CMake lädt cpptrace mit festgelegter SHA-256-Prüfsumme. Cargo baut die Ratatui-Oberfläche mit den Versionen aus `Cargo.lock`. Bei einem Wechsel auf die neue Menü-Schnittstelle Host und Extensions gemeinsam neu bauen. Der Befehl erzeugt einen lokalen Production-Build, prüft den Beispielplan mit der kompilierten Anwendung und öffnet das Hauptmenü. Die Ausführung mit `--build-only` endet nach der Prüfung und zeigt den Binärpfad. Weitere Aufrufe verwenden den vorhandenen Build. Wird der Quellordner verschoben, für einen neuen Build ein frisch entpacktes Quellpaket verwenden.

**Node.js und Homebrew** · Der Starter führt eine kurze JavaScript-Prüfung aus. Er prüft zuerst die Homebrew-Installationen `node@24`, `node@22` und `node`, danach weitere absolute Verzeichnisse im Suchpfad. Nur ein startfähiges Node.js ab Version 22 wird für den Build und die Planprüfung ausgewählt. Falls keine dieser Versionen funktioniert und `node@24` fehlt, installiert Homebrew diese Version zusätzlich. Die Auswahl gilt für diesen Aufruf und seine Kindprozesse.

Bei `dyld: Library not loaded` mit einem Namen wie `libllhttp.9.4.dylib` kann Node eine benötigte Bibliothek nicht laden. Erscheint danach eine Zeile mit der gewählten Node.js-Version und ihrem Pfad, läuft Celestia mit dieser Installation weiter. Ist auch `node@24` beschädigt, hilft `brew update && brew reinstall node@24`. Keine Bibliotheken umbenennen oder auf eine andere Version verlinken.

### Build und Menüs prüfen

| Befehl im Projektordner | Ergebnis |
|---|---|
| `bash Celestia.command --check` | Prüft die Werkzeugauswahl, mögliche Namenskonflikte mit Apple-Headern und die CMake-Abhängigkeiten. Kompiliert und linkt den TLS-Prüfcode, ohne ihn zu starten. |
| `bash Celestia.command --test` | Baut zusätzlich den Client, prüft den Beispielplan und bedient eine isolierte Installation per Pseudoterminal. Der Lauf verwendet Testdaten und bricht vor SSH ab. |
| `bash Celestia.command` | Prüft auf macOS bei jedem Build auch die TLS-Verknüpfung, baut den Client und öffnet das [Menü](../../../../../Docs/CLIENT-MODI.md#navigation). |

Bei fehlenden `_Sec…`- oder `_CF…`-Symbolen beim Linken von `NovaHttpTransportService` den Quellstand aktualisieren und `--check` wiederholen. Die gemeinsame [TLS-Konfiguration](../../../../../Source/ServiceThirdParty/HttpTls.cmake) bindet Security und CoreFoundation direkt an die Verbraucher von cpp-httplib. Unter Linux prüft der Test die generierten Apple-Linkbefehle und linkt die lokale OpenSSL-Variante. Nur ein macOS-Lauf prüft die echten Apple-Frameworks.

### Plan importieren

Die [Karte in Plan](../../../../../Docs/CLIENT-MODI.md#karte-und-liste) zeigt beim ersten Start die Ubuntu-Vorlage. Eingabe öffnet Details. **Import example** legt die Arbeitskopie direkt an. Für eine eigene Datei die folgenden Schritte verwenden. Die Schaltfläche **Controls** funktioniert auch ohne Funktionstasten. Auf dem Mac kann für F2 die Fn-Taste erforderlich sein.

1. Im unverbundenen Client **Plan → F2 → Import .infraboot** wählen. Im Dateidialog [ubuntu22-owner.infraboot](examples/ubuntu22-owner.infraboot) oder einen eigenen Ubuntu-22.04-Plan mit Katalog `owner` wählen. Alternativ in **Plan file** einen neuen absoluten Quellpfad eintragen und importieren. So funktioniert der Import auch ohne Dateidialog und unter Linux. Der Dateipfad bleibt lokal.
2. Celestia übernimmt den Plan als `~/.celestia-owner/owner.infraboot` mit Modus 0600. Bestehende Änderungen bleiben erhalten. Bei einem neuen Aufruf wird der Entwurf vorausgewählt. Für einen zweiten Server unter **Workspace** einen eigenen absoluten Pfad angeben. Ein leeres Verzeichnis mit Modus 0700 und ohne symbolische Links verwenden. Der Vorgabepfad lässt sich mit `INFRA_CELESTIA_WORKSPACE` ändern.
3. **Edit services** öffnet die Einstellungen aller Dienste. Unter **Service** mit den Pfeiltasten den Dienst wählen. **Missing** zeigt noch fehlende Pflichtangaben an. Mit Enter zu den Einstellungen und mit Tab zwischen Feldern wechseln. **Save draft** schreibt nur die private Kopie. **Validate plan** prüft Struktur, Version, Katalog und Abhängigkeiten. Ein gültiger Entwurf darf noch Lücken enthalten.
4. **F3 Pin Git** in **Controls** löst offene Git-Revisionen in der gespeicherten Arbeitskopie auf. Auf dem Mac kann **Fn + F3** nötig sein. Alternativ die Schaltfläche unten anklicken. Erst Quellen und Ordner prüfen, dann die angezeigten Commit-IDs bestätigen. Bereits gesetzte IDs bleiben erhalten.
5. **Prepare files** legt die privaten Vorlagen an und öffnet den Ordner im Finder. Die Dateien in Abschnitt 2 vervollständigen. Bereits vorhandene Werte bleiben erhalten. Das Anlegen der Dateien benötigt weder SSH noch einen laufenden Server.
6. **Set up server** öffnet den Assistenten aus Abschnitt 3. Tab wechselt die Auswahl, Enter bestätigt, Esc bricht den Dialog ab. Bereits bestätigte Änderungen bleiben erhalten. Strg + ↑/↓ scrollt lange Hinweise.


### Konfigurationstiefe je Dienst

Unter **Service** den Dienst wählen, mit Enter zur **Konfigurationstiefe** wechseln und mit den Pfeiltasten das Profil auswählen. Der Ubuntu-Plan speichert das Profil in `configuration_depth`. Bestehende Pläne ohne dieses Feld verwenden **Auto**. Eigene Werte bleiben beim Profilwechsel erhalten. Ziel und Installationsart sind durch den Katalog festgelegt.

| Profil | Was zu prüfen ist |
| --- | --- |
| Auto | Git-Quelle, Commit und Domain. Der Katalog ergänzt leere Felder für Build-Ordner, Dockerfile, Umgebungspfad und Port, sofern eine passende Vorlage existiert. |
| Minimal | Pflichtfelder und eigene Abweichungen. Die CPU-Anteile der Container sinken auf 512, bei Redis auf 256. Gateway und KeyForge bleiben bei 1024. |
| Normal | Zusätzlich den Build-Ordner und bei Bedarf die CPU-Anteile von 128 bis 8192 wählen. |
| Intermediate | Zusätzlich Dockerfile, Port und Neustartregel prüfen. Zur Wahl stehen `unless-stopped` und `always`. |
| Advanced | Alle Angaben einschließlich Umgebungspfad. Beim Gateway sind die CPU-Anteile und bei Laravel-Vorlagen die KeyForge-Zuweisung erforderlich. |

**APP_KEY · KeyForge** öffnet die Auswahl für die jeweilige Laravel-Anwendung. **Vorhandenen Schlüssel zuweisen** verlangt einen bestehenden Schlüssel im Server-Tresor. **Falls nötig neu erstellen** übernimmt einen vorhandenen passenden Schlüssel oder erzeugt ihn beim Setup. Die Zuweisung setzt ein gemeinsames natives Owner-Image oder einen Server-Build voraus. Bei einer Abweichung vom bisherigen Wert stoppt das Setup. Die Plandatei speichert ausschließlich die Referenz wie `keyforge://auth-api/APP_KEY` und die Auswahl. Das Feld `APP_KEY=` in der privaten Umgebungsvorlage darf bei einer Zuweisung leer bleiben.

Die [Profilregeln](scripts/owner-profiles.json) legen die Vorgaben und Pflichtfelder pro Dienst fest. Ohne eigene Vorgabe verwenden Container 1024 CPU-Anteile und `unless-stopped`. Ein Commit wird ausschließlich über **Pin Git** oder durch manuelle Eingabe festgelegt.

| Im Projekteditor | Ausgangswert |
| --- | --- |
| Novaverse, Document Center, Auth-API, Netzwerkportal | Repos und feste Commits, Vorlagen für Ports und Domains |
| Everything Gorgeous API | Repo und Commit vorhanden, Domain fehlt |
| CTO-Portfolio API und Web | Gemeinsames Repo mit getrennten Build-Ordnern. Commit über **Pin Git** festlegen und zwei Domains ergänzen |
| Studio-Website | Repo, Commit, Domain und Port ergänzen. Eigener Dockerfile-Pfad oder `@celestia/astro` auf Port 4321 |

Für jede Quelle einen relativen Build-Kontext, einen relativen Dockerfile-Pfad oder die mitgelieferte Vorlage und einen eigenen `env/*.env`-Pfad eintragen. Private GitHub-Clone-URLs haben die Form `https://github.com/org/projekt.git` oder `git@github.com:org/projekt.git`. Für private Repositories muss der Git-Client auf dem Mac bereits authentifiziert sein. Vor der ersten Änderung am Server prüft Celestia den Git-Zugriff und erstellt aus den ausgewählten Commits temporäre TAR-Dateien. Die Installation ruft die festgelegten Commits erneut ab. Den Git-Zugang bis zum Abschluss bereithalten. Der Operator lädt keine Submodule nach. Der bekannte Verwaltungsverweis der API wird ausgelassen. Bei anderen Submodulen oder symbolischen Links stoppt der Build. Nur eigene geprüfte Repositories verwenden. Ein Dockerfile führt Code auf dem Zielserver aus.

**Set up server** erfordert alle aktivierten Quellen und die privaten Einstellungen. Optionale Websites können für eine Teilinstallation deaktiviert werden, solange keine aktivierte Abhängigkeit sie braucht. Vor der ersten Installation entscheiden, welche Dienste mitgehen. Ein erneuter Komplettlauf zur Aktualisierung ist gesperrt.

### Wenn „Validate plan“ oder „Set up server“ abbricht

**Bestehenden Entwurf behalten.** Nach einem Update mit `bash Celestia.command` den Client neu bauen und **Plan → F2 → Edit services** öffnen. Beim Speichern mit **Save draft** ergänzt Celestia für GitHub-Projektadressen das fehlende `.git`, setzt Hex-Buchstaben der Commit-ID auf Kleinschreibung und übernimmt aus `https://Site.Example.org/` den Hostnamen `site.example.org`. Die Originaldatei im Download-Ordner bleibt unverändert. Kontrolliere die gespeicherten Werte, bevor du den Server einrichtest.

**Validate plan** und **Set up server** verwenden für den Katalog `owner` dieselbe lokale Prüfung. Sie nennt bei Fehlern den Dienst und das betroffene Feld. Eingetragene Werte und die Rohmeldungen von Node.js gelangen dabei nicht in den Fehlertext. Code und Zugangsdaten gehören nicht in die Eingabefelder.

| Meldung | Im Editor korrigieren |
| --- | --- |
| Repository oder Commit | GitHub-Clone-URL verwenden. Bei einem Tree-Link oder einem Branch-Namen im Commit-Feld den Commit leeren, speichern und **F3 Pin Git** nutzen. Einen absichtlich gewählten gültigen Commit beibehalten. |
| Domain | Nur den Hostnamen ohne Port oder Unterpfad eintragen. API und Website brauchen unterschiedliche Namen, auch auf demselben Server. |
| Container port | Den internen Port der Build-Vorlage eintragen, etwa `8080` für Laravel oder `4321` für Astro. |
| Environment file | Pro Dienst eine eigene Datei unter `env/` wählen. |
| Disabled dependency | Den genannten benötigten Dienst aktivieren oder den davon abhängigen optionalen Dienst deaktivieren. |
| Plan validated … Missing | Der Entwurf ist strukturell gültig. Die aufgeführten Angaben ergänzen oder die optionalen Dienste deaktivieren. |

Danach **Validate plan** wiederholen, mit **Prepare files** die fehlenden Vorlagen anlegen und die privaten Dateien aus Abschnitt 2 prüfen. Erst dann **Set up server** wählen. Eine erfolgreiche lokale Prüfung bestätigt weder Git-Zugang noch Erreichbarkeit des Hosts.

### Portfolio aus einem Monorepo

Im [Ubuntu-Plan](examples/ubuntu22-owner.infraboot) teilen sich beide Dienste `https://github.com/Epgenix/Portfolio.git`. Ordnernamen sind auf dem Linux-Server schreibungsabhängig.

| Dienst | Kontext | Build | Port | Private Laufzeitdatei |
| --- | --- | --- | --- | --- |
| `portfolio-api` | [Backend](https://github.com/Epgenix/Portfolio/tree/master/Backend) | `@celestia/laravel` | 8080 | `env/portfolio-api.env` |
| `portfolio-web` | [Frontend](https://github.com/Epgenix/Portfolio/tree/master/Frontend) | `@celestia/astro` | 4321 | `env/portfolio-web.env` |

1. **F3 Pin Git** fragt für dieses Repo `refs/heads/master` auf dem Mac ab. Beide offenen Einträge erhalten denselben geprüften Commit. In älteren Arbeitskopien bietet Celestia die Vorgaben für die ursprünglich leeren Git-Felder an. Die Einträge müssen dafür aktiviert sein. Domains und bestehende Umgebungsdateien bleiben erhalten. Um beide später gemeinsam zu aktualisieren, beide Commit-Felder leeren, **Save draft** wählen und erneut pinnen.
2. Unter **Edit services** zwei verschiedene Domains eintragen. Bei älteren privaten Plänen mit `Dockerfile` bietet das Setup die beiden Vorlagen samt Container-Ports zur Bestätigung an. Git-Commits und Domains bleiben bestehen. Beim Server-Build ergänzt der Assistent den Laravel-`APP_KEY` auch in einer leeren Portfolio-API-Datei. Eigene Konfigurationen vorab prüfen. Die Einrichtung stellt die MariaDB-Datenbank `Portfolio` bereit und startet die Laravel-Migration vor der API. Der Webdienst startet anschließend ohne Datenbankzugang. Für direkte Browserzugriffe die Webdomain in den CORS-Regeln der API freigeben.
3. Die Astro-Vorlage setzt `PUBLIC_API_URL` beim Build und zur Laufzeit auf `https://` plus API-Domain. Das Frontend muss diesen Variablennamen verwenden, etwa `import.meta.env.PUBLIC_API_URL`. Die privaten Laufzeitdateien fließen nicht in den Build ein. Für Astro werden `package.json`, `package-lock.json` und `npm run build` vorausgesetzt. Statische Seiten mit `dist/index.html` laufen unter nginx, ein Astro-Node-Standalone-Build über `dist/server/entry.mjs`. Laravel erwartet `composer.json`, `artisan` und `public/index.php`.

**Andere Monorepos** · Als Repository im Entwurf ist auch `https://github.com/org/repo/tree/main/apps/web` möglich. Das Commit-Feld leer lassen und den Entwurf speichern. **Pin Git** übernimmt bei der Bestätigung Clone-URL, Commit und `apps/web`. Ohne Ordnerlink verwendet die Auflösung für andere Repos den Standardbranch. Bei Branch-Namen mit Schrägstrichen Clone-URL, vollständigen Commit und Kontext separat eintragen. Ein manueller Commit muss aus 40 kleinen Hexadezimalzeichen bestehen. Vorhandene Pins werden einzeln respektiert.

Je Prüfung und je Installation holt Celestia einen identischen Stand pro Clone-URL einmal. Jeder Dienst erhält ein eigenes Archiv aus seinem Unterordner. Der Dockerfile-Pfad ist relativ dazu. Projekte mit gemeinsamen Dateien im Repository-Stamm, einem anderen Paketmanager oder einem anderen Serveradapter brauchen einen passenden Kontext und ein eigenes Dockerfile. Vor einem Wechsel der Vorlage auch Port und Migrationen prüfen.

## 2. Private Einstellungen

Im Arbeitsordner `owner.json`, `env/` und `secrets/` lokal ergänzen. Der Plan enthält Pfade und Git-Informationen. Er gehört nur in vertrauenswürdige Hände. Es werden weder Passwörter noch ganze Umgebungsdateien in den Plan übernommen. Eine eigene private Arbeitskopie je Server verwenden. Keine Zugangsdaten per Chat übermitteln.

- In `owner.json` stehen `identity` für das lokale OpenSSH-SK-Handle und `host_key` für die öffentliche Pin-Datei. Der Einrichtungsdialog trägt die gewählte Identität nach dem Fingerabdruckabgleich ein.
- Für Nova ID die [Provider-Pakete und internen TLS-Zertifikate](scripts/OWNER-PROVIDERS.md) vorbereiten. Der Provider-Host braucht eine passende Freigabe mit den zugehörigen Verträgen.
- **Nach einem Build-Abbruch** · Denselben Plan und Arbeitsordner öffnen. **Server-Build fortsetzen** wählen und nach der Zugangsprüfung mit `INSTALL` bestätigen. Fertige Images werden anhand des Archivs und der gespeicherten Image-ID geprüft. Bei älteren Installern hilft zunächst der Docker-Cache.
- **Auf dem Server bauen** · Bei leerer Image-Liste unter **Server einrichten** den ersten Eintrag **Auf Ubuntu bauen** wählen. [Ablauf und Voraussetzungen](OWNER-FLEET.md#build-on-the-target-server). Docker wird am Ziel installiert. Keine Digest-Datei erforderlich. Die Provider-Pakete und fehlenden internen Provider-Zertifikate entstehen automatisch. Fehlende HTTPS-Paare stellt KeyForge auf dem Server aus. [Stammzertifikat prüfen](OWNER-FLEET.md#server-issued-https).
- **Alternative mit veröffentlichten Images** · **Release-Images …** prüft vor der YubiKey-Abfrage zehn Rollenzuweisungen. [Ein gemeinsames Celestia-Image](OWNER-FLEET.md) kann fünf Rollen bedienen. Die anderen fünf benötigen eigene Freigaben. Über `Import approved-images.json` lassen sich geprüfte Digests übernehmen. Private Registry-Zugänge bleiben am Server.
- **Nur WireGuard vorbereiten** erlaubt den VPN-Test ohne Images. Öffentliches SSH bleibt aktiv. Nach dem Test mit den fehlenden Digests erneut einsteigen.
- `env/<dienst>.env` enthält pro Zeile `NAME=Wert` in Docker-env-file-Syntax. Neue Vorlagen übernehmen die im Plan festgelegten Dateipfade und Auth- und Portal-Domains. Bestehende Dateien werden bei einem erneuten Lauf beibehalten. Es gibt keine Shell-Auswertung oder Weitervererbung lokaler Variablen. Kommentare mit `#` sind erlaubt. Leere Pflichtwerte ergänzen. Der Server erhält die Dateien ausschließlich über die gepinnte SSH-Sitzung im VPN. Betreiber mit Root- oder Docker-Rechten können Laufzeitvariablen lesen. Für Schlüssel private Dateien benutzen.
- Die geschützte Eingabe `secrets/<dienst>/` wird nur diesem Dienst als `/run/secrets` lesbar eingehängt. Einfache Dateinamen ohne Unterordner benutzen. Die Standardvorlagen schließen `.env*`, private Schlüsseldateien und bekannte Credential-Dateien aus dem Git-Build aus. Kein Geheimnis in Git ablegen.
- Bei getrennten Images benötigt `secrets/auth-api/` `infra_auth_jwk`, `infra_keyforge_authority`, `infra_auth_profile` als öffentlichen PEM-Schlüssel, `infra_workload_verifier` als 43 Zeichen Base64url, `infra_portal_client_id` als UUID und `infra_portal_client_secret`. Auth-APP_KEY aus dem passenden KeyForge-Bestand und zu Redis passendes Passwort ergänzen. Der Starter erzeugt einen eigenen Sitzungsschlüssel für das Portal. Der Installer übernimmt dessen Client-ID und Secret aus der Auth-Konfiguration.
- Bei getrennten Images enthält `secrets/gateway/` `ca.pem`, `client.pem` und `client-key.pem` für den internen mTLS-Weg zum Primary. Bei der neuen Erstinstallation bindet der Assistent die reservierte Konto-ID an das Dashboard. Weitere Operatoren und einzelne Dienstaktionen separat freigeben. Das Gateway benötigt eine passende Auth-Veröffentlichung. Das Celestia-Image braucht den Listener auf 19444, eine vertrauenswürdige Zertifikatskette und den korrekten Fingerabdruck des Gateway-Clients. Das private Auth-Prüfziel auf der internen Bridge ist auf die Validierung des Primary beschränkt.
- `secrets/edge/<id>.crt` enthält die PEM-Kette und `<id>.key` den zugehörigen TLS-Schlüssel je aktivem Webziel. Für `auth-api` heißen beide Dateien `gateway.crt` und `gateway.key`. Bei getrennten Rollen-Images sind beide Dateien Pflicht. Beim Server-Build oder gemeinsamen nativen Image beide Dateien weglassen, um intern ausstellen zu lassen. Für öffentliche Websites eine öffentlich vertrauenswürdige Kette mit passendem Hostnamen hinterlegen. Der Signaturschlüssel der CA bleibt bei der CA. Bei Änderungen der Domains die URLs in den jeweiligen env-Dateien anpassen.
- `secrets/database/` erlaubt vorab bereitgestelltes KeyForge-Material. Bei eigenen TLS-Dateien das vollständige Set `db-ca.crt`, `db-server.crt`, `db-server.key` mit Server-SAN `IP:172.30.240.1` hinterlegen. Ohne dieses Set erzeugt der Bootstrap lokal eine DB-CA. Die optionalen Rollenkennwörter und Pfade stehen in `scripts/owner_databases.py`. Nach der Ersteinrichtung werden die Zugangsdaten auf dem Host wiederverwendet.

## 3. Zugriff einrichten

Einen frischen Ubuntu-Server 22.04 mit direkt zugewiesener öffentlicher IPv4 und eigener Provider-Konsole verwenden. Bei vorgeschaltetem NAT, aktiver UFW oder einem vorhandenen Datenbankserver stoppen. Für die Erstverbindung TCP 22 auf die eigene Quelladresse beschränken und UDP 51820 zulassen. Der SSH-Hostschlüssel muss unabhängig von dieser Verbindung bestätigt werden.

1. In der unabhängigen Provider-Konsole `ssh-keygen -lf /etc/ssh/ssh_host_ed25519_key.pub -E sha256` ausführen und die Ausgabe zum Abgleich offen lassen. Die öffentliche Datei bleibt auf dem Server.
2. Im [YubiKey-Menü](../../../../../Docs/Abbildungen/yubikey.png) **PIV-Zertifikat aus 9a verwenden**, den passenden lokalen SSH-Handle wählen oder einen residenten Schlüssel einlesen. Über **USB erneut prüfen** aktualisierst du die Erkennung. Die Anzeige sagt nur, ob das System einen YubiKey über USB meldet. Ob der Schlüssel SSH unterstützt, prüft OpenSSH separat.
3. Unter **Serveridentität → Vom Server abrufen** die öffentliche IPv4 eingeben. Celestia liest den öffentlichen Ed25519-Schlüssel über TCP 22 ohne Anmeldung. Den vollständigen SHA256-Fingerabdruck mit Schritt 1 vergleichen. Nur bei Übereinstimmung bestätigen. Celestia speichert die öffentliche Zeile auf dem Mac unter `~/.celestia-owner/host.pub` und übernimmt die IP für die Ersteinrichtung. Eine vorhandene Datei bleibt unverändert. Alternativ eine bereits geprüfte öffentliche Schlüsseldatei auswählen.

   **Neuen Server vorbereiten** wählen und den Startbenutzer eingeben. Nur im maskierten Dialog **Serverpasswort** das anfängliche SSH-Passwort eingeben. OpenSSH prüft den gespeicherten Schlüssel vorher erneut. Ein anderer Startbenutzer als root benötigt `sudo -n`. Die neue Datei `~/.celestia-owner/owner.conf` enthält den privaten Geräte-Schlüssel. Die WireGuard-App für macOS separat installieren. Auf diesem Mac in WireGuard mit **⌘⇧G** im Dateidialog auswählen und aktivieren.
4. Die SSH-Absicherung bei offener Provider-Konsole bestätigen. Die erste Login-Prüfung über den Tunnel startet die Umschaltung. Die zweite unabhängige Verbindung muss innerhalb von 120 Sekunden gelingen. Bei einem Fehler greift der Rückweg aus der [Serveranleitung](scripts/server-bootstrap/README.md). Danach den Eigentümerzugang erneut prüfen, die Wiederherstellung testen und öffentliches TCP 22 auch beim Provider entfernen. Bei verlorenem YubiKey oder Mac ist die unabhängige Konsole nötig. Das Verfahren schützt die SSH-Anmeldung. Provider-Konsolen und lokale Systemkonten bleiben separat.
5. Die Installation erst nach erfolgreicher Vorprüfung freigeben. Die Freigabe mit `INSTALL` startet den Lauf. Der Server prüft den gesperrten SSH-Zustand, baut die Quellen, installiert native Datenbanken, startet die Rollen und veröffentlicht nach den Dienstprüfungen die HTTPS-Konfiguration. Fehlgeschlagene Läufe entfernen nur die eigenen neu gestarteten Container. Paketinstallation, DB-Migrationen, Daten und Firewall bleiben erhalten. Vor einem Wiederanlauf die Ursache und den Datenbestand kontrollieren.

### Vorhandenes Zertifikat in Slot 9a

Im Plan **Set up server → Use existing PIV 9a certificate** auswählen. Nur den gewünschten YubiKey einstecken. SHA-256-Fingerabdruck mit dem bekannten Zertifikat abgleichen. Im maskierten Dialog die **PIV-Smartcard-PIN** eingeben und bei Bedarf den Sensor berühren. Bei unbekannter PIN abbrechen. Die Anmeldung kann in mehreren Schritten erneut erforderlich sein.

**Optional für Setup-Wiederholungen** · In Schritt 2 **Remember PIV 9a for 10 minutes** auswählen. Nach Prüfung des Fingerabdrucks und Bestätigung läuft ein separater OpenSSH-Agent bis zu zehn Minuten ab Start, auch beim Zurückkehren zum Plan oder Schließen des Assistenten. Mit **Reuse authorized YubiKey · PIV 9a** lässt sich die Sitzung im selben Arbeitsordner fortsetzen. Die Frist verlängert sich dabei nicht. **Lock PIV session now** beendet die Freigabe vorzeitig. Bereits verbundene SSH-Sitzungen bleiben bestehen.

Celestia speichert keine PIN. Der YubiKey muss für neue Signaturen angeschlossen bleiben. Die Karte kann Berührung oder erneute PIN-Eingabe verlangen. Andere Prozesse desselben Mac-Kontos könnten während der Freigabe Signaturen über den Agent anfordern. Auf gemeinsam genutzten Konten die einmalige Variante **Use existing PIV 9a certificate** verwenden. Bei Kartenwechsel oder nach dem Abziehen zuerst sperren und neu anmelden. FIDO2 und die Prüfung des Server-Schlüssels bleiben unverändert.

Celestia liest das öffentliche Zertifikat, prüft Gültigkeitszeitraum und Signaturverwendung und testet eine Signatur vor der Servereinrichtung. Kein Slot wird beschrieben. Gespeichert wird der öffentliche SSH-Schlüssel in `keys/piv-9a-….pub`. Unterstützt werden P-256, P-384 und RSA ab 2048 Bit. Für den Mac installiert `Celestia.command` auch `yubico-piv-tool`.

Der Server vertraut dem einzelnen öffentlichen Schlüssel. Er prüft weder die Zertifikatskette noch Ablauf oder Widerruf des PIV-Zertifikats. Die Karte bestimmt die PIN- und Berührungsregeln. Bei Schlüsselverlust den Zugang über die unabhängige Provider-Konsole sperren. Die Auswahl ersetzt keinen schon eingerichteten Serverzugang.

### Welche PIN brauche ich?

- **PIV-Smartcard-PIN** für Slot 9a.

- **FIDO2-PIN** für den SSH-Sicherheitsschlüssel. Die Smartcard-PIN (PIV) und die OpenPGP-PIN gehören zu anderen Anwendungen. Berühre den YubiKey, wenn er blinkt.
- **SSH-Passphrase** für die lokale Handle-Datei, falls OpenSSH danach fragt. Bei der Ersteinrichtung fragt OpenSSH das Serverpasswort separat im Terminal ab.
- Im lokalen Hauptmenü schaltet **Options → Language** zwischen Englisch und Deutsch um. Die Einstellung wird auf diesem Gerät gespeichert.
- **Import resident SSH keys** (Residenten Schlüssel einlesen) öffnet zuerst die maskierte **FIDO2 PIN**. Erst nach Bestätigung startet OpenSSH. Esc bricht den Import vor der Geräteabfrage ab. Der Assistent reicht die Antwort über eine anonyme Pipe an den lokalen AskPass-Helfer weiter. Der Plan, die Befehlszeile und die Umgebungsvariablen enthalten keine PIN. Eine SSH-Passphrase wird separat abgefragt.


**Refresh USB status** (USB erneut prüfen) liest unter macOS die USB-Geräte über `ioreg` aus. Bei unbrauchbarer Ausgabe versucht Celestia die Textdarstellung und anschließend `system_profiler`. Fehlt auch dort eine verwertbare Antwort, bleibt die manuelle SSH-Auswahl möglich. Eine erkannte USB-Verbindung bestätigt weder die FIDO2-Funktion noch einen gespeicherten SSH-Schlüssel.

Beim Einlesen oder Anlegen bleibt eine Warteansicht sichtbar. Die Berührung allein bedeutet noch keinen erfolgreichen Import. Warte auf die Auswahl des Handles oder die nächste Abfrage. OpenSSH kann nach der FIDO2-PIN zusätzlich eine Passphrase für die lokale Datei verlangen. Nach 120 Sekunden endet der Versuch. Prüfe vor einem erneuten Anlegen, ob der Schlüssel bereits erstellt wurde. Ein Zeitlimit macht Änderungen am Gerät nicht rückgängig.

Bei **device not found** oder **Provider internal -4** nur einen YubiKey anschließen, USB erneut prüfen und die FIDO2-Unterstützung des Schlüssels und der OpenSSH-Installation prüfen. Ein Import setzt einen bereits vorhandenen residenten SSH-Schlüssel voraus. Leere Importordner blockieren keinen weiteren Versuch. Bei einem vorhandenen lokalen Handle die private Datei mit Rechten 0600 auswählen. Nur bei Bedarf **Neuen SSH-Schlüssel anlegen** bestätigen. Das erzeugt einen zusätzlichen residenten Ed25519-SK-Schlüssel auf einem kompatiblen Gerät. Keine PIN erraten.

Der Installationsbalken zeigt abgeschlossene Phasen für Ubuntu, Images, Datenbanken, Dienste und Prüfung. Die Laufzeit hängt von Paketen, Builds und Netzwerk ab. Ein Abbruch der Anzeige beendet keinen laufenden Serverauftrag.

### YubiKey-Diagnose für den Support

Ab dem Öffnen der YubiKey-Auswahl schreibt der native Assistent `yubikey.log` direkt im privaten Arbeitsordner. Die Standarddatei auf dem Mac lässt sich im Finder markieren.

```sh
open -R "${INFRA_CELESTIA_WORKSPACE:-$HOME/.celestia-owner}/yubikey.log"
```

Bei PIV zeigt der erste Dialog den SHA-256-Fingerabdruck in vier Zeilen. Bis einschließlich der SSH-Kompatibilitätsprüfung wird keine PIN benötigt. Erst die zweite Bestätigung öffnet den maskierten Dialog **PIV-Smartcard-PIN** (6 bis 8 Byte). Celestia startet `ssh-add` erst nach der Eingabe. Über eine anonyme Pipe erhält OpenSSH die PIN direkt aus dem Dialog. Esc bricht vor dem Kartenlogin ab. Bei `step=pin-dialog` wurde noch keine PIN an die Karte gesendet. Bei Exit 12 Celestia direkt in Terminal ohne Umleitung von stderr starten. Bei Exit 1 den Client mit `bash Celestia.command` neu bauen. Bei `step=login` den Zähler mit `ykman piv info` prüfen. Bei 3/3 ist die PIN nicht gesperrt. Keine PUK eingeben und keinen Reset durchführen. Bei einem Fehler bleibt die Meldung sichtbar. Im Log nennt `piv9a-failed step=…` die Phase. Bei `read` bedeutet `reason=reader` ein Problem mit der Smartcard-Verbindung und `reason=slot` einen Fehler beim Lesen des Zertifikats. Bei `provider` die Homebrew-Installation von YKCS11 prüfen. Bei `login` keine PIN raten. `piv9a-cancelled` dokumentiert einen Abbruch. Der Fingerabdruck bleibt aus dem Log heraus.

Der Bericht enthält Zeitpunkte, Betriebssystem und Architektur, USB-Status, Anzahl lokaler Handles, Herkunft von OpenSSH, Rückgabecodes und erkannte Fehlerkategorien. `pin-dialog exit=0 result=submitted` bedeutet nur, dass die Eingabe bestätigt wurde. `askpass-delivered` bestätigt die Übergabe an OpenSSH. Beides sagt nichts über die Gültigkeit der PIN aus. Fehlende Marker können auf eine unterdrückte Diagnose hindeuten. Bei `pin-invalid` oder `pin-blocked` keine weiteren Versuche unternehmen.

Der Client schreibt ausschließlich vordefinierte Meldungen und technische Metadaten in diesen Bericht. Rohdaten von OpenSSH, PIN, Passphrase, Seriennummer, Benutzernamen und Dateipfade bleiben draußen. Die lokale Datei hat Modus 0600 und beginnt bei 64 KiB neu. Bei unsicheren Rechten oder Verknüpfungen bleibt die Protokollierung aus. Nur die geprüfte `yubikey.log` weitergeben. Der übrige Arbeitsordner enthält Geheimnisse. Ältere Builds haben diese Diagnose nicht aufgezeichnet.

## 4. Betrieb und Abnahme

| Dienst | Erreichbarkeit und Voraussetzungen |
| --- | --- |
| Portal | `https://dashboard.network.epicnova.net/network/control/` nur im VPN. Über privates DNS oder in der lokalen Hosts-Datei auf `10.77.240.1` auflösen. Das öffentliche CA-Zertifikat nach Prüfung des Fingerabdrucks im macOS-Schlüsselbund installieren. |
| Öffentliche Webziele | Eigene A-Einträge auf die öffentliche IPv4 und passende Zertifikate. Nginx wählt die Website nach Host und TLS aus. Die Auth-Route geht zum Rust-Gateway. |
| Infrastruktur | KeyForge, Redis, RabbitMQ, Celestia Primary, Auth-Provider, Paketdienst, Fleet Registry, CoreDNS, Stalwart, Rust-Gateway als rollenfertige Images. Broker, Admin-UI und Datenbanken haben keine öffentliche Docker-Freigabe. |
| Mail und DNS | Stalwart veröffentlicht die Mailports. CoreDNS erhält TCP und UDP 53. Die passenden Zonen, Delegationen, SPF, DKIM, DMARC, MX und Reverse DNS separat prüfen. |
| Daten | MariaDB und PostgreSQL 15 laufen nativ auf Ubuntu. Getrennte Datenbanken und Rollen mit TLS und festen Bridge-Adressen. Ein Einzelserver hat keinen HA-Failover. Die Gateway-Datenbank ist vorbereitet. Der einzelne Gateway arbeitet standardmäßig lokal. |
| Betriebsgrenzen | KeyForge-Richtlinien und Secrets, Broker-mTLS, DNS- und Stalwart-Konfiguration, Datensicherung, Update- und Zertifikatsrotation liegen in den jeweiligen Rollen. Beliebige Standardimages reichen dafür nicht aus. |

Vor der Freigabe zuerst ohne VPN prüfen, dass SSH und Dashboard gesperrt bleiben. Anschließend WireGuard aktivieren, SSH mit dem richtigen und einem anderen Schlüssel testen, das Portal anmelden und einen Neustart prüfen. Die Tests im Projekt ersetzen diese Prüfung auf der Zielmaschine nicht.


### Setup-Konsole

Die Git-Prüfung, die Servervorbereitung nach der SSH-Anmeldung und die Installation zeigen jeweils eine laufende Konsole. Die Prozentzahl bezieht sich auf Phasen oder geprüfte Quellen. Die Ansicht zeigt die letzten 40 freigegebenen Meldungen, soweit Platz ist. Esc blendet die Ansicht aus und lässt den Vorgang weiterlaufen. Passwörter und PINs bleiben in den separaten Dialogen. Der Inhalt des WireGuard-Profils erscheint nie im Verlauf.

### Fehler in Schritt 7

Beim Start der Installation schreibt der Assistent im privaten Arbeitsordner `install.log` (0600, maximal 64 KiB). **Show install.log in Finder** markiert die Datei nach einem Fehler. Alternativ auf dem Mac `open -R ~/.celestia-owner/install.log` verwenden. Der letzte Abschnitt ab `wizard-open` enthält Phasen, Rückgabecodes und erkannte Fehlerkategorien. Die Zeile bei `receiver-stop` gehört zur übertragenen Fassung von `owner_receiver.py`. Ein Exitcode des lokalen Aufrufs kann vom Exitcode des Serverbefehls abweichen.

Der Assistent speichert keine rohen Docker-Ausgaben oder Zugangsdaten. Frühere Versuche lassen sich daraus nicht rekonstruieren. Vor einem erneuten Versuch auf dem Server mit `sudo test -f /etc/celestia-owner/installed.json && echo installed` prüfen, ob der Abschluss bereits vermerkt ist. In diesem Fall keine Erstinstallation wiederholen. Keine Volumes oder Installationsmarkierungen löschen.

### Nova ID login behind the HTTPS proxy

If the portal reports “Sign-in is not configured correctly” before asking for
an email, connect WireGuard and insert the owner key. From the updated CelestiaNova
checkout on the Mac run the following command. Append the owner workspace path
if you use a directory other than ~/.celestia-owner.

```sh
python3 Extensions/Orchestrators/CoreOrchestrator/Content/InfrastructureBoot/scripts/repair_portal.py
```

This checks the HTTPS origin using the pinned SSH connection. For an older Astro
build rejecting that origin, it backs up the compiled manifest in the portal
container, allows the configured HTTPS host and restarts only that container.
Two HTTP 200 results confirm the session check and Nova ID configuration.
The repair survives restarts but is lost on container replacement. Use the updated
portal build recipe for any replacements. The check never claims the owner account.

The same command repairs immediate “Session expired” errors on owner activation
in the original portal build. It checks the reservation module even when HTTPS
already works, backs up the old module and restarts the portal if needed. Reload
the login page and start again with the reserved email. The browser challenge
lasts 15 minutes. A valid 30-minute Plan code can still be used. Keep the
original installed plan unchanged when requesting a replacement code.

For **Connect to Celestia** failures, append `--check-control` to the repair
command. The repair aligns device authorization and token redemption with the
private Nova ID approval route. Mesh commands still require the authenticated
gateway. The check requests one temporary challenge, discards the verifier and
prints only HTTP status and validation results. It cannot approve a session.
Wait before repeating a rate-limited check. After a successful check, reload
`/network/control/?setup=dns` and approve your own connection.

### Inventory fails after operator approval

For a server built on Ubuntu with local Docker image IDs, connect the owner
VPN and YubiKey. Run from the updated CelestiaNova checkout on the Mac.

```sh
python3 Extensions/Orchestrators/CoreOrchestrator/Content/InfrastructureBoot/scripts/repair_portal.py --repair-inventory
```

This checks the Primary health and installed module checksum, backs up the
affected module inside cn-owner-celestia, checks the package inventory and
briefly restarts that container. Unknown revisions are refused. Reconnect in
Network control after the health check. Container replacement requires a
Celestia image built from this fixed revision or later. No changes to the DNS
zone or the reserved administrator account are required.

### HTTP 502 after operator approval on Ubuntu 22.04

Run the following command on the Mac with the owner VPN and YubiKey connected.

```sh
python3 Extensions/Orchestrators/CoreOrchestrator/Content/InfrastructureBoot/scripts/repair_portal.py --repair-gateway
```

The check requests the public gateway status from the portal container, through
the same nginx upstream as mesh control. On a 502 with the original proxy
configuration, it explicitly enables TLS 1.3 to the Rust listener, keeps SNI
and certificate verification enabled, tests the config and reloads the owner
nginx service. The old file is restored if the gateway does not report ready.
The status check does not exercise a signed-in operator grant.
