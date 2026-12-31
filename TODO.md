# Celestia Nova universal TODO

This is the sole backlog for unfinished Celestia Nova work. `Docs/` contains
only operating and architecture contracts; completed work is recorded in Git.

## Current local slice — complete baseline

- [x] Linux package, systemd daemon, `celest` console and loopback daemon status API.
- [x] Auth API ContentForge acquisition, KeyForge runtime injection, Docker bootstrap and Compose deployment.
- [x] Non-blocking deployment UX with structured Docker pull/build/start progress.
- [x] Explicit local Auth API routing for the VM and Windows test client.
- [x] Signed SyncForge artifact packaging and root-owned verification/applier flow.

## Immediate local-auth and two-node test

- [x] Implement KeyForge device-token polling and retain the resulting short-lived AegisCore session in memory only.
- [x] Provide the explicit local-bypass device-login/approve/poll flow in the AegisCore Canvas menu.
- [ ] Validate a non-bypass provider with dynamically declared provider parameters against the local Auth API from the Windows client.
- [ ] Implement a Linux secure HTTP transport for OAuth-bearing HTTPAgent requests; local routing does not replace this requirement.
- [ ] Run a two-node development MeshCore test: Windows client plus VM daemon, development CA, explicit allowlist and read-only commands.
- [ ] Persist bounded, redacted Mesh command receipts and expose them in the daemon status surface.

## MeshCore remote-control receiver

- [ ] Host an authenticated TLS receiver on NovaAPIService or the selected gateway; never publish an unauthenticated daemon control port.
- [ ] Verify Aegis bearer signature, expiry, audience and `mesh.remote.execute` capability.
- [ ] Enforce target-local allowlisted typed actions; never dispatch arbitrary paths or shell commands.
- [ ] Return durable receipt IDs, publish state transitions, and add audit records without tokens or secrets.
- [ ] Start only with `node.status` and `orchestrator.status`; add a separate confirmation/policy contract before remote mutations.
- [ ] Implement Auth API instance registration/discovery, heartbeat, trusted membership and persisted primary election.

## Production Auth API hosting pack

- [ ] Make Auth API fully content-declared: remove fixed Auth-API IDs, URLs, secret-reference names, Compose assumptions and service-unit behavior from extension code; derive them from a versioned ContentForge contract.
- [ ] Replace the local Auth API secret helper with schema-driven KeyForge provisioning for arbitrary content packs, including declared secret types, generation policy, rotation and operator-supplied values.
- [ ] Support multiple Auth API providers/instances and per-integration OAuth applications without any hardcoded provider, tenant or endpoint assumptions.
- [ ] Replace Laravel Sail with a production Compose/profile: PHP-FPM or Octane behind Nginx/Caddy and no development bind mounts.
- [ ] Build and publish versioned immutable application images; target nodes pull verified images rather than build application code.
- [ ] Define persistent MariaDB, Redis and RabbitMQ volumes, encrypted backups, restore tests and retention policy.
- [ ] Define migrations, queue workers, scheduler and WebSocket/Soketi lifecycle and readiness checks.
- [ ] Remove test/default runtime values; require all production secrets through KeyForge.
- [ ] Add application health/readiness checks, restart policy, structured logs, metrics and alert rules to the daemon status contract.
- [ ] Implement release validation, atomic switch-over, rollback and retention policy.

## Production platform and security

- [ ] Add domain ownership, CoreDNS records, TLS certificate lifecycle, reverse proxy and firewall policies.
- [ ] Provision dedicated OAuth applications for every API/extension integration and rotate credentials through KeyForge.
- [ ] Define host admission, Mesh identity/certificates, least-privilege service accounts and remote deployment policy.
- [ ] Publish signed updates through the Auth API HTTPS manifest and CDN/object-storage artifacts; validate rollback on failed update.
- [ ] Add observability retention, dashboards, alert routing and recovery runbooks.

## Declarative company infrastructure

- [ ] Define a versioned, signed infrastructure-plan schema with no secret values.
- [ ] Render plan topology and node state from JSON in CanvasCore.
- [ ] Implement dependency-aware, idempotent Unattended Mode with preview, approval, resume and audit receipt.
- [ ] Add server-role contracts for CoreDNS/domain, CDN, gateway, management frontend, databases and observability.
- [ ] Build the Epic Nova site composer, graph export/import and credential-reference mapping workflow.

