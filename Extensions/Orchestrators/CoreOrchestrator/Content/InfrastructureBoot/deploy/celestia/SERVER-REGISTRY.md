# Server Registry und Updates im Gateway

Die Server Registry verknüpft freigegebene Dienstinstanzen, zuständige Hosts, Zustand, IP-Adresse und tatsächlich aktivierte Software. Nur der gewählte Celestia-Primary nimmt Änderungen an und prüft die Ziele. Andere Celestia-Knoten lesen lokale, zeitlich begrenzte Kopien. Die Fleet Registry liefert weiterhin die Sollversion pro Rolle. Für die operative Wahl gibt es den [privaten PostgreSQL-Writer](../../../../../../Core/MeshCore/Content/RegistryLease/README.md).

## Weitere Server im Owner-Dashboard

Auf einer vorhandenen Owner-Installation zuerst auf dem Owner-Arbeitsplatz `python3 scripts/upgrade_controls.py` aus dem Verzeichnis `InfrastructureBoot` ausführen. Der ursprüngliche Owner benötigt die aktuelle Netzwerkadministrator-Rolle sowie die Freigaben für interne Pakete und Server. Unter **Servers → Add server** eine eindeutige Host-ID wie `west-one`, den Standort `west` und die erlaubten Ringe auswählen. Zur Auswahl stehen die freigegebenen Ringe `internal`, `first`, `second` und `third`. Die Bestätigung gilt einmalig für 30 Sekunden in derselben Sitzung.

Der lokale Owner erscheint als **Local**. Weitere Einträge bleiben zunächst **Pending**. Die Single-Host-Primary speichert die Freigaben in `/state/dashboard/registry/servers.json` im persistenten Owner-Volume. Man kann den Fingerabdruck später über **Set certificate fingerprint** ergänzen. Der Server erhält durch diesen Eintrag keinen Shell-Zugang und keine Rechte für Dienste, Routen oder Registry-Ereignisse. Die Primary baut keine Verbindung zum eingetragenen Host auf.

### Privaten Nachweis aktivieren

1. Über einen unabhängigen, vertrauenswürdigen Kanal das Clientzertifikat des zusätzlichen Hosts prüfen. Auf diesem Host liefert `openssl x509 -in host.crt -outform DER | openssl dgst -sha256` den Fingerabdruck. Ausschließlich die 64 kleinen Hexzeichen im Dashboard bestätigen. Der private Schlüssel bleibt auf dem Host.
2. Auf dem Owner unter `/etc/celestia-owner/secrets/celestia/` die Serverkette `server-enrollment.crt`, den Schlüssel `server-enrollment.key` und die eigene Client-CA `server-enrollment-ca.pem` bereitstellen. Diese CA muss von der Gateway-CA getrennt sein. Alle drei Dateien müssen reguläre Dateien mit Modus `0600` und demselben Eigentümer wie `dashboard-owner.json` sein. Die Kette muss zum internen Namen der Primary passen.
3. Erst danach im selben Verzeichnis `server-enrollment.json` mit `{"enabled":true}` und denselben Dateirechten anlegen. Den Owner-Container `cn-owner-celestia` kontrolliert neu starten. Ohne diese Datei bleibt der Listener aus. Zur Rücknahme `{"enabled":false}` setzen und neu starten. Ungültige TLS-Dateien verhindern den Start bei aktivierter Anmeldung.
4. Ausschließlich im vorab eingerichteten privaten Verwaltungsnetz eine TLS-durchgängige Verbindung zur internen Primary-Adresse auf TCP 19443 erlauben. Im Standardnetz ist das `172.30.241.13:19443`. Die Installation öffnet keinen öffentlichen Port und richtet keine entfernte Netzwerkverbindung ein. Ohne diesen privaten Weg bleibt der Eintrag vorgemerkt.

Auf dem zusätzlichen Host den folgenden Aufruf mit den tatsächlichen Namen und Werten aus dem Dashboard ausführen. Der Beispielname zeigt auf die private Verbindung. `primary-ca.pem` dient der Prüfung der Serverkette.

