# KeyForge · Geschützte Downloads

[Projektübersicht](Zusammenfassung/UEBERSICHT.md) · [VPN-Explorer und Netzwerkansicht](Zusammenfassung/04-Dashboard.md#keyforge-katalog-und-vpn-downloads) · [KeyForge-Betrieb](KEYFORGE.md) · [Abnahmetest](../Extensions/Core/KeyForge/Tests/ProtectedDownloadSmoke.py)

**Im Linux-Labor implementiert** sind Versiegelung, einmalige Ausgabe, der [Web- und Client-Katalog](CONTROL-CENTER.md) und der [KeyForge-Adapter](../Extensions/Orchestrators/CoreOrchestrator/Content/InfrastructureBoot/deploy/celestia/dashboard_keys.md) mit privatem Worker. Im Browser wurde der öffentliche CA-Download geprüft. Eigene VPN-Dateien, geschützte Zertifikate, Widerruf und Wiederholschutz wurden separat mit einem lokalen mTLS-Testaussteller geprüft. Die produktive Auth-Anbindung für frische 2FA und der laufende Rollen- und Peer-Abgleich bleiben offen.

[VPN-Menü und Gerätefreigabe](CONTROL-CENTER.md#vpn-und-weitere-menüs) · [Ansicht mit Testdaten](Abbildungen/network-vpn.png)

## Wer bekommt welche Datei?

| Auswahl | Bedingungen | Ausgabe |
| --- | --- | --- |
| Mailportal im Netz `first` | `mail-admin` im selben Netz, eigene frische 2FA und freigeschaltetes Gerät | Die persönliche WireGuard-Datei `.conf` |
| Geschütztes Serverzertifikat | `network-admin` im selben Netz, eigene frische 2FA, freigegebene aktive Ausstellung | Öffentliches Blattzertifikat als PEM |
| Explizit freigegebene Vertrauenskette oder Root-PEM | Eigene Veröffentlichungsrichtlinie, ggf. ohne zusätzliche 2FA | Nur öffentliche Bestandteile |
| Server-, Dienst-, CA- und Verschlüsselungsschlüssel | Keine Download-Aktion | Keine Ausgabe |

Alice und Carol dürfen beide das Mailportal erreichen. Jede meldet sich mit ihrem eigenen Konto an, wählt ein eigenes Gerät und bestätigt den Abruf persönlich. Der Ersteller des Zugangs muss nicht anwesend sein. Ein Netzwerkadministrator braucht für denselben VPN-Zugang ebenfalls eine explizit freigegebene Rolle. Wer mehrere Zugänge auf demselben Gerät nutzt, registriert pro Zugang einen eigenen Peer.

**Sicherheitsgrenze.** Die Datei enthält den privaten WireGuard-Schlüssel des jeweiligen Geräts und muss dort geschützt werden. Das Entfernen der Rolle sperrt weitere Downloads, sobald der aktualisierte Rollenstand in der Richtlinie vorliegt. Für ein bereits importiertes Profil zusätzlich den Peer am VPN-Server entfernen. Ein zweiter Faktor schützt den Download und ersetzt keine laufende Sitzungsprüfung am Mailportal.

## 1. Richtlinie und Schlüssel bereitstellen

Auf dem isolierten KeyForge-Host ein eigenes Dienstkonto verwenden. `KEYFORGE_DOWNLOAD_ROOT`, `KEYFORGE_PKI_ROOT` und ihre Unterverzeichnisse gehören diesem Konto, absoluter Pfad, Modus `0700`, keine Symlinks. Dateien mit `0600` anlegen. Ein Operator installiert `policy.json` im Download-Verzeichnis. Die folgenden Platzhalter durch den öffentlichen Ausstellerschlüssel, registrierte WireGuard-Public-Keys und die aktive Ausstellungs-ID ersetzen. Der private Signierschlüssel bleibt beim separaten Aussteller.

```json
{
  "issuer": "auth.staging.epicnova.net",
  "jwk": {"kid":"stepup-v1","alg":"PS512","kty":"RSA","use":"sig","n":"<RSA-Modulus-Base64url>","e":"AQAB"},
  "networks": {
    "first": {"alice":["mail-admin","network-admin"],"carol":["mail-admin"]}
  },
  "resources": {
    "mail": {
      "kind":"wireguard","network":"first","enabled":true,"revision":1,"roles":["mail-admin"],
      "profiles": {
        "alice": {"pc1": {
          "enabled":true,"address":"10.77.1.2/32","endpoint":"vpn.example.test:51820",
          "clientPublicKey":"<Alice-PC>","peerPublicKey":"<VPN-Server>","allowedIPs":"10.77.1.1/32"
        }},
        "carol": {"pc2": {
          "enabled":true,"address":"10.77.1.3/32","endpoint":"vpn.example.test:51820",
          "clientPublicKey":"<Carol-PC>","peerPublicKey":"<VPN-Server>","allowedIPs":"10.77.1.1/32"
        }}
      }
    },
    "panel": {
      "kind":"server-certificate","network":"first","enabled":true,"revision":1,
      "target":"internal/mlsrv1.epicnova.net","issuance":"<KeyForge-ID>"
    }
  }
}
```

Pro Verbindung und Umgebung einen **eigenen** zufälligen 32-Byte-Schlüssel als ungepolstertes Base64url in KeyForge bereitstellen. Für die Ressource `mail` lautet die Referenz `keyforge://pki/download-mail` und der systemd-Credential-Name `keyforge_pki-download-mail` im `CREDENTIALS_DIRECTORY` des KeyForge-Dienstes. Der Schutzschlüssel wird im Labor vom Betreiber bereitgestellt. Nur dem zuständigen Dienst bereitstellen und verschlüsselt sichern. Generische Laufzeitabfragen dürfen keine `pki-`-Credentials ausgeben. Die Download-Operation liefert keinen Schlüssel zum Entschlüsseln anderer Dateien.

### Derselbe Dienst für zwei persönliche Peers

Vor der ersten Vorbereitung des Mailprofils das VPN-Netz für die benötigte Gerätezahl dimensionieren. Im Beispiel oben passen Server und beide Clients in `10.77.1.0/29`. Auf dem Portalhost die **öffentlichen** Geräteschlüssel aus der geprüften Zuordnung verwenden. Den Dienstschlüssel über `WIREGUARD_PRIVATE_KEY` als KeyForge-Referenz und den Port gemäß [Stalwart-Anleitung](../Extensions/Orchestrators/Networking/StalwartOrchestrator/Content/README.md#plan-prepare-and-start) übergeben.

```bash
export WIREGUARD_ADDRESS=10.77.1.1/29
export WIREGUARD_PEER_ADDRESS=10.77.1.2
export WIREGUARD_PEER_PUBLIC_KEY="$(cat /etc/celestianova/alice.pub)"
export WIREGUARD_ADDITIONAL_PEERS="10.77.1.3:$(cat /etc/celestianova/carol.pub)"
```

`clientPublicKey` und `address` beschreiben jeweils das Gerät. `peerPublicKey` muss zum Server passen. Der [WireGuard-Orchestrator](../Extensions/Orchestrators/Networking/WireGuardOrchestrator/README.md#multiple-incoming-devices) prüft eindeutige IPs und öffentliche Geräteschlüssel. Stalwart übernimmt nur die einzelnen freigegebenen Adressen in den privaten HTTPS-Proxy. Der Plan zeigt weitere IPs unter `wireguard.additionalPeers`.

Der Betreiber muss diese Zuordnung aktuell halten. Bei Entzug zuerst weitere Downloads sperren, den aktiven Peer entfernen und auch die dauerhaft gespeicherte Serverkonfiguration erneuern. Die Vorbereitung verweigert widersprüchliche Änderungen an einem bestehenden Profil. Das [Netzlabor](../Tools/NetworkLab/README.md) prüft den gezielten Entzug am laufenden Tunnel. Ein automatischer Abgleich mit den Rollen in der Auth-API steht noch aus.

## 2. Ein Geräteprofil versiegeln

Die Datei `inbox/mail/alice/pc1.conf` unter dem Download-Verzeichnis auf einem privaten flüchtigen Datenträger bereitstellen. Der Operator muss den Peer zuvor eindeutig auf dem VPN-Server registrieren. Die Profilprüfung akzeptiert ein Interface und einen Peer im Format `Schlüssel = Wert`. Client-Public-Key, Server-Public-Key, Adresse, Endpoint, Routen und optional `dns` müssen zur Richtlinie passen. Hooks sind gesperrt. Die erlaubten Routen im Vorfeld auf den Dienst und ggf. den privaten Resolver beschränken.

```bash
umask 077
kf() { ./bin/CelestiaNova --run-once --load-extension keyforge "$@"; }
printf '%s\n' '{"resource":"mail","account":"alice","device":"pc1"}' > "$KEYFORGE_DOWNLOAD_ROOT/prepare.json"
kf --keyforge-protect "$KEYFORGE_DOWNLOAD_ROOT/prepare.json"
```

KeyForge speichert die verschlüsselte Datei mit verpacktem Datenschlüssel unter `envelopes/`. Der Aufrufer erhält den Dateinamen. Die unveränderten Profilbytes und der eigene zufällige 256-Bit-Datenschlüssel werden separat mit AES-256-GCM geschützt. Netzwerk, Ressource, Revision, Konto, Gerät und Profilparameter sind an die Authentizitätsprüfung gebunden. Die Rolle steuert die Schlüsselnutzung. Ein neues Teammitglied braucht ein eigenes Profil, bestehende Dateien bleiben gültig. Für eine neue Ressourcenversion alle betroffenen Profile neu versiegeln. Die Klartextdatei nach erfolgreicher Prüfung aus dem temporären Eingang entfernen. Eingangs- und Ausgangsdateien werden derzeit vom Aufrufer verwaltet.

## 3. Persönliche 2FA einlösen

1. Der Login-Dienst bestätigt den aktuellen TOTP des angemeldeten Kontos. Nur der getrennte Aussteller darf die Freigabe mit PS512 signieren. Er stellt pro erfolgreicher Prüfung genau eine Freigabe für diese Aktion aus. Der Code und das TOTP-Geheimnis verlassen den Login-Dienst nicht.
2. Header `alg=PS512`, `typ=keyforge-download+jwt` und `kid` der hinterlegten JWK setzen. Erforderliche Claims sind `iss`, `aud=keyforge-download`, `action=download`, `amr=totp`, `sub` (Konto), `sid` (Sitzung), `network`, `role`, `resource`, `revision`, `jti` (zufällige Einmal-ID), `mfa_at`, `iat` und `exp`. Bei VPN zusätzlich `device` und `clientPublicKey` signieren. Zeiten in Unix-Sekunden. Vom zweiten Faktor bis zum Ablauf sind höchstens 60 Sekunden zulässig. Keine Uhrtoleranz, Uhren synchronisieren.
3. Der **vertrauenswürdige Adapter** entnimmt Konto und Sitzungs-ID seiner authentifizierten Sitzung. Er schreibt eine private Datei `redeem.json` nach folgendem Muster. Die Freigabe gehört weder in die URL noch in CLI-Argumente, Logs oder das Dashboard-Schema.

```json
{"resource":"mail","account":"alice","session":"current_session_id","device":"pc1","grant":"<signierte Einmalfreigabe>"}
```

```bash
kf --keyforge-download "$KEYFORGE_DOWNLOAD_ROOT/redeem.json"
```

KeyForge prüft die Signatur, den aktuellen lokalen Rollenstand, die Zielressource und die Sitzung. Die Freigabe wird vor dem Zugriff auf den Datenschlüssel verbraucht. Fehler verlangen eine neue Bestätigung. Bei Erfolg verweist `file` auf eine private Datei in `outbox/`. `downloadName` ist der kurze Importname. Der Adapter streamt ausschließlich diese Datei mit `Cache-Control: no-store` und löscht Anfrage und Ausgabe auch nach einem Abbruch. Die generischen Betreiberbefehle für CA, Export und Provisionierung sind keine Dashboard-Endpunkte.

**Einlösestelle.** `redeemed.json` und die Verzeichnissperre gelten je Download-Verzeichnis. Pro Netz alle Abrufe über eine zuständige Instanz führen. Vor mehreren aktiven Einlösestellen einen zentralen atomaren Einmalnachweis, ausfallsicheren Rollenabgleich und eine Sperre bei veraltetem Berechtigungsstand einführen. Pro Verzeichnis sind bis zu 4096 gleichzeitig gültige verbrauchte IDs vorgesehen.

## 4. Auth-API und Abnahme

Der [Datenbankstart](DATENBANKSTART.md) reserviert den geschützten VPN-Profiltyp. Die Definition allein erteilt keine Downloadfreigabe.

Für die [geplante Attachable-Data-Anbindung](Zusammenfassung/04-Dashboard.md#auth-api-und-geschützte-wireguard-profile) verschlüsselt Laravel **den bereits versiegelten Umschlag** mit dem [APP_KEY des jeweiligen Auth-Clusters](KEYFORGE.md#gemeinsamer-laravel-schlüssel-je-auth-umgebung). Die äußere Schicht liegt als LONGTEXT in MariaDB. Der APP_KEY allein öffnet nur diese Schicht. Die DNS-Zonen liegen separat in PostgreSQL.

Der [Integrationstest](../Extensions/Core/KeyForge/Tests/ProtectedDownloadSmoke.py) verwendet optional die installierten Laravel-Abhängigkeiten des benachbarten Auth-Projekts, zwei isolierte PHP-Prozesse und eine temporäre MariaDB ohne Netzwerk. Er prüft die Speicherung in einer LONGTEXT-Testtabelle. In der erweiterten Prüfung verhindert ein eindeutiger Datenbankschlüssel auf Konto und Zeitschritt das erneute Verwenden eines gültigen Codes. Zusätzlich verhindert KeyForge die erneute Ausgabe mit derselben signierten Freigabe. Das echte Auth-Datenmodell, der Rollenabgleich, die Anmeldung und der Browserdownload bleiben [offene Integrationsarbeiten](DASHBOARD-BACKLOG.md#vpn-explorer-zertifikate-und-rollen).
