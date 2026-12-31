# Infrastructure operator

[macOS → Ubuntu 22.04](MAC-SETUP.md) · [Owner plan](examples/ubuntu22-owner.infraboot) · [YubiKey and WireGuard](scripts/mac-bootstrap/README.md)

The `owner` catalogue has its own pinned single-host installer and requires the private hardware-backed SSH connection. The following sections describe the separate local and approved remote staging workflows.

[Plan and client modes](../../../../../Docs/CLIENT-MODI.md) · [Regional gateway and DNS](../../../../../Docs/REGIONALES-ROUTING.md) · [Database backups, restore and staging sync](deploy/data-protection/README.md)

[Database migrations and first startup](../../../../../Docs/DATENBANKSTART.md) · [Example control database manifest](deploy/control-databases.example.json) · [Installer](scripts/bootstrap_control.py)

Use the matching Auth-API release with `infra:install-auth`. The primary installs both schemas and initial definitions. Replicas skip installation. The local development overlay enables demo permissions for the workload smoke test. Outside development the smoke test expects the unprivileged initial identity. Review previously assigned grants separately when upgrading.

CoreOrchestrator owns the local infrastructure execution. Celestia now creates plans from the Plan menu or `--create-infrastructure-plan`. InfrastructureBoot also accepts a catalog-pinned `.infraboot` file. Celestia revalidates the version 2 plan against the independently supplied API origin and applies the approved local services through Docker Compose. The catalog cannot provide commands, mounts, credentials or Compose files.

Run these commands with a Celestia Shipping bundle that includes CoreOrchestrator and the selected service assets. Provide Node 22+ and Docker Compose on the local container host. Select an existing operator workspace that holds the protected `.runtime` data. Use the previous InfrastructureBoot workspace path when continuing its existing deployment and named volumes. The local Auth and AuthenticationProviders source checkouts remain siblings of that operator workspace.

```text
CelestiaNova --load-extension coreorchestrator --run-once --validate-infrastructure-plan <absolute-plan.infraboot> --infrastructure-catalog-base http://127.0.0.1:18080 --infrastructure-workspace <absolute-operator-workspace>
CelestiaNova --load-extension coreorchestrator --run-once --apply-infrastructure-plan <absolute-plan.infraboot> --infrastructure-catalog-base http://127.0.0.1:18080 --infrastructure-workspace <absolute-operator-workspace>
```

Set `INFRA_CELESTIA_WORKSPACE` to supply the workspace independently of the plan. The selected catalog origin has to match the exported pin. Use loopback HTTP for local development or an HTTPS API origin.

Operations use the selected local Docker socket or named pipe and check the existing Compose project's workspace label before acting. The workspace records project ownership so its volumes can be reused after the containers are stopped or removed.

CoreOrchestrator also accepts `--infrastructure-bootstrap`, `--apply-development-infrastructure`, `--infrastructure-status`, `--infrastructure-stop`, `--infrastructure-check` and `--infrastructure-smoke`. Stopping retains the named volumes. The explicit Dev operation provisions the local provider catalog and checks Password and TOTP readiness.

When Dev includes Storage, the operator can load the staged publication path,
index digest and CDN release from `.runtime/cdn-dev-publication.env`. Explicit
environment variables take precedence. Stage this file with the previously
approved digest. The operator verifies the index against that digest before
starting Docker Compose.

`--infrastructure-migrate-dev-bindings` recreates the existing local Dev Gateway, Primary, provider-host and Storage roles with the Celestia-owned mounts using their installed images. It preserves the named volumes and the current operator workspace.

Use `--describe-infrastructure-offering <offering-id>` to read composed Celestia parameter metadata. The machine response is one `CELESTIA_INFRASTRUCTURE_PARAMETERS ` line followed by JSON.

The current executor applies local container placements. Native and remote placements stay available for planning. Stage the approved Celestia role bundles and any selected WireGuard, CDN or Storage artifacts in the operator workspace before applying.

From the Celestia source checkout, `scripts/build-native-role.sh <role> <absolute-operator-workspace> [destination]` builds the selected roles. The `planner` role includes the CoreOrchestrator executor and its metadata. To start the built Network Portal on loopback, run `node scripts/start-network-portal.mjs <absolute-operator-workspace>` from this directory.

The additional native roles are `ingress` (Rust TLS gateway pool), `gateway` (gateway worker with Rust scheduling), `fleet` (private role registry) and `packages` (signed artifacts). Build ingress and gateway with Cargo and Rust 1.85 or newer. Building the native Celestia host also requires Rust 1.88 or newer for CanvasCore. When the target Linux image ships an older OpenSSL 3 ABI, build against the target or supply `NOVA_OPENSSL_RUNTIME_LICENSE` with the absolute path to the license of the linked shared libraries. The build then stages both libraries under `lib` for the runtime image. The primary requires libcurl 7.84 or newer. The BuildKit role image selects Python 3 and Pika when it finds Fleet or Packages in the supplied release. It adds gpgv for Packages. [Gateway pool](deploy/network/README.md) · [Server registry](deploy/celestia/SERVER-REGISTRY.md).
