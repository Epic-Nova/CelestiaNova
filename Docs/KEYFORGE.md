# KeyForge credential contract

KeyForge is the only component permitted to resolve `keyforge://` references.
Content packs, Canvas menus, ContentForge state, TerminalAgent commands and
logs retain only public metadata or references.

[Geschützte Downloads und Geräteprofile](KEYFORGE-DOWNLOADS.md) · [Schema für VPN-Explorer und Zertifikate](Zusammenfassung/04-Dashboard.md#keyforge-katalog-und-vpn-downloads)

## Fleet bootstrap

The [empty Ubuntu daemon](../Tools/DeploymentKit/fleet/README.md) reads its renewable workload JWT from the private enrollment mount. The [fleet adapter](../Tools/DeploymentKit/fleet_secrets.py) requests each credential via `POST /v1/kvs/read` with the enrolled shard and exact permitted key. The AMQPS client looks up its own login at connection time and renews the connection every five minutes. RabbitMQ enforces a separate read-only ACL for the instance queue. Release metadata, assignment reports, election reads and external downloads use distinct grants. Missing KVS access fails closed. The bootstrap process does not place tokens in broker messages, status output or release payloads.

## Local stores

On Windows, KeyForge protects its local vault at
`Content/.runtime/keyforge-v1.dpapi` with DPAPI CurrentUser. It is not
portable and must remain outside source control. `Configs/KeyForge/LocalVault.json`
contains only non-secret endpoint wiring. Seed a bootstrap secret through
`Utilities/Initialize-KeyForgeBootstrap.ps1`; it is never printed or written
to JSON.

When `CELESTIA_LOCAL_TEST_MODE=1` is configured, KeyForge derives the local
`/api/v1/oauth/provision-application`, `device-authorize` and `device-token`
endpoints from `CELESTIA_AUTH_API_BASE_URL`. The operator still supplies the
Auth API provisioning bootstrap secret interactively; endpoint convenience
does not weaken secret ownership.

For the local Auth API hosting pack, initialize
`keyforge://content/auth-api/oauth-provisioning-key` on the daemon with the
same value that is seeded as the Windows DPAPI bootstrap reference
`keyforge://bootstrap/auth-api/provisioning`. This value is required only for
KeyForge's idempotent OAuth application provisioning endpoint and is never
placed in Content or an `.env` default.

On Linux service mode, administrators place encrypted systemd credentials in
`/etc/celestianova/credentials`. systemd exposes decrypted values only in the
daemon's private credential directory. KeyForge reads references from there
and fails closed when a value is absent.

## OAuth and Nova ID

For every API integration, the owning extension requests an OAuth application
lease. KeyForge owns client ID/secret storage, obtains short-lived tokens and
makes the secret-bearing token request internally. Access tokens and client
secrets never cross an extension ABI, reach Canvas, status data or logs.

Interactive Nova ID uses the same broker: KeyForge starts device
authorization and returns only the verification URI, user/device codes and
expiry metadata. It later performs the secret-bearing device-token poll and
returns the short-lived access token only to the in-memory owning session.
The local-test exception requires explicit
`CELESTIA_LOCAL_TEST_MODE=1` and an exact configured local `/api/v1/` base;
production endpoints remain HTTPS-only.

## Local Nova ID bootstrap flow

The `auth-api` local content pack intentionally enables an additional,
container-local `NOVA_LOCAL_LOGIN_BYPASS` switch. It is for the VirtualBox
integration slice only and must not be copied to a public deployment profile.
It avoids needing an external credential-provider service while preserving the
normal Nova ID device-authorization sequence.

The local Auth API pack runs its two database migration groups and creates the
idempotent local administrator automatically after Compose starts. If an
operator needs to repair an existing legacy release manually, `celest status`
lists the active release path; replace `<release>` below with that path:

```bash
sudo docker compose -f <release>/compose.yaml exec -T laravel.test \
  php artisan nova:local-admin --name=Admin
```

The command prints the administrator's `Authenticatable identifier`. Use that
value to obtain a short-lived user bearer in Postman (the bypass means no
password is stored or sent):

```http
POST http://<vm-ip>:8081/api/v1/authentication/login
Content-Type: application/json

{
  "authenticatable_identifier": "<printed-uuid>",
  "provider_identifier": "com.epicnova.authentication_provider.local-bypass",
  "input": "local-test",
  "login_bypass": true
}
```

When Celestia displays a device verification URL, open it to read the
`user_code`, then approve it with the user bearer:

```http
POST http://<vm-ip>:8081/api/v1/oauth/device-approve
Authorization: Bearer <access_token>
Content-Type: application/json

{ "user_code": "<code-from-url>" }
```

Return to the Celestia Canvas or run `celest progress`; KeyForge polls the
device token internally and the Nova ID session becomes authenticated. The
user bearer and device code are short-lived; client credentials and the
provisioning key remain inside KeyForge only.

## Deployment materialization

KeyForge writes a remote runtime environment only to
`<release>/.runtime.env` with mode `0600`. It validates references, keeps
secret bytes out of command lines and output, and fails closed until an
authenticated stdin-only remote writer is available. Remote staging may occur
without that writer; remote Compose activation must not.

## Server certificates on Linux

KeyForge implements the server PKI portion of
[Internal-CA-Authority](https://github.com/Epic-Nova/Internal-CA-Authority)
in C++ with OpenSSL 3. See the [PIV guide](#piv-devices-on-linux) below and
the [comparison with the reference CA](Zusammenfassung/10-KeyForge-und-Hardware.md).
The offline adoption procedure below imports the existing root and its issuance index.
The software CA signs server leaves. It uses a P-256 root encrypted with a credential supplied by
the service manager. Keep the signing host and its backups restricted. A
service with both the CA files and that credential has signing authority.
Hardware custody, multiple-operator approval and automatic network-wide
trust distribution are separate deployment concerns.

Use a new private directory owned by the Celestia account. Inject a unique
random passphrase of 24–512 bytes as `keyforge_pki-ca-password` in
`CREDENTIALS_DIRECTORY`, corresponding to `keyforge://pki/ca-password`.
Supply secrets through systemd credentials or protected files. Keep them out
of command arguments, Compose documents and logs.

From the Linux package root with `jq` installed, run the following in Bash.
`init` is a one-time ceremony and refuses to replace an existing CA.

```bash
set -eo pipefail
export KEYFORGE_PKI_ROOT=/var/lib/celestianova/pki
install -d -m 0700 "$KEYFORGE_PKI_ROOT"
pki_action() {
  ./bin/CelestiaNova --load-extension keyforge --run-once "$@" | sed -n '/^{/p'
}
pki_action --keyforge-ca init
pki_action --keyforge-ca certificate | jq -er .certificate > celestia-ca.pem
openssl x509 -in celestia-ca.pem -noout -fingerprint -sha256
pki_action --keyforge-internal mlsrv1.epicnova.net
pki_action --keyforge-export internal/mlsrv1.epicnova.net | jq -er .publicKey > mail-spki.pem
pki_action --keyforge-export internal/mlsrv1.epicnova.net | jq -er .certificate > mail-chain.pem
pki_action --keyforge-ca list
```

For the [private RabbitMQ update channel](../Tools/DeploymentKit/fleet/UPDATE-KANAL.md),
use separate server and client credentials. Both use ECDSA P-256. The server
leaf has only serverAuth and the client leaf has only clientAuth. Reuse,
renewal, public export and revocation work independently by scope and ID.

```bash
pki_action --keyforge-internal rabbit.internal
pki_action --keyforge-client mirai.internal
pki_action --keyforge-export client/mirai.internal | jq -er .certificate > mirai.pem
# On rotation, deploy the replacement key and certificate together.
pki_action --keyforge-renew client/mirai.internal
```

Verify the root fingerprint out of band before installing `celestia-ca.pem`
in an operator trust store. The SPKI public key is useful for pinning.
The CLI export contains public data only. Private TLS leaf keys are stored
unencrypted with mode 0600 for the local TLS consumers. Bind-mount only the
specific certificate and key pair that a service needs. Never mount the PKI
root into a workload.

The root is valid for 3,650 days, internal leaves for 90 days. Ensure requests
reuse a verified leaf with more than 14 days remaining. A request within the
renewal window issues a replacement. Run checks regularly and restart the
gateway or recreate the mail profile to load updated files. Keep a protected
backup of the complete CA, index and issued files. Schedule trust migration
before the root expires.

To revoke an internal certificate, pass its issuance `id` from the inventory
to `--keyforge-revoke`. The signed CRL is regenerated. A revoked active
certificate requires explicit renewal. A typical incident sequence follows.

```bash
pki_action --keyforge-revoke "$COMPROMISED_ID"
pki_action --keyforge-ca crl | jq -er .crl > celestia.crl
pki_action --keyforge-renew internal/mlsrv1.epicnova.net
```

Distribute the CRL to relying parties that check revocation and regenerate it
before its seven-day validity ends. Restart affected consumers promptly.
Revoking public certificates is the external issuer's responsibility.

### Übernahme und archivierter Reset

Auf einem isolierten Signierhost mit Backup arbeiten. `KEYFORGE_LEGACY_CA_ROOT` verweist auf eine private Offline-Kopie der **eigenen** OpenSSL-CA. Das Verzeichnis und seine Unterverzeichnisse gehören dem ausführenden Dienstkonto mit Modus 0700. Darin liegen `certs/ca.cert.pem`, `private/ca.key.pem`, `index.txt`, `serial` und das alte Passwort als `import-password` ohne Zeilenumbruch, jeweils mit Modus 0600. Die veröffentlichte Beispiel-CA wird anhand ihres Fingerabdrucks abgelehnt. Jede jemals offengelegte CA ersetzen.

`pki_action --keyforge-ca adopt` benötigt ein frisches `KEYFORGE_PKI_ROOT`. Es prüft Aussteller, Laufzeit, Signatur, zum Zertifikat gehörenden Schlüssel, Seriennummern und OpenSSL-Index. Der alte Root-Schlüssel wird mit dem neuen KeyForge-Passwort verschlüsselt. `V`, `E` und `R` bleiben als Historie erhalten. Für gesperrte Seriennummern wird eine neue signierte CRL erstellt. Die alte Datenbank und der alte Zähler bleiben archiviert. Neue Ausstellungen verwenden zufällige Seriennummern. Alte Blatt-Schlüssel und aktive PIV-Zuordnungen werden nicht aus dem Index rekonstruiert.

`pki_action --keyforge-ca fingerprint` liefert den SHA-256-Fingerabdruck des aktiven Root-Zertifikats. Den Wert mit einem unabhängigen Nachweis vergleichen. Nur bei einer geplanten Außerbetriebnahme `--keyforge-ca reset-<bestätigter-SHA256-Hexwert>` verwenden. Diese Aktion archiviert Autorität, CRL und Index unter `archive/<sha256>` und deaktiviert die bisherige interne Ausstellung. Öffentliche Einträge bleiben erhalten. Ein neuer Root entsteht erst nach `init`. Zurücksetzen entfernt den alten Vertrauensanker nicht von Endgeräten. Vor der Umstellung alte Zertifikate widerrufen, CRL verteilen, Ablösung aller Dienste und Austausch des Vertrauensankers planen.

Für den PC ausschließlich das öffentliche Zertifikat aus `--keyforge-ca certificate` als PEM exportieren. Den SHA-256-Fingerabdruck außerbandig prüfen, dann im Betriebssystem oder im verwendeten Browser als vertrauenswürdige Stammzertifizierungsstelle importieren. Auch mit vertrauenswürdigem Root müssen Hostname und Laufzeit stimmen. Den privaten Root-Schlüssel niemals verteilen.

[Migrationstest mit einer eigens erzeugten CA](../Extensions/Core/KeyForge/Tests/AuthorityMigrationSmoke.py) · [Diensttunnel für Mail, DNS und KeyForge](../Extensions/Orchestrators/Networking/CoreDNSOrchestrator/Content/POSTGRES.md) · [Geplanter Dashboard-Katalog](Zusammenfassung/04-Dashboard.md#keyforge-katalog-und-vpn-downloads)

### Gemeinsamer Laravel-Schlüssel je Auth-Umgebung

Alle Auth-API-Instanzen und Queue-Worker derselben Umgebung brauchen denselben `APP_KEY`. Die Datenbankzugänge und der Laravel-Schlüssel haben verschiedene Lebenszyklen. Den Schlüssel pro Umgebung **einmal** auf dem gesicherten KeyForge-Rechner vorbereiten.

```bash
umask 077
# Ausschließlich für eine neue Umgebung ohne vorhandene Chiffretexte
printf '%s\n' '{"service":"authkey","cluster":"staging","provision":"new"}' > authkey.json
pki_action --keyforge-seed "$PWD/authkey.json"
```

Bei einer bestehenden Auth-API stattdessen `"provision":"import"` verwenden. Den vorhandenen `base64:…`-Wert für 32 Bytes ohne `APP_KEY=` in `KEYFORGE_IMPORT_DIRECTORY/auth-app-key` bereitstellen, Verzeichnis 0700 und Datei 0600. Keine Geheimnisse im JSON oder in Argumenten. Das Bundle `authkey-staging` enthält `auth-bindings.json` mit der Referenz `keyforge://content/auth-api/staging/app-key` und das private Credential `keyforge_content-auth-api-staging-app-key`. Dieselbe Datei geschützt je Ziel über den vorhandenen Credential-Kanal bereitstellen. Auf jedem Host für systemd getrennt verschlüsseln. Der Seed-Ordner selbst ist ein privater Bereitstellungsbereich, kein verschlüsseltes Archiv.

Im integrierten [InfrastructureBoot](../Extensions/Orchestrators/CoreOrchestrator/Content/InfrastructureBoot/scripts/auth-key.mjs) `CELESTIA_AUTH_CLUSTER=staging` und `CREDENTIALS_DIRECTORY` setzen. Ein fehlender oder abweichender Schlüssel stoppt diesen Bootstrap. Die lokale Einzelinstallation ohne Clusterangabe behält ihr bisheriges Verhalten. Den lokalen Generator nicht unabhängig auf mehreren Replikaten verwenden. Die private `auth.env` bleibt vor Zugriffen und Backups ohne Verschlüsselung zu schützen.

Für eine geplante Rotation erst alle Leser für die bisherigen und die neuen Schlüssel vorbereiten, dann Schreibzugriffe koordiniert umschalten, bestehende Daten neu verschlüsseln, Worker neu laden und alte Schlüssel erst nach erfolgreicher Prüfung aus dem Lesesatz entfernen. Laravel unterstützt `APP_PREVIOUS_KEYS`. Eine automatische Clusterrotation und der [zweite Schutz für VPN-Profile](Zusammenfassung/04-Dashboard.md#rollen-und-zwei-verschlüsselungsschichten) sind Folgearbeiten.

### Public certificates and external imports

Set `KEYFORGE_PUBLIC_ISSUER` to the absolute path of a protected executable
owned by the service user or root. The program and its parent directories
must be under administrative control. KeyForge invokes it with two arguments,
the lowercase DNS hostname and a fresh private destination directory. It has
ten minutes to place `fullchain.pem` (leaf first) and an unencrypted
`privkey.pem` there as private, single-link regular files. It must exit zero.
KeyForge verifies the key, DNS SAN, server usage, dates and trust chain with
OpenSSL's default trust store. Protect the runtime trust-store configuration.

The packaged [Certbot helper](../Extensions/Core/KeyForge/Content/request-public-certificate)
uses DNS-01. Install Certbot and the appropriate DNS plugin, configure a
non-interactive account and authenticator in `/etc/letsencrypt/cli.ini`, and
provide restricted DNS credentials and access to the Certbot state for the
issuer account. Ensure the zone's CAA policy permits the selected issuer.
The helper preserves a still-valid Certbot lineage when renewal is not due.
Use these commands only for domains you control.

```bash
export KEYFORGE_PUBLIC_ISSUER="$PWD/share/celestianova/bin/request-public-certificate"
pki_action --keyforge-public "$PUBLIC_HOST"
pki_action --keyforge-export "public/$PUBLIC_HOST" | jq -er .certificate
```

To use an existing provider instead, place the two files in a mode-0700
directory owned by the service account, both mode 0600. Set
`KEYFORGE_IMPORT_DIRECTORY` and run `pki_action --keyforge-import "$PUBLIC_HOST"`.
Import activates the verified pair. Arrange another import or configure the
issuer for renewal. The internal and public inventories are independent for
the same hostname. An unavailable public issuer causes an error.

### Gateway listener

Set `GATEWAY_DEFAULT_HOST` to the canonical DNS hostname and choose
`GATEWAY_TLS_SCOPE=internal` for private listeners or `GATEWAY_TLS_SCOPE=public`
for public listeners. Set `KEYFORGE_PKI_ROOT` and supply the matching
credentials or issuer. Leave `GATEWAY_TLS_CERT_FILE` and `GATEWAY_TLS_KEY_FILE`
unset in managed mode. The service asks KeyForge for the selected pair at
startup and stops if it cannot be verified. Leaving the scope unset retains
the existing manually configured listener behavior.

Address selection alone cannot identify public exposure through NAT or a
reverse proxy. Set the scope explicitly and restrict private listeners with
the appropriate bind address, routing and firewall rules. A private CA by
itself does not enforce network access.


## PIV devices on Linux

The [device adapter](../Extensions/Core/KeyForge/Source/PivDevice.cpp) uses
libykpiv.so.2 on demand. Build with libykpiv-dev 2.7.1 headers, OpenSSL 3
and the normal Linux toolchain. To bundle the library, set the three paths
below before using the normal packaging script. For a system installation
omit the library and license overrides. A build without headers still supports
server certificates. Use a PC/SC daemon, reader access and compatible PIV
firmware with key metadata. Keep application directories operator-owned.

```bash
export NOVA_YKPIV_INCLUDE_DIR=/usr/include/x86_64-linux-gnu
export NOVA_YKPIV_LIBRARY=/usr/lib/x86_64-linux-gnu/libykpiv.so.2
export NOVA_YKPIV_LICENSE=/usr/share/doc/libykpiv2/copyright
NOVA_SHIPPING_EXTENSIONS='corednsorchestrator;stalwartorchestrator;novagatewayservice' \
  bash Utilities/linux/build_and_package_linux.sh
```

Use the initialized CA and `pki_action` from above. Work on an authorized
enrollment host. Attach only the intended test device. Check the physical serial.
Provide `keyforge_piv-123-pin` (6–8 digits) and `keyforge_piv-123-management`
(32, 48 or 64 hex characters) in `CREDENTIALS_DIRECTORY`. Replace `123` with
the actual device serial. Use protected files owned by the operator. Test a
separate recovery device before provisioning production slots.

```bash
umask 077
request=$(mktemp)
printf '%s\n' '{"action":"inspect","serial":123,"slot":"9a"}' > "$request"
pki_action --keyforge-piv "$request"
```

A write request must include the exact confirmation string and an identity
approved by the operator. A successful write installs the certificate and
verifies the readback. This is a sample request for an empty slot.

```json
{"action":"generate","serial":123,"slot":"9a","role":"main","identity":{"account":"test","name":"Test User","email":"test@example.test","givenName":"Test","surname":"User","department":"Lab"},"confirm":"generate/123/9a"}
```

Only `account`, `name` and `email` are mandatory in `identity`. Use a lowercase
account identifier, slot and action. All changes require the current PIN and
management key. New keys use P-256, PIN always and touch always. The adapter
verifies a device-signed request and signs a one-year certificate. It does
not attest the device or automatically authorize the identity against Auth.

| Action | Required changes relative to the example |
| --- | --- |
| `generate` | Repeat on another empty serial with role `backup` for an independent credential. |
| `enroll` | Supply `expectedSpki` from independently checked inspection. Reuses an existing P-256 key and replaces the slot certificate. Back it up first. |
| `renew` | Same device, slot, identity and role. Supply active issuance ID in `sourceId`. This keeps the private key. |
| `rotate` | Use `sourceId` and another device with the same empty slot and identity. Verify the replacement before revoking the old ID. |
| `import` | Use an external encrypted PKCS#8 P-256 file `KEYFORGE_PIV_IMPORT_DIRECTORY/key.pem` (0600) and `keyforge_piv-import-password` (24–512 bytes). |
| `mirror` | Supply the same encrypted original key, `sourceId` of the imported credential and another empty device with the same slot. Copies share the exact certificate. |
| `resume` | Retry a pending write with the same target, role and identity. Omit `sourceId`. Inspect an unindexed key before considering enrollment. |

Update `confirm` to `action/serial/slot` each time. Use `--keyforge-ca list`
to check `piv` and `--keyforge-revoke ID` to revoke every issuance with the same
PIV key, including all its copies. Distribute the signed CRL and revoke sessions
in the relying systems. Rotate shared keys as a group. KeyForge retains the
request and certificate, and never exports an on-device private key. Manage
the external encrypted import and any recovery copies separately.

## Native service credentials

`--keyforge-seed /absolute/plan.json` prepares an owned 0700 subdirectory
under `KEYFORGE_SEED_ROOT`. Supply a protected 0600 plan. The
[native staging guide](Zusammenfassung/12-Setup-und-Staging.md) lists all
profiles. Keep seed output separate from the service credential directory.
Distribute only the individual files required by each consumer. SQL contains
credentials. The CLI never prints SQL, passwords or private keys. Repeating
a plan verifies existing files and refuses to replace a different identity.

New `mail`, `dnsdb` and `routing` plans produce a standalone
`postgresql.sql` headed `-- KeyForge PostgreSQL v2`. It includes the
[migrations and DNS seed](../Extensions/Core/KeyForge/Content/PostgreSQL).
Apply it with `psql -X -w -v ON_ERROR_STOP=1 -d postgres -f FILE` as a
local administrator. Keep the original bundle, including `postgresql.id`.
The generated SQL checks that identifier in the role comments on replay.
It preserves passwords and published DNS data. Stalwart owns its registry
bootstrap. Existing v1 bundles still verify byte for byte and their old SQL
remains single-use. Run `python3 Extensions/Core/KeyForge/Tests/NativeSeedSmoke.py PACKAGE --postgres`
from the repository to test a clean PostgreSQL cluster and replay as a
non-root user with the PostgreSQL 15 tools on PATH.

### Temporary Auth migration logins

The `api` bundle creates the MariaDB schemas and grants the runtime users
only `SELECT`, `INSERT`, `UPDATE` and `DELETE`. For a migration window,
prepare an independent `authddl` bundle. Use a fresh private seed root per
window. Set `host` to the database certificate name and `client` to the
exact private IPv4 address the writer sees for the migration job.

```bash
umask 077
printf '%s\n' '{"service":"authddl","cluster":"staging","host":"db.example.test","client":"10.77.0.4"}' > authddl.json
./bin/CelestiaNova --run-once --load-extension keyforge --keyforge-seed "$PWD/authddl.json"
```

1. Securely transfer `authddl-staging/provision.sql` and `teardown.sql` to
   the writer. **Both contain secrets.** Disable query logging for these
   credentials and use a local administrative socket. After applying the
   original `api` schema setup on a fresh writer, run
   `sudo mariadb --no-defaults --protocol=socket --skip-print-query-on-error < provision.sql`.
2. Provide only the migration job with `migration-bindings.json` and
   `keyforge_mariadb-staging-migration-auth` and
   `keyforge_mariadb-staging-migration-restrictions` through KeyForge.
   Resolve the two password references privately, mount the trusted CA
   at `/run/trust/internal-ca.pem`, and ensure connection URLs and cached
   Laravel settings do not override the bindings. Run the Auth-API
   installer `php artisan infra:install-auth --with-profile --force --no-interaction`
   with the approved profile, provider manifest and application key.
   Each login requires TLS and has DML, `CREATE`, `ALTER`, `INDEX` and
   `REFERENCES` on its own schema. Neither login can drop a database or
   grant privileges.
3. Stop the job and close its connections on success **or failure**.
   Use `sudo mariadb --no-defaults --protocol=socket --skip-print-query-on-error < teardown.sql`
   on the same writer. Confirm both logins are gone and remove the temporary
   job credentials. Start normal service with the original `api` bindings.

Both SQL operations check the two account identities before making changes.
The same scripts can be retried after interruption. A conflicting login
aborts the operation. Inspect the accounts locally before further action.
MariaDB commits account changes separately. Do not edit users concurrently.
Run `NativeSeedSmoke.py PACKAGE --native` with the PostgreSQL 15 and
MariaDB 10.11 tools on PATH to exercise both database setups and cleanup.

### MeshCore and Gateway PostgreSQL logins

The [control database installer](DATENBANKSTART.md#1-postgresql-für-meshcore-und-gateway) can generate a `control` request with one login per service and node. Review the [manifest](../Extensions/Orchestrators/CoreOrchestrator/Content/InfrastructureBoot/deploy/control-databases.example.json) before generating it. KeyForge writes a separate random password for each login in `control-<cluster>/keyforge_postgresql-control-<login>`. Use the complete private bundle only during provisioning. Deliver the relevant credential to each node individually. The installer assigns database privileges. This seed issues no implicit membership or database administrator rights.
