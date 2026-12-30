# Datenbanken sichern und Staging befüllen

[protect.py](protect.py) ist ein separat aufrufbares Werkzeug für PostgreSQL und MariaDB. Das [Auth-Beispiel](auth.example.json) ist ausgeschaltet. Pro Datenbank ein eigenes Profil anlegen. Das Werkzeug übernimmt keine SQLite-Dateien, Redis-Inhalte, Mail-Blobs außerhalb der Datenbank oder Dateien des CDN.

| Vorgang | Wirkung |
| --- | --- |
| `plan` | Prüft das Profil offline und nennt die für Staging zugelassenen Tabellen. |
| `backup` | Sichert die ganze Quelldatenbank in zwei getrennten verschlüsselten Restic-Repositories. |
| `provision` und `probe` | Initialisieren ein leeres Ziel und prüfen beide Repository-Identitäten. |
| `watch` | Prüft Frist, beide Snapshot-IDs und bei aktivierter Spiegelung deren Aktualität. |
| `recover` | Liest die letzte bestätigte Sicherung in eine neue Datei und prüft SHA-256. |
| `sync` | Liest ausgewählte Spalten unmittelbar aus einem neuen, konsistenten Produktionssnapshot und befüllt eine vorbereitete Staging-Datenbank. |
| `manifest` und `mirror` | Erfassen das Tabelleninventar und aktualisieren die freigegebene Staging-Kopie wiederholt. |
| `alert` | Löst bewusst einen kritischen Alarm aus. |

## 3-2-1 einrichten

1. **Drei Kopien** ergeben sich aus dem produktiven Datenbestand, einer Sicherung auf einem eigenen lokalen Datenträger und einer zweiten Sicherung an einem anderen Standort. Mindestens zwei unabhängige Speichermedien verwenden. Das lokale Repository muss direkt unter einem Mountpoint auf einem anderen Dateisystem als das Arbeitsverzeichnis liegen. Bei einem fehlenden Mount darf die Kopie nicht unbemerkt auf der Systemplatte landen.
2. **Externes Ziel** über einen getrennt administrierten HTTPS-Rest-Server mit eigener CA, Authentifizierung, `--append-only`, getrennten Zugängen und unveränderlichen Snapshots betreiben. Der Betreiber muss Standort, physische Unabhängigkeit und Löschschutz prüfen. Die Software kann diese Eigenschaften an einer URL allein nicht feststellen.
3. **Schlüssel** für beide Repositories separat mit KeyForge bereitstellen. Die Wiederherstellung muss auch beim Ausfall von KeyForge möglich sein. Dazu die unabhängigen Wiederherstellungszugänge offline hinterlegen und ihren Einsatz üben. Für das externe Ziel nutzt der Job `RESTIC_REST_USERNAME` und `RESTIC_REST_PASSWORD` im Prozess des Restic-Clients. Das Repository-Passwort kommt aus einer eigenen Datei. Keine Geheimnisse im Git-Checkout oder in Kommandozeilenargumenten hinterlegen.
4. **Betriebsumgebung** unter Linux mit Python ab 3.11, `util-linux`, Restic mit REST-Zugangsdaten aus der Umgebung (getestet mit 0.18), `python3-psycopg` für PostgreSQL und `python3-pymysql` für MariaDB einrichten. Dazu passende native Clients mit `pg_dump` und `pg_restore` oder `mariadb-dump` installieren. Das Dienstkonto `celestia-data` braucht in seinem eigenen verschlüsselten Arbeitsverzeichnis vorübergehend Platz für zwei unverschlüsselte Dumps. Der Sicherungslauf nutzt anonyme Dateideskriptoren für die Klartextdaten und die temporäre Kennwortdatei. Linux muss Zugriff auf `/proc/self/fd` erlauben. Ein explizit wiederhergestellter Dump bleibt zur weiteren Verarbeitung auf dem Zielvolume.
5. **DB-Rechte** auf die gesicherte Datenbank begrenzen. Einen Exportzugang für den vollständigen konsistenten Dump einrichten. PostgreSQL muss alle relevanten Zeilen lesen können. MariaDB braucht InnoDB und Sichtbarkeit von Views, Triggern, Routinen und Events. Bei erhöhten Rechten eine isolierte Backup-Replik verwenden. Während des Dumps keine Schemaänderungen ausrollen. Netzwerkverbindungen verlangen CA- und Hostnamenprüfung. Für lokale, geschützte Unix-Sockets kann anstelle von `host` und `ca` ein absoluter `socket` angegeben werden, bei PostgreSQL das Verzeichnis, bei MariaDB die Socket-Datei.
6. **Profil** aus [auth.example.json](auth.example.json) erstellen. Für PostgreSQL den Treiber auf `postgresql` ändern und Datenbank, Port, Pfade sowie Projektion an das eigene Schema anpassen. Nur für Sicherungen kann der gesamte Abschnitt `staging` entfallen. Jedes Profil braucht ein separates Arbeitsverzeichnis, da dort auch die Sperre und die letzte Quittung liegen. Das Skript und die Units unter administrativer Kontrolle installieren. Für Profil und Geheimnisdateien eine einzelne private reguläre Datei je Wert unter der UID des Dienstkontos verwenden, ohne Links, mit Modus `0400` oder `0600`. Verzeichnisse auf `0700` setzen.

