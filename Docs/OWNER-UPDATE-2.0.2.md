> **Aktuelle Anleitung für den Mac** · [Owner 2.0.3 und Fortsetzen nach dem NovaVerse-Abbruch](OWNER-UPDATE-2.0.3.md). Der aktuelle Assistent kann das unveränderte 2.0.2-Paket verwenden.

# Celestia Nova · Owner-Update 2.0.2

Dieses Update ist für einen bereits eingerichteten, gesperrten Ubuntu-22.04-Owner mit einem registrierten Mac. Für einen **weiteren** Server gibt es ein separates Worker-Archiv. Das Update enthält privaten Quellcode. Bewahre beide Downloads intern auf.

## Vor dem Wechsel von 2.0.1

Das alte Paket verliert beim Ausschluss von Zugangsdaten die gleichnamige Portaldatei `auth.json`. Die Ansicht liegt jetzt in `auth-workspace.json`. Der Paketbau und der Client prüfen die Schemaimporte im gefilterten Archiv. Der Filter für Zugangsdaten bleibt aktiv.

Wenn der alte Lauf bei `network-portal` und `NOVA_FAIL docker-build 1 command` mit leerer Image-Liste abbrach, liegt noch kein bestätigtes neues Image vor. Der fehlgeschlagene Build erfolgt vor dem Containerwechsel. Lass das Protokoll und die laufenden Dienste bestehen. Starte die neue Datei als eigenes Update. Bei einem Fehler schreibt der Client die letzte erkannte Bauphase und eine begrenzte Fehlerkategorie. Freier Server-Output gehört weiterhin nicht in ein Support-Log.

## 1 · Auf dem Mac starten

1. Lade `Celestia-Nova-Owner-2.0.2.cnupdate` nach `~/Downloads`. Lass die Datei unverändert. Verwende den ursprünglichen Owner-Arbeitsordner `~/.celestia-owner` mit Hostschlüssel, `owner.json` und dem konfigurierten Schlüsselhandle. Der Ordner gehört dir und hat Modus `0700`, die privaten Dateien `0600`.
2. Plane ein Wartungsfenster. Halte die Provider-Konsole bereit, pausiere Schreibzugriffe und Inbox-Jobs und prüfe eine gemeinsame, wiederherstellbare Sicherung von MariaDB, Owner-Zustand, KeyForge, Laravel-Schlüsseln und Client-Zugangsdaten.
3. Stecke den registrierten YubiKey ein. Starte aus deinem vertrauten Checkout im Terminal auf dem Mac.

```bash
cd ~/Documents/CelestiaNova
git switch feature/mail-dns-keyforge
git pull --ff-only
bash Celestia.command --update "$HOME/Downloads/Celestia-Nova-Owner-2.0.2.cnupdate"
```

Der Launcher baut den Client für den Mac und öffnet den Vollbild-Assistenten im Terminal. Mit `bash Celestia.command --update` öffnest du die Dateiauswahl. Im Client führt **Plan → Apply update** zum selben Ablauf. Ein Import des Installationsplans ist unnötig.

**Vertrauen.** Der Client prüft den vollständigen SHA-256-Wert aus dem vertrauten Git-Stand sowie Manifest, Skripte und Quellversionen vor dem Verbindungsaufbau. Es gibt keine separate Releasesignatur des Mac-Pakets. Bei einer Abweichung die zusammengehörigen Versionen beschaffen. Den Wert in `owner_release.sha256` niemals zur Umgehung der Prüfung ändern.

## 2 · Prüfen und installieren

