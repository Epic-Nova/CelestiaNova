# Hostnamen, Gateway und Auth-API

[Gesamtüberblick](README.md) · [Routing und Migration](../NETWORK-ROUTING.md) · [Gesamtplan für Serververwaltung und Updates](15-Serververwaltung.md)

## Server Registry in Celestia Nova

**Architekturentscheidung, Umsetzung offen.** Der Inventar-Commit in der Auth-API wurde zurückgenommen. Die zentrale Wahl hängt derzeit noch von der Auth-API ab. Künftig führt Celestia Nova das dauerhafte Inventar mit Standorten, Netzen, Hosts, Schnittstellen und Diensten selbst. MeshCore dient ausschließlich innerhalb des Celestia-Verbunds der Registrierung, Wahl und Verteilung. Verwaltete Dienste sind keine zusätzlichen Mesh-Teilnehmer. Für den Wiederanlauf bei ausgefallener Auth-API braucht Celestia eigene Startadressen, Identitäten, einen dauerhaften Inventarstand und eine unabhängige Primary-Wahl.

1. Nur der gewählte Celestia-Primary fragt neue Informationen ab, prüft authentifizierte Meldungen und schreibt Änderungen. Die Server-ID bleibt stabil. Bei einem IP-Wechsel wird die bisherige Zuordnung aufgehoben, bevor ein anderer Dienst diese Adresse nutzen darf.
2. Der Primary verteilt den versionierten Stand über MeshCore an alle anderen Celestia-Instanzen. Jede hält eine lokale Lesekopie. Bei einer Lücke oder einem Neustart liefert der Primary den vollständigen Stand nach. Änderungen einer überholten Wahlperiode werden verworfen.
3. Der Load Balancer verteilt berechtigte Leseanfragen auf Instanzen mit bestätigter aktueller Revision. Eine zurückliegende Kopie wird erst nach dem Abgleich wieder zugelassen. Bei fehlender Aktualitätsbestätigung muss der letzte bekannte Stand als solcher erkennbar bleiben.
4. **Offline** erhält den Eintrag und den letzten Kontakt. **Kill Instance** ist eine ausdrückliche, autorisierte Stilllegung. Der Primary sperrt die Instanz, lässt sie vom zuständigen Host stoppen, entzieht ihre Berechtigungen und entfernt ihre Zuordnungen aus allen aktiven Listen. Solange der Host den Stopp nicht bestätigt, bleibt er als ausstehend vermerkt. Alte Meldungen dürfen die Instanz nicht wieder anlegen. Ein neuer Dienst auf derselben IP bleibt unberührt.

Die [Fleet Registry](13-Paketserver-und-Updates.md) soll dieselben dauerhaften IDs für Rollen und Versionen verwenden. Das Dashboard soll über die Auth-API nur die erlaubte Sicht auf die Server Registry erhalten.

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

Der [frühere Inventarvertrag](https://github.com/Epic-Nova/Auth-API/blob/7e438d8/docs/NETWORK-INVENTORY.md) dient als Referenz für Versionskonflikte, Netzgrenzen, VRFs, VLANs sowie die Prüfung doppelter Adressen. Der Endpunkt wurde mit dem Gegencommit entfernt.

Bis zur neuen Server Registry lässt sich die Vorschau mit einem geprüften Offline-Export testen. Die DNS-Vorschau ergänzt CNAMEs zum Gateway ohne private IP-Adressen oder Command-Ziele. Veröffentlichung, Änderungen am Gateway und Entfernung alter Einträge bleiben separate Schritte. Die Inventarrevision ist unabhängig von der DNS-Revision. Im [PostgreSQL-Profil](01-DNS.md) publiziert der DNS-Primary direkt in die Zonendatenbank. Ein Ausfall der Auth-API blockiert die Auflösung veröffentlichter Namen nicht.

**Noch offen** sind automatisierte Übernahme, Freigaben pro Gerät und Mandant, IP-Reservierungen, Suche und Filter sowie weitere NetBox-Funktionen für Geräte, VMs, Racks, Verkabelung, Strom und Provideranschlüsse.
