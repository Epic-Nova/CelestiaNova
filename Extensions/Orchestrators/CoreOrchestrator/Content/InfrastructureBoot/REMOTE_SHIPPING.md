# Remote Celestia Shipping staging

InfrastructureBoot records the catalog role, destination, and `native` or `container` hosting of each offering. Use one catalog-pinned version 2 plan to review a topology. Celestia can stage Shipping for one explicitly selected remote native offering per command. The supported role bundles are Gateway, KeyForge, Primary, CDN, Storage, and CoreDNS when the selected catalog publishes them. A target uses a lowercase DNS hostname or canonical IPv4 address.

## Prepare the operator and receiver

Run the operator command from Linux with Node.js, Python 3.11 or later, OpenSSH, and a local SSH agent containing the authorized identity. OpenSSH can use a hardware-backed identity already loaded into that agent. Use an independently verified, dedicated `known_hosts` file for each destination. Use plain exact host entries, or `[host]:port` when the port differs from 22. Keep Windows-side and WSL-side agent access explicit if using WSL. The operator client ignores ambient SSH configuration and disables forwarding, proxies, local identity files, and password and interactive authentication.

In the operator workspace, put the policy in `.runtime/infrastructure-remote-policy.json` with mode `0600`. Use the hashes of the exact reviewed plan file and the `SHA256SUMS` file of the separately approved role-specific Shipping bundle. The existing `scripts/build-native-role.sh` generates the extension profile and inventory. Obtain the bundle and its approved digest through your trusted release process. The destination and role must match the chosen plan offering.

```json
{
  "version": 1,
  "plan_sha256": "<64 lowercase hex characters>",
  "destinations": {
    "gateway.example": {
      "ssh": {
        "user": "celestia-stage",
        "port": 22,
        "known_hosts_file": "/srv/operator/trust/gateway.known_hosts"
      },
      "native": {
        "role": "gateway",
        "bundle_directory": "/srv/operator/releases/celestia-gateway-shipping",
        "sha256sums_sha256": "<64 lowercase hex characters>",
        "platform": "linux-amd64"
      }
    }
  }
}
```

The destination administrator provisions `scripts/remote-shipping.py` as the executable `/usr/local/lib/celestianova/receive-infrastructure-release`, owned and writable only by root. Use an unprivileged dedicated SSH account. Restrict the authorized operator key to that fixed forced command with OpenSSH `restrict` and `command="/usr/local/lib/celestianova/receive-infrastructure-release"`. Pre-create the private staging directory, owned by that account with mode `0700`. Store the receiver approval in `/etc/celestianova/infrastructure-native-policy.json`, owned by root and readable by the receiver account. The approval must identify the same reviewed plan, role, platform, host, and Shipping digest.

```json
{
  "approval": {
    "version": 1,
    "host": "gateway.example",
    "role": "gateway",
    "platform": "linux-amd64",
    "plan_sha256": "<same approved plan digest>",
    "sha256sums_sha256": "<same approved Shipping inventory digest>"
  },
  "staging_directory": "/var/lib/celestia-shipping-stage/releases"
}
```

## Stage one offering

```sh
CelestiaNova --load-extension coreorchestrator --run-once \
  --stage-infrastructure-shipping /srv/operator/topology.infraboot \
  --infrastructure-catalog-base "$APPROVED_CATALOG_ORIGIN" \
  --infrastructure-workspace /srv/operator \
  --infrastructure-offering gateway
```

Celestia checks the current catalog against the plan pin, checks the exact plan bytes and approved host and role, and verifies the local bundle before starting SSH. The receiver checks the independent approval and platform, then hashes every transferred file and checks the Shipping profile and included libraries before publishing the staged directory. A matching retry returns the same staging receipt. A different or damaged staged directory causes an error. Keep deployment settings and credentials in the destination's Celestia configuration. Use a clean Shipping build. The receiver rejects copied runtime state, logs, and private key files.

This command reports staging. Native service activation needs a target-side installer for the selected role and existing destination configuration. The current full systemd installer requires Docker bootstrap assets that the role-specific Shipping build omits.

`--apply-infrastructure-plan` handles local container plans. For an existing remote Docker host, container apply needs a Celestia receiver with operator authorization and a checked policy for that exact target and action. The current remote Mesh allowlist supports read-only status operations. Remote container plans can be validated and exported, and staging or apply rejects their execution without invoking Docker.
