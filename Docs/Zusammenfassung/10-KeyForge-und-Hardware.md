# KeyForge · CA-Abgleich und Hardware-Schlüssel

[Übersicht](README.md) · [Betriebsanleitung](../KEYFORGE.md) · [Ablauf für Mail](09-Installation-und-Netzwerk.md) · [Grafik zur Rotation](Diagramme/05-hardware.svg) · [Alle Grafiken in draw.io](Diagramme/Celestia-Netzwerk.drawio)

**KeyForge verwaltet unter Linux Serverzertifikate und persönliche PIV-Zertifikate.** Die [C++-Implementierung](../../Extensions/Core/KeyForge/Source/PivDevice.cpp) spricht über libykpiv mit dem angeschlossenen Gerät. Die [Testnachweise](../Done.md) trennen simulierte Karten, tatsächlich geladene Bibliotheken und ausstehende Hardwareprüfungen.

## Was aus dem Referenzprojekt vorhanden ist

Verglichen wurden [Internal-CA-Authority am Stand a1ea9cf](https://github.com/Epic-Nova/Internal-CA-Authority/tree/a1ea9cfce40a34af140571a844e7ace250d1cd8b) und der lokale [CertificateStore](../../Extensions/Core/KeyForge/Source/CertificateStore.cpp) im aktuellen Arbeitsverzeichnis.

| Aufgabe im Referenzprojekt | Stand von KeyForge | Konsequenz |
| --- | --- | --- |
| [create_ca.sh](https://github.com/Epic-Nova/Internal-CA-Authority/blob/a1ea9cfce40a34af140571a844e7ace250d1cd8b/create_ca.sh) erstellt eine verschlüsselte RSA-4096-Root mit konfigurierbarem Namen, 7.300 Tagen Laufzeit und initialer Sperrliste | `--keyforge-ca init` erstellt einmalig eine verschlüsselte P-256-Root für 3.650 Tage mit festem Namen, `pathlen:0` und signierter Sperrliste | Funktion vorhanden, anderes Profil. Neue Vertrauenswurzel auf Clients getrennt einführen. `--keyforge-ca adopt` übernimmt eine geprüfte Offline-Kopie der eigenen CA. |
| OpenSSL-Datenbank, fortlaufende Serien- und CRL-Nummern, Verzeichnisse je Gerät | `index.json` mit aktiven, ausgestellten und gesperrten Einträgen, zufällige IDs, Ablage je Ausstellung. Interner Widerruf und erneuerbare CRL für sieben Tage | Gerätestatus je Seriennummer und Slot im neuen PIV-Index. Der OpenSSL-Index wird als Seriennummernhistorie mit Widerrufen übernommen. CRL-Verteilung und Prüfung auf Clients organisieren. |
| [renew_piv.sh](https://github.com/Epic-Nova/Internal-CA-Authority/blob/a1ea9cfce40a34af140571a844e7ace250d1cd8b/renew_piv.sh) liest Gerätekennung und vorhandene öffentliche Schlüssel, fordert signierte Anträge an, signiert Benutzerzertifikate und schreibt und liest sie je Slot | `--keyforge-piv` liest Seriennummer und P-256-Schlüssel, prüft den signierten CSR, stellt ein zweckgebundenes Zertifikat aus und vergleicht den Rücklesewert. Das Schlüsselmaterial verbleibt bei `generate` auf dem Gerät. | Erneuerung hält den Schlüssel. Rotation nutzt einen anderen leeren Slot desselben Zwecks auf einem Ersatzgerät. Identische Kopien erfordern einen vorab importierbaren Schlüssel. |
| [cleanup_ca.sh](https://github.com/Epic-Nova/Internal-CA-Authority/blob/a1ea9cfce40a34af140571a844e7ace250d1cd8b/cleanup_ca.sh) leert den Index und setzt den Zähler zurück | [`reset-<SHA256>`](../KEYFORGE.md#übernahme-und-archivierter-reset) archiviert zuerst die alte CA und ihren Index. `init` startet eine neue CA. | Für Tests eine neue isolierte CA verwenden. In einer aktiven CA Widerrufshistorie und eindeutige Seriennummern erhalten. |
| Zusätzliche Funktionen in Celestia | Serverzertifikate wiederverwenden, verlängern, öffentlich vertrauenswürdige Ketten mit passendem Schlüssel importieren, Zertifikate und öffentliche Schlüssel exportieren | Der [öffentliche Aussteller](../../Extensions/Core/KeyForge/Content/request-public-certificate) ist ein Shell-Helfer für Certbot und DNS-01. Der C++-Teil prüft unter anderem Hostnamen, Schlüssel, Zweck und Kette. |

Die Beispiel-CA im Referenzrepo enthält versioniertes privates Material. Keines davon für reale Vertrauensstellungen übernehmen. Falls es jemals eingesetzt wurde, die betroffenen Vertrauensanker erfassen und ersetzen. Der lokale PKI-Ordner enthält heute neben dem verschlüsselten Root-Schlüssel auch dateigeschützte private TLS-Schlüssel für Dienste. Für PIV-Geheimnisse ist ein eigener Schutz erforderlich.

## Geschützte Downloads und Geräteprofile

Im [lokalen Test](../../Extensions/Core/KeyForge/Tests/ProtectedDownloadSmoke.py) prüft KeyForge eine signierte, kurzlebige Freigabe. Der erweiterte Test lässt einen lokalen Aussteller für zwei getrennte Testkonten jeweils einen persönlichen TOTP-Code prüfen und pro Konto und Zeitfenster nur einmal einlösen. Der produktive Auth-Provider bleibt außen vor. Ein geschütztes Serverzertifikat erfordert `network-admin` im zugehörigen Netz. Freigegeben wird das Zertifikat ohne privaten Serverschlüssel. Ein für die Installation freigegebenes öffentliches Root-Zertifikat kann separat bereitgestellt werden. Vor dem Import den [Fingerabdruck unabhängig vergleichen](../KEYFORGE.md#übernahme-und-archivierter-reset).

Bei WireGuard regelt die Rolle den Zugang zum Dienst. KeyForge prüft zusätzlich die Zuordnung zum Konto und Gerät. Die importierbare Datei enthält den privaten Schlüssel dieses Geräts. Der Schlüssel für die Verschlüsselung des gespeicherten Profils bleibt bei KeyForge. Das [Dashboard und die Login-UI](04-Dashboard.md#rollen-und-zwei-verschlüsselungsschichten) müssen den Testaussteller durch einen echten Freigabeablauf ersetzen.

## Hauptgerät und beliebig viele Ersatzgeräte

**Empfehlung für Anmeldung und Signaturen** · Auf jedem Gerät ein eigenes Schlüsselpaar erzeugen. Das Konto, die Rollen, der Verwendungszweck und die Laufzeitvorgaben sind gleich. Das Gerät behält seinen privaten Schlüssel. KeyForge verwaltet die Zuordnung zum Konto und die öffentlichen Nachweise. Ein verlorener Schlüssel lässt sich einzeln sperren, während das Ersatzgerät weiter funktioniert.

![PIV-Registrierung mit unabhängigen Geräten und getrenntem Sonderfall für identisches Schlüsselmaterial](Diagramme/05-hardware.svg)

| Anforderung | Eigener Schlüssel je Gerät | Identisches PIV-Schlüsselpaar |
| --- | --- | --- |
| Gleiche Berechtigungen | Mehrere Geräte mit einer stabilen Konto-ID verknüpfen | Möglich, falls der Dienst die gemeinsame Identität akzeptiert |
| Gleiches X.509-Zertifikat | Jedes Gerät braucht ein Zertifikat für seinen eigenen öffentlichen Schlüssel | Dasselbe Zertifikat funktioniert nur zum passenden privaten Schlüssel. Unterschiedliche Zertifikate auf demselben Schlüssel beseitigen das gemeinsame Verlustrisiko nicht. |
| Herkunft und Wiederherstellung | Für unterstützte Slots und Firmware die Attestierung prüfen. Ein auf dem YubiKey erzeugter PIV-Schlüssel lässt sich später nicht exportieren. | Extern erzeugtes, importierbares Material muss vorab vorliegen. Für importierte Schlüssel gibt es keinen Nachweis der Erzeugung auf dem Gerät. |
| Gerät verloren | Zuordnung, Zertifikat und aktive Sitzungen des Geräts sperren | Alle Kopien desselben privaten Schlüssels als betroffen behandeln. Die ganze Gruppe braucht neue Schlüssel und Zertifikate. |
| Weiteres Gerät nach Jahren | Neues Gerät mit eigener Identität aufnehmen | Nur mit verfügbarem Originalschlüssel oder durch Wechsel der gesamten Gruppe möglich |

**Zur Diskussion steht die Entschlüsselung alter Nachrichten.** Wenn ein zweites Gerät bereits verschlüsselte Daten aus Slot `9D` lesen soll, können Archivierung oder eine kontrollierte Wiederherstellung erforderlich sein. Zuerst klären, welche Daten wiederherstellbar sein müssen. Ein Server-Backup von PostgreSQL genügt bei Ende-zu-Ende-Verschlüsselung allein nicht. Mit mehreren Empfängerschlüsseln verschlüsselte neue Nachrichten können je nach Client eine Alternative sein.

Für einen begründeten Sonderfall wären zwei Modelle denkbar. Entweder alle vorliegenden Geräte in einer isolierten Sitzung provisionieren und keine dauerhafte Kopie behalten, oder eine verschlüsselte Wiederherstellung unter getrennter Kontrolle mit dafür geeignetem Schlüsselmanager vorsehen. Geräte, Exportregeln, unterstützte Importformate und die gesamte Übertragungskette vorher prüfen. **Es wurde kein Modell für dauerhafte Verwahrung freigegeben.** Ein öffentlicher Zertifikatsexport reicht für die Wiederherstellung eines privaten Schlüssels nicht aus. Eine Kopie aller PIV-Slots, FIDO2-Anmeldungen, PINs und Geräteeigenschaften ist kein unterstütztes Backup-Verfahren.

## Ablauf in der Extension

1. **Identität prüfen.** Ein autorisierter Betreiber prüft die Konto-ID. `inspect` zeigt Ziel, Zertifikatsstatus und SPKI-Fingerabdruck. Identity-Abgleich mit der Auth-API und Geräteattestierung sind offen.
2. **Profil wählen.** `9a` und `9e` für `clientAuth`, `9c` für E-Mail-Signaturen und `9d` für E-Mail-Schlüsselaustausch. Für neu angelegte P-256-Schlüssel verlangt der Adapter PIN und Berührung. PC/SC, Firmware und die Funktion pro Slot mit echten Geräten abnehmen.
3. **Gerät aufnehmen.** [CLI und Eingabeformat](../KEYFORGE.md#piv-devices-on-linux) für `generate` oder `enroll` verwenden. `--keyforge-ca list` zeigt `piv` mit Status, Rolle, Identität, Slot und Fingerabdruck. Die CA speichert die signierte Anfrage und das Zertifikat. Nach einem unterbrochenen Schreibvorgang ausschließlich einen als `pending` markierten Vorgang per `resume` fortsetzen.
4. **Reserve oder Spiegel.** `generate` mit `role=backup` erzeugt ein unabhängiges Paar. Für gleiche Schlüssel ein extern verschlüsseltes PKCS#8-Original erst über `import` und danach über `mirror` auf weitere leere Geräte schreiben. Der private PIV-Schlüssel landet dabei vorübergehend im Arbeitsspeicher. KeyForge legt ihn nicht im Ausstellungsordner ab. Die verschlüsselte Quelldatei bleibt unter Kontrolle des Betreibers.
5. **Verlängern oder rotieren.** `renew` verlängert ein einzelnes Zertifikat mit demselben Schlüssel. `rotate` stellt für eine neue Karte ein Zertifikat mit neuem Schlüssel aus. Den Ersatz am Dienst prüfen, anschließend `--keyforge-revoke ALTE_ID` ausführen. Alle Ausstellungen mit identischem Schlüssel sind davon betroffen. Eine gemeinsame Gruppe vorab komplett neu bestücken.
6. **Widerruf durchsetzen.** CRL verteilen, Anmeldungen am Dienst testen, Sitzungen und Zuordnungen in den Zielsystemen separat entziehen. Es gibt keine automatische CRL-Verteilung. Die Übernahme des alten OpenSSL-Index und der archivierende Reset wurden mit einer [Test-CA](../../Extensions/Core/KeyForge/Tests/AuthorityMigrationSmoke.py) geprüft. Alternative Schlüsseltypen, Attestierung, mehrere Freigebende und die Wiederherstellung historischer Daten bleiben eigene Arbeitspakete.

## Bibliotheken beim Laden der Extension

[Dependencies.cmake](../../Extensions/Core/KeyForge/Source/Dependencies.cmake) fordert OpenSSL 3 vom System an und erkennt die PIV-Header. Der [Paketbau](../../Utilities/SelectExtensionClosure.cmake) erlaubt native Abhängigkeiten über `Dependencies.cmake` für Services einschließlich der Core-Extension KeyForge. Das gemeinsame NovaCore bleibt in `Binaries/`.

`nova_private_library` kopiert die deklarierte Bibliothek mit Lizenz in das Paket. Die Linux-Ausgabe enthält `Binaries/deps/keyforge/libykpiv.so.2`. Der Suchpfad der Extension lautet `$ORIGIN/deps/keyforge:$ORIGIN`. Der PIV-Adapter öffnet die Bibliothek erst beim Gerätezugriff. Alternativ kann libykpiv vom System kommen. PC/SC-Treiber und Dienst gehören auf den Enrollment-Host. Inkompatible gleichnamige Bibliotheken in einem Prozess brauchen gesonderte Prüfung. Für Windows und macOS steht die Geräteintegration aus.

**Quellen** · [Yubico zu PIV-Slots und Import](https://github.com/Yubico/Yubico.NET.SDK/blob/develop/docs/users-manual/application-piv/slots.md) · [Yubico zur Attestierung](https://github.com/Yubico/Yubico.NET.SDK/blob/develop/docs/users-manual/application-piv/attestation.md) · [OpenSSL in KeyForge](../../Extensions/Core/KeyForge/Source/CertificateStore.cpp)
