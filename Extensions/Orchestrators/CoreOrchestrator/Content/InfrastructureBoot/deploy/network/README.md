# Bootstrap network and VPN

The gateway listens on Windows or Linux host loopback at port 18080 by default. It forwards GET and HEAD on `/api/v1` to Auth API and `/status` to the redacted native Celestia status bridge. Celestia checks readiness on the Auth API container's internal `/up` endpoint. The file configuration contains the full route and upstream allowlist. Enable the `native` profile to supply the `/status` upstream.

## Gateway API

`GET /` on `api.epicnova.net` resolves the public catalog published by the configured Celestia Primary. The local listener accepts loopback hosts for development. The catalog describes loaded services and their advertised methods, paths, input and return schemas. Auth Discovery is available at `/api/v1/discovery/endpoints` with a paged list and an operation detail path. Alternate environment or deployment selectors require an authorized route.

`GET /infrastructure/v1/catalog` on the same base publishes the hostable offerings from the installed `NovaGatewayService` descriptor. Its versioned response contains the ordered `rings` and the `offerings` with stable IDs and launch prerequisites. Ring zero is the center of the planning view. The network and access policies are configured independently. `local` offerings use the locally allowlisted executor and its provisioning prerequisites. `planning` offerings can be shown for architecture planning. The catalog stays available while services are offline.

`GET /api/v1/network-admin/applications` is an owner-scoped Auth API surface. Auth requires an active Account bearer and the current network-administrator role before it returns an Application or its Shard binding.

The [optional mesh control route](../celestia/MESH-CONTROL.md) accepts only `POST /gateway/v1/mesh/control` on the configured default host. The extra [device approval route](dev-approval.yml) is mounted only by the local development plan for the loopback portal.

Traefik forwards the schema and status at `/gateway/v1/schema` and `/gateway/v1/status`, plus the POST surfaces `/gateway/v1/query` and `/gateway/v1/command`. The native NovaGatewayService validates each versioned call, resolves its operation in the Mapping Registry, and authorizes execution against the token and current Shard policy. The role uses the existing `gateway-state` directory for revisioned state. The Auth API verifier and native KeyForge KVS are accessible on the private networks. NovaAPIService owns the primary daemon's status surface.

The first operations are `workload.config.get` and `workload.config.set`. Both take `version`, `schema_version`, `operation`, `shard_id` and `input`. A command includes `expected_revision` and a configuration of CPU millicores and memory bytes. The schema endpoint describes the accepted request and response bodies.

NovaGatewayService accepts up to 100 requests on an HTTP/1.1 connection with a default idle timeout of two seconds. The Gateway block in InfrastructureBoot exposes the idle timeout, maximum workers and pending connections. These settings apply to the local gateway runtime. [Gateway benchmarks](../../benchmarks/GATEWAY-BENCHMARK.md)

## Instance links

Primary publishes each registered instance's `public_origin` in the public catalog. The host follows `<service>.<environment>.<host_id>.<deployment>.epicnova.net`. The Dev Auth API origin is `https://auth-api.sakuras-playtime.local-container-host.satorus-laboratory.epicnova.net`. InfrastructureBoot mounts `deploy/celestia/local-instances.json` read-only in Primary and Gateway. Gateway matches the exact host for its configured sandbox and deployment, then routes to the private origin in that inventory. Reload the services after changing the inventory.

Direct access requires an active Auth API Account access token with `com.epicnova.permissions.deployments.gateway_bypass` and grants for the exact sandbox and deployment. Dev/Testing uses `com.epicnova.permissions.environments.development` and `com.epicnova.permissions.deployments.testing`. The verifier checks both the signed claims and current Auth grants on each request. Instance requests still use the application's published operations and authorization rules.

The local Traefik listener binds to HTTP on loopback. Map the registered Dev instance hostname to `127.0.0.1` and use `http://<registered-host>:18080`. The Dev overlay allows the configured loopback port in the Host header and keeps the same instance authorization. The canonical HTTPS URLs use private ingress with DNS and TLS for the corresponding sandbox.

## Shared service names and TLS ingress

The production rollout command stages the Gateway, provisions its certificate and publishes verified ingress names. [Public Gateway rollout](GATEWAY_ROLLOUT.md)

Each `shared_routes` entry in the deployment inventory binds an exact hostname to one service, environment and deployment. Gateway joins that scope to the currently eligible instances published by Primary at `/routing/eligibility` on the catalog origin. Supply Primary and Gateway with the same registered instance definitions. Each route's `public_origin` retains its exact branch hostname. A request on that hostname continues to require the deployment bypass and scope grants. Each private upstream uses its own verified HTTPS origin.

The Rust scheduler weights eligible instances by capacity, measured latency, outstanding work and failures. A background worker fetches eligibility every 250 ms by default. Set `GATEWAY_ROUTING_REQUIRE_REVISION=1` for registry-backed deployments. [Server Registry and rollout events](../celestia/SERVER-REGISTRY.md) · [Rust ingress, TLS, token verification and pools](../../../../../../Services/Infrastructure/NovaLoadBalancerService/README.md) · [Pool example](gateway-pool.example.json) · [Separate edge deployment](../gateway-pool.compose.yaml). An unavailable Primary response or an empty pool yields HTTP 503. Each request gets one instance selection, including when an upstream loses its response after receiving a write. `/gateway/v1/status` reports aggregate shared-routing counters for selections, empty pools and upstream failures.

