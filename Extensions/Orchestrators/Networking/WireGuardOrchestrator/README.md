# WireGuard Orchestrator

Each profile describes two peers in a private IPv4 subnet. Provide the local
host and prefix in `WIREGUARD_ADDRESS` (for example `10.71.10.1/30`), the
peer's distinct host in `WIREGUARD_PEER_ADDRESS`, the peer's public key in
`WIREGUARD_PEER_PUBLIC_KEY` and the local UDP port in
`WIREGUARD_LISTEN_PORT`. `WIREGUARD_PRIVATE_KEY` carries an opaque
`keyforge://` reference. Use a separate private subnet for each VPN layer.

`WIREGUARD_PEER_ENDPOINT` is an optional IPv4 address and UDP port for an
authorized peer. With an endpoint, `WIREGUARD_KEEPALIVE_SECONDS` can also
request keepalives. The default is zero. The generated configuration binds the
peer to its tunnel address and uses `Table = off`. The interface creates its
connected subnet route when the container starts.

From the root of the Celestia package:

```sh
./bin/CelestiaNova --describe-parameters wireguardorchestrator --json
./bin/CelestiaNova --load-extension wireguardorchestrator --run-once --wireguard-validate local-pair
./bin/CelestiaNova --load-extension wireguardorchestrator --run-once --wireguard-preview local-pair
./bin/CelestiaNova --load-extension wireguardorchestrator --run-once --wireguard-prepare local-pair
```

Validation and preview run on Windows and Linux without loading a credential
or querying a peer. On Linux, preparation reads the KeyForge credential and
atomically writes `$CELESTIA_RUNTIME_ROOT/wireguard/local-pair/wg0.conf` with
mode 0600. The runtime root must be an existing absolute directory owned by
the Celestia process user. Repeating the same configuration is idempotent.
An existing conflicting file is preserved. Preview only prints the public
configuration.

Set the InfraBoot WireGuard profile's `WIREGUARD_CONFIGURATION_DIRECTORY` to
the prepared profile directory. The existing container starts WireGuard in its
own Linux network namespace and keeps forwarding disabled. Prepare the bind
mount as the Linux UID that maps to root inside the tunnel container (UID 0 on
a standard Docker engine). The restricted container relies on file ownership
to read the mode-0600 configuration.

For a Linux interface in Celestia's current namespace, run
`--wireguard-probe <interface>` with `--load-extension wireguardorchestrator
--run-once`. It reports healthy for a local peer handshake within three
minutes, degraded for an interface without a fresh handshake, or unhealthy if
status is unavailable. The InfraBoot container uses the same status check for
its own interface. Check that container for its status when Celestia runs in a
different namespace.

VPN membership in an Auth API Shard describes the intended network. The local
commands validate an operator-supplied peer plan. Automatic enrollment,
membership authorization and revocation require the MeshCore/EtherCore
contract.

`bash Tests/smoke.sh <linux-shipping-package> <ftxui-include-path>` uses the
locally tagged `infrastructureboot/wireguard:local` image with two isolated
test peers. Run it as the UID that maps to root inside the tunnel container so
the peers can read their private bind mounts. Set `WIREGUARD_TEST_IMAGE` to
use another local build of the same asset.

## Private Stalwart administration

[StalwartOrchestrator](../StalwartOrchestrator/Content/README.md) calls the
same profile provider with `mail-<profile>`. Build the image from the
packaged `Content/InfrastructureBoot` directory. The `mail` entry point
installs nftables rules in the shared network namespace before creating
`wg0`. It permits HTTPS through WireGuard on 443, redirects it to the
private proxy and blocks direct ingress to 8080 and 8443. Port 80 on
WireGuard redirects to the HTTPS hostname. The deployment requires a
healthy interface and ruleset before it starts dependent containers. A
fresh handshake is checked separately when the operator connects.

WireGuard authentication uses peer keys. Trust in the private panel's
HTTPS certificate comes from the KeyForge CA. Distribute the server's
WireGuard public key and verified CA certificate through a trusted channel.
