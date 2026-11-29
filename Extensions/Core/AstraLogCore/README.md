# AstraLogCore

AstraLogCore subscribes to NovaLog severity while it is loaded and accepts
explicit local records from installed extensions through `IngestLogEntry`.
It retains an allowlisted severity and records its own UTC timestamp and fixed
source category. NovaLog delivers only severity to its subscriber. Explicit
records lose their message bodies and caller-supplied identifiers and
timestamps. Submitted remote records and invalid severities increase the
rejected counter. The buffer retains up to 4,096 records and evicts the
oldest record once it fills.

The normal Celestia status surface reports buffer, eviction and rejection
counts, whether the NovaLog subscription is attached and the outcome of the
last local flush. The AstraLogCore menu shows the most recent 10 entries by
time, severity and source category. The collector and its records are local
to the process. Central publishing requires an authenticated workload
publisher and an authorized receiver. Remote viewing requires a separate
operator authorization contract.

To enable local snapshots on Linux, set `CELESTIA_ASTRALOG_DIRECTORY` to an
existing absolute directory on local storage, owned by the service user
with mode 0700. Choose a separate directory per running instance. AstraLogCore
flushes on normal shutdown and can flush on CLI request:

```sh
./bin/CelestiaNova --load-extension astralogcore --run-once --astralog-flush
```

The flush atomically replaces `astralog.jsonl` with a mode-0600 snapshot of
the records retained in that process. A running daemon flushes its own buffer
on normal shutdown. An unsafe directory or destination results in a degraded
sink status. Windows supports the in-memory collector and status.

Run the local smoke test against a Linux Shipping package built from this
source with
`bash Tests/smoke.sh <linux-shipping-package>`.
