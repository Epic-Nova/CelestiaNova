# Gewählte Gateway-Koordination

Für ein neues Netzwerk den [Datenbankstart mit KeyForge](../../../../../../Docs/DATENBANKSTART.md) verwenden. Die folgenden manuellen SQL-Schritte sind eine Alternative. Nur einen Installationsweg pro Datenbank verwenden.

Jeder Gateway und jeder Eingang bedient selbst Anfragen. Ein lokaler [Agent](coordinator.py) übernimmt Wahl und Richtlinienverteilung im Hintergrund. Der gewählte Koordinator veröffentlicht geprüfte Grenzwerte. Seine Wahl hat keinen Einfluss auf die Schreibzuständigkeit der Workload-Daten oder die Celestia-Wahl von MeshCore. Die Datenbank der Wahl und der Koordinator liegen außerhalb des Anfragepfads. Im [gemeinsamen Speichermodus](../../../NovaGatewayService/Content/Workload/README.md) verwenden Workload-Abfragen und -Befehle eine eigene PostgreSQL-Datenbank.

## Einrichten

Pro gemeinsam verwaltetem Pool einen eindeutigen Clusternamen vergeben, etwa `eu1`. Ein solcher Name bildet den Berechtigungsbereich. Für getrennte Umgebungen oder Deployments eigene Namen und Logins verwenden. PostgreSQL 15+ mit genau einem schreibbaren Server, synchroner Replikation und Ausschluss des früheren Writers bereitstellen. Auf einer eigenen Datenbank als DBA [install.sql](install.sql) einmalig ausführen. Die Gruppenrollen gelten clusterweit.

```sql
REVOKE ALL ON DATABASE gateway_control FROM PUBLIC;
CREATE ROLE edge_a LOGIN IN ROLE gateway_coord_node;
CREATE ROLE edge_b LOGIN IN ROLE gateway_coord_node;
CREATE ROLE edge_c LOGIN IN ROLE gateway_coord_node;
CREATE ROLE edge_ops LOGIN IN ROLE gateway_coord_admin;
GRANT CONNECT ON DATABASE gateway_control TO gateway_coord_node, gateway_coord_admin;
INSERT INTO gateway_coord.pool(cluster) VALUES ('eu1');
INSERT INTO gateway_coord.member(role_id,login,cluster,node,kind,cpu_cap,ram_cap) VALUES
 ('edge_a','edge_a','eu1','a','voter',2000,4096),
 ('edge_b','edge_b','eu1','b','voter',4000,8192),
 ('edge_c','edge_c','eu1','c','voter',2000,4096),
 ('edge_ops','edge_ops','eu1','ops','admin',NULL,NULL);
```

Jeder Prozess hat einen eigenen Login und eine feste VPN-Adresse. In `pg_hba.conf` die Kombination aus Datenbank, Login und Quelladresse über `hostssl` und SCRAM eingrenzen. Zugangsdaten über KeyForge bereitstellen. Die Zuordnung prüft den PostgreSQL-Login und seine Rollen-OID. Reine Leser, etwa ein zusätzlicher Eingang am selben Standort, erhalten einen separaten Login der Gruppe `gateway_coord_node` mit `kind='observer'` und leeren Kapazitätsgrenzen. Nur der DBA verändert die Mitgliederliste. Änderungen entwerten frühere Stimmen und die laufende Wahl.

Linux, Python 3.10+ und `psql` werden benötigt. Konfiguration und Passwortdatei gehören dem Agenten mit Modus 0600. Die Passwortdatei verwendet das libpq-Format. Die TLS-Prüfung verwendet den Hostnamen und verbindet sich mit der festen privaten IP. Für den lokalen Betrieb alternativ die vier Felder `host`, `address`, `ca`, `passfile` durch `socket` mit absolutem Unix-Socket-Verzeichnis und optional `socket_owner` ersetzen. Für den Socket PostgreSQL-Peer-Authentifizierung verwenden.

```json
{
  "cluster": "eu1", "node": "b", "database": "gateway_control", "user": "edge_b",
  "host": "writer.internal", "address": "10.40.0.5", "port": 5432,
  "ca": "/etc/coord/ca.pem", "passfile": "/run/coord/pgpass",
  "policy_file": "/var/lib/coord/policy.json"
}
```

## Veröffentlichen und starten

