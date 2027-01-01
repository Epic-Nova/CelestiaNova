# Owner-Portal und Zugänge aktualisieren

**Aktuelles Paket für den Mac** · [Owner-Update 2.0.7 mit VPN-Geräteliste und Installationsskripten im Team-Dashboard](OWNER-UPDATE-2.0.7.md). Bei Verwendung des Pakets entfällt der manuelle Updateablauf unten.

Für eine bestehende Ubuntu-22.04-Installation von Epic Nova. **Zuerst das Portal aktualisieren, dann Auth.** Das alte Portal fragt 50 Operationen pro Seite ab. Mit dem erweiterten Menü kann die erste Antwort das Gateway-Limit von 64 KiB überschreiten. Das neue Portal fragt 20 ab.

## Manueller Ablauf für einzelne Komponenten

Verbinde das ursprüngliche Owner-VPN, stecke den registrierten YubiKey ein und halte die Provider-Konsole bereit. Verwende den bisherigen Arbeitsordner `~/.celestia-owner` und Git-Lesezugriff auf die festgelegten Revisionen. Plane ein Wartungsfenster ein. Pausiere Schreibzugriffe und Inbox-Jobs und prüfe eine gemeinsame, wiederherstellbare Sicherung von MariaDB, Owner-Verzeichnis, Client-Zugangsdaten, KeyForge- und Laravel-Schlüsseln.

Führe die Befehle einzeln aus. Bei einem Fehler anhalten. Der Aufruf von `upgrade_auth.py` ohne Option prüft die bestehende Konfiguration.

```sh
cd ~/Documents/CelestiaNova
git switch feature/mail-dns-keyforge
git pull --ff-only
cd Extensions/Orchestrators/CoreOrchestrator/Content/InfrastructureBoot/scripts
python3 upgrade_auth.py
python3 upgrade_portal.py
python3 upgrade_auth.py --apply
python3 upgrade_auth.py --check-menus
python3 upgrade_novaverse.py --apply
python3 upgrade_novaverse.py --check
python3 upgrade_controls.py --management
python3 repair_portal.py --check-services
```

