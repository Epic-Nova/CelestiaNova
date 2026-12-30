# Vom DNS-Eintrag zum passenden Gateway

[Projektübersicht](Zusammenfassung/UEBERSICHT.md) · [Client und Planer](CLIENT-MODI.md) · [Token und Rollen](NETWORK-ROUTING.md#token-und-gateway-pools) · [Abnahme](Done.md)

![Regionale Lastverteilung und Fehlerpfade](Abbildungen/regionales-routing.png)

[Skalierbare Grafik](Abbildungen/regionales-routing.svg)

## Was bei einer Anfrage passiert

1. **DNS wählt die Region.** Die optionale Regel `geoDNS` verwendet das längste passende Netz der anfragenden Resolver-IP. Eine frei mitgeschickte EDNS-Client-Subnet-Angabe beeinflusst die Entscheidung nicht. Der Betreiber legt die Präfixe und freigegebenen Ziele fest. Das ist keine automatische Ortung von Endgeräten.
2. **HAProxy wählt den Eingang.** Zwei aktive Rechner pro Region verteilen neue TCP-Verbindungen nach der Zahl offener Verbindungen. TLS 1.3 endet am Rust-Eingang. Ein bereits verbundener Client bleibt bis zum Verbindungsende am selben Eingang.
3. **ValveCore prüft das Budget.** Vor dem Auth-Aufruf prüft der Eingang Methode, Pfad, Quelladresse und Auslastung. Protokoll und Identität stammen von der TCP-Verbindung oder einem explizit zugelassenen HAProxy. Ein Client kann das Budget weder mit `X-Forwarded-For` noch mit wechselnden Queryparametern zurücksetzen.
4. **Die Auth-API bestimmt den erlaubten Zielbereich.** Der Rust-Eingang fragt über den privaten Verifier nach dem signaturgeprüften Kontext. Umgebung, Deployment und Shard begrenzen die Zielauswahl auch bei Überlast oder Ausfall. Fehlende Rechte bleiben eine Ablehnung. Bei einem bestätigten nativen Administratorzugang sind ausschließlich die zugelassenen API-Pfade am ersten Host und dessen Standardgruppe erreichbar. Der Zieldienst prüft die jeweilige Operation erneut.
5. **Der Rust-Pool wählt das Gateway.** Frische, freigegebene lokale Ziele haben Vorrang. Die Bewertung nutzt laufende Anfragen, Lastprognose, geglättete Antwortzeiten, Prüfzeiten und die gemeldete CPU-, Speicher- und Worker-Auslastung. Im [Beispiel](../Extensions/Orchestrators/CoreOrchestrator/Content/InfrastructureBoot/deploy/network/ingress-ha/gateway-regional.example.json) sind ab 75 Prozent Last oder 120 ms auch entfernte freie Ziele derselben Gruppe bevorzugt. Eine absichtliche Wartezeit bei der Geräteanmeldung soll die Latenzbewertung nicht verschlechtern.
6. **Updates ändern die verfügbaren Ziele.** Die Server Registry liefert geprüfte Revisionen. Neue Versionen erhalten erst nach erfolgreicher Prüfung Verkehr. Ein auslaufendes Ziel nimmt nach seiner Frist keine neuen Aufträge an. Steht der gemeinsame Workload-Speicher nicht bereit, kann das Gateway weiter unabhängige Anfragen bedienen. Schreibaufrufe werden bei unklarem Ausgang nicht automatisch wiederholt.

Der Primary koordiniert Lastgrenzen. Er verarbeitet keinen obligatorischen zusätzlichen Hop pro Anfrage. Alle zugelassenen Gateways können HTTP-Anfragen bearbeiten. Für lokale Workload-Dateien bleibt ein einziger Eigentümer nötig. [Gemeinsamer PostgreSQL-Betrieb](../Extensions/Services/Infrastructure/NovaGatewayService/Content/Workload/README.md) erlaubt mehreren Gateways den Zugriff auf denselben Zustand.

## ValveCore einstellen

[Regeln und Standardwerte](../Extensions/Core/ValveCore/README.md) · [Konfiguration](../Extensions/Core/ValveCore/ValveCore.json) · [Rust-Adapter](../Source/Rust/celestia-sdk/src/valve.rs)

`NovaLoadBalancerService` und `NovaGatewayService` deklarieren `valvecore` als Abhängigkeit. Die Modulregistrierung lädt den Dienst zuerst. Beim Start prüfen beide die benötigten Regeln. Eine fehlende Regel blockiert den Start. Im laufenden Betrieb liefert eine erschöpfte Regel `429` mit `Retry-After`, ein ausgefallener Anbieter `503`.

- **Anmeldung** erhält fünf Versuche als anfängliches Budget mit kontinuierlicher Erholung. Die sechste unmittelbar folgende Anfrage wartet. Lesezugriffe müssen dafür kein Budget abgeben.
- **Steuerung** verwendet eigene Regeln für `POST /gateway/v1/query` und `POST /gateway/v1/command`. `POST /gateway/v1/mesh/control` nutzt das Befehlsbudget. Export, Backup und Suche verwenden ein kleineres Budget. Unter hoher Last greift für schreibende oder aufwendige Anfragen zusätzlich eine zweite Regel. Die dynamische Parallelitätsgrenze schützt unabhängig davon die Worker.
- **Direktes öffentliches Gateway** verwendet die Quell-IP, bei IPv6 das /64-Netz. Haushalte oder Unternehmen hinter derselben NAT-Adresse teilen sich das Budget. Ein Neustart leert die lokalen Zähler. Das [gemeinsame Redis-Budget](../Source/Rust/ValveCluster/README.md) bleibt bei einem Neustart des Gateways erhalten. Es ist optional und muss an jedem öffentlichen Eingang desselben Verbunds aktiviert sein.
- **Privater Pool-Worker** wird mit dem [zusätzlichen Compose-Profil](../Extensions/Orchestrators/CoreOrchestrator/Content/InfrastructureBoot/deploy/gateway-pooled-worker.compose.yaml) aktiviert. Das Netzwerk darf nur vertrauenswürdige Rust-Eingänge zu diesem Port durchlassen. Dort gelten pro Kategorie übergreifende Schutzgrenzen, da der öffentliche Eingang die Clients bereits einzeln geprüft hat. Direkte öffentliche Listener behalten den Standardmodus.
- **HAProxy** sendet PROXY v1 vor TLS. In `trusted_proxies` die privaten Adressen der lokalen HAProxy-Knoten eintragen und den Port per Firewall beschränken. Die [Anleitung](../Extensions/Orchestrators/CoreOrchestrator/Content/InfrastructureBoot/deploy/network/ingress-ha/README.md) erklärt den direkten Betrieb und die lokale Zustandsprüfung.

Für den Mesh-Client auf einem bestehenden Auth-Server das neue [Auth-Schema](https://github.com/Epic-Nova/Auth-API/blob/fd61a081b018145959e2846ea034351b97ea23fe/docs/ECOSYSTEM.md) mit `php artisan nova:publish-api-schema` veröffentlichen. `network-admin.mesh.snapshot` stellt Netzwerkadministratoren eine lesende Ansicht mit ID, Zustand, Ablaufzeit und Wahlergebnis bereit. Dienstanmeldungen und deren Schreibrechte bleiben getrennt.

## Steuerung und gemeinsame Limits

[Diagramm der Bedienung](Abbildungen/client-steuerung.png) · [Primärdienst einrichten](../Extensions/Orchestrators/CoreOrchestrator/Content/InfrastructureBoot/deploy/celestia/MESH-CONTROL.md) · [Redis und ValveCore einrichten](../Source/Rust/ValveCluster/README.md)

Eine Änderung am Ziel erfordert den nativen Operator-Zugang. Der Rust-Eingang lässt dafür nur den Standardhost zu. Die private Verbindung zum Primary nutzt TLS 1.3 und ein Gateway-Clientzertifikat. Der Primary prüft Rolle und Freigabe je Ziel erneut, bevor er die Änderung übernimmt. Bei Zeitüberschreitung den Stand neu lesen. Ein bestätigter Auftrag wird nie automatisch wiederholt.

Bei aktiviertem gemeinsamem Budget prüft der öffentliche Eingang zuerst lokal und bucht dann über mTLS beim Redis-Writer. Bei Ausfall oder Zeitüberschreitung bleiben normale Anfragen mit `503` gesperrt. Der exakte Statusabruf ohne Token und Query bleibt möglich. Diese optionale Abhängigkeit vor dem Einsatz über große Entfernungen unter Last messen.

## Ausfall und private Portale

[Ausfallseite](Abbildungen/gateway-503.png) · [VPN-Hinweis](Abbildungen/gateway-vpn.png) · [Animation bei HTTP 503](Abbildungen/gateway-503.gif) · [Animation bei HTTP 403](Abbildungen/gateway-vpn.gif)

Beide Seiten verwenden das [Novaverse-Design](https://github.com/Epic-Nova/Novaverse-Website/blob/e673a6b8ce471f2f2c9e786529a02b0dbccc963d/DESIGN.md). Die Striche laufen bis zum betroffenen Verbindungsabschnitt. Ein Kreuz markiert den ausgefallenen Dienst, ein Schloss den privaten Zugang. Die Animation veranschaulicht den Weg der Anfrage. Sie löst keine neuen Verbindungsversuche aus. Die Schaltfläche oben rechts pausiert die Bewegung. Bei reduzierter Bewegung im Betriebssystem bleibt die Grafik von Anfang an ruhig.

Das [gemeinsame Rust-Modul](../Source/Rust/GatewayPages/README.md) enthält Logo, Schriften und CSS. Die Seiten brauchen weder JavaScript noch Zugriff auf das CDN oder die Website. **Erneut versuchen** wiederholt den aktuellen Browseraufruf. **VPN-Profil abrufen** führt zum konfigurierten Portal. Die GIFs sind Aufzeichnungen mit Testadressen.

| Fall | Antwort |
| --- | --- |
| Browser fordert HTML an und der Dienst antwortet mit 502 bis 504 oder ist nicht erreichbar | Dunkle Fehlerseite mit `REF_GTW`, HTTP 503, Zeitpunkt, Anfrage-ID und Wiederholungsfrist |
| Maschinenzugriff | HTTP-Fehlerstatus und bei Gateway-Ausfällen `X-Nova-Error: REF_GTW`, keine HTML-Umschreibung |
| Öffentlicher Aufruf eines konfigurierten privaten Portals | HTTP 403, `vpn_profile_required` und im Browser ein fester HTTPS-Link zum Profil im Portal |

Beispiel für den öffentlichen Rust-Eingang in `NOVA_INGRESS_VPN_PORTALS` oder für ein direktes Gateway in `GATEWAY_VPN_PORTALS`

```json
{"mail.example.test":"https://portal.example.test/vpn/mail"}
```

Den echten Portalpfad erst nach Freigabe des Downloads einsetzen. Der öffentliche Host muss als TLS-Name im Zertifikat, in der HAProxy-SNI-Liste und in `hosts` stehen. Er darf beim Rust-Eingang keiner Backend-Gruppe angehören. Im VPN verweist privates DNS auf den separaten HTTPS-Dienst. Die öffentliche Seite kann keine lokal installierten Profile erkennen. Sie zeigt die Zugangsvoraussetzung an und gibt keinen privaten Schlüssel aus. Die [Dashboard-Integration](Zusammenfassung/04-Dashboard.md#keyforge-katalog-und-vpn-downloads) bleibt separat.

## Regionen einrichten

| Schritt | Anleitung | Grenze |
| --- | --- | --- |
| Öffentliche und private Zonen aus dem Inventar erzeugen | [Domainvorlagen](../Extensions/Orchestrators/Networking/CoreDNSOrchestrator/Content/Presets/README.md) | Erst prüfen, dann am DNS-Primary anwenden |
| GeoDNS oder kontrolliertes Anycast einrichten | [Regionen und Health-Leases](../Extensions/Orchestrators/CoreOrchestrator/Content/InfrastructureBoot/deploy/network/ingress-ha/REGIONS.md) | Keine öffentlichen Routen im Labor |
| Vorbereitete Gateways zuschalten | [Regionale Reserve](../Extensions/Orchestrators/CoreOrchestrator/Content/InfrastructureBoot/deploy/network/ingress-ha/autoscale/README.md) | Steuert bereits gestartete Kapazität. Fehlende oder alte Messwerte sperren Änderungen |
| Optional IPv4/TCP 443 auf derselben Ethernet-Strecke verteilen | [eBPF/XDP](../Extensions/Orchestrators/CoreOrchestrator/Content/InfrastructureBoot/deploy/network/ingress-ha/xdp/README.md) | Kernel-Test in QEMU. Vor Aktivierung Treiber, MTU, Routing, Rückweg und Ausfall auf echter Hardware prüfen |

Die [GeoDNS-Regeln](../Extensions/Orchestrators/Networking/CoreDNSOrchestrator/Content/Plugins/geo.go) filtern die Antwort nach dem gemeinsamen Redis-Cache. Nur gesunde, freigegebene A- oder AAAA-Ziele dürfen erscheinen. Ohne passende lokale Region kommen andere freigegebene Ziele infrage. Fehlt für alle Ziele ein gültiger Nachweis, antwortet der Server mit `SERVFAIL`. Bereits an externe Resolver verteilte Antworten können bis zum TTL-Ablauf weiterwirken. Signierte Antwortsätze dürfen nicht nachträglich verändert werden.

Beim Wechsel der GeoDNS-Regeln zuerst alle Leser auf `pg1-geo2` bringen und die bisherigen Cache-Laufzeiten abwarten. Wenn die lokale Regel zur neuen PostgreSQL-Revision nicht passt, erhalten Anfragen ohne Cache-Treffer in dieser Zone `SERVFAIL`. Der [Ablauf für den DNS-Primary und die Replikas](../Extensions/Orchestrators/Networking/CoreDNSOrchestrator/Content/Plugins/README.md#postgresql-policy-rollout) beschreibt Veröffentlichung und Prüfung der einzelnen Listener.

## Vor der Freigabe

Mit echten regionalen Latenzen sowie mehreren NAT- und IPv6-Netzen die Verteilung von p95 und p99, 429-Antworten, 5xx-Fehlern und freier Kapazität messen. Erst danach Limits und Ausweichschwellen ändern. Jeweils einen Eingang aus der Verteilung nehmen, dessen Konfiguration aktualisieren, erneut prüfen und wieder zulassen. Bei Problemen die letzte geprüfte Konfiguration und den vorherigen Release wiederherstellen.