1. **Owner network** öffnet auf Wunsch WireGuard. Aktiviere dort den ursprünglichen Owner-Tunnel. Kehre zu Celestia zurück und wähle **Connect to owner network**. Der Mac nutzt `10.77.240.2`, die SSH-Gegenstelle ist `10.77.240.1`. Für PIV 9a gilt die PIV-PIN des registrierten Schlüssels.
2. **Verify server** prüft unter anderem die SSH-Identität, den gesperrten Bootstrap, das ursprüngliche Owner-Konto sowie Container und installierte Revisionen. Ein nicht erreichbarer oder abweichender Host stoppt das Update.
3. Prüfe bei **Maintenance** Umgebung, Deployment, Domain und Versionswechsel. Die Standardinstallation meldet **PRODUCTION / RELEASE**. Der Assistent liest die Katalogwerte der Celestia-Instanz und verwendet bei fehlenden Variablen die Standardwerte. Gleiche die Domain mit deinem Ziel ab. Die Portalauswahl beeinflusst das SSH-Ziel dieses Updates nicht.
4. Fehlt der persönliche VPN-Worker, kannst du die bisherigen Einstellungen behalten. **Enable personal profiles** ändert die Firewall und öffnet UDP 51821. Der Owner-Tunnel bleibt separat.
5. Erst nach Bestätigung baut der Server die Images für Portal, Auth API und NovaVerse. Er benötigt weiterhin Netzwerkzugriff für Build-Abhängigkeiten. Es folgen Migrationen, Menüprüfungen, Primary-Module und Management-Worker. Vorhandene VPN- und DNS-Worker werden aktualisiert. Der Abschluss verlangt die erwarteten Image-IDs und HTTP 200 für Gateway-Status und Discovery.
6. Bei Erfolg die Jobs wieder starten und neu im [Portal](https://dashboard.network.epicnova.net/network/) anmelden. Unter **Menu → Switch network** die Netzwerkzuordnung prüfen. Ein neues Netz muss vorher auf den Primaries eingetragen sein.

**Unterbrechung.** Das private Protokoll liegt unter `~/.celestia-owner/update-<erste 16 Stellen der Paketprüfsumme>.json`. Es enthält Phase, Ergebnis und technische Kennungen. Prüfe zuerst den Serverzustand. Beim erneuten Öffnen derselben Datei prüft der Assistent Host, Version und Image-ID neu. Nur bereits bestätigte passende Images werden übersprungen. Laufende Migrationsschritte zuerst klären. Es gibt keinen atomaren Rollback über alle Dienste. Das vorhandene Controls-Verfahren aktualisiert Python-Module im laufenden Celestia-Container mit Sicherungen. Nach einer Neuerstellung aus einem älteren Image müssen die Controls erneut eingespielt werden.

### PulseCore und Traefik

Der Standard-Owner verwendet weiter NGINX. Dieses Update installiert die Anzeige unter **Network Management → Gateways**. Es ersetzt keinen Listener, veröffentlicht keinen Metrik-Port und startet den Collector nur über ein gesondertes Compose-Overlay. Ein Owner ohne Traefik zeigt „Not configured“. Der bestehende Worker bleibt bei Version 2.0.1.

Für ein bestehendes Traefik-Projekt ist der geprüfte Baukontext `PulseCore-Traefik-2.0.2.tar.gz` im Update enthalten. Die [Anleitung für den Pilotbetrieb](../Extensions/Core/PulseCore/Content/Traefik/README.md) beschreibt den Export vom Mac, die beiden Compose-Varianten und die benötigten Rechte. Der Collector erfasst ein Zeitfenster pro Entry Point. Er verteilt keine Daten zwischen Hosts. Ein entfernter Host benötigt eine separat abgesicherte Übertragung zum Primary.

## 3 · Netze und Standby-Sitzungen

Ein Netzwerk hat seine eigene ID, Umgebung, Deployment, Shard und ein dediziertes kontrolliertes Gateway. Zwei Netzwerke können beide Production / Release sein. Ein weiterer Host im selben Netz wird unter **Servers** eingetragen. Er braucht keinen neuen Netzwerkeintrag.

```mermaid
sequenceDiagram
    participant U as Portal
    participant H as Heim-Primary
    participant A as Nova ID
    participant Z as Ziel-Primary
    U->>H: Erlaubte Netze für diese Anmeldung
    H-->>U: Heimnetz und freigegebene Ziele
    Note over U: Standby speichert nur IDs
    U->>H: Verzeichnis bei Auswahl erneut prüfen
    U->>A: Kurzlebiges Token für Netz, Umgebung, Deployment und Shard
    A-->>U: Minimiertes Zieltoken
    U->>Z: Ziel und aktuelle Rechte bestätigen
    alt Ziel bestätigt
        U->>U: Operatorfreigabe löschen und aktive Sitzung wechseln
        U->>A: Vorheriges Zieltoken widerrufen
    else Zugriff fehlt oder Ziel nicht erreichbar
        U->>U: Bisherige Auswahl behalten
    end
```

Die Web Foundation zeigt **Active**, **Standby** und **Selected**. Der Portalserver speichert die Auswahl verschlüsselt pro Anmeldung. Im Browser befinden sich weder Gateway-Zugangsdaten noch eine Sammlung von Tokens. Auth hält den minimierten Token-Kontext in Redis. Zieltoken gelten höchstens fünf Minuten und enden spätestens mit dem Eltern-Token. Die Primaries prüfen Rechte vor einem Wechsel und bei weiteren Anfragen. Ein Gerät wechselt unabhängig vom zweiten Gerät. Nach einem Wechsel benötigen administrative Vorgänge eine neue Operatorfreigabe. Alte Formulare können mit HTTP 409 abgewiesen werden. Lade den Tab neu und prüfe das Ziel. Bei entferntem Zugriff führt [Switch network](https://dashboard.network.epicnova.net/network/networks/) zurück zum Heimnetz.

**Einrichtung.** Ohne zusätzliche Konfiguration liefert der Owner nur sein eigenes Netz. Lege für weitere Netze auf jedem beteiligten Primary eine geprüfte `network-directory.json` neben dem Listener-Zertifikat ab. Auf dem Owner ist das `/etc/celestia-owner/secrets/celestia/network-directory.json`, Modus `0600` und derselbe Eigentümer wie bei `dashboard-owner.json`. Setze `local` auf die ID der jeweiligen Installation. Der Primary liest die Datei pro Anfrage neu. Es gibt noch keinen automatischen Abgleich zwischen unabhängigen Primaries.

Beispiel für ein Heimnetz und ein Partnernetz, dessen Zugang zunächst nur Netzwerkadministratoren erhalten. Verwende echte, intern erreichbare Endpunkte mit gültigem TLS und gemeinsamer Nova-ID-Autorität.

```json
{
  "schema": 2,
  "local": "owner",
  "networks": [
    {
      "id": "owner",
      "name": "Epic Nova",
      "party": "first",
      "environment": "production",
      "deployment": "release",
      "shard": "infra.auth-api",
      "gateway": "https://auth.api.epicnova.net",
      "permissions": []
    },
    {
      "id": "studio",
      "name": "Studio Sandbox",
      "party": "second",
      "environment": "staging",
      "deployment": "beta",
      "shard": "infra.auth-api",
      "gateway": "https://studio.network.epicnova.net",
      "permissions": []
    }
  ]
}
```

- In jedem Verzeichnis müssen IDs und Gateway-Ursprünge eindeutig sein. Zugelassen sind `auth.api.epicnova.net` und ein einzelner Hostname unter `network.epicnova.net`. Auch ein Partnernetz braucht einen von Epic Nova kontrollierten Gateway-Endpunkt. Ringe sind `internal`, `first`, `second`, `third`.
- Die lokale Zeile muss zum Primary passen. Dessen Portal muss den lokalen Endpunkt über `EPIC_NOVA_CONTROL_ORIGIN` kennen. `EPIC_NOVA_PORTAL_ENVIRONMENT` und `EPIC_NOVA_PORTAL_DEPLOYMENT` müssen zur Umgebung passen. Für das Beispiel auf dem zweiten Primary gelten `staging` und `beta`.
- Netzwerkadministratoren sehen alle registrierten Netze. Zusätzliche Zielrichtlinien werden bei der Tokenausstellung geprüft. Für andere Benutzer braucht das fremde Netz mindestens einen ausdrücklich vergebenen Berechtigungsbezeichner in `permissions`. Es gelten **alle** dort genannten Rechte plus `com.epicnova.permissions.environments.<environment>`, `com.epicnova.permissions.deployments.<deployment>` und `com.epicnova.permissions.shards.<shard>`. Das Heimnetz bleibt als Rückweg verfügbar.
- Diese Version verwendet einen Portalprozess mit serverseitigen Sitzungen. Für mehrere Portalreplikas braucht es einen gemeinsamen Sitzungsspeicher mit atomarem Wechsel und verteilter Sperre. Ein lokaler Paket-Mount des Heimnetzes bleibt im Partnernetz gesperrt.

## 4 · Weitere Server und Websites

Die folgende Einrichtung gilt für einen neuen Ubuntu-22.04-amd64-Host mit systemd. Das Worker-Archiv steckt auch im Owner-Paket. Die einmalige Vertrauensbasis ist pro Host nötig.

1. Im richtigen Netz **Network management → Servers → Add server** öffnen. Host-ID, Standort und erlaubte Ringe festlegen. Der Server steht zuerst auf **Pending**.
2. [Anmeldung am Primary einrichten](../Extensions/Orchestrators/CoreOrchestrator/Content/InfrastructureBoot/deploy/celestia/SERVER-REGISTRY.md). Den Zertifikatsfingerabdruck unabhängig vergleichen und bestätigen. Die getrennte Enrollment-CA, den privaten Listener und den Zugriff auf TCP 19443 ausschließlich im Verwaltungsnetz einrichten. Die Primary öffnet keine öffentliche SSH-Verbindung zum Worker.
3. Das Worker-Archiv vertraulich auf den neuen Host übertragen und die Prüfsumme vergleichen. Die [Beispielidentität](../Tools/DeploymentKit/fleet/identity.example.json) als Vorlage für `/root/identity.json` nutzen. Private Schlüssel auf dem Host belassen. Die Primary, Fleet und Package Service müssen erreichbar sein. Hostgebundene Tokens, Zertifikate, öffentliche Signaturschlüssel, erlaubte Rollen und Pakete gemäß [Worker-Anleitung](../Tools/DeploymentKit/fleet/README.md) eintragen. Das Archiv enthält keine individuellen Zugangsdaten.
4. Auf dem neuen Server aus dem Download-Verzeichnis starten. Die angepasste Identität muss bereits `root` gehören und Modus `0600` haben.

```bash
tar -xzf Celestia-Worker-Ubuntu22-amd64-2.0.1.tar.gz
cd Celestia-Worker/Tools/DeploymentKit
sudo sh fleet/install-barebone.sh /root/identity.json
sudo systemctl start celestia-bootstrap.service
sudo journalctl -u celestia-bootstrap.service -n 20 --no-pager
```

5. Der Timer erneuert die Anmeldung. **Verified** zeigt eine gültige Hostidentität. Für Docker `runtime` auf `docker` setzen, das freigegebene Image mit Digest festlegen und `prerequisites.allow_docker_install` sowie bei Bedarf `allow_image_pull` ausdrücklich aktivieren. Dann kann der Worker Docker selbst installieren. Der Standard ist systemd.
6. Eine passende Rolle in Fleet freigeben und die signierte Version im Paketdienst veröffentlichen. Ein reiner Katalogeintrag oder ein lokal gebautes Docker-Image genügt nicht. Wähle **Websites → Assign to server** für eine passende Plandomain oder eine verifizierte statische Website. Unter **Servers → Approve recipe** Ring, Version, Rolle, Paket, Prüfsumme und Laufzeit prüfen. Der Worker validiert Zuweisung und Signatur, bereitet die freigegebene Laufzeit vor und meldet das Ergebnis nach dem lokalen Healthcheck.
7. **Reported healthy** bestätigt die lokale Prüfung. Prüfe zusätzlich DNS, TLS und externe Erreichbarkeit, bevor du Verkehr umstellst. **Clear recipe** beendet die zukünftige Zuweisung. Laufende Dienste bleiben aktiv.

Das Update erteilt keine Rollen auf entfernten Hosts, installiert keine individuellen Schlüssel und delegiert keine öffentlichen Zonen. Für bereits freigegebene weitere Hosting-Zonen können Owner die geprüfte `dashboard_zones`-Konfiguration in `~/.celestia-owner/owner.json` über `python3 upgrade_controls.py --management --add-hosting-zones` aus dem InfrastructureBoot-Skriptordner ergänzen. Das ersetzt keine DNS-Delegation. Für neue Build-Rechte gilt die [Dienst-Richtlinie](../Extensions/Orchestrators/CoreOrchestrator/Content/InfrastructureBoot/scripts/OWNER-SERVICES.md).

## 5 · Funktionsprüfung und Grenzen

| Bereich | Gelieferter Stand | Vor produktiver Nutzung |
| --- | --- | --- |
| Konten und Aktivierung | Auth API → Invitations erstellt reservierte Konten mit Rollen. Der separate Registration-Code-Provider prüft den zehnstelligen Code. Nach Aktivierung übernimmt der Passwort-Provider. | Code innerhalb von 30 Minuten über einen verifizierten Kanal übergeben. Er wird kurz angezeigt, maximal fünf Versuche. Kein automatischer Mailversand der Einladung. Der Erst-Owner hat einen eigenen Bootstrap-Ablauf. |
| Auth-Bedienung | Rollen, Konten, Sitzungen, Daten, Shards und weitere Bereiche werden nach Rechten eingeblendet. Die zentrale API Registry enthält die veröffentlichten Operationen. | Die [separaten Auth-Rechte](OWNER-CONTROLS-UPDATE.md) prüfen. Manche Operationen verwenden den gemeinsamen Editor. Individuelle Ansichten fehlen noch für einzelne Endpunkte. |
| API Registry und OAuth | Geführte Nova-ID-Anmeldung, Antwortbindungen, Live-JSON, Fehleransichten, Freigaben für Network und Personal, erneute Autorisierung mit eingerichtetem zweiten Faktor. [74 Paare von Scopes und Berechtigungen](https://github.com/Epic-Nova/Auth-API/blob/5ea9955ff338a26997f2ddcc12efe1bc318e868c/docs/OAUTH-GRANTS.md). | **Eine Bestätigung im Registry-Client kann echte Rechte für bis zu 24 Stunden erteilen.** Nutze Testkonten. Organisationen und die Prüfung aller Ressourcen in allen nachgelagerten Diensten sind noch offen. |
| VPN und Gateway | Persönliche und delegierte WireGuard-Profile für aktive Konten mit frischer Verifikation. Öffentlicher VPN-Hinweis mit Ratenlimit ist vorbereitet. | [VPN, öffentliches TLS und Split DNS](OWNER-CONTROLS-UPDATE.md) gesondert aktivieren. Das private Dashboard bleibt im VPN. |
| Websites, Dienste und Planung | Plandomains werden mit Laufzeit und Paket verknüpft. APP_KEY gehört zum Dienst. Der Editor unterstützt verschiebbare Knoten, Routen und VPN-Zuordnungen. | Der Planer speichert Entwürfe. Er schaltet Routen noch nicht selbst live. Für unbekannte Container ist eine Zuordnung nötig. Schema 2 steuert die Ansichten, spezialisierte Komponenten haben weiterhin TypeScript-Code. |
| Storage, Paketdienst und CDN | Explorer für freigegebene Quellen, Pakete, Git und CDN. Storage verwaltet Anwendungsdaten. Signierte Pakete und CDN-Auslieferung haben eigene Dienste. | Für das getrennte [Storage-VPN](STORAGE-VPN.md) sind eigene Zertifikate, ein Netztest und eine bestätigte Registrierung nötig. Private Downloads benötigen eine eingebundene Registry. |
| Stalwart, Inbox und NovaVerse | Domains, Mailboxen, Passwortänderungen, MariaDB-Inbox und der Pixelplanet sind enthalten. | Mail-Worker und Absender einrichten, Zustellung mit Testpostfach prüfen. Erweiterte Konfiguration bleibt im Stalwart-Admin. |
| HTTP-Verkehr | PulseCore zeigt Anfragen pro Sekunde, 4xx, 5xx, mittlere Latenz und p95-Grenze. | Optionaler Traefik-Collector und aktueller privater Snapshot auf dem Primary. |
| Status | Auth- und Storage-Profile sowie Statusregistrierung. Der Probe-Client gehört dem aktivierten ersten Owner. Für Auth sind sechs empfohlene oder bis zu zwölf geprüfte GET-Abfragen wählbar. | Gemessen wird im Auth-Container. Antwortinhalte werden verworfen. Gateway und Storage brauchen eigene Messungen für belastbare Latenzen. |

Getestet wurden ein Linux-Client im Pseudoterminal, Browserläufe mit Testidentitäten, lokale Auth- und Primary-Tests und der extrahierte Worker. Die Installation auf dem persönlichen Mac, dem produktiven Owner und einem echten zweiten Host steht aus.