Die Teamfreigaben von NovaVerse bleiben erhalten. Prüfe [Anmeldung](https://epicnova.net/login), bestehende Tickets mit einem berechtigten Konto und die Operator-Freigabe im [Portal](https://dashboard.network.epicnova.net/network/). Danach Schreibzugriffe und Jobs wieder aufnehmen. Ein Container-Rollback lässt abgeschlossene Datenbankmigrationen bestehen. Siehe [NovaVerse-Wiederherstellung][site] und [Primary-Reparatur][controls].

## Auth-Rechte gezielt vergeben

`--check-menus` zeigt veröffentlichte Bereiche und Rechte des aktivierten ersten Owners. Netzwerkadministration allein schaltet die Kontoverwaltung nicht frei. Prüfe vor jeder Änderung, wer dieses Konto kontrolliert. **Jede Zeile ist eine eigenständige, optionale Freigabe.**

| Befehl auf dem Mac | Auswirkung auf den ersten Owner |
| --- | --- |
| `python3 upgrade_auth.py --grant-owner-admin` | **Plattformweite Administration** einschließlich Konten, Einladungen, Rollen und OAuth-Clients. Das Recht reicht über das eigene Netzwerk hinaus. |
| `python3 upgrade_auth.py --grant-owner-sessions` | Erfordert Plattformadministration. Gewährt `Auth.Session.Manage` zum Prüfen und Widerrufen von Sitzungen. |
| `python3 upgrade_auth.py --grant-owner-data` | Erfordert Plattformadministration. Gewährt `TrustedApplicationsOnly` und `AttachableData.Manage` für die allgemeine Datenverwaltung. Der Teamzugang zur Inbox bleibt separat. |

Nach jeder Freigabe `python3 upgrade_auth.py --check-menus` wiederholen, vollständig abmelden und erneut anmelden. Unter [APIs → Auth API](https://dashboard.network.epicnova.net/network/auth/) erscheinen die erlaubten Editoren. Die [API Registry](https://dashboard.network.epicnova.net/network/registry/) liegt unter **Network management** und erfordert Netzwerkadministration.

## Konten, API Registry und OAuth

Unter [Auth API → Roles](https://dashboard.network.epicnova.net/network/auth/?section=roles) Rollen und Rechte prüfen. **Invitations** erstellt eine Vorregistrierung für eine E-Mail-Adresse mit den ausgewählten Rollen. Den zehnstelligen Code innerhalb der Anzeigezeit von 60 Sekunden sicher übernehmen und dem verifizierten Empfänger separat übergeben. Er verfällt nach 30 Minuten oder fünf Fehlversuchen. Nach der Aktivierung übernimmt der Passwort-Provider. Der separate Provider ist im Auth-Build enthalten. Die Reservierung des ersten Owners bleibt ein eigener Vorgang.

Den technischen Request-Client über **Network management → API Registry** öffnen. API und Operation wählen oder unter Auth API einen Ablauf starten.

- **Nova ID sign-in** zeigt die Anmeldemaske und die bereinigten Anfragen und Antworten nebeneinander. Die E-Mail ist sichtbar. Den Test mit einem dafür bestimmten Konto durchführen. Die aktive Portal-Sitzung bleibt bestehen.
- **Find account & roles** übernimmt die Konto-ID aus der ersten Antwort. Den zweiten Aufruf vor dem Senden prüfen.
- [OAuth consent](https://dashboard.network.epicnova.net/network/registry/?api=auth-api&bundle=oauth-access) zeigt den gleichen Editor wie [Settings → OAuth access](https://dashboard.network.epicnova.net/network/grants/). Die Auth API stellt die Zonen **Network** und **Personal**, die Ressourcen und die passenden [74 Scope- und Berechtigungspaare][grants] bereit. Die Definitionen allein erteilen keine Rechte. Organisationen sind für eine spätere Erweiterung vorgesehen.

**Im Testclient kann eine Bestätigung echte Rechte für bis zu 24 Stunden erteilen.** Das erforderliche Konto-Token ausschließlich in das geschützte Eingabefeld eintragen. Prüfe Client, Zone, Ressourcen und Aktionen. Bestätige mit einer frischen Nova-ID-Anmeldung und gegebenenfalls dem eingerichteten zweiten Faktor. Freigaben nach einem Test unter **Connected applications** widerrufen. Jeder Zieldienst muss beim Zugriff die Freigabe mit `OAuthGrantAccess::allows` oder einer gleichwertigen serverseitigen Prüfung auswerten. Die bestehenden Dienste sind noch nicht alle daran angebunden.

## Status und erstes Konto

Beim Update werden die getrennten Serverprofile für Auth und Storage sowie die Statuseinträge für Auth, Gateway und Storage ergänzt. Eigene Statuswerte und die Zuordnung zum ersten aktivierten Installationskonto bleiben erhalten. Konflikte mit vorhandenen Profilen müssen vor der Installation geklärt werden.

1. Prüfe unter **Settings → OAuth clients** den Eintrag **Epic Nova Auth API status reporter**. Er gehört ausschließlich dem ersten aktivierten Installationskonto. Sein Token gilt 60 Sekunden für `nova.probes.read`. Er erbt keine Adminrechte. Deaktivieren stoppt die Messung. Ein erneutes Update aktiviert ihn nicht wieder.
2. Unter [Status → Auth API → Endpoint timing](https://dashboard.network.epicnova.net/network/status/services/auth-api/) **Recommended** für sechs Prüfungen, **All safe endpoints** für alle zwölf freigegebenen GET-Prüfungen oder **Choose endpoints** für die eigene Auswahl wählen. **Save checks** übernimmt die Änderung ab der nächsten Runde. Die Prüfung umfasst keine Schreiboperationen oder Anmeldeversuche mit Benutzerpasswörtern.
3. Nach etwa 30 Sekunden die Seite aktualisieren. Die Millisekunden sind das arithmetische Mittel erfolgreicher Aufrufe im Auth-Container. Fehler zählen separat zur Verfügbarkeit. Der Reporter verwirft die Antwortinhalte. Ab 90 Sekunden ohne neue Messung ist der letzte Wert veraltet. Die Werte enthalten weder den Weg vom Mac noch die öffentliche Gateway-Latenz. Storage und Gateway benötigen eigene Messungen.

Bei ausbleibenden Messungen zuerst das aktivierte Hauptkonto und die Rolle für die Statusbearbeitung kontrollieren. Auf dem Host `sudo docker exec cn-owner-auth-api tail -n 10 /tmp/auth-status-reporter.log` nutzen. Für die Auth-Prozesse ist ein gemeinsamer Cache erforderlich. Die Datei `/etc/celestia-owner/status-client.json` gehört in die geschützte Sicherung. Sie enthält Zugangsdaten.

## Dienste und Storage

**Websites** verknüpft freigegebene Plandomains und Projektseiten mit ihren Diensten. **Live services** zeigt Container, Paketstand, Zugangsart und die verfügbaren Einstellungen, einschließlich KeyForge bei dafür vorgesehenen Anwendungen. Der **Service planner** lädt das Inventar und speichert lokale JSON-Entwürfe. Änderungen an den Pfeilen schalten keinen Verkehr um.

Die Storage API verwaltet Anwendungs- und Spielerdaten. Der Paketdienst bleibt für Pakete verantwortlich, das CDN für die Auslieferung. Das separate [Storage-VPN](STORAGE-VPN.md) ist optional. Erst nach geprüfter Installation und Registrierung wechselt die Anzeige von **Planned** zu **Configured**. Das Profil `storage` bündelt den privaten Zugang. Öffentlich vorgesehen sind drei authentifizierte Storage-Routen und ausschließlich GET und HEAD für öffentliche CDN-Objekte über HTTPS. Die Paketverwaltung bleibt privat.

## WireGuard für ein Gerät

1. Prüfe mit `python3 enable_vpn.py --check` den Worker und die Owner-Rechte. Bei fehlender oder veralteter Installation `python3 enable_vpn.py` ausführen und erneut prüfen. Bei einem Defekt zuerst die Ursache klären. Für das Geräte-VPN müssen UDP 51821 beim Provider erreichbar und `10.77.241.0/24` frei sein. Fehlt dem ersten Owner ein Authenticator, ermöglicht `python3 enable_vpn.py --enroll` die erstmalige Einrichtung.
2. Für neue Konten unter **Auth API → Invitations** nur die benötigten Rollen vergeben. Den einmaligen Code vertraulich übergeben. Die eingeladene Person aktiviert ihr Konto vor dem VPN-Zugang auf [NovaVerse](https://epicnova.net/login#activate). Die Erstaktivierung des Installations-Owners bleibt im Portal.
3. Operator-Zugriff bestätigen und [VPN → New VPN profile](https://dashboard.network.epicnova.net/network/control/vpn/) öffnen. **My account** oder **Another account** wählen. Für ein anderes aktives Konto die verifizierte Hauptadresse oder Konto-UUID eingeben. Gerätenamen und einen frischen sechsstelligen TOTP **des ausstellenden Operators** verwenden.
4. Zuordnung prüfen und die einmalige `.conf` verschlüsselt über einen separaten Kanal übergeben. Nach dem Import Übertragungskopien löschen. Bei Verlust **Revoke device** wählen. Der Tunnel führt zum Dashboard, SSH und Stalwart-Administration bleiben dem Owner-VPN vorbehalten. [VPN-Details][vpn]

## Stalwart und Maildomains

`python3 enable_mail.py` richtet die private Adminseite ein. Verwende für `mlsrv1.epicnova.net` im Owner-VPN die Adresse `10.77.240.1`. Optional bietet `python3 enable_mail.py --configure-mac` einen lokalen Hosts-Eintrag an, der auch Mailprogramme betrifft. Prüfe DNS und HTTPS mit `python3 enable_mail.py --check`.

[Mail](https://dashboard.network.epicnova.net/network/control/mail/) zeigt die freigegebenen Plandomains und bis zu 32 zusätzliche Domains. Für eine eigene Domain etwa `python3 enable_mail.py --allow-domain example.org` mit dem tatsächlichen Namen ausführen. Ansicht aktualisieren, Domain und Postfach anlegen und das einmalige Passwort sicher speichern. `python3 enable_mail.py --remove-domain example.org` entfernt nur die Zusatzfreigabe. Plandomains, Postfächer und DNS bleiben erhalten. Den [NovaVerse-Versand][smtp] separat aktivieren.

## Cloudflare, CoreDNS und öffentlicher VPN-Hinweis

**Die Zone `epicnova.net` und ihre Nameserver beim Registrar bleiben bei Cloudflare.** Bei bestehendem DNS-Broker erhält `python3 enable_dns.py --upgrade` die Freigaben. Zur Ersteinrichtung siehe [DNS-Broker][dns]. Einträge im CoreDNS-Katalog wechseln keine Delegation.

| Name bei Cloudflare | Typ und Ziel | Voraussetzung |
| --- | --- | --- |
| `mirai` | A → öffentliche IPv4 des DNS-Servers, DNS only | Autoritativer DNS-Dienst für die geplante Unterzone |
| `dashboard.network` | A → öffentliche IPv4 des Owners, DNS only | Öffentlichen 403-Hinweis zuerst testen. Kein AAAA für diesen IPv4-Listener. |
| `lab` | NS → `mirai.epicnova.net.` | Erst nach erfolgreichen externen Tests der Unterzone |

Richte `lab.epicnova.net` mit SOA, NS und benötigten Records in CoreDNS ein. Prüfe von außerhalb des VPN über UDP und TCP auf Port 53. Alle vier Antworten müssen `NOERROR`, das Flag `aa` und den passenden SOA- bzw. NS-Eintrag enthalten. Erst danach den NS-Eintrag für `lab` bei Cloudflare setzen und mit `dig +trace lab.epicnova.net SOA` prüfen.

```sh
for typ in SOA NS; do
  dig @mirai.epicnova.net lab.epicnova.net "$typ" +norecurse +notcp +ignore
  dig @mirai.epicnova.net lab.epicnova.net "$typ" +norecurse +tcp
done
```

Solange Cloudflare DNS-01 für `_acme-challenge.dashboard.network.epicnova.net` bedient, **`network` nicht delegieren**. Für den [öffentlichen VPN-Hinweis][notice] auf dem Mac `python3 cloudflare_tls.py --dashboard` mit einem eigenen Cloudflare-Token für Zone Read und DNS Edit ausführen. Token nur verdeckt eingeben. Vor Veröffentlichung von `dashboard.network` extern prüfen. Ersetze die Beispiel-IP durch die öffentliche IPv4 des Owners.

```sh
PUBLIC_IPV4=192.0.2.10
name=dashboard.network.epicnova.net
curl -sS --noproxy '*' --resolve "$name:443:$PUBLIC_IPV4" -D - -o /dev/null "https://$name/network/control/"
```

Erwartet werden gültiges öffentliches TLS, HTTP 403 und `X-Nova-Error: vpn_profile_required`. Im VPN muss derselbe Name privat auf `10.77.240.1` zeigen und das echte Portal öffnen. Erst dann den öffentlichen A-Eintrag direkt bei Cloudflare setzen und den externen Test ohne `--resolve` wiederholen.

[site]: ../Extensions/Orchestrators/CoreOrchestrator/Content/InfrastructureBoot/scripts/OWNER-NOVAVERSE.md
[controls]: ../Extensions/Orchestrators/CoreOrchestrator/Content/InfrastructureBoot/scripts/OWNER-CONTROLS.md#retry-after-a-management-socket-failure
[vpn]: ../Extensions/Orchestrators/CoreOrchestrator/Content/InfrastructureBoot/scripts/OWNER-VPN.md
[smtp]: ../Extensions/Orchestrators/CoreOrchestrator/Content/InfrastructureBoot/scripts/OWNER-SUBMISSION.md
[dns]: ../Extensions/Orchestrators/CoreOrchestrator/Content/InfrastructureBoot/scripts/OWNER-DNS.md
[notice]: ../Extensions/Orchestrators/CoreOrchestrator/Content/InfrastructureBoot/scripts/OWNER-DASHBOARD-NOTICE.md

[grants]: https://github.com/Epic-Nova/Auth-API/blob/feature/gateway-token-context/docs/OAUTH-GRANTS.md
