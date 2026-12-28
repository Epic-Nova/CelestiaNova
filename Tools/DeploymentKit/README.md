# Celestia Nova Deployment Kit

This directory is the secure, versioned deployment foundation for Novaverse and future Celestia-managed services. It does not modify the historical `ScriptVersion/Merged` scripts and never reads or packages `CelestiaNova/Keys`.

## Ubuntu base and fleet operations

The [fleet runbook](fleet/README.md) covers the Ubuntu bootstrap image, signed role bundles, host enrollment, KeyForge workload grants, RabbitMQ, ordered client batches, and retirement on Docker and systemd. The [flow diagram](../../Docs/Zusammenfassung/Diagramme/Paketfluss.svg) shows the authority boundaries. Use `base_image.py` for image imports and the elected controller for `celestia-role` packages.

## Compose architecture

Celestia's existing production-adjacent primitive is Docker Compose, so the kit keeps Compose as the runtime adapter instead of inventing a second orchestrator. A deterministic ZIP is the transport boundary. It contains application payload, a deployment manifest, and a complete SHA-256 file inventory. A separate canonical release manifest binds the ZIP hash and size, package/version/channel/platform, client floor, validity window, deployment-manifest hash, migration policy, and rollback metadata. That release manifest is the only signed object.

The trust flow is:

1. `pack` creates deterministic bytes and the canonical release manifest. `.env`, VCS metadata, IDE files, dependencies, caches, sessions, and logs are excluded.
2. `sign-yubikey` confirms the configured OpenPGP card serial and full fingerprint, then calls GnuPG. The OpenPGP private key remains on the YubiKey; PIN entry and the card's touch policy are not bypassed.
3. `upload` uses HTTPS, a bearer credential sourced only from an environment variable, a unique nonce, explicit length, timeout, and signed metadata headers.
4. `release_server.py` applies authentication, the fixed `release-uploader` role, rate/size limits, nonce replay rejection, pinned-key verification, hash verification, version monotonicity, atomic storage, and a SQLite audit log. In production it must sit behind the organization's OIDC or mTLS gateway; the static bearer adapter is a bootstrap boundary, not final identity management.
5. Each instance verifies the signature and package again, safely extracts an exact checksummed file set, runs only allowlisted Compose/Laravel operations, uses an external environment file, performs healthchecks, atomically changes the `current` release link, and rolls the runtime back on failure.

Database migrations are explicitly forward-only. Application rollback does not reverse schema changes; a destructive/incompatible migration requires a tested database backup/restore plan and operator approval.

## Novaverse packaging

The source is currently at `/mnt/projects/EpicNova/Websites/Novaverse` in WSL and has uncommitted work. Do not clean or modify it. Export a filtered snapshot to a temporary directory, then run:

```text
python celestia_release.py pack --source <filtered-snapshot> --deployment manifests/novaverse.deployment.json --output artifacts/novaverse-1.0.0.zip --release-output artifacts/novaverse-1.0.0.release.json --channel stable --platform linux-amd64
```

Replace both placeholder domains in the deployment manifest before production packaging. The existing Novaverse production Compose builds immutable app/nginx images and preserves named storage/cert volumes. Its local `compose.yaml` is Sail development configuration and is intentionally not used.

## YubiKey provisioning (decision required)

The selected standard is OpenPGP smart card via GnuPG because it supports detached signatures and keeps private operations on-card across Windows/Linux. Provisioning must be performed interactively by the owner, outside this task:

1. Decide whether the card's OpenPGP signing slot will hold a newly generated release key or an existing on-card signing key. Never generate the production private key on disk and then retain an export.
2. Configure a non-default admin PIN and user PIN. Set the signing touch policy to `fixed`/always-touch if supported; a fixed policy cannot be relaxed later.
3. Record the physical card serial and full signing fingerprint through `gpg --card-status`.
4. Export only the public key, import it into a dedicated `release-key.gpg` keyring, and verify that the keyring contains exactly the approved release identity. Distribute the pinned fingerprint and public key via a separately authenticated configuration channel.
5. Fill `config/trusted-release-key.example.json`. Test `verify` on an offline instance before enabling any channel.

No real signing was attempted. Until card slot/key ID, serial, fingerprint, PIN/touch policy, public keyring, target server, and explicit signing approval are supplied, `Package & Deploy` must stop before signing.

There is a deliberate single point of failure: if this one authorized YubiKey is lost or damaged, new releases become impossible. Define a strictly controlled key-rotation/recovery ceremony in advance (for example, quorum-approved trust-root update distributed through an existing trusted release). This kit does not silently authorize a second key.

## Server and instance commands

Validation and pinned verification:

```text
python celestia_release.py validate artifacts/novaverse-1.0.0.release.json
python celestia_release.py verify artifacts/novaverse-1.0.0.release.json artifacts/novaverse-1.0.0.asc --keyring /etc/celestia-nova/trust/release-key.gpg --fingerprint <FULL_FINGERPRINT>
```

The server requires TLS unless explicitly bound to loopback in development. Supply its bearer credential through `CELESTIA_RELEASE_TOKEN`. The uploader never accepts a token on the command line.

Instances use a separate least-privilege `CELESTIA_RELEASE_READER_TOKEN` and the `update` command. It fetches the channel's latest canonical manifest and detached signature, verifies the pinned fingerprint before downloading, enforces the signed byte count/hash, rejects non-monotonic versions, installs, runs migrations/healthchecks, and rolls the runtime back if activation fails. `status` reads the local release state; `rollback` activates the previously verified release without accepting new package bytes.

