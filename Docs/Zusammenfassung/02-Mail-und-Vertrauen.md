# Stalwart, WireGuard und KeyForge

[Gesamtüberblick](README.md) · [Stalwart-Betrieb](../../Extensions/Orchestrators/Networking/StalwartOrchestrator/Content/README.md) · [Cluster einrichten](../../Extensions/Orchestrators/Networking/StalwartOrchestrator/Content/MANAGED-REGISTRY.md) · [KeyForge](../KEYFORGE.md)

**Wo liegen die Mails?** Das Staging-Profil für `mlsrv1` und `mlsrv2` verwendet die native PostgreSQL-Datenbank `nova_mail_staging` auf Debian 12. Im Stalwart-Standardprofil liegen dort auch Nachrichten und Anhänge. Ein zweiter Mailprozess greift auf denselben Bestand zu. Eine zusätzliche Kopie entsteht durch Replikation oder Backups.

Im [nativen Aufbau](12-Setup-und-Staging.md) teilen sich Mail und CoreDNS den PostgreSQL-Cluster. Der Maildienst erreicht über `wg-db-mail` nur die Maildatenbank. CoreDNS erreicht über `wg-db-dns` die Datenbank `nova_dns_staging`. Beide Verbindungen verwenden TLS. Für KeyForge gibt es mit `wg-keyforge` einen eigenen Dienstzugang. Das Benutzer-VPN für Panel und JMAP ist davon getrennt.

Im [Netzlabor](../../Tools/NetworkLab/README.md) haben zwei DNS-Peers und zwei Mail-Peers PostgreSQL über die [Diensttunnel](../../Extensions/Orchestrators/Networking/CoreDNSOrchestrator/Content/POSTGRES.md) erreicht. Die Mail-Peers nutzten `psql`. Die Abnahme mit zwei Stalwart-Knoten an getrennten Standorten steht aus.

