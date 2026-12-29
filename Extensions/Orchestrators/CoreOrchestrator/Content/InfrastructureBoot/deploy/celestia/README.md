# Native Celestia daemon

Set `CELESTIA_RELEASE_DIRECTORY` to an unpacked Celestia Nova Linux runtime package. Use a release verified by the existing Celestia signed-release process, or a package produced from your reviewed source checkout with `Utilities/linux/build_and_package_linux.sh`. The package must contain `bin/CelestiaNova`, `Binaries` and `Extensions`. Ubuntu 24.04 is the default for the package built with WSL Ubuntu 24.04. Select `CELESTIA_RUNTIME_IMAGE` to match other release ABIs. Keep the package directory free of deployment credentials.

The `native` Compose profile runs `celestia-primary` as an unprivileged Celestia daemon. Port 9080 stays on container loopback. The internal bridge verifies the native peer and a recent status snapshot. It forwards the narrow `/status` result and the service catalog to the gateway. The gateway publishes `/status` and `GET /` through exact routes. `CELESTIA_PRIMARY_AUTH_DISCOVERY_ENABLED=1` loads the Auth endpoint declarations for a deployed Auth API that includes Discovery. The configured bootstrap role does not attest a distributed election or authorize workloads.

If an unpacked trusted release is unavailable, leave `native` disabled. `/status` then fails at the gateway because there is no live upstream. Other configured services can still be verified independently.

In Dev, `CELESTIA_CDN_CATALOG_DIRECTORY` can point to `Extensions/Services/NovaServices/NovaCDNService` inside the deployed CDN Shipping bundle. Primary reads that directory through a read-only mount and publishes the CDN service and its declared instance after the native CDN readiness probe succeeds. The service lists its deployed `/api/cdn/v1` operations.

On the private bridge, `GET /routing/eligibility` returns the service, instance ID and branch origin for each routed instance with a successful observation in the last 15 seconds. The response identifies its environment and deployment. A failed probe withdraws its instance. Gateway checks these observations against its own read-only inventory and uses them for shared service hostnames. Keep the bridge on the control network and use the same inventory and scope on Primary and Gateway. Cross-host access requires a private, verified HTTPS origin reachable by Gateway. Primary also needs the trust roots for its HTTPS replica probes.

See [Server Registry, rollout feedback and operational handoff](SERVER-REGISTRY.md) for the optional, term-fenced primary and read replicas.