## Legacy script/content migration

- [ ] Laravel production templates/actions: Compose validation, build, post-deploy, migration, health and rollback policy.
- [ ] Traefik/Nginx templates and safe gateway/certificate actions.
- [ ] Astro deployment profile and declarative scheduler capability.
- [ ] Typed remote deployment action, immutable releases and remote activation policy.
- [ ] MariaDB mirroring policies with backups, PII safeguards and destructive confirmation.
- [x] CoreDNS plan, validate, apply, edit, rollback and service health.
- [ ] Distribute verified trust anchors and renewed certificates to managed remote nodes.
- [ ] Validate Docker/CoreDNS bootstrap on an empty staging host and automate remaining prerequisites.
- [ ] Certificate-store/PIV design: public distribution first; private CA issuance only with KMS/HSM, audit and dual-control design.

## Definition of done for every TODO

Each completed item needs an owning extension, schema/typed input, dry-run,
policy/confirmation class, asynchronous structured result, redacted logs,
health/status integration, tests, and a documented rollback or explicit
statement that rollback is unavailable.

## Extension implementation inventory

The catalog contains 52 native descriptors, including two build fixtures. Read
the current source and tests for each extension before implementation. Start
with the concrete work in this table and retain the existing service contracts.
The descriptions in the descriptors specify intent. Build and runtime results
are recorded separately by the extension owner.

References for owners

