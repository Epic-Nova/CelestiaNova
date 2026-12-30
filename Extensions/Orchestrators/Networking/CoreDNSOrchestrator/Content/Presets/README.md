# Domainvorlagen für öffentliche und private Zonen

Der [Generator](domain_presets.py) erzeugt aus einem freigegebenen Inventar zwei getrennte CoreDNS-Pläne. Die [Vorlage](domains.example.json) enthält absichtlich keine IP-Adressen. Alle Ziele müssen dem Betreiber gehören oder von ihm bestätigt sein. Die Vorschau verändert weder DNS noch Registrar, Routing oder Zertifikate.

| Sicht | Zonen und Ziele |
| --- | --- |
| Öffentlich, First Party | `epicnova.net` mit `www` und `portal`. Die eigenständige Zone `employee.epicnova.net` erhält eine Website. In `api.epicnova.net` verweist `auth` per CNAME auf `gateway.api.epicnova.net`. |
| Öffentlich, Second Party | `simsalabim.studio` und `auroradreams.studio` haben jeweils eigene Zonen und Website-Adressen. |
| Öffentlich, Third Party | `frafdochtom.de`, `slow-motion-dogs.de` und `floetztalspitze.de` haben jeweils eigene Zonen. Die letzten beiden verwenden dieselbe Liste von A- und AAAA-Adressen aus `slow-motion-dogs.de`. Die Webanwendung braucht trotzdem zwei Hostnamen und passende Zertifikate. |
| Intern, nur im privaten Netz | Die private Sicht von `epicnova.net` enthält die Zonen `api`, `employee` und zusätzlich `network.epicnova.net`. Dort liegen `gtw1`, weitere nummerierte Gateways, `database`, `redis`, `rabbitmq`, `mlsrv1`, weitere nummerierte Mailserver, `dns`, `dns2` und `vpn`. So zeigen beispielsweise `gtw1.epicnova.net` und `gtw1.network.epicnova.net` intern auf dieselbe private Adresse. |

## Inventar vorbereiten

1. Die Vorlage außerhalb des Pakets in ein privates Verzeichnis kopieren. Die Datei enthält ein JSON-Objekt mit Version 1 und maximal 64 KiB. Für den Linux-CLI-Aufruf muss sie dem aktuellen Konto gehören, ohne Links und ohne Gruppen- oder Fremdrechte.
2. In `public.nameservers` zwei verschiedene Nameserver mit getrennten IP-Adressen eintragen. Der Primary heißt `mirai`. Der zweite Name kann angepasst werden. Öffentliche Adressen müssen global routbare, kanonische IP-Literale sein. Je Feld sind 1 bis 16 eindeutige IPv4- oder IPv6-Adressen möglich. Auch `first_party`, `second_party` und `third_party` ausfüllen. Die zusätzliche Angabe eines eigenen Ziels für `floetztalspitze.de` wird abgewiesen.
3. In `public.mail` nur bereits erreichbare Mailserver als `mlsrv1`, `mlsrv2` und weitere nummerierte Einträge mit ihren öffentlichen Adressen angeben. Daraus entstehen direkte A- oder AAAA-Ziele und MX für `epicnova.net` mit Priorität 10, 20 usw. Ein leeres Objekt erzeugt keine MX-Einträge. SPF, DKIM, DMARC, PTR und weitere kundenspezifische Einträge vor der Veröffentlichung aus dem tatsächlichen Mailbetrieb ergänzen.
4. Über `public.children` können weitere eigene Zonen mit Website unter einem der registrierten Hauptnamen entstehen. Der Schlüssel ist etwa `web.simsalabim.studio`, der Wert eine Liste freigegebener Adressen. Die Elternzone erhält NS-Delegation und Glue für beide im Kind liegenden Nameserver. Die Kindzone enthält dieselben Adressen, eigene SOA und NS sowie ihre Website. Die erste Apex-NS und die SOA ergänzt der C++-Renderer. Für unabhängige Hauptdomains die beiden Nameserver unter `epicnova.net` beim Registrar hinterlegen. Dort für `epicnova.net` auch die benötigten Glue-Adressen eintragen.
5. Nur für die private Sicht `internal.nameservers` und `internal.hosts` mit IPv4 aus RFC 1918 oder IPv6 aus ULA füllen. Die privaten DNS-Adressen werden aus den Nameservern übernommen. Die zusätzliche interne Angabe eines `mlsrvN` überschreibt im privaten DNS seine öffentliche Adresse für **alle** Protokolle. Wenn der VPN-Endpunkt nur das Webpanel anbietet, die interne Sicht auf die dafür vorgesehenen Geräte begrenzen und die Mailzustellung separat prüfen. Die [privaten Resolver](../Private/README.md) müssen widerspruchsfrei konfiguriert sein.

