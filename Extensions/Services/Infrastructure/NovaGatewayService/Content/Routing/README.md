# Optionale PostgreSQL-Ablage für Gateway-Routen

Ein Betreiber veröffentlicht eine geprüfte Instanzdatei pro Datenbank. Die Migration legt **keine Ziele** an. Beim Start liest der Gateway weiterhin ausschließlich die lokale Datei aus `GATEWAY_INSTANCE_ROUTES_FILE`. Der [Rust-Parser](../../Source/Rust/src/deployment.rs) prüft die Routen im jeweiligen Deployment. Die Server Registry erteilt die laufende Freigabe über `/routing/eligibility`. Für den Gateway-Prozess sind keine Datenbankzugänge erforderlich.

## Datenbank einrichten

Linux, PostgreSQL 15+, Python 3.10+ und `python3-psycopg2` verwenden. Für einen Bereich ein [KeyForge-Paket](../../../../../Core/KeyForge/Source/ServiceSeed.cpp) erzeugen, etwa mit `{"service":"routing","cluster":"staging","host":"pg.staging.epicnova.net"}`. Dessen `postgresql.sql` wie im [Staging-Ablauf](../../../../../../Docs/Zusammenfassung/12-Setup-und-Staging.md) beschrieben auf dem Writer anwenden. Das erzeugte Eigentümerkonto bleibt beim Betreiber.

Im Verzeichnis dieser Anleitung als Datenbankadministrator die [Migration](001-routing.sql) anwenden. Eine Wiederholung erhält alle Revisionen.

```sh
psql -X -w -d nova_routing_staging -f 001-routing.sql
```

Zwei getrennte, eingeschränkte Logins mit eigenen SCRAM-Zugangsdaten bereitstellen. Die Migration erstellt die Gruppen pro Datenbank. Im Beispiel erhalten bereits eingerichtete Logins jeweils genau eine Gruppe.

```sql
GRANT nova_routing_staging_publisher TO staging_route_publish;
GRANT nova_routing_staging_reader TO staging_route_export;
```

Der Publisher darf über eine Funktion neue Revisionen hinzufügen. Der Leser darf nur die jüngste Revision abrufen. Beide erhalten keinen direkten Tabellenzugriff. Den Zugang pro Login und Datenbank in `pg_hba.conf` auf private Quellen begrenzen. Für TCP `PGHOST`, `PGSSLMODE=verify-full`, `PGSSLROOTCERT` und je Konto eine private `PGPASSFILE` mit Modus 0600 setzen. Alternativ einen geschützten lokalen Unix-Socket als `PGHOST` wählen.

## Ersten Stand veröffentlichen und bereitstellen

Die reale, geprüfte JSON-Datei nach dem [Inventarbeispiel](../../../../../Orchestrators/CoreOrchestrator/Content/InfrastructureBoot/deploy/network/gateway-inventory.example.json) vorbereiten. Keine Beispielziele übernehmen. Das Werkzeug akzeptiert das Format `schema_version: 1` mit `instances` und optional `shared_routes` und `local_commands`. Für Einträge mit `route` sind HTTPS-Ursprünge erforderlich. Die Datei darf höchstens 64 KiB umfassen. Die Freigabe außerhalb der Datenbank muss die exakten Bytes einschließlich Zeilenenden durch einen vertrauenswürdig übergebenen SHA-256-Wert bestätigen.

```sh
export PGDATABASE=nova_routing_staging
# Auf dem Verwaltungsrechner mit dem freigegebenen Pin in ROUTES_SHA256
PGUSER=staging_route_publish python3 -B routes.py seed /srv/review/instances.json \
  --expected 0 --sha256 "${ROUTES_SHA256:?}"

# Am Bereitstellungsort mit eigenem Leserzugang und unabhängig zugestelltem Pin
install -d -m 0700 /srv/gateway-routes
PGUSER=staging_route_export python3 -B routes.py export /srv/gateway-routes/instances.json \
  --expected 1 --sha256 "${ROUTES_SHA256:?}"
```

Bei `seed` bezeichnet `--expected` die bisherige Revision, anfangs 0. Die Ausgabe nennt die bestätigte Revision und den Hash. Ein identischer Wiederholungsversuch erzeugt keine neue Revision. Für Änderungen die aktuelle Revision und den neu freigegebenen Hash angeben. Bereits abgelöste Dateiinhalte können nicht erneut veröffentlicht werden.

Bei `export` müssen die erwartete **neue** Revision und der Hash zum letzten Stand auf dem Writer passen. Den Zielordner ausschließlich dem exportierenden Benutzer zuweisen. Das Werkzeug schreibt `instances.json.revision` und anschließend die bytegleiche `instances.json` jeweils atomar mit Modus 0600. Beide zusammen sichern. Die Revisionsdatei verhindert den Rücksprung nach einer Datenbankwiederherstellung. Bei Unterbrechung denselben Export wiederholen. Eine bestehende Zieldatei ohne Revisionsdatei wird nur bei identischem Inhalt übernommen.

Die geprüfte Datei dem Gateway schreibgeschützt bereitstellen, den Pfad konfigurieren und den Dienst kontrolliert neu starten. Bei einem einzelnen Docker-Dateimount den Mount neu erstellen. Instanzregistrierung und Freigabe der gemeinsamen Routen separat prüfen.

## Test

Als unprivilegierter Benutzer mit `initdb`, `pg_ctl` und `psql` im Suchpfad `python3 -B test_routes.py -v` ausführen. Der Test verwendet einen temporären PostgreSQL-Writer mit lokalem Socket.
