# Celestia Nova im Developer Portal und im Client

[Projektübersicht](Zusammenfassung/UEBERSICHT.md) · [Webprojekt](https://github.com/Epic-Nova/Nova-Web-Foundation/tree/feature/celestia-control/apps/network-portal) · [Terminal](../Extensions/Core/AegisCore/README.md#manage-infrastructure) · [Mobilansicht](Abbildungen/network-mobile.png) · [Offene Arbeiten](DASHBOARD-BACKLOG.md)

Öffne im Developer Portal **Celestia → Connect to Celestia** unter `/network/control/`. Prüfe das Gateway und bestätige die angezeigte Sitzung. Im nativen Client führt **Connect to network → Dashboard → Infrastructure** zum gleichen Katalog. Die Ansichten unten stammen aus einem isolierten Testnetz. Sie zeigen keine Produktionsdaten.

![Vier auswählbare Netzbereiche und das Detailfenster einer Dienstinstanz](Abbildungen/network-control.png)

Die vier Ringe filtern **Internal**, **First party**, **Second party** und **Third party**. Die Zahl am Ring zählt sichtbare Ressourcen. Die Anzeige rechts filtert nach gemeldetem Zustand. Gruppenzugehörigkeit gewährt keine Rechte. Für den gewählten Betreiber erscheinen nur die freigegebenen Netze, Objekte und Aktionen. Bei einer Website bedeutet die aktive Version, dass die Freigabe umgeschaltet wurde. Die Prüfung der öffentlichen HTTPS-Erreichbarkeit bleibt separat.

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
| Mesh und Gateway | Dienstgewicht ändern, offline nehmen, zurückholen, Grenzen und Zielzeit des Pools zur Abstimmung vorschlagen |
| DNS | Zone und SOA, Records anlegen, ändern und entfernen, archivierte Revision wiederherstellen, Refresh und Erreichbarkeit prüfen |
| Mail | Freigegebene Domains und Mailboxen, Anmeldesperren, Aliase und Quoten |
| VPN und Zertifikate | Persönliches WireGuard-Profil als `.conf` und freigegebene Zertifikate als PEM. Für geschützte Dateien ist eine persönliche frische Bestätigung erforderlich. |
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
    P --> C["Erlaubte Ziele und Befehle · Schema 1"]
    C --> R["Vorschau · 30 Sekunden · einmalig"]
    R -->|Instanzrevision| M["Mesh · Gewicht und Zustand"]
    R -->|Auftrag mit Revision| D["Worker · DNS, Mail, Pools, Fleet, Backup"]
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

Web, Terminal und Gateway wurden lokal geprüft. Auth-Entscheidungen und öffentliche DNS-Antworten im Browserlauf sind Testdaten. Die DNS-Bearbeitung, PostgreSQL, der Webserver und der KeyForge-Download mit Testaussteller haben separate Prüfungen. Externes DNS, Produktions-TLS, reale Konten und der produktive 2FA-Aussteller bleiben für Staging offen. Die Schalter liefern einen Rechtshinweis und einen Portalzugang. Cookie-Consent, juristische Freigabe und ein Login in der Kundenanwendung gehören zur jeweiligen Website.

Die Operatorsitzung läuft höchstens fünf Minuten. Bei langen Uploads begrenzen die 10.752-Byte-Blöcke und die Netzlaufzeit die erreichbare Größe. Bei einem Abbruch die freigegebene Version kontrollieren und den Upload unter einer frischen Sitzung wiederholen. Die automatische Wiederholung ist auf eine ausdrücklich bestätigte Drosselung begrenzt. PHP-Prozesse, Composer, Git-Builds, Secrets und Datenbankmigrationen für fremde Anwendungen benötigen eine getrennte Ausführungsumgebung. Die [Staging-Liste](Zusammenfassung/07-Aktueller-Stand.md) bleibt bestehen.
