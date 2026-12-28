# Stalwart with private administration

The extension runs Stalwart v1.4.0, WireGuard and an nginx TLS proxy in one
Docker network namespace. The native Stalwart UI and its HTTP APIs stay
private. Use the UI to configure domains, accounts, listeners, storage, spam
policy, DKIM and delivery. The CLI manages deployment and identity.

Choose the [managed PostgreSQL and Redis registry](MANAGED-REGISTRY.md)
before the first reservation if later nodes should automatically join one
local cluster. The standalone steps below preserve independent deployments.

## Before the first deployment

Use a Linux host with local Docker Compose v2, kernel WireGuard and nftables
support, and permission to publish the low mail ports. Grant Docker access
only to trusted operators. Use the package root as the working directory.
Build the supplied image once per host. The Compose project requires the
local tag and never pulls it from a registry.

```bash
docker build -t infrastructureboot/wireguard:local \
  Extensions/Orchestrators/Networking/WireGuardOrchestrator/Content/InfrastructureBoot
./bin/CelestiaNova --describe-parameters stalwartorchestrator --json
```

Provide existing absolute, owned mode-0700 directories for `CELESTIA_RUNTIME_ROOT`
and `KEYFORGE_PKI_ROOT`. Initialize the KeyForge internal CA once. Use private
systemd credentials in `CREDENTIALS_DIRECTORY`. For the example profile `first`
the credential filenames are as follows.

| File | Contents |
| --- | --- |
| `keyforge_pki-ca-password` | High-entropy CA passphrase, 24–512 bytes |
| `keyforge_wireguard-ops` | Server private key from `wg genkey` |
| `keyforge_stalwart-bootstrap-first` | Initial admin password, 24–512 characters without whitespace |

Keep these files mode 0600 or stricter. Generate the operator's separate
WireGuard key pair on their device. Copy only its public key to the host,
for example to `/etc/celestianova/ops.pub`. Keep the server's public key for
the client. The private key reference maps to the credential filename above.
The host also needs the official Stalwart and nginx images and outbound HTTPS
for Stalwart's first download of its [admin bundle](https://github.com/stalwartlabs/webui/releases/download/v2/webui.zip).
Check DNS, trust roots and egress if the API is healthy but `/admin/` fails.

## Plan, prepare and start

Run in Bash with the environment and credentials of the service account.
The example publishes mail and WireGuard on loopback for local testing.
Choose a specific routable IPv4 address for an external operator or explicitly
set `0.0.0.0` to publish on all IPv4 interfaces. Check firewall policy first.

```bash
set -eo pipefail
export CELESTIA_RUNTIME_ROOT=/var/lib/celestianova/mail-runtime
export KEYFORGE_PKI_ROOT=/var/lib/celestianova/pki
export STALWART_MAIL_ADDRESS=127.0.0.1
export WIREGUARD_ADDRESS=10.72.30.1/30 WIREGUARD_PEER_ADDRESS=10.72.30.2
export WIREGUARD_LISTEN_PORT=51820
export WIREGUARD_PRIVATE_KEY=keyforge://wireguard/ops
export WIREGUARD_PEER_PUBLIC_KEY="$(cat /etc/celestianova/ops.pub)"
mail_action() {
  ./bin/CelestiaNova --load-extension stalwartorchestrator --run-once "$@" | sed -n '/^{/p'
}
mail_action --stalwart-plan first
mail_action --stalwart-prepare first
mail_action --stalwart-list
mail_action --stalwart-up first
mail_action --stalwart-status first
```

Use a stable profile name up to 32 characters, starting with a lowercase
letter or digit and containing only those characters and dashes. The plan
previews an available number. Preparation reserves it in the inventory,
creates the server tunnel, requests an internal certificate and writes private
deployment files. A later error keeps the reservation for a retry. The saved
WireGuard peer must match on subsequent runs. Stop the profile and securely
archive the old tunnel directory before an intentional peer rotation.

`up` prepares and recreates the project. Its health checks require the
WireGuard interface and firewall before starting mail, then the live Stalwart
API and UI before starting nginx. `status` reports the profile, Compose states and the peer handshake.
A handshake within 180 seconds is `healthy`. An idle peer is `degraded`.
A stopped or inaccessible interface is `unavailable`. On
failure check the profile's service states. Run `mail_action --stalwart-down first`
to stop the project, retaining the hostname, runtime, configuration and data
volumes. Back up these volumes, the credentials, inventory and PKI separately.

### Access through WireGuard

Configure the operator device with `10.72.30.2/30`, the server public key,
the server's **routable** IP and UDP port 51820 as its endpoint, and
`AllowedIPs = 10.72.30.1/32`. Optionally use a 25-second keepalive behind NAT.
The server accepts that peer's `/32` only. Verify the internal root fingerprint
through an independent channel before trusting the CA certificate on the
operator device. Add a private resolver override or hosts entry mapping
`mlsrv1.epicnova.net` to `10.72.30.1` on that device. Keep the public A and MX
answers pointed at the mail service. Use a separate name or IP for the VPN
endpoint to avoid routing the tunnel through itself.

