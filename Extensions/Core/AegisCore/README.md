# Native network dashboard

## Connect a client

1. Open **Connect to network**. Check the displayed gateway before choosing **Epic Nova**, **Local development** or a trusted second-party network.
2. Open the Nova ID approval page in a browser. Sign in, compare the code with the one displayed by Celestia and approve that device.
3. After the selected network confirms your administrator role, open **Network Dashboard**. Select **Auth** or **CDN**, then an operation. Select a record first if the operation declares a record binding. Writes require confirmation. **Refresh Mesh nodes** reads the remote registry using the same session.
4. For an enrolled network, expand **Manage network traffic** below the Mesh list, then **Load targets**. Review a new weight, take a service out of rotation, or restore a previously offline instance. **Confirm change** sends the one-use approval within 30 seconds. Reload to verify. The [operator setup](../../Orchestrators/CoreOrchestrator/Content/InfrastructureBoot/deploy/celestia/MESH-CONTROL.md) requires a separately enabled mTLS listener, the selected network's elected Primary and an explicit account and target allowlist.

The gateway deployment needs the published native login, discovery,
`authentication.validate`, `authentication.logout` and
`network-admin.mesh.snapshot` operations. Republish through
`php artisan nova:publish-api-schema` on an existing Auth deployment. Auth API's
`RoleSeeder` supplies `com.epicnova.roles.network-administrator`. Grant that
role explicitly to the intended account in the chosen network. Each protected
operation still requires permission under its own API policy. A dashboard
login never authorizes direct commands to managed hosts.

## Trusted endpoints

The built-in entries are `epic-nova` at `https://gateway.api.epicnova.net`
and `local-dev` at `https://localhost:8443`. Use `Configs/networks.json` for
a different HTTPS loopback port or second-party gateways. Restrict write
access to this file to trusted administrators. The network ID and exact HTTPS
origin must both match the catalogue before selection or session restore.
Legacy direct login via `CELESTIA_NETWORK_DASHBOARD_ORIGIN` also requires a
catalogue entry.

The Auth API setting `NATIVE_DEVICE_VERIFICATION_URI` must match the browser
approval origin followed by `/network/device/`. The origin defaults to the
gateway. For Epic Nova, set
`CELESTIA_NOVA_ID_PORTAL_ORIGIN` when the trusted HTTPS portal uses a different
origin. Second-party approval stays at that network's gateway.

The local developer client automatically uses the browser listener at
`http://127.0.0.1:4321`. The development overlay sets
`NATIVE_DEVICE_VERIFICATION_URI=http://127.0.0.1:4321/network/device/` in
Auth API. Only the local browser approval page can use this HTTP exception.
The local gateway still requires trusted HTTPS, including for device
authorization and token exchange. Local development uses the CDN testing
deployment. Elsewhere, set `CELESTIA_NETWORK_DASHBOARD_ENVIRONMENT=development`
to select testing.

## Session lifetime and storage

KeyForge generates a fresh S256 PKCE proof for each sign-in attempt. Aegis
waits for approval in outgoing requests of up to 20 seconds each. It sends
the resulting operator bearer only to Auth, CDN and the exact Mesh control
POST route at the selected gateway. Aegis validates the session through the published Auth operation and
matches the server's reply to this exact account and token. Auth checks the
token and intersects its issued roles with current membership. Aegis refreshes
this check after 10 seconds during use. The UI expires a successful check
after at most 15 seconds and locks on a failed check. The server independently
checks protected requests. A network change drops pending approvals and
cached UI results.

**Options → Remember login** asks KeyForge to retain the selected network
and a verified short-lived bearer in the current user's secure desktop
storage. Windows uses DPAPI, macOS uses Keychain and Linux needs a desktop
Secret Service with `libsecret-1.so.0`. Unsupported or unavailable storage
leaves the session in memory. The options file contains no password or
bearer. Reopening Celestia requires a fresh server check. The original
five-minute token limit remains in force and a new sign-in is required
after expiry. No refresh token or cached administrator grant is stored.

**Sign out** or **Disconnect** clears local credentials and requests
server revocation. A server that is unreachable at sign-out still enforces
the original expiry. **Quit** preserves an opted-in short-lived login.

The separate local-test bypass requires an explicitly enabled, disconnected
test environment and a loopback Auth API. It is unavailable to UI clients or
after network selection and cannot grant network administrator status.
