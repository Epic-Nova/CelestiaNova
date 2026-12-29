# Staging mit mirai und nativen Datenbanken

[Übersicht](README.md) · [Testnachweise](../Done.md) · [Offene Arbeiten](07-Aktueller-Stand.md) · [Vier Stufen in ContentForge](../../Extensions/Core/ContentForge/Content/Schemas/InjectionContext.schema.json)

**`mirai.epicnova.net` ist der DNS-Primary.** Die meisten Anwendungen können für Staging auf einem Host laufen. Ein weiterer DNS-Server an einem zweiten Standort liest nur den veröffentlichten Stand. PostgreSQL und MariaDB laufen als native Dienste im privaten Netz auf Debian 12. Der Host für die Celestia-Laufzeit braucht eine passende Linux-ABI. Das frühere x86_64-Laborpaket wurde auf Debian 13 gebaut und benötigt mindestens glibc 2.38. Für den PostgreSQL-Pfad Celestia und das [DNS-Plugin-Image](../../Extensions/Orchestrators/Networking/CoreDNSOrchestrator/Content/Plugins/README.md) aus dem aktuellen Quellstand bauen. Auf den Datenbankservern genügen die nativen Clients für den SQL-Import.

```mermaid
---
config:
  theme: base
  themeVariables:
    darkMode: true
    background: '#081320'
    primaryColor: '#142539'
    primaryTextColor: '#F1F7FF'
    primaryBorderColor: '#75B1FA'
    lineColor: '#66E0C1'
    edgeLabelBackground: '#102D46'
    clusterBkg: '#0F2E2D'
    clusterBorder: '#43BDA1'
  themeCSS: '& { background-color: #081320; }'
---
flowchart LR
    internet["Öffentliche Clients"]
    operator["Operator · eigener Schlüssel"]
    subgraph staging["First Party · Standort A"]
        primary["mirai.epicnova.net · DNS-Primary"]
        api["Auth-API · Identitäten und Rechte"]
        mail["mlsrv1 · Maildienste"]
        panel["Privater Proxy · Panel und JMAP"]
        key["KeyForge · CA und Zugangspakete"]
    end
    subgraph site["First Party · Standort B"]
        rep["DNS-Replica · nur lesend"]
        second["Optional mlsrv2 · eigener Tunnel"]
    end
    subgraph core["First Party · privater Kern"]
        pg["PostgreSQL · Mail- und DNS-Datenbank"]
        sql["MariaDB-Writer · API, Auth, Restrictions"]
        coord["Redis für Mailkoordination"]
        cache["Redis für DNS · Antwortcache"]
    end
    internet -->|"53 UDP und TCP"| primary
    internet -->|"53 UDP und TCP"| rep
    internet -->|"Mailports"| mail
    internet -.->|"Nach Freigabe · Mailports"| second
    operator -.->|"Eigener Tunnel · Panel und JMAP"| second
    operator -->|"WireGuard und HTTPS"| panel
    panel -->|"Loopback"| mail
    key -.->|"Panel-TLS"| panel
    key -.->|"separates Mail-TLS"| mail
    primary -->|"wg-db-dns · SQL mit TLS"| pg
    rep -->|"wg-db-dns · nur Lesen"| pg
    primary -.->|"wg-keyforge · HTTPS"| key
    mail -.->|"wg-keyforge · HTTPS"| key
    api -->|"SQL mit TLS"| sql
    primary -->|"Antworten mit TTL"| cache
    rep -->|"TLS · Cache"| cache
    mail -->|"wg-db-mail · SQL mit TLS"| pg
    mail --> coord
    second -->|"wg-db-mail · SQL mit TLS"| pg
    second --> coord
    style staging fill:#0F2E2D,stroke:#43BDA1,color:#73E6C7
    style core fill:#16345A,stroke:#75B1FA,color:#96C6FF
    style site fill:#0F2E2D,stroke:#43BDA1,color:#73E6C7
```

