# Celestia Developer

The macOS menu-bar window controls one private development workspace. Add several services to the same profile when you want them to share a reset clock and database fixtures. Use a separate profile and server workspace for unrelated projects.

## Start on the Mac

1. Enroll the device with its own development WireGuard profile and client certificate. Install the private profile issued by the sandbox operator in a user-only folder. The **Profiles** link opens the existing dashboard VPN section. The app does not import an administrator tunnel or grant new privileges.
2. From the CelestiaNova checkout run the following. The desktop entry builds only the SwiftUI app with the selected Xcode toolchain. It requires macOS 13 or later and Python 3.10 or later.

~~~sh
chmod 700 "$HOME/.celestia-dev"
chmod 600 "$HOME/.celestia-dev/client.json"
bash Celestia.command --desktop
~~~

Supply an absolute JSON path after --desktop to select another workspace. Quit the previous window first. An example device profile follows. Replace all paths, ports, addresses and identities with the enrolled values. Keep the profile outside the repository. No production credentials belong in this file.

~~~json
{
  "name": "Identity development",
  "origin": "https://10.90.10.1:9443",
  "server_ip": "10.90.10.1",
  "vpn_ip": "10.90.10.2",
  "vpn_name": "Nova Development",
  "auto_vpn": true,
  "ca_file": "/private/dev/ca.pem",
  "cert": "/private/dev/device.pem",
  "key": "/private/dev/device.key",
  "workspace_token_file": "/private/dev/device.token",
  "packages": "/private/dev/packages.json",
  "projects": {"auth-api": 8000, "gateway": 8081}
}
~~~

3. In **Projects**, add a service ID and its localhost TCP port. Only enroll ports you control. The agent checks those specific listeners every eight seconds. Start a service on 127.0.0.1. The agent asks macOS to bring up the named VPN and authenticates to the workspace. If WireGuard.app does not expose a controllable network service, activate the profile in WireGuard. The existing tunnel address is detected independently. Set auto_vpn to false to connect manually.
4. **Save private database settings** creates a mode-0600 file next to the client profile. The owner gets client.db.env for PostgreSQL and, where provisioned, client.auth.env for the Auth API. Use these in the local development process only. Refresh them after a reset. Guest PostgreSQL access is read-only. Guests never receive Auth credentials. The app leaves project files alone.
5. The listed VPN ports belong to server_ip. A guest connects through the same address with their own identity. Choose **Guests** to share one service for an hour. Database access is off unless selected. Revoke removes future access and the relay rechecks active streams. The server limits invitations to eight hours. An invitation does not replace API authorization.
6. In **Promote**, select a signed bundle by its outbox folder. The package client needs origin, cert, key, ca_file, outbox, upload_token_file and promotion_token_file for the private development/testing registry. Upload, check the exact service and stage, then provide the reviewed report hash. Promote authorizes only the next step. A publisher delivers identical bytes to the receiving registry. The Mac cannot approve Production. Follow the [release ladder](../PROMOTION.md).

## Host setup

Run one controller per private workspace on a dedicated Linux development host with Docker Compose v2. The controller needs access to its own development Docker daemon. Isolate that daemon from all production resources. Put each controller's state file in a separate operator-owned mode-0700 directory on persistent storage. The server JSON and token files must be mode 0600. The certificate must cover the controller origin. Use a dedicated test CA and a unique random token with at least 32 characters per enrolled device. The client map keys are lowercase SHA-256 values of the DER device certificates.

Pin the exact WireGuard /32 per device in AllowedIPs on the host. Require traffic from those addresses to arrive through that WireGuard interface in the host firewall. Bind the controller and public (workspace-facing) relay ports to that interface only. Block direct peer-to-peer connections and access from other networks. A device relay listens only on its VPN address and accepts only the controller address. Never choose a production or shared Testing network, state path or Docker context. Choose a dedicated private /24 and distinct ports per workspace. Allow the private bridge to reach the controller's local-service relays. Keep other host services firewalled off from that bridge.

The following template deliberately lacks usable credentials and image hashes. Resolve each image digest from the approved development artifacts, pull it into the isolated daemon, and pin the SHA-256 of every reviewed SQL migration or fixture. A complete company sandbox needs the actual application images and their reviewed settings.

