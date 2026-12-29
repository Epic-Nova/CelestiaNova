# Replikation der Server Registry mit MeshCore

MeshCore lädt auf Linux den Stand des gewählten Primary. Die [Server Registry](../../Orchestrators/CoreOrchestrator/Content/InfrastructureBoot/deploy/celestia/SERVER-REGISTRY.md) prüft den Stand vor der Nutzung erneut gegen die lokale Topologie. Die Wahl berechtigt den neuen Primary erst nach der dort beschriebenen Zustandsübergabe zum Schreiben.

## Einrichtung pro Knoten

Für den Linux-Build wird libcurl ab 7.84 mit asynchronem DNS, TLS 1.3 und Unterstützung für Zertifikate im Speicher benötigt, etwa `libcurl4-openssl-dev`. Das Hauptprojekt bindet die Bibliothek über `Source/Dependencies.cmake` ein. Auf dem Zielsystem muss die passende Laufzeitbibliothek vorhanden sein.

```sh
export CELESTIA_MESH_SYNC_CONFIG=/etc/celestia/mesh-sync.json
export CELESTIA_MESH_LEASE_SOURCE=postgres
export CELESTIA_SERVER_REGISTRY_CONFIG=/etc/celestia/server-registry.json
```

Der Dienststarter lädt mit gesetztem `CELESTIA_MESH_SYNC_CONFIG` die Erweiterung `meshcore`. Bei einem eigenständigen Start `--load-extension meshcore` verwenden. Die lokale UI mit `CELESTIA_LOCAL_UI_CLIENT=1` startet keinen Synchronisationsdienst.

Beispiel für `/etc/celestia/mesh-sync.json` auf dem Knoten `p2`

```json
{
  "node": "p2",
  "environment": "staging",
  "deployment": "beta",
  "state_dir": "/var/lib/celestia/registry",
  "lease_file": "/var/lib/celestia/mesh/lease.json",
  "origins": {
    "p1": "https://p1.mesh.internal:19443",
    "p2": "https://p2.mesh.internal:19443"
  },
  "ca": "/etc/celestia/mesh-ca.pem",
  "certificate": "/etc/celestia/replica-p2.pem",
  "key": "/etc/celestia/replica-p2.key"
}
```

- Die ersten fünf Felder müssen in der Server-Registry-Konfiguration auf demselben Knoten übereinstimmen. Für jeden Knoten und jedes Paar aus Umgebung und Deployment ein eigenes persistentes Zustandsverzeichnis verwenden. Die Uhren aller Teilnehmer synchronisieren.
- Nur absolute Pfade ohne symbolische Links verwenden. Der Dienstbenutzer besitzt `state_dir` und das Verzeichnis von `lease_file` mit Modus `0700`. Konfigurationen, Lease, privater Schlüssel und Zustandsdateien gehören diesem Benutzer mit Modus `0600`. Öffentliche PEM-Zertifikate dürfen auch root gehören und für andere lesbar sein. Bei Containern das Lease-Verzeichnis einbinden, damit der atomare Austausch der Datei sichtbar bleibt.
- Jeden möglichen Primary mit festem HTTPS-Ursprung im privaten Netz eintragen. Zulässig sind DNS-Name oder IPv4-Adresse mit optionalem Port, ohne Pfad oder abschließenden Schrägstrich. Das Serverzertifikat muss zu diesem Namen oder dieser IP und der angegebenen CA passen. Auf jedem möglichen Primary den SHA-256-Fingerabdruck des DER-Clientzertifikats unter `listener.peers` mit `{"kind":"replica","node":"p2"}` freigeben. Für jeden Teilnehmer ein eigenes Zertifikat verwenden.
- In der unabhängigen Betriebsart `postgres` veröffentlicht der [PostgreSQL-Wahldienst](Content/RegistryLease/README.md) die Lease. MeshCore liest sie ausschließlich und startet keinen Auth-Heartbeat. Auch bei einem Ausfall der Wahl erfolgt kein Rückgriff auf die Auth-API.
- Für bestehende Installationen ist `heartbeat` als separate Betriebsart verfügbar. Dazu den [authentifizierten HTTPS-Heartbeat](README.md) mit `CELESTIA_MESH_PRIMARY_VOTER=1` oder `CELESTIA_MESH_REPLICA_WORKER=1` und zur Konfiguration passender `CELESTIA_MESH_INSTANCE_ID` einrichten. MeshCore schreibt die aktuelle Wahl mit Primary und Amtszeit in `lease_file`. Fehlt eine gültige Wahl oder endet der Dienst, entfernt er seine Lease. Pro Wahlbereich nur eine Quelle verwenden. Das bisherige Verhalten bleibt ohne `CELESTIA_MESH_SYNC_CONFIG` erhalten.

## Prüfung und Fehlerverhalten

Alle zwei Sekunden nach Abschluss eines Durchlaufs prüft MeshCore die lokale Lease. Der Primary lädt keine Kopie. Eine Replik ruft ausschließlich `GET /v1/server-registry/snapshot` über gegenseitig authentifiziertes TLS ab. Proxy und Weiterleitungen sind ausgeschaltet. Der Verbindungsaufbau darf 1,2 Sekunden und der gesamte Abruf drei Sekunden dauern. Die Antwort darf höchstens 256 KiB umfassen.

MeshCore prüft Umgebung, Deployment, Primary, Amtszeit und Revision. Innerhalb derselben Amtszeit darf der Primary nicht wechseln und die Revision nicht sinken. Eine unveränderte Revision erlaubt eine erneuerte Gültigkeit bei gleichem Inhalt. Die Gültigkeit beträgt höchstens 15 Sekunden und endet spätestens mit der lokalen Lease. Unmittelbar vor dem atomaren Austausch von `replica.json` prüft MeshCore erneut die Wahl. Bei Fehlern bleibt der letzte Stand erhalten und läuft regulär ab. Die Server Registry überprüft jede Übernahme und speichert den letzten angenommenen Stand in `accepted.json`. Diese Dateien auch nach einem Neustart beibehalten.

Der MeshCore-Gesundheitsstatus zeigt die letzte erfolgreiche Replikation, den Besitz der Wahl-Lease oder eine Störung an. Ob die Server Registry nach einer Wahl bereits Schreibzugriffe zulässt, entscheidet sie selbst.

Der Integrationstest verwendet Python 3, OpenSSL, temporäre Zertifikate und den echten Registry-Listener auf der Loopback-Adresse. Aus dem Verzeichnis dieser Anleitung ausführen.

```sh
cmake -S Tests -B /tmp/mesh-tests
cmake --build /tmp/mesh-tests
ctest --test-dir /tmp/mesh-tests --output-on-failure
```

Für den gemeinsamen Übergabetest als unprivilegierter Benutzer `initdb`, `pg_ctl` und `psql` im PATH bereitstellen. Andernfalls überspringt Python diesen Fall. Der Test startet PostgreSQL über einen temporären Unix-Socket, wartet auf den Ablauf der ersten Lease und prüft die Übernahme der Revision über zwei getrennte Identitäten.
