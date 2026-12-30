# CoreDNS with Redis and response rate limiting

[Regional routing](../../../../../../Docs/REGIONALES-ROUTING.md) · [Zone profiles](../Presets/README.md)

The optional `nova_geo` handler filters authoritative A and AAAA responses after the shared cache returns them. It matches the resolver source IP against operator-provided prefixes. It ignores EDNS Client Subnet. Prepare the health mount on every node before enabling the policy. Roll out the new binary everywhere first. A record without a fresh eligible destination fails with SERVFAIL.

### PostgreSQL policy rollout

1. Start the [lease collector](../../../../CoreOrchestrator/Content/InfrastructureBoot/deploy/network/ingress-ha/REGIONS.md) on every DNS host. Install the `-pg1-geo2` image and run `--coredns-service up` on each host to reconcile mounts, even if the image is already current. Verify the running image ID, directory mount and read permissions before publishing. Retire any older readers first, since they cannot enforce this barrier.
2. Before converting an existing unfiltered name, lower its TTL and positive cache lifetime. Wait out previously published DNS and Redis TTLs. Already cached responses can live through a policy change. For strict cutovers use a new name or drain stale listeners until they have refreshed.
3. Publish through the primary and immediately run `--coredns-sync refresh` on each replica. On a cache miss the reader checks the database generation. Whenever it changes, PostgreSQL returns the rendered zone and its policy from the same statement. The reader checks the active block's names, TTL, resolver prefixes and destinations before accepting those records. A mismatch, including newly enabled or removed GeoDNS, returns SERVFAIL for cache misses in that zone until the listener loads the matching policy. An ordinary change to records with the same policy remains available.
4. Verify each listener directly with uncached queries for the relevant addresses, including a withdrawal and recovery. The PostgreSQL mode of [GeoSmoke.py](../../Tests/GeoSmoke.py) exercises opposing reader configurations against an isolated database while enabling, changing and removing the policy.

Use this image for [native PostgreSQL deployments](../POSTGRES.md). The C++ orchestrator manages listener configuration and the validated zone catalogue. The Go plugin `nova_postgres` uses lib/pq with TLS hostname validation and a pinned WireGuard address. Its pool is bounded to eight connections. `redis_cache` v1.3.2 handles positive and negative responses. On each miss PostgreSQL confirms the current revision. A timeout produces SERVFAIL. Cache entries are namespaced by cluster, zone and active revision.

The older standalone and Redis snapshot modes described below are explicit alternatives for existing deployments. Only these modes answer from local master files. The long-lived PostgreSQL listener has a reader credential. A short-lived publication container receives the writer credential on the primary.

## Build and verify

Run these commands from the package or repository root using Docker BuildKit.
The final scratch image contains the server and helper, CA bundle and license
files. The build pins the Go toolchain image by digest. Go verifies the pinned
CoreDNS 1.15.0 and Redis module checksums against `go.sum`. No image registry
push is required.

```bash
image=celestia/coredns:1.15.0-redis-cache-1.3.2-rrl-ac1135e-pg1-geo2
extension=Extensions/Orchestrators/Networking/CoreDNSOrchestrator
docker build --tag "$image" "$extension/Content/Plugins"
docker run --rm --network none "$image" -version
docker run --rm --network none "$image" -plugins
```

For offline installs, transfer a trusted archive from a host with the same
architecture. Verify its checksum against the release manifest, then load it
with `docker image load -i celestia-dns-image.tar.gz`. Verify the tag, version
and plugin list using the commands above. Celestia sets `pull_policy: never`
for this custom image.

Where the builder uses an internal HTTPS proxy, use the additional build
argument `--secret id=build-ca,src=/path/to/trusted-ca-bundle.pem`. This trust
bundle is for module downloads only. The runtime keeps its own CA trust.

The [operator guide](../README.md) covers the Celestia commands. The server
accepts the standard CoreDNS `-conf` argument. The helper uses the same
entrypoint with `snapshot` as its first argument. Run as the UID and GID
that own the mode-0700 staging directory. The container needs a read-only
root filesystem and no Linux capabilities.

## Response rate limiting

