# Native Celestia daemon

Set `CELESTIA_RELEASE_DIRECTORY` to an unpacked Celestia Nova Linux runtime package. Use a release verified by the existing Celestia signed-release process, or a package produced from your reviewed source checkout with `Utilities/linux/build_and_package_linux.sh`. The package must contain `bin/CelestiaNova`, `Binaries` and `Extensions`. Ubuntu 24.04 is the default for the package built with WSL Ubuntu 24.04. Select `CELESTIA_RUNTIME_IMAGE` to match other release ABIs. Keep the package directory free of deployment credentials.

The `native` Compose profile runs `celestia-primary` as an unprivileged Celestia daemon. Port 9080 stays on container loopback. The internal bridge verifies the native peer and a recent status snapshot. It forwards the narrow `/status` result and the service catalog to the gateway. The gateway publishes `/status` and `GET /` through exact routes. `CELESTIA_PRIMARY_AUTH_DISCOVERY_ENABLED=1` loads the Auth endpoint declarations for a deployed Auth API that includes Discovery. The configured bootstrap role does not attest a distributed election or authorize workloads.

If an unpacked trusted release is unavailable, leave `native` disabled. `/status` then fails at the gateway because there is no live upstream. Other configured services can still be verified independently.

In Dev, `CELESTIA_CDN_CATALOG_DIRECTORY` can point to `Extensions/Services/NovaServices/NovaCDNService` inside the deployed CDN Shipping bundle. Primary reads that directory through a read-only mount and publishes the CDN service and its declared instance after the native CDN readiness probe succeeds. The service lists its deployed `/api/cdn/v1` operations.

On the private bridge, `GET /routing/eligibility` returns the service, instance ID and branch origin for each routed instance with a successful observation in the last 15 seconds. The response identifies its environment and deployment. A failed probe withdraws its instance. Gateway checks these observations against its own read-only inventory and uses them for shared service hostnames. Keep the bridge on the control network and use the same inventory and scope on Primary and Gateway. Cross-host access requires a private, verified HTTPS origin reachable by Gateway. Primary also needs the trust roots for its HTTPS replica probes.

See [Server Registry, rollout feedback and operational handoff](SERVER-REGISTRY.md) for the optional, term-fenced primary and read replicas.

## Single-server owner Plan

Rebuild this **Celestia** image with a reviewed Linux package containing `novaapiservice`, `novaauthenticationproviderservice` and `corednsorchestrator`. Pin the new registry digest under `images.celestia` in the local `owner.json`. The updated Dockerfile installs the PostgreSQL client, includes the dashboard workers, initializes `/state` for UID/GID 10001, and probes the daemon, required extensions and owner control thread. A previous image does not gain these features by changing the plan.

The [receiver](../../scripts/owner_receiver.py) supplies `CELESTIA_OWNER_DASHBOARD=/run/secrets/dashboard-owner.json` for a reserved account. The [bootstrap](owner_dashboard.py) binds the generated account UUID, owner zones and pinned packages. It creates private state under `/state/dashboard` on a persistent local volume. Use mode 0700 and UID 10001 on that volume. Only one daemon may hold its lock. This mode renews a local lease while running and rejects competing registry or MeshCore configurations. For multiple control nodes use [distributed registry fencing](SERVER-REGISTRY.md).

* The Gateway calls `POST https://celestia:19444/gateway/v1/mesh/control` on the application bridge, normally `172.30.241.13`. Keep that port private. The server presents `primary.crt` and `primary.key`. Gateway verifies it with `provider-ca.pem`. Celestia verifies the Gateway using `gateway-ca.pem` and the SHA-256 pin derived from `gateway-client.pem`. All files here live under `/run/secrets`. The active Auth API account must match the generated UUID and still hold the network administrator role. There is no default traffic mutation grant.
* **Packages** shows image names and digests pinned in Plan. A live package feed, package publication and fleet changes require explicit [operation profiles](dashboard_ops.md). Package pins describe desired releases only.
* **DNS** shows expected nameservers, addresses and a recursive DNS observation per public zone. This observation expires after two minutes. It cannot certify parent glue, DNSSEC, complete record parity or authoritative readiness. Before switching at the registrar, create each zone, reproduce all existing records including mail, add glue and any secondary NS, and verify authoritative answers independently. Keep the existing provider active during propagation.
* For each approved public zone, the owner `DNS_PG*` connection starts a schema worker. It uses only the owner writer with TLS hostname verification, reads `nova_dns.dns.catalog`, validates and renders changes with native `--coredns-plan` and atomically checks the previous revision when writing. It supports SOA, add, edit and delete. The record selector shows up to 25 records per configured page. Use the native editor for larger zones. The authoritative CoreDNS image must implement the same PostgreSQL catalog. Private zones are excluded. There is no background replacement of existing zone definitions.
* **Sites** registers a delegated name and issues a TXT challenge. Once the zone exists and NS entries match, DNS offers **Connect** for one pending website at a time. Review its address and verification records before confirming. The worker rechecks scope and conflicts. Then use **Check DNS**, upload built HTML or ZIP and publish. The separate [static origin](dashboard_origin.md) serves the read-only sites subtree on the isolated internal bridge at `172.30.246.10:9081`. Its `/state/dashboard/sites/origin.json` contains only the sites policy. Explicitly route only approved HTTPS hostnames to it with their original Host header. A new hostname also needs its own TLS coverage. Do not publish the origin port directly.

### Optional private bindings

To enable personal VPN and certificate downloads, follow the [KeyForge worker instructions](dashboard_keys.md), including the dedicated device profile, signed fresh 2FA approval and a separate service UID. For example, mount the private socket directory at `/run/keyforge-download` read-only with socket group 10001 and supply `secrets/celestia/dashboard-workers.json` as a private file (0600, UID 10001 in the container).

```json
{
  "keys": {"socket": "/run/keyforge-download/worker.sock", "uid": 10002},
  "profiles": {}
}
```

Omit `keys` if no worker exists. Downloads then show unavailable. The bootstrap owner's WireGuard private key never becomes a shared dashboard profile. Do not put keys or 2FA codes into the JSON. The optional `profiles` map accepts reviewed [worker bindings](dashboard_ops.md) with their explicit commands, private directories and required runtime mounts. The optional `integrations` object accepts the trusted HTTPS destinations `legal_url` and `account_url` (the latter must point to `/network/?account-settings=open`). Restart the daemon after changing these bindings.

Run `python3 -B -m unittest test_owner_dashboard dashboard_ops_tests` from this directory. The owner tests exercise a real loopback control listener, simulated DNS observations, native-renderer contract and simulated PostgreSQL results. Check the real gateway, database and device approval path in staging before production.