## Erster Start aus dem Celestia-Paket

Das Standardpaket mit CoreOrchestrator liefert den kompletten Ordner als Content aus. Die folgenden Schritte als Administrator auf dem Sicherungsrechner ausführen. Die [Kontodefinition](celestia-data.sysusers.conf) und [Verzeichnisdefinitionen](celestia-data.tmpfiles.conf) bereiten ausschließlich die lokale Umgebung vor. Für weitere Profile jeweils ein eigenes privates Arbeitsverzeichnis ergänzen.

```sh
cd /opt/celestianova/Extensions/Orchestrators/CoreOrchestrator/Content/InfrastructureBoot/deploy/data-protection
install -Dm0644 celestia-data.sysusers.conf /etc/sysusers.d/celestia-data.conf
install -Dm0644 celestia-data.tmpfiles.conf /etc/tmpfiles.d/celestia-data.conf
systemd-sysusers celestia-data.conf
systemd-tmpfiles --create celestia-data.conf
test -e /etc/celestia-data/auth.json || install -o celestia-data -g celestia-data -m0600 auth.example.json /etc/celestia-data/auth.json
```

Danach die bereits beschriebenen Speicher, Zugangsdaten und CA-Dateien für das Dienstkonto bereitstellen. Das Beispiel bleibt bis zur ausdrücklichen Aktivierung gesperrt. Die Quelldatenbank benötigt keine neuen Tabellen. Die Staging-Migration wird nur auf einem getrennten Ziel ausgeführt und verweigert Datenbanknamen ohne das Präfix `staging_`.

## Externen Tresor bereitstellen

Auf dem **separaten Tresorrechner** unter Linux den REST-Server für Restic, `htpasswd` und die [Systemkontodefinition](celestia-vault.sysusers.conf) bereitstellen. Der [Dienst](celestia-vault.service) verweigert den Start ohne gemountetes Volume, verwendet TLS und erzwingt private Repositories im Append-only-Modus. Netzwerkzugriff nur über das private Netz vom Sicherungsrechner erlauben. Die HTTPS-Adresse muss zum Serverzertifikat passen. Das Beispiel nimmt eine bereits bestätigte private Bind-Adresse aus `VAULT_IP` und einen leeren, separat gemounteten Datenträger an.

```sh
set -eu
install -Dm0644 celestia-vault.sysusers.conf /etc/sysusers.d/celestia-vault.conf
systemd-sysusers celestia-vault.conf
mountpoint -q /srv/celestia-vault
chown celestia-vault:celestia-vault /srv/celestia-vault
chmod 0700 /srv/celestia-vault
install -d -m0750 -o root -g celestia-vault /etc/celestia-vault
printf 'LISTEN=%s:8000\n' "${VAULT_IP:?private IPv4 required}" > /etc/celestia-vault/bind
install -m0640 -o root -g celestia-vault "$VAULT_CERT" /etc/celestia-vault/tls.crt
install -m0640 -o root -g celestia-vault "$VAULT_KEY" /etc/celestia-vault/tls.key
test -e /etc/celestia-vault/identities || install -m0640 -o root -g celestia-vault /dev/null /etc/celestia-vault/identities
htpasswd -B /etc/celestia-vault/identities auth
chown root:celestia-vault /etc/celestia-vault/identities
chmod 0640 /etc/celestia-vault/identities
install -m0644 celestia-vault.service /etc/systemd/system/
systemctl daemon-reload
systemctl enable --now celestia-vault.service
```

