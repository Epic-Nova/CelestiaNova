# Dienste über Dashboard und Terminal steuern

[Mesh-Zugang einrichten](MESH-CONTROL.md) · [Katalog und Bestätigung](dashboard.py) · [Lokaler Worker](dashboard_ops_worker.py) · [Prüfungen](dashboard_ops_tests.py)

Beide Oberflächen lesen dieselben freigegebenen Felder und Aktionen. Pro Profil steht genau ein Ziel im Katalog. Für zwei Mandanten mit unterschiedlichen Domains zwei getrennte Profile anlegen. Ein Benutzer darf einen Netzbereich sehen, ein Profil lesen und darin einzelne Aktionen ausführen. Diese drei Freigaben müssen zusammenpassen. Aufträge für externe Programme laufen außerhalb des HTTP-Prozesses. Eine Bestätigung mit **Queued** heißt, dass der Auftrag beim Primary eingetragen ist. Nach der Ausführung die Ansicht aktualisieren und die Auftrags-ID sowie das Ergebnis unter **Last job** prüfen.

## Erstes Profil für eine autorisierte Zone

Auf dem Primary die private Datei aus `CELESTIA_DASHBOARD_FILE` um die folgenden Abschnitte ergänzen. Das Beispiel zeigt die vollständige Freigabe für ein einziges Netzwerk und eine bereits gebundene Testzone. Kontokennung und alle lokalen Pfade anpassen. Die Netzadministratorrolle, aktuelle Auth-API-Sitzung, die separate Anmeldung des Gateways über mTLS und die Kontofreigabe in der Mesh-Konfiguration sind zusätzlich erforderlich.

```json
{
  "schema_version": 1,
  "networks": {
    "first": { "party": "first", "label": "Epic Nova", "owner": "Operations" }
  },
  "operators": {
    "255d89a9-1256-4491-b4fd-d708660e2bd0": {
      "networks": ["first"],
      "profiles": { "mirai": ["dns.add", "dns.edit", "dns.probe"] }
    }
  },
  "operations": {
    "profiles": {
      "mirai": {
        "kind": "dns",
        "network": "first",
        "label": "mirai.epicnova.net",
        "directory": "/var/lib/celestia-dashboard/mirai",
        "runtime": "/var/lib/celestianova/dns",
        "backend": "postgresql",
        "zone": "example.test",
        "commands": ["dns.add", "dns.edit", "dns.remove", "dns.zone", "dns.restore", "dns.refresh", "dns.probe"]
      }
    }
  }
}
```

Die Profil-ID ist ein kleingeschriebener Registry-Name. Ein Eintrag `"mirai": []` in der Kontofreigabe erlaubt nur das Lesen. Ein fehlender Eintrag verbirgt das Profil. Jedes Profil braucht ein eigenes lokales Verzeichnis mit Modus 0700 und getrennten Sperren. Dashboard-Konfiguration und private JSON-Dateien gehören der Dienst-UID mit Modus 0600. Keine Symlinks. Der HTTP-Dienst liest die freigegebenen Zustandsdateien. Dem separaten Worker die tatsächlich benötigten KeyForge-Verweise, Credentials, VPN-Zugänge und Leserechte nur für den jeweiligen Auftrag bereitstellen. Das Dashboard bekommt keinen Docker-Socket.

Beispiel für einen Dienst auf demselben Linux-Host mit installiertem Celestia-Laufzeitpaket, einmal manuell unter der bereits eingerichteten Dienstidentität starten. Die produktive Überwachung übernimmt der vorhandene Dienstmanager.

```sh
umask 077
export CELESTIA_DASHBOARD_FILE=/etc/celestia/dashboard.json
export CELESTIA_SERVER_REGISTRY_CONFIG=/etc/celestia/registry.json
export LD_LIBRARY_PATH=/opt/celestianova/Binaries:/opt/celestianova/lib
install -d -m 0700 /var/lib/celestia-dashboard/mirai
worker=/opt/celestianova/Extensions/Orchestrators/CoreOrchestrator/Content/InfrastructureBoot/deploy/celestia/dashboard_ops_worker.py
python3 -B "$worker" mirai --once
python3 -B "$worker" mirai
```

`--once` aktualisiert die Anzeige und verarbeitet gegebenenfalls den ausstehenden Auftrag. Für einen abweichenden Paketpfad `--runtime` mit absolutem Pfad verwenden. HTTP-Dienst und Worker müssen die gleichen privaten Dateien unter denselben absoluten Pfaden und derselben UID sehen. Nur der Worker benötigt die jeweiligen Dienstprogramme. Wird er neben einem Container eingesetzt, das private Profilverzeichnis in den Primary einbinden. Der Befehlsweg ist lokal und benötigt für DNS oder Mail das passende Runtime-Verzeichnis am Einsatzort. Er stellt keine allgemeine Fern-Shell bereit. Für entfernte Ziele sind ausschließlich die nachstehend benannten Dienst-Clients vorgesehen. Auf einem zweiten Standort das Profil nur aktivieren, wenn die zugrunde liegende Dienstanbindung und Schreibzuständigkeit dort eindeutig sind.

