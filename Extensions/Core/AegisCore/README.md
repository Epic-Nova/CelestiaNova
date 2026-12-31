# Native network dashboard

## Connect a client

1. Open **Connect to network**. Check the displayed gateway before choosing **Epic Nova**, **Local development** or a trusted second-party network.
2. Open the Nova ID approval page in a browser. Sign in, compare the code with the one displayed by Celestia and approve that device.
3. After the selected network confirms your administrator role, open **Dashboard** with Enter or F6. The client loads the same resource catalogue as the web dashboard. In the network map or resource browser, press F6 to switch to **Auth & CDN**. F6 there loads a fresh infrastructure snapshot. Select a record first if an operation declares a record binding. Writes require confirmation. **Refresh Mesh nodes** reads the remote registry using the same session.
4. For an enrolled network, open **Manage network traffic**, then **Load targets**. Review a new weight, take a service out of rotation, or restore a previously offline instance. **Confirm change** sends the one-use approval within 30 seconds. Reload to verify. The [operator setup](../../Orchestrators/CoreOrchestrator/Content/InfrastructureBoot/deploy/celestia/MESH-CONTROL.md) requires a separately enabled mTLS listener, the selected network's elected Primary and an explicit account and target allowlist.

The gateway deployment needs the published native login, discovery,
`authentication.validate`, `authentication.logout` and
`network-admin.mesh.snapshot` operations. Republish through
`php artisan nova:publish-api-schema` on an existing Auth deployment. Auth API's
`RoleSeeder` supplies `com.epicnova.roles.network-administrator`. Grant that
role explicitly to the intended account in the chosen network. Each protected
operation still requires permission under its own API policy. A dashboard
login never authorizes direct commands to managed hosts.

CanvasCore renders the network views in Rust with Ratatui. Aegis owns the device grant, credential, allowlisted HTTPS transport, review and upload state. The terminal receives display fields and opaque local action names. Only the user code is displayed for browser approval. The private device code, bearer and review ticket stay outside the view. Each operator view checks the signed-in generation while open and again when a choice returns.

## Manage infrastructure

The [Primary](../../Orchestrators/CoreOrchestrator/Content/InfrastructureBoot/deploy/celestia/dashboard.py) publishes version 1 of the catalogue through the selected Gateway. The network administrator role allows sign-in. Account grants determine the visible networks, service instances, website zones, worker commands and KeyForge downloads. An empty list means no visible resources. Check the [Mesh control setup](../../Orchestrators/CoreOrchestrator/Content/InfrastructureBoot/deploy/celestia/MESH-CONTROL.md) and the account in `CELESTIA_DASHBOARD_FILE` if access is denied. Run the [operations workers](../../Orchestrators/CoreOrchestrator/Content/InfrastructureBoot/deploy/celestia/dashboard_ops.md) for operational resources.

The authenticated **Infrastructure** view gets its menu titles, descriptions and empty states from the Primary's [shared menu definitions](../../Orchestrators/CoreOrchestrator/Content/InfrastructureBoot/deploy/celestia/dashboard-menus.json). The local Canvas menu opens that authenticated view. In a dashboard operator grant, use `"menus": ["vpn", "certificates"]` to make both entries discoverable even before assigning a device. This setting grants no access to devices or files. It requires a network assignment. Only authorized resource rows can supply actions.

1. The initial map groups the visible networks into Internal, First party, Second party and Third party. Tab switches between the map and list. Use / to search, Enter for details and Enter again for the selected network, host or service. Press R to refresh. F2 toggles the resource browser.
2. Check the environment, deployment and Primary term. Move focus with Tab or Shift+Tab. Use the left and right arrows on **Section**, **Network**, **Resource** and **Properties**. The network selector includes the party and network ID. Each page contains at most 512 entries. The client collects up to 2,048, rejecting a changed scope, duplicate ID or inconsistent pagination.
3. Choose an **Action**, press **Open action** and fill in the required fields. Text, multiline input, whole numbers, choices, hidden codes and website files are supported. A `!` marks potentially disruptive changes. Only the authenticated operator route receives the resulting JSON. The catalogue cannot select a shell command, a different origin or a local path.
4. Choose **Review request**. Read the Primary's preview and any additional pages. **Confirm change** sends a one-use ticket valid for at most 30 seconds. On conflict, expiry or a lost response, refresh and check the actual state before starting over. A worker may have accepted a job that is still running. **Refresh network** shows its published status.
5. Press Esc to cancel an edit, back out of a map or return to the network session from the resource browser. Leaving the dashboard discards its pending review. Switching networks or losing administrator rights invalidates that session's controls.

