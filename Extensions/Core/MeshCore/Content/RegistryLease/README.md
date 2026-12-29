# MeshCore-Wahl über einen privaten PostgreSQL-Writer

Für ein neues Netzwerk den [Datenbankstart mit KeyForge](../../../../../Docs/DATENBANKSTART.md) verwenden. Die folgenden manuellen SQL-Schritte sind eine Alternative. Nur einen Installationsweg pro Datenbank verwenden.

Diese optionale Wahl liefert Celestia eine unabhängige Startadresse, auch wenn die Auth-API gerade ausfällt. Pro Umgebung und Deployment eine eigene Wahldatenbank auf genau einem schreibbaren PostgreSQL-Server verwenden. Kein Gateway erhält einen Kandidatenzugang. Die [Server Registry](../../../../Orchestrators/CoreOrchestrator/Content/InfrastructureBoot/deploy/celestia/SERVER-REGISTRY.md) verlangt bei einem Wechsel zusätzlich eine überprüfte Zustandsübergabe.

## Einmalige Einrichtung

PostgreSQL 15, Linux, Python 3.10+ und `psql` werden benötigt. Die Wahl verwendet keine native C++-Datenbankbibliothek. In einer leeren, privaten Datenbank als DBA [install.sql](install.sql) ausführen. Die beiden Rollen werden clusterweit einmalig erstellt. Für weitere Datenbanken desselben Clusters bestehende Rollen bewusst prüfen und das Rollen-Setup bei der Provisionierung entsprechend auslassen.

```sql
REVOKE ALL ON DATABASE mesh_staging FROM PUBLIC;
CREATE ROLE mesh_p1 LOGIN IN ROLE mesh_lease_client;
CREATE ROLE mesh_p2 LOGIN IN ROLE mesh_lease_client;
CREATE ROLE mesh_host_a LOGIN IN ROLE mesh_lease_client;
GRANT CONNECT ON DATABASE mesh_staging TO mesh_p1, mesh_p2, mesh_host_a;
INSERT INTO mesh_lease.member (role_id, login, node, candidate) VALUES
  ('mesh_p1', 'mesh_p1', 'p1', true),
  ('mesh_p2', 'mesh_p2', 'p2', true),
  ('mesh_host_a', 'mesh_host_a', 'host-a', false);
```

Jeder Prozess hat einen eigenen Login. Der DBA schränkt die erlaubte Kombination aus Datenbank, Login und VPN-Adresse in `pg_hba.conf` ein. Für TCP nur `hostssl` und SCRAM mit individuellen, von KeyForge bereitgestellten Zugangsdaten zulassen. Einen Pooler mit Sammellogin vermeiden. Lokal `peer` und eine eindeutige Zuordnung des Betriebssystemkontos benutzen. Die Funktion prüft Login und Rollen-OID der echten Sitzung. Die Clientrolle erhält keine Tabellenrechte. Ein reiner Leser kann eine Wahl weder gewinnen noch verlängern.

## Betrieb

Das Programm erhält einen absoluten Pfad zu einer privaten JSON-Datei. Der Dienstbenutzer besitzt die Datei und den Ausgabepfad. Konfiguration, Passwortdatei und veröffentlichte Lease benötigen Modus `0600`, das persistente Zielverzeichnis `0700`. Bei getrennter Ausführung den freigegebenen Pfad im selben UID-Kontext schreibgeschützt für die Leser einbinden. Das Verzeichnis einbinden, damit atomare Dateiersetzungen sichtbar bleiben.

```json
{
  "node": "p1",
  "database": "mesh_staging",
  "user": "mesh_p1",
  "host": "writer.mesh.internal",
  "address": "10.40.0.5",
  "port": 5432,
  "ca": "/etc/celestia/mesh-ca.pem",
  "passfile": "/run/credentials/mesh.pgpass",
  "lease_file": "/var/lib/celestia/mesh/lease.json"
}
```

Der DNS-Name wird gegen das Zertifikat geprüft. Die feste private IP vermeidet eine DNS-Abhängigkeit beim Start. Für einen lokalen PostgreSQL-Server die Felder `host`, `address`, `ca`, `passfile` durch `"socket":"/var/run/postgresql"` und optional `"socket_owner":"postgres"` ersetzen. Die Passwortdatei für TCP entspricht dem üblichen libpq-Format.

```sh
python3 mesh_lease.py /etc/celestia/mesh-lease.json --once
python3 mesh_lease.py /etc/celestia/mesh-lease.json
```

Der erste Aufruf nimmt bereits an der Wahl teil. Den zweiten Aufruf als überwachten Dienst pro Teilnehmer betreiben. In MeshCore `CELESTIA_MESH_LEASE_SOURCE=postgres` wählen. `CELESTIA_MESH_SYNC_CONFIG`, Server Registry und der optionale `lease_file` des Fleet-Clients müssen dieselbe Wahl sehen. Pro Scope genau eine Wahlquelle betreiben. Bei einem Fehler erfolgt kein Wechsel zur Auth-API.

Die Funktion serialisiert konkurrierende Stimmen über eine einzige Zeilensperre. Sie bestimmt die Zeit für Kandidaten erst nach dem Sperren. Reine Leser erhalten den bestätigten Stand ohne Zeilensperre. Pro Erneuerung gelten 15 Sekunden ab Datenbankzeit. Das Hilfsprogramm prüft alle drei Sekunden und zieht zwei Sekunden Sicherheitsabstand ab. Die lokale Datei enthält ausschließlich `primary`, `term` und `expires_at` in Unix-Sekunden. Ein dauerhaft gespeicherter Höchststand verhindert die Rückkehr zu älteren Amtszeiten. Nach Ablauf beginnt auch für denselben Kandidaten eine neue Amtszeit. Bei fehlgeschlagener Wahl entfernt das Programm die lokale Freigabe. Bei Prozessausfall sperrt der Zeitablauf die Verbraucher.

## Betriebsgrenzen und Nachweis

Uhren synchronisieren und eine maximale Abweichung unter zwei Sekunden überwachen. Den Writer selbst mit synchroner Replikation und Ausschluss des vorherigen Writers absichern. Zwei parallel schreibbare Server oder der Verlust bestätigter Transaktionen verletzen die Voraussetzungen dieser Wahl. Wo eine Wiederherstellung den zuletzt bestätigten Stand nicht belegt, muss der Betrieb bis zur kontrollierten Übergabe gesperrt bleiben.

`python3 -B test_postgres.py -v` startet als unprivilegierter Benutzer eine kurzlebige PostgreSQL-Instanz mit privatem Unix-Socket, ohne TCP. Geprüft werden konkurrierende Kandidaten, Leser, Login-Bindung, lokaler Socket-Besitzer, abgelehnte Tabellenänderung, Wechsel, Schreibschutz und veraltete Amtszeiten. Der Test simuliert den Ablauf durch eine DBA-Änderung und den Schreibschutz per Rollenoption. Ein physischer Standby-Wechsel sowie VPN und TLS zum produktiven Writer bleiben Abnahmepunkte.
