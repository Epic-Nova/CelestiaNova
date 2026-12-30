# Ein neues Netzwerk mit Celestia Nova einrichten

[Datenübernahme und Staging-Migrationen](../Extensions/Orchestrators/CoreOrchestrator/Content/InfrastructureBoot/deploy/data-protection/README.md) · [Netzwerkzugriff und Rollen](CLIENT-MODI.md)

Für die Staging-Übernahme zuerst die Anwendungsmigrationen im isolierten Ziel ausführen. Anschließend die zusätzliche Zielkennung mit [MariaDB](../Extensions/Orchestrators/CoreOrchestrator/Content/InfrastructureBoot/deploy/data-protection/staging.mariadb.sql) oder [PostgreSQL](../Extensions/Orchestrators/CoreOrchestrator/Content/InfrastructureBoot/deploy/data-protection/staging.postgresql.sql) erzeugen. Das Profil bindet die Übernahme an genau diese Kennung. Im Produktivsystem werden dafür keine Tabellen angelegt. Die regionalen DNS-Regeln bleiben Bestandteil des vorhandenen Zonenkatalogs. ValveCore verwendet lokale Zähler und benötigt kein Datenbankschema.

[Projektübersicht](Zusammenfassung/UEBERSICHT.md) · [Staging auf Debian 12](Zusammenfassung/12-Setup-und-Staging.md) · [Nachweise](Done.md) · [Auth-API](https://github.com/Epic-Nova/Auth-API/tree/fd61a081b018145959e2846ea034351b97ea23fe)

Für ein neues Netz zuerst Datenbankserver, private Verbindungen, Zertifikate und Dienstidentitäten bereitstellen. Die folgenden Schritte richten die ausgewählten Dienste ein. Die Datenbankadministration bleibt auf dem geschützten Installationsrechner. Ein Infraboot-Plan oder ein Gateway darf keine Administratorzugänge zum Datenbankserver erhalten.

| Dienst | Beim ersten Start | Beim erneuten Start |
| --- | --- | --- |
| [MeshCore](../Extensions/Core/MeshCore/Content/RegistryLease/README.md) | Eigene PostgreSQL-Datenbank, Kandidaten und Leser, freie Lease mit Amtszeit 0 | Wiederwahl und Verlängerung über `tick()`. Entfernte Teilnehmer bleiben entfernt. |
| [Gateway-Koordination](../Extensions/Services/Infrastructure/NovaLoadBalancerService/Content/Coordination/README.md) | Eigene Datenbank, Pool, Wähler, bei Bedarf Beobachter und Administratoren. Richtlinie 1 ist vorgeschlagen. | Die Agenten stimmen ab. Erst der gewählte Koordinator veröffentlicht. Keine Rücksetzung von Stimmen oder Limits. |
| [Gemeinsame Workloads](../Extensions/Services/Infrastructure/NovaGatewayService/Content/Workload/README.md) | Eigene Datenbank, Login pro Gateway. Leere Shards lesen Revision 0. Explizite Vorgaben beginnen bei 1. | Bestätigte Revisionen bleiben erhalten. |
| [Gateway-Routen](../Extensions/Services/Infrastructure/NovaGatewayService/Content/Routing/README.md) | Optionale Datenbank mit freigegebenem Inventar und getrennten Rollen für Publikation und Export | Versionsprüfung und SHA-256 vor dem Dateiaustausch. Neue Ziele erfordern eine kontrollierte Neuladung beim Start. |
| [CoreDNS](../Extensions/Orchestrators/Networking/CoreDNSOrchestrator/Content/POSTGRES.md) | Genau ein leerer Katalog mit Revision 0, Leser und separater Writer | Der Seed bewahrt bestehende Zonen und Revisionen. |
| [Stalwart](../Extensions/Orchestrators/Networking/StalwartOrchestrator/Content/README.md) | Eigene PostgreSQL-Datenbank und Anwendungsrolle. Stalwart pflegt seine Tabellen selbst. | Die Mailgruppe verwendet denselben Zustand und einen privaten Redis-Koordinator. |
| [Auth-API](https://github.com/Epic-Nova/Auth-API/blob/fd61a081b018145959e2846ea034351b97ea23fe/README.md#initialize-auth-on-a-fresh-network) | Getrennte MariaDB-Schemata für Auth und Restrictions, Kataloge, reservierter VPN-Profiltyp und optional die private Dienstidentität | Ausstehende Migrationen und fehlende Definitionen. Eine widersprüchliche Identität oder ein geänderter Schutz des VPN-Typs stoppt den Lauf. |
| [Fleet und Pakete](../Tools/DeploymentKit/registry_migrations.py) | Die Dienste initialisieren ihre SQLite-Tabellen selbst. Die Policy liefert die Zuweisungen. | Ältere unterstützte Tabellen werden ergänzt. Ein unerwarteter Versionsstand sperrt den Start. |
| CDN und Storage | Die vorhandenen SQLite-Migrationen der Dienste erstellen ihre Metadatenbanken beim Start. | Der Dienst prüft die gespeicherte Schemaversion. |

## 1. PostgreSQL für MeshCore und Gateway

Auf Linux werden PostgreSQL 15 oder neuer mit einem schreibbaren Server, Python 3.10+ und `python3-psycopg2` benötigt. Zur ersten Einrichtung das vollständige vertrauenswürdige Celestia-Paket mit den jeweiligen Extension-Inhalten verwenden. Im Paketstamm beginnen. Bei einem Quellcheckout den Pfad zur ausführbaren Celestia-Datei anpassen.

Das [Beispiel](../Extensions/Orchestrators/CoreOrchestrator/Content/InfrastructureBoot/deploy/control-databases.example.json) in ein privates Verzeichnis kopieren und an den Standort anpassen. Für jede Umgebung und jedes Deployment eigene Datenbanken mit Präfix `nova_` und eindeutige Logins vergeben. Die drei Abschnitte sind einzeln wählbar. Bei einem einzelnen Gateway nur einen echten Wähler eintragen. Mit drei Wählern sind zwei Stimmen nötig. `cpu_cap` ist in Millicores, `ram_cap` in MiB angegeben. Die Grenzwerte `min_inflight` und `max_inflight` steuern die parallele Arbeit. `target_ms` ist das Latenzziel.

```bash
umask 077
boot=Extensions/Orchestrators/CoreOrchestrator/Content/InfrastructureBoot
setup="$PWD/$boot/scripts/bootstrap_control.py"
plan=/srv/celestia-bootstrap/control.json
# Einmalig vor der Bearbeitung
install -d -m 0700 /srv/celestia-bootstrap
install -m 0600 "$boot/deploy/control-databases.example.json" "$plan"
```

`workload.records` bleibt für einen leeren Start oder die [Übernahme vorhandener Dateien](../Extensions/Services/Infrastructure/NovaGatewayService/Content/Workload/README.md#dateibestand-einmalig-übernehmen) leer. Eine explizite Anfangsbelegung kann etwa `{"shard":"infra.auth-api","cpu_millicores":500,"memory_bytes":536870912}` enthalten. Niemals eine vorhandene Workload durch einen Startwert ersetzen.

Nach der Bearbeitung zunächst das Manifest und die SQL-Dateien offline prüfen. Auf dem [KeyForge-Rechner](Zusammenfassung/12-Setup-und-Staging.md) mit eingerichtetem `KEYFORGE_SEED_ROOT` den Auftrag aus dem geprüften Manifest erzeugen. `staging` bezeichnet hier den Namen des geschützten Pakets. Dieses Beispiel legt pro Login genau ein zufälliges Geheimnis an.

```bash
python3 -B "$setup" "$plan"
request=/srv/celestia-bootstrap/control-request.json
python3 -B "$setup" "$plan" --keyforge-request staging > "$request"
./bin/CelestiaNova --run-once --load-extension keyforge --keyforge-seed "$request"
test -f "$KEYFORGE_SEED_ROOT/control-staging/ready"
```

Alle angeforderten Dateien `keyforge_postgresql-control-<login>` ausschließlich an den ausführenden DBA übergeben. Privates Verzeichnis mit Modus 0700, Dateien 0600 oder 0400, gleicher Eigentümer wie der Installationsprozess. Beim DBA auf dem Writer mit lokaler Peer-Authentifizierung und PostgreSQL-Superuser ausführen. Für einen entfernten Writer nur eine private Verbindung mit `PGSSLMODE=verify-full`, `PGSSLROOTCERT` und einer privaten `PGPASSFILE` verwenden.

```bash
export PGHOST=/var/run/postgresql PGUSER=postgres
python3 -B "$setup" "$plan" --apply --credentials /run/celestia-db/control-staging
```

Der [Installer](../Extensions/Orchestrators/CoreOrchestrator/Content/InfrastructureBoot/scripts/bootstrap_control.py) prüft alle Eingabedateien, sperrt parallele Installationsversuche und führt die jeweilige `install.sql` als Version 1 aus. Er verwaltet die gemeinsamen Gruppenrollen und speichert Prüfsummen in `celestia_boot.migration`. Ein vorhandener Fremdlogin führt zum Abbruch. Die Anwendung nutzt SCRAM. Kein Passwort gehört ins Manifest oder in Prozessargumente.

**Fehler und Wiederholung.** PostgreSQL legt jede Datenbank außerhalb der Transaktion an. Bis zum Commit sind Verbindungen auf Superuser beschränkt. Der eigentliche Aufbau einschließlich Logins, Tabellen und Seeds läuft pro Datenbank in einer Transaktion. Bereits abgeschlossene Datenbanken bleiben bei einem Fehler in einem späteren Schritt bestehen. Dieselben Eingaben erneut ausführen. Bei Abbruch zwischen `CREATE DATABASE` und der Kennzeichnung als ausstehend muss der DBA die leere Datenbank prüfen. Es gibt keine automatische Übernahme einer manuell angelegten Datenbank. Das Originalmanifest und das zugehörige KeyForge-Paket geschützt sichern. Eine Wiederholung prüft den Migrationsstand, sie rotiert keine Passwörter und stellt keine entzogenen Rechte wieder her.

**Dienste anschließen.** Auf jedem Ziel nur dessen eigenes Geheimnis hinterlegen. MeshCore und die Abstimmungsagenten erwarten für TCP eine private libpq-Passwortdatei mit `host:port:datenbank:login:passwort`. `GATEWAY_WORKLOAD_PG_CONFIG` referenziert eine Datei mit dem reinen Passwort des Gateways. Je Login die genaue VPN-Quelladresse und Datenbank über `pg_hba.conf` mit `hostssl` und SCRAM begrenzen. Einen Sammelzugang für alle Gateway-Prozesse vermeiden.

1. MeshCore mit `CELESTIA_MESH_LEASE_SOURCE=postgres` gemäß [Anleitung](../Extensions/Core/MeshCore/Content/RegistryLease/README.md) einrichten. Die Wahl der Celestia-Instanzen ist unabhängig von der Wahl des Gateway-Koordinators.
2. Die [Abstimmungsagenten](../Extensions/Services/Infrastructure/NovaLoadBalancerService/Content/Coordination/README.md) starten. Bei diesem Installationsweg ist `requested=1` bereits gesetzt. Nach Quorum und Veröffentlichung die lokale Richtliniendatei prüfen. Anschließend die Eingänge und Gateways starten. Spätere Änderungen verwenden die aktuelle Revision aus `status`.
3. Bei gemeinsamem Workload-Zustand `GATEWAY_ROLE=shared` mit passender Clusterkennung je Gruppe einrichten. Bei Bedarf die [Routenmigration](../Extensions/Services/Infrastructure/NovaGatewayService/Content/Routing/README.md) für das getrennte KeyForge-Paket `routing` anwenden. Nur extern freigegebene Ziele übernehmen. Der Datenbankexport ersetzt keine Laufzeitfreigabe durch die Registry.

## 2. MariaDB und Auth-API

Den [Auth-Stand mit Installer](https://github.com/Epic-Nova/Auth-API/commit/fd61a081b018145959e2846ea034351b97ea23fe) zusammen mit diesem Celestia-Stand ausrollen. Auf Debian das KeyForge-Paket `api` einmalig anlegen und für das Installationsfenster [eigene Migrationskonten](KEYFORGE.md#temporary-auth-migration-logins) aus `authddl` verwenden. Die Betreiber müssen eine eindeutige Dienstidentität, das öffentliche Profil-PEM, einen gemeinsamen stabilen `APP_KEY` je Auth-Umgebung, die Schlüssel für Token und Verifikation, privates Redis sowie die benötigten Provider-Verträge bereitstellen.

Im Auth-Checkout mit den beiden aufgelösten Migrationsbindungen ausführen.

```bash
php artisan infra:install-auth --with-profile --force --no-interaction
```

Zuerst laufen die Migrationen für `AuthConnection`, dann für `RestrictionsConnection`. Mit `--with-profile` legt der Befehl die private Anwendungsidentität vor den Scopes und der Veröffentlichung des Vertrags an. Ohne diese Option werden nur die Datenbanken und allgemeinen Definitionen vorbereitet. Konfigurierte Gateway-Rollen und Berechtigungen erscheinen im Katalog. Es entstehen keine Benutzerkonten, persönlichen Rechte, OAuth-Geheimnisse oder VPN-Profile. Der [reservierte VPN-Typ](Zusammenfassung/04-Dashboard.md#auth-api-und-geschützte-wireguard-profile) bleibt für allgemeine Leser gesperrt.

Auch bei Fehlern den Migrationsjob beenden, Verbindungen schließen und mit dem zugehörigen `teardown.sql` die temporären Logins entfernen. Nur die DML-Bindungen an die laufende Auth-API geben. Bei Upgrades mit neuen Migrationen den Job vor dem Neustart des Primary ausführen. Im lokalen Compose-Ablauf ruft [der Auth-Primary](../Extensions/Services/NovaServices/NovaAuthenticationProviderService/Content/InfrastructureBoot/run-auth.sh) denselben Installer und anschließend die konfigurierten Portal- und Provider-Seeds auf. Replikate überspringen diese Einrichtung. Die Beispielrechte für Workload und KeyForge gelten nur im Entwicklungsprofil. Beim Wechsel aus einer älteren Testumgebung bereits vergebene Rechte gesondert prüfen.

## 3. DNS, Mail und Paketdienste

Die [native Anleitung](Zusammenfassung/12-Setup-und-Staging.md) trennt die Datenbanken für Mail und DNS. Die neuen KeyForge-Pakete mit Kennzeichnung `PostgreSQL v2` lassen sich wiederholt einspielen. Bei älteren Paketen bleibt die SQL-Datei einmalig. Die erste Zone über den Primary mit `--coredns-expect 0` veröffentlichen. Die Mailgruppe über den ersten Stalwart-Knoten initialisieren und erst nach erfolgreicher Prüfung weitere Knoten hinzufügen. Die initiale Mailadministration erfolgt über Stalwart.

[Server Registry und Fleet](../Extensions/Orchestrators/CoreOrchestrator/Content/InfrastructureBoot/deploy/REGISTRY-DEPLOYMENT.md) mit den echten Richtlinien und Identitäten starten. Bestehende kombinierte Datenbanken zuerst sichern und für die Trennung den [Offline-Split](../Tools/DeploymentKit/split_registry.py) verwenden. Keine erfundenen Versionen, Freigaben oder Paketzuweisungen erzeugen.

## 4. Abnahme

- Auf einem privaten Testsystem den [Installationstest](../Extensions/Orchestrators/CoreOrchestrator/Content/InfrastructureBoot/scripts/test_bootstrap_control.py) als unprivilegierter Benutzer mit PostgreSQL-Werkzeugen im `PATH` ausführen. `CELESTIA_TEST_RUNTIME` auf das installierte Linux-Paket setzen, um die Erzeugung durch KeyForge einzubeziehen.
- Einen zweiten Lauf mit identischem Plan durchführen. Eine nach dem ersten Start geänderte Richtlinie und Workload-Revision müssen erhalten bleiben. Ein gesperrter Teilnehmer darf keine Rechte zurückbekommen.
- Beide Tokenvarianten, den Rollout über Fleet, die Übernahme eines ausgeschalteten Gateways sowie abgewiesene Verbindungen mit einer fremden Dienstidentität prüfen.
- Vor der Freigabe [Staging](MAIL-DNS-STAGING.md) mit realen Standorten, Writer-Wechsel, Sicherung und Wiederherstellung durchführen. Die Tests einzelner Datenbanken decken diesen Gesamtlauf nicht ab.