### Websites

Open **Websites → Add a website** to register an authorized name. Review the required delegation, addresses and TXT challenge. **Upload release** accepts an absolute local path to a built `.html` or `.zip` file up to 16 MiB, or a staged 64-character lowercase SHA-256 digest. If available, the Legal and Nova Login switches start off. Leave the optional page name blank for automatic placement.

**Stage and review** uploads a copy to the protected staging slot for this account and site. The client authenticates every 10,752-byte block and compares the final hash with the local file. It sends the digest and chosen options for review. The path stays local. Cancelling leaves any transferred data unpublished. A new upload restarts the slot. Transfers run in the background. Use **Cancel upload** to stop sending blocks.

Block starts are spaced by at least 110 ms. Only an explicit Gateway rate-limit response (HTTP 429 with the ValveCore error envelope) retries a block, after one and then two seconds, with a six-retry budget per file. A lost response, other error, review or confirmation never triggers automatic replay.

A 16 MiB file needs 1,561 sequential requests and about 172 seconds even on a fast connection. At 200 ms per complete request it takes over five minutes, beyond the maximum native session lifetime. Start with a fresh login, allow time to review, and use a smaller ZIP or a previously staged digest on slower connections. An expired session stops the transfer. Sign in again and check the staged state before restarting. Partial uploads do not resume.

Confirming the staging operation leaves the live site unchanged. Use **Check DNS** and the separately confirmed publish action when available. Only configured domains, targets and operations are accepted. Shared service and DNS changes continue to use their respective Primary.

### VPN and certificates

[KeyForge](../../Orchestrators/CoreOrchestrator/Content/InfrastructureBoot/deploy/celestia/dashboard_keys.md) can publish personal WireGuard profiles and approved public certificates. Open **All sections → VPN profiles** for WireGuard or **All sections → Certificates** for PEM files. An empty view shows the next step for the selected network. If the private worker cannot be reached, check its status and refresh. Select the intended network and device, then **Open action**. Enter your own fresh two-factor code for a protected download. The input is masked. **Download** saves a new file under `~/CelestiaDownloads` on Linux and macOS, or `%USERPROFILE%\CelestiaDownloads` on Windows. The client never imports a profile or changes the trust store automatically.

The directory must be private. Unix permissions are `0700` for the directory and `0600` for files. Windows uses a protected owner-only file ACL. Existing files are never replaced. Verify a root certificate's fingerprint independently before trusting it. A `.conf` contains your device's private key. Keep it private and revoke the peer if the file is lost. The client rejects private-key PEMs, unsafe file names and configuration hooks.

### Verification

Run the following checks from the CelestiaNova root on Linux after a Production build.

```sh
cmake -S Extensions/Core/AegisCore/Tests -B /tmp/aegis-tests
cmake --build /tmp/aegis-tests
ctest --test-dir /tmp/aegis-tests --output-on-failure
# Set CELESTIA_TEST_BINARIES to select a different Linux build output.
python3 -B Extensions/Core/AegisCore/Tests/MeshClientPty.py
```

The C++ tests cover empty menus, unauthorized networks, changed page scopes, malformed two-factor fields, schema and input errors, paging, upload acknowledgements, retry limits and hash verification, path restrictions, WireGuard content and exclusive file creation. The terminal test uses the real Ratatui client and mTLS Primary with local Auth and Gateway fixtures. It checks that a current role denial overrides an older administrator token. It exercises weight changes, third-party registration, recovering from a simulated Gateway throttle while staging an HTML file with the Legal option, downloading a public CA certificate and opening the VPN menu with no assigned profile. It never publishes the test website. Real-account approval, production VPN issuance, WAN transfer time and native Windows and macOS file handling require separate acceptance.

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