## Profile, Optionen und Befehle

Für jeden Eintrag sind `kind`, `network`, `label`, `directory` und die Liste `commands` nötig. Den gleichen Befehl zusätzlich je Account zulassen. Pfade, Domainnamen, Dienstkonten und Client-Konfigurationen kommen aus der geschützten Betreiberdatei. Kennwörter, Zugangsdateien und Befehlszeilen gehören in kein Formular.

| kind | Feste Zusatzfelder | Verfügbare Befehle und Wirkung |
| --- | --- | --- |
| `dns` | `runtime`, `backend` als `postgresql` oder `local`, `zone` als exakter Kleinbuchstabenname ohne Schlusspunkt, optional `offset` ab 0 | `dns.zone` für SOA, Standard-TTL und Anlage der genehmigten Zone, `dns.add`, `dns.edit`, `dns.remove` für Records, `dns.restore` für eine archivierte Zonenrevision, `dns.refresh` für PostgreSQL und `dns.probe` für SOA über TCP und UDP. |
| `mail` | `runtime`, `mail_profile`, `domain`, optional `domain_position`, `user_position`, `mailboxes` | `mail.domain-create`, `mail.domain-enable`, `mail.domain-disable`, `mail.user-create`, `mail.user-lock`, `mail.user-unlock`, `mail.user-quota`, `mail.alias-create`. Die Anzeige filtert Domänen und normale Mailboxen vor Ausgabe. |
| `gateways` | `config` mit Pfad zur [Admin-Konfiguration der Gateway-Koordination](../../../../../../Services/Infrastructure/NovaLoadBalancerService/Content/Coordination/README.md) | `gateway.propose` reicht Minimum, Maximum und Zielzeit mit der angezeigten Anforderungsrevision ein. Zwischen vorgeschlagenem und aktivem Stand unterscheiden. Der gewählte Koordinator veröffentlicht erst nach Quorum. |
| `fleet` | `config` mit Pfad zum [Fleet-Client](../../../../../../Services/Infrastructure/NovaFleetRegistryService/README.md), `host`, `role` | `fleet.assign` weist eine freigegebene Rolle zu. `fleet.reconcile` gleicht eine zugewiesene Rolle über den gewählten Primary ab. Aktive und gewünschte Version getrennt prüfen. |
| `packages` | `config` mit Pfad zum [Paket-Client](../../../../../../Services/Infrastructure/NovaPackageService/README.md), `role`, optional `bundle` und `package` | Katalogstand anzeigen. `package.publish` veröffentlicht ausschließlich das vorab im Outbox-Verzeichnis bereitgestellte Bundle für die festgelegte Paket-ID. Das Verzeichnis nach der Freigabe schreibgeschützt bereitstellen. Der Paketdienst prüft die Signatur. |
| `backups` | `config` mit Pfad zur [Sicherungsrichtlinie](../data-protection/README.md) | `backup.run` sichert beide Kopien. `backup.watch` prüft die Tresore und die letzte Sicherung. `staging.sync` übernimmt freigegebene Referenzdaten. `staging.users` erlaubt zusätzlich freigegebene Benutzerfelder bei aktivem `allow_users`. |

### DNS und Mail

[CoreDNS einrichten](../../../../../Networking/CoreDNSOrchestrator/Content/README.md). Zuerst eine aktive, geprüfte Grundkonfiguration mit passendem Listener bereitstellen. Im [PostgreSQL-Betrieb](../../../../../Networking/CoreDNSOrchestrator/Content/POSTGRES.md) die erlaubte Domainliste vorab pflegen. Bei lokaler Abweichung vom Katalog bleibt nur der Refresh verfügbar. Replikate erhalten ausschließlich Leserechte und bei Bedarf `dns.refresh` und `dns.probe`. Für die TXT-Bestätigung einer Website im zuständigen Profil **Add record** wählen, als Owner `_celestia` oder für ein delegiertes Projekt `_celestia.projekt` eintragen. Den exakten öffentlichen Bestätigungstext aus dem Website-Projekt übernehmen und TTL setzen. Für eine Bestätigung am Zonenursprung den Owner `@` verwenden.