## Vorschau mit Celestia Nova

Aus der Paketwurzel unter Linux mit installiertem `/usr/bin/python3` und ausgeliefertem Ordner `Content/Presets` starten. Einmalig eine Arbeitskopie anlegen und die Adressen aus dem eigenen Inventar einsetzen.

```bash
umask 077
presets=Extensions/Orchestrators/Networking/CoreDNSOrchestrator/Content/Presets
install -d -m 0700 "$HOME/celestia-domains"
inventory="$HOME/celestia-domains/domains.json"
install -m 0600 "$presets/domains.example.json" "$inventory"
```

Danach beide Pläne prüfen. Der C++-Aufruf übergibt das Inventar über einen anonymen Dateideskriptor und validiert die erzeugte Spezifikation erneut im CoreDNS-Parser.

```bash
set -eo pipefail
for view in public internal; do
  plan="$HOME/celestia-domains/$view.json"
  ./bin/CelestiaNova --load-extension corednsorchestrator --run-once \
    --coredns-preset "$inventory" --coredns-view "$view" |
    sed -n '/^{/p' | jq -e 'select(.schema_version == 1 and (.zones | length > 0))' > "$plan"
  ./bin/CelestiaNova --load-extension corednsorchestrator --run-once --coredns-plan "$plan"
done
```

Ohne CLI erzeugt `python3 -IB "$presets/domain_presets.py" "$inventory" --view public` denselben Entwurf als JSON. Für Tests darf das Inventar zusätzlich `"lab": true` enthalten. Dann akzeptiert die öffentliche Sicht ausschließlich reservierte Dokumentationsnetze. Die private Sicht behält die Prüfung auf private Adressen.

## Veröffentlichung

- Die Entwürfe binden ausschließlich an Loopback, öffentlich auf Port 10553 und intern auf 10554. Zwei getrennte Laufzeitverzeichnisse, Datenbankkataloge, Redis-Namensräume und Zugriffskontrollen verwenden. Der private Plan darf niemals an einen öffentlichen Listener oder in den öffentlichen Katalog gelangen.
- Vor der Übernahme die vorhandene Revision exportieren und alle zusätzlich verwalteten Zonen, Records und Betriebsoptionen abgleichen. Eine komplette Spezifikation ersetzt den Zonenbestand. Bei GeoDNS gehört die Richtlinie in dieser Vorlage in die Zone `api.epicnova.net` mit dem relativen Namen `gateway`. Der volle Hostname bleibt `gateway.api.epicnova.net`.
- Veröffentlichung nur nach Prüfung am zuständigen [PostgreSQL-Primary](../POSTGRES.md) mit der erwarteten Revision. Für einen isolierten Dateibetrieb gilt die [lokale Anleitung](../README.md). Die Auswahl der Party bestimmt hier nur die Zonenvorlage. Netzgrenzen, Zertifikate und Webhosting-Berechtigungen müssen separat eingerichtet werden.

## Tests

Aus diesem Ordner starten. Der zweite Befehl erzeugt ausschließlich temporäre Testzonen auf Loopback. Optional den absoluten Pfad zum gebauten Celestia-Programm als viertes Argument ergänzen, um auch den CLI-Adapter zu prüfen.

```sh
python3 -B -m unittest -v test_presets
python3 -B test_presets.py "$COREDNS_PLAN_TEST_HOST" "$COREDNS" "$DIG"
```
