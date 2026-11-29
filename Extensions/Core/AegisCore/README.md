# Native Network Dashboard

Open **Network Dashboard** from Canvas. Select **Auth** or **CDN**, then
choose an operation. Published list and detail fields appear as columns.
Where an operation declares a record binding, select the record from the
corresponding list before opening the operation. Writes have a separate
confirmation step. Use **Celestia Instances** to open the Mesh view.

Open **Network sign-in** and select **Sign in with Nova ID**. Open the browser
approval page, sign in with your Nova ID, and confirm the code shown by
Celestia. When approval arrives, open **Network Dashboard** to load the Auth
or CDN views available to your Account. The Mesh registry also uses the
current operator's access. **Local test sign-in** stays available in explicit
local test mode and creates only a local session.

Set `CELESTIA_NETWORK_DASHBOARD_ORIGIN` to the Gateway HTTPS origin, with no
path. Set `CELESTIA_NOVA_ID_PORTAL_ORIGIN` when the browser approval page uses
a different HTTPS origin. The Windows local launchers default to the loopback
Gateway on port 18080 and Novaverse on port 4331. Set either origin before
launching to override it. Plain HTTP requires explicit loopback test mode.
CDN operations use the production release. Set
`CELESTIA_NETWORK_DASHBOARD_ENVIRONMENT=development` to use the testing deployment.
The Auth deployment must set `NATIVE_DEVICE_VERIFICATION_URI` to the trusted
browser approval origin followed by `/network/device/` and publish the native
device operations through the Gateway.

Canvas reads the same version 1 Auth and CDN dashboard publications as the
Network Portal. Auth operations are resolved through authenticated Discovery
and bound to the published method and path by the Gateway. CDN follows the
published, allowlisted CDN contract. The configured servers enforce the
current permission on each protected request.

Aegis uses the public native device grant over the Gateway. KeyForge generates
an S256 proof for each attempt. The native app holds the proof verifier and
short-lived operator bearer in memory. The bearer is scoped to the configured
Gateway. Signing out clears the local session and requests server revocation.
Celestia keeps an outgoing HTTPS request open for approval and receives the
result as soon as the browser approves. A pending request renews after its
20-second wait.
The Auth API grants each protected operation according to current Account
permissions and the applicable resource policy.