Für `auth` das separate Transportpasswort aus KeyForge im interaktiven Dialog eingeben. Die URL endet auf `/auth/`. Das Restic-Passwort bleibt allein auf der Sicherungsseite und im Offline-Tresor. Bei weiteren Kunden je einen Benutzer einrichten. Dem Backup-Konto keinen Shell-Zugriff auf den Tresor geben.

## Sicherung starten und überwachen

Die Beispiele setzen einen unter `/opt/celestianova/Extensions/Orchestrators/CoreOrchestrator/Content/InfrastructureBoot/deploy/data-protection` installierten Ordner und ein bereits eingerichtetes Dienstkonto voraus. Als Dienstkonto prüfen.

```sh
cd /opt/celestianova/Extensions/Orchestrators/CoreOrchestrator/Content/InfrastructureBoot/deploy/data-protection
profile=/etc/celestia-data/auth.json
python3 -IB protect.py "$profile" plan
```

Erst nach Prüfung aller Werte im privaten Profil `enabled` auf `true` setzen. Den ersten Lauf manuell abnehmen und die Alarmierung mit dem Bereitschaftsdienst testen.

```sh
# Nur für leere, neue Repositories. Auth ist der exakte Quelldatenbankname.
python3 -IB protect.py "$profile" provision --destination local --confirm Auth
python3 -IB protect.py "$profile" provision --destination offsite --confirm Auth
python3 -IB protect.py "$profile" probe
python3 -IB protect.py "$profile" alert
python3 -IB protect.py "$profile" backup
python3 -IB protect.py "$profile" watch
```

Die Initialisierung eines bestehenden Repositorys wird abgewiesen. `probe` und `backup` verlangen unterschiedliche Schlüssel und Repository-IDs. Die externe URL muss im Verzeichnis des konfigurierten Benutzers liegen, das Transportpasswort muss vom Restic-Schlüssel abweichen. `watch` fragt zusätzlich die beiden aufgezeichneten Snapshot-IDs ab. Optional einen Eintrag `heartbeat` mit eigener HTTPS-URL, `ca` und `token_file` nach dem Muster von `alarm` ergänzen. Der Wächter sendet nur nach erfolgreicher Prüfung ein JSON-Objekt mit `event=verified`, Datenbankname und Verifikationszeit. Eine unabhängige Überwachung an diesem Endpunkt so konfigurieren, dass nach zwei fehlenden Meldungen und ausreichender Toleranz der Bereitschaftsdienst alarmiert wird. Die externe Alarmkette vor Freigabe mit einem kontrolliert unterbrochenen Signal testen.

Der Job liest beide neuen Snapshots vollständig zurück und vergleicht jeden mit dem SHA-256 des Dumps. Ein Fehler bei einer Kopie blockiert die Erfolgsquittung. Die zweite Kopie wird auch dann versucht, wenn das erste Repository ausfällt. Erst danach ersetzt ein erfolgreicher Lauf `verified.json` atomar. Den Nachweis samt Snapshot-IDs zusätzlich außerhalb des Backup-Rechners archivieren. Bei Verlust der Quittung können autorisierte Betreiber die älteren Snapshots direkt mit Restic auflisten und wiederherstellen.

Für den produktiven Zeitplan nach erfolgreicher Abnahme als Administrator die mitgelieferten Units installieren.

```sh
install -m 0644 celestia-data-*@.service celestia-data-*@.timer /etc/systemd/system/
systemctl daemon-reload
systemctl enable --now celestia-data-backup@auth.timer celestia-data-watch@auth.timer
journalctl -p crit -u 'celestia-data-*@auth.service'
```

