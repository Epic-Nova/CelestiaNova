# Local Novaverse and Auth API integration

This profile connects the existing Windows workspaces to the native Celestia Nova daemon. It does not deploy production services, recreate Docker stacks, reset databases, or enable local authentication bypass.

## Addresses

| Surface | Local address |
| --- | --- |
| Novaverse | http://127.0.0.1 |
| Auth API | http://127.0.0.1:8000 |
| Celestia read-only status | http://127.0.0.1:9080/api/v1/status |
| Local gateway | http://127.0.0.1:9081 |
| Gateway readiness | http://127.0.0.1:9081/_celestia/health |
| Public service status | http://127.0.0.1/status |

Use the numeric loopback address. This computer can route `localhost` to a separate Apache installation.

## Setup and lifecycle

The existing Novaverse and Auth API Docker services must be running. The native development build must exist in `Binaries`. `Configs/LocalIntegration.json` resolves the two application folders relative to the common workspace. Content packs point at the existing local Sail sources and retain their `.env` files; the local profile does not invoke release deployments or migrations.

Initialize missing Auth API signing material with its local-only `jwt:generate-keys --write-local-env` command. It preserves existing keys and emits no private material. Private RSA parameters remain in Auth API. Then run, from the Celestia source directory:

```powershell
.\Utilities\LocalIntegration\Initialize.ps1
.\Utilities\LocalIntegration\Start.ps1
.\Utilities\LocalIntegration\Test.ps1
.\Utilities\LocalIntegration\Stop.ps1
```

Initialization imports only the dedicated `KEYFORGE_OAUTH_PROVISIONING_KEY` into the current Windows user's DPAPI vault. It refuses to overwrite an existing vault. Never copy private RSA parameters or the vault into content packs, version control, status reports, or another user's profile.

The hidden worker holds a single-instance mutex, starts the daemon, checks listener ownership, and publishes measured health every 30 seconds. The daemon writes its snapshot every 15 seconds with atomic replacement. Runtime process metadata and sanitized logs live in ignored `Content/.runtime/local-integration`. Stop requests use a scoped stop file; ordinary shutdown drains active work before unloading modules. The worker stops reporting when its daemon exits. It does not stop the application databases or delete volumes.

KeyForge provisions a dedicated `celestianova-local-registry` OAuth application with mesh registry read/write scopes. MeshCore sends authenticated heartbeats every 30 seconds; the Auth API expires them after 45 seconds. Registry membership is distinct from an authenticated remote peer connection. The Windows host registry identity is separate from the remote-management operator. The management client uses a dedicated, scoped machine identity stored by KeyForge; it does not grant a personal Nova ID account administrator rights.

## Gateway and firewall scope

The Windows gateway binds only `127.0.0.1:9081`. `/api/v1/*` forwards to Auth API on port 8000; other application requests forward to Novaverse on port 80. Targets are fixed. Original upstream status codes and browser cookies are preserved. Add `127.0.0.1:9081` to the local Novaverse `SANCTUM_STATEFUL_DOMAINS` while retaining existing entries.

NovaFirewallService evaluates gateway requests: loopback peers, allowed hosts and methods, safe relative paths, bounded bodies, and unambiguous HTTP framing. It rejects tunneling, conflicting transfer framing and unsafe targets. This is application ingress protection, not an operating-system firewall policy. Direct application ports retain their existing authentication and network configuration. The local gateway currently supports bounded HTTP request/response traffic, not WebSocket tunnels or distributed rate-limit synchronization.

The public status feed uses its own Novaverse secret with redirects disabled. The Windows worker publishes only measured KeyForge, gateway and ingress-policy health. The Auth API container agent independently publishes Auth API component health. Missing or older-than-90-second reports become unknown. Gateway health includes real readiness probes of both local applications and expires stale probe results; bootstrap vault readiness does not claim remote authorization has been probed. No uptime percentage is invented for unmeasured services.

Production requires a separate reviewed deployment profile, TLS ingress, host firewall policy, remote trust and signed release configuration. This profile intentionally changes none of those systems.

## Auth API service status

