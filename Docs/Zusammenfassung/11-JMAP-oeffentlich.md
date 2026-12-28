# Öffentliches JMAP für Mailclients

[Übersicht](README.md) · [Heutiges VPN-Profil](02-Mail-und-Vertrauen.md#jmap-für-mailclients) · [Einrichtung und Registrierung](09-Installation-und-Netzwerk.md) · [Grafik in voller Größe](Diagramme/03-jmap.svg) · [draw.io](Diagramme/Celestia-Netzwerk.drawio)

**Heute ist JMAP im Stalwart-Profil nur über das Benutzer-VPN erreichbar.** Für Clients ohne WireGuard ist ein gemeinsamer öffentlicher Eingang unter `https://jmap.epicnova.net` geplant. Beide Stalwart-Knoten behalten ihre privaten Verwaltungsadressen. Der öffentliche Hostname ist ein Vorschlag. Es wurde kein DNS-Eintrag gesetzt und kein Listener geöffnet.

![Entwurf für den getrennten Zugriff von Mailclient und Administration auf zwei Stalwart-Knoten](Diagramme/03-jmap.svg)

## Warum zwei Hostnamen allein nicht genügen

Stalwart 1.4.0 verarbeitet sowohl `Mailbox/get` und `Email/set` als auch administrative Aufrufe wie `x:Account/set` über `POST /jmap/`. Ein HTTP-Aufruf kann mehrere Methoden enthalten. Das Blockieren von `/admin/` schützt nur die Weboberfläche. Auch eine Regel für URL, Quell-IP und HTTP-Methode erkennt den Inhalt einer JMAP-Anfrage nicht.

[Testergebnis](../Done.md) · Ein abweichender Host-Header ändert die ausgegebenen URLs nicht. Das Gateway muss die Sitzungsadressen explizit setzen und alle Methoden prüfen. Die bestehende Rollenprüfung in Stalwart bleibt zusätzlich erforderlich.

## Vorschlag für die Trennung

| Zugang | Ziel und Transport | Berechtigung |
| --- | --- | --- |
| Öffentliches JMAP | `jmap.epicnova.net` über TCP 443 an einem eigenen Gateway mit öffentlich vertrauenswürdigem Zertifikat von KeyForge | Freigegebene Mailkonten und Methoden. Anmeldung, Autorisierung, Raten- und Größenlimits vor Weiterleitung. |
| Privates Stalwart-Panel | `https://mlsrv1.epicnova.net/admin/` beziehungsweise `mlsrv2` über WireGuard und internes Panelzertifikat | Eigene Verwaltungsidentität mit MFA. Verwaltungsmethoden und Provisionierung nur privat. |
| Mailtransport | Weiter direkt zu `mlsrvN` über die aktivierten SMTP-, Submission-, IMAP-, POP3- und Sieve-Listener | Eigene Richtlinien und TLS je Protokoll. Ein MX-Eintrag verteilt eingehendes SMTP. Die Zuordnung von JMAP zu einem Knoten erfolgt am Gateway. |

1. **Einen separaten Zugang aufbauen.** Gateway an öffentlicher Adresse auf 443 betreiben. KeyForge fordert die öffentliche Kette für `jmap.epicnova.net` über DNS-01 an oder prüft einen Import. Nur der Primary schreibt DNS. Den öffentlichen Namen erst nach Abnahme freigeben. Für Maildomains die Clientkonfiguration nach [RFC 8620, Abschnitt 2.2](https://www.rfc-editor.org/rfc/rfc8620#section-2.2) prüfen.
2. **Privaten Weg zum Backend schaffen.** Das vorhandene [nftables-Profil](../../Extensions/Orchestrators/Networking/WireGuardOrchestrator/Content/InfrastructureBoot/tunnel) sperrt direkte Zugriffe auf TCP 80, 443, 8080 und 8443 von der Docker-Bridge. Ein eigener Relay-Prozess im Mail-Netzwerk-Namespace könnte den lokalen HTTP-Dienst erreichen und dem Gateway einen authentisierten internen Zugang über mTLS bereitstellen. Firewall auf genau diesen Pfad begrenzen. Weder den Admin-Tunnel weiterreichen noch das Backend öffentlich binden.
3. **Anmeldung begrenzen.** Als erste Variante nur unterstützte Mailclients mit eingeschränkten OAuth-Zugriffstokens zulassen. Autorisierung, Tokenbezug, Ablauf, Widerruf, Empfänger und benötigte Scopes in Staging mit dem konkreten Client prüfen. Nur die dafür notwendigen OAuth-Endpunkte gezielt bereitstellen. Admin-, Wiederherstellungs- und Provisionierungsidentitäten am öffentlichen Eingang abweisen. Keine gemeinsame privilegierte Identität für Mailboxzugriffe einsetzen.
4. **JMAP vollständig prüfen.** Für `POST /jmap/` den gesamten JSON-Aufruf vor Weiterleitung auswerten. Nur freigegebene `using`-Fähigkeiten und exakte Methodennamen wie `Mailbox/get`, `Email/query` und `Email/get` erlauben. Schreibzugriff und `EmailSubmission/set` separat freigeben. Bei unbekannten oder administrativen Methoden, wiederholten JSON-Schlüsseln, ungültigen Referenzen oder mehrdeutiger Kodierung den ganzen Aufruf verwerfen. Ausschließlich ein eindeutig geprüftes Dokument weiterreichen. Kontozugriff und Freigaben zusätzlich in Stalwart prüfen. Keine Filterung per Textsuche.
5. **Sitzungsdokument konsistent ausgeben.** Am öffentlichen Eingang `GET /.well-known/jmap` und `GET /jmap/session` auf derselben HTTPS-Adresse halten. Die Antwort strukturiert auf erlaubte Fähigkeiten, Konten und URLs beschränken. `apiUrl`, `uploadUrl`, `downloadUrl` und bei Freigabe `eventSourceUrl` müssen den festen öffentlichen Ursprung und die korrekten URL-Vorlagen verwenden. Das private Panel behält seine eigenen Sitzungsadressen. Keine vom Client gelieferten Hostnamen übernehmen.
6. **Nebenwege schließen.** Upload und Download nur über die nötigen Pfade und mit Kontoprüfung erlauben. Ereignisse erst nach Prüfung der freigegebenen Datentypen anbieten. WebSocket `/jmap/ws` zunächst sperren und zugehörige Fähigkeiten ausblenden. `/admin/`, `/account/`, `/api/`, beliebige weitere HTTP-Pfade und Weiterleitungen zu privaten Namen bleiben gesperrt. Keine Tokens, Mailinhalte oder Anhänge in Logs oder gemeinsamen Caches speichern.
7. **Zweiten Knoten aufnehmen.** Erst nach Prüfung des gemeinsamen Speichers, der Koordination und der Clientfunktionen in den Pool aufnehmen. Öffentliche URLs bleiben stabil. Bei Verbindungsabbruch schreibende Aufrufe, vor allem Versand, nicht automatisch wiederholen. Status neu abgleichen und mögliche Doppelzustellung ausschließen.

## Bedingungen für die Freigabe

- [ ] Über ein externes Testnetz ohne VPN nur das Testpostfach anmelden. Sitzungsadressen, Upload, Abruf, Postfachabgleich, Entwurf und Versand an einen freigegebenen Testempfänger prüfen.
- [ ] Ein Aufruf mit Mail- und Verwaltungsmethode muss vor jeder Änderung scheitern. Auch für eine privilegierte Testidentität dürfen öffentliche Verwaltungsaktionen nie erreichbar sein. Testen, dass fremde Konten, unberechtigte Anhänge und abgelaufene Tokens abgewiesen werden.
- [ ] Den privaten Zugang zum Panel und zur Verwaltung mit MFA über VPN prüfen. Nach Entzug des Peers muss der Zugang scheitern. Der öffentliche Mailclient soll unabhängig davon funktionieren.
- [ ] Knotenwechsel, Ablauf und Wechsel des öffentlichen Zertifikats, Ausfall der Berechtigungsprüfung und Rücknahme testen. Bei Störungen der Prüfung den öffentlichen Pfad sperren. Als Rücknahme den Gateway-Zugang deaktivieren, DNS zurücknehmen und das private Profil erhalten.

**Primärquellen** · [HTTP-Routing und Session](https://github.com/stalwartlabs/stalwart/blob/v1.4.0/crates/http/src/request.rs#L135-L437) · [URL-Auswahl](https://github.com/stalwartlabs/stalwart/blob/v1.4.0/crates/common/src/config/network.rs#L523-L532) · [JMAP-URLs und WebSocket](https://github.com/stalwartlabs/stalwart/blob/v1.4.0/crates/jmap-proto/src/request/capability.rs#L410-L464) · [Autorisierung je Methode](https://github.com/stalwartlabs/stalwart/blob/v1.4.0/crates/jmap/src/api/auth.rs) · [JMAP Mail](https://www.rfc-editor.org/rfc/rfc8621)