- Der [Backup-Timer](celestia-data-backup@.timer) läuft täglich um 02:30 UTC mit bis zu fünf Minuten Streuung. Der [Wächter](celestia-data-watch@.timer) kontrolliert alle 15 Minuten, ob eine bestätigte Sicherung fehlt oder zu alt ist. Im Beispiel beträgt die Grenze 26 Stunden ab Start des Dumps.
- Fehler führen zu einem Fehlerstatus, einem kritischen Journal-Eintrag und einer HTTPS-Meldung an die konfigurierte Alarmierung. Die Meldung enthält `severity=critical`, Ereignis und Datenbankname. Den Empfänger so konfigurieren, dass die Bereitschaft sofort alarmiert und bis zur Bestätigung eskaliert wird. Die [systemd-Fehleraktion](celestia-data-alert@.service) deckt auch einen abgebrochenen Sicherungslauf ab. Mögliche doppelte Meldungen beim Empfänger je Profil zusammenführen.
- Erkannte Fehler bei `backup` und `mirror` hinterlassen getrennte Fehlermarker. Eine ältere Erfolgsquittung kann den nächsten Wächterlauf dadurch nicht fälschlich bestätigen. Der nächste erfolgreiche Lauf desselben Befehls entfernt seinen Marker. Nach einem Sicherungsfehler bleibt die letzte verifizierte Kopie zur Wiederherstellung verfügbar, während die Übernahme nach Staging gesperrt bleibt.
- Wenn der Alarmkanal ausfällt, bleibt ein kritischer lokaler Eintrag. Den Host, den Wächter und das Ausbleiben erfolgreicher Jobs zusätzlich von einem anderen Standort aus überwachen. Ein ausgefallener Rechner kann sich selbst nicht melden.
- Das Werkzeug löscht keine alten Sicherungen. Aufbewahrung, Kapazitätsalarm, `restic check` und Bereinigung mit einer getrennten administrativen Identität einrichten. Für eine Wiederherstellung zu einem bestimmten Zeitpunkt zusätzlich WAL beziehungsweise Binlogs sichern. Logische Dumps allein decken diesen Fall nicht ab.

## Wiederherstellung üben

Als Dienstkonto ein geschütztes Verzeichnis auf verschlüsseltem Speicher anlegen und eine Kopie auswählen. `recover` akzeptiert auch die letzte bestätigte Sicherung, wenn ihre Altersgrenze überschritten ist. Es überschreibt keine vorhandene Datei. Vor dem Import Version und Aktualität prüfen.

```sh
python3 -IB protect.py "$profile" recover --copy offsite --output /srv/recovery/auth.sql
```

Den Dump ausschließlich in einer leeren, isolierten Testdatenbank mit gesperrtem Netzausgang, abgeschalteten Events und vorbereiteten Rollen prüfen. PostgreSQL verwendet das Custom-Format für `pg_restore`, MariaDB einen SQL-Dump für den passenden MariaDB-Client. Mit Tabellen- und Zeilenzahlen sowie einem Anwendungstest vergleichen. Das regelmäßige Rücklesen eines Backups ersetzt diese Übung nicht. Im Labortest unten werden beide Datenbanktypen tatsächlich wiederhergestellt.

## Produktionsdaten einmalig nach Staging übernehmen

1. Eine **neue** Datenbank mit Präfix `staging_` vorbereiten, das passende Anwendungsschema migrieren und den ausgehenden Versand von E-Mails, Webhooks und Jobs deaktivieren. Die kontrollierten Tabellen bleiben leer. Für die nächste Aktualisierung wieder eine frische Datenbank nutzen. Die bisherige Staging-Instanz kann bis zur Abnahme weiterlaufen.
2. Auf dieser Datenbank die idempotente Migration für [MariaDB](staging.mariadb.sql) oder [PostgreSQL](staging.postgresql.sql) anwenden. Sie erzeugt eine einmalige Ziel-ID. Den Wert in `staging.target_id` übernehmen. Der Importzugang erhält `SELECT` und `INSERT` auf die ausgewählten Tabellen sowie `SELECT` und `UPDATE` auf die Markertabelle. Eigene Zugangsdaten ohne Produktionsrechte verwenden.
3. Die versionierte Projektion als Freigabeliste in Fremdschlüsselreihenfolge prüfen. Tabellen und Spalten werden explizit genannt. Neu hinzugekommene Felder bleiben ausgeschlossen. Das Auth-Beispiel übernimmt standardmäßig nur die Sperrliste für Skriptfunktionen. Die Variante mit Nutzerdaten enthält ausgewählte Felder von `Authenticatable`, `Accounts` und `Profiles`. Sie kann personenbezogene Daten enthalten. Anmeldedaten, Tokens, private Schlüssel, VPN-Profile, Anhänge und Rollen sind im Beispiel ausgeschlossen. Eigene Tabellen manuell klassifizieren. Eine Namensprüfung kann den tatsächlichen Inhalt nicht beurteilen.
4. Vor jeder Freigabe den Datenschutz, die Zielgruppe und die Löschfrist prüfen. Im Standardfall `allow_users=false` lassen. Für Nutzerfelder sind **beide** Freigaben nötig, `allow_users=true` im privaten Profil und der Aufruf mit `--include-users`. Vorher die geplante Auswahl mit `plan` und denselben Flags prüfen.