```bash
curl -q --fail --silent --show-error --noproxy '*' --max-time 10 --tlsv1.3 \
  --cacert primary-ca.pem --cert host.crt --key host.key \
  --header 'Content-Type: application/json' \
  --data-binary '{"host":"west-one","site":"west","environment":"production","deployment":"release"}' \
  https://registry.example.test:19443/v1/server-registry/enroll
```

Nach erfolgreicher Prüfung meldet die Primary `status=verified` und `valid_until` als Unix-Zeitpunkt. Den Aufruf auf dem Host beispielsweise jede Minute wiederholen. Nach fünf Minuten ohne gültigen Kontakt, bei Zertifikatsablauf, bei neuem Fingerabdruck oder einer anderen Client-CA wechselt **Verified** zurück zu **Pending**. Bei Verlust eines Schlüssels sofort die Freigabe entfernen.

`Registry.approved_host(host, site, ring)` prüft die aktuelle Freigabe für eine spätere Platzierung. Der bestehende Placement-Worker benötigt weiterhin eigene freigegebene Angebote, Rollen und Kapazitätsdaten. Änderungen an Ringen und das Entfernen eines Servers beeinflussen die Freigabe im Verzeichnis. Sie stoppen keine bestehenden Dienste. Diese Owner-Einträge gehören ausschließlich zum ursprünglichen Owner und seiner Umgebung und werden nicht als Mesh-Snapshot an andere Knoten verteilt.

### Eine Rolle für einen verifizierten Server freigeben

1. In Fleet die Rolle diesem Host zuweisen und das signierte Paket im Nova Package Service bereitstellen. Die Werte für `role`, `packageId`, `version`, `sha256` und `target` aus demselben aktuellen Fleet-Plan übernehmen. `target` bindet den Host, die Rolle, das Paket, den Kanal, die Version und den Paket-Hash.
2. Unter **Servers → Verified → Approve recipe** den erlaubten Ring, die Paketdaten und die vorbereitete Laufzeit `systemd` oder `docker` wählen. Die Vorschau prüfen und bestätigen. Die Primary prüft die Zielkennung für die unterstützten Kanäle `stable`, `beta` und `canary`. Der Worker muss die tatsächliche Zuweisung und die Paketsignatur separat bestätigen.
3. Der nächste gültige mTLS-Aufruf liefert zusätzlich `recipe` mit Host, Standort, Umgebung, Deployment, Ring, Rolle, Paketdaten, Laufzeit, aktuellem Primary-Term und Freigaberevision. Ohne Freigabe fehlt das Feld. Ausführbare Befehle und Download-Adressen sind ausgeschlossen.
4. Nach erfolgreicher lokaler Gesundheitsprüfung kann der Worker beim nächsten Aufruf `applied` mit der exakten Zielkennung als Zeichenkette mitsenden. Nur eine passende Meldung innerhalb der letzten fünf Minuten bei weiterhin gültiger Identität ergibt **Reported healthy**. Die Anzeige bestätigt weder öffentliche Erreichbarkeit noch Routing.

**Clear recipe** entfernt die Freigabe. Ein Wechsel der erlaubten Ringe, des Zertifikat-Fingerabdrucks oder der Client-CA verwirft sie ebenfalls. Das Entfernen eines Eintrags stoppt keine bereits laufenden Dienste.

## Aktivierung der verteilten Registry

Ohne `CELESTIA_SERVER_REGISTRY_CONFIG` bleibt der vorhandene lokale Probe-Betrieb aktiv. Mit gesetztem Pfad sperren fehlende oder ungültige Wahldaten, abgelaufene Kopien und widersprüchliche Revisionen die Freigabe. Dann liefert die Bridge für die betroffene Abfrage HTTP 503. Eine gültige, aber leere Liste liefert HTTP 200 mit `instances: []`. Damit kann der Gateway die bisherige Auswahl verwerfen.

