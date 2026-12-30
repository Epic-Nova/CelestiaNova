# Netzwerkverkehr über den Mesh-Client steuern

Ein angemeldeter Client kann dem gewählten Celestia-Primary für einzeln freigegebene Dienstinstanzen Änderungen am Routing vorschlagen und sie bestätigen. Die [Server Registry](SERVER-REGISTRY.md) schreibt den neuen Stand. Die angebundenen Load Balancer lesen ihn beim nächsten Abgleich. Eine positive Quittung bestätigt den Eintrag beim Primary. Bis alle Gateways neu gelesen haben, kann noch der vorherige Stand gelten.

## Bedienung

1. **Connect to network** öffnen, das Ziel prüfen und die Nova-ID-Anmeldung im Browser bestätigen. Das Konto benötigt die aktuelle Rolle `com.epicnova.roles.network-administrator` und einen Eintrag in der Betreiberfreigabe dieses Netzes.
2. Unter **Mesh nodes → Manage network traffic → Load targets** die erlaubten Instanzen abrufen. Über **Previous** und **Next** den Dienst und die Instanz auswählen. Die Liste zeigt Umgebung, Deployment, Zustand, Gesundheit und Gewicht. **Refresh Mesh nodes** oberhalb der Steuerung zeigt separat die Celestia-Mitglieder.
3. **Review weight** für ein Gewicht von 1 bis 100, **Review offline** zum Herausnehmen oder **Review restore** zur Wiederzulassung wählen. Die Vorschau ändert noch keinen Zustand. **Cancel** verwirft den lokalen Auftrag. **Confirm change** muss innerhalb von 30 Sekunden erfolgen.
4. Über **Load targets** das Ergebnis prüfen. Bei verlorener Quittung, abgelaufener Sitzung oder Primary-Wechsel zuerst den Zustand neu lesen. Keine automatische Wiederholung einer Änderung.

**Offline** nimmt eine Instanz aus der Auswahl. Prozess und Daten bleiben erhalten. Es muss mindestens eine weitere aktuell zulässige Instanz desselben Dienstes und Netzes mit passender Gateway-Bindung vorhanden sein. **Restore** erfordert vor erneutem Traffic einen erfolgreichen Healthcheck. Während eines Rollouts mit Vorgänger oder Nachfolger sind Änderungen gesperrt. Die Oberfläche erlaubt weder Prozessstopps noch die Zuweisung neuer Adressen, freie Kommandos oder den direkten Zugriff auf Hosts.

Client, Ingress, Gateway und Primary akzeptieren höchstens 7.793 Byte pro Operator-JWT. Zusammen mit `Bearer ` sind das 7.800 Byte im Feld `Authorization`. Bei umfangreichen Rollen und Berechtigungen muss die Auth-API diese Grenze bei der Ausstellung einhalten. Der Client lehnt längere Tokens bereits bei der Anmeldung ab.

[Ablauf im Diagramm](../../../../../../../Docs/Abbildungen/client-steuerung.png)

## Private Einrichtung

Für `gateway-runtime` die [Control-Ergänzung](../gateway-mesh-control.compose.yaml) aktivieren. Der Infrastrukturplan wählt sie mit `CELESTIA_CONTROL_ENDPOINT` für den vollständigen Zielpfad und `CELESTIA_CONTROL_IDENTITY` für das private Verzeichnis mit `ca.pem`, `client.pem` und `client-key.pem`. `CELESTIA_GATEWAY_TLS_HEALTH_HOST` ist der Standardhost des öffentlichen Gateways. Dateien mit `0600` und das Verzeichnis mit `0700` bereitstellen. Bei einem direkt gestarteten Dienst dieselben Werte über die nachfolgenden Gateway-Variablen setzen.

Die Funktion ist optional und standardmäßig aus. Der lokale Dev-Plan benötigt sie nicht für die Anmeldung. Für schreibenden Zugriff sind die [private Mesh-Bereitstellung](../mesh-registry.compose.yaml), eine gültige Wahl, ein startfähiger Registry-Writer und eine Auth-API mit veröffentlichter Operation `authentication.validate` erforderlich. Die Auth-API des jeweiligen Netzes muss den Account und dessen aktuelle Rollen verifizieren. Für unterschiedliche Vertrauensbereiche getrennte Betreiberfreigaben verwenden.

