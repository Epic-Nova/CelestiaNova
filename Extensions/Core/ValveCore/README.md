# ValveCore

`IValvePolicyProvider` meters one request per call. Pass the name of a policy
and a non-secret identity key derived by the caller. Policy configuration
comes from the extension descriptor. Request context has no policy effect.

`ValveCore.json` defines the operator-owned `optional.rateLimitPolicies`
array. Every policy requires a unique name, `algorithm` (`token-bucket` or
`leaky-bucket`), `capacity`, `requestsPerInterval`, `intervalMillis` and
`maxKeys`. A token bucket refills requests continuously. A leaky bucket drains
an admission meter continuously and makes an immediate admission decision.
Capacity determines the initial burst in either mode. The shipped policies
allow a burst of 60 API requests or five authentication attempts per identity.

`RemainingRequests` counts complete requests available immediately after
admission. `ResetTimeSeconds` gives the relative wait rounded up to whole
seconds for a rate or key-capacity denial. A zero wait on a denial leaves the
retry timing unspecified. Unknown policies and invalid policy configurations
deny requests. The extension reports policy count, bounded key count and
admission totals through the Celestia status interface.

The counters live in one Celestia process. When the key table fills, ValveCore
only evicts an idle bucket after its full recovery interval and rejects other
new keys with a retry delay. Policy changes take effect on restart, which also
clears counters. Restore the previous policy and restart to roll back a
configuration change. Both Rust gateway services depend on this provider. The optional [shared Rust meter](../../../Source/Rust/ValveCluster/README.md) adds an atomic Redis budget across public listeners after local admission. Private workers and ordinary liveness probes stay local.

## Rust clients and enforcement

The Celestia registry loads ValveCore before the listener. Both services use
the [v2 SDK](../../../Source/Rust/celestia-sdk/src/valve.rs). The provider
checks caller identity as well as the dependency declared in the manifest.
`valve.policies.v1` returns policy names at startup. `valve.buckets.v1` returns the active capacity, refill count and interval in milliseconds for each named policy. `valve.check.v1` consumes
one request for the policy and key separated by one newline. A zero result
means admitted. A positive integer is the retry delay in seconds. A failed
call closes admission for the request. The provider never receives Bearer
tokens, paths, query strings or forwarded HTTP fields.

| Class | Initial burst | Per minute | Key |
| --- | ---: | ---: | --- |
| Login, registration, recovery, OTP, deployment tokens | 5 | 5 | Source |
| Reads and preflight | 300 | 1200 | Source |
| Writes | 30 | 120 | Source |
| POST /gateway/v1/query | 120 | 1200 | Source |
| POST /gateway/v1/command and /gateway/v1/mesh/control | 60 | 600 | Source |
| Export, backup, native login and validation | 12 | 60 | Source |
| GET gateway status | 30 | 120 | Source |
| Additional busy write, command and expensive request budget | 6 | 30 | Source or pool |
| Private pool worker safety limit | 500 | 24000 | Endpoint class |

These are initial tuning values. Edit [the descriptor](ValveCore.json)
and restart one node at a time. At 85 percent worker occupancy or sampled
resource pressure the direct gateway also charges the busy budget. The ingress
uses 85 percent of its current admission window. Attempts still spend the
normal budget while busy. A client cannot gain more requests by changing
pressure bands. Public identities use IPv4 or an IPv6 /64. Shared NATs share
one budget. The status route has a separate policy so failed logins do not
block health probes. See [production wiring](../../../Docs/REGIONALES-ROUTING.md).