Für Linux pro Teilnehmer ein eigenes persistentes `state_dir` vorbereiten, Modus `0700`. Registry-Konfiguration, Lease, Snapshots und Freigabedateien sind private reguläre Dateien des Dienstbenutzers mit Modus `0600`. Die native Docker-Vorlage verwendet UID 10001. Nur die jeweiligen Dienste erhalten die nötigen Mounts. Die Wahlquelle schreibt in ein eigenes Verzeichnis. Den lesenden Prozessen dieses Verzeichnis schreibgeschützt bereitstellen, damit sie atomare Dateiersetzungen sehen.

1. Identische Instanzen und Ziele auf allen Celestia-Knoten über `CELESTIA_STATUS_INSTANCES_FILE` bereitstellen. Die aufgelösten Ziele müssen auf allen Knoten zur selben Installation gehören. Der Gateway erhält sein eigenes geprüftes Inventar.
2. `CELESTIA_CATALOG_ENVIRONMENT` und `CELESTIA_CATALOG_DEPLOYMENT` mit der Wahl abgleichen. Für Gateway-Probes bei abweichendem privatem Ziel `CELESTIA_GATEWAY_PROBE_HOST` auf den öffentlichen DNS-Namen des Gateways setzen. Der HTTP-Host gilt nur für `/gateway/v1/status`. Die TLS-Identität bezieht sich weiterhin auf das private Ziel.
3. `CELESTIA_MESH_SYNC_CONFIG` für die [MeshCore-Replikation](../../../../../../Core/MeshCore/README-SYNC.md) setzen. Dadurch lädt der Dienst automatisch die Extension `meshcore`. Bei externer Wahl `CELESTIA_MESH_LEASE_SOURCE=postgres` wählen. Primär- und Replikaknoten müssen dieselbe Wahlquelle verwenden. Der MeshCore-Pfad und die Registry müssen lokal dasselbe `state_dir` und dieselbe `lease_file` sehen.
4. `CELESTIA_SERVER_REGISTRY_CONFIG` pro Teilnehmer auf die Registry-Konfiguration setzen. Beispiel für den ersten Primary mit bereits vorbereitetem Lease-Term 7. Die drei Platzhalter in `peers` durch eigene SHA-256-Fingerabdrücke der DER-Clientzertifikate ersetzen, je 64 kleine Hex-Zeichen.

```json
{
  "node": "p1",
  "environment": "development",
  "deployment": "testing",
  "state_dir": "/var/lib/celestia/registry",
  "lease_file": "/var/lib/celestia/mesh/lease.json",
  "bootstrap_term": 7,
  "listener": {
    "address": "10.40.1.1",
    "port": 19443,
    "cert": "/run/credentials/registry.pem",
    "key": "/run/credentials/registry.key",
    "ca_file": "/etc/celestia/internal-ca.pem",
    "peers": {
      "<p2>": {"kind":"replica","node":"p2"},
      "<server-a>": {"kind":"host","host":"server-a","roles":["web"],"address_networks":["10.40.2.0/28"]},
      "<operations>": {"kind":"operator"}
    }
  }
}
```

Der erste Start ohne Vorzustand benötigt einen explizit freigegebenen `bootstrap_term`. Nur für die erstmalige Einrichtung auf dem vorgesehenen Primary setzen, danach entfernen. Die Wahl liefert `primary`, `term` und `expires_at` in Unix-Sekunden. Eine gültige Wahl allein gestattet keine Übernahme eines fremden Bestands.

Der Listener gehört auf die private IPv4-Adresse im VPN. Die Firewall lässt die Gegenstellen nur dort zu. Der Server verlangt TLS 1.3, eine vertrauenswürdige Clientkette und den freigegebenen Blatt-Fingerabdruck. Bearer-Token reichen dafür nicht. Den Socket der Bridge separat absichern. Der öffentliche Gateway darf keinen `/v1/server-registry/`-Pfad veröffentlichen.

## Freigegebene Ziele

Beispiel für einen Eintrag in `{"schema_version":1,"instances":[...]}` mit einer verwalteten Rolle. Für das zweite Ziel analog `green`, dessen Hostname und ein eigenes geprüftes Upstream-Ziel verwenden. Die öffentliche Adresse folgt dem bestehenden Schema für Umgebung und Deployment.

