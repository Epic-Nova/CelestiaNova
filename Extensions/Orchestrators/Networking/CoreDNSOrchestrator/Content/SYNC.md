# DNS auf Primary und Replikaten

Alle Änderungen gehen an einen Primary. Er rendert geprüfte lokale Zonendateien und veröffentlicht beim Speichern den vollständigen Zonensatz in Redis. Replikate laden ausschließlich diesen Stand, prüfen ihn selbst und behalten ihren eigenen Listener. Der DNS-Prozess antwortet aus lokalen Dateien und optional aus dem Redis-Antwortcache. Bei Redis-Ausfall bleibt die letzte erfolgreich übernommene Revision verfügbar.

Die [CLI-Grundlagen](README.md) beschreiben JSON-Plan, Record-Typen und Revisionen. Für jeden Knoten gilt ein eigenes privates, dauerhaftes Laufzeitverzeichnis. Mehrere unabhängige Primarys mit Schreibrechten für denselben Namespace sind unzulässig.

## Erster Start und Terminal

Vom Linux-Paketverzeichnis aus arbeiten. Die Funktion gibt auch Protokolle aus. Die Ergebniszeile beginnt mit `{`. Die interaktive Variante braucht ein echtes Terminal auf stdin und stdout.

```bash
dns_action() {
  ./bin/CelestiaNova --run-once --load-extension corednsorchestrator "$@"
}
content=Extensions/Orchestrators/Networking/CoreDNSOrchestrator/Content
export CELESTIA_RUNTIME_ROOT=/var/lib/celestianova/content
export CELESTIA_COREDNS_RUNTIME_ROOT=/var/lib/celestianova/dns-west
install -d -m 0700 "$CELESTIA_RUNTIME_ROOT" "$CELESTIA_COREDNS_RUNTIME_ROOT"
dns_action --coredns-apply "$content/Examples/mail.json" --coredns-expect 0
dns_action --coredns-edit
dns_action --coredns-show active
```

Mit ↑ und ↓ navigieren, mit Enter öffnen und Eingaben übernehmen. In Listen fügt `a` einen Eintrag hinzu, `x` entfernt ihn nach Bestätigung. Bei Record-Typen geht auch die Auswahl per Pfeiltaste. Leere optionale Felder verwenden wieder den Standard. Esc geht zurück, `q` verwirft den Entwurf nach Bestätigung. `s` prüft das gesamte Dokument und fragt vor dem Speichern nach. Bei einem konkurrierenden Schreibvorgang die aktuelle Revision neu laden. CanvasCore liest die Felder aus dem [JSON-Schema](Schemas/coredns-zone-management.schema.json), der Orchestrator prüft zusätzlich die DNS-Regeln.

## Antwortcache und RRL

Docker Engine für Linux mit Compose v2 und Host-Netz, OpenSSL und `dig` auf dem Testhost bereitstellen. Für das Celestia-Image entweder `dns_action --coredns-service install` auf einem Build-Host ausführen oder das geprüfte Archiv mit `docker image load -i celestia-dns-image.tar.gz` laden. Das Image wird auch auf Knoten gebraucht, die nur Snapshots übertragen. Die [Plugin-Anleitung](Plugins/README.md) enthält Versionsstände, ACLs, TLS und RRL-Grenzwerte.

1. Getrennte Redis-Zugänge für `cache`, `writer` und `reader` anlegen. Nur der Primary erhält den Writer. Der dauerhafte Snapshot nutzt `nova:snapshot:west`. Der flüchtige Antwortcache nutzt `nova-west:*`. Getrennte Redis-Instanzen oder getrennte Aufbewahrungsregeln vorsehen.
2. Die zum Prozess gehörenden KeyForge-Credentials als private Dateien unter `CREDENTIALS_DIRECTORY` bereitstellen. Für `keyforge://dns/cache` heißt die Datei `keyforge_dns-cache`, analog für Writer und Reader. Zufällige hexadezimale Werte mit mindestens 32 Zeichen verwenden. Keine Passwörter in Konfiguration, Argumenten oder Logs. Die Credentials müssen außerhalb des DNS-Verzeichnisses liegen.
3. Das folgende Fragment in den **vollständigen** aktuellen Plan integrieren. Namen und Port anpassen. Mit `--coredns-apply plan.json --coredns-expect N` und der aktuellen lokalen Revision anwenden. Beim Hinzufügen, Ändern oder Entfernen eines Plugins anschließend `--coredns-service up` aufrufen, damit Image, Mounts und Container aktualisiert werden. Reine Record-Änderungen werden automatisch geladen.