```sh
python3 -IB protect.py "$profile" plan
python3 -IB protect.py "$profile" sync --target-id "$STAGING_ID"
```

Alternativ für ein eigenes, neu vorbereitetes und dafür freigegebenes Ziel mit Nutzerfeldern ausführen.

```sh
python3 -IB protect.py "$profile" plan --include-users
python3 -IB protect.py "$profile" sync --target-id "$STAGING_ID" --include-users
```

Der Lauf setzt eine frische Backup-Quittung voraus und liest die ausgewählten Daten in einer eigenen schreibgeschützten Transaktion. Er sperrt den Staging-Marker, prüft auch die ausgeschlossenen Nutzertabellen auf Leerstand und kopiert die Freigabeliste ohne SQL-Dump. Erst nach dem Zeilenvergleich bestätigt er die Zieltransaktion samt verbrauchter ID. Fehler vor dem Commit rollen die Einfügungen zurück. Bei unterbrochener Bestätigung den Zielmarker prüfen. Für PostgreSQL werden unqualifizierte Tabellen im Schema `public` erwartet. Vor dem Wechsel Fremdschlüssel, eventuell benötigte Sequenzstände, anwendungsspezifische Seeds und die Erreichbarkeit mit ausschließlich Staging-Zugängen prüfen.

## Wiederkehrende vollständige Datensnapshots für Staging

Für eine dauerhaft lesbare Staging-Kopie ein eigenes, anfangs leeres Ziel mit denselben Anwendungsmigrationen und derselben Basismigration wie für `sync` vorbereiten. Dort zusätzlich [mirror.postgresql.sql](mirror.postgresql.sql) oder [mirror.mariadb.sql](mirror.mariadb.sql) ausführen. Die Migration liefert `target_id` und `mirror_id`. Eine schon von `sync` befüllte Datenbank bleibt gesperrt. Dem Schreibkonto zusätzlich `DELETE` auf die replizierten Zieltabellen sowie Lese- und Aktualisierungsrechte auf beide Marker gewähren. Die Staging-Anwendung erhält ausschließlich Leserechte. E-Mail-Versand, Webhooks, Ereignisse und andere ausgehende Jobs auf diesem Ziel sperren.

1. Zunächst mit einem aktivierten Sicherungsprofil ohne `staging` den Befehl `python3 -IB protect.py "$profile" manifest` ausführen. Er liest nur die Metadaten. Das Quellkonto braucht Sicht auf alle Tabellen. In MariaDB die Sichtbarkeit einschließlich Triggern auch am Ziel separat überprüfen.
2. Im ausgegebenen Manifest sind alle Tabellen zunächst `omit`. Für die Übernahme als `staging.projection` jede Tabelle klassifizieren. Alle zu kopierenden Spalten von `excluded_columns` nach `columns` verschieben. `reference` gilt für Referenzdaten und `user` für personenbezogene Daten. Tabellen in Fremdschlüsselreihenfolge sortieren. Mindestens eine Referenztabelle freigeben. PostgreSQL-Tabellen außerhalb von `public` heißen `schema.tabelle`. Geheimnisse und generierte Spalten ausgeschlossen lassen. Bei einer erforderlichen ausgeschlossenen Spalte muss die Zielmigration einen sicheren Standardwert setzen. Tabellen mit `omit` bleiben im Ziel leer. Benutzerfelder nur nach Freigabe mit `allow_users=true` und zusätzlichem `--include-users` kopieren. Das Manifest enthält keine Nutzerdaten.
3. In `staging` die Ziel-ID als `target_id` setzen und den folgenden Abschnitt ergänzen. `id` durch die erhaltene Mirror-ID ersetzen. `isolated` bestätigt die zuvor geprüfte Netztrennung. Das Werkzeug selbst setzt keine Firewall.

```json
{
  "replication": {
    "version": 1,
    "id": "<mirror_id>",
    "enabled": true,
    "isolated": true,
    "max_age_seconds": 5400
  }
}
```

