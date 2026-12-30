# KeyForge im Netzwerk-Dashboard

Der [Adapter](dashboard_keys.py) liefert dieselben Download-Aktionen an Web und Celestia-Client. Ein Konto sieht seine freigeschalteten Geräte und die für seine Rollen erlaubten Zertifikate. Die [Netzwerksteuerung](MESH-CONTROL.md) erfordert weiterhin eine aktive Netzwerk-Administratorrolle. Innerhalb dieser Freigabe prüft KeyForge zusätzlich die Rolle je Netz und Ressource, etwa `mail-admin` für den VPN-Zugang zum Mailportal.

Das [Menü-Schema](dashboard-menus.schema.json) beschreibt den [Katalog](dashboard-menus.json). Unter `operators` hält `"menus":["vpn","certificates"]` die Navigation vor der ersten Freigabe sichtbar. `menus` darf allein weder ein Gerät zuweisen noch einen Download erlauben.

## Einrichtung unter Linux

1. Die [KeyForge-Richtlinie und die versiegelten Geräteprofile](../../../../../../../Docs/KEYFORGE-DOWNLOADS.md) bereitstellen. Als Kontoschlüssel in `networks` und `profiles` die UUID aus der Auth-API verwenden. Jedem Gerät ein eigenes Profil zuweisen. Für Serverzertifikate den aktiven Ausstellungsstand und die Rolle `network-admin` vorgeben. Root-Zertifikate werden nur nach expliziter Freigabe des SHA-256-Fingerabdrucks über die DER-Kodierung angeboten.
2. Einen separaten Dienst unter der KeyForge-Download-Identität starten. Die folgenden IDs sind Beispiele. Für das Arbeitsverzeichnis des Unix-Sockets das Dienstkonto als Eigentümer und eine gemeinsame Gruppe mit dem Primary einrichten, Modus `0750`. Die Prozessgruppe des Workers muss dieser gemeinsamen Gruppe entsprechen. Die Dienstdatei gehört dem Worker, Modus `0600`. Die Verzeichnisse `root` und `pki` gehören dem Worker, Modus `0700`, ihre privaten Dateien haben Modus `0600`. Nur die erforderlichen Download-Credentials sowie das öffentliche PKI-Material mit Index, aktiven Ketten und Root-Zertifikat bereitstellen. Der private CA-Schlüssel wird für den Download nicht benötigt.
3. Pro Einlösestelle genau einen Worker und einen privaten, leeren Ordner `outbox` verwenden. Das Dienstkonto muss den verschlüsselten Bestand und die Datei `redeemed.json` über Neustarts behalten. Arbeitsdateien auf geschützten Speicher legen. Das Laufzeitpaket schreibgeschützt einbinden. Die Dateien unter `step_up` gehören zur gegenseitigen TLS-Authentifizierung mit dem separaten Freigabedienst.
4. Im Dashboard-Profil das Objekt `keys` mit `{"socket":"/run/keyforge-download/worker.sock","uid":10002}` setzen. Beim jeweiligen Eintrag unter `operators` zusätzlich `"keys": true` und die zulässigen Netze konfigurieren. Der Primary läuft hier unter UID 10001, der Worker unter UID 10002. Beide prüfen die Prozessidentität der Gegenseite über `SO_PEERCRED`. Den Worker in einem eigenen Prozess desselben Hosts betreiben. Die direkte Variante mit den Pfaden des Workers im Primary ist für isolierte Tests vorgesehen.

Die Worker-Datei kann beispielsweise so aussehen. Den Platzhalter unter `roots` ersetzen oder die Zuordnung weglassen. Die HTTPS-Adresse bezeichnet den vor Ort bereitzustellenden Aussteller.

```json
{
  "socket": "/run/keyforge-download/worker.sock",
  "primary_uid": 10001,
  "keys": {
    "runtime": "/opt/celestianova",
    "root": "/var/lib/keyforge/downloads",
    "pki": "/var/lib/keyforge/public-pki",
    "credentials": "/run/credentials/keyforge-download.service",
    "roots": {"first": "<64 kleine Hexzeichen>"},
    "step_up": {
      "url": "https://auth.internal/v1/keyforge/grants",
      "ca": "/etc/keyforge/issuer-ca.pem",
      "cert": "/etc/keyforge/client.pem",
      "key": "/etc/keyforge/client.key"
    }
  }
}
```

