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
configuration change. Gateway enforcement and shared Redis counters require
their own runtime integrations.
