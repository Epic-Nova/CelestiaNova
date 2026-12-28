# KeyForge credential contract

KeyForge is the only component permitted to resolve `keyforge://` references.
Content packs, Canvas menus, ContentForge state, TerminalAgent commands and
logs retain only public metadata or references.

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

The [Internal-CA-Authority](https://github.com/Epic-Nova/Internal-CA-Authority)
workflow is implemented in KeyForge with OpenSSL 3. This software CA signs
server leaves. It uses a P-256 root encrypted with a credential supplied by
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
