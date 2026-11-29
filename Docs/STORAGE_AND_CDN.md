# Application assets, CDN and player storage

Application Data Control (ADC) selects immutable application assets for a release. NovaCDNService distributes authorized bytes. NovaStorageService owns mutable application and account state, including Secure Player Data Storage (SPDS) grants.

## What exists

| Component | Verified contract |
| --- | --- |
| InfrastructureBoot package registry | The private Compose profile serves versioned files with GET and HEAD from `.runtime/artifacts/packages/` at `http://registry:8080/packages`. Auth development packages contain `auth-api.tar`, `auth-api.tar.sha256` and `manifest.json`. The packager preserves an existing archive on retry. The registry also serves exact-version npm tarballs. |
| NovaCDNService | The native listener resolves `cdn:` references using a pinned index. `POST /v1/cdn/resolve` returns exact version, environment, deployment, SHA-256 and an opaque asset path. `GET` or `HEAD` on that path verifies the bytes. The native CLI separately verifies local deployment archives against an independent digest. |
| NovaStorageService | The private native listener exposes `POST /storage/v1/objects/read`, `PUT /storage/v1/objects` and `POST /storage/v1/spds/grants` under an application and account boundary. SQLite commits revisions, inventory changes and durable idempotency receipts. |
| Deployment Kit | Canonical release manifests use a YubiKey signing flow and pinned OpenPGP verification. The manifest binds package, version, channel, platform, validity, size and SHA-256. |
| Auth and KeyForge | Auth owns identity, Shards, permissions and typed attachment definitions. A verified workload can read the configured registry locator through its own Shard profile. KeyForge manages workload recipient keys and authorized secrets. Its KVS checks both the workload token capability and current Shard policy. |
| Epic Nova SDK | `parseCdnReference` reads the declared visibility, owner IDs and portable path segments. Published Auth discovery describes selected existing routes. |

The local stack serves immutable CDN content and the private Storage API using separate Shipping roles. Signed ADC publication, replicated origin selection and deployment promotion remain separate lifecycle work. [Local deployment](../../../InfrastructureBoot/README.md) · [NovaCDNService](../Extensions/Services/NovaServices/NovaCDNService/README.md) · [Deployment Kit](../Tools/DeploymentKit/README.md)

## ADC and CDN access

An ADC release selects exact, versioned assets from a manifest for an application, Edition and Deployment. Production can select one game feature package while Development selects several. The server resolves the permitted selection against the caller and release policy. Represent the selection by immutable object identifiers, sizes and digests. Channel promotion changes the selection through a newly signed manifest. Preserve pinned, active and rollback objects according to retention policy. Clients update their managed release directories from verified inventories, keeping save data in separate storage.

Treat `cdn:` strings as opaque references at the application boundary. The SDK parses them locally. A serving authority resolves the reference to an indexed object and evaluates the exact owner, application, visibility and requested action. Enforce visibility at the object even when different scopes have the same path or a URL is widely known. Public delivery can use shared caching. Protected objects require the relevant entitlement. Private objects require ownership or explicit delegation with narrow permissions. Keep authorization decisions and private response bodies out of shared caches.

The historical CDN policy files sketch defaults, overrides, origin and replication. Store authoritative policies in the resolver's control plane and apply bounded, explicit overrides. A cache or directory default cannot grant access to an object governed by a stricter policy. The legacy infrastructure note's internal origin and network separation still fit a private registry, with access enforced independently of network placement.

Use Deployment Kit's signed-manifest flow as the production trust precedent. The release consumer verifies the pinned signing identity and signed artifact bytes before activating a release. Editorial tags such as Community Approved, Social Approved and Intern Approved are release metadata. Encode any approved promotion policy explicitly and keep signature verification and bytes verification mandatory. The [SyncForge runbook](SYNCFORGE_SIGNED_UPDATES.md) calls out that its older daemon applier still needs the pinned OpenPGP channel before production use.

## Storage and an SPDS grant

Storage owns mutable application data under the application and account. Auth verifies the active workload signature and capability, the registered application's Shard policy, and the bound account. The local network keeps the Storage HTTP routes on the control layer. KeyForge supplies workload identity keys and the active lease used by Auth.

1. A registered game server submits `schema_version`, `shard_id`, `application_id`, `account_id`, `grant_id`, `item_id` and `quantity`.
2. Storage requires both `storage.spds.grant` in the workload token and the matching current Shard grant. For item definitions, it uses the configured application and item map to resolve the exact public CDN reference, version and pinned SHA-256. The CDN resolve request carries no workload credential.
3. One database transaction writes the inventory quantity, revision and receipt. Replaying the same grant returns its previous receipt and definition pin. Reusing an ID with changed inputs returns a conflict.
4. Game-specific event approval, balance rules, a transaction outbox, and cross-host database replication remain lifecycle work above the current API contract.

Follow the current server-login contract for workload authentication. Auth signs the inner JWT and encrypts it for the attested instance's own KeyForge recipient. The instance decrypts its token, while consumers verify the current identity, lifetime and authorization. Keep profile keys, instance recipient keys, application signing keys and release signing keys distinct. [Auth API server-login contract](../../../Auth-API/docs/SERVER-LOGIN-TODO.md)

The CDN checks protected and private requests through the internal Auth read-policy verifier on resolution and download. The policy binds the exact canonical reference, version, environment, deployment and SHA-256. Public assets support immutable cache headers. Private responses use `no-store`.

`GET /api/cdn/v1/browse` lists the immediate children of a canonical folder. Pass `prefix=cdn:` for the root or a folder path ending in `/`, together with the selected `environment` and `deployment`. Results paginate visible files and folders. A folder appears once the account can read a descendant. Protected and private candidates use fresh Auth checks in batches of at most 32, and each file download repeats the exact check. Download callers can also supply `environment` and `deployment` together to bind the request to that branch.

Set `CELESTIA_CDN_STATE_DIRECTORY` to a private, service-owned directory on Linux. InfrastructureBoot mounts the persistent `cdn-metadata` volume there. Startup checks the publication hash before it migrates the SQLite schema and imports a new pinned snapshot in a transaction. Existing databases upgrade in place. Restarting with the same pin reuses its imported metadata. Access rules stay in Auth and are checked on each request.