```sh
python3 -B dashboard_keys.py --serve /etc/keyforge/download-worker.json
```

Bei Verwendung von systemd das Socket-Verzeichnis mit `RuntimeDirectory=keyforge-download` und `RuntimeDirectoryMode=0750` verwalten. Nach einem Prozessabbruch übrig gebliebene Arbeitsdateien oder Socket-Pfade vor dem Neustart unter der eigenen Dienstidentität prüfen. Bei einem belegten Ausgabeordner sperrt der Worker weitere Einlösungen.

## Persönliche Freigabe

**VPN profiles** liefert importierbare `.conf`-Dateien, **Certificates** öffentliche PEM-Zertifikate. Ein freigegebenes Root-Zertifikat benötigt keine zusätzliche 2FA. Vor Installation den angezeigten Fingerabdruck über einen unabhängigen Kanal prüfen. Eine VPN-Datei enthält den privaten Schlüssel des ausgewählten Geräts und muss dort geschützt bleiben. Eine neue Ausgabe erfordert eine neue Freigabe. Zum Entzug zusätzlich den aktiven Peer auf dem WireGuard-Host sperren und die dauerhaft gespeicherte Zuordnung entfernen.

Der Betreiber muss einen eigenen Aussteller für frische 2FA betreiben. Der Worker sendet einen `POST` mit `application/json` über gegenseitiges TLS 1.3. Die folgenden Felder gelten für den Vertrag mit dem Aussteller.

| Feld | Inhalt |
| --- | --- |
| `account` und `session` | Geprüfte Konto-UUID und JTI der aktiven Anmeldung |
| `network`, `role`, `resource`, `revision` | Aktuelle, lokal erlaubte Bindung |
| `otp` | Persönlicher sechsstelliger Einmalcode, ausschließlich für diese Anfrage |
| `kind` | `wireguard` oder `server-certificate` |
| `device` und `clientPublicKey` | Nur bei WireGuard, geprüft gegen die Gerätezuordnung |
| `issuance` | Nur bei Serverzertifikaten, ID der aktuellen Ausstellung |

Der Aussteller muss den mTLS-Client autorisieren, Kontostatus, Sitzung und die aktuelle Netzwerkberechtigung prüfen, Fehlversuche begrenzen und den TOTP-Zeitschritt je Konto atomar verbrauchen. Die erfolgreiche Antwort ist HTTP 200 mit `{"grant":"<PS512-JWT>"}` gemäß [KeyForge-Freigabevertrag](../../../../../../../Docs/KEYFORGE-DOWNLOADS.md#3-persönliche-2fa-einlösen). Die JWT-Claims `sub` und `sid` entsprechen `account` und `session`. Bei Ablehnung HTTP 403 antworten. Keinen Code und keine Freigabe in Logs, URLs, Prozessargumente oder den Dashboard-Status übernehmen. Die Zeitbudgets betragen eine Sekunde für den Aussteller und insgesamt 2,85 Sekunden für die lokale Freigabe. Nach Zeitüberschreitung den Vorgang neu beginnen.

KeyForge prüft die Signatur, die Bindungen, den aktuellen Rollenstand und die Einmal-ID vor der Ausgabe. Der Adapter übergibt die signierte Freigabe vorübergehend als private Datei und räumt Anfrage und Ausgabedatei auch bei einer fehlgeschlagenen Rückgabe auf. Ein Server-, CA- oder Umschlagschlüssel wird nie angeboten. Der Browser und der Client erhalten ausschließlich die freigegebene Datei.

## Prüfen

```sh
CELESTIA_TEST_RUNTIME=/opt/celestianova python3 -B test_dashboard_keys.py -v
```

Der [Test](test_dashboard_keys.py) nutzt eine temporäre PKI, die installierte KeyForge-CLI, eine lokale mTLS-Gegenstelle und einen Unix-Socket. Dafür werden OpenSSL und das Python-Paket `cryptography` benötigt. Der lokale Testaussteller simuliert die persönliche Freigabe. Die produktive TOTP-Prüfung, der Rollenabgleich beim Aussteller und die Bereitstellung der versiegelten Dateien aus Attachable Data bleiben Betreiber- und Integrationsaufgaben.