- [Network routing and access policy](Docs/NETWORK-ROUTING.md)
- [Service inventory, MeshCore and scaling](Docs/Zusammenfassung/15-Serververwaltung.md)
- [Laravel hosting and role installation](Docs/Zusammenfassung/13-Paketserver-und-Updates.md)
- [Declarative infrastructure composition](Docs/DECLARATIVE_INFRASTRUCTURE_COMPOSITION.md)
- [Linux service mode](Docs/LINUX_SERVICE_MODE.md)
- [KeyForge contracts](Docs/KEYFORGE.md) and [signed updates](Docs/SYNCFORGE_SIGNED_UPDATES.md)
- [Auth API server login](https://github.com/Epic-Nova/Auth-API/blob/1e66a51c818be7313f857e92f5ffdcc7225bcd70/docs/SERVER-LOGIN-TODO.md) takes precedence over the [ecosystem proposal](https://github.com/Epic-Nova/Auth-API/blob/1e66a51c818be7313f857e92f5ffdcc7225bcd70/docs/ECOSYSTEM.md) for server identity and Shard policy.
- [Epic Nova architecture and project roadmap](Docs/Zusammenfassung/UEBERSICHT.md)

External planning references retained for historical context, outside this checkout

- `PlanningDocumentation/DISCOVERY_SERVICE_ARCHITECTURE.md`
- `PlanningDocumentation/PROPOSED_EXTENSIONS.md`
- `PlanningDocumentation/LARAVEL_API_HOSTING_ROADMAP.md`
- `Epic-Nova-Conclusion-Updated.md`

### Core

| Extension | Source evidence | Next acceptance check |
| --- | --- | --- |
| AegisCore | Provider and device-flow entry points | Complete the non-bypass Auth API login and verify scoped credentials and expiry across client and daemon. |
| AstraLogCore | Bounded local metadata ingestion and redacted atomic snapshots verified in Shipping | Define a Core log subscriber or an authenticated remote intake before central collection. |
| AstraScaleCore | Shard policy and read-only recommendations verified against a labelled Docker workload with measured CPU and memory | Deliver the authenticated profile to Celestia and link owner-controlled resource actuation, rollback and durable cooldown history. |
| CanvasCore | [Ratatui renderer](Docs/FTXUI-RATATUI.md) with schema-based editing, service maps and Mesh views. The C++ adapters retain action dispatch. | Verify key handling, color and terminal restoration on macOS and exercise additional extension actions with the packaged host. |
| ContentForge | Content inspection, pack validation and local release materialization | Verify signed packs and release rollback with secrets resolved by reference. |
| EtherCore | Observed local handshakes through the WireGuard status provider | Deliver an authenticated Mesh membership contract for creating and revoking peer configurations. |
| KeyForge | Native workload custody, per-instance enrollment, JWE, PS512 and Shard-scoped KVS verified with the Auth API | [Server CA and public certificate providers](Docs/KEYFORGE.md#server-certificates-on-linux) available locally. Automate distribution and verify production rotation. |
| MeshCore | Client discovery and typed connection requests | Verify Windows plus daemon operation with mutual trust, bounded receipts and read-only actions before remote mutation. |
| NexusCore | Bounded redacted status verified through NovaAPIService in a Shipping daemon | Implement the authenticated Mesh receiver before publishing reports to trusted peers. |
| PulseCore | Seven native streams, bounded typed ingestion and durable snapshots verified on Windows and Ubuntu | Connect the authenticated dashboard adapter and its retention policy. |
| SignalCore | Notification providers and policy-aware dispatch | Verify event delivery, deduplication and failure reporting across instances. |
| SyncForge | Signed update handoff and CLI | Verify a full signed package install, regression rollback and retention against the staged release contract. |
| ValveCore | Local token/leaky buckets and bounded policy state verified on Windows and Ubuntu | Connect the gateway caller and add an authorized shared Redis backend for distributed counters. |

### Agents

| Extension | Source evidence | Next acceptance check |
| --- | --- | --- |
| ComposerAgent | Composer detection and command wrappers | Verify an install from a locked local fixture and structured failure output on both supported platforms. |
| GitAgent | Existing Linux Shipping GUI smoke invokes Git and renders its version output. | Verify typed clone and pull with local fixtures. Add an extension-owned noninteractive version command and verify cancellation and shutdown of Git jobs. |
| HTTPAgent | HTTP actions and bounded secure request interface | Verify trusted TLS and secure provider calls on Linux, using the service-owned transport. |
| NodeAgent | Node and package command wrappers | Verify lockfile-driven builds and report negotiated runtime and package-manager versions. |
| PackageManagerAgent | Typed package names are validated and status checks distinguish installed packages. The PHP Shipping sandbox verifies noninteractive APT delegation for install and removal with stand-ins. | Verify Chocolatey and Homebrew execution in isolated hosts. Add structured dry-run results, package source policy and cancellation. |
| PHPAgent | Linux Shipping CLI and Canvas smoke verify version output, package installation and removal with stand-ins, exact argument delivery and rejection of a missing script. Windows process code passes syntax compilation. | Exercise Windows and macOS runtime and package operations on disposable systems. Verify the declared Laravel extensions and report their availability. |
| PrivilegeEscalationAgent | Escalation handle and platform dispatch | Verify grants and timeouts for typed idempotent bootstrap actions in an isolated host. |
| Python3Agent | Runtime detection and actions | Verify actual interpreter/version and virtual-environment configuration from the Canvas invocation. |
| TerminalAgent | Linux Shipping chooser smoke executes a local fixture command and renders its output. The startup CLI uses the explicit command action and logs execution without recording the command text. | Verify CLI completion status, privilege handoff and bounded cancellation, including process lifetime when the extension unloads. |

### Orchestrators

Use the existing agent and service interfaces to control applications. Each
orchestrator needs typed configuration, measured readiness and a verifiable
cleanup or rollback path.

| Extension | Source evidence | Next acceptance check |
| --- | --- | --- |
| ApacheOrchestrator | Extension registration with no startup side effects | Declare a vhost plan, validate using Apache, then verify runtime ownership and apply/reload/rollback on an isolated instance. |
| AstroJSOrchestrator | Lifecycle registration and descriptor | Add a bounded synchronous NodeAgent build action, verify static and standalone artifacts, then test readiness and rollback for a hosted release. |
| CoreDNSOrchestrator | [Authoritative CLI and Ratatui](Extensions/Orchestrators/Networking/CoreDNSOrchestrator/Content/SYNC.md), [PostgreSQL and Redis](Extensions/Orchestrators/Networking/CoreDNSOrchestrator/Content/POSTGRES.md), RRL, mTLS and PulseCore. | Verify domain ownership, multi-site service VPNs, failover and DNSSEC. |
| StalwartOrchestrator | [Mail profiles](Extensions/Orchestrators/Networking/StalwartOrchestrator/Content/MANAGED-REGISTRY.md) with stable names, WireGuard-only TLS panel, managed PostgreSQL and Redis coordination across two local nodes. | Exercise cross-host deployment, mail delivery and failover in staging. |
| CoreFrameworkOrchestrator | Environment and entry-point policy | Verify concrete Laravel/Astro handoffs and reject invalid runtime targets. |
| CoreOrchestrator | Typed setup surfaces and interaction lifecycle | Verify composed plan order, preview, approval, and resume using real orchestrator results. |
| CoreWebServerOrchestrator | Virtual-host and proxy directive generation | Verify host/path validation and provider-specific config output against running test servers. |
| DockerOrchestrator | Compose lifecycle implemented | Verify idempotent network, volume, deploy, and rollback operations with an isolated Docker project. |
| LaravelOrchestrator | Local release, environment handoff and deploy logic | Run a scoped production PHP-FPM deployment with readiness, verified image and rollback. |
| MariaDBOrchestrator | Typed local lifecycle verified with KeyForge credentials, scoped grants, measured readiness and persistence in Docker | Attach the Auth workload to the managed network and verify credential rotation, backup and restore. |
| NginxOrchestrator | Explicit `--nginx-plan` validates names and ports before rendering a plain HTTP reverse proxy | Validate with the target Nginx version, then stage configuration, reload, observe the route and roll back on failure. |
| PostgreSQLOrchestrator | Private database, role and readiness for managed Stalwart. | Test restore and rotation on a staging instance. |
| ProxmoxVEOrchestrator | Lifecycle registration only | Verify a declared VM plan against a consenting host and a scoped API token, starting with read-only validation. |
| RabbitMQOrchestrator | Typed local lifecycle verified with the declared internal exchange and optional Shard-private queue and permissions in a broker | Reconcile a broker from a composed plan and verify controlled credential rotation. |
| RedisOrchestrator | Typed local lifecycle verified with KeyForge credentials, authenticated readiness and AOF persistence in Docker | Reconcile a Redis instance from a composed plan and verify credential rotation and recovery. |
| SurrealDBOrchestrator | Lifecycle registration only | Verify a documented deployment profile, least-privilege identities and backup/restore on a scoped instance. |
| TraefikOrchestrator | Native extension registration. InfrastructureBoot runs Traefik through its container and checks its readiness. | Connect the native orchestrator to revisioned route/TLS configuration and last-good restore. |
| WireGuardOrchestrator | Typed single-peer plans and KeyForge-backed configuration verified with both sides of a Docker tunnel handshake | Connect Shard and EtherCore membership and reconcile a declared multi-peer deployment. |

### Services

| Extension | Source evidence | Next acceptance check |
| --- | --- | --- |
| CoreService | Registry-managed dependency activation, environment resolution and actual lifecycle status | Verify lifecycle status throughout a Shipping daemon startup and shutdown. |
| NovaAPIService | Native health/status API and service runtime | Verify configured API hosting with stable manifests, health reporting and least-privilege execution. |
| NovaAuthenticationProviderService | Read-only Auth component health and parameter schema | Verify a real provider and typed health/discovery contract through a declared Auth service instance. |
| NovaCDNService | Native HTTP resolution and content delivery verified using a pinned index, public assets and exact Auth grant fixtures | Add ADC release publication and multi-host replication. |
| NovaStorageService | Native private object storage, transactional SPDS grants, Auth capabilities and pinned CDN item definitions | Add gameplay event rules, an outbox and cross-host replication. |
| NovaHttpTransportService | Native Linux HTTP and HTTPS verified through KeyForge's OAuth calls, including TLS hostname checks | Extend verified deployment coverage to managed remote nodes. |
| NovaCommunityAPIService | Lifecycle registration only | Supply the Community API operation and policy contract, then verify Shard-scoped data access and health. |
| NovaFirewallService | Opt-in typed loopback ingress policy with tests | Implement a separately approved host firewall adapter with explicit rules, observed denial and reversible changes. |
| NovaGameServerService | Lifecycle registration only | Supply the typed game lifecycle and event contract, then verify registration and shutdown against a test application. |
| NovaGatewayService | Role package passed live Auth authorization, distinct query and command paths, revision checks and bounded HTTP keep-alive | Add provider bindings against documented APIs and measure production capacity against workload targets. |
| NovaLoadBalancerService | Extension registration, with status unknown until a managed backend exists | Define the backend membership and health contract, then verify weighted routing and stale target exclusion. |

### Build fixtures

| Extension | Purpose |
| --- | --- |
| ExamplePlugin | Verify the extension factory and lifecycle. |
| ExampleDependentPlugin | Verify declared dependency resolution. |
