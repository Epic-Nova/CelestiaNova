# AstraScaleCore

AstraScaleCore can validate vertical scaling policy and preview a recommendation for a running Docker workload on Linux. The preview measures CPU in millicores and memory in bytes, then evaluates the Shard profile's limits, thresholds and sample window. Existing resource limits are read before and after sampling. The preview fails when the container restarts or those limits change during collection.

1. Fetch the workload's own Auth API profile over its authenticated server-login connection. Publish the response as a regular local file owned by the daemon account or root, with write access limited to its owner. Supply its absolute path as `ASTRASCALE_PROFILE_FILE`. An authenticated publisher can replace the file atomically when the profile changes. Keep the workload bearer in the workload's custody and hand off only the profile JSON.
2. Set `ASTRASCALE_SHARD_ID` to the installed workload's Shard ID. Its Docker container must bear the same ID as the `com.epicnova.celestia.shard` label. Set explicit Docker `--cpus` and `--memory` limits and retain the full container ID.

```sh
CelestiaNova --load-extension astrascalecore --run-once --astrascale-validate-profile "$ASTRASCALE_SHARD_ID"
CelestiaNova --load-extension astrascalecore --run-once --astrascale-preview "$container_id"
```

The Auth profile's `scaling` object must explicitly enable vertical policy and provide `cpu_millicores` and `memory_bytes` ranges with `minimum`, `maximum` and `step`. Optional fields are `scale_up_percent`, `scale_down_percent`, `consecutive_samples`, `max_sample_age_seconds` and `cooldown_seconds`. An empty or horizontal-only scaling object disables vertical advice. The preview emits a JSON line with the outcome, current limits and recommended limits. It uses the local Docker Unix socket and counts total memory usage, including cache.

Load AstraScaleCore on a Linux daemon to check the installed profile at extension startup and expose its redacted health through the daemon's extension status. In Canvas, select AstraScaleCore from the extension list and open its menu. **Refresh local profile** checks the configured file and exact Shard binding. The menu reports the installed profile check and, if available, the last preview from the same Celestia process. These timestamps describe local observations.

The typed evaluator accepts the time of the last applied limit change. It enforces cooldown and accepts only samples collected under the current limits. The CLI runs in preview mode and records local observations in memory. Production automation requires a workload-owned profile publisher, workload ownership verification in the service orchestrator, a resource update and rollback contract, and durable change history.

Run the evaluator and decoder tests with `cmake -S Tests -B /tmp/astrascale-tests`, `cmake --build /tmp/astrascale-tests` and `ctest --test-dir /tmp/astrascale-tests --output-on-failure`. `bash Tests/smoke-linux.sh /path/to/packaged/CelestiaNova` runs the read-only command against an isolated local test container using the cached MariaDB test image.