Die Administratorkonfiguration nutzt die eigene Identität `ops` und den Login `edge_ops`. Sie benötigt kein `policy_file`. Der spätere Dashboard-Befehl darf erst nach Prüfung der Rolle für diesen Cluster ausgeführt werden. Der erwartete Stand ist `requested` aus `status`. Nach der manuellen Einrichtung beträgt er 0. Der Installer mit KeyForge legt den ersten Vorschlag bereits als Revision 1 an. In diesem Fall den Befehl `propose --expected 0` überspringen und direkt die Agenten starten. Bei Konflikten den Stand neu laden und die Änderung erneut bestätigen. Die Datenbank protokolliert Einreicher und Zeitpunkt in `gateway_coord.policy` sowie Koordinator, Wahlperiode und Aktivierung in `gateway_coord.publication`. Bei einem gemeinsamen Backend-Login muss das Dashboard die persönliche Benutzer-ID zusätzlich protokollieren.

```sh
python3 coordinator.py /etc/coord/admin.json status
python3 coordinator.py /etc/coord/admin.json propose --expected 0 --min-inflight 8 --max-inflight 64 --target-ms 120
python3 coordinator.py /etc/coord/node.json agent
```

Den letzten Befehl pro Teilnehmer als überwachten Dienst ausführen. `agent --once` liefert 0 bei bestätigter Übernahme, 2 beim Warten auf Quorum oder Richtlinie, 1 bei einem Fehler. Die Datei enthält ausschließlich `schema_version`, `cluster`, `term`, `revision`, `min_inflight`, `max_inflight` und `target_ms`. Erlaubt sind 1 bis 4096 parallele Anfragen und eine Zielzeit von 5 bis 60000 ms. Der lokale feste Höchstwert begrenzt den Spielraum. Diese Werte betreffen zugelassene parallele Arbeit. Sie legen keine feste Anzahl Betriebssystem-Threads fest.

Pro Leser-UID eine eigene Agenteninstanz unter derselben UID und ein eigenes geschütztes Verzeichnis mit Modus 0700 und dauerhafter Speicherung betreiben. Bei mehreren Lesern auf einem Gateway nur einen Wähler zählen und weitere Instanzen als Beobachter registrieren. Container erhalten den Ausgabeordner schreibgeschützt als Verzeichnis, damit der atomare Austausch der Datei sichtbar bleibt. Zugangsdaten bleiben beim Agenten. Die lokale Datei hat Modus 0600 und bewahrt den höchsten bestätigten Stand auch über Neustarts. Erst nach der ersten Veröffentlichung die folgenden Variablen im Dienst setzen.

```sh
export NOVA_GATEWAY_CLUSTER=eu1
export NOVA_GATEWAY_POLICY_FILE=/var/lib/coord/policy.json
```

## Wahl und Ausfall

Alle zwei Sekunden meldet jeder Wähler seine Linux-CPU-Affinität und den physischen RAM, jeweils begrenzt durch sichtbare cgroup-v2-Limits. Die DBA-Grenzen in Millicores und MiB begrenzen die Selbstauskunft. Der kleinere Anteil aus CPU-Kernen und RAM in Einheiten von 2 GiB bestimmt die Rangfolge. Bei Gleichstand entscheiden CPU, RAM und dann die Knoten-ID. Die Messung erfasst verfügbare Ressourcen, keine Taktfrequenz oder Benchmarkleistung.

Jeder Aufruf gibt nur die eigene Stimme für den stärksten frischen Teilnehmer ab. Stimmen gelten neun Sekunden. Mehr als die Hälfte aller eingetragenen Wähler muss denselben Kandidaten unterstützen. Nur dieser Kandidat kann seine zwölf Sekunden gültige Lease verlängern oder nach Fristablauf eine neue Wahlperiode beginnen. Der Writer serialisiert den Wechsel je Pool. Vor jeder Freigabe prüft er Wahlperiode, Inhaber, Frist, Stimmen und angeforderte Revision erneut. Die Uhren müssen innerhalb zweier Sekunden synchron sein.

Bei Ablauf, fehlendem Quorum, unbestätigter Wahl oder Datenbankausfall bleibt die letzte geprüfte lokale Richtlinie bestehen. Die Agenten akzeptieren keine rückläufige Revision oder Wahlperiode. Bei einer falschen Konfiguration den Agenten stoppen und die Ursache beheben. Für ein Zurücksetzen der Grenzwerte die früheren Werte als höhere Revision einreichen. Bei Verlust der Datenbank den aktuellen Wahl- und Revisionsstand vor dem Neustart nachweisen.

[Integrationstest](test_coordination.py) mit PostgreSQL-Werkzeugen im PATH als unprivilegierter Benutzer über `python3 -B -m unittest -v test_coordination`. Er verwendet eine kurzlebige Datenbank ohne TCP und simuliert den Fristablauf per DBA-Änderung. Abnahmen über mehrere reale Standorte und beim Wechsel des Datenbank-Writers bleiben offen.