```json
{
  "redisCache": {
    "namespace": "west",
    "host": "redis.internal.example.test",
    "port": 6380,
    "username": "cache",
    "usePrivateCA": true,
    "success": 60,
    "denial": 15
  },
  "rrl": {"mode": "observe"}
}
```

```bash
export CELESTIA_DNS_REDIS_PASSWORD=keyforge://dns/cache
export CELESTIA_DNS_REDIS_CA=/etc/celestianova/dns/redis-ca.pem
dns_action --coredns-service up
dns_action --coredns-service status
dns_action --coredns-service probe
```

Bei öffentlicher Vertrauenskette `usePrivateCA` und die CA-Variable weglassen. Der Snapshot-Client nutzt eine gesetzte CA ebenfalls. Die Datei enthält ein öffentliches PEM-Zertifikat und muss dem ausführenden Benutzer gehören, mit Modus 0600. Verbindungen außerhalb von `127.0.0.1` erfordern TLS. Ein reiner lokaler Cache lässt sich mit `"redisCache":{"namespace":"west","port":16379}` starten. Celestia verwaltet dann einen auf Loopback gebundenen Redis 7 mit 128 MiB und ohne Persistenz. Er eignet sich ausschließlich für den Antwortcache.

`observe` zählt Überschreitungen. Die Auswertung erfordert einen geschützten Metrikzugang, siehe [RRL](Plugins/README.md#response-rate-limiting). `enforce` erst nach Messung des eigenen Verkehrs einstellen. Das öffentliche Profil benötigt zusätzlich `exposure: authoritative` und den richtigen Listener. Das Beispiel bleibt auf Loopback.

## Lokale Zonen oder MariaDB über Auth

Der normale Primary verwaltet Zonen lokal und braucht keine Auth-Sitzung. Für MariaDB die folgenden Schritte **nur auf dem Primary** vornehmen. Der geprüfte [Auth-API-Stand 1744453](https://github.com/Epic-Nova/Auth-API/tree/1744453) aus `feature/server-login` unterstützt das Ziel `Server`. Die CLI sendet HTTPS-Anfragen an `/api/v1/attachable-data/`. SQL-Zugangsdaten werden nirgends auf einem DNS-Host benötigt.

* [dns-binding.json](Examples/dns-binding.json) in ein privates Verzeichnis kopieren, Modus 0600. `serverId` ist der registrierte `ServerAuthenticatableIdentifier` des aktiven Shards mit zugeordneter Anwendung. Die Liste `domains` enthält exakt die freigegebenen normalisierten Zonennamen ohne abschließenden Punkt. Einen eigenen `scope` pro Primary verwenden. Dieser ergibt den Typ `dns.zones.west`.
* Das KeyForge-Credential `keyforge_dns-attachment-session` enthält ein einzeiliges JSON-Objekt mit `origin` (HTTPS-Ursprung ohne Pfad) und `token` (aktuelles Bearer-Token ohne Präfix). Der geprüfte API-Stand erfordert eine vertrauenswürdige Anwendung, das Recht `AttachableData.Manage` und eine reguläre Sitzung. Workload-Tokens werden abgelehnt. Die Sitzung vor Ablauf erneuern.
* `init` legt genau einmal den geschützten Typ an. Bei vorhandenem Typ `show` und danach `refresh` verwenden. Eine leere Datenbank überschreibt keine lokalen Zonen. Mit `publish` den vollständigen zum lokalen Listener passenden Plan samt Zonen übergeben. In Auth landen nur `schema_version`, `generation` und `zones`, insgesamt höchstens 65 535 Bytes.

```bash
export CELESTIA_DNS_BINDING=/etc/celestianova/dns/west-binding.json
dns_action --coredns-sync init
dns_action --coredns-sync show
dns_action --coredns-publish plan.json --coredns-expect 0
dns_action --coredns-sync refresh
```

Bei `publish` ist `--coredns-expect` die zuletzt gelesene **Auth-Generation**. Für `apply` ist es die **lokale Revision**. Beide können voneinander abweichen. Nach Bindung gehen Änderungen über `publish` oder `--coredns-edit`. Für eine Rücknahme die Zonen aus `--coredns-show N` in den aktuellen Plan übernehmen und neu veröffentlichen. `apply` akzeptiert dann nur noch Änderungen an `rrl` und `redisCache` bei identischen Zonen. Die API hat noch keine atomare Versionsbedingung. Alle Schreiber müssen denselben Primary mit seiner lokalen Schreibsperre benutzen. Bei Fehler nach einer erfolgreichen Datenbankänderung zuerst `show` und `refresh` verwenden.

## Verteilung und Ausfall

Die [Primary-Konfiguration](Examples/primary.json) und [Replica-Konfiguration](Examples/replica.json) auf die jeweiligen Hosts kopieren. Modus 0600, reale Redis-Namen, ACL-Benutzer, Ports, Namespace und ggf. CA einstellen. Für den ersten Beitritt einer Replica ein **leeres** Laufzeitverzeichnis einrichten. Das Beispiel bindet den Listener nur auf Loopback. Die Rollenbindung wird gespeichert. Die Wiederholung derselben Bindung ist möglich, ein stiller Rollenwechsel ist gesperrt.

```bash
# Primary mit bereits aktiver lokaler Revision
export CELESTIA_DNS_SYNC_PASSWORD=keyforge://dns/writer
dns_action --coredns-join /etc/celestianova/dns/primary.json

# Auf jeder Replica mit eigener Umgebung und Reader-Credential
export CELESTIA_DNS_SYNC_PASSWORD=keyforge://dns/reader
dns_action --coredns-join /etc/celestianova/dns/replica.json
dns_action --coredns-service up
dns_action --coredns-service probe
```

Der Primary veröffentlicht sofort beim Speichern. `--coredns-sync refresh` liest am gebundenen Primary die API und verteilt den aktiven Stand. Ohne Auth-Bindung veröffentlicht er die lokalen Zonen. Auf der Replica lädt derselbe Befehl den aktuellen Snapshot aus Redis. Für sofortige Verteilung zuerst den Primary, anschließend die Replikate aktualisieren. Kleinere oder widersprüchliche Revisionen scheitern, identische Stände erzeugen keine neue Revision.

Wenn die Redis-Veröffentlichung fehlschlägt, kann die lokale Änderung bereits aktiv sein. Lokale Revision prüfen und `--coredns-sync retry` auf dem Primary aufrufen. Bei einer Störung auf der Replica bleibt der bisherige Stand aktiv. Nach Wiederherstellung `refresh` und nach dem Reload `--coredns-service probe` ausführen. Resolver außerhalb des Clusters behalten die bisherige Antwort bis zum TTL-Ablauf.

## Zeitgeber alle 30 Minuten

Die systemd-Vorlagen in [Sync](Sync) werden auf jedem beteiligten Host installiert. Sie setzen ein Paket in `/opt/celestianova` und den Dienstbenutzer `celestianova` mit Zugriff auf den lokalen Docker-Daemon voraus. Das Verzeichnis `/var/lib/celestianova/status` muss beschreibbar sein. In `/etc/celestianova/dns/west.env` die oben passenden Variablen als `NAME=WERT` ohne `export` setzen, einschließlich `CELESTIA_LOG_DIRECTORY=/var/lib/celestianova/logs`. Alle Laufzeitpfade unter `/var/lib/celestianova` halten. Verschlüsselte Credentials im Verzeichnis `/etc/celestianova/dns/west.credentials/` hinterlegen. systemd ergänzt beim Laden den Präfix `keyforge_`, z. B. aus `dns-reader`. Eine Replica erhält weder Auth-Bindung noch Auth-Sitzung.

```bash
sudo install -m 0644 "$content"/Sync/celestia-dns-sync@.{service,timer} /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl start celestia-dns-sync@west.service
sudo systemctl enable --now celestia-dns-sync@west.timer
systemctl list-timers celestia-dns-sync@west.timer
```

Der Timer läuft zur vollen und halben Stunde und holt verpasste Läufe nach. Für extern eingespielte Auth-Änderungen kann bei gleichzeitigem Abruf ein weiterer Zyklus nötig sein. Das Dashboard soll später die Reihenfolge explizit steuern. Die Vorlagen aktivieren sich beim Paketbau nicht von selbst.
