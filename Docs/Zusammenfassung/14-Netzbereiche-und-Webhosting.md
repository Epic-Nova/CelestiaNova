# Drei Netzbereiche und zwei externe Websites

Die [interaktive Karte](../Abbildungen/network-control.png) zeigt zusätzlich die internen Infrastrukturressourcen als eigenen Filter **Internal**. [Statische Websites](../CONTROL-CENTER.md#eine-website-veröffentlichen) sind im Labor verfügbar. Das folgende Modell enthält auch die noch offenen Schritte für Datenbanken, dynamische Anwendungen und externe Kunden.

**Aktuelle Domainzuordnung** · [Die Vorlagen](../../Extensions/Orchestrators/Networking/CoreDNSOrchestrator/Content/Presets/README.md) erfassen interne Dienste, `epicnova.net` samt `employee` und `api`, die Partner `simsalabim.studio` und `auroradreams.studio` sowie die externen Websites `frafdochtom.de`, `slow-motion-dogs.de` und `floetztalspitze.de`. Die letzten beiden Domains teilen ein Webziel. Hostnamen, Zertifikate und Zonen bleiben getrennt. Das nachfolgende ältere Beispiel erklärt weiterhin die Mandantentrennung.

[Übersicht](README.md) · [Zwiebelmodell](Diagramme/07-netzbereiche.svg) · [Beide Websites](Diagramme/08-websites.svg) · [Bearbeitbare Seiten 07 und 08](Diagramme/Celestia-Netzwerk.drawio) · [Staging](12-Setup-und-Staging.md)

**Planungsstand.** Pfotenpfad und Atelier Linde sind fiktive Projekte. Die reservierten `.example`-Namen lassen sich später ersetzen. Es wurden weder öffentliche DNS-Einträge noch Websites, Datenbanken oder Netzwerkfreigaben angelegt.

## 1. Wer ist für welchen Dienst verantwortlich?

Epic Nova kann eine Website für einen Kunden hosten. Der Kunde verantwortet seine Anwendung und ihre Daten. Epic Nova verantwortet die Plattform, die den Namen auflöst, HTTPS annimmt und optional eine Datenbank bereitstellt. Damit kann eine Third-Party-Website auf einem First-Party-Host laufen.

![Zwiebelmodell mit externen Projekten, Partnern, Epic Nova und dem privaten Datenkern](Diagramme/07-netzbereiche.svg)

| Bereich | Zugehörigkeit | Beispiel für den erlaubten Zugriff |
| --- | --- | --- |
| **First Party Network** | Alle eigenen Dienste, die Epic Nova direkt oder indirekt betreibt, einschließlich beauftragter Infrastruktur | CoreDNS, Gateway, Auth-API, KeyForge, Stalwart, Celestia und die von Epic Nova betriebenen Datenbankdienste. Jeder Dienst erhält die Rechte für seine Aufgabe. |
| **Second Party Networks** | Communitys, andere Spielefirmen und Studios, die Epic-Nova-Dienste nutzen oder sich mit Epic Nova zusammengeschlossen haben und noch eigene Systeme verwalten | Ein Studio meldet seine eigenen Spielserver über eine freigegebene API an. Dafür erhält es eine eigene Organisationsidentität und nur die vereinbarten Rechte. |
| **Third Party Networks** | Eigenständige Kundenprojekte außerhalb des Epic-Nova-Produktverbunds, etwa eine Hundeschule oder ein Atelier | Pro Website eine bestätigte Domain, getrenntes Hosting und bei Bedarf ein eng begrenzter Datenbankzugang. |

Die Ringe zeigen Zugehörigkeit. Sie legen keine Paketroute fest. **Eine externe Website muss das Partnernetz nicht durchqueren.** Ein Partner erhält durch die Zusammenarbeit keinen pauschalen Zugriff auf andere Organisationen. Bei einer Fusion wird jeder übernommene Dienst einzeln geprüft. Mit dem Übergang der Betriebsverantwortung kann er in den First-Party-Bereich wechseln.

Der private Kern bleibt innerhalb von First Party. Dort liegen unter anderem Maildaten, Auth-Daten und interne Routinginformationen. Kundendaten sollen in einem getrennten Bereich des Datenbankdienstes liegen. Eine Freigabe für eine Kunden-Datenbank öffnet keine Route in das Kernnetz.

## 2. Zwei austauschbare Beispiele

Die folgende Tabelle ist die Vorlage für die spätere Zuordnung. **Projekt-ID, Domain und Datenbankbedarf** werden jeweils pro Website festgelegt. Die Namen für Netze, Ziele und Konten sind Vorschläge für Staging. In draw.io lassen sich die Beschriftungen auf den Seiten 07 und 08 einzeln bearbeiten.

| Angabe | Website A | Website B |
| --- | --- | --- |
| Projekt | Hundeschule Pfotenpfad | Atelier Linde |
| Projekt-ID | `pfotenpfad` | `atelier-linde` |
| Öffentliche Domain | `pfotenpfad.example` | `atelier-linde.example` |
| Inhalt | Kursübersicht und Buchungsformular | Statisches Portfolio |
| Privates Netz der Website | `web-pfotenpfad` | `web-atelier-linde` |
| Internes Routenziel | `pfotenpfad-web` | `atelier-linde-web` |
| Datenbank | Optional für Buchungen, im Beispiel aktiviert | Keine |
| Datenbank und Benutzer | `tp_pfotenpfad` mit `pfotenpfad_app` | Kein Konto, kein Kennwort, keine SQL-Route |
| TLS | Eigenes öffentlich vertrauenswürdiges Zertifikat für die bestätigte Domain | Eigenes öffentlich vertrauenswürdiges Zertifikat für die bestätigte Domain |

![Getrennte HTTPS-Routen für Pfotenpfad und Atelier Linde. Nur Pfotenpfad darf die eigene Datenbank erreichen.](Diagramme/08-websites.svg)

## 3. So erreicht ein Besucher die Website

1. **DNS.** Der Resolver fragt die autoritativen Nameserver der Domain ab. Bei von Epic Nova verwalteten Zonen gehen Änderungen ausschließlich an `mirai.epicnova.net`. Beide öffentlichen Namen können dieselbe Gateway-Adresse liefern. CoreDNS beantwortet die DNS-Anfrage. Der Webverkehr läuft anschließend direkt zum Gateway.
2. **HTTPS.** Der Gateway wählt anhand des TLS-Servernamens (SNI) das Zertifikat. HTTP-`Host` beziehungsweise HTTP/2-`:authority` muss zur selben Freigabe passen. Für unbekannte oder widersprüchliche Namen darf keine der beiden Websites als Standardziel dienen.
3. **Zustellung.** Nur der Gateway darf den veröffentlichten Webdienst im jeweiligen Projektnetz erreichen. Pfotenpfad und Atelier Linde erhalten eigene Laufzeitidentitäten, getrennte Dateisysteme und eigene Protokolle. Ein gemeinsam genutzter Host ändert diese Grenzen nicht.
4. **Datenbank.** Nur die Buchungsanwendung von Pfotenpfad darf den privaten Kunden-SQL-Endpunkt über TLS erreichen. Die Verbindung endet dort. Die Anwendung erhält ausschließlich benötigte Rechte auf `tp_pfotenpfad`. Schemaänderungen erfolgen bei Bedarf mit einem separaten, zeitlich begrenzten Konto. Bei einem statischen Ausbau von Pfotenpfad entfällt die Freigabe.
5. **Verwaltung.** Das Dashboard soll später Domainbesitz, Projekt und Berechtigung prüfen und Änderungen an die zuständige First-Party-Komponente übergeben. Website und Browser erhalten dafür weder DNS-Schreibrechte noch direkten Zugriff auf Redis, die RabbitMQ-Verwaltung oder den Host-Daemon.

## 4. Checkliste für die Freigabe

| Prüfung | Erwartetes Ergebnis für beide Projekte |
| --- | --- |
| Identität und Domain | Betreiber, Mandant, Umgebung, Deployment, Domainnachweis und eindeutiges Routenziel sind je Projekt dokumentiert. Zusätzliche Namen wie `www` benötigen eine eigene Zuordnung. |
| Eigene Inhalte | Vor dem DNS-Wechsel jede echte Domain gegen den vorbereiteten Gateway testen. Zertifikatskette, Hostname und ein eindeutig zugehöriger Seiteninhalt stimmen überein. |
| Falscher Hostname | Eine unbekannte Domain oder ein Widerspruch zwischen SNI und HTTP-Host liefert keine Kundeninhalte. |
| Trennung auf demselben Host | Beide Websites erreichen weder die private Adresse noch Speicher, Secrets oder Protokolle der jeweils anderen Website. Der öffentliche Aufruf einer Website bleibt möglich. |
| SQL-Grenze | Nur A kann im eigenen Schema Buchungen anlegen und lesen. B hat keinen SQL-Zugang. Für beide Websites bleiben die Datenbanken von Auth, Mail und DNS, die internen Redis-Instanzen und die Diensttunnel gesperrt. |
| Rechteentzug | Wird nur A gesperrt, funktionieren Domain, Zertifikat und Seite B weiter. Alte DNS-Antworten dürfen keine Weiterleitung an einen Nachmieter bewirken. |

**Rücknahme pro Projekt.** Zuerst die Route sperren und Zugänge widerrufen. Dann die betroffenen DNS-Einträge am Primary entfernen und die Verteilung prüfen. Das Ziel während der bisherigen TTL gesperrt halten. Backups und Löschung der Daten nach der jeweiligen Aufbewahrungsregel behandeln. Ein Domainwechsel erfordert einen neuen Besitznachweis.

## 5. Stand in Celestia Nova

Vorhanden sind der [DNS-Schreibweg](01-DNS.md), die [DNS-Vorschau aus einem geprüften Inventarexport und die Regeln für interne Hostnamen](03-Netzwerk.md), der [Paketablauf](13-Paketserver-und-Updates.md) und die [KeyForge-Grundlagen](../KEYFORGE.md). Das Laravel-Rollenpaket lädt den Orchestrator. Die eigene Anwendung, ihre Inhalte und ihr Betriebsprofil müssen zusätzlich vorliegen.

**Offen** sind die Anbindung der Server Registry an die Kundenansicht, die verbindliche Zuordnung von Netzwerkbereich und Mandant im Inventar, die automatische Anlage beider Projektnetze, die Verknüpfung bestätigter Fremddomains mit Zertifikaten und Gateway-Routen sowie der eingeschränkte Kunden-SQL-Zugang. Die [Staging-Abnahme](05-Staging.md) und die [Dashboard-Aufgaben](../DASHBOARD-BACKLOG.md#netzbereiche-und-kundenwebsites) halten diese Arbeit getrennt fest.
