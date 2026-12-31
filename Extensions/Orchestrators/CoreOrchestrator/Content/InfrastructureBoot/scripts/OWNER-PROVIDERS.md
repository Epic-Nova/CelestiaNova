# Nova ID im Owner-Plan

Das Portal benötigt die Auth-API, das Rust-Gateway, den Celestia-Primary und den privaten Provider-Host. Der Owner-Plan verbindet diese Dienste beim ersten Installieren. Alle folgenden Pfade liegen im privaten Arbeitsordner auf dem Mac.

## Server-Build

Bei [Build all images on the Ubuntu server](../OWNER-FLEET.md#build-on-the-target-server) erzeugt der Assistent die Provider-Pakete aus dem festgelegten Git-Stand. Der Host baut das Image selbst. KeyForge erstellt die internen Zertifikate, wenn kein eigenes Set vorliegt. Für die Auth-Domain kann KeyForge [HTTPS auf dem Server einrichten](../OWNER-FLEET.md#server-issued-https). Für öffentliche Browser eine öffentlich vertrauenswürdige Kette bereitstellen. Die manuelle Anleitung gilt für den Betrieb mit veröffentlichten Images.

## Vor dem Setup

1. Starte die Initialisierung aus [MAC-SETUP.md](../MAC-SETUP.md). Halte Verzeichnisse auf Modus 0700 und Dateien auf 0600. Hinterlege in `owner.json` den Digest eines freigegebenen Provider-Images aus [Host/Dockerfile](https://github.com/Epic-Nova/Nova-Authentication-Providers/blob/HEAD/Host/Dockerfile) mit PHP 8.4 und numerischer UID 65532. Das Primary-Image muss KeyForge und NovaAuthenticationProviderService enthalten.
2. Erzeuge in einem **geprüften Checkout desselben Releases** aus [Nova-Authentication-Providers](https://github.com/Epic-Nova/Nova-Authentication-Providers) die beiden Pakete. Das folgende Beispiel nutzt Version 1.4.0. Es wird genau ein stabiles 1.x-Release ab 1.4.0 erwartet. Die Prüfsummen binden die beiden PHP-Dateien an ihre Manifeste. Die Freigabe des Quellstands und des Image-Digests liegt beim Betreiber.

    ```sh
    umask 077
    node package-providers.mjs "/absoluter/Pfad/zum/Arbeitsordner/providers" 1.4.0
    ```

3. Lege unter **secrets/providers/** das öffentliche CA-Bündel **ca.pem** sowie zwei separate KeyForge-Identitäten ab. **primary.crt** und **primary.key** benötigen den DNS-SAN **celestia**. **host.crt** und **host.key** benötigen **provider-host**. Verwende Server-Zertifikate als PEM-Kette mit dem Blatt zuerst und je einen dienstlesbaren, unverschlüsselten privaten Schlüssel. Der private CA-Schlüssel gehört hier niemals hin. Für Auth und Gateway muss das Zertifikat unter **secrets/edge/gateway.crt** eine von den beteiligten Images akzeptierte Kette für die Auth-Domain enthalten.
4. Lege unter **secrets/auth-api/** die Portal-Client-ID als UUID in **infra_portal_client_id** und einen eigenen 43 Zeichen langen Base64url-Wert aus 32 zufälligen Bytes in **infra_portal_client_secret** ab. Die übrigen Auth- und Gateway-Dateien stehen in der Mac-Anleitung.

## Prüfungen und Betrieb

Die Initialisierung erzeugt pro Installation zwei OAuth-Client-IDs, zwei Client-Geheimnisse, vier unabhängige Verbindungstoken und einen TOTP-Einrichtungsschlüssel im Verzeichnis **secrets/providers/**. Bewahre den vollständigen Satz verschlüsselt auf. Bei einer Lücke muss er wiederhergestellt werden. Vorhandene Zugangsdaten bleiben unverändert.

Der lokale Check prüft Verträge, Paket-Hashes, getrennte Geheimnisse und die TLS-Vertrauensketten der beiden internen Dienste. Die Platzierung und das Gateway verwenden authentifizierte HTTPS-Aufrufe. Der Provider-Host hat ausschließlich das Schreibrecht für seinen Heartbeat, der Primary liest das Register über KeyForge. Diese Wege bleiben im Docker-Netz. Die Auth-Migration legt Portal- und Mesh-Clients an. Eine neue Benutzeridentität und Administratorrechte müssen separat sicher eingerichtet werden.

Nach dem Start wartet der Installer bis zu 120 Sekunden auf die bestätigte Platzierung beider freigegebenen Pakete. Prüfe bei einem Fehler die private TLS-Kette, die Mesh-Registrierung und PHP 8.4. Der Platzierungstest ersetzt keinen persönlichen Anmeldeversuch über das VPN.
