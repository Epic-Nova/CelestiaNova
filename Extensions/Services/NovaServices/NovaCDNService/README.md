# NovaCDNService registry verification

## Native asset delivery

Configure an absolute read-only `CELESTIA_CDN_ARTIFACT_ROOT` and
`CELESTIA_CDN_INDEX_SHA256`. Supply the exact index digest through the trusted
deployment channel. If the publication is part of a signed release, verify the
release with the [Deployment Kit](../../../../Tools/DeploymentKit/README.md)
before preparing the artifact root. Start the role with
`CelestiaNova --service-mode --load-extension novacdnservice`. Its default
listener is `127.0.0.1:8091`.

The root contains `index.json` and one regular file per digest under
`objects/<sha256>`. The index has a `schema_version` of 1 and an `assets`
array. Each record declares `reference`, `version`, `environment`,
`deployment`, `sha256`, `size` in bytes, and `content_type`. The native
service verifies the index before binding its listener.

`GET /v1/cdn/assets` lists public asset metadata from the verified index.
Supply `page` (1–1000), `per_page` (1–50), `environment`, `deployment`, and
`query` as needed. The default is page 1 with 20 entries for `production`
and `release`. Search matches a case-sensitive substring of the reference,
up to 160 characters. The response includes `data` and `pagination` with
the total count of matching public assets. Use exact resolution for
protected and private asset metadata.

Send `POST /v1/cdn/resolve` with a typed reference and an exact version.

```json
{"reference":"cdn:Public/packages/logo.png","version":"1.0.0"}
```

The request defaults to the `production` environment and `release`
deployment. Account and Application references require UUIDs. Profile
references include their Account UUID and Profile ULID. The HTTP response
contains the canonical reference, size, SHA-256 and a relative `asset_path`.
GET or HEAD that path on the configured CDN origin. The server checks the
actual bytes against the pin and supports a single HTTP range. The per-asset
limit is 128 MiB and concurrent verified snapshots are bounded to 256 MiB.

For protected or private assets, configure `CELESTIA_CDN_AUTHORITY_URL` to
the fixed Auth verifier path and supply its credential using
`CELESTIA_CDN_AUTHORITY_TOKEN_FILE`. Resolve and delivery each require a
fresh Auth decision for `cdn.content.read` on the exact reference, version,
environment, deployment and digest. The verifier checks the token and the
current resource grant. Requests without that decision fail closed.

## Local package registry

The service reports the local artifact directory status and checks versioned development image archives. Set `CELESTIA_REGISTRY_ARTIFACT_DIRECTORY` to the absolute registry root. In the private Nginx registry container, this root is `/srv/artifacts`. On the InfrastructureBoot host it is the absolute path to `.runtime/artifacts`.

```sh
CelestiaNova --load-extension novacdnservice --run-once --cdn-registry-status
CelestiaNova --load-extension novacdnservice --run-once --cdn-verify-package auth-api --cdn-package-version 0.1.0-dev.4
```

Verification reads `packages/<key>-<version>/manifest.json` and uses the manifest's archive filename to open the archive and its `.sha256` file. It checks the versioned development manifest, archive size, and SHA-256. The CLI reports a nonzero exit status for a missing or invalid artifact. The registry status command checks directory access.

The development manifest and checksum are unsigned. Add `--cdn-expected-sha256 <digest>` with a digest from a trusted independent source to pin the archive bytes. Use the [Deployment Kit](../../../../Tools/DeploymentKit/README.md) to verify signed release manifests and packages.
