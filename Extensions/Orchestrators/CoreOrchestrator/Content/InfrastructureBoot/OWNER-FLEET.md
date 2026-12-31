# Owner Fleet bootstrap

In Plan, open **Server setup**. Choose **WireGuard only** to provision the host tunnel and test access before any registry exists. This installs the VPN and firewall on a fresh host, keeps public SSH available and stops before application deployment. Keep the provider console open. Import the private `~/.celestia-owner/owner.conf` into WireGuard on your Mac. Resume with the same plan and workspace.

## Build on the target server

Start `Celestia.command` in the Git checkout on the Mac. In **Plan → Server setup** select **Build on Ubuntu** in a workspace without approved image pins. The wizard asks you to review the two Git revisions and saves the selection in your private owner.json. No approved-images.json, local Docker engine or publishing account is needed. The alternative release import below remains available for prebuilt deployments.

1. The Mac uses the committed Celestia source, the pinned Nova-Authentication-Providers revision and the enabled Git sources from Plan. Local edits outside those commits stay on the Mac. The wizard prepares the two provider packages using Node and fills blank Laravel and Redis secrets. Existing values are preserved. Git access to the repositories, a verified server host key, reviewed public DNS and the usual login and VPN checks still apply.
2. After you verify the tunnel, secure SSH and confirm INSTALL, the host receives the build archives over SSH. Each archive is checked against its SHA-256 before building. Ubuntu 22.04 installs Docker, configures the bridges and builds six infrastructure images plus the enabled applications. Internet access to upstream images, dependency repositories and Ubuntu packages is required. The generated owner Dockerfile fetches the locked gateway dependencies from crates.io for the server architecture before Ninja runs Cargo offline. If an earlier run failed with a missing offline crate such as `hyper`, update the Mac checkout, relaunch Celestia and retry Install with the same plan and Git pins. Native compilation can take considerable time and disk space.
3. The server runs the five native roles from one image. Redis, RabbitMQ, provider-host, CoreDNS and Stalwart have dedicated recipes. The private mail coordinator reuses the Redis image. Docker image IDs are local to the server. They and the input revisions are recorded in /etc/celestia-owner/installed.json. They cannot be used as registry publication digests.
4. KeyForge creates private provider certificates when no operator certificate set exists. Keep the host backup secure, including the initial Stalwart account under /etc/celestia-owner/mail-setup/admin.json. The mail bootstrap uses mlsrv1.epicnova.net for this owner deployment. The broker starts privately. Automatic broker update enrollment is separate.
5. The single-host Corefile handles configured public zones via the PostgreSQL reader and Redis. Internal zones stay out of public DNS. Check authoritative answers before delegation. This plan has one Gateway and does not enable regional ingress or XDP. See [regional routing](../../../../../Docs/REGIONALES-ROUTING.md) for the separate multi-host configuration.

The source path has been checked with Git snapshot and archive tests, simulated Docker commands and isolated native service tests. A full fresh Ubuntu host run remains a staging check.

### Continue after an interrupted image build

Open the same plan and workspace, choose **Server setup → Continue server build**, verify the VPN and SSH identity, and confirm **INSTALL**. The client sends the reviewed archives again. The server verifies their digests and checks each saved image ID against Docker. The private journal under `/etc/celestia-owner/builds/` records completed builds by archive digest, recipe and build arguments. An absent image or a changed input triggers a build. On the first retry from older installers only Docker's layer cache is available. Do not prune it.

A failed image restarts at Docker's cached layers. The wizard still checks the host and prepares packages and networks. It blocks reinstalling an installed host or overwriting leftover containers. **Release images …** holds import and manual assignments.

Novaverse needs the tracked `Legal/CHANGELOG.md` at build time. The client restores that one regular file from the pinned revision when Git export rules omit it. A missing frontend import appears as `asset-import` in diagnostics.

### Live image progress

During Install, the SSH panel shows the image, elapsed minutes and seconds, BuildKit step number and latest recognized activity. For example, `owner · 02:22 · #11 · Compiling C/C++ · 42/263` means Ninja has reported 42 of 263 jobs in this build. Dockerfile counters apply to the current stage. The top bar tracks installation phases, not estimated time remaining.

While a build is running the receiver sends an update at least every ten seconds. A quiet interval measures time since Docker emitted output. Parallel jobs may buffer their output until completion. The private workspace file `install.log` records image completion, reported build errors and extended quiet periods. Raw commands and build output stay off the SSH progress channel.

### Resume Auth after a timestamp default error

On Ubuntu 22.04 the managed MariaDB configuration explicitly enables `explicit-defaults-for-timestamp=ON`. Legacy implicit timestamp defaults can cause error 1067 for `ExpiresAt` in migration `2026_11_29_110000`. Update the Mac checkout and continue the same server build. The installer restarts MariaDB when the configuration changes and verifies the setting before migrations. Strict SQL mode stays enabled. Keep the existing databases, credentials and Git revisions.