Der **Standorttunnel** verbindet im Zielbild Servernetze. Er benötigt eigene Routen und Firewallregeln. Der **Administratortunnel** gibt einem Gerät genau die private Paneladresse frei. Das Panel-VPN stellt keine automatische Route zu den Datenbanken her. IP-Forwarding für Docker und die Privatrouten des Hosts separat testen. Für `wg-db-mail`, `wg-db-dns` und `wg-keyforge` jeweils eine getrennte Verbindung pro Host einrichten. Dienste auf demselben Host teilen sich je Netzwerk-Namensraum den Weg zu KeyForge, behalten aber getrennte Berechtigungen. Der zweite Standort und die Replikation der inneren Datenbanken sind noch bereitzustellen.

## Partner und Kundenwebsites in Staging

Die [drei Netzbereiche](14-Netzbereiche-und-Webhosting.md) können denselben physischen Staging-Host nutzen. Im Zielbild erhält das Studio eine eigene API-Freigabe. Der Gateway erreicht beide Kundenwebsites über getrennte Regeln. Nur Pfotenpfad erhält Zugriff auf die eigene Kunden-Datenbank. Der [Ablauf ab der DNS-Abfrage](Diagramme/08-websites.svg) zeigt die beiden Beispielnamen und die Prüfung am Gateway.

```mermaid
---
config:
  theme: base
  themeVariables:
    darkMode: true
    background: '#081320'
    primaryColor: '#142539'
    primaryTextColor: '#F1F7FF'
    primaryBorderColor: '#75B1FA'
    lineColor: '#66E0C1'
    edgeLabelBackground: '#102D46'
    clusterBkg: '#0F2E2D'
    clusterBorder: '#43BDA1'
  themeCSS: '& { background-color: #081320; }'
---
flowchart LR
    visitor["Webbrowser"]
    subgraph partners["Second Party"]
        studio["Community oder Studio"]
    end
    subgraph services["First Party · Zugang"]
        partnerApi["Partner-API"]
        ingress["HTTPS-Gateway"]
    end
    subgraph third["Third Party · separate Netze"]
        dog["A · Pfotenpfad"]
        art["B · Atelier Linde"]
    end
    subgraph customers["First Party · Kunden-DB"]
        tenantdb["tp_pfotenpfad"]
    end
    studio -->|"API-Rechte"| partnerApi
    visitor -->|"HTTPS"| ingress
    ingress -->|"Domain A"| dog
    ingress -->|"Domain B"| art
    dog -->|"SQL mit TLS"| tenantdb
    style partners fill:#16345A,stroke:#75B1FA,color:#96C6FF
    style third fill:#442E1B,stroke:#FFB565,color:#FFC481
    style services fill:#0F2E2D,stroke:#43BDA1,color:#73E6C7
    style customers fill:#0F2E2D,stroke:#43BDA1,color:#73E6C7
```

## 1. Was die Konfigurationstiefe steuert

Beide Extensions erzeugen einen JSON-Kontext gemäß dem [ContentForge-Schema](../../Extensions/Core/ContentForge/Content/Schemas/InjectionContext.schema.json). `public` enthält die ausgewählten Parameter ohne Geheimnisse, `derived` die abgeleiteten Werte und `secretRefs` die KeyForge-Verweise. Das Ergebnis ist eine Vorschau. Die eigentliche Änderung erfolgt über die jeweiligen Befehle für Seed, Prepare, Join oder Publish.

| Stufe | CoreDNS | Stalwart |
| --- | --- | --- |
| `auto` | Profil `mirai` erhält Schreibrechte, jedes weitere Profil eine Replica-Konfiguration. Der Standard-Listener liegt auf Loopback. | Nächste freie Nummer aus dem Inventar. Automatische Ableitung von Hostname, Schlüsselreferenz, privatem /30-Netz, UDP-Port und gemeinsamen Endpunkten. |
| `minimal` | Zusätzlich nach der Listener-IP fragen. | Zusätzlich nach Mail-IP und öffentlichem Geräteschlüssel fragen. |
| `normal` | Zusätzlich Namespace, Redis-Host, PostgreSQL-Zertifikatsname und publizierte IPv4-Adresse. | Zusätzlich Cluster, Mail-TLS, PostgreSQL-Writer und Redis-Koordinator. |
| `advanced` | Zusätzlich Ports für Redis, DNS und Telemetrie, RRL und optional DNS über TLS. | Zusätzlich WireGuard-Adressen und UDP-Port. |

