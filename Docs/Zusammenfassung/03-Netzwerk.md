# Hostnamen, Gateway und Auth-API

[Regionale Zustellung, ValveCore und VPN-Hinweis](../REGIONALES-ROUTING.md) · [Netzwerkwahl und Mesh-Anmeldung](../CLIENT-MODI.md)

[Gesamtüberblick](README.md) · [Routing und Migration](../NETWORK-ROUTING.md) · [Gesamtplan für Serververwaltung und Updates](15-Serververwaltung.md)

## Server Registry in Celestia Nova

**Laborstand.** Die [Server Registry](../../Extensions/Orchestrators/CoreOrchestrator/Content/InfrastructureBoot/deploy/celestia/SERVER-REGISTRY.md) läuft in der Celestia-Bridge. Sie hält Dienst, Host, Standort, Netz, Zuordnung, IP, Version und Zustand in privaten Dateien. Nur der Primary schreibt. [MeshCore](../../Extensions/Core/MeshCore/README-SYNC.md) verbindet ausschließlich Celestia-Knoten. Die optionale [PostgreSQL-Wahl](../../Extensions/Core/MeshCore/Content/RegistryLease/README.md) funktioniert unabhängig von der Auth-API. Die bisherige Auth-Wahl bleibt als explizite Betriebsart verfügbar. Eine vollständige NetBox-Verwaltung mit freien Adresspools, VLANs und Schnittstellen bleibt ein eigenes Vorhaben.

1. Nur der gewählte Celestia-Primary fragt neue Informationen ab, prüft authentifizierte Meldungen und schreibt Änderungen. Die Server-ID bleibt stabil. Bei einem IP-Wechsel wird die bisherige Zuordnung aufgehoben, bevor ein anderer Dienst diese Adresse nutzen darf.
2. Replikas holen über MeshCore per mTLS vollständige Revisionen beim Primary ab. Der Pull vermeidet offene Inbound-Ports auf den Leseknoten. Ein vorübergehender Ausfall wird nur bis zum Ablauf der Freigabe überbrückt.
3. Der [Rust-Eingang](../../Extensions/Services/Infrastructure/NovaLoadBalancerService/README.md) verteilt API-Aufrufe auf freigegebene Gateways. Jede Instanz kann die lokale Registry-Kopie für die Routingfreigabe der Dienste nutzen. Eine autorisierte verteilte Inventarsuche für das Dashboard ist weiter geplant.
4. **Offline** erhält den Eintrag. **Kill Instance** erfordert bei verwalteten Instanzen die konkrete Startkennung und eine Stoppbestätigung des Hosts. Bis dahin steht die Instanz auf `retiring`. Ein Sperrvermerk verhindert die Wiederbelebung. Fleet-Zuweisung und Zugangsdaten müssen separat entzogen werden.

Die [Fleet Registry](13-Paketserver-und-Updates.md) verwendet Host-IDs und Rollen für Zuweisungen und Versionen. Das Dashboard soll über die Auth-API nur die erlaubte Sicht auf die Server Registry erhalten.

## Drei Netzbereiche

Im [Zwiebelmodell](Diagramme/07-netzbereiche.svg) betreibt Epic Nova die First-Party-Infrastruktur. Communitys und verbundene Spielestudios erhalten pro Organisation einen eigenen Second-Party-Bereich. Unabhängige Kundenwebsites gehören zu Third Party. Die Zugehörigkeit eines Projekts bleibt auch auf einem gemeinsam genutzten Staging-Host erhalten.

Das Inventar soll künftig den verantwortlichen Betreiber, das Projekt und die erlaubten Verbindungen getrennt von Umgebung und Deployment führen. [Pfotenpfad und Atelier Linde](14-Netzbereiche-und-Webhosting.md) zeigen, wie zwei eigene Domains über denselben First-Party-Gateway getrennte Ziele erreichen. Für öffentliche Kundendomains ist eine eigene Zuordnung vorgesehen. Der folgende Namensaufbau gilt weiterhin für die registrierten Epic-Nova-Dienstinstanzen.

## Verbindlicher Name für einzelne Deployments

`SER_ID.ENVIRONMENT.HOST_ID.DEPLOYMENT.epicnova.net`

`SER_ID` steht für den Dienst, `HOST_ID` für die Maschine. Die Instanzkennung `id` bleibt für Berechtigungen und Zustandsprüfungen separat. Gemeinsame Einstiegspunkte wie `auth.api.epicnova.net` und Mailziele wie `mlsrv1.epicnova.net` behalten ihre eigenen Namen.