From the connected client open `https://mlsrv1.epicnova.net/admin/`. The first
login uses `admin` and the bootstrap credential. Complete the Stalwart setup
wizard, configure a permanent administrator with MFA and run `--stalwart-up first`
again so the process starts without the recovery account. Keep the bootstrap
credential available to the broker for subsequent preparation. The launcher
uses it only while `/etc/stalwart/config.json` is absent. Check the handshake
on the server after accessing the panel.

```bash
docker compose --env-file /dev/null --project-name celestia-mail-first \
  -f "$CELESTIA_RUNTIME_ROOT/stalwart/first/compose.json" \
  exec -T wireguard /bin/sh /run/tunnel status
```

### Traffic and certificates

| TCP ports | Behavior |
| --- | --- |
| 25, 465, 993, 995, 4190 | Published for SMTP, submission over TLS, IMAPS, POP3S and ManageSieve. Standard listeners after setup. |
| 587, 143, 110 | Published for submission, IMAP and POP3. Enable the corresponding STARTTLS listeners in Stalwart if required. |
| 80, 443 | WireGuard only. HTTP redirects to HTTPS. The tunnel redirects HTTPS to the internal proxy on 8443. |
| 8080, 8443 | No host port mapping. nftables blocks direct inbound access. Keep the Stalwart HTTP backend on 8080. |

The only published UDP port is the selected WireGuard port. Keep the management
protocol off the published mail ports. JMAP and other HTTP services share the
private boundary. Check external firewall rules, provider SMTP restrictions,
forward and reverse DNS, SPF, DKIM, DMARC and TLS before receiving real mail.

The panel always uses `internal/mlsrvN.epicnova.net`. `STALWART_MAIL_TLS=native`
uses Stalwart's own mail TLS settings. To supply a separate public certificate,
configure the KeyForge public issuer or import a trusted chain and set
`STALWART_MAIL_TLS=public` before preparation. In Stalwart's certificate
settings select the file sources `/run/mail-tls/chain.pem` and
`/run/mail-tls/key.pem` for the mail host. Only the mail container receives
these files. Repeat `up` after certificate rotation and check the served
certificate on each enabled protocol. The CA signing key stays with KeyForge.

## Multiple nodes

For one host, `$CELESTIA_RUNTIME_ROOT/stalwart/nodes.json` tracks assignments.
For multiple hosts, set `STALWART_INVENTORY` **before the first reservation**
to the same owned mode-0700 directory on a filesystem with reliable cross-host
`flock` and atomic rename. Retry lock conflicts. Preserve the inventory when
moving hosts. Separate inventories can assign the same name. The first two
profiles receive `mlsrv1.epicnova.net` and `mlsrv2.epicnova.net`. Stopping a
profile keeps its number. Use distinct host IPs, peer subnets and keys per
deployment. Choose UDP ports that do not conflict.

For an external registry shared by nodes in a Stalwart cluster, set `STALWART_CLUSTER=team` on every
node from the beginning. Provision `keyforge_stalwart-registry-team` with the
same protected single-line Stalwart 1.4 data-store JSON used as its
`config.json`. Supported `@type` values are `PostgreSql`, `MySql` and
`FoundationDb`. Use an existing reachable shared registry with TLS, an
administrator and compatible listeners. The cluster path uses this credential
in place of a bootstrap password. Each node registers its own lease. A profile
cannot switch registries, and the launcher refuses to overwrite a different
saved configuration. Optional `STALWART_ROLE` and `STALWART_PUSH_SHARD` select
a defined role and a positive shard number.

Provision shared message storage and the native Stalwart coordination
backend according to the deployed edition. A shared registry alone does not
provide replication, backups, load balancing or automatic failover. Test these
properties before routing production traffic to a second MX.

## Verification and references

From the repository, run `python3 Extensions/Orchestrators/Networking/StalwartOrchestrator/Tests/HostingTests.py <package> --docker-dns`
for CLI, PKI, manifest and live DNS checks. `Tests/ClusterSmoke.py <package>`
uses local `postgres:17-alpine` and `stalwartlabs/stalwart:v1.4.0` images on an
isolated network. It verifies both node leases. The live gateway test uses
`--service-gateway` on a read-only installation with protected ancestors.

See [Stalwart documentation](https://stalw.art/docs/), the pinned
[container definition](https://github.com/stalwartlabs/stalwart/blob/v1.4.0/Dockerfile)
and [listener defaults](https://github.com/stalwartlabs/stalwart/blob/v1.4.0/crates/common/src/manager/defaults.rs).
