# CoreDNS authoritative zones

Use the packaged CLI from the package root. The host writes one JSON response
line alongside its logs. Check the exit status and read the line starting with
`{`. The [action descriptor](Actions/coredns-zone-management.json) and
[input schema](Schemas/coredns-zone-management.schema.json) describe the
interface for future automation. The C++ validator also checks record semantics.

See [CanvasCore and synchronization](SYNC.md) for the schema-driven
terminal editor, plugin image, optional response limits and the primary/replica
setup. Use [PostgreSQL over WireGuard](POSTGRES.md) for new clusters. Only the primary accepts zone changes in that setup.

## Domain presets

See the [public and internal domain presets](Presets/README.md) for a Linux CLI
preview using `--coredns-preset` with `--coredns-view public` or
`--coredns-view internal`. Both produce a loopback-only plan for review before
publishing. The private network uses its own DNS runtime and storage.

## Staging setup

Run `./bin/CelestiaNova --celest setup coredns mirai auto`. The primary
context includes `derived.initialSpecification` and `derived.membership`.
Any other node label receives a read-only membership and an empty listener.
Use the private, reviewed output of a previous setup as `CELESTIA_SETUP_SOURCE`
to copy the approved Redis and PostgreSQL endpoints and namespace. Profiles use loopback
by default. Set the listener and advertised address independently. Review
`derived.recordsForPrimary` on the primary before delegating a secondary.
The setup command prints a plan and makes no live DNS changes.

## Run the standalone loopback example

This example stores zone files locally. The PostgreSQL profile has a separate [installation and publishing procedure](POSTGRES.md). Keep the two runtime directories separate.

Linux hosting needs a local Docker Engine with Compose v2, host networking,
a free socket on both transports, and `dig` on the host. The private directory
belongs to the account running Celestia. Keep other files outside this directory.
Use a fresh directory for this example and run it once.

```bash
set -eo pipefail
export CELESTIA_COREDNS_RUNTIME_ROOT="$HOME/.celestia-dns"
install -d -m 0700 "$CELESTIA_COREDNS_RUNTIME_ROOT"
dns_action() {
  ./bin/CelestiaNova --load-extension corednsorchestrator --run-once "$@" | sed -n '/^{/p'
}
spec=Extensions/Orchestrators/Networking/CoreDNSOrchestrator/Content/Examples/mail.json
dns_action --coredns-validate "$spec"
dns_action --coredns-plan "$spec"
dns_action --coredns-apply "$spec" --coredns-expect 0
dns_action --coredns-service up
dns_action --coredns-service status
dns_action --coredns-service probe
dig @127.0.0.1 -p 10553 example.test MX +norecurse
dns_action --coredns-show active
dns_action --coredns-export 1
```