4. Nach einer erfolgreichen Sicherung einmal manuell starten. Für den gewählten Modus dieselben Freigaben bei jedem Folgelauf verwenden.

```sh
python3 -IB protect.py "$profile" plan
python3 -IB protect.py "$profile" mirror --target-id "$STAGING_ID" --mirror-id "$MIRROR_ID"
python3 -IB protect.py "$profile" watch
```

5. Für den [Zeitplan](celestia-data-mirror@.timer) die oben genannten Units installieren und als Administrator `/etc/celestia-data/auth.mirror` mit Modus 0600 anlegen. Je Zeile die Werte `TARGET_ID=…`, `MIRROR_ID=…` und `USER_RELEASE=` eintragen. Nur im ausdrücklich freigegebenen Nutzermodus lautet der letzte Wert `USER_RELEASE=--include-users`. Anschließend `systemctl enable --now celestia-data-mirror@auth.timer` ausführen. Der [Dienst](celestia-data-mirror@.service) holt zur Minute 10 und 40 den aktuellen Gesamtstand nach. Die Sperre verhindert eine gleichzeitige Sicherung im selben Arbeitsverzeichnis. Der Wächter überwacht zusätzlich das Alter des letzten Imports.

Jeder Lauf prüft die beiden Sicherungen, die Ziel-IDs und das vollständige Tabellen- und Spalteninventar. Die freigegebenen Tabellen werden innerhalb einer Zieltransaktion in umgekehrter Reihenfolge geleert und vollständig aus einem konsistenten Snapshot neu befüllt. Dadurch werden auch Löschungen und zwischenzeitlich ausgefallene Durchläufe nachgeholt. Die Zieltransaktion umfasst Zeilenzählung und Generationswechsel. Bei einem Fehler vor dem Commit bleibt die letzte Generation erhalten. Ein Wechsel des Nutzerumfangs, der Projektion oder der gebundenen Quelle erfordert ein frisches Ziel. Bei einer unklaren Commit-Antwort die Tabelle `celestia_staging_mirror` kontrollieren.

**Grenzen.** Das Verfahren kopiert die freigegebenen Daten aller erfassten Basistabellen. Anwendungsschema, Berechtigungen, Sequenzstände, Routinen und Views verwaltet die jeweilige Migration. Keine WAL- oder Binlog-Wiedergabe. Tabellenänderungen während eines Laufs sperren. PostgreSQL-Partitionen, RLS, materialisierte Sichten und Fremdtabellen, andere MariaDB-Engines als InnoDB sowie sichtbare benutzerdefinierte Trigger im Ziel führen zum Abbruch. Bei großen Datenmengen Platz für den vollständigen Transaktionsumfang und die Wiederholungszeit messen. Die vollständigen, verschlüsselten Wiederherstellungsdumps getrennt von Staging halten. Bei Entzug der Nutzerdatenfreigabe sofort den Zugriff auf das bisherige Ziel sperren und dieses nach Löschkonzept entfernen. Eine geänderte Richtlinie löscht bestehende Kopien nicht selbständig.

## Isolierte Tests

```sh
python3 -B -m unittest -v test_policy
python3 -B test_local.py
```

[Die Richtlinientests](test_policy.py) prüfen Freigaben, sensible Felder, private Dateien, deaktivierte Profile, fehlerhafte Tresorpfade, identische Repository-IDs, ausbleibende Erfolgsmeldungen und beschädigte Kopien. [Der Integrationstest](test_local.py) benötigt zusätzlich `python3-bcrypt`, OpenSSL, beide Datenbankserver samt Tools im Suchpfad, einen aktuellen `restic-rest-server` sowie ein beschreibbares `/dev/shm` auf einem anderen Dateisystem als das temporäre Verzeichnis. Als normaler Benutzer ausführen. Die Datenbanken laufen nur auf privaten temporären Unix-Sockets. Der externe Tresor und der Alarmempfänger sind auf Loopback simuliert. Die absichtlich ausgelöste kritische Meldung gehört zum Test des Wächters. Der Test wiederholt die Migrationen und prüft für beide Engines die Wiederherstellung, die einmalige Übernahme, wiederkehrende Aktualisierungen mit und ohne Nutzerfelder, Löschungen, Schemaabweichungen und Rollback.
