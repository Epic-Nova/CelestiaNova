# Owner Fleet bootstrap

In Plan, open **Server setup → Deployment images**. Choose **Prepare WireGuard only** to provision the host tunnel and test access before any registry exists. This installs the VPN and firewall on a fresh host, keeps public SSH available and stops before application deployment. Keep the provider console open. Import the private `~/.celestia-owner/owner.conf` into WireGuard on your Mac. Resume with the same plan and workspace.

## One release for five roles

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

The server must be able to pull every approved image. The wizard never publishes a release or copies a registry password. Websites use their reviewed Git sources and separate builds. [Provider packages](scripts/OWNER-PROVIDERS.md), edge certificates and the remaining [server prerequisites](MAC-SETUP.md) still apply.

## Trust and role assignment

1. The installer pulls each distinct image once. A network-isolated Celestia job initializes KeyForge and the private CA. Back up `/etc/celestia-owner/native` securely together with the service volumes. Only the bootstrap job gets the CA directory. Auth receives the public CA and its signing material. The wizard fills missing local client and authority credentials.
2. The host starts KeyForge and Fleet first. The reviewed plan seeds the allowed and initial roles for `owner-host`. The host reads Fleet over TLS 1.3 with a client certificate and a view token. Missing or extra assignments halt installation. The check covers role membership. The plan pins the actual images.
3. The host starts the remaining services separately. Fleet and Package keep independent persistent state. Package uploads return HTTP 503 unless the operator supplied both `secrets/package-service/release.gpg` and `secrets/package-service/fingerprint` for signed releases.
4. This is the initial one-host assignment check. Continuous reconciliation by a managing daemon, Primary-authorized updates and broker enrollment require separate rollout configuration. The bootstrap VPN is independent of dashboard profile issuance.

## Verification

Run `python3 -B -m unittest test_owner_images` in scripts. For the native smoke test set `NOVA_SPLIT_RUNTIME` to an installed Linux runtime containing KeyForge, NovaFleetRegistryService and NovaPackageService on a read-only path including all parents. Run `python3 -B test_owner_native.py`. It uses temporary credentials and loopback ports, repeats initialization, checks HTTPS and mutual TLS, rejects a role mismatch and checks unsigned publication is disabled. A full Docker installation and physical Mac remain staging checks.
