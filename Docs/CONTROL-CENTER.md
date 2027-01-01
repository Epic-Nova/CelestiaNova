# Celestia Nova im Developer Portal und im Client

[Projektübersicht](Zusammenfassung/UEBERSICHT.md) · [Webprojekt](https://github.com/Epic-Nova/Nova-Web-Foundation/tree/feature/celestia-control/apps/network-portal) · [Terminal](../Extensions/Core/AegisCore/README.md#manage-infrastructure) · [Mobilansicht](Abbildungen/network-preferences.jpg) · [Offene Arbeiten](DASHBOARD-BACKLOG.md)

Öffne im Developer Portal **Network management → Celestia → Connect to Celestia** unter `/network/control/`. Prüfe das Gateway und bestätige die angezeigte Sitzung. Im nativen Client führt **Connect to network → Anmeldung → Dashboard** zum gleichen Katalog. Die Abbildungen verwenden isolierte Testdaten. Die Detailansichten zu Netzringen, VPN und Websites zeigen noch das frühere Layout.

[Portal und Primary aktualisieren](../Extensions/Orchestrators/CoreOrchestrator/Content/InfrastructureBoot/scripts/OWNER-CONTROLS.md) · [APIs](Abbildungen/network-apis.jpg) · [Mobilmenü](Abbildungen/network-preferences.jpg)

![Einstieg für Netzwerkadministratoren im Developer Portal](Abbildungen/network-management.jpg)

## DNS, Nova ID und Posteingang

Die [Update-Anleitung](OWNER-UPDATE.md) beschreibt den Wechsel für bestehende Installationen. Unter [DNS](https://dashboard.network.epicnova.net/network/control/dns/) lassen sich die Datensätze einer Zone nach Typ und Quelle durchsuchen. Bei der Bearbeitung zeigt das Portal alle für diesen Vorgang freigegebenen Felder. Cloudflare-verwaltete Einträge bleiben schreibgeschützt. Öffne [Settings](https://dashboard.network.epicnova.net/network/settings/) für die Kontoverwaltung aus der aktiven Sitzung. Die [Team-Inbox](https://epicnova.net/inbox) ist in NovaVerse mit eigener Berechtigung erreichbar.

## Navigation und Control depth

Nach der Anmeldung findest du oben rechts im **Menu** (☰) die Auswahl **Control depth**, **Settings** und **Sign out**. Unter **Settings → Epic Nova** öffnest du die Nova-ID-Kontoverwaltung. Die Einstellungen zeigen auch die für dein Konto freigegebene OAuth-Clientverwaltung. Auf großen Bildschirmen stehen die Kategorien in der Kopfzeile, auf kleinen Bildschirmen im Menü unter den Kontoeinstellungen.

| Stufe | Ansicht in Celestia |
| --- | --- |
| **Auto** | Netzbereiche, Dienstzustand und persönlicher Zugang. **Explore resources** öffnet die Ressourcenliste. |
| **Minimal** | Ressourcenliste, wichtigste Details und häufige Aktionen |
| **Normal** | Zusätzliche Dienst- und Bereitstellungseinstellungen |
| **Intermediate** | Ressourcenlimits, Routing und Wiederherstellung |
| **Advanced** | Alle freigegebenen Felder und Aktionen einschließlich der Schlüsselreferenzen |

Die Auswahl gilt sofort und schließt das Menü. Der Browser speichert sie lokal, sofern der Speicher verfügbar ist. **Show all settings** und **Show … more actions** wechseln ebenfalls zu **Advanced**. Mit Escape oder einem Klick außerhalb schließt du das Menü ohne Änderung. Die Stufe ändert weder Berechtigungen noch die Konfiguration auf dem Server.

**Network management** unter `/network/management/` ist nur für Netzwerkadministratoren sichtbar. Der Server prüft die Rolle über Nova ID auch beim direkten Seitenaufruf. Hier findest du **Celestia**, **Network**, **Status**, **Packages** und **Scaling** sowie die Bereiche **Live services**, **Services**, **Websites**, **DNS**, **Mail**, **VPN**, **KeyForge**, **Certificates**, **Gateways**, **Fleet** und **Backups**. Unter **Packages → Installed** stehen die im Plan festgelegten Paketversionen. Ein Eintrag im Plan allein sagt nichts über den aktuellen Zustand eines Dienstes aus.

- Unter **APIs → First Party** öffnen die Kacheln **Auth API** und **Storage API** die jeweiligen Arbeitsbereiche. **APIs → Second Party → CTO Employee API** zeigt die im aktiven Deployment veröffentlichten API-Operationen.
- Für eigene Websites öffnest du **Network management → Websites**. Für Partnerprojekte führt **Websites** in der Hauptnavigation zum gleichen Ablauf mit den freigegebenen Partnernetzen.
- **Network management → Services** erstellt Images für interne und eigene Dienste. **Services** in der Hauptnavigation zeigt die freigegebenen Dienste der Partnernetze. **New service** setzt ein vom Betreiber [freigegebenes Service-Bundle](../Extensions/Orchestrators/CoreOrchestrator/Content/InfrastructureBoot/scripts/OWNER-SERVICES.md) voraus. Der Build erzeugt ein lokales Image. Bereitstellung und Verkehrsumschaltung folgen separat.

Die beiden Partnerbereiche benötigen für Änderungen ebenfalls eine gültige Operatorsitzung und passende Freigaben. Die Übersicht unter **Celestia** umfasst alle dem Betreiber zugewiesenen Netze.

![Vier auswählbare Netzbereiche und das Detailfenster einer Dienstinstanz](Abbildungen/network-control.png)

Die vier Ringe filtern **Internal**, **First party**, **Second party** und **Third party**. Die Zahl am Ring zählt sichtbare Ressourcen. Die Anzeige rechts filtert nach gemeldetem Zustand. Gruppenzugehörigkeit gewährt keine Rechte. Für den gewählten Betreiber erscheinen nur die freigegebenen Netze, Objekte und Aktionen. Bei einer Website bedeutet die aktive Version, dass die Freigabe umgeschaltet wurde. Die Prüfung der öffentlichen HTTPS-Erreichbarkeit bleibt separat.

## Öffentliches DNS mit Cloudflare

Bei externer Delegation kannst du Cloudflare weiterverwenden. Der [DNS-Dienst](../Extensions/Orchestrators/CoreOrchestrator/Content/InfrastructureBoot/scripts/OWNER-DNS.md) erhält einen eigenen, auf die ausgewählten Zonen beschränkten Token. Prüfe den Bestand zuerst mit Lesezugriff. Wähle anschließend im Portal **Advanced → Network management → DNS** und filtere nach Zone, Typ und Proxy-Status. Sobald Schreibrechte eingerichtet sind, kannst du Records anlegen, bearbeiten und löschen. Eine zwischenzeitliche Änderung verwirft die Vorschau. Die Felder und die zulässigen Proxy-Optionen kommen aus dem [Anbieterschema](../Extensions/Orchestrators/CoreOrchestrator/Content/InfrastructureBoot/scripts/owner_dns_records.json). Delegation und DNSSEC beim Registrar bleiben getrennte Aufgaben.

## VPN und weitere Menüs

[Menükatalog](../Extensions/Orchestrators/CoreOrchestrator/Content/InfrastructureBoot/deploy/celestia/dashboard-menus.json) · [JSON-Schema](../Extensions/Orchestrators/CoreOrchestrator/Content/InfrastructureBoot/deploy/celestia/dashboard-menus.schema.json) · [KeyForge einrichten](../Extensions/Orchestrators/CoreOrchestrator/Content/InfrastructureBoot/deploy/celestia/dashboard_keys.md)

Öffne im Portal **Network management → VPN** unter `/network/control/vpn/` oder im Terminal **Infrastructure → VPN profiles**. Der Primary liefert die verfügbaren Aktionen und prüft beim Aufruf erneut die Rechte. Der Link im Portal bleibt auch bei leerer Liste sichtbar. Ist der Dienst unerreichbar, erscheint ein eigener Hinweis.

![Persönliches VPN-Profil aus einer isolierten Testumgebung](Abbildungen/network-vpn.png)

Für den persönlichen Zugang zum Dashboard richtet der Betreiber nach dem Portal- und Primary-Upgrade mit `enable_vpn.py` einen eigenen WireGuard-Zugang ein. Dafür müssen UDP 51821 und die Zwei-Faktor-Anmeldung über Nova ID verfügbar sein. Der ursprüngliche Betreibertunnel bleibt für SSH und die Stalwart-Verwaltung erforderlich. Die [VPN-Anleitung](../Extensions/Orchestrators/CoreOrchestrator/Content/InfrastructureBoot/scripts/OWNER-VPN.md) beschreibt die Voraussetzungen und die Ersteinrichtung des Authenticators.

1. **New VPN profile** wählen, einen eindeutigen Gerätenamen eintragen und mit einem frischen sechsstelligen Code bestätigen. Einen bereits zur Anmeldung verwendeten Code kannst du nicht erneut verwenden.
2. Die einmalig ausgegebene `.conf` enthält den privaten Geräteschlüssel. Importiere sie ausschließlich auf dem benannten Gerät. Für ein bereits separat über KeyForge zugewiesenes Profil wählst du **Download .conf** und bestätigst den Download mit deinem zweiten Faktor.
3. Bei Verlust der Datei oder Ausmusterung des Geräts in **Intermediate** oder **Advanced** das eigene Gerät auswählen, **Revoke device** prüfen und bestätigen. Der Widerruf des gerade genutzten Tunnels kann die Verbindung sofort trennen. Bei Bedarf anschließend ein Ersatzprofil anlegen.
4. Unter **Certificates** den Fingerabdruck des öffentlichen Root-Zertifikats über einen unabhängigen Kanal prüfen. Nur dann das PEM als vertrauenswürdig importieren. Geschützte Serverzertifikate erfordern eine eigene Bestätigung.

Das Feld `menus` im Beispiel hält alle elf Bereiche auch ohne Einträge im Ressourcenkatalog des Primary sichtbar. Ohne dieses Feld richtet sich der Katalog nach den Zuweisungen. Ein angeheftetes Menü verleiht keine Berechtigung. Für separat zugewiesene KeyForge-Downloads müssen der Download-Worker eingerichtet, `"keys": true` für das jeweilige Konto gesetzt und das Netz freigegeben sein. Die Beispielkonfiguration unten gewährt nur die Website-Funktion.

## Container und Anwendungsschlüssel

Auf unterstützten Betreiberinstallationen richtet `upgrade_controls.py --management` den Verwaltungsdienst ein. Plane für das [Upgrade von Portal und Primary](../Extensions/Orchestrators/CoreOrchestrator/Content/InfrastructureBoot/scripts/OWNER-CONTROLS.md) eine kurze Unterbrechung ein. Unter **Live services → Tune container** kannst du ab **Intermediate** die Neustartrichtlinie und auf geeigneten Hosts die CPU-Gewichtung anpassen.

Öffne **KeyForge** oder wähle in **Advanced** neben der `APP_KEY`-Referenz des Laravel-Dienstes **KeyForge**. Jede Anwendung hat ihre eigenen Versionen. Das Portal zeigt Referenzen und Fingerabdrücke. Die Schlüssel bleiben auf dem Host.

1. **Save running key in KeyForge** übernimmt den laufenden Schlüssel, falls er noch nicht hinterlegt ist.
2. **Create key version** erzeugt eine neue Version mit dem gewählten Namen.
3. **Assign version** merkt diese Version vor. Die Auswahl `current` hebt die Vormerkung auf. Der laufende Schlüssel und die gespeicherten Daten bleiben bis zur gesonderten Rotation unverändert.

Für eine einzelne unterstützte `auth-api`-Instanz beschreibt die [Anleitung zur Schlüsselrotation](../Extensions/Orchestrators/CoreOrchestrator/Content/InfrastructureBoot/scripts/OWNER-ROTATION.md) die Einrichtung mit `enable_rotation.py` und die Wiederherstellung. Prüfe vorab, ob sich Datenbank und Schlüssel aus der Sicherung wiederherstellen lassen. Plane für die erneute Verschlüsselung eine Ausfallzeit der Auth API ein. Wähle in **Advanced** unter **KeyForge** den Dienst `auth-api`, aktiviere die Rotation in **Rotation settings** und führe **Check encrypted records** aus. Prüfe das Ergebnis und die vorgemerkte Version, bevor du **Rotate Auth key** bestätigst. Kontrolliere danach den Auftragsstatus und die Erreichbarkeit des Dienstes.

## Eine Website veröffentlichen

1. **New site** öffnen, das zugewiesene Netz wählen und Projektname sowie Domain eintragen. Das Projekt braucht keine Nova-Konfiguration. Der Primary legt die Projektdatei und einen eigenen Bestätigungstext an. Bei einer eigenen Unterzone hat die längste passende Freigabe Vorrang. Ein neues Netz erbt bei einem Betreiberwechsel keine alten Releases.
2. Beim Registrar die im Projekt aufgeführten Nameserver eintragen. Für eine delegierte Unterzone die NS-Einträge in der Elternzone setzen. In **DNS** die A- und AAAA-Adressen und den TXT-Wert von `_celestia.<domain>` eintragen. **Set DNS records** erscheint, wenn das passende DNS-Profil die kombinierte Aktion anbietet. Eine DNS-Vorschau vor dem Schreiben prüfen. Bei **Queued** das Ergebnis unter **Last job** abwarten.
3. **Check DNS** prüft die NS-Ziele der Zone, alle Adressen und die TXT-Bestätigung über den Resolver des Primary. Bei früheren DNS-Werten erst deren TTL abwarten. Der HTTPS-Eingang muss die Domain mit einem passenden Zertifikat an den [privaten Webserver](../Extensions/Orchestrators/CoreOrchestrator/Content/InfrastructureBoot/deploy/celestia/dashboard_origin.md) weitergeben.
4. **Upload release** übernimmt eine einzelne HTML-Datei als `index.html` oder ein gebautes ZIP mit `index.html` im Stamm. Die hochgeladene Kopie liegt zunächst außerhalb der Live-Version. Bis zu 16 MiB Upload, 48 MiB entpackt und 2.048 ZIP-Einträge. Der Server prüft Dateinamen, Format, Größe, Konto und SHA-256. Entpackte Dateien bleiben statisch. Browser-Skripte brauchen eine explizite Freigabe für den konkreten Host.
5. Die beiden Schalter sind optional und zunächst aus. Sie erscheinen, sobald der Betreiber die jeweiligen HTTPS-Ziele eingerichtet hat. Der Banner verlinkt auf den Rechtstext. **Add Nova login** öffnet die Kontoverwaltung im Portal. Dort kann eine vorhandene Nova-ID-Sitzung weiterlaufen. Bei Bedarf erscheint die Anmeldung. Eine Kundendomain bekommt weder das Portal-Cookie noch einen Anmeldetoken. Eine eigene Anmeldung in der Kundenanwendung würde einen separaten OAuth-Client erfordern.
6. **Review → Confirm change** bereitet die Version vor. Danach **Publish release** separat bestätigen. Celestia prüft DNS erneut und schaltet die aktive Version atomar um. **Visit site** öffnet den öffentlichen HTTPS-Namen im Browser. **Roll back** bietet zuvor veröffentlichte Versionen an. **Suspend site** nimmt die Website aus der Auslieferung. Pro Projekt bleiben bis zu sechs Builds und die letzten sechs Release-Aktionen erhalten.

![Optionale Nova-Ergänzungen für ein hochgeladenes Projekt](Abbildungen/network-onboarding.png)

Die Einfügepunkte sind optional. Ohne expliziten Seitenpfad verwendet Celestia die markierten HTML-Seiten. Fehlt auch die Markierung, landet der Banner in `impressum.html` oder ersatzweise `index.html`, der Kontolink in `index.html`. Ein expliziter Pfad begrenzt die Änderung auf eine vorhandene Seite. Das Beispiel lässt sich direkt in das Markup der Website übernehmen.

```html
<nav><!-- nova:account --></nav>
<main>…</main>
<footer><!-- nova:legal --></footer>
```

[Freigaben, Formate und Ziele](../Extensions/Orchestrators/CoreOrchestrator/Content/InfrastructureBoot/deploy/celestia/dashboard_ops.md#nova-banner-und-konto-link) · [Beispiel mit Schaltern](Beispielsite/index.html)

## Was beide Clients steuern

| Bereich | Freigaben im Katalog |
| --- | --- |
| Services | Freigegebene Service-Images bauen und die Image-ID prüfen |
| Dienste und Gateways | Dienstgewicht ändern, offline nehmen, zurückholen, Grenzen und Zielzeit des Pools zur Abstimmung vorschlagen. Bei verwalteten Containern Neustart und CPU-Gewichtung anpassen. |
| DNS | Zone und SOA, Records anlegen, ändern und entfernen, archivierte Revision wiederherstellen, Refresh und Erreichbarkeit prüfen |
| Mail | Freigegebene Domains und Mailboxen, Anmeldesperren, Aliase und Quoten |
| VPN und Zertifikate | Eigenes WireGuard-Gerät registrieren oder widerrufen, persönliche Profile als `.conf` und freigegebene Zertifikate als PEM herunterladen |
| KeyForge | Laravel-Schlüssel je Dienst übernehmen, Versionen erstellen und zuweisen, freigegebene Auth-Rotation prüfen und bestätigen |
| Fleet und Pakete | Rollen zuweisen und abgleichen, ein vorbereitetes signiertes Paket aus der Betreiberablage veröffentlichen |
| Backups und Staging | Sicherung starten, Zustand prüfen, freigegebene Daten abgleichen, Nutzerfelder separat autorisieren |
| Websites | Projekt anlegen, DNS prüfen, HTML oder ZIP übertragen, Nova-Ergänzungen, Freigabe, Rücknahme und Sperre |

Die [Dienstprofile](../Extensions/Orchestrators/CoreOrchestrator/Content/InfrastructureBoot/deploy/celestia/dashboard_ops.md#profile-optionen-und-befehle) beschreiben die einzelnen Berechtigungen. Das [KeyForge-Profil](../Extensions/Orchestrators/CoreOrchestrator/Content/InfrastructureBoot/deploy/celestia/dashboard_keys.md) beschreibt den zweiten Faktor. Die bestehenden eigenständigen Webbereiche für API-Katalog, CDN und Storage gehören weiter zum Portal. Die gemeinsame Steuerung im Terminal deckt den hier aufgeführten Katalog ab.

## Steuerweg

```mermaid
flowchart TD
    W["Developer Portal · /network/control/"] -->|Nova ID und Bestätigung| G["Rust-Gateway"]
    T["Celestia Client · Infrastructure"] -->|Gerätefreigabe| G
    G -->|mTLS · Operator-Token| P["Celestia Primary"]
    P -->|Rolle und Sitzung prüfen| A["Auth-API"]
    B["Elf Menüdefinitionen · Schema 1"] --> P
    P --> C["Freigegebene Bereiche, Ziele und Befehle"]
    C --> R["Vorschau · 30 Sekunden · einmalig"]
    R -->|Instanzrevision| M["Mesh · Gewicht und Zustand"]
    R -->|Auftrag mit Revision| D["Worker · DNS, Mail, Pools, Fleet, Backup"]
    R --> V["Betreiberdienste · Container, APP_KEY, Rotation und VPN-Widerruf"]
    R --> S["Projekt · DNS und ZIP prüfen"]
    S -->|Aktive Version| O["Privater Webserver"]
    H["HTTPS-Eingang der Kundendomain"] -->|Freigegebener Host| O
    C -->|Persönliche Datei| K["KeyForge · Gerätebindung und 2FA"]
    K -->|Nur die freigegebene Datei| G
    D -->|Zustand und Auftragsergebnis| P
```

[Primärdienst](../Extensions/Orchestrators/CoreOrchestrator/Content/InfrastructureBoot/deploy/celestia/dashboard.py) · [Webschema](https://github.com/Epic-Nova/Nova-Web-Foundation/blob/feature/celestia-control/src/workspace.ts) · [Browserprüfung](../Extensions/Orchestrators/CoreOrchestrator/Content/InfrastructureBoot/scripts/test-dashboard.cjs)

## Einrichtung im Testnetz

1. [Mesh-Steuerung](../Extensions/Orchestrators/CoreOrchestrator/Content/InfrastructureBoot/deploy/celestia/MESH-CONTROL.md) aktivieren. Der Benutzer braucht `com.epicnova.roles.network-administrator` und einen eigenen Eintrag in `mesh-control.json`. Eine leere Zielliste erlaubt dem Konto keine direkten Verkehrsänderungen. Die zusätzlichen Dashboard-Rechte kommen aus der zweiten Konfiguration. Ohne Konfiguration bleibt der Zugang geschlossen.
2. `CELESTIA_DASHBOARD_FILE=/etc/celestia/dashboard.json` am Primary setzen. Die Datei gehört dem ausführenden Dienstkonto, Modus `0600`. Das Beispiel verwendet reservierte Testwerte. Die Konto-UUID ersetzen. Berechtigungen pro Netz ausdrücklich vergeben. Ein sauberes, privates Verzeichnis für `sites.root` anlegen, Modus `0700`, identische UID. Bei der [Compose-Konfiguration](../Extensions/Orchestrators/CoreOrchestrator/Content/InfrastructureBoot/deploy/mesh-registry.compose.yaml) liegt die Konfiguration unter `node`. Das Beispiel verwendet den bereits eingebundenen Pfad `registry/sites`. Für die statische Auslieferung nur dieses Unterverzeichnis schreibgeschützt weitergeben.
3. [Dienstprofile und lokale Worker](../Extensions/Orchestrators/CoreOrchestrator/Content/InfrastructureBoot/deploy/celestia/dashboard_ops.md) nach Bedarf ergänzen. Ein Worker prüft den letzten Stand und die Betreiberfreigabe nochmals bei Ausführung. Lokale Verzeichnisse werden durch eine Wahl des Primary nicht repliziert. Bis zur Einrichtung eines konsistenten Speichers pro Website nur einen schreibenden Standort aktivieren. Bei einer unklaren Antwort zuerst neu laden und die Revision oder Auftragskennung kontrollieren.
4. Das [Webprojekt einrichten](https://github.com/Epic-Nova/Nova-Web-Foundation/blob/feature/celestia-control/apps/network-portal/README.md#celestia-network-control). `EPIC_NOVA_CONTROL_ORIGIN` zeigt auf das freigegebene Gateway derselben Auth-Umgebung. Der Portalprozess benötigt separat den direkten Auth-Ursprung. `NATIVE_DEVICE_VERIFICATION_URI` muss exakt dem Portal-Ursprung mit `/network/device/` entsprechen. Das reine lokale Anmeldeprofil startet noch keinen Mesh-Steuerdienst.
5. Für die Website den [Webserver und den TLS-Proxy](../Extensions/Orchestrators/CoreOrchestrator/Content/InfrastructureBoot/deploy/celestia/dashboard_origin.md) konfigurieren. Die Anzeige von Live-Versionen setzt keinen Registrar, keinen externen HTTPS-Listener und keine Datenbank auf.

```json
{
  "schema_version": 1,
  "networks": {
    "core": {"party":"internal","label":"Core","owner":"Operations"},
    "first": {"party":"first","label":"Epic Nova","owner":"Epic Nova"},
    "studio": {"party":"second","label":"Partner studio","owner":"Partner"},
    "customer": {"party":"third","label":"Customer","owner":"Customer"}
  },
  "operators": {
    "255d89a9-1256-4491-b4fd-d708660e2bd0": {
      "networks": ["core","first","studio","customer"],
      "menus": ["instances","gateways","sites","dns","mail","vpn","certificates","fleet","backups","keyforge","services"],
      "sites": ["customer"]
    }
  },
  "sites": {
    "root": "/var/lib/celestia/registry/sites",
    "zones": {
      "customer.example": {
        "network":"customer",
        "subdomains":true,
        "addresses":["192.0.2.10"],
        "nameservers":["ns1.example.net","ns2.example.net"]
      }
    },
    "integrations": {
      "legal_url":"https://legal.example.net/notice",
      "account_url":"https://portal.example.net/network/?account-settings=open"
    }
  }
}
```

## Abnahmegrenzen

Web, Terminal und Gateway wurden lokal geprüft. Auth-Entscheidungen und öffentliche DNS-Antworten im Browserlauf sind Testdaten. Der Browserlauf prüft das leere VPN-Menü und den KeyForge-Download mit einem Testaussteller. Ein zweiter Lauf mit Testdiensten prüft Profilanlage und Widerruf, DNS-Eingaben, Dienstassistent, Schlüsselzuweisung und den Bestätigungsablauf für die Rotation. Diese Tests verändern keine produktiven Daten. Der Rust-Koordinator wurde separat mit Laravel und SQLite geprüft. Die vollständige Umschaltung eines laufenden Auth-Dienstes einschließlich Wiederherstellung bleibt in Staging abzunehmen. Ein falscher Code wurde abgelehnt und das freigegebene Profil über die SHA-256-Prüfsumme verglichen. DNS-Bearbeitung, PostgreSQL und privater Webserver haben separate Prüfungen. Externes DNS, Produktions-TLS, reale Konten und der produktive 2FA-Aussteller bleiben für Staging offen. Die Schalter liefern einen Rechtshinweis und einen Portalzugang. Cookie-Consent, juristische Freigabe und ein Login in der Kundenanwendung gehören zur jeweiligen Website.

Die Operatorsitzung läuft höchstens fünf Minuten. Bei langen Uploads begrenzen die 10.752-Byte-Blöcke und die Netzlaufzeit die erreichbare Größe. Bei einem Abbruch die freigegebene Version kontrollieren und den Upload unter einer frischen Sitzung wiederholen. Die automatische Wiederholung ist auf eine ausdrücklich bestätigte Drosselung begrenzt. PHP-Prozesse, Composer, Git-Builds, Secrets und Datenbankmigrationen für fremde Anwendungen benötigen eine getrennte Ausführungsumgebung. Die [Staging-Liste](Zusammenfassung/07-Aktueller-Stand.md) bleibt bestehen.
