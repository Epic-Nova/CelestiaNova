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
3. In `public.mail` nur bereits erreichbare Mailserver als `mlsrv1`, `mlsrv2` und weitere nummerierte Einträge mit ihren öffentlichen Adressen angeben. Daraus entstehen direkte A- oder AAAA-Ziele und MX für `epicnova.net` mit Priorität 10, 20 usw. Jede IP erhält genau ein PTR-Ziel für den Netzbetreiber. Ein leeres Objekt erzeugt keine MX-Einträge. Das ist keine ausdrückliche Ablehnung von Mail per Null-MX.
4. Über `public.children` können weitere eigene Zonen mit Website unter einem der registrierten Hauptnamen entstehen. Der Schlüssel ist etwa `web.simsalabim.studio`, der Wert eine Liste freigegebener Adressen. Die Elternzone erhält NS-Delegation und Glue für beide im Kind liegenden Nameserver. Die Kindzone enthält dieselben Adressen, eigene SOA und NS sowie ihre Website. Die erste Apex-NS und die SOA ergänzt der C++-Renderer. Für unabhängige Hauptdomains die beiden Nameserver unter `epicnova.net` beim Registrar hinterlegen. Dort für `epicnova.net` auch die benötigten Glue-Adressen eintragen.
5. Nur für die private Sicht `internal.nameservers` und `internal.hosts` mit IPv4 aus RFC 1918 oder IPv6 aus ULA füllen. Die privaten DNS-Adressen werden aus den Nameservern übernommen. Die zusätzliche interne Angabe eines `mlsrvN` überschreibt im privaten DNS seine öffentliche Adresse für **alle** Protokolle. Wenn der VPN-Endpunkt nur das Webpanel anbietet, die interne Sicht auf die dafür vorgesehenen Geräte begrenzen und die Mailzustellung separat prüfen. Die [privaten Resolver](../Private/README.md) müssen widerspruchsfrei konfiguriert sein.

## Vorschau mit Celestia Nova

Aus der Paketwurzel unter Linux mit installiertem `/usr/bin/python3` und ausgeliefertem Ordner `Content/Presets` starten. Einmalig eine Arbeitskopie anlegen und die Adressen aus dem eigenen Inventar einsetzen.

