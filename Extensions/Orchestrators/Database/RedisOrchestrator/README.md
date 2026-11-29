# Redis Orchestrator

Redis Orchestrator starts a pinned Redis image through the local Docker Compose
installation on a Linux host. Its private Compose network exposes no host port.
Each deployment has a named data volume and AOF persistence. Trusted consumers
on the deployment network authenticate with the application credential.

Set `CELESTIA_RUNTIME_ROOT` to an existing absolute directory owned by the
Celestia process user. Supply the application credential as a KeyForge
reference in `REDIS_PASSWORD`. KeyForge must resolve it through the node's
protected credentials. The orchestrator mounts the resulting credential file
read-only. The generated Compose file and the container environment carry the
file path only.

From the root of the Linux Shipping package, run:

```sh
./bin/CelestiaNova --load-extension redisorchestrator --run-once --redis-validate local-cache
./bin/CelestiaNova --load-extension redisorchestrator --run-once --redis-apply local-cache
./bin/CelestiaNova --load-extension redisorchestrator --run-once --redis-probe local-cache
./bin/CelestiaNova --load-extension redisorchestrator --run-once --redis-stop local-cache
```

`REDIS_APPEND_FSYNC` accepts `everysec` (the default) or `always`.
`REDIS_MAX_MEMORY_BYTES` accepts a decimal byte count from 0 to 68719476736.
Zero leaves Redis memory unlimited. With a positive limit, Redis rejects new
writes at the limit instead of evicting existing keys.

Validation operates without Docker or a credential lookup. Apply waits for
Redis to reject an unauthenticated request, answer an authenticated PING and
report AOF enabled with a successful last write status. Probe measures those
conditions on an existing deployment. Stop retains the data and saved settings,
and reapplying the same plan reuses them. The deployment identifier binds the
saved settings and reference. Use a separate identifier for a different plan.
Credential rotation, data migration and backup schedules require a separate
operation.

The shared InfraBoot startup script also supports the existing Compose
deployment that supplies the password from a protected runtime environment.

`bash Tests/smoke.sh <linux-shipping-package> <ftxui-include-path>` builds and
checks the module in a temporary copy of the package. It provisions a separate
Docker project, verifies data persistence across container recreation, and
removes the test containers and test volume on exit.