The offline examples show the same two Dev Testing Auth instances and their distinct private HTTPS origins. `local-auth-1` is the current local instance. `lrjga8` is the instance ID from the Dev Testing concept. `auth.api.epicnova.net` and `gateway-ingress.api.epicnova.net` are proposed aliases. Use the examples for offline rendering. Publication requires the approved authoritative zone, instance registrations, ingress addresses and certificate SANs. At a zone apex use address records. Each published A or AAAA address must reach a TLS listener for that address family. The example Compose overlays each bind one selected address. [Inventory example](gateway-inventory.example.json) [DNS plan](gateway-dns.example.json) [Traefik route example](host-proxy.routes.example.yml)

The existing local bundle uses the loopback Traefik entry point for its co-located APIs. For TLS deployment select the dedicated native Gateway listener or the host proxy overlay. Both publish TCP 443 on `CELESTIA_GATEWAY_INGRESS_ADDRESS`. Each command targets the selected role on an operator workspace.

Set `CELESTIA_INFRASTRUCTURE_ASSETS` and the shell variable `assets` to the InfrastructureBoot assets directory. Put the following deployment parameters in the operator's Compose environment. Provide credential and private key file paths. The container UID and GID must be able to read the credential and write the state directory.

- `CELESTIA_GATEWAY_RELEASE_DIRECTORY` for the verified native Linux Shipping bundle
- `CELESTIA_GATEWAY_STATE_DIRECTORY` for the private Gateway state directory
- `CELESTIA_GATEWAY_VERIFIER_TOKEN_FILE` for the Auth verifier credential
- `CELESTIA_INSTANCE_INVENTORY_FILE` for the shared hostnames and exact registrations
- `GATEWAY_CATALOG_ENVIRONMENT` and `GATEWAY_CATALOG_DEPLOYMENT` for the selected scope
- `GATEWAY_AUTHORITY_URL` for the verified HTTPS Auth authority origin
- `GATEWAY_PRIMARY_CATALOG_URL` for the verified HTTPS Primary catalog URL ending in `/catalog`
- `CELESTIA_GATEWAY_INGRESS_ADDRESS` for the allocated ingress address on the host

Permit the Gateway host to reach Auth, Primary and private replica origins on the service network. Production requires verified private HTTPS exposure for Primary's `/catalog` and `/routing/eligibility` endpoints on the same origin. The current local Primary bridge serves HTTP inside its Compose network. For private trust chains include `deploy/gateway-private-ca.compose.yaml` as an additional Compose file and set `CELESTIA_GATEWAY_CA_BUNDLE` to the approved PEM trust bundle. Include roots for every upstream and for the direct Gateway probe when it uses the private CA.

### Dedicated Gateway host

Provide `CELESTIA_GATEWAY_TLS_CERT_FILE` and `CELESTIA_GATEWAY_TLS_KEY_FILE` with the provisioned PEM chain and key, readable by the Gateway container user. Set `CELESTIA_GATEWAY_TLS_HEALTH_HOST` to the Gateway's default DNS hostname, distinct from the shared service and instance names. The dedicated listener recognizes this hostname and the names in the routing inventory. The probe connects to the local TLS port and verifies the default hostname.

```bash
docker compose --env-file "$settings" --project-directory "$workspace" -p "$project" \
  -f "$assets/compose.yaml" -f "$assets/deploy/gateway-runtime.compose.yaml" \
  -f "$assets/deploy/gateway-production.compose.yaml" -f "$assets/deploy/gateway-direct.compose.yaml" \
  up -d --build --wait gateway-runtime
```

### Shared host ingress

Set `CELESTIA_HOST_PROXY_ROUTES_FILE` to the reviewed Traefik file with exact shared and branch Host rules. Set `CELESTIA_HOST_PROXY_CERT_DIRECTORY` to the directory containing the provisioned PEMs referenced in that file. The file provider sends the original Host to native Gateway over the same Compose network. Each co-hosted API can have its own exact Host rule and service. The Gateway route uses a single backend. Gateway owns replica selection and write semantics.

```bash
docker compose --env-file "$settings" --project-directory "$workspace" -p "$project" \
  -f "$assets/compose.yaml" -f "$assets/deploy/gateway-runtime.compose.yaml" \
  -f "$assets/deploy/gateway-production.compose.yaml" -f "$assets/deploy/gateway-host-proxy.compose.yaml" \
  up -d --build --wait gateway-host-proxy
```

Replace the final `up` line with `config --quiet` to render the chosen Compose configuration. Render the DNS plan with the CoreDNS role before applying it to the DNS operator's workspace.

```bash
CelestiaNova --load-extension corednsorchestrator --run-once --coredns-plan "$assets/deploy/network/gateway-dns.example.json"
python "$assets/deploy/network/test_gateway_ingress.py"
```

The offline test checks Compose role and port selection, Dev loopback ingress, and alignment between DNS, inventory and Traefik names. Pass the built `CoreDNSPlanTestHost` path to also verify rendered zone records.

## WireGuard

The optional `wireguard` profile builds from the WireGuardOrchestrator's `Content/InfrastructureBoot` assets. Set `WIREGUARD_CONFIGURATION_DIRECTORY` to a private Linux directory containing a regular `wg0.conf` with mode `0600`. The directory and file owner must map to container UID 0. The container mounts the directory read-only and uses `NET_ADMIN` in its own network namespace to bring up the configured interface. The profile expects the host kernel already to support WireGuard and ignores lifecycle hooks. Packet forwarding is disabled. [WireGuardOrchestrator setup](../../../../../Networking/WireGuardOrchestrator/README.md)

WireGuard readiness is a successful handshake with a configured peer in the past three minutes. An installed WireGuard binary or an initialized interface alone does not report readiness. The VPN remains independent of the gateway, Celestia and Auth API startup.
