# Gemeinsame Workload-Konfiguration für Rust-Gateways

Für ein neues Netzwerk den [Datenbankstart mit KeyForge](../../../../../../Docs/DATENBANKSTART.md) verwenden. Die folgenden manuellen SQL-Schritte sind eine Alternative. Nur einen Installationsweg pro Datenbank verwenden.

[Gateway einrichten](../../README.md) · [Gruppe am Eingang konfigurieren](../../../NovaLoadBalancerService/README.md#gemeinsame-workload-konfiguration) · [SQL-Vertrag](install.sql)

Die Gateways einer Gruppe bearbeiten `workload.config.get` und `workload.config.set` über dieselbe PostgreSQL-Datenbank. Gespeichert werden Revision, CPU-Limit und Arbeitsspeicher je Cluster und Shard. Nach Ausfall eines Gateways können die übrigen Mitglieder auf die zuletzt bestätigte Revision zugreifen. Die Wahl des Koordinators für Lastgrenzen ändert den Speicherort nicht.

Das Verfahren setzt PostgreSQL 15 oder neuer mit **genau einem schreibbaren Datenbankserver** voraus. Für die Übernahme nach einem Datenbankausfall sind synchrone Replikation, Sperrung des bisherigen Writers und ein geprüfter Wechsel des gemeinsamen Datenbankendpunkts erforderlich. Diese Aufgaben liegen beim Datenbankbetrieb.

## Datenbank einrichten

Eine eigene Datenbank verwenden. Pro Umgebung und Deployment eine eindeutige Clusterkennung vergeben. Die Gruppenrollen gelten für den gesamten PostgreSQL-Verbund. Als DBA einmalig im Verzeichnis dieser Anleitung ausführen.

```sh
createdb gateway_workloads
psql -X -v ON_ERROR_STOP=1 -d gateway_workloads -f install.sql
```

Danach als DBA in `gateway_workloads` die Zugänge einrichten. Das Beispiel nimmt zwei getrennte Dienstkonten im Cluster `live-eu` an.

```sql
BEGIN;
REVOKE ALL ON DATABASE gateway_workloads FROM PUBLIC;
CREATE ROLE gw_a LOGIN IN ROLE gateway_workload_node;
CREATE ROLE gw_b LOGIN IN ROLE gateway_workload_node;
GRANT CONNECT ON DATABASE gateway_workloads TO gw_a, gw_b;
INSERT INTO gateway_workload.member(role_id,login,cluster)
VALUES ('gw_a','gw_a','live-eu'), ('gw_b','gw_b','live-eu');
COMMIT;
```

- Pro Gateway einen eigenen Login und eine eigene VPN-Adresse verwenden. Zugangsdaten über KeyForge bereitstellen. In `pg_hba.conf` für jedes Konto die Kombination aus Datenbank, Login und Quelladresse mit `hostssl` und SCRAM begrenzen. Die Serveridentität per TLS prüfen.
- Jedes Dienstkonto bekommt ausschließlich die Gruppe `gateway_workload_node`. Die Rolle darf die Funktionen `ready` und `apply` ausführen. Direkter Tabellenzugriff bleibt gesperrt. Die Funktionen prüfen den ursprünglichen Login, dessen PostgreSQL-OID und die zugeordnete Clusterkennung. Bei einem neu angelegten Login die Zuordnung als DBA bewusst erneuern.
- Rechte auf einzelne Shards und Operationen prüft der Gateway bei der privaten Auth-API. Ein Datenbankkonto deckt einen ganzen Cluster ab. Die Trennung verschiedener Sicherheitsbereiche erfordert getrennte Clusterkennungen und Dienstkonten.
- Auf jedem Gateway `GATEWAY_ROLE=shared`, `GATEWAY_WORKLOAD_CLUSTER=live-eu` und den Pfad zur privaten `GATEWAY_WORKLOAD_PG_CONFIG` setzen. Der Eingang und die Server Registry benötigen dieselbe Kennung. Alle Ziele in der gemeinsamen Gruppe erhalten `"primary": false`.

Mit dem jeweiligen **Dienstkonto** auf dem Writer prüfen. Bei einem neuen Shard ergibt die Abfrage Revision 0 und eine leere Konfiguration. Die Funktionen verlangen die Transaktionsisolation `READ COMMITTED`.

```sql
SELECT gateway_workload.ready('live-eu');
SELECT gateway_workload.apply('live-eu','infra.auth-api',NULL,NULL,NULL);
```

## Anschlüsse konfigurieren

Im Betrieb über das private Datenbanknetz einen festen WireGuard-Endpunkt und einen eigenen Login je Gateway verwenden. Die Quelladresse, Datenbank und den Login zusammen in `pg_hba.conf` auf `hostssl` mit `scram-sha-256` beschränken. Die Firewall begrenzt den Zugriff auf den vorgesehenen Tunnel. Der Gateway wählt die Adresse aus der Datei, prüft den Zertifikatsnamen gegen `host` und verlangt TLS 1.3 mit SCRAM-Kanalbindung. Das CA-Bündel enthält die vertrauenswürdige interne CA. `password_file` enthält nur das Passwort des Gateways mit optionalem abschließendem Zeilenumbruch. Den Dienst nach einem Austausch der Zugangsdaten kontrolliert neu starten.

Beispiel für `/run/gateway-workload/config.json` auf dem ersten Gateway. Die IP-Adresse und die Namen sind Platzhalter.

```json
{
  "host": "pg-writer.internal.example.test",
  "address": "10.80.30.5",
  "port": 5432,
  "database": "gateway_workloads",
  "user": "gw_a",
  "ca": "/run/gateway-workload/ca.pem",
  "password_file": "/run/gateway-workload/password"
}
```

Die Dateien `config.json` und `password` müssen private reguläre Dateien sein, höchstens 8 KiB groß, mit Modus 0600 oder 0400. Als Eigentümer sind das Dienstkonto oder root zulässig. Keine symbolischen Links oder zusätzlichen Hardlinks verwenden. Für ein lokales Labor kann die Konfiguration die vier Felder `host`, `address`, `ca`, `password_file` durch `"socket":"/absoluter/privater/ordner"` ersetzen. Diesen Unix-Socket auf demselben Host mit Peer-Authentifizierung betreiben. Der Ordner muss dem Gateway-Konto oder root gehören und darf für Gruppe und andere Benutzer keine Schreibrechte haben.

### Betrieb mit InfrastructureBoot

Das Konto auf jedem Knoten separat über KeyForge bereitstellen. Im lokalen v2-Plan wählt der Betreiber mit den folgenden Einstellungen das [Compose-Overlay](../../../../../Orchestrators/CoreOrchestrator/Content/InfrastructureBoot/deploy/gateway-workload.compose.yaml). Für eine manuelle Bereitstellung das Overlay nach den Dateien für Gateway-Runtime und Produktion einfügen. Die Ausgabe des Dienstes ausschließlich den privaten HTTPS-Eingängen zugänglich machen.

```sh
export GATEWAY_ROLE=shared GATEWAY_SHARD=com.epicnova.shard.core
export GATEWAY_WORKLOAD_CLUSTER=live-eu GATEWAY_WORKLOAD_CONNECTIONS=4
export CELESTIA_GATEWAY_WORKLOAD_DIRECTORY=/srv/operator/gateway-a/workload
```

Der Betreiberordner mit Modus 0700 enthält nur `config.json`, `ca.pem` und `password`. Im Container liegt er schreibgeschützt unter `/run/gateway-workload`. Das Overlay setzt `GATEWAY_WORKLOAD_PG_CONFIG` und verdeckt den früheren Dateispeicher. Bei nativer Installation stattdessen die absoluten Pfade auf dem Host angeben. Ohne ausdrückliche Auswahl des gemeinsamen Modus bleibt die bisherige Speicherart erhalten. Der Plan kann die Zahl der Threads und der Abfrageverbindungen festlegen. Der Operator verantwortet die Clusterzuordnung und die Bereitstellung der Zugangsdaten.

### Ausfall und konkurrierende Änderungen

- Der [Rust-Treiber](../../Source/Rust/src/workload/postgres.rs) verwendet einen begrenzten Verbindungspool mit typisierten SQL-Parametern. Eine weitere Verbindung prüft im Hintergrund einmal pro Sekunde die Schreibberechtigung. Der Gateway verwirft positive Prüfergebnisse nach vier Sekunden. Öffentliche API-Routen greifen nicht auf diese Datenbank zu.
- Für die Workload-Routen gilt der erste globale Hostname des Eingangs aus `hosts[0]`. Der Eingang entfernt Client-Header unter `X-Nova-*` und setzt die geprüfte Clusterkennung selbst. Die Kennung schützt vor einem zwischenzeitlichen Betriebsartenwechsel. Die Autorisierung erfolgt durch die private Auth-API.
- Bei Überlast antwortet der Gateway mit `429 workload_busy` und `Retry-After: 1`. Ein verlorener Datenbankzugang liefert `503`. Bleibt nach dem Verbindungsabbruch eines Schreibvorgangs das Ergebnis unbekannt, zuerst die Revision neu lesen. Ein erneuter Versuch mit überholter Revision liefert `409 revision_conflict`.
- Der Eingang kann genau eine weitere berechtigte Instanz für `POST /gateway/v1/query` im bestehenden Zeitbudget wählen, wenn die Verbindung vor der Antwort ausfällt. Eine HTTP-Antwort beendet den Versuch. Schreibbefehle werden nie automatisch wiederholt.

## Dateibestand einmalig übernehmen

Der [Importer](import_state.py) benötigt Python 3 auf Linux und für den Datenbankzugriff `psql`. Das Dienstkonto hat keine Importrechte. Eine eigene DBA-Verbindung über einen geprüften libpq-Dienst verwenden. Den Dienst in einer geschützten Servicedatei mit korrektem Ziel, Login, Datenbank und `sslmode=verify-full` einrichten. Die Zugangsdaten getrennt über eine private Passwortdatei bereitstellen.

1. Alle bisherigen Schreibwege der Gruppe sperren, laufende Aufträge abwarten und den lokalen Schreiber stoppen. Den letzten Stand sichern. Für die Prüfung eine unveränderliche Kopie der Datendateien aus `GATEWAY_STATE_DIRECTORY` bereitstellen. Ein leerer Neuaufbau benötigt keinen Import.
2. Die exakten Shard-Namen aus dem vertrauenswürdigen Inventar in einer separaten JSON-Datei erfassen, etwa `["infra.auth-api","infra.cdn"]`. Die Dateinamen bestehen aus dem SHA-256-Hash des Shard-Namens in kleinen Hexadezimalziffern und der Endung `.json`. Ein nicht zugeordneter Dateiname, ein fehlender Shard, ein symbolischer Link oder ein fehlerhafter Datensatz bricht die Übernahme ab.
3. Das Ziel kontrollieren und den Bestand prüfen. Das erste Kommando liest ausschließlich die Dateien.

```sh
python3 import_state.py live-eu /srv/frozen/workloads /srv/frozen/shards.json
export PGSERVICE=gateway-workload-migration
psql -X -w -c 'SELECT current_database(), session_user, inet_server_addr(), pg_is_in_recovery()'
python3 import_state.py live-eu /srv/frozen/workloads /srv/frozen/shards.json --apply
python3 import_state.py live-eu /srv/frozen/workloads /srv/frozen/shards.json --verify
```

4. `--apply` übernimmt alle Revisionen und Werte in einer Transaktion und gleicht sie vor dem Commit vollständig ab. Ziel ist immer ein registrierter, leerer Cluster. Ein erneuter Versuch überschreibt keine Daten. Bei unklarem Ausgang zunächst `--verify` aufrufen. Beide Optionen sperren die Tabelle kurz für Schreibzugriffe aller Cluster. Ein Wartungsfenster wählen.
5. Die Gateways und den Eingang gemeinsam auf den neuen Modus umstellen. Beide Gateways auf denselben Inhalt prüfen, dann Schreibzugriffe freigeben. Solange im neuen Speicher noch keine Änderungen erfolgt sind, kann die Gruppe nach Sperren der neuen Pfade wieder geschlossen auf den gesicherten Stand wechseln. Nach dem ersten neuen Schreibvorgang braucht die Rückkehr einen gesonderten Abgleich. Ein veralteter Dateistand darf nicht wieder aktiv werden.

## Konflikte und Tests

Je Shard entscheidet beim ersten Anlegen der eindeutige Datenbankschlüssel, danach eine Zeilensperre. Nur eine passende `expected_revision` erlaubt Änderungen. Eine unveränderte Konfiguration mit passender Revision behält ihren Zähler. Bei HTTP 409 den aktuellen Stand neu lesen und Änderungen bewusst zusammenführen. Bei einer unterbrochenen Verbindung kann der Commit bereits erfolgt sein. Vor einem neuen Befehl eine Abfrage durchführen.

`python3 -B test_workload.py -v` als unprivilegierter Benutzer mit `initdb`, `pg_ctl` und `psql` im Suchpfad ausführen. Die [Tests](test_workload.py) verwenden einen temporären PostgreSQL-Server ohne TCP-Listener. Sie prüfen konkurrierende Schreibvorgänge, Rollentrennung, Wertegrenzen und die einmalige Übernahme. Der [Gateway-Test](../../Tests/SharedWorkloadTests.py) prüft den HTTP-Pfad separat.