```json
{
  "service": "auth-api", "id": "blue", "name": "Auth Blue", "host_id": "blue",
  "probe": "auth",
  "registry": {"manager":"server-a","role":"web","network":"first","site":"west","weight":100},
  "route": {
    "environment": "development",
    "deployment": "testing",
    "public_origin": "https://auth-api.sakuras-playtime.blue.satorus-laboratory.epicnova.net",
    "upstream": "https://blue.auth.internal"
  }
}
```

Für einen per Fleet verwalteten Gateway muss der Eintrag zusätzlich die erwartete Rolle im Pool und den Shard festlegen. Diese Felder müssen zum Ziel der [Pool-Konfiguration](../network/gateway-pool.example.json) passen. Beispiel für eine Replika im Entwicklungslabor in einem eigenen Pool.

```json
{
  "service": "novagatewayservice", "id": "green", "name": "Gateway Green", "host_id": "green",
  "probe": "gateway",
  "registry": {"manager":"server-a","role":"edge","network":"first","site":"west"},
  "gateway": {"role":"replica","shard":"com.epicnova.shard.core"},
  "route": {
    "environment": "development",
    "deployment": "testing",
    "public_origin": "https://novagatewayservice.sakuras-playtime.green.satorus-laboratory.epicnova.net",
    "upstream": "https://green.gateway.internal"
  }
}
```

`registry.role` benennt das installierte Softwarepaket des Hosts. Für `gateway.role` sind `primary` und `replica` im Dateimodus sowie `shared` mit gemeinsamem Speicher zulässig. Auf dem Zielprozess müssen `GATEWAY_ROLE`, `GATEWAY_SHARD` und der Katalog zur Registrierung passen. Der Primary prüft den privaten HTTPS-Ursprung über TLS 1.3. Er verlangt HTTP 200, Schema 1, den Status `ready` sowie genau einen passenden Wert für jeden Header `X-Nova-Gateway-Role`, `X-Nova-Environment`, `X-Nova-Deployment` und `X-Nova-Shard`. Diese Prüfung gilt bei der Aktivierung, den periodischen Probes und vor der Stilllegung des Vorgängers. Ein Wechsel zu einer anderen Rolle oder einem anderen Shard ist als Versionswechsel gesperrt. Die zusätzliche Bindung ändert den Fingerabdruck der Deklaration. Für ältere verwaltete Gateways neue Slots mit neuer ID aufnehmen und nach der Umstellung die alten kontrolliert stilllegen.

Beim gemeinsamen Speicher lautet ein Eintrag etwa `"gateway":{"role":"shared","shard":"core","workload_cluster":"live-eu"}`. Der private TLS-Status muss genau eine passende Clusterkennung zurückgeben. Die Aktivierung und die Stilllegung des Vorgängers verlangen zusätzlich `X-Nova-Workload-Ready: 1`. Bei einem Ausfall der Workload-Datenbank bleiben die gewöhnlichen API-Routen eines ansonsten gesunden Gateways im Pool. Eine andere Clusterkennung erfordert eine neue Registrierung.

Die Kombination `service` und `id` bleibt stabil. `manager` benennt den zuständigen Host-Daemon. Jede neue Ausführung erhält eine neue `boot_id`. Eine geänderte IP ändert weder die Identität noch die freigegebene Route. Bei Start oder Neustart kann der Host die Adresse aus seiner lokalen Konfiguration melden. Die Registry begrenzt diese Angaben auf die freigegebenen Netze im Zertifikatseintrag. Eine bereits vergebene Adresse ist im selben Netzwerk für eine andere Host-ID gesperrt. Vor einer Neuzuweisung die alte Bindung aufheben. Netzwerk und Standort sind Inventarfelder. Den Netzzugang selbst regeln VPN, Firewall und Zertifikate.

Ohne `registry.role` genügen erfolgreiche Probes. Mit Rolle startet ein Slot als `empty` und benötigt den expliziten Rollout. Die Konfiguration unterstützt bis zu 128 Einträge pro Scope im vorhandenen 64-KiB-Inventar. Die private Kopie bleibt auf 256 KiB begrenzt. Änderungen an bestehenden Zielen oder die Wiederverwendung einer stillgelegten ID sind gesperrt. Für ein neues Ziel den alten Primary anhalten, den letzten Stand sichern und das erweiterte Inventar auf allen Knoten bereitstellen. In `state_dir/admission.json` die exakten Ergänzungen, sortiert nach Dienst und ID, zusammen mit der letzten bestätigten Revision freigeben. Beim Wiederanlauf in derselben Amtszeit bleiben bestehende Einträge erhalten.