### Migration failure during service startup

When a one-shot migration exits unsuccessfully, the receiver checks the last 160 Docker log lines before rollback. The wizard records a fixed error category and exit code. The private `install.log` also includes the inferred phase, a migration timestamp and SQLSTATE where recognized. A dash means the field could not be determined. The installer does not copy the underlying SQL, arguments or exception text into this log. Share only the last migration and failure records for diagnosis. Avoid resetting databases or regenerating the owner credentials.

## Server-issued HTTPS

With server builds or the shared native image, leave both edge files absent for each hostname you want KeyForge to issue. Review the names in the wizard. An isolated job on the target generates the CA if needed and issues separate server keys and certificates. Existing complete pairs take precedence. An incomplete pair stops setup. Separate role images require operator-supplied pairs.

Every managed runtime container receives read-only mounts of the public root and the Ubuntu trust bundle extended with that root. Clients with a private trust store may need separate configuration. The signing key stays on the server. Keep a secure backup of the server PKI.

The Mac receives only the public root under `~/.celestia-owner/keyforge-root-*.crt`. Compare its SHA-256 fingerprint with the following command in your provider console before trusting it in Keychain Access.

```sh
sudo openssl x509 -in /etc/celestia-owner/trust/keyforge.crt -noout -fingerprint -sha256
```

Internal issuance does not change network exposure. Browsers without this root will warn. For public sites supply a publicly trusted chain and matching key in `secrets/edge/<id>.crt` and `secrets/edge/<id>.key` before deployment. Use `gateway` for the Auth API.

## Optional published release for five roles

On a Linux release builder with the target architecture, use an empty absolute working directory outside the repository. Set WORK to that directory and RELEASE to your authenticated registry tag. The last command publishes the image to that registry.

```bash
I=Extensions/Orchestrators/CoreOrchestrator/Content/InfrastructureBoot
bash "$I/scripts/build-native-role.sh" owner "${WORK:?}"
docker buildx build --build-context celestia_release="$WORK/.runtime/celestia-owner-shipping" \
  --file "$I/deploy/celestia/Dockerfile" --tag "${RELEASE:?}" \
  --metadata-file "$WORK/release.json" --push "$I/deploy/celestia"
```

Check the published release and its provenance. Use the repository followed by `@` and the complete `containerimage.digest` from release.json. In **Assign one Celestia image to native services**, enter this reference once. Celestia Primary, KeyForge, Gateway, Fleet Registry and Package Service use that exact image with different launch commands. A generic empty base lacks these extensions. Existing pins stay intact. Separate images remain supported with their own configuration.

Redis, RabbitMQ, provider-host, CoreDNS and Stalwart still require their own compatible releases. Review them individually or use **Import approved-images.json** with a file containing only an `images` object mapping role IDs to immutable image references. Partial imports fill gaps. Example shape with an intentionally invalid placeholder:

```json
{"images":{"redis":"registry.example.org/team/redis@sha256:<64 lowercase hex digits>"}}
```

The server must be able to pull every approved image. The wizard never publishes a release or copies a registry password. Websites use their reviewed Git sources and separate builds. [Provider packages](scripts/OWNER-PROVIDERS.md), edge certificates for separate role images and the remaining [server prerequisites](MAC-SETUP.md) still apply.

## Trust and role assignment

1. For prebuilt deployments the installer pulls each distinct image once. A network-isolated Celestia job initializes KeyForge and the private CA. Back up `/etc/celestia-owner/native` securely together with the service volumes. Only the bootstrap job gets the CA directory. Auth receives the public CA and its signing material. The wizard fills missing local client and authority credentials.
2. The host starts KeyForge and Fleet first. The reviewed plan seeds the allowed and initial roles for `owner-host`. The host reads Fleet over TLS 1.3 with a client certificate and a view token. Missing or extra assignments halt installation. The check covers role membership. The plan pins the actual images.
3. The host starts the remaining services separately. Fleet and Package keep independent persistent state. Package uploads return HTTP 503 unless the operator supplied both `secrets/package-service/release.gpg` and `secrets/package-service/fingerprint` for signed releases.
4. This is the initial one-host assignment check. Continuous reconciliation by a managing daemon, Primary-authorized updates and broker enrollment require separate rollout configuration. The bootstrap VPN is independent of dashboard profile issuance.

## Verification

Run `python3 -B -m unittest test_owner_images` in scripts. For the native smoke test set `NOVA_SPLIT_RUNTIME` to an installed Linux runtime containing KeyForge, NovaFleetRegistryService and NovaPackageService on a read-only path including all parents. Run `python3 -B test_owner_native.py`. It uses temporary credentials and loopback ports, repeats initialization, checks HTTPS and mutual TLS, rejects a role mismatch and checks unsigned publication is disabled. A full Docker installation and physical Mac remain staging checks.