| Umgebung | DNS-Label | Deployment | DNS-Label |
| --- | --- | --- | --- |
| development | `sakuras-playtime` | testing | `satorus-laboratory` |
| staging | `akiras-harbor` | alpha | `akitos-genesis` |
| production | `yukichans-empire` | beta | `satoshis-venture` |
| | | release | `hikarukuns-path` |

Umgebung und Deployment sind unabhängige Werte. Die Tabellenzeilen legen keine Paarungen fest.

## Beispiel für eine Entwicklungsmaschine

1. Der Client ruft `auth-api.sakuras-playtime.workstation.satorus-laboratory.epicnova.net` auf. Dieser Name zeigt auf den Gateway.
2. Der Gateway prüft den Eintrag in `local_commands` und fragt die Auth-API nach den Berechtigungen für development/testing. Das gilt auch bei einem Einstieg über Production/Release.
3. Ein erlaubter Aufruf von `GET /` oder `HEAD /` ohne Query erhält HTTP 302 auf `https://auth-api.sakuras-playtime.cmd-workstation.satorus-laboratory.epicnova.net/`. Schreibzugriffe werden abgewiesen. Das Präfix `cmd-` ist reserviert.
4. Der private Resolver liefert die VPN-Adresse des Ziels. Das Ziel braucht eine eigene Anmeldung und ein passendes TLS-Zertifikat. Der Client darf den Gateway-Token beim Wechsel des Ursprungs nicht weitergeben.

Die Wahl von `cmd-<host_id>` hält den Namen vorhersehbar. Das Gateway-Manifest begrenzt die zulässigen Ziele. Ein nur auf localhost erreichbarer Dienst braucht für den Zugriff von einem anderen Gerät einen privaten Proxy.

## Was die Auth-API übernimmt

Der [Rust-Eingang](../NETWORK-ROUTING.md#token-und-gateway-pools) wählt anhand des verifizierten Tokens die passende Gruppe aus Umgebung, Deployment und Shard. Die Auth-API prüft Signatur und aktuelle Berechtigungen. Die Replikas verteilen die Last für veröffentlichte Routen. Beim Dateispeicher ändert ausschließlich der Gateway-Primary den Workload-Zustand. Bei [gemeinsamem PostgreSQL-Speicher](../../Extensions/Services/Infrastructure/NovaGatewayService/Content/Workload/README.md) arbeiten die freigegebenen Gateways mit demselben revisionsgeprüften Stand. Freigaben für private Ziele hängen weiter von der Auth-API ab. Eine fehlende Autorisierungsentscheidung sperrt den Zugriff.

Der [frühere Inventarvertrag](https://github.com/Epic-Nova/Auth-API/blob/7e438d8/docs/NETWORK-INVENTORY.md) dient als Referenz für Versionskonflikte, Netzgrenzen, VRFs, VLANs sowie die Prüfung doppelter Adressen. Der Endpunkt wurde mit dem Gegencommit entfernt.

[Diagramm der Eingänge und der Wahl](../Abbildungen/gateway-routing.png) · [PostgreSQL-Konfiguration](../../Extensions/Services/Infrastructure/NovaLoadBalancerService/Content/Coordination/README.md)

Zwei vorgeschaltete L4-Adressen verteilen TLS-Verbindungen auf die Eingänge. Alle freigegebenen Gateways bedienen veröffentlichte API-Routen. Der gewählte Koordinator veröffentlicht die Grenzen der Parallelverarbeitung. Der zuständige Writer für lokale Workload-Befehle wird getrennt festgelegt. Eine dritte Zuständigkeit hat der Celestia-Primary für die Server Registry.

Für die DNS-Vorschau liefert der Celestia-Primary den [geprüften Export über mTLS](../NETWORK-ROUTING.md#vom-inventarexport-zur-dns-vorschau). Die DNS-Vorschau ergänzt CNAMEs zum Gateway ohne private IP-Adressen oder Command-Ziele. Veröffentlichung, Änderungen am Gateway und Entfernung alter Einträge bleiben separate Schritte. Die Inventarrevision ist unabhängig von der DNS-Revision. Im [PostgreSQL-Profil](01-DNS.md) publiziert der DNS-Primary direkt in die Zonendatenbank. Ein Ausfall der Auth-API blockiert die Auflösung veröffentlichter Namen nicht.

**Noch offen** sind automatisierte Übernahme, Freigaben pro Gerät und Mandant, IP-Reservierungen, Suche und Filter sowie weitere NetBox-Funktionen für Geräte, VMs, Racks, Verkabelung, Strom und Provideranschlüsse.
