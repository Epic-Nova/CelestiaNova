# Celestia Nova — Build and service guide

This repository contains the Celestia Nova host, its extensions, the `celest`
command surface, and the Linux service-mode package. Build helpers generate
extension CMake projects from JSON descriptors before compiling.

For the [macOS developer workspace](Tools/DeploymentKit/workspace/README.md) run `bash Celestia.command --desktop` with an enrolled private profile. See [release gates](Tools/DeploymentKit/PROMOTION.md) and [host placement](Tools/DeploymentKit/PLACEMENT.md).

For an initially empty Ubuntu daemon, see the [fleet runbook](Tools/DeploymentKit/fleet/README.md),
[role and update flow](Docs/Zusammenfassung/13-Paketserver-und-Updates.md) and
[registration diagram](Docs/Zusammenfassung/Diagramme/Paketfluss.svg).

For the hosting extensions see the [mail and DNS staging guide](Docs/MAIL-DNS-STAGING.md),
[deployment naming and inventory](Docs/NETWORK-ROUTING.md), the [CoreDNS plugin selection](Docs/COREDNS-PLUGINS.md)
and [remaining dashboard tasks](Docs/DASHBOARD-BACKLOG.md).

## Native build requirements

Install Rust 1.88 or newer with Cargo before configuring a native build.
CanvasCore uses [Ratatui for its terminal interface](Docs/FTXUI-RATATUI.md).
CMake builds the locked Rust crate and links it privately into `NovaCore`,
including for role-specific packages. Rebuild the host and all its modules
together in a fresh installation. The menu provider ABI has changed.

## Build and open the Mac client

From the source root, with Apple Command Line Tools and Homebrew installed, run

```bash
bash Celestia.command
```