Der Worker liest die aktuelle vollständige Konfiguration, zeigt nur die freigegebene Zone und ersetzt genau deren autorisierte Daten. Er validiert mit der nativen Extension und schreibt mit erwarteter Revision. Die Wiederherstellung erzeugt eine neue Revision aus SOA und Records des gewählten Archivs. Andere Zonen, aktuelle GeoDNS-Regeln und Listener bleiben erhalten. Angezeigt werden maximal 25 Einträge pro Profilseite bis etwa 4 KB. Bei großen Zonen weitere Profile mit festem Offset verwenden. Sehr lange oder nicht druckbare Einträge lokal bearbeiten. Große Änderungen und Löschung kompletter Zonen bleiben in der geschützten CLI.

[Stalwart einrichten](../../../../../Networking/StalwartOrchestrator/Content/README.md). Pro Domänen- und Benutzerseite ruft der Worker maximal 50 Einträge ab. Nur freigegebene, gewöhnliche Konten der exakten Domain erscheinen. Für neue Mailboxen etwa `"mailboxes":{"reader":"reader"}` konfigurieren. Der erste Wert ist der lokale Teil, der zweite die vorkonfigurierte Kennung für `keyforge_stalwart-mailbox-first-reader` bei Profil `first`. Eine Sperre wirkt auf neue Anmeldungen. Vorhandene Sitzungen, Aliase anderer Domains und administrative Konten im privaten Stalwart-Panel verwalten. Keine gleichzeitigen Änderungen im Panel während eines laufenden Auftrags.

### Status und Sicherheit

- Der Worker liest alle zwei Sekunden den Posteingang und aktualisiert seine Projektion etwa alle 30 Sekunden. Nach 90 Sekunden ohne frischen Stand werden alle Aktionen gesperrt. Wenn etwa ein Mailboxname ungültig ist oder mehr als 256 Einträge in einer Auswahl stehen, wird nur das betroffene Profil gesperrt. Pro Profil ist nur ein Auftrag gleichzeitig möglich. Eine Konfigurationsänderung erfordert eine neue Vorschau.
- Die Bestätigung am Primary ist die Grenze der persönlichen Anmeldung. Der Worker liest vor dem Start die Rechte erneut aus der privaten Konfiguration und prüft, ob das Netzwerk noch im Katalog steht. Zusätzlich prüft er das Ziel, die aktuelle Revision und den Stand der Wahl. Dazu `CELESTIA_SERVER_REGISTRY_CONFIG` für **beide** Prozesse setzen. Ohne diese Variable gilt nur die Wahlprüfung am Primary bei Bestätigung. Die persönliche Sitzung wird weder gespeichert noch an den Worker weitergegeben.
- Nach 45 Sekunden ohne Beginn verfällt ein Auftrag. Bei geändertem Ziel oder Versionsstand erscheint `conflict`, bei entzogenen Rechten `denied`. `completed` bestätigt den Aufruf des jeweiligen Tools. Die Aktivierung an anderen Standorten separat prüfen. `uncertain` bedeutet, dass eine Änderung bereits erfolgt sein kann. Zuerst Zustand, Revision und Zielprotokoll prüfen. Es gibt keine automatische Wiederholung.
- Nur DNS und Gateway-Konfiguration besitzen eine native Prüfung der erwarteten Revision. Bei anderen Diensten vergleicht der Worker den aktuellen Stand unmittelbar vor dem Aufruf. Externe Änderungen nach diesem Abgleich lassen sich nur über die jeweiligen Dienstregeln ausschließen.
- Der Worker protokolliert Auftrag, Profil, Account, Zeitpunkt und Ergebnis. Die lokalen Auftragsdateien während der Bearbeitung enthalten Formularwerte, nach Abschluss bleibt nur die Quittung. Die letzte Quittung je Profil ist im Dashboard sichtbar. Für eine Historie das Dienstjournal entsprechend der Betriebsrichtlinie aufbewahren. Alarmempfänger, Sicherungstimer, periodische Spiegelung und Rücksicherung unabhängig vom Dashboard betreiben.

## Website anlegen und DNS verbinden

Die [statische Website](dashboard_origin.md) braucht einen registrierten Anspruch auf die Domain. Für den kombinierten Auftrag im DNS-Profil zusätzlich `"website": "docs.example.test"` eintragen. Im Beispiel ist `zone` die exakte freigegebene Autoritätszone `example.test`. Den Eintrag `dns.website` in beiden Befehlslisten zulassen. Der Account benötigt zusätzlich `"sites": ["first"]` für das gleiche Netz. Die Liste der freigegebenen Website-Zonen samt Zieladressen liegt in `sites.zones`. Den Website-Stamm dem Worker nur lesbar einbinden.

