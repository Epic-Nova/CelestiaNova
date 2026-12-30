# Gesamtplan für Serververwaltung und Updates

[Regionale Verteilung und Ausfall](../REGIONALES-ROUTING.md) · [Warme Reserve](../../Extensions/Orchestrators/CoreOrchestrator/Content/InfrastructureBoot/deploy/network/ingress-ha/autoscale/README.md) · [Terminal und Rollen](../CLIENT-MODI.md)

[Serverübersicht als PNG](Diagramme/09-server-registry.png) · [Versionswechsel als PNG](Diagramme/10-versionswechsel.png) · [Offene Arbeiten](07-Aktueller-Stand.md)

**Laborstand.** [Server Registry](../../Extensions/Orchestrators/CoreOrchestrator/Content/InfrastructureBoot/deploy/celestia/SERVER-REGISTRY.md), [Fleet-Dienst](../../Extensions/Services/Infrastructure/NovaFleetRegistryService/README.md), [Paketdienst](../../Extensions/Services/Infrastructure/NovaPackageService/README.md) und [Rust-Eingang](../../Extensions/Services/Infrastructure/NovaLoadBalancerService/README.md) sind als getrennte Komponenten verfügbar. Die Aktivierung erfordert eigene Identitäten und Standortdaten. Der [Gegencommit 1e66a51](https://github.com/Epic-Nova/Auth-API/commit/1e66a51c818be7313f857e92f5ffdcc7225bcd70) hat das neue Netzwerk-Inventar im Auth-API-Feature-Branch zurückgenommen. Die Registrierung der Celestia-Instanzen und die Wahlfunktionen blieben von der Rücknahme unberührt. Für [DNS-Zonen](01-DNS.md) gilt inzwischen der eigene PostgreSQL-Katalog. Eine Migration bestehender produktiver Daten wurde nicht ausgeführt.

[Fernsteuerung im Terminal](../../Extensions/Orchestrators/CoreOrchestrator/Content/InfrastructureBoot/deploy/celestia/MESH-CONTROL.md) · [Ablauf](../Abbildungen/client-steuerung.png)

Der Terminalclient sendet nach der Anmeldung über das Gateway eine Vorschau für Gewicht, Offline oder Wiederzulassung. Erst die Bestätigung innerhalb von 30 Sekunden bewirkt eine Änderung. Die aktuelle Wahlperiode, Zielrevision, Sitzung, Berechtigungen und der Zustand des Rollouts müssen weiterhin passen. Ein Offline-Befehl löscht keine Instanz.

## 1. Wer verwaltet was?

| Komponente | Aufgabe und Betriebsgrenze |
| --- | --- |
| Server Registry in Celestia Nova | Dauerhaftes Inventar mit Standorten, Netzen, Hosts, IP-Zuordnungen und Diensten. Zeigt pro Instanz den zuständigen Host, Zustand und letzten Kontakt. |
| Celestia Primary | Alleiniger Schreiber des Inventars. Holt neue Informationen ab, prüft Meldungen und erzeugt eine neue Revision. |
| MeshCore | Ausschließlich intern zwischen Celestia-Instanzen. Registrierung, Wahl und Transport der Revisionen innerhalb dieses Verbunds. Die Inventarlogik bleibt in der Server Registry. |
| Weitere Celestia-Instanzen | Halten lokale Lesekopien. Fordern fehlende Revisionen beim Primary nach. Keine eigenen Abfragen bei den Datenquellen. |
| Fleet Registry am privaten Gateway | Eigener Celestia-Service mit CanvasCore-Menü für Rollenzuweisungen, Zielversionen, Rückmeldungen und Fristen. Verknüpfung über stabile IDs. |
| Paketserver | Als Celestia-Service einrichten und verwalten. Pakete bereitstellen, Zugriffe prüfen und neue Versionen veröffentlichen. |
| Host-Daemon und Base | Führen freigegebene Aufträge aus und liefern Statusmeldungen. Ein verwalteter Dienst erhält dadurch keine Stimme bei der Primary-Wahl. |
| Auth-API und Dashboard | [Schemabasierte Bedienung](04-Dashboard.md#vom-schema-zum-command) und berechtigte Sicht auf First-, Second- und Third-Party-Netze. Fremde Ressourcen und interne Adressen bleiben geschützt. |

![Celestia-internes Inventar und Lastverteilung für Leseabfragen](Diagramme/09-server-registry.png)

## 2. Start, Ausfall und Entfernung

Die optionale [PostgreSQL-Wahl](../../Extensions/Core/MeshCore/Content/RegistryLease/README.md) nutzt einen einzelnen abgesicherten Writer. Der [MeshCore-Abgleich](../../Extensions/Core/MeshCore/README-SYNC.md) lädt auf Replikas regelmäßig eine vollständige Kopie per mTLS. Die lokale Wahl bleibt beim Ausfall der Auth-API nutzbar. Neue Epochen verlangen eine bestätigte Übergabe. Ohne gesicherten Stand sperrt Celestia den Schreibweg. Die Auth-API wird weiter für private Benutzeranfragen benötigt.

Im [Übergabetest](../../Extensions/Core/MeshCore/Tests/test_registry_sync.py) mit PostgreSQL und mTLS verlor der bisherige Celestia-Primary seine Schreibrechte. Sein Nachfolger übernahm erst nach Bestätigung der letzten Revision und erneuter Prüfung der Ziele. Das ist eine eigene Wahl. Wer die lokalen Workload-Befehle des Gateways ausführt, bestimmt weiterhin die freigegebene Gateway-Konfiguration.

Im [PostgreSQL-Modus](../../Extensions/Services/Infrastructure/NovaGatewayService/Content/Workload/README.md) ist die Gateway-Rolle `shared`. Für die Aktivierung und die Stilllegung des Vorgängers muss der Nachfolger Zugriff auf denselben Cluster nachweisen. Verliert er diesen Zugang nach der Aufwärmphase, kann ein noch zugelassener Vorgänger bis zur Ablauffrist Workload-Aufträge übernehmen. Ausfall und Abschaltfrist heben keine Zugriffsregel auf.

Die [Gateway-Listener](../../Extensions/Services/Infrastructure/NovaGatewayService/README.md) können ihre Leseanfragen für Routingdaten auf mehrere aktuelle Registry-Kopien verteilen. Die allgemeine Suche nach Hosts und Netzen im Dashboard bleibt geplant. [Ablauf im Detail](../Abbildungen/gateway-routing.png)

- Bei **IP-Wechsel** bleibt die Server-ID erhalten. Die alte Zuordnung endet vor einer Neuzuweisung. Befehle adressieren die bestätigte Instanz und ihre Startkennung. Eine wiederverwendete IP genügt dafür nie.
- Bei **Offline** bleiben Identität und letzter Kontakt erhalten. Der Load Balancer nimmt den ausgefallenen Dienst aus der Verteilung.
- Bei **Kill Instance** entzieht der Primary die Freigabe und lässt den zuständigen Host die konkrete Instanz stoppen. Ein unerreichbarer Host bleibt als unbestätigt vermerkt. Alte Statusmeldungen dürfen die entfernte Instanz nicht wiederbeleben.
- Beim **Primary-Wechsel** muss die neue Wahlperiode alte Schreibaufträge sperren. Veraltete Kopien erhalten erst nach dem Abgleich wieder Anfragen für aktuelle Daten.

## 3. Vom Zeitfenster zum Broadcast

**Gemeinsamer Kanal im Deployment Kit.** Der Paketserver sammelt die Freigaben eines Zeitfensters ohne Auswahl nach Host. Zur nächsten festen UTC-Grenze sendet er die gleiche Liste an alle berechtigten Abonnenten. Die Fenster sind eine, fünf, zehn, dreißig oder sechzig Minuten. Erstveröffentlichungen und Patches gehen sofort hinaus. Das Stundenfenster für Major-Updates ist ein Beispiel.

![Alle Hosts erhalten im WireGuard-Netz die gleiche Liste und filtern sie lokal](Diagramme/11-update-server-a.png)

**Privater Transport als Standard.** Broker und sämtliche RabbitMQ-Clients, einschließlich Publisher, Relays, Host-Daemons und abonnierender Docker-Bases, kommunizieren ausschließlich über WireGuard. Der Broker lauscht für AMQPS auf der privaten VPN-Adresse. Die Firewall sperrt öffentliche Broker- und Verwaltungszugänge. Kein Rückfall auf unverschlüsseltes AMQP oder auf das öffentliche Netz bei einem VPN-Ausfall. Die interne KeyForge-CA stellt die TLS-Zertifikate aus. Die Clients prüfen die Vertrauenskette und den internen DNS-Namen des Brokers. Das [Brokerprofil](../../Tools/DeploymentKit/fleet/UPDATE-KANAL.md) fordert TLS 1.3, AES-256-GCM und gegenseitige Authentifizierung mit getrennten ECDSA-P-256-Zertifikaten. WireGuard verwendet davon getrennte Peer-Schlüssel.

**Gleicher Inhalt, getrennte Zustellung.** Ein gemeinsamer RabbitMQ-Fanout-Exchange liefert jedem Host eine eigene Kopie in seine gebundene Queue. Nur der Publisher darf senden. Jeder Empfänger liest ausschließlich seine eigene Queue. Eine einzige von allen konsumierte Queue würde Nachrichten unter den Hosts aufteilen. Berechtigungen bleiben erforderlich. Die Liste enthält nur freigegebene Paketmetadaten, keine Hostinventare, Zugangsdaten oder Downloadberechtigungen.

**Beispiel.** Um 12:12 Uhr erscheint CoreDNS, um 12:37 Uhr die Laravel-API. Um 13 Uhr bekommen A, B und C beide Hinweise. Der Celestia-Daemon auf jedem Host vergleicht sie lokal mit seinen verwalteten Containern, Rollen, Kanälen und laufenden Versionen. A benötigt beide, B nur CoreDNS und C mit Stalwart keinen der beiden. Ein Host ohne Treffer bestätigt die Nachricht, ohne einen Installationsauftrag anzufordern.

**Freigabe.** Der Host sendet nur seine Treffer über ein Relay an den Primary. Das bereits abgelaufene Fenster wird kein zweites Mal abgewartet. Der gewählte Primary prüft die Zuweisung bei der Fleet Registry und bindet seinen Auftrag an die freigegebene Zielversion. Der Host prüft die Anmeldung jeder Base vor der Übergabe. Der Worker vergleicht den freigegebenen Stand mit seinem aktuellen Plan und verwirft veraltete Aufträge. Jede Base bezieht ihre Pakete geschützt über ContentForge. MeshCore bleibt auf Celestia-interne Kommunikation begrenzt.

**Zwei getrennte Zeiten.** Das Sammelfenster endet mit dem Versand. Die Auslauffrist für eine alte Major-Version beginnt erst bei erfolgreicher Aktivierung der neuen Version. Bei zwei Stunden Frist und Aktivierung um 13:04 Uhr wäre das Fristende 15:04 Uhr. Für Patches zählt die Freigabe für Host und Rolle. Die [Laborprüfung](../Done.md) deckt Zeitfenster, Fanout, lokale Filterung, WireGuard-Ausfall und TLS-Fehler ab. Der Betrieb zwischen realen Standorten ist offen.

## 4. Von der Freigabe bis zur Übernahme

Bei der Dienstumschaltung verteilt der Load Balancer Kundenanfragen zwischen zwei Versionen. Das ist ein eigener Vorgang neben den Leseabfragen im Inventar.

![Versionswechsel mit Bereitschaftsprüfung und Fristen](Diagramme/10-versionswechsel.png)

1. Der Broadcast löst die Prüfung des Updateauftrags aus. Desktop-Clients gehen für eigene Auftragslisten direkt an den Primary.
2. Der Primary autorisiert den Auftrag. Der Host prüft Ziel und Wahlperiode und übergibt die Ausführung an die registrierte Docker-Base oder den nativen Dienst. KeyForge liefert die benötigte Identität. ContentForge holt die freigegebenen Extensions, Schemas und Inhalte. Vor der Aktivierung werden Version, Integrität und Freigabe geprüft.
3. Der Primary verbindet die Frist der Fleet Registry mit den Zustandsmeldungen des Hosts. Während des Starts darf der Load Balancer die Route mit Gewicht null vorbereiten. Erst eine erfolgreiche Bereitschaftsprüfung erlaubt neue Anfragen. Die Gewichte für HTTP-Ziele steigen über 30 Sekunden. Die Prozentstufen zeigen ein Beispiel. Der Eingang prüft Gateway-Prozesse zusätzlich per TLS.
4. Bei einem Patch beginnt das Fünf-Minuten-Fenster mit der Freigabe für Host und Rolle. Bei einem Feature-Update beginnt die konfigurierbare Übergangsfrist mit der Aktivierung. Die Zeitfenster der RabbitMQ-Batches sind davon unabhängig.
5. Die alte Version nimmt keine neuen Anfragen mehr an und beendet laufende Verbindungen kontrolliert. Vor dem gezielten Stopp prüft der Host den Ersatz erneut. Ohne gesunden Ersatz unterbleibt der Stopp. Nach Ablauf der Frist erhält die alte Route keine neuen Anfragen. Ohne weitere freigegebene Ziele liefert das Gateway HTTP 503. Dieser Versionswechsel entfernt den Server nicht aus dem Inventar.

## 5. Vor der produktiven Umstellung

- Private Registry-Dateien und beide getrennten SQLite-Datenbanken sichern. Eine Wiederherstellung und die Übergabe an einen zweiten Primary im Zielnetz erproben.
- Erstregistrierung und Vertrauensanker ohne verfügbare Auth-API definieren. Startadressen allein beweisen keine Identität.
- Den PostgreSQL-Writer bei einer Netztrennung gegen parallele Schreiber absichern. Eine abgelaufene Lease verlangt eine bestätigte Übernahme.
- Pro Rolle Bereitschaft, zulässige Laststufen und Abbruchbedingungen festlegen. Die HTTP-Beispielwerte lassen sich nicht pauschal auf DNS oder bestehende Mailverbindungen übertragen.

**Erste Abnahme im isolierten Netz.** Ohne Auth-API starten, einen Host mit neuer IP anmelden und eine zurückliegende Celestia-Kopie nachziehen. Danach einen fehlerhaften Versionswechsel simulieren und prüfen, dass der gesunde Dienst erreichbar bleibt. Abschließend eine alte Instanz entfernen und einen anderen Dienst unter der wiederverwendeten IP unberührt lassen.