```bash
umask 077
presets=Extensions/Orchestrators/Networking/CoreDNSOrchestrator/Content/Presets
install -d -m 0700 "$HOME/celestia-domains"
work="$HOME/celestia-domains"
inventory="$work/domains.json"
test -e "$inventory" || install -m 0600 "$presets/domains.example.json" "$inventory"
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

## Dienste und Mailrichtlinien aus dem Inventar

Für zusätzliche Namen wie `status.api.epicnova.net` unter `public.api_aliases` die Liste `["status"]` eintragen. Das ergibt einen CNAME zum Gateway. Die passenden Gateway-Routen und Zertifikate müssen bereitstehen. Für einzelne Dienste unter `public.services` oder `internal.services` eine Liste nach folgendem Muster verwenden. Der öffentliche Plan verarbeitet nur öffentliche Dienstadressen. Der private Plan ergänzt die internen Einträge. Das Beispiel ergibt intern `console.dev.boot.alpha.epicnova.net`. Bei einem an eine andere Zone delegierten Deployment-Namen bricht die Erzeugung ab.

```json
[{"server_id":"console","environment":"dev","host_id":"boot","deployment":"alpha","addresses":["10.0.1.40"]}]
```

Mailrichtlinien in `public.mail_policy` pro freigegebener Domain ergänzen. Das Beispiel ist bis zur Eingabe eines echten öffentlichen Schlüssels ungültig.

```json
{
  "epicnova.net": {
    "dmarc": "none",
    "dkim": {"mail1": {"algorithm": "ed25519", "public_key": "<base64>"}},
    "services": ["imaps", "submission"]
  }
}
```

- Die Richtlinie unterstützt die sechs registrierten Domains und `employee.epicnova.net`. Für jede ausgewählte Domain werden die konfigurierten Mailserver als MX, SPF `v=spf1 mx -all`, DKIM, DMARC und die gewählten SRV-Records erzeugt. Das SPF-Modell setzt voraus, dass ausschließlich diese Server senden. Bei anderen Versendern vor Veröffentlichung einen eigenen SPF-Record im geprüften Plan verwenden. Bei aktivierter Richtlinie sind höchstens zehn MX-Ziele erlaubt.
- Die Selector-Namen und die öffentlichen Schlüssel aus der tatsächlich aktiven Mailkonfiguration übernehmen. Für Ed25519 die 32 öffentlichen Bytes als Base64 angeben, für RSA einen öffentlichen DER-Schlüssel im Format SubjectPublicKeyInfo mit 2048 bis 4096 Bit als Base64. RSA-Prüfung benötigt `python3-cryptography`. Bis zu acht Selektoren lassen sich während einer Rotation parallel betreiben. Private Schlüssel gehören ausschließlich in die Schlüsselverwaltung. Eine echte, gültig signierte Testmail vor Freigabe prüfen.
- DMARC zuerst mit `none` prüfen. `quarantine` und `reject` erst nach bestätigter Ausrichtung setzen. Nur aktivierte öffentliche Listener in `services` nennen. Verfügbar sind `imaps` (993), `submission` (587), `submissions` (465) und `jmap` (443). Das private Management-Panel bleibt davon unabhängig.

## Registrar und Reverse DNS prüfen

Aus dem Inventar erzeugt der Generator eine separate Übergabe für die externen Nameserver-Delegationen, die Glue-Adressen unter `epicnova.net` und die PTR-Einträge der Mail-IP-Adressen. Die tatsächliche Veröffentlichung erfolgt beim Registrar beziehungsweise beim Adressprovider. Anschließend die DNS-Antworten prüfen.

```sh
python3 -IB "$presets/domain_presets.py" "$inventory" --external > "$work/registrar.json"
python3 -IB "$presets/domain_presets.py" "$inventory" --verify "$work/dns-check.json"
```

Die Datei `dns-check.json` enthält `port` (normalerweise 53), `resolver` als IP eines vertrauenswürdigen rekursiven Resolvers und `parents` als Objekt mit je einer IP des zuständigen übergeordneten Nameservers für jeden der sechs Schlüssel aus `registrar`. Die Prüfung verwendet `dig` über TCP. Sie vergleicht die Delegation im Authority-Abschnitt und die vollständigen Glue-Adressen, fragt die PTR-Ziele ab und prüft die jeweilige Vorwärtsauflösung zurück zur IP. Bei Fehler endet der Befehl mit Status 2. Nur `--verify` führt diese Abfragen aus. Im Labormodus sind dafür ausschließlich Loopback-Adressen zulässig. Die Prüfung deckt die ausgewählten Server ab. Replikation bei weiteren Nameservern, DNSSEC und weltweite Erreichbarkeit separat prüfen.

## Veröffentlichung

- Die Entwürfe binden ausschließlich an Loopback, öffentlich auf Port 10553 und intern auf 10554. Zwei getrennte Laufzeitverzeichnisse, Datenbankkataloge, Redis-Namensräume und Zugriffskontrollen verwenden. Der private Plan darf niemals an einen öffentlichen Listener oder in den öffentlichen Katalog gelangen.
- Vor der Übernahme die vorhandene Revision exportieren und alle zusätzlich verwalteten Zonen, Records und Betriebsoptionen abgleichen. Eine komplette Spezifikation ersetzt den Zonenbestand. Bei GeoDNS gehört die Richtlinie in dieser Vorlage in die Zone `api.epicnova.net` mit dem relativen Namen `gateway`. Der volle Hostname bleibt `gateway.api.epicnova.net`.
- Veröffentlichung nur nach Prüfung am zuständigen [PostgreSQL-Primary](../POSTGRES.md) mit der erwarteten Revision. Für einen isolierten Dateibetrieb gilt die [lokale Anleitung](../README.md). Die Auswahl der Party bestimmt hier nur die Zonenvorlage. Netzgrenzen, Zertifikate und Webhosting-Berechtigungen müssen separat eingerichtet werden.

## Tests

Aus diesem Ordner starten. Der zweite Befehl erzeugt ausschließlich temporäre Testzonen. Er prüft die sechs Delegationen und zwei PTR-Ziele mit echten DNS-Abfragen an zwei lokale CoreDNS-Prozesse auf `127.0.0.1` und `127.0.0.2`. Anschließend prüft er öffentliche und private Ansichten einschließlich Dienstnamen und Mailrichtlinien. Absolute Pfade für die Programme verwenden. Optional den Pfad zum gebauten Celestia-Programm als viertes Argument ergänzen, um auch den CLI-Adapter zu prüfen.

```sh
python3 -B -m unittest -v test_presets
python3 -B test_presets.py "$COREDNS_PLAN_TEST_HOST" "$COREDNS" "$DIG"
```