The public Auth API entry has eleven separately measured components: runtime, Supervisor, authentication database, restrictions database, application database, Redis, signing, password provider, SMTP transport, mail queue and mail worker.

The Celestia agent inside the Auth API container collects the protected Auth API health endpoint every 30 seconds using its dedicated machine identity and `service.health.read` permission. It publishes through a separate reporter credential restricted to the Auth API parent and its eleven fixed components. This collection continues when the Windows daemon or management window is closed. The Windows profile disables duplicate Auth API publication with `publishAuthApiStatus: false`. Failed collection is a new failure observation; it does not renew earlier successful component measurements. The publisher forwards only fixed component identities, states, timestamps and measured durations. No raw probe exceptions, logs, database addresses or credentials enter the public feed.

Detailed probes are protected before they run. Database and Redis checks use bounded isolated connections. Signing is tested with a synthetic sign/verify roundtrip. SMTP is checked by connection, TLS and authentication without sending a message; this does not prove inbox delivery. Successful SMTP observations are cached for 20 seconds and failures for 10 seconds, retaining their original observation times. This keeps the 30-second collector and publisher cycles within the 90-second freshness window. The dedicated mail worker emits a shared-cache heartbeat from its actual queue loop. Queue backlog and failures are measured separately from worker liveness. Queue and worker probes run before SMTP so a slow or timed-out mail connection cannot consume their probe budget; SMTP failures remain visible.

Supervisor already runs the Auth API's PHP process inside its Linux container. The local app configuration exposes only a private Unix socket owned by the application user with mode 0700. The health probe calls the fixed read-only process-info operation. It does not provide public Supervisor control. The separate mail-worker container retains Docker restart ownership. The native Windows Celestia process remains under the local integration worker's lifecycle; Linux Supervisor is not presented as supervising that Windows executable.

The Novaverse parent and component pages use real observation freshness. An unknown, stale or failed component cannot leave the parent falsely operational. Recent check-duration charts contain at most 60 accepted measured samples; they do not claim normal login performance or an unmeasured uptime percentage.

## Container instances and Windows remote management

Celestia runs as a native Linux agent inside each existing application container, alongside its PHP process. Supervisor owns both local processes. MariaDB and Redis retain their existing containers and volumes; they are health-monitored, without an additional Celestia agent installed in the database image.

| Instance | Windows management endpoint | Container discovery identity |
| --- | --- | --- |
| Auth API | http://127.0.0.1:9181 | auth-api-local |
| Novaverse | http://127.0.0.1:9182 | novaverse-local |

The management ports are published only on Windows loopback. The app agents also share a private Docker management network. Each agent has its own private machine credential, copied into its runtime directory with owner-only permissions. Runtime artifacts are staged inside each application workspace to avoid Docker Desktop cross-project bind inconsistencies.

Build and deploy the agents with `Utilities/LocalIntegration/DeployContainerAgents.ps1`. This updates only the application services, preserves database volumes and the separate mail-worker container, and runs the isolated Linux agent tests before deployment. Application restarts can briefly interrupt requests.

Open `Open-Celestia-Remote.cmd`, or run `Utilities/LocalIntegration/OpenClient.ps1`, to launch the Windows management window. In MeshCore, discover the instances and select the Auth API or Novaverse connection. Discovery verifies the actual endpoint identity. Connecting performs authenticated network requests and loads live process status, capabilities and allowed actions. Connected status refreshes every fifteen seconds. Disconnect clears the peer and prevents late responses from restoring the connection.

The implemented management action is a scoped PHP-process restart on the selected application instance. Its queued response is followed by live completion polling; accepting an action is not displayed as proof of completion. The client cannot submit arbitrary commands, target another program or access raw application logs. The mail worker remains managed by Docker and is not advertised as an available Supervisor restart action.

KeyForge reuses unexpired OAuth tokens in bounded process memory, with exact endpoint, identity, scope and audience matching. Rejected tokens are evicted without replaying an action. Existing server token-issuance limits remain in place.

The current setup is local HTTP on explicit loopback endpoints and the private Docker network. It is not an externally deployed remote-control service. External hosts require a separate TLS and trust configuration before exposure.