Im Terminal fragt der Assistent nach den gewählten Feldern. Ohne Terminal verwenden alle Stufen Umgebungswerte oder Vorgaben. Die Funktionen und Sicherheitsprüfungen bleiben gleich. Ein leerer Geräteschlüssel wird als `needsPeerKey` ausgewiesen. Für `prepare` ist ein gültiger öffentlicher Peer-Schlüssel erforderlich.

```bash
set -eo pipefail
umask 077
export CELESTIA_RUNTIME_ROOT=/var/lib/celestianova/runtime
export KEYFORGE_SEED_ROOT=/var/lib/celestianova/seeds
export KEYFORGE_PKI_ROOT=/var/lib/celestianova/pki
install -d -m 0700 "$CELESTIA_RUNTIME_ROOT" "$KEYFORGE_SEED_ROOT" "$KEYFORGE_PKI_ROOT"
setup_context() {
  ./bin/CelestiaNova --celest setup "$@" | sed -n '/^{/p'
}
setup_context coredns mirai auto > mirai.json
setup_context stalwart first minimal > first.json
```

Mit installiertem Wrapper funktionieren auch `celest setup coredns mirai auto` und `celest setup stalwart first minimal`. Für automatisierte Aufrufer stehen `--coredns-setup mirai` und `--stalwart-setup first` mit `--configuration-depth` bereit. Das Staging-Profil wählt `native`. Der Aufruf eines älteren Befehls ohne Setup-Kontext behält sein bisheriges Verhalten.

**Weitere Standorte.** Die freigegebene JSON-Ausgabe der Erstinstallation als eigene Datei mit Modus 0600 auf dem nächsten Host bereitstellen. `CELESTIA_SETUP_SOURCE` liest ausschließlich passende, freigegebene gemeinsame Felder. Explizite Umgebungswerte haben Vorrang. Live-Zugangsdaten werden nicht geladen. Die authentisierte Abfrage eines laufenden Deployments fehlt noch.

```bash
CELESTIA_SETUP_SOURCE="$PWD/mirai.json" setup_context coredns ost auto > ost.json
```

Für eine Mail-Erweiterung zuerst `first` mit `--stalwart-prepare first` reservieren. Alle Hosts müssen dasselbe private `STALWART_INVENTORY` mit funktionierender Dateisperre verwenden. Erst danach `CELESTIA_SETUP_SOURCE="$PWD/first.json" setup_context stalwart second auto > second.json` aufrufen. Der erste Name ist `mlsrv1.epicnova.net`, der nächste `mlsrv2.epicnova.net`. Bei mehreren nativen Clustern `STALWART_CLUSTER` explizit wählen. Auf demselben Host brauchen beide Mailprozesse eigene Bind-Adressen. Namen im Anschluss mit `--stalwart-plan` und dem endgültigen Beleg vergleichen.

## 2. Zugänge auf dem geschützten Verwaltungsrechner erzeugen