```json
{"primary":"p1","term":7,"revision":43,"add":[["auth-api","green"]]}
```

## Rollout über den Host

Der [Host-Daemon](../../../../../../../Tools/DeploymentKit/fleet_host.py) prüft weiterhin die Freigabe des Primary, das signierte Paket und die gewählte Rolle. Der [Traffic-Client](../../../../../../../Tools/DeploymentKit/fleet_traffic.py) ergänzt für ausdrücklich konfigurierte Rollen die Rückmeldung an Celestia. Im folgenden Ausschnitt stehen die zusätzlichen Einstellungen. Das Clientzertifikat des Hosts muss in `peers` freigegeben sein. Die Ziele unter `origins` müssen sämtliche erlaubten Primary-Kandidaten abdecken.

```json
{
  "lease_file": "/var/lib/celestia/mesh/lease.json",
  "traffic_hook": "/usr/local/libexec/celestia-slot",
  "traffic_registry": {
    "origins": {"p1":"https://p1.mesh.internal:19443","p2":"https://p2.mesh.internal:19443"},
    "roles": {"web": {
      "service":"auth-api", "slots":["blue","green"],
      "addresses":{"blue":"10.40.2.4","green":"10.40.2.5"}
    }}
  }
}
```

`lease_file` kann auch auf Fleet-Primary, Worker und Clients gesetzt werden. Dann gelten die aktuelle lokale Wahl und die bestehende Liste zugelassener Primaries. Bei fehlender oder veralteter Datei erfolgt kein Rückgriff auf die Auth-API. Ohne dieses Feld verwendet Fleet den bisherigen Wahlendpunkt. Der Traffic-Client nutzt `cert`, `key` und `ca_file` des jeweiligen Workers.

Der Betreiber stellt das ausführbare, für Laufzeitpakete schreibgeschützte Hook-Programm bereit. Für verwaltete Rollen erhält es sechs getrennte Argumente. Sie stehen für Phase, Rolle, Release-Instanz-ID, Runtime-Handle, Slot-ID und Boot-ID. Die Phase `probe` prüft die Zuordnung zum gestarteten Dienst. `activate` schaltet den vorbereiteten Slot am lokalen Ziel frei. `drain` wartet auf die kontrollierte Entleerung. Die Zuordnung zum konkret gestarteten Container oder zur systemd-Unit muss der Hook überprüfen. Die Primary-Probe prüft anschließend den deklarierten Dienstendpunkt. Ein generisches HTTP 200 allein kann die Containeridentität nicht belegen.

1. Der Host reserviert einen freien Slot als `warming`. Er startet die neue Instanz, prüft die Anwendung und führt den lokalen Hook aus.
2. Der Primary prüft das freigegebene Ziel selbst. Beim Erfolg werden neue und alte Instanz in derselben Revision aktualisiert. Der neue Slot erhält zuerst zehn Prozent seines konfigurierten Gewichts, mindestens eins. Innerhalb von 27 Sekunden steigt das Gewicht auf den vollen Wert.
3. Bei Feature-Updates fällt das Gewicht des Vorgängers über höchstens 30 Sekunden, begrenzt durch die bisherige Ablösefrist. Fällt der Nachfolger vorher aus, ist der gesunde Vorgänger bis zur Frist weiterhin nutzbar. Ein Patch schaltet nach erfolgreicher Aktivierung sofort um. Die fünf Minuten ab Veröffentlichung bilden das bestehende Patch-Ziel. Eine Überschreitung wird im Host-Journal vermerkt. Mit Ablauf der Frist bleibt der Vorgänger auch bei einem späteren Ausfall seines Nachfolgers aus dem Pool ausgeschlossen. Ist dann kein anderes Ziel gesund, ist der Dienst vorübergehend nicht verfügbar. Die Broker-Sammelfenster bleiben davon unabhängig.
4. Bei Fälligkeit prüft der Primary vor `drain` den gesunden Nachfolger erneut. Danach entleert und stoppt der Host die alte Instanz. Der Slot wird für eine spätere Version frei. Fehlende Reserveplätze blockieren den Rollout. Entsprechend der Zahl gleichzeitig auslaufender Versionen genug Slots einplanen.