1. Pro Knoten eine eigene ACL-Datei innerhalb seines Verzeichnisses `node` anlegen. Im Container wird das Verzeichnis als `/etc/celestia` eingebunden. Für die Datei den Eigentümer des Dienstes (im Beispiel UID 10001) und Modus `0600` verwenden. Die Beispielwerte für IP, Account-UUID, Ziel und Zertifikate ersetzen. Den SHA-256-Fingerabdruck des DER-Blattzertifikats jedes berechtigten Gateways mit 64 kleinen Hexzeichen eintragen. Private Schlüssel auf die jeweiligen Dienste beschränken.
2. `CELESTIA_MESH_CONTROL_FILE=/etc/celestia/mesh-control.json` für den Registry-Dienst setzen. Der eigene TLS-1.3-Listener prüft die Clientkette und den Fingerabdruck. Nur den festgelegten privaten VPN-Zugang vom Gateway zum Listener erlauben. Die öffentliche Schnittstelle bleibt auf `POST /gateway/v1/mesh/control` begrenzt. Die internen `/v1/server-registry/`-Pfade bleiben privat.
3. Am Rust-Gateway den vollständigen internen Zielpfad über `GATEWAY_MESH_CONTROL_URL` (etwa `https://primary.mesh.internal:19444/gateway/v1/mesh/control`) und die Dateien `GATEWAY_MESH_CA_FILE`, `GATEWAY_MESH_CERT_FILE`, `GATEWAY_MESH_KEY_FILE` konfigurieren. Der [Compose-Zusatz für das Gateway](../gateway-mesh-control.compose.yaml) liest dafür `CELESTIA_CONTROL_ENDPOINT`, `CELESTIA_GATEWAY_TLS_HEALTH_HOST` und `CELESTIA_CONTROL_IDENTITY` mit den Dateien `ca.pem`, `client.pem` und `client-key.pem`. Der Zielname muss dem TLS-Zertifikat entsprechen und zum gewählten Primary führen. Bei Wahlwechsel den privaten Zielnamen oder die interne Weiterleitung umstellen. Ein irrtümlich angesprochener Leser verweigert den Auftrag.
4. Der Primary prüft jedes Mal den nativen Operator-Bearer über `POST /api/v1/authentication/validate` am festen internen HTTPS-Ursprung der Auth-API, mit dem angegebenen CA-Bündel und TLS 1.3. Er akzeptiert ausschließlich die bestätigte native Kontoidentität samt korrektem Client, Audience, Scope, Rolle, JTI und nicht abgelaufener Gültigkeit. Ein Benutzer kann nur die ausdrücklich seinem Account zugewiesenen Ziele sehen und nur deren erlaubte Aktionen anfordern. Eine leere Aktionsliste erlaubt das Lesen. Für Entzug oder Rotation die ACL-Datei atomar austauschen. Gateways und Accountfreigaben werden pro Abruf neu geprüft. Änderungen an Listener oder Auth-Ursprung benötigen einen Neustart.

```json
{
  "schema_version": 1,
  "environment": "development",
  "deployment": "testing",
  "gateway_fingerprints": ["<SHA-256 des Gateway-Clientzertifikats>"],
  "auth_origin": "https://auth.mesh.internal",
  "auth_ca_file": "/etc/celestia/auth-ca.pem",
  "listener": {
    "address": "10.40.1.1",
    "port": 19444,
    "cert": "/etc/celestia/control.pem",
    "key": "/etc/celestia/control.key",
    "ca_file": "/etc/celestia/gateway-client-ca.pem"
  },
  "operators": {
    "255d89a9-1256-4491-b4fd-d708660e2bd0": [
      {"service": "auth-api", "id": "blue", "network": "first", "actions": ["weight", "offline", "restore"]},
      {"service": "auth-api", "id": "green", "network": "first", "actions": []}
    ]
  }
}
```

## Auftrag und Prüfumfang

MeshCore und Portal senden strukturierte JSON-Aufträge bis 2 KiB. Allein `action=dashboard` mit `op=upload` darf bis 16 KiB einschließlich Base64-Daten übertragen. Der [Dashboard-Katalog](../../../../../../../Docs/CONTROL-CENTER.md) verwendet zusätzlich `view`, `prepare`, `confirm` und `download`. Eine Antwort ist auf 64 KiB begrenzt. Der Server verknüpft die zufällige einmalige Bestätigung mit Account, JTI, Dienst, Instanz, Aktion, aktuellem Start, Wahlperiode und Instanzrevision. Die Bestätigung gilt nur für die Vorschau dieses Primary-Prozesses. Eine neue Wahl, konkurrierende Änderung, geänderte Berechtigung oder fehlende Reserve blockiert die Ausführung. Das Protokoll erfasst erfolgreiche Änderungen mit Account, Aktion, Ziel, Wahlperiode und neuer Revision. Token und Bestätigungsticket dürfen in keinen Log gelangen.

| Aufruf | JSON-Beispiel | Antwort |
|---|---|---|
| Liste | `{"action":"list"}` | `term`, Umgebung, Deployment und `targets` mit erlaubten Aktionen |
| Vorschau | `{"action":"prepare","operation":"weight","weight":25,"service":"auth-api","id":"blue","term":2,"instance_revision":3}` | Geprüfte Kopie als `proposal`, kurzlebiges `ticket` und `expires_in` in Sekunden |
| Bestätigung | `{"action":"confirm","ticket":"<einmaliges Ticket>"}` | `applied`, Ziel, Zustand, Gewicht und neue Revision |

`python3 -B -m unittest -q test_mesh_control test_server_registry test_daemon test_primary_tls test_topology` aus diesem Verzeichnis prüft den Betrieb lokal. Der Test verwendet echte TLS-Verbindungen, eine temporäre Server Registry und eine simulierte Auth-API. Er prüft unter anderem Rollenentzug zwischen Vorschau und Bestätigung, fehlendes Clientzertifikat, entfernte Freigaben, geänderte Wahl, fehlende Reserve und Wiederverwendung einer Bestätigung. Der Test ersetzt keine Staging-Abnahme mit realen Gateways, Auth und VPN.

Der [Terminaltest](../../../../../../Core/AegisCore/Tests/MeshClientPty.py) startet nach einem Linux-Production-Build den tatsächlichen Client. Im Projektstamm mit `python3 -B Extensions/Core/AegisCore/Tests/MeshClientPty.py` ausführen. Die lokale Testumgebung simuliert den Gateway und die Browserfreigabe der Auth-API. Der Test prüft die PKCE-Bindung, lädt einen registrierten Dienst über die Oberfläche und ändert sein Gewicht beim privaten Primary von 100 auf 25. Vor der Bestätigung muss das Gewicht bei 100 bleiben.
