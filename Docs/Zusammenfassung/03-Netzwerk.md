# Hostnamen, Gateway und Auth-API

[Gesamtüberblick](README.md) · [Routing und Migration](../NETWORK-ROUTING.md) · [Inventarvertrag der Auth-API](../../../Auth-API/docs/NETWORK-INVENTORY.md)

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

Der [Vorschlag für den ausfallsicheren Betrieb](08-Datenbanken-und-HA.md) sieht mehrere Gateways mit eigener Zustandsprüfung vor. Freigaben für private Ziele hängen weiter von der Auth-API ab. Eine fehlende Autorisierungsentscheidung sperrt den Zugriff.

Der Endpunkt `/api/v1/network-admin/inventory` verwaltet Standorte, VRFs, VLANs, IPv4- und IPv6-Netze, Hosts, Schnittstellen, Serverprofile und Ports. Plattform-Admins können aktuelle und frühere Revisionen abrufen. Eine veraltete `expected_revision` beim Speichern führt zu HTTP 409. Überschneidungen und doppelte Adressen innerhalb eines VRF werden geprüft.

Der Betreiber übergibt den geprüften Export vorerst manuell an den Primary. Die DNS-Vorschau ergänzt CNAMEs zum Gateway ohne private IP-Adressen oder Command-Ziele. Veröffentlichung, Änderungen am Gateway und Entfernung alter Einträge bleiben separate Schritte. Die Inventarrevision ist unabhängig von der DNS-Revision.

**Noch offen** sind automatisierte Übernahme, Freigaben pro Gerät und Mandant, IP-Reservierungen, Suche und Filter sowie weitere NetBox-Funktionen für Geräte, VMs, Racks, Verkabelung, Strom und Provideranschlüsse.
