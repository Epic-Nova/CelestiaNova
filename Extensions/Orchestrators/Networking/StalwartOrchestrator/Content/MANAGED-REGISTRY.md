# Automatic Stalwart membership in the Docker lab

For staging with databases installed on Debian use the [native profile](README.md).

Choose `STALWART_REGISTRY=managed` for the first profile in a new local
mail cluster. Celestia starts a dedicated PostgreSQL 17 project and a separate
private Redis 7 coordinator before the first mail node. Later profiles join
the same cluster automatically. Each profile still needs its own WireGuard
key pair, subnet and mail bind address. The two infrastructure services use
an internal Docker network with no published ports. The mail coordinator has
its own credentials and data, independent of any DNS cache.

This mode targets one Docker Engine with a local inventory. It avoids a
migration from a standalone store when the second profile is created.
For hosts on different engines, use the [external registry](README.md#multiple-nodes)
and configure shared infrastructure, a coordinator and encrypted transport on
the target network. Pointing different engines at one managed file inventory
could silently create separate databases. Celestia rejects that configuration.

## Setup

Prepare the KeyForge CA, WireGuard image and environment described in the
[mail guide](README.md). Provide three separate random secrets in the
KeyForge credential directory. Use 32–256 characters each, hex or base64url
without padding, with file mode 0600 or stricter. The example uses cluster
`west`. The PostgreSQL instance name is `mail-west`.

| KeyForge credential file | Purpose |
| --- | --- |
| `keyforge_postgresql-mail-west-admin` | PostgreSQL maintenance account |
| `keyforge_postgresql-mail-west-application` | Stalwart database login |
| `keyforge_stalwart-coordinator-west` | Private mail coordinator |

Supply these through the existing systemd credential backend. Only the
database receives its maintenance password. No standalone bootstrap
password or prebuilt registry JSON is needed. The service images must be
available to the local Docker engine.

Run from the package root with the `mail_action` Bash function from the
[mail guide](README.md#plan-prepare-and-start).

```bash
export STALWART_REGISTRY=managed STALWART_CLUSTER=west
mail_action --stalwart-plan first
mail_action --stalwart-prepare first
mail_action --stalwart-up first
mail_action --stalwart-status first
mail_action --stalwart-list
```

`prepare` reserves the hostname and writes protected configuration without
starting containers. `up` includes preparation, registry setup and the
private mail deployment. `--stalwart-registry-up first` starts only the
registry and prepares the first profile, useful for preflight checks.

During initial setup Celestia runs temporary Stalwart containers on the
private database network. The native `x:Bootstrap/set` method initializes
the application schema, shared store, administrator, domain `epicnova.net`
and Redis configuration. Then `x:Coordinator/set` activates the native
`Default` coordinator backed by that Redis instance. No public ACME request,
MX publication or DKIM generation is performed. Configure domain policy,
keys, listeners and TLS in the VPN-only administration panel before use.

The native administrator is `admin@epicnova.net`. Retrieve its generated
initial password through a privileged, private channel from
`$CELESTIA_RUNTIME_ROOT/stalwart-registry/west/admin.json`. This mode-0600
file is never mounted into a permanent mail node. Once initialization
succeeds, change the password in Stalwart, enable MFA and remove the
initial password file from the host. Preserve the `initialized` marker.
The CLI never prints this password. A failed initialization may leave a
private pending response in the group directory for recovery on retry.

## Add a member

On the same engine, supply the second profile's WireGuard settings and a
different available mail address. One local inventory assigns the next
stable hostname. With exactly one managed cluster, the new profile inherits
its assignment. For more than one, select `STALWART_CLUSTER` explicitly.

```bash
unset STALWART_REGISTRY STALWART_CLUSTER
export STALWART_MAIL_ADDRESS=127.0.0.2
export WIREGUARD_ADDRESS=10.72.31.1/30 WIREGUARD_PEER_ADDRESS=10.72.31.2
export WIREGUARD_LISTEN_PORT=51821
export WIREGUARD_PRIVATE_KEY=keyforge://wireguard/ops-second
export WIREGUARD_PEER_PUBLIC_KEY="$(cat /etc/celestianova/ops-second.pub)"
mail_action --stalwart-plan second
mail_action --stalwart-up second
mail_action --stalwart-status second
```

The loopback example requires a locally reachable VPN peer. Replace the
address for deployments with external connectivity. `endpoints.internal`
describes the WireGuard panel. `endpoints.public` lists configured mail and
tunnel sockets on non-loopback binds, and `endpoints.local` covers loopback
test binds. These are configuration records. Verify reachability separately.
Keep internal endpoint metadata behind operator authorization in any portal.

The service ensures database and coordinator readiness without recreating
healthy containers. It only submits the native bootstrap when the group
is first initialized. Each Stalwart node obtains its own lease. Plan and
prepare reject implicit migration of an existing standalone or externally
managed node. Explicit `STALWART_REGISTRY=standalone` keeps a new profile
independent. In the absence of a managed cluster, leaving both selector
variables unset still creates a standalone profile.

## Operations and boundaries

```bash
./bin/CelestiaNova --load-extension postgresqlorchestrator --run-once --postgresql-status mail-west
mail_action --stalwart-down second
mail_action --stalwart-down first
mail_action --stalwart-registry-down west
```

Stop member profiles before stopping the shared services. Registry shutdown
keeps the PostgreSQL volume and inventory. Bring the profile up again with
its original settings. The Redis coordinator uses temporary data for
coordination. PostgreSQL holds the durable shared application data. Back up
the volume, protected runtime, configuration and credentials together. If
the expected volume is missing or has changed, verify backups and identity
before recovery. Never change a stored password by editing only the
credential input. Rotation requires a planned change in the target service
and all of its consumers.

A single PostgreSQL primary and Redis coordinator remain single points of
failure. Replication, failover, backup validation, mail delivery policy and
multi-engine transport remain separate deployment tasks.

## Verification

Run `python3 Extensions/Orchestrators/Networking/StalwartOrchestrator/Tests/ManagedRegistrySmoke.py <package> --canvas`
from the repository with local Docker access. The disposable test verifies
authenticated startup, both node leases, membership and administrator logins,
the two live Redis subscriptions and preserved state after a database restart.
The disposable administrator uses the Celestia CLI to create a test domain
and mailbox, toggle domain state, change quotas, rename and delete temporary
objects. With `--canvas` and Python pexpect it also creates a domain in the
terminal form and verifies it via the CLI.
The test checks that the mailbox cannot read the coordinator configuration.
It verifies discovery on both members and checks that an alternate Host
header leaves the configured session origin unchanged. The mailbox user
saves a draft and attachment on the first member, reads the draft and compares
the downloaded bytes on the second, then repeats the read in a fresh container
after restarting the database. The test uses the private HTTP backend and
sends no mail. Test the actual VPN and HTTPS proxy separately.
The test publishes no ports. It runs the mail process on the private network
without requiring a WireGuard kernel module.

The implementation follows Stalwart v1.4's [native bootstrap](https://github.com/stalwartlabs/stalwart/blob/v1.4.0/crates/jmap/src/registry/mapping/bootstrap/deployment.rs)
and [coordinator selection](https://github.com/stalwartlabs/stalwart/blob/v1.4.0/crates/coordinator/src/bootstrap.rs).