1. Im Bereich **Websites** das Projekt registrieren. Die Website-Verwaltung legt eine eigene TXT-Bestätigung an. Den nächsten Worker-Abgleich abwarten.
2. In **DNS** das zugehörige Profil wählen. **Connect docs.example.test** liefert eine Vorschau der fehlenden A-, AAAA- und TXT-Einträge. Werte und Bestätigungstext stammen vom Server. Bei eigener Subzone gilt deren eigenes Profil. Bei einer delegierten oder abweichenden Subzone verweigert das übergeordnete Profil den Auftrag.
3. Der Worker prüft die Freigabe und den aktuellen Stand erneut. Er ergänzt nur fehlende Records in einem gemeinsamen Auftrag. Eine abweichende Adresse, ein Alias, eine widersprüchliche TXT-Bestätigung oder unpassende Nameserver sperren die automatische Übernahme. Auch bei gleichen DNS-Werten verwirft der Worker den Auftrag, wenn der Projektstamm, die Zonenfreigabe oder die Zuordnung zur Website zwischen Vorschau und Ausführung wechselt. Vorhandene NS-Einträge sowie die Delegation beim Registrar separat prüfen. Bei bereits passendem Stand entfällt die Aktion.
4. Nach erfolgreicher DNS-Aktivierung und Ablauf früherer Cacheeinträge im Website-Projekt **Check DNS** starten. Erst nach erfolgreicher Prüfung die vorbereitete Version veröffentlichen.

## Nova-Banner und Konto-Link

Für beide Oberflächen erscheint bei **Upload release** je eine Wahl pro konfiguriertem Ziel. Dieses Beispiel in das vorhandene Objekt `sites` aufnehmen. Die Testadressen durch die geprüften HTTPS-Ziele des Betreibers ersetzen.

```json
{
  "integrations": {
    "legal_url": "https://legal.example.test/notice",
    "account_url": "https://portal.example.test/network/?account-settings=open"
  }
}
```

- **Inject Nova Legal Framework banner** und **Add Nova login** stehen zunächst auf **Off**. Bei Auswahl **On** kann ein relativer HTML-Pfad wie `de/impressum.html` oder `konto/index.html` gewählt werden. Nur existierende UTF-8-Dateien mit höchstens 2 MiB pro Zielseite verwenden.
- Mit `<!-- nova:legal -->` oder `<!-- nova:account -->` die Position im sichtbaren HTML festlegen. Pro Funktion und Datei ist ein Marker erlaubt. Ohne Pfad werden alle Seiten mit dem jeweiligen Marker verwendet. Gibt es keinen Marker, wird der Banner vor dem Ende von `impressum.html` eingebaut, ersatzweise in `index.html`. Der Konto-Link landet standardmäßig in `index.html`. Ein expliziter Pfad begrenzt die Änderung auf diese Seite.
- Die Links öffnen nach einem Klick den konfigurierten Dienst in einem separaten Tab. Die Anmeldung und Kontoverwaltung finden ausschließlich im zentralen Portal statt. Die Kundenseite erhält keine Anmeldedaten oder Nova-Sitzung. Der Rechtsbanner verlinkt auf den gewählten Rechtstext. Einwilligungsmanagement und juristische Prüfung gehören weiterhin zum jeweiligen Projekt.
- Der [Einbau](dashboard_inject.py) arbeitet ausschließlich an der entpackten Kopie eines neuen Releases. Er fügt statisches HTML ohne Skripte ein. Auswahl und Zieladressen gehen in die Release-Kennung ein. Bleiben beide Optionen aus, gilt der unveränderte Archivhash. Ein früheres Release bleibt für die Rücknahme verfügbar.

## Tests

```sh
export DASHBOARD_OPS_RUNTIME=/opt/celestianova
python3 -B dashboard_ops_tests.py
python3 -B test_dashboard_inject.py
python3 -B test_dashboard_sites.py
```

Das [Testprogramm](dashboard_ops_tests.py) legt eine lokale Testzone mit zweiter, fremder Domain an. Es prüft mit installiertem Celestia TXT-Anlage, Bearbeitung, konkurrierende Revision und gezielte Wiederherstellung. Mit PostgreSQL-Werkzeugen im PATH und unprivilegiertem Benutzer startet zusätzlich eine temporäre Datenbank ausschließlich am lokalen Unix-Socket. Der [Website-Test](test_dashboard_sites.py) prüft Freigaben, Uploads, fehlgeschlagene Schreibvorgänge, parallele Änderungen, frühere Veröffentlichungen und Konflikte bei der DNS-Verifikation. Die übrigen Vertragstests verwenden simulierte Antworten und temporäre Dateien. Die Abnahme mit echten Dienstidentitäten und freigegebenen Netzwerkzielen bleibt separat.
