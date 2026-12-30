# Public Gateway rollout

Use an operator workspace on the ingress host with Linux, Python 3.10 or later, Docker Compose, curl, dig and Certbot with its Cloudflare DNS plugin. Use separately verified Linux Shipping releases and the existing Gateway verifier credential. A prepared Auth authority and HTTPS replica origins must be reachable from the selected Gateway and Primary. Configure one rollout manifest per listener and deployment.

## Private Primary

Primary serves the scoped catalog and replica health over private HTTPS when the TLS overlay is selected. Install the updated Primary release through the normal release path. Supply the same trusted inventory and scope as Gateway. The TLS port binds to the selected operator-managed private host address.

Set `CELESTIA_INFRASTRUCTURE_ASSETS`, `CELESTIA_RELEASE_DIRECTORY`, `CELESTIA_INSTANCE_INVENTORY_FILE`, `CELESTIA_CATALOG_ENVIRONMENT` and `CELESTIA_CATALOG_DEPLOYMENT` in the Primary settings. Supply `CELESTIA_PRIMARY_PRIVATE_ADDRESS`, and optionally `CELESTIA_PRIMARY_PRIVATE_PORT` to change the default 19443. Mount the provisioned internal certificate and key with `CELESTIA_PRIMARY_TLS_CERT_FILE` and `CELESTIA_PRIMARY_TLS_KEY_FILE`, readable by the Primary container user. Set `CELESTIA_PRIMARY_TLS_HEALTH_HOST` to the private DNS name on that certificate. Set `CELESTIA_PRIMARY_CA_BUNDLE` to the PEM trust bundle for the local TLS health probe and outbound HTTPS replica probes.

```bash
docker compose --env-file "$primary_settings" --project-directory "$primary_workspace" -p "$primary_project" \
  -f "$assets/compose.yaml" -f "$assets/deploy/network.compose.yaml" \
  -f "$assets/deploy/primary-private-tls.compose.yaml" \
  up -d --build --wait celestia-primary
```

Point `primary_catalog_url` at `https://<private-primary-name>:19443/catalog`. Keep that address reachable through the control network and firewall. The Gateway setup reads `/routing/eligibility` on the same private origin.

## Gateway and authoritative DNS