Die [interne CA](../KEYFORGE.md#server-certificates-on-linux) vorher initialisieren. Für externe Mailzertifikate den öffentlichen Aussteller oder Import einrichten. Für DNS und PostgreSQL die internen Zertifikate mit den tatsächlichen privaten Hostnamen ausstellen. Die generierten Hostnamen sind Vorschläge. Sie müssen über das Standortnetz erreichbar sein.

```bash
seed_service() {
  ./bin/CelestiaNova --run-once --load-extension keyforge --keyforge-seed "$PWD/$1"
}
jq '.derived.seed' mirai.json > dns-seed.json
jq '.derived.databaseSeed' mirai.json > dnsdb-seed.json
jq '.derived.seed' first.json > mail-seed.json
jq '.derived.tunnelSeed' first.json > vpn-seed.json
printf '%s\n' '{"service":"api","cluster":"staging","host":"db.staging.epicnova.net","client":"10.77.0.4"}' > api-seed.json
seed_service dns-seed.json
seed_service dnsdb-seed.json
seed_service mail-seed.json
seed_service vpn-seed.json
seed_service api-seed.json
```

Die Befehle oben erzeugen die Datenbankzugänge und den Panel-Schlüssel. Zusätzlich die [Seeds für dbvpn und kfvpn](../../Extensions/Orchestrators/Networking/CoreDNSOrchestrator/Content/POSTGRES.md#1-auf-dem-geschützten-keyforge-rechner-vorbereiten) sowie bei Bedarf [authkey](../KEYFORGE.md#gemeinsamer-laravel-schlüssel-je-auth-umgebung) vorbereiten. `10.77.0.4` ist ein Beispiel. Die tatsächlich nach Routing oder NAT am Server sichtbare private API-Adresse verwenden. Der [C++-Generator](../../Extensions/Core/KeyForge/Source/ServiceSeed.cpp) schreibt je Auftrag ein Verzeichnis unter `KEYFORGE_SEED_ROOT`. Nur vollständige Pakete mit `ready` verteilen. Bei identischem Auftrag bleiben Passwörter stabil. Bei abweichendem Ziel oder fehlenden Bestandsdateien die Ursache prüfen. Die Anzeige `applied:false` bedeutet, dass der Zielserver noch keine Änderung erhalten hat.

| Verzeichnis | Übergabe |
| --- | --- |
| `mail-staging` | `postgresql.sql` an den PostgreSQL-Writer. `mail.acl` an einen eigenen Redis-Koordinator. Nur `keyforge_stalwart-registry-staging` an die Mailknoten. Den Zugang `keyforge_stalwart-coordinator-url-staging` zusätzlich an den initialisierenden Host. |
| `wireguard-mlsrv1` | `keyforge_wireguard-mlsrv1` an den ersten Knoten, `wireguard.pub` an den berechtigten Peer. Für `mlsrv2` den zweiten `tunnelSeed` separat verarbeiten. |
| `dns-staging` | `dns.acl` auf den DNS-Redis. `keyforge_dns-cache` auf jeden Nameserver. Keine Redis-Snapshot-Logins verteilen. |
| `dnsdb-staging` | `postgresql.sql` am gemeinsamen Writer ausführen. Reader an alle DNS-Knoten, Writer zusätzlich nur an mirai. |
| `dbvpn-staging` und `kfvpn-staging` | Pro Host und Dienst ein eigenes Profil aus dem [VPN-Setup](../../Extensions/Orchestrators/Networking/CoreDNSOrchestrator/Content/POSTGRES.md). |
| `authkey-staging` | [Denselben APP_KEY](../KEYFORGE.md#gemeinsamer-laravel-schlüssel-je-auth-umgebung) an die Auth-Replikate dieser Umgebung geben. |
| `api-staging` | `mariadb.sql` einmal auf dem MariaDB-Writer. `api-bindings.json` ordnet die drei API-Verbindungen ihren separaten KeyForge-Referenzen zu. Die Runtime erhält nur die zugehörigen Zugangsdaten und das öffentliche CA-Zertifikat. |
| `authddl-staging` | [Temporäre Konten](../KEYFORGE.md#temporary-auth-migration-logins) ausschließlich für die beiden Laravel-Migrationsgruppen. Nach dem Job wieder entfernen. |
| `control-staging` | [MeshCore, Gateway-Wahl und Workloads](../DATENBANKSTART.md) mit jeweils eigenem Login initialisieren. |
| Optional `routing-staging` | `{"service":"routing","cluster":"staging","host":"pg.staging.epicnova.net"}` erzeugt eine getrennte PostgreSQL-Rolle mit eigener Datenbank. Die [Routenmigration](../../Extensions/Services/Infrastructure/NovaGatewayService/Content/Routing/README.md) speichert geprüfte Revisionen für den lokalen Export. |

Dateien über geschützte Kanäle an die jeweiligen Empfänger liefern. Individuelle KeyForge-Dateien über systemd-Credentials oder im privaten `CREDENTIALS_DIRECTORY` des Dienstkontos einsetzen. Die SQL-Dateien enthalten Passwörter. Keine Weitergabe über Logs, Browser oder Versionskontrolle. Vorab Protokollierung, Rechte und Backup prüfen. Bei Teilfehlern den Zustand auf dem Writer prüfen, bevor weitere Anweisungen ausgeführt werden.

## 3. Native Writer und Redis

Zuerst die [drei Diensttunnel](../../Extensions/Orchestrators/Networking/CoreDNSOrchestrator/Content/POSTGRES.md) vorbereiten. Für Mail und DNS je eine SQL-Datei aus `mail-staging` und `dnsdb-staging` bereithalten. Auf bestehenden Mailinstallationen das bereits verwendete Konto erhalten.

Auf den Debian-12-Datenbankhosts PostgreSQL 15 beziehungsweise MariaDB 10.11 nativ installieren. PostgreSQL an `10.76.10.1` für Mail und `10.76.20.1` für DNS binden. Die erzeugten Regeln in `pg_hba.conf` verlangen `hostssl` mit `scram-sha-256` je freigegebener Quelladresse, Datenbank und Rolle. In MariaDB TLS aktivieren und Runtime-Zugriffe auf die konfigurierte Quell-IP begrenzen. Die API-Rollen haben nur SELECT, INSERT, UPDATE und DELETE im eigenen Schema. Migrationen benötigen eine separate, zeitlich begrenzte Berechtigung.

Auf dem jeweiligen Writer mit lokalen Administratorrechten den zugehörigen Auftrag einlesen. Für PostgreSQL den ersten Befehl je Datenbank mit der jeweiligen `postgresql.sql` ausführen. Den zweiten Befehl nur einmal auf dem leeren MariaDB-Writer ausführen.

```bash
sudo -u postgres psql -X -w -v ON_ERROR_STOP=1 -d postgres < postgresql.sql
sudo mariadb --no-defaults --protocol=socket --skip-print-query-on-error < mariadb.sql
```

Seit der Kennzeichnung `-- KeyForge PostgreSQL v2` kann derselbe PostgreSQL-Auftrag erneut ausgeführt werden. Die [Migrationen und der DNS-Seed](../../Extensions/Core/KeyForge/Content/PostgreSQL) sind vollständig im Auftrag enthalten. Der Rollenkommentar bindet den Zugang an die Kennung aus `postgresql.id`. Diese mit dem ursprünglichen Bundle sichern. Ein fremdes Bundle oder ein unerwarteter Eigentümer führt zum Abbruch. Alte SQL-Dateien ohne v2-Kennzeichnung bleiben Einmalaufträge für leere Ziele. Vorhandene Rollen, Maildaten und veröffentlichte Zonen bei einem Umstieg separat sichern.

Stalwart nutzt `nova_mail_staging` als gemeinsame Datenbank mit einer Anwendungsrolle je Mailgruppe. Die Mailadministration hat eigene Stalwart-Konten. Die API nutzt die drei getrennten Schemas `novastagingapi`, `novastagingauth` und `novastagingrestrictions`. Der Betrieb als HA-Cluster setzt Replikation, Quorum, Writer-Erkennung, Sicherungen und geprüfte Wiederherstellung voraus. [Datenbankplanung](08-Datenbanken-und-HA.md)

Beide Redis-Dienste getrennt mit TLS auf privaten Adressen bereitstellen, jeweils mit eigener ACL. Für das erste Setup dedizierte Instanzen verwenden. Redis für Mail braucht eine Zertifikatskette, der die Stalwart-Laufzeit vertraut. `rediss` über Port 6380 verwenden. Den DNS-Cache mit eigener ACL und begrenzten TTLs betreiben. Schutz vor Ausfall des gesamten Standorts separat planen.

## 4. Übergabe an die Orchestratoren

Nur für eine **neue** Installation in einer isolierten Umgebung verwenden. Die Ausschnitte setzen die zuvor eingetragenen Werte und die getrennten Zugangspakete voraus. `jq` extrahiert ausschließlich die fachlichen Felder. Für die Zonen auf einem bestehenden Primary immer zuerst den aktuellen Gesamtstand laden.

```bash
jq -e '.derived.initialSpecification' mirai.json > initial.json
jq -e '.derived.membership' mirai.json > primary.json
jq -e '.derived.membership' ost.json > replica.json
./bin/CelestiaNova --run-once --load-extension corednsorchestrator \
  --coredns-validate "$PWD/initial.json"
```

Für das erste Mailprofil benötigt `--stalwart-plan` einen vollständigen Entwurf mit dem öffentlichen Schlüssel des Operators. Bei leerem Feld erneut `minimal` ausführen. `CELESTIA_RUNTIME_ROOT`, `KEYFORGE_PKI_ROOT` und `CREDENTIALS_DIRECTORY` bleiben lokale Einstellungen.

```bash
jq -e '.contentId == "stalwartorchestrator" and .releaseId == "first" and
       .derived.needsPeerKey == false and .derived.STALWART_REGISTRY == "native"' first.json >/dev/null
export STALWART_REGISTRY=native
for key in STALWART_CLUSTER STALWART_MAIL_ADDRESS STALWART_MAIL_TLS STALWART_DATABASE_HOST STALWART_REDIS_HOST \
           WIREGUARD_ADDRESS WIREGUARD_PEER_ADDRESS WIREGUARD_LISTEN_PORT WIREGUARD_PEER_PUBLIC_KEY
do
  value=$(jq -er --arg key "$key" '.public[$key]' first.json)
  export "$key=$value"
done
keyref=$(jq -er '.secretRefs.WIREGUARD_PRIVATE_KEY' first.json)
export WIREGUARD_PRIVATE_KEY="$keyref"
./bin/CelestiaNova --run-once --load-extension stalwartorchestrator --stalwart-plan first
```

Für ein weiteres Profil eine eigene Shell mit dessen Werten benutzen. Adressen und Ports des ersten Knotens dürfen im zweiten Durchlauf nicht über geerbte Variablen überschrieben werden.

## 5. Dienste anbinden

- **DNS** · `.derived.initialSpecification` ist nur für eine leere Installation auf mirai bestimmt. Vor externer Freigabe Loopback, NS, A und ggf. AAAA prüfen. Aus `.derived.membership` eine geschützte Datei erzeugen. [Primary einrichten und über PostgreSQL veröffentlichen](../../Extensions/Orchestrators/Networking/CoreDNSOrchestrator/Content/POSTGRES.md). Replikate mit leerem Laufzeitverzeichnis und `--coredns-join` aufnehmen. Den Abgleich über das Standort-VPN prüfen. Erst danach die vorgeschlagenen `recordsForPrimary` in die vorhandene Zone einarbeiten und bei Bedarf Glue beim Registrar hinterlegen. Den Timer für den halbstündlichen Refresh je Host aktivieren. Für den sofortigen Abgleich `--coredns-sync refresh` ausführen.
- **Mail** · Aus `first.json` die freigegebenen Umgebungswerte prüfen. `STALWART_REGISTRY=native`, `STALWART_CLUSTER=staging`, `WIREGUARD_PRIVATE_KEY=keyforge://wireguard/mlsrv1`, eigene Peer- und Listenerwerte setzen. `STALWART_MAIL_TLS=public` verlangt eine gültige öffentliche Kette. Mit `--stalwart-registry-up first` einmal die leere Registry initialisieren. `--stalwart-up first` startet die drei Profildienste. Weitere Profile mit eigenem Schlüssel über `--stalwart-up second` an dieselbe Registry anbinden. Der zweite Host führt keinen erneuten Bootstrap aus.
- **Zugang** · Die einmalige Administratorantwort liegt geschützt unter `CELESTIA_RUNTIME_ROOT/stalwart-native/staging/admin.json`. Zugang ändern und MFA einrichten. Die [Domain- und Kontoverwaltung](../../Extensions/Orchestrators/Networking/StalwartOrchestrator/Content/README.md#domain-and-mailbox-management) verwendet eigene eingeschränkte Logins. Das private Stalwart-Panel und JMAP sind im aktuellen Profil nur über WireGuard erreichbar.
- **Freigabe** · [Netzwerkaufnahme](09-Installation-und-Netzwerk.md), [Abnahmeliste](../MAIL-DNS-STAGING.md) und [Dashboard-Aufgaben](04-Dashboard.md) getrennt behandeln. Weder der Assistent noch KeyForge ändern öffentliche DNS-Records oder eine vorhandene Live-Umgebung.