Bestandsinstallationen ohne gespeicherte Routing-ID müssen kontrolliert in ein neues Slot-Paar übernommen werden. Bei unklarer Rückmeldung nach einer Reservierung vor dem nächsten Rollout das Host-Journal und `inspect` abgleichen. Ein verwaister `warming`-Slot darf nach Prüfung seiner Boot-ID und des tatsächlichen Prozesszustands per `abort` freigegeben werden. Ein Wechsel der freigegebenen Slot-Zuordnung durch eingehende Paketdaten ist ausgeschlossen.

## Steuerung, Sperren und Status

Der [Mesh-Client](MESH-CONTROL.md) unterstützt auf Wunsch die bestätigte Änderung von Gewicht und Verfügbarkeit über einen eigenen mTLS-Listener mit enger Accountfreigabe. Die folgenden privaten Betreiberendpunkte bleiben intern.

- `GET /v1/server-registry/snapshot` ist für eingetragene Celestia-Replikas reserviert. Der Primary schreibt `snapshot.json`, MeshCore aktualisiert `replica.json`. Nur der Primary stellt neue Beobachtungen an.
- `GET /v1/server-registry/dns-inventory` ist für das Zertifikat eines Operators oder eines separaten Lesers mit `{"kind":"dns-reader"}` bestimmt. Dieser Leser darf weder den Snapshot abrufen noch Ereignisse senden. Ausschließlich der Primary exportiert freigegebene, gesunde First-Party-Routen mit Dienstkennung, Host-ID, Instanz-ID, Umgebung, Deployment und dem registrierten öffentlichen Hostnamen. Die Ausgabe enthält die Wahlperiode und Revision. Die [Vorschau am DNS-Primary](../../../../../../../Docs/NETWORK-ROUTING.md#vom-inventarexport-zur-dns-vorschau) fügt ausschließlich fehlende CNAMEs hinzu. Das Entfernen eines DNS-Eintrags braucht eine eigene geprüfte Zonenänderung.
- `POST /v1/server-registry/event` akzeptiert JSON mit maximal 2 KiB. Für `inspect` beispielsweise `{"action":"inspect","service":"auth-api","id":"blue","role":"web","term":7}` senden. Jede Änderung benötigt zusätzlich die zurückgegebenen Werte `instance_revision` und `boot_id`. Fremde Rollen, alte Starts und konkurrierende Änderungen erhalten keine Freigabe. Für jeden weiteren Schritt die aktuelle Antwort verwenden.
- Operatoren können das Gewicht mit `weight` auf 1 bis 100 setzen und mit `address` eine IP hinterlegen oder durch JSON `null` freigeben. `offline` nimmt die Instanz aus der Auswahl. `restore` erlaubt nach erneuter erfolgreicher Probe wieder Traffic.
- Für die endgültige Stilllegung einer aktiven, verwalteten Instanz zuerst alle Vorgängerversionen ablösen. Dann als Operator `offline` und anschließend `kill` mit `confirm` gleich der aktuellen Boot-ID senden. Die Instanz wechselt zu `retiring`. Den autorisierten Fleet-Auftrag `retire` mit `old` gleich der aktiven Release-Instanz-ID aus dem Host-Journal senden. Ausschließlich der zuständige Host bestätigt `killed` nach lokal geprüftem Stopp. Der Tombstone `retired` sperrt alte Meldungen dauerhaft. Bei einem unverwalteten oder leeren Slot bestätigt der Operator den bereits erfolgten Stopp mit `stopped:true`. Diese Stilllegung entfernt keine Datenträger und ändert keinen Fleet-Sollzustand.
- Die private Bridge veröffentlicht unter `GET /routing/eligibility` nur geprüfte Kandidaten mit Dienst, ID, Host-ID, öffentlichem Ursprung, Gewicht, Phase und Instanzrevision. Die Antwort enthält zusätzlich Scope, Primary, Amtszeit, Revision und Gültigkeit. Ein Gateway darf nie länger als `valid_until` auf einen Stand vertrauen. Die Probes laufen parallel mit höchstens 16 Workern und einem Abstand von fünf Sekunden. Der Primary bündelt die fertigen Antworten alle 100 ms. Nach 15 Sekunden ohne gültige Beobachtung fällt das Ziel aus der Auswahl. Ein fehlgeschlagener Test meldet sofort einen Gesundheitsfehler. Der administrative Zustand `offline` bleibt einer ausdrücklichen Sperre vorbehalten. Auf der privaten Bridge prüft `/status` im Registry-Modus die Lesbarkeit des aktuellen Stands und meldet die Rolle `primary` oder `replica`.

## Übergabe und Tests

Vor dem Wechsel den alten Writer sperren. Seine letzte bestätigte Kopie sichern und mit der letzten bestätigten Revision vergleichen. Diese Kopie als `replica.json` am neuen Primary bereitstellen. Die Berechtigung unter `state_dir/handoff.json` muss exakt zum Quellstand und zur neuen Wahl passen.

```json
{"from":"p1","term":7,"revision":43,"to":"p2","next_term":8}
```

Eine Übergabe ist auch nach Ablauf und Neuwahl desselben Knotens nötig. Der neue Primary verwirft die bisherigen Health-Ergebnisse und prüft die Ziele selbst. Ist der letzte bestätigte Stand unbekannt, bleibt die Übergabe gesperrt. Das ist eine kontrollierte Übernahme. Automatische verlustfreie Übernahme ohne nachweislich vollständige Kopie bleibt offen.

`python3 -B -m unittest -q test_server_registry test_daemon test_primary_tls test_topology` in diesem Verzeichnis prüft die Wahlgrenzen, Revisionsschutz, Aufnahme, Offline-/Entfernungszustände, IP-Wechsel und parallele Bridge. [test_fleet_traffic.py](../../../../../../../Tools/DeploymentKit/tests/test_fleet_traffic.py) nutzt echte lokale TLS-Verbindungen, eine temporäre Hook-Datei und zwei HTTPS-Probeziele. Paketbereitstellung und Runtime sind dabei simuliert. Abnahmen mit echten Ziel-Hooks, Docker und systemd, WAN-Störungen und einem echten Wechsel des Datenbank-Writers bleiben erforderlich.


Der [Test des Updatewegs](../../../../../../Services/Infrastructure/NovaLoadBalancerService/Tests/test_update_flow.py) sendet echte Meldungen des Fleet-Clients per mTLS an die Server Registry. Der Rust-Eingang liest deren atomar ersetzten Snapshot. Drei lokale HTTPS-Testdienste bilden einen Primary und zwei Replikas nach. Der Test blockiert zwei laufende Anfragen, verweigert einem falsch konfigurierten Nachfolger die Freigabe und misst die Dauer von der Aktivierungsanforderung bis zur ersten Antwort der neuen Replika. Er prüft die Auslauffrist mit einer verkürzten Testzeit und bestätigt, dass die laufende Anfrage am alten Ziel abgeschlossen wird. Die Hostprozesse sind bereits gestartet. Ein Paketdownload, ein echter Prozessstopp und Netzlaufzeiten zwischen Standorten gehören zu separaten Abnahmen.

Nach dem [Linux-Build des Eingangs](../../../../../../Services/Infrastructure/NovaLoadBalancerService/README.md#linux-test-im-repository) aus dem Projektstamm ausführen.

```sh
service=Extensions/Services/Infrastructure/NovaLoadBalancerService
LD_LIBRARY_PATH="$PWD/Binaries/Libraries" python3 -B "$service/Tests/test_update_flow.py" \
  /tmp/nova-ingress-test "$PWD/Binaries/Libraries/libNovaLoadBalancerService-Production.so"
```