The image runs [rrl at ac1135e](https://github.com/coredns/rrl/tree/ac1135e077ba5cd312e96b5902280dce3eda1c30)
before the Redis cache and authoritative file handler. Each server block has
its own counters. The following top-level specification fragment enables
observation with the same limits used for enforcement.

```json
{
  "rrl": {
    "mode": "observe",
    "responses": 20,
    "nxdomains": 10,
    "errors": 5,
    "requests": 200,
    "window": 15,
    "slip": 2
  }
}
```

* `observe` enables `report-only`. It counts excess traffic without dropping
  messages. The managed Corefile exposes no public metrics endpoint. In an
  isolated diagnostic Corefile use `prometheus 127.0.0.1:9153` to inspect
  `coredns_rrl_requests_exceeded_total` and `coredns_rrl_responses_exceeded_total`.
* `enforce` limits UDP responses per category and client prefix (IPv4 /24 and
  IPv6 /56). The example allows 20 matching positive replies per second and
  groups NXDOMAIN replies by authoritative zone. Every second suppressed
  reply carries the TC bit so a resolver can retry via TCP. The overall
  request limit covers both UDP and TCP and drops excess requests outright.
  Keep enough headroom for resolvers behind shared addresses and TCP retries.

Start with observation and tune the rates against normal peak traffic.
RRL is local to each server. It tracks up to 100,000 entries per block.
New entries may escape limits at capacity. Wildcard answers can be tracked
under separate query names. Keep network-level limits in place and budget
memory for the upstream per-client metrics, which are separate from that table.

## Redis policy

Keep a dedicated, persistent Redis primary for snapshot exchange. Enable
durable writes, an appropriate backup policy and `noeviction`. Cache entries
are disposable. Deploy a separate bounded Redis cache with its own eviction
policy. If one Redis instance must hold both kinds of keys, only evict
volatile keys and reserve space for publication. Losing the snapshot key
also loses Redis's revision history. Recover it from the trusted primary.
Replicas keep serving their last successful revision if synchronization fails.

Use distinct strong KeyForge passwords per role. For the example namespace
`mail`, the following ACL fragments are sufficient for the tested Redis 7
configuration. Add the user state and password via the deployment's protected
credential system. Match the cache pattern to the rendered `key_prefix`.
Keep the writer trusted and limited to one namespace.

| Role | Key pattern | Commands |
| --- | --- | --- |
| DNS response cache | `~nova-mail:*` | `+ping +get +ttl +set +expire` |
| Snapshot reader | `~nova:snapshot:mail` | `+hmget` |
| Snapshot publisher | `~nova:snapshot:mail` | `+hmget +hset +watch +multi +exec +unwatch` |

The server receives its own password from a read-only file at
`/run/secrets/redis-password`. The entrypoint expands the password placeholder
in memory. Use at least 16 characters, with a maximum of 512. Random hex is
suitable. Avoid whitespace and Corefile metacharacters. The snapshot helper
uses the same mount path in a separate container with the appropriate reader
or writer secret. Never put passwords in the Corefile, image, Compose
environment or arguments.

Use TLS outside loopback. The server uses `endpoint host:port` with `tls`
and the optional `tls_ca /run/secrets/redis-ca.pem` directive. The helper
accepts `tls://host:port` and automatically loads that CA mount if present.
Both verify the certificate chain and hostname. Issue the certificate for
the actual DNS name or IP used by the client.

## Snapshot protocol

Celestia calls these forms internally.

```text
snapshot push [tls://]host:port acl-user namespace revision
snapshot pull [tls://]host:port acl-user namespace minimum-revision
```

A push reads `/run/snapshot/zone.json` from a private read-only mount. It
compares the current Redis revision using `WATCH` and atomically updates
`revision` and `payload` in the `nova:snapshot:<namespace>` hash with
`MULTI/EXEC`. Repeating an identical publication is safe. Stale writes and
different payloads for the same revision fail. A pull reads both fields
with a single `HMGET`. A missing, malformed or older snapshot fails. An
equal revision is downloaded for consistency checks. Successful downloads
use a mode-0600 temporary file and atomic rename into the writable staging
directory. Celestia validates the namespace, revision and complete zone
specification before activating it.

The transport limits JSON objects to 2 MiB. The smaller DNS specification
limit still applies. Never share a staging directory across concurrent jobs.
Each successful process emits one JSON receipt with `status` and `revision`.

## Integration test

Run from the repository root on Linux with OpenSSL, `dig`, Python 3 and
Docker host networking. The test creates temporary loopback-only Redis and
DNS listeners and a disposable certificate. It verifies TLS, isolated ACLs,
cache hits, NXDOMAIN after a cache hit, invalidation on revision change,
UDP limits on positive and NXDOMAIN answers, TCP fallback, report-only metrics,
stale snapshot rejection, idempotency, protected downloads and continued DNS
service during a cache outage.

```bash
docker pull redis:7-alpine
python3 Extensions/Orchestrators/Networking/CoreDNSOrchestrator/Tests/PluginSmoke.py
```