[Mehrere Geräte am selben Mailportal](../KEYFORGE-DOWNLOADS.md#derselbe-dienst-für-zwei-persönliche-peers) erhalten jeweils einen eigenen Schlüssel und eine eigene Adresse. Für weitere Geräte unterstützt der Portalhost `WIREGUARD_ADDITIONAL_PEERS`. Entzug am aktiven Tunnel, dauerhafte Konfiguration und Download-Berechtigung müssen gemeinsam gepflegt werden.

Die folgenden Beispiele mit `managed` und `west` beschreiben das separate Docker-Labor. Dort heißt die Datenbank `celestia`.

[Installation und Netzwerkregistrierung](09-Installation-und-Netzwerk.md) · [Speicherorte und HA](08-Datenbanken-und-HA.md) · [Öffentliches JMAP als Option](11-JMAP-oeffentlich.md) · [Grafiken bearbeiten](Diagramme/Celestia-Netzwerk.drawio)

[Aliase und Anmeldesperren](../../Extensions/Orchestrators/Networking/StalwartOrchestrator/Content/README.md#aliases-and-account-login) ergänzen die Domain- und Postfachverwaltung. Die Grundfunktionen beschränken Aliase auf die eigene Domain. Eine Sperre gilt für neue Anmeldungen. Aktive Sitzungen separat widerrufen.

## 1. Erster Mailserver

Das Diagramm zeigt das aktuelle VPN-Profil für `mlsrv1.epicnova.net`. Durchgezogene Pfeile zeigen Zugriffe, gestrichelte Pfeile die Zertifikatsbereitstellung. Für das Beispiel ist öffentliches Mail-TLS über KeyForge ausgewählt. [Die Installation in elf Schritten](Diagramme/01-installation.svg) zeigt den nativen Staging-Weg mit denselben Mail- und VPN-Diensten.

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
flowchart TB
    EXT["Mailserver und Mailclients"] -->|"Öffentliches DNS · MX und A/AAAA"| IP["Öffentliche Mail-IP 1"]
    IP -->|"SMTP, IMAP, POP3, Sieve"| M["Stalwart 1 · Maildienste"]
    ADMIN["Admin-Gerät · eigener Schlüssel"] -->|"UDP 51820"| WG["WireGuard 1 · 10.72.30.1"]
    WG -->|"Privates DNS · HTTPS 443"| P["nginx · intern 8443"]
    P -->|"Loopback 8080"| UI["Stalwart 1 · /admin/ und JMAP"]
    O["StalwartOrchestrator"] -.->|"Panel immer intern · Mail optional öffentlich"| K["KeyForge"]
    K -.->|"Certbot · DNS-01"| CA["Öffentliche CA"]
    CA -.->|"Zertifikatskette"| PUB["Öffentliches Mailzertifikat"]
    IMP["Bestehendes Zertifikat importieren"] -.-> PUB
    PUB -.-> M
    K -.->|"Interne CA signiert"| INT["Internes Panelzertifikat"]
    INT -.-> P
    K -.->|"Vertrauensanker der internen CA"| ADMIN
    M --> DB[("PostgreSQL 17 · Mailbestand")]
    M --> R["Redis 7 · Koordination"]
```

### In welcher Reihenfolge wird eingerichtet?

1. **Profil reservieren.** Mit `STALWART_REGISTRY=managed` und `STALWART_CLUSTER=west` zuerst `--stalwart-plan first` ausführen. `--stalwart-prepare first` reserviert den Namen und schreibt die geschützte Konfiguration. Ein bereits eingerichtetes Einzelprofil wird nicht automatisch umgewandelt.
2. **Panel absichern.** Die interne CA in KeyForge vor dem ersten `prepare` einmalig initialisieren. Beim Vorbereiten fordert Celestia das interne Zertifikat für den reservierten Hostnamen an. Nur der private TLS-Proxy erhält dessen Schlüssel und Kette. Das Admin-Gerät vertraut dem öffentlichen CA-Zertifikat nach Prüfung des Fingerabdrucks.
3. **Mail-TLS wählen.** Für den gezeigten Weg vor `prepare` das öffentliche Ausstellerprogramm konfigurieren und `STALWART_MAIL_TLS=public` setzen oder ein gültiges Zertifikat in KeyForge importieren. Der Certbot-Helfer belegt die Domainkontrolle per DNS-01. Öffentliche HTTP-Ports sind dafür unnötig. In Stalwart die Dateiquellen `/run/mail-tls/chain.pem` und `/run/mail-tls/key.pem` zuweisen und die tatsächlich ausgelieferte Kette prüfen. Ohne Auswahl gilt `native` mit Stalwarts eigener Mail-TLS-Konfiguration.
4. **Tunnel einrichten.** Das Gerät erzeugt sein eigenes WireGuard-Schlüsselpaar. Der Server erhält den öffentlichen Geräteschlüssel. Der Client verwendet im Beispiel `10.72.30.2/30`, den öffentlichen Serverschlüssel, einen erreichbaren Endpunkt auf UDP 51820 und `AllowedIPs = 10.72.30.1/32`. Der äußere Endpunkt braucht eine eigene Adresse, die auch vor dem Tunnelaufbau erreichbar ist.
5. **Dienst starten.** `--stalwart-up first` richtet den gemeinsamen Speicher und den Koordinator ein. Im Mailprofil starten zunächst Tunnel und Firewall, dann Stalwart und anschließend der Proxy. Intern `mlsrv1.epicnova.net` auf `10.72.30.1` auflösen. Das native Panel unter `https://mlsrv1.epicnova.net/admin/` öffnen, das Initialpasswort ändern und MFA aktivieren.
6. **Erst nach Prüfung veröffentlichen.** DNS-Einträge auf dem Primary, PTR beim Anbieter, DKIM in Stalwart sowie SPF und DMARC vorbereiten. Der Bootstrap veröffentlicht keine MX-Einträge und generiert keine DKIM-Schlüssel. Die [Webverwaltung von Celestia](04-Dashboard.md) ist eine spätere Erweiterung.

## 2. Zweiter Mailserver

[Beitritt und Prüfungen vor dem zweiten MX](Diagramme/02-cluster.svg) · [Ablauf bis zur Freigabe](09-Installation-und-Netzwerk.md)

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
flowchart TB
    DNS["Öffentliches DNS · zwei geprüfte MX-Ziele"] -->|"IP 1 · Mailports"| S1["mlsrv1.epicnova.net · first"]
    DNS -->|"IP 2 · Mailports"| S2["mlsrv2.epicnova.net · second"]
    A["VPN-Gerät"] -->|"Tunnel 1 · UDP 51820"| W1["10.72.30.1 · Panel und JMAP 1"]
    A -->|"Tunnel 2 · UDP 51821"| W2["10.72.31.1 · Panel und JMAP 2"]
    W1 -->|"privat"| S1
    W2 -->|"privat"| S2
    K["KeyForge · gleiche interne CA"] -.->|"Panelzertifikat 1"| W1
    K -.->|"Panelzertifikat 2"| W2
    T["Öffentliche CA oder Import"] -.->|"Mailzertifikat 1"| S1
    T -.->|"Mailzertifikat 2"| S2
    S1 --> PG[("Gemeinsames PostgreSQL · celestia")]
    S2 --> PG
    S1 --> RED["Gemeinsamer Mail-Koordinator · Redis"]
    S2 --> RED
```

| Eigenschaft | Erstes Profil | Zweites Profil |
| --- | --- | --- |
| Profil und Hostname | `first` · `mlsrv1.epicnova.net` | `second` · `mlsrv2.epicnova.net` |
| VPN-Server und Client | `10.72.30.1` und `10.72.30.2` | `10.72.31.1` und `10.72.31.2` |
| Tunnelport im Beispiel | UDP 51820 | UDP 51821 |
| Zertifikate | Internes Panel und öffentliches Mail-TLS für Host 1 | Neue Zertifikate für Host 2, dieselbe interne Vertrauenswurzel |
| Gemeinsamer Zustand | Gruppe `west` initialisieren | Gruppe `west` beitreten und eigene Knotenregistrierung beziehen |

Für `second` eine zweite Bind-IP und eigene Tunnelkonfiguration setzen. `--stalwart-plan second` und `--stalwart-up second` wiederverwenden. Bei genau einer verwalteten Gruppe kann Celestia die Zuordnung übernehmen. Anschließend beide Profile mit `--stalwart-status` prüfen. Neue DNS- und Zertifikatsnamen kontrollieren, über den ersten Knoten eine Nachricht zustellen und über den zweiten samt Anhang abrufen. Den zweiten MX erst danach freigeben. MX steuert eingehendes SMTP. Für IMAP und Submission braucht es eine eigene Strategie für die Clientverbindungen.

## Betriebsgrenzen

Die Reservierung bleibt auch nach dem Stoppen des Profils erhalten. Für beide Namen die A- und gegebenenfalls AAAA-Einträge sowie die Rückwärtsauflösung beim Anbieter prüfen. Vor der Freigabe den Mail-TLS-Test für jeden Hostnamen und jeden aktiven Listener wiederholen.

**Grenze des getesteten Mailclusters** ist ein Docker-Host. Mehrere Hosts brauchen ein gemeinsames Inventar, externe Datenbank- und Koordinationsdienste sowie geschützte Verbindungen. Die automatische Einrichtung über Hostgrenzen und die Migration bestehender Einzelinstallationen stehen aus.

## Welche Ports wohin gehören

| Zugang | Ports und Zweck |
| --- | --- |
| Öffentliche Maildienste | TCP 25, 465, 993, 995 und 4190 für SMTP, Submission mit TLS, IMAPS, POP3S und ManageSieve |
| Weitere Maildienste | Das Profil veröffentlicht auch TCP 587, 143 und 110. Passende STARTTLS-Listener bei Bedarf in Stalwart aktivieren. |
| WireGuard | Der konfigurierte UDP-Port nimmt VPN-Verbindungen an. |
| Privates Management | TCP 80 leitet auf 443 weiter. Das Panel, JMAP und die übrigen HTTP-APIs bleiben im VPN. Die Backend-Ports 8080 und 8443 sind intern. |

CLI und Ratatui verwalten Domains und normale Postfächer. Das private Stalwart-Panel übernimmt Zustellung, Spamregeln, Listener und DKIM. Ob ein Port von außen erreichbar ist, hängt von Bind-IP, Firewall, Provider und aktivem Listener ab. Die Loopback-Beispiele dienen lokalen Tests.

## JMAP für Mailclients

[Lokale JMAP-Nachweise und Grenzen](../Done.md)

Stalwart 1.4 stellt JMAP nativ bereit. Celestia nutzt bereits Stalwarts erweiterte JMAP-Methoden für den ersten Start und die Clusterkoordination. Für Mailclients gilt zusätzlich [JMAP Mail nach RFC 8621](https://www.rfc-editor.org/rfc/rfc8621). Ein Client kann Postfächer und Nachrichten synchronisieren, Entwürfe bearbeiten und Anhänge übertragen.

**Zugriff im gewählten Profil** · Beide Knoten führen JMAP und das Admin-Panel über den privaten HTTPS-Proxy. Die öffentliche Firewall braucht dafür keinen weiteren TCP-Port. Der WireGuard-Tunnel erlaubt den Netzwerkzugriff. Für JMAP meldet sich der Benutzer separat mit einem berechtigten Mailkonto an. Ein Client erhält keine Administrator-Zugangsdaten.

1. Über WireGuard die interne DNS-Sicht und die vertrauenswürdige CA-Kette prüfen.
2. Die Sitzung über `https://mlsrv1.epicnova.net/.well-known/jmap` beziehungsweise `https://mlsrv2.epicnova.net/.well-known/jmap` abrufen. Stalwart 1.4 antwortet mit HTTP 307 auf `/jmap/session` am selben Host.
3. Die vom [JMAP-Sitzungsdokument](https://www.rfc-editor.org/rfc/rfc8620#section-2) angekündigten HTTPS-Endpunkte für API, Upload und Download verwenden. Die zurückgegebenen URLs müssen vom Client im VPN erreichbar sein.
4. `Mailbox/get` und `Email/get` mit einem normalen Testkonto prüfen. Den Versand per `EmailSubmission/set` und die Zustellung an ein Testpostfach gesondert abnehmen.

Der [Entwurf für öffentliches JMAP](11-JMAP-oeffentlich.md) trennt einen gemeinsamen Mailzugang unter `jmap.epicnova.net` von den privaten Verwaltungsadressen. Der Gateway muss die aufgerufenen Methoden und die zurückgegebenen Sitzungsadressen prüfen. Dieser Zugang ist nicht eingerichtet. [Diagramm der beiden Wege](Diagramme/03-jmap.svg)

## Ein Hostname mit zwei Vertrauensbereichen

Öffentlich führt `mlsrv1.epicnova.net` zum Maildienst. Im privaten DNS kann derselbe Name zur VPN-Adresse des Panels führen. Diese DNS-Antwort gilt für alle Protokolle. Deshalb SMTP und IMAP im VPN separat testen oder für das Panel ein eigenes Resolverprofil verwenden.

KeyForge stellt mit C++ und OpenSSL interne Serverzertifikate für das Panel aus. Die [Gegenüberstellung mit Internal-CA-Authority](10-KeyForge-und-Hardware.md) erklärt die PIV-Abläufe und die noch ausstehende Geräteabnahme. Für öffentliche Mailprotokolle kann KeyForge eine vertrauenswürdige Kette importieren oder über einen Certbot-Helfer mit DNS-01 anfordern. Hinter NAT und Proxys wird der Gateway-Bereich ausdrücklich über `GATEWAY_TLS_SCOPE=internal` oder `public` gewählt.

Für das spätere Dashboard sind drei Downloads zu unterscheiden. Der öffentliche SPKI-Schlüssel dient dem Pinning, die Zertifikatskette dokumentiert die Ausstellung, das öffentliche CA-Zertifikat richtet Vertrauen ein. Private CA- und Serverschlüssel bleiben geschützt. WireGuard verwendet eigene Schlüsselpaare. Ein VPN-Profil mit privatem Geräteschlüssel ist vertraulich.

**Geplanter [VPN-Explorer](04-Dashboard.md#keyforge-katalog-und-vpn-downloads).** Berechtigte Mail-Administratoren wählen denselben Portalzugang und bestätigen den Abruf jeweils mit dem eigenen zweiten Faktor. Jede Person erhält für ihr Gerät eine eigene importierbare WireGuard-Datei. Der [KeyForge-Test](../../Extensions/Core/KeyForge/Tests/ProtectedDownloadSmoke.py) prüft die Freigabe mit einem Testaussteller. Die echte Login-UI und die Verteilung der Geräteprofile im Dashboard stehen noch aus.
