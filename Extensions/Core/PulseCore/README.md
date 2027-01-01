# PulseCore telemetry

Local extensions can obtain `pulsecore` from the Celestia extension registry
and cast it to `PulseCore::IPulseTelemetryProvider`. The interface accepts
typed observations and returns a stream catalog and the newest matching
samples in chronological order. The caller supplies a lowercase source ID,
metric ID, UTC observation time, unit and finite nonnegative value. A stream
uses one canonical unit. Ingestion converts percentages to ratios, IEC
memory units to bytes and milliseconds to seconds.

PulseCore measures CPU utilization, memory, filesystem capacity and traffic
counters every five seconds on Windows and Linux. These observations use
the reserved `pulsecore.host` source. CPU utilization starts after two
counter readings. Network values sum non-loopback interface counters, and
filesystem values describe the filesystem that holds the runtime directory.
Host samples describe the operating system view available to the process.

PulseCore retains the latest 120 observations per stream across at most 128
streams and filters observations older than 24 hours. It records an atomic
snapshot every 30 seconds and on orderly shutdown. The snapshot and writer
lock live in `telemetry/pulsecore` under `CELESTIA_RUNTIME_ROOT`, or under
`Runtime` in the working directory when that setting is absent. A malformed
snapshot is preserved and reported as degraded while in-memory collection
continues. SignalCore reports transitions between available and degraded
collection.

This interface is in-process. A service that exposes samples to a remote
caller owns authentication and authorization for that access.

## Traefik entry points

The [optional Ingress collector](Content/Traefik/README.md) runs beside a
Traefik 3 proxy and records typed HTTP windows with PulseCore's TelemetryStore.
It uses its own single-writer directory. The Primary reads private snapshots
through a read-only mount. No network request is performed during operator
inventory retrieval. HTTP durations come from completed histogram observations.
Missing metrics never imply zero latency or a successful active probe.
