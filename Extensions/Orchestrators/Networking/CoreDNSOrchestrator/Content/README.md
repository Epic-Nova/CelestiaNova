# CoreDNSOrchestrator

The orchestrator renders, validates, activates and restores authoritative configurations for a dedicated CoreDNS daemon. The JSON input accepts up to 32 zones and 512 records across all zones. The daemon binds an explicit loopback address and an unprivileged port. The renderer supports A, AAAA, CNAME, MX, NS, TXT and CAA records. Each zone starts with SOA and NS records.

```json
{
  "schema_version": 1,
  "bindAddress": "127.0.0.1",
  "listenPort": 10553,
  "zones": [{
    "name": "nova.test",
    "records": [{ "name": "api", "type": "A", "value": "192.0.2.10", "ttl": 300 }]
  }]
}
```

Use relative record names or `@` for the zone apex. MX accepts a numeric preference and a DNS target separated by one space. CAA accepts a numeric flag, a supported tag and a value. The renderer quotes TXT and CAA values. Set `primaryNameServer` and `responsibleMailbox` when the defaults `ns.<zone>` and `hostmaster.<zone>` differ from the intended zone configuration.

```bash
CelestiaNova --load-extension corednsorchestrator --run-once --coredns-plan zone.json
CelestiaNova --load-extension corednsorchestrator --run-once --coredns-validate zone.json
install -d -m 0700 /var/lib/celestia-dns
export CELESTIA_COREDNS_RUNTIME_ROOT=/var/lib/celestia-dns
CelestiaNova --load-extension corednsorchestrator --run-once --coredns-apply zone.json --coredns-expect 0
coredns -conf "$CELESTIA_COREDNS_RUNTIME_ROOT/Corefile"
```

Apply and rollback use a private POSIX directory owned by the caller. The expected revision protects concurrent callers from overwriting newer changes. After the first apply, provide the returned revision as the next expectation. To restore revision 1 while revision 2 is active, run `--coredns-rollback 1 --coredns-expect 2`. Restoring creates a new configuration revision and increments the SOA serial. The daemon reloads the atomically replaced Corefile. Starting the dedicated process and observing DNS responses are explicit operational steps. [CoreDNS reload](https://coredns.io/plugins/reload/)

The test suite uses temporary loopback-only zones. Pass `COREDNS_BINARY` to its CMake configuration to run the reload test against an installed CoreDNS binary and `dig`.
