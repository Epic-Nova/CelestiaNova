# Statische Websites aus dem Dashboard ausliefern

Der [Release-Editor](dashboard_sites.py) verwaltet die Freigabe. Der [private HTTP-Dienst](dashboard_origin.py) liefert ausschließlich die aktuell veröffentlichte Version aus. Das Portal und der native Client verwenden dieselben Freigaben. DNS-Einträge und das HTTPS-Zertifikat der Domain müssen bereits eingerichtet sein.

## Einrichtung

1. Einen eigenen Prozess hinter einem TLS-Reverse-Proxy betreiben. Nur die genehmigten Kundendomains ausliefern. Beim Proxy Zielhost, SNI und den weitergereichten `Host` abgleichen, unbekannte Hosts ablehnen und keine Anmeldedaten oder Cookies an den Dienst weitergeben. Den Port weder im Internet noch für andere Mandanten öffnen.
2. Für beide Prozesse denselben Dateieigentümer verwenden. Die Freigabe für den HTTP-Dienst schreibgeschützt einbinden, unter Linux etwa in einem eigenen Container oder mit `BindReadOnlyPaths=`. Nur das Website-Verzeichnis, den Programmcode und die reduzierte Konfiguration einbinden. Schlüssel, Anmeldedaten, andere Dashboard-Dateien und die Steuerung des Hosts bleiben außerhalb. Das Website-Verzeichnis benötigt Modus `0700`, die JSON-Datei `0600`. Der Publisher arbeitet mit `umask 077`.
3. Aus dem Betreiberprofil nur das Objekt `sites` mit den freigegebenen Zonen in die separate JSON-Datei übernehmen. Im folgenden Beispiel sind Domain und IP reservierte Testwerte. Die eigene Datei bei Änderungen atomar ersetzen. Das enthaltende Verzeichnis einbinden, damit die Ersetzung sichtbar ist.
4. Im Verzeichnis dieser Anleitung den Dienst starten. Standard ist `127.0.0.1:9081`. Die Variablen `CELESTIA_ORIGIN_ADDRESS` und `CELESTIA_ORIGIN_PORT` wählen eine lokale oder private Adresse und den Port. Ohne lokale Verbindung den Transport zwischen Proxy und Dienst zusätzlich schützen.

```json
{
  "sites": {
    "root": "/srv/celestia/sites",
    "browser_scripts": {"web.customer.example": "third"},
    "zones": {
      "customer.example": {
        "network": "third",
        "subdomains": true,
        "nameservers": ["ns.example.net"],
        "addresses": ["192.0.2.10"]
      }
    }
  }
}
```

```sh
CELESTIA_DASHBOARD_FILE=/etc/celestia/public-sites.json python3 -B dashboard_origin.py
```

## Veröffentlichung und Rücknahme

Im Bereich **Websites** die Domain registrieren, die angezeigten DNS-Werte inklusive der TXT-Bestätigung eintragen und die Überprüfung starten. Eine HTML-Datei oder eine ZIP-Datei mit `index.html` auf oberster Ebene hochladen. **Publish release** schaltet die aktuelle Version um. **Roll back** stellt eine frühere Version wieder her. **Suspend site** entfernt das aktive Ziel. Die übrigen Hosts bleiben erreichbar.

Der HTTP-Dienst liest bei jeder Anfrage die Freigaben, die Zuordnung zum Mandanten und die aktive Release-ID aus `site.json`. Der Publisher ersetzt diese Datei atomar. Vor der ersten Ausgabe prüft der Dienst den Eintrag `active` erneut. Er öffnet nur eine bekannte Release-ID und folgt innerhalb dieser Version keinen symbolischen Links. Suspendierte, unveröffentlichte oder anders zugeordnete Domains erhalten HTTP 404. Bereits laufende Downloads dürfen noch zu Ende laufen. Die DNS-Prüfung erfolgt beim Veröffentlichen und beim Zurückschalten. Für einen späteren Entzug die Website suspendieren und den Zugang beim Proxy sperren.

Der Dienst unterstützt `GET` und `HEAD` für HTML, CSS, Bilder, Schriften und ausgewählte Medien. Der Server führt keine hochgeladenen Programme aus. PHP, CGI, Dateilisten und Formularübermittlungen sind gesperrt.

## Skripte und eingebettete Hinweise

Standardmäßig bleiben Skripte gesperrt. Die optionale Zuordnung `browser_scripts` im Beispiel erlaubt ausschließlich auf `web.customer.example` im Netz `third` Browser-Dateien mit den Endungen `.js` und `.mjs`. Jede Freigabe gilt für den exakt genannten Host und das aktuelle Netz. Nur für geprüfte Releases auf einer eigenen, isolierten Domain ohne Auth-Cookies oder privilegierte APIs aktivieren. Vor Freigabe auch alte Versionen prüfen, die ein Rollback wieder aktivieren kann. Eine eigene registrierte Domain verhindert geteilte Domain-Cookies mit dem Portal. Ohne Freigabe `browser_scripts` weglassen.

Die Content Security Policy gestattet bei dieser Freigabe nur externe Skriptdateien und Datenabrufe am eigenen Ursprung. Sie sperrt Inline-JavaScript, HTML-Ereignisattribute, `eval`, externe Skriptquellen und Worker. Das ZIP enthält nach dem Build alle benötigten Dateien, etwa `index.html` mit `<script type="module" src="/assets/app.js"></script>`. Für die optional eingebetteten [Hinweise zu Nova Legal und Nova ID](dashboard_inject.py) sind Inline-Stile erlaubt. Diese Elemente bestehen aus HTML und Links. Erst ein Klick öffnet das konfigurierte Ziel in einem separaten Tab. Die Antwort verlangt `no-store`. Der vorgeschaltete Proxy muss diese Einstellung respektieren.

## Abnahme

```sh
python3 -B test_dashboard_origin.py
python3 -B test_dashboard_service.py
```

Für die zusätzliche Browserprüfung `CELESTIA_TEST_CHROMIUM` auf das installierte Chromium und `NODE_PATH` auf das Verzeichnis `node_modules` mit Playwright setzen. Chromium prüft den eingebetteten Banner und den Unterschied zwischen einem autorisierten Host, einem gesperrten Host und Inline-Skripten.

[HTTP-Test](test_dashboard_origin.py) und [Steuerungstest](test_dashboard_service.py) verwenden echte lokale Verbindungen, temporäre Release-Verzeichnisse und eine simulierte DNS-Prüfung. Getestet werden auch fremde Hosts, nicht freigegebene Dateitypen, Änderungen der Netzzuordnung und das Überschreiten von Verzeichnisgrenzen. Die öffentliche Domain, das Proxy-Zertifikat und die tatsächliche Last sind im Zielnetz separat abzunehmen.