~~~json
{
  "environment":"development", "deployment":"testing",
  "bind":"10.90.10.1", "port":9443, "subnet":"10.225.42.0/24",
  "ca_file":"/etc/nova-dev/ca.pem", "cert":"/etc/nova-dev/workspace.pem", "key":"/etc/nova-dev/workspace.key",
  "state_file":"/var/lib/nova-dev/identity/state.json", "owner":"alice",
  "clients":{
    "OWNER_DER_SHA256":{"id":"alice","vpn_ip":"10.90.10.2","token_file":"/etc/nova-dev/alice.token"},
    "GUEST_DER_SHA256":{"id":"bob","vpn_ip":"10.90.10.3","token_file":"/etc/nova-dev/bob.token"}
  },
  "postgres":"postgres@sha256:PIN_POSTGRES_17",
  "redis":"redis@sha256:PIN_REDIS",
  "db":{"public":15432,"backend":25432},
  "mariadb":{"image":"mariadb@sha256:PIN_MARIADB","public":13306,"backend":23306},
  "seeds":[{"file":"/etc/nova-dev/seed.sql","sha256":"PIN_TEST_SQL"}],
  "services":{
    "auth-api":{"image":"registry.test/auth@sha256:PIN_AUTH","port":8080,"public":18000,"backend":28000},
    "gateway":{"image":"registry.test/gateway@sha256:PIN_GATEWAY","port":8080,"public":18001,"backend":28001}
  }
}
~~~

From the workspace directory run under supervision with automatic restart on failure.

~~~sh
python3 -IB server.py /etc/nova-dev/identity.json
~~~

The example seed.sql is a minimal fixture, not a copy of the company's databases. Add audited SQL files in dependency order. The stock Auth image must support php artisan infra:install-auth from its working directory. When Auth is configured its isolated MariaDB and one-shot bootstrap migrate AuthConnection and RestrictionsConnection and seed the Laravel definitions even if the API runs on the Mac. Sandbox-only keys and passwords change each generation. Supply no production URLs, external credentials, PII or export dumps. The manifest does not accept arbitrary bind mounts, image tags, hooks or remote database locations from the desktop.

## Routing and failure handling

~~~mermaid
flowchart LR
  Mac["Private Mac workspace"] -->|"WireGuard + mTLS"| Control["Workspace controller"]
  Guest["Invited device"] -->|"Own VPN address"| Relay["Service relay"]
  Control -->|"Lease and grants"| Relay
  Relay -->|"Configured service is local"| Local["Mac loopback"]
  Relay -->|"Hosted dependency"| Stack["Private Compose project"]
  Stack --> DB["PostgreSQL, MariaDB and Redis"]
  Stack -->|"Selected local dependency"| Relay
~~~

The controller omits the selected project from the hosted services. The sandbox application images must read NOVA_SERVICE_HOST and NOVA_SERVICE_PORT with the service ID uppercased and dashes replaced by underscores, for example NOVA_AUTH_API_HOST. For hosted dependencies this is Docker DNS. For local overrides it is the bridge gateway and relay port. The relay forwards TCP and preserves the application protocol. Services must still validate development/testing tokens and use the correct service TLS name. If the configured local service stops or misses its 45-second heartbeat, its route is blocked. Explicitly remove the local project to return it to hosted compute.

A heartbeat alone cannot keep the clone running. After 30 minutes without workspace traffic the controller stops compute. Wake resumes the same generation. Seven days after creation, the controller blocks routes and retires only that randomly named private Compose project and its volumes. An active workspace starts again. An idle one seeds on next wake. No guest grants survive. An unsuccessful reset reports failed, keeps routes closed and retries after a minute. Check the controller journal and the exact project labels before intervening. Avoid printing the state file or container environment because they contain test credentials.

**Acceptance** checks include service detection, device-bound mTLS, TCP forwarding, idle pause, guest expiry, changed test keys, failed reset and release approval. A macOS run, a real WireGuard route and the complete container lifecycle remain integration checks for the target infrastructure.
