# NovaStorageService

NovaStorageService is a private Linux Celestia service for revisioned JSON objects and SPDS item grants. SQLite transactions isolate data by Application and Account. The service authenticates and authorizes every data request through the configured Auth API.

| Method and route | Request fields beyond the target |
| --- | --- |
| `POST /storage/v1/objects/read` | `object_key` |
| `PUT /storage/v1/objects` | `object_key`, `expected_revision`, `value` |
| `POST /storage/v1/spds/grants` | `grant_id`, `item_id`, `quantity` |
| `GET /health` | Local listener and state readiness |

Each data request accepts `schema_version: 1`, the caller's `shard_id`, its bound `application_id` and the target `account_id`. Send the workload token as a Bearer in the Authorization header. Each operation requires its own capability and a current Shard grant for the Account. Auth returns both decisions through `/api/v1/internal/workload/verify`. The Storage service fails closed when that authority is unavailable.

Successful responses wrap data in `{ "schema_version": 1, "data": ... }`. Creating an object requires revision zero. Updates supply the stored revision and advance it once. A stale write returns a conflict. Each object value is bounded to 64 KiB. The service stores committed data under the service-owned state directory.

SPDS grant IDs are scoped to the Application and issuing Shard. A replay for the same Account, item and quantity returns the original receipt. Reusing an ID with different inputs returns a conflict. The balance and receipt commit in the same transaction. Clients supply event IDs from their authoritative game flow.

## Immutable item definitions

Configure `STORAGE_ITEM_DEFINITIONS_FILE` and `STORAGE_CDN_ORIGIN` together to require a pinned public item definition for every new grant. Use a service-owned mode-0600 JSON file.

```json
{
  "schema_version": 1,
  "definitions": [
    {
      "application_id": "11111111-1111-4111-8111-111111111111",
      "item_id": "gear.ray",
      "reference": "cdn:Public:Application/11111111-1111-4111-8111-111111111111/definitions/gear-ray.json",
      "version": "1.0.0",
      "sha256": "f472dd197f23621b0a45d642fb4ea77bf4ebb5dcdf631fe7c5c7fc0a6403ef7b9"
    }
  ]
}
```

Storage resolves the operator's selection through the fixed CDN `POST /v1/cdn/resolve` endpoint. The resolver must confirm the exact public JSON reference, version, digest, environment and deployment. `STORAGE_CDN_ENVIRONMENT` and `STORAGE_CDN_DEPLOYMENT` default to `production` and `release`. The Dev overlay selects `development` and `testing`. Storage sends a public metadata request without credentials. A mismatch fails the new grant before the database transaction. The receipt preserves the pin in `definition`. Authorized replays use the committed receipt even if the CDN is temporarily unavailable. Changes to the definition file take effect on service restart.

## Developer Portal

The registered Storage Server Application publishes `optional.dashboardApi` as protected AttachableData. Auth exposes the schema to a current Portal Account session through `GET /api/auth/v1/discovery/endpoints?dashboard=storage`. It describes two read operations for service readiness and lookup of an exact pinned public item definition. The lookup presents the reference, version and SHA-256 after the CDN confirms them.

Auth calls the private `POST /storage/v1/catalog/item-definition` endpoint with a dedicated credential from `STORAGE_CATALOG_TOKEN_FILE`. Install the credential with mode 0600 for the daemon. The workload verifier has its own credential and remains the authority for Account objects and grants.

## Operating the service

Load `novastorageservice` on Linux with `CELESTIA_STORAGE_API_ENABLED=1`. Set `STORAGE_STATE_DIRECTORY` to an absolute mode-0700 directory owned by the service and `STORAGE_AUTHORITY_TOKEN_FILE` to its protected workload verifier credential. The state uses SQLite WAL with full synchronization. Keep it on a local filesystem and back up the database using a SQLite-aware backup.

`STORAGE_AUTHORITY_ORIGIN` uses a verified HTTPS origin. With `STORAGE_ALLOW_INTERNAL_HTTP=true`, the development overlay accepts the exact private service origins `http://auth-api:8080` and `http://cdn:8091`. Storage defaults to `127.0.0.1:8075`. `STORAGE_ALLOW_PRIVATE_BIND=true` permits a private IPv4 bind, including the wildcard bind in an isolated container without a published port. Supply `STORAGE_TLS_CERT_FILE` and `STORAGE_TLS_KEY_FILE` to serve HTTPS. Keep the Storage routes on the private service network.

Build and run `Tests/` with CMake against local SQLite development headers. Run `python3 Tests/smoke-linux.py /path/to/celestia-package` to exercise a native installed module with temporary SQLite state and HTTPS Auth and CDN fixtures.

## File explorer and saved sources

The service publishes the reviewed schema 2 explorer bindings in `optional.storageExplorer`. The Storage page combines two independent inventories. A network administrator can browse files in the approved package registry. A current operator session can inspect installed builds and Git revisions from the Primary. Package and Git references identify deployed versions, without exposing a filesystem or fetching repository contents. When configured and tested, the public CDN collection is also selectable.

**Add source** saves a named reference from the current owner-approved list. Review the proposed change before confirming. The Primary rechecks ownership, the reference and the current catalog at confirmation. Removing a shortcut preserves the source and its files. Sources whose authorization or deployment has changed cannot supply a website build. The website picker only offers eligible registry ZIPs with a root `index.html` up to 16 MiB. It verifies the recorded SHA-256 before handing the selection to the normal upload and validation flow.

The explorer does not require the native Storage daemon for deployment references or mounted registry files. The existing **Service & definitions** view still requires a published Storage dashboard. Run `python3 Tests/test_storage_explorer_contract.py` with Nova-Web-Foundation beside CelestiaNova or set `NOVA_WEB_FOUNDATION_CHECKOUT` to its root to compare the portal schema.