The JSON menu contribution in `ui/package-and-deploy.menu.json` follows Celestia's documented data-driven CanvasCore model. The local repository does not contain the compiled CanvasCore source or its menu registry, so wiring the action handler into the binary remains pending until that source is available.

## Required production inputs

- Linux distribution/architecture, Docker/Compose versions, installation root, service account, and filesystem permissions.
- Website and Auth API domains, DNS readiness, reverse-proxy ownership, TLS issuer/resolver, and whether auth uses same-site or cross-site cookies.
- Exact allowed CORS origins, cookie domain, `Secure`/`HttpOnly`/`SameSite` policy, CSRF flow, and trusted proxy headers.
- Registry or artifact storage, retention, maximum package size, outage/downtime policy, database backup and migration window.
- External environment/secrets provider and all application/database/Redis/RabbitMQ credentials; no secret belongs in a package.
- YubiKey OpenPGP slot/fingerprint/card serial/PIN and touch policy, exported public key, authenticated trust bootstrap, and key-loss/rotation decision.
- Upload server URL, gateway identity mechanism, release-uploader principals, channel permissions, and audit retention.

The Auth API and login UI files are intentionally reserved slots. Auth API currently has parallel uncommitted contract work; the UI remains a versioned build dependency, not a public service.


## Development replicas over the Mesh VPN

Run the replica gate and the mesh nodes on Linux hosts with addresses on the private VPN. Use a shared Auth API with the `CELESTIA_MESH_ELECTION_NODES` roster configured and a distinct enrolled KeyForge identity per voting Celestia instance. See [MeshCore](../../Extensions/Core/MeshCore/README.md) for the election configuration. The primary watcher runs on each voting host, alongside MeshCore. It sends work only while Auth reports that host as the elected Primary.

Enroll the Docker host as a Mesh worker using `CELESTIA_MESH_REPLICA_WORKER=1` and bind the `mesh.replica` capability to its exact Auth Application and endpoint. Its `mesh_registry[instance].replicas` map uses keys such as `development:testing:auth-api`. Each value has `application_id` for the service's active Server Application, `registry_shard` for the Package Registry and `package_id` for the single permitted deployment package. The service profile supplies the replica minimum and the Registry supplies the exact namespace pin and retirement date. Enable `REGISTRY_SHARED_ASSIGNMENTS=true` on the enrolled registry controller and `EPIC_NOVA_PACKAGE_ASSIGNMENTS_SHARED=true` on the Portal to use the Auth-backed pin store. Use the Portal's first-write import option when transferring existing local pins.

For each predeclared slot, keep a private worker configuration with these fields.

| Fields | Value |
| --- | --- |
| `slot`, `slot_index`, `service`, `worker`, `environment`, `deployment` | Unique slot ID, index from 1 to 16, scoped service and worker IDs, and Dev deployment |
| `state_directory`, `compose_file`, `runtime_env_file` | Protected state directory shared by this host's slots, trusted Compose blueprint and external application environment |
| `auth_origin`, `registry_origin`, `ca_file`, `worker_bearer_file` | Private HTTPS origins, pinned CA trust bundle and the automatically renewable OAuth bearer for the enrolled worker |
| `registry_bearer_file` | Optional renewable registry credential for the verified archive download |
| `vpn_network`, `gate_address`, `gate_port`, `gate_certificate`, `gate_key` | Private IPv4 WireGuard subnet, exact worker address, TLS listener port and provisioned certificate files |
| `backend_port`, `health_path` | Local loopback port and health path such as `/up` |

The Compose blueprint has a single managed service named `app`, selects `${CELESTIA_REPLICA_IMAGE}`, and publishes its HTTP port to `127.0.0.1:${CELESTIA_REPLICA_PORT}` only. Give it a Compose healthcheck. Auth API replicas must use an image with `CELESTIA_AUTH_REPLICA=1` support and a schema already initialized by the main deployment. They skip migrations, seeding and the Dev status reporter. In the trusted Primary and Gateway inventories, register the slot with the exact HTTPS gate as its upstream. The Gateway shared route joins that slot only while the Primary sees a healthy gate.

Run `python3 replica_runtime.py <worker-config> serve` as a managed service for each slot. Restrict the SSH listener to the VPN. For each voting node key, configure the worker's dedicated SSH account with `restrict,command="/usr/bin/python3 /opt/celestia/replica_runtime.py /etc/celestia/slot.json reconcile --sender mesh-a"` using that node's actual ID. The worker verifies the VPN source and destination, the current Primary and term, and the current Registry pin. Use a separate SSH key per voter and pin the server's host key.

Run `python3 replica_primary.py <voter-config> --watch` on each voting host. Its configuration includes `instance`, `auth_origin`, `ca_file`, a renewable `reader_bearer_file` with `mesh.registry.read`, `vpn_network`, `source_address`, `known_hosts`, and `workers`. Each worker entry specifies `slot`, `address`, `port`, `account` and `identity_file`.

The Development watcher brings enabled slots up to the configured minimum using the verified Docker archive. Unlinked slots with a finite deadline close their gate after the deadline, wait for in-flight requests, recheck the lease and retirement decision, and stop the managed Compose service. Indefinitely retained versions keep running. An uncertain authority response keeps the worker from making a new lifecycle mutation. Production raw Docker archives require a separate signed release contract.