Supply an active Cloudflare zone ID for the public names. Materialize a zone-scoped token from KeyForge in a private `0600` file containing one line of the form `dns_cloudflare_api_token = <token>`. The token needs the zone read and DNS edit permissions. Certbot uses it for short-lived DNS-01 TXT challenges. The rollout uses it to publish the address and aliases after HTTPS verification. [Certbot Cloudflare plugin](https://certbot-dns-cloudflare.readthedocs.io/en/stable/) [Cloudflare DNS batch API](https://developers.cloudflare.com/api/resources/dns/subresources/records/methods/batch/)

Save a JSON manifest in the operator workspace. The example IP, zone ID and names are placeholders or documented branch names. Choose the actual approved names, files, inventory, and ingress IP for the selected scope. Relative paths resolve alongside the manifest. Use `bind_ip` if the host binds a private address behind NAT. The corresponding public address must already forward TCP 443. Omit `ca_bundle` when the operating system trusts all private HTTPS endpoints. Set `mode` to `host-proxy` for co-located APIs.

```json
{
  "schema_version": 1,
  "mode": "direct",
  "gateway_overlays": [],
  "environment": "production",
  "deployment": "release",
  "workspace": ".",
  "compose_project": "nova-edge-production",
  "compose_env": "gateway.env",
  "inventory": "instances.json",
  "primary_catalog_url": "https://primary.internal.example.test:19443/catalog",
  "ca_bundle": "control-network-ca.pem",
  "zone": "epicnova.net",
  "zone_id": "00000000000000000000000000000000",
  "ingress_hostname": "gateway-ingress.api.epicnova.net",
  "public_ip": "198.51.100.42",
  "bind_ip": "10.0.0.42",
  "public_hosts": [
    "auth.api.epicnova.net",
    "auth-api.yukichans-empire.zdbnjw.hikarukuns-path.epicnova.net"
  ],
  "acme_email": "operator@example.test",
  "cloudflare_credentials": "/etc/celestianova/cloudflare.ini",
  "certificate_directory": "certificates"
}
```

The Gateway settings supply the verified `CELESTIA_GATEWAY_RELEASE_DIRECTORY`, `CELESTIA_GATEWAY_STATE_DIRECTORY`, `CELESTIA_GATEWAY_VERIFIER_TOKEN_FILE` and `GATEWAY_AUTHORITY_URL`. With `host-proxy`, set `CELESTIA_HOST_PROXY_ROUTES_FILE` to the reviewed exact host routes, referencing `/run/tls/gateway-chain.pem` and `/run/tls/gateway-key.pem` for the Gateway names. The operator owns the certificate directory and must be able to install the two PEMs with the Gateway runtime group. Other co-hosted API routes can use their own certificate files there.

### Preserve the listener's protections on renewal

Use the same manifest for the first deployment and every renewal. `gateway_overlays` lists the controls that Compose must include in both the configuration check and `up`. An empty list selects the base deployment. For example, a direct public listener using shared limits and private mesh control needs `"gateway_overlays": ["valve", "mesh-control"]`. Supply the associated settings via `compose_env`. The list is an explicit opt-in for this rollout command. The infrastructure planner has its own settings-based overlay selection.

| Name | Required operator settings | Effect |
|---|---|---|
| [valve](../gateway-direct-valve.compose.yaml) | `CELESTIA_VALVE_DIRECTORY` containing `cluster.json` and its KeyForge material | The direct listener meters the actual client. For a separate Rust pool, use the [pool overlay](../gateway-pool-valve.compose.yaml) on that public listener. |
| [mesh-control](../gateway-mesh-control.compose.yaml) | `CELESTIA_CONTROL_ENDPOINT=https://primary.internal.example.test/gateway/v1/mesh/control` and `CELESTIA_CONTROL_IDENTITY` containing `ca.pem`, `client.pem` and `client-key.pem` | Adds the [private mTLS control client](../celestia/MESH-CONTROL.md). In host-proxy mode ensure the reviewed route permits this command for the approved gateway hostname. |
| [mesh](../gateway-mesh.compose.yaml) | `primary_catalog_url` from the manifest, optional `GATEWAY_ROUTING_READERS` | Requires a routing revision from the private registry. |
| [policy](../gateway-policy.compose.yaml) | `NOVA_GATEWAY_CLUSTER` and `CELESTIA_GATEWAY_POLICY_DIRECTORY` containing `policy.json` | Preserves the gateway admission policy. |

Keep Valve and mesh identity directories private (`0700`) and files readable only by the service user (`0600`). Rollout checks the effective read-only mounts and the named files before requesting a certificate. An existing private CA bundle still requires `ca_bundle`. Shared workload and private pool workers require their own private deployment.

Before issuance and immediately before Compose recreates the gateway, rollout inspects the existing project's running and stopped gateway containers. Missing protection settings stop renewal. Add the previously enabled controls to the manifest and rerun. After startup, rollout checks the installed settings before DNS publication. These checks cover the controls listed above, custom CA mounts, configured VPN portals and routing readers. They do not compare secret contents or replace monitoring of Redis and the control endpoint. When no previous container exists, the selected manifest and settings determine which controls are required.

### Deploy or renew

```bash
python3 "$assets/scripts/gateway_rollout.py" plan rollout.json
python3 "$assets/scripts/gateway_rollout.py" apply rollout.json
```

`plan` lists the exact DNS and certificate names offline. `apply` checks the scoped Primary snapshot and existing Cloudflare records, gets or renews the SAN certificate, then starts the selected Compose roles. It verifies TLS and HTTP responses on the ingress bound address before creating DNS-only public records. The ingress gets an A or AAAA record and selected registered names get CNAMEs. Unauthenticated exact branch requests must return HTTP 401. DNS readback checks the configured zone and its authoritative servers.

The rollout uses the local Docker socket. Containers already labeled with the selected Compose project must belong to the selected operator workspace. For host-proxy mode, keep the exact `POST /api/auth/v1/native-login/device-token` transport and its 25-second response-header timeout in the operator's routes. The other routes use the 10-second transport from the example.

Matching existing records are reused. Changes to existing DNS records require the rollout's ownership comment. Record type changes, conflicting records and concurrent changes detected on readback stop publication. Cloudflare API writes are batched. Public answers can converge at different times, and external resolvers can retain prior answers until their TTL expires. To retry after a DNS timeout, inspect the current plan and rerun the same manifest. [Cloudflare DNS batch API](https://developers.cloudflare.com/api/resources/dns/subresources/records/methods/batch/)

Run the same `apply` on the host to renew the certificate. The selected TLS container reloads the PEMs when the certificate fingerprint changes. Keep the private ACME lineage and account state under the rollout workspace. After initial publication, verify HTTPS from outside the host network to confirm public firewall and NAT reachability.