The [launcher](Celestia.command) installs missing Homebrew dependencies, builds the native Celestia Nova client and checks the bundled Ubuntu plan. Open [the service map](Docs/CLIENT-MODI.md#karte-und-liste) in **Plan**. Use **Plan → F2 → Import .infraboot** to select the [single-server plan](Extensions/Orchestrators/CoreOrchestrator/Content/InfrastructureBoot/examples/ubuntu22-owner.infraboot). Review **Edit services**, use **Prepare files** for local templates and complete the [private configuration](Extensions/Orchestrators/CoreOrchestrator/Content/InfrastructureBoot/MAC-SETUP.md) before **Set up server**. Use `--build-only` to stop after the build and plan check.

## Linux production package (VM/staging)

This is the authoritative command for the VM hosting slice. It configures,
builds, and creates the relocatable production package:

```bash
cd ~/CelestiaNova
git pull --ff-only
sudo bash Utilities/linux/install_build_requirements.sh
bash Utilities/linux/build_and_package_linux.sh
```

The resulting package is:

```text
Artifacts/CelestiaNova-Linux-Production
```

Install or update the daemon from that package:

```bash
sudo bash Utilities/linux/install_service_mode.sh \
  ~/CelestiaNova/Artifacts/CelestiaNova-Linux-Production
```

Useful verification commands:

```bash
systemctl status celestianova
celest status
celest progress
curl http://127.0.0.1:9080/api/v1/health
curl http://127.0.0.1:9080/api/v1/status
```

`celest` without arguments opens the interactive Ratatui console. Scripted use
remains available through commands such as `celest deploy auth-api minimal`,
`celest run --mesh-status`, and `celest complete de`.

For the local Nova ID login/bootstrap sequence after an Auth API deployment,
see [Docs/KEYFORGE.md](Docs/KEYFORGE.md#local-nova-id-bootstrap-flow). It
creates the explicit local-only `Admin` identity and shows the Postman device
approval request; no password is used by that test-only bypass flow.

## Role-specific Shipping packages

Select extension IDs to build and install a smaller native package.

```bash
NOVA_SHIPPING_EXTENSIONS=novagatewayservice bash Utilities/linux/build_and_package_linux.sh
NOVA_SHIPPING_EXTENSIONS=keyforge bash Utilities/linux/build_and_package_linux.sh
```

Use a quoted semicolon-separated list to put multiple roles in one package. The
build follows descriptor dependencies, runtime extension dependencies, and
parameter-schema parents. The resulting package lists its requested and included
extensions in `share/celestianova/shipping-extensions.json`. The package script
prints the output directory. An empty selection still builds the full package.

For custom build pipelines, pass `-DNOVA_SHIPPING_EXTENSIONS=novagatewayservice`
to CMake and install with `cmake --install <build> --prefix <package> --component CelestiaRuntime`.
The role-specific runtime includes the host, selected modules and their runtime
assets. Services declare external libraries in their own `Source/Dependencies.cmake`
and link them privately. A Core extension declaring service ownership uses
`"extensionKind": "service"` in its descriptor. OpenSSL-dependent roles require
the OpenSSL 3 runtime libraries on the target host.

## Mail, authoritative DNS and server certificates

[Project overview](Docs/Zusammenfassung/UEBERSICHT.md) · [DNS on PostgreSQL and service VPNs](Extensions/Orchestrators/Networking/CoreDNSOrchestrator/Content/POSTGRES.md) · [KeyForge download policy](Docs/KEYFORGE-DOWNLOADS.md)

[Setup and native Debian databases](Docs/Zusammenfassung/12-Setup-und-Staging.md) · [Completed work](Docs/Done.md) · [Next steps](Docs/Zusammenfassung/07-Aktueller-Stand.md) · [Architecture](Docs/Zusammenfassung/README.md) · [Project handoff](Docs/Zusammenfassung/UEBERGABE.md)

Create a combined Linux package with the gateway, KeyForge, WireGuard and
both orchestrators.

```bash
NOVA_SHIPPING_EXTENSIONS='corednsorchestrator;stalwartorchestrator;novagatewayservice' \
  bash Utilities/linux/build_and_package_linux.sh
```

* [CoreDNS CLI and example zone](Extensions/Orchestrators/Networking/CoreDNSOrchestrator/Content/README.md)
  covers revisioned record changes, hosting, rollback and live probes.
* [Staging checklist and test coverage](Docs/MAIL-DNS-STAGING.md)
  lists the prerequisites, verified paths and remaining checks.
* [DNS management and replication](Extensions/Orchestrators/Networking/CoreDNSOrchestrator/Content/SYNC.md)
  covers the Ratatui zone editor, PostgreSQL, Redis caching and rate limits.
  See the [interactive plugin selection](Docs/COREDNS-AUSWAHL.html),
  [CanvasCore architecture and rebuild instructions](Docs/FTXUI-RATATUI.md) and
  [dashboard backlog](Docs/DASHBOARD-BACKLOG.md).
* [KeyForge server certificates](Docs/KEYFORGE.md#server-certificates-on-linux)
  covers CA initialization, public issuance, import, export and gateway TLS.
* [Stalwart deployment](Extensions/Orchestrators/Networking/StalwartOrchestrator/Content/README.md)
  covers private administration, mail TLS, hostname allocation and shared registries.
  Start a new [managed mail cluster](Extensions/Orchestrators/Networking/StalwartOrchestrator/Content/MANAGED-REGISTRY.md)
  with PostgreSQL and a dedicated Redis coordinator on one Docker host.
* [WireGuard profiles](Extensions/Orchestrators/Networking/WireGuardOrchestrator/README.md)
  describes peer credentials and health checks.

## Deployment parameters

Use the packaged binary to inspect the deployment inputs an extension declares:

```text
bin/CelestiaNova --describe-parameters novaauthenticationproviderservice --json
```

The JSON contains required and optional parameter definitions. Explicit descriptor
parents contribute their definitions. Conflicting declarations and cyclic
inheritance return an error. The command reads descriptors directly without
starting extensions. It reports injection targets and logical KeyForge references
without reading runtime credentials or configuration values.

For Auth API, the `INFRA_AUTH_JWK_FILE` declaration identifies the
`keyforge://auth-api/signing-jwk` secret. The deployment adapter mounts the
materialized signer and sets the environment variable to its container path.

## Signed updates and application releases

The former PEM-file signing helper is disabled. All production release
manifests must be signed by the pinned OpenPGP signing key on the configured
YubiKey; the private key may never leave that device. See
`Tools/DeploymentKit/README.md` for provisioning, `Package & Deploy`, the TLS
release channel, instance-side verification/update, healthchecks, and rollback.

## Possible improvements for web deployments

- Evaluate Caddy for standalone web deployments. Use automatic HTTPS and
  certificate renewal with persistent certificate storage. For shared hosts
  that already use Traefik, keep TLS and renewal in the existing gateway.
- Add a `.node-version` file to projects with a Node.js build. Pin a patched LTS
  version and align the version used by local tools, CI, and Docker builds.
  For static sites, use Node.js in a multi-stage build and serve the generated
  files from the web server image.
- For Docker-hosted websites, start Docker at boot, set an explicit restart
  policy, and add a health check. Provide repeatable deploy, status, and log
  commands. Verify the HTTPS redirect, certificate storage across restarts,
  and application startup after a host reboot.
- Run the web container as a non-root user with a read-only filesystem where
  practical. Add security headers compatible with the application and check
  dependencies and base images for known vulnerabilities.

## Windows

Windows has two architecture profiles: `Development` and `Shipping`
(`Shipping` maps to CMake `Release`).

On a clean elevated Windows host, install prerequisites first:

```powershell
.\Utilities\windows\install_build_requirements.ps1
```

Generate only:

```powershell
cd FutureLooking
.\Utilities\generate_and_build_windows.ps1 `
  -Action generate `
  -BuildDir Intermediate/Solution `
  -Generator "Visual Studio 17 2022" `
  -Config Development
```

Generate and build:

```powershell
.\Utilities\generate_and_build_windows.ps1 `
  -Action all `
  -BuildDir Intermediate/Solution `
  -Config Development `
  -Force
```

Package a shipping build:

```powershell
.\Utilities\generate_and_build_windows.ps1 `
  -Action package `
  -BuildDir Intermediate/Solution-Shipping `
  -PackageConfig Shipping
```

## Other native builds

The generic helpers support generate, build, and install actions:

```bash
bash Utilities/generate_and_build_linux.sh --action all --config Release
bash Utilities/generate_and_build_macos.sh --action all --config Release
```

All helpers generate extension `Source/CMakeLists.txt` files and resolve
descriptor dependencies by default. Pass the relevant
`generate-extension-cmake` or `resolve-extension-deps` option only when
debugging generator behaviour.

## Single extension build (Windows)

After a project generation, rebuild one extension directly:

```powershell
.\Utilities\build_extension_windows.ps1 `
  -ExtensionRelPath "Samples/ExampleDependentPlugin" `
  -Config Development
```

## Troubleshooting

- Keep separate build directories for Windows and Linux/WSL toolchains.
- A stale or unreadable `CMakeCache.txt` can be regenerated with `--force`
  (Linux/macOS) or `-Force` (Windows).
- If extension ordering or includes are wrong, check that every extension
  descriptor has a unique `id`, a module `file`, and valid `dependencies`.
- Never remove broad project directories for a rebuild; target only the
  relevant `Intermediate` build directory.

## Documentation and backlog

- [TODO.md](TODO.md) is the single source of unfinished work.
- `Docs/` contains only stable operating and architecture contracts: Linux
  service mode, KeyForge, SyncForge updates, and declarative infrastructure.