`up` starts or recreates `coredns/coredns:1.15.0`. Alternatively launch
`coredns -conf "$CELESTIA_COREDNS_RUNTIME_ROOT/Corefile"` under a supervisor
that can read the deployment directory. Use one supervisor per listener.
`status` reports Compose state. `probe` queries each SOA over TCP and UDP and
compares its serial with the active revision. Activation is atomic on disk.
Allow a few seconds for the [reload plugin](https://coredns.io/plugins/reload/)
and retry the probe before declaring a rollout successful.

## Preview a CoreDNS-QuickStart zone

```bash
umask 077
dns_action --coredns-import "$PWD/example.zone" --coredns-origin example.net > preview.json
jq '{sourceSerial, normalizedTTL, normalizedTXT}' preview.json
jq '.specification' preview.json > candidate.json
dns_action --coredns-validate "$PWD/candidate.json"
```

The native reader accepts QuickStart master files up to 1 MiB. Begin with
one apex SOA. Include an apex NS pointing to the SOA primary. Owners may be
relative, `@`, or absolute within the requested origin. Indentation with
spaces or tabs inherits the preceding owner. Keep explicit owners in column
one. Targets must be absolute. `IN` is the only supported class. It is the
default and can appear before or after the TTL. A TTL may use seconds or
duration units `w`, `d`, `h`, `m` and `s`, including combinations. Provide
`$TTL` for records without a TTL. The SOA serial must remain numeric.

```dns
$ORIGIN example.net.
$TTL 1h30m
@ IN SOA ns.example.net. admin.example.net. (
    2025010101  ; serial
    2h 15m 1w 5m )
  IN NS ns.example.net.
ns 60 IN A 192.0.2.1
      IN AAAA 2001:db8::1
_dmarc IN TXT ( "v=DMARC1; "
                "p=none" )
```

Use one non-nested pair of parentheses for continuation. Close each quoted
string on the same line. A semicolon starts a comment outside quotes.
Adjacent quoted TXT strings concatenate without an inserted separator.
Each source string is limited to 255 printable ASCII bytes and the combined
value to 4,096 bytes. The renderer splits at 255 bytes. `normalizedTXT`
reports each record whose original string boundaries would change. Check
those records before publishing if consumers rely on specific boundaries.
A logical record accepts up to 128 fields. Only `$TTL` and a matching
`$ORIGIN` are allowed as directives. `$INCLUDE` and `$GENERATE` are
rejected. The importer only reads the requested zone file.

The SOA serial is informational. Celestia manages new revisions. Preserve the
active listener, other zones and plugins when merging the zone on the primary.
Use [the publishing workflow](POSTGRES.md) for a database-backed primary. The
preview alone never replaces state or starts a service.

## Manage zones and records in standalone mode

`show active` returns `revision` and `specification`. Pass a revision number
to inspect history. Save `.specification` with `jq` for editing and reapply
the complete JSON document with `--coredns-expect <current revision>`.
`export` returns portable Corefile text and a map of RFC 1035 master files
for a sibling `zones/` directory. Keep the JSON specification for re-import.

For a PostgreSQL-bound runtime, run `--coredns-sync show` to check the catalog revision and `--coredns-sync refresh` to activate it. Edit on the primary with `--coredns-edit` or publish a complete plan with `--coredns-publish FILE --coredns-expect N`. Keep the registered listener unchanged and use the expected PostgreSQL revision for `N`. To roll back, review the previous zones and publish them as a new revision. Direct `apply`, `change` and `rollback` commands are disabled on this profile.

For a partial standalone edit supply an RFC 6902 array of `test`, `add`, `remove` and
`replace` operations below `/zones/`. The following change builds on revision 1
of the example. It adds a zone, updates an address, appends an alias, then
removes both the alias and the new zone in a second transaction.

```bash
changes=$(mktemp)
cat > "$changes" <<'JSON'
[
  {"op":"test","path":"/zones/0/name","value":"example.test"},
  {"op":"add","path":"/zones/-","value":{"name":"second.test","records":[]}},
  {"op":"replace","path":"/zones/0/records/3/value","value":"192.0.2.26"},
  {"op":"add","path":"/zones/0/records/-","value":{"name":"mail","type":"CNAME","value":"mlsrv1.example.test"}}
]
JSON
dns_action --coredns-change "$changes" --coredns-expect 1
cat > "$changes" <<'JSON'
[
  {"op":"test","path":"/zones/0/records/8/name","value":"mail"},
  {"op":"remove","path":"/zones/0/records/8"},
  {"op":"remove","path":"/zones/1"}
]
JSON
dns_action --coredns-change "$changes" --coredns-expect 2
dns_action --coredns-rollback 1 --coredns-expect 3
sleep 3
dns_action --coredns-service probe
dns_action --coredns-service down
```

All writes validate the entire result under an exclusive revision check.
A stale revision fails. Read again before retrying. Restoring a snapshot also
advances the SOA serial. Removing the last zone keeps the listener running
and returning `REFUSED` until a zone is added. `down` retains all revisions.
Plan archival before reaching the 1,024-revision limit. Back up the entire
managed directory, including `Corefile`, at its original absolute path.

## Publishing and record rules

* The [example](Examples/mail.json) uses documentation addresses. Replace them
  and check the real SPF, DKIM and DMARC policy, MX targets, NS delegation,
  glue and provider-managed reverse DNS before publishing. The private panel
  needs a separate answer on the operator's VPN.
* Default exposure accepts `127.0.0.1` or `::1` and ports 1024–65535.
  For an authoritative interface set `"exposure":"authoritative"`, an explicit
  IPv4 or IPv6 `bindAddress` and `"listenPort":53`. Choose a new runtime
  directory for changes to address or port. Check host port permissions and
  firewall rules for UDP and TCP. No recursive resolver is configured.
* Use up to 32 zones, 4,096 records in total, 512 patch operations and 1 MiB
  per document. Owner names are relative. `@` means apex and a leading `*`
  label permits wildcards. DNS targets are fully qualified, with an optional
  trailing dot. Use ASCII or Punycode. Keep TTLs equal within a record set.
* Each zone gets an SOA and a primary NS. Override `primaryNameServer`,
  `responsibleMailbox` (DNS form), `ttl`, `refresh`, `retry`, `expire` and
  `minimum` as needed. Supply additional apex NS records with the zone TTL.
* Supported types are A, AAAA, CNAME, MX, NS, TXT, CAA, SRV, PTR, DNAME,
  TLSA, SSHFP and DS. Use presentation-format fields for MX, SRV, TLSA,
  SSHFP and DS. Supply unquoted TXT and CAA values. TXT accepts up to 4,096
  printable ASCII bytes and splits long DKIM strings into chunks. CAA accepts
  `issue`, `issuewild` and `iodef`. DS and TLSA data do not enable zone signing.
  Delegation, public secondary transfers, signing and domain ownership remain
  separate operator tasks.

The standalone renderer uses the [CoreDNS file plugin](https://coredns.io/plugins/file/)
and the zone layout from [CoreDNS-QuickStart](https://github.com/Epic-Nova/CoreDNS-QuickStart).
The revision writer and reload plugin replace the separate watcher.
