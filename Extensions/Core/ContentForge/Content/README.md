# ContentForge content contract

ContentForge discovers deployable application packs from `Content/ContentPacks/` and extension-owned packs from `Extensions/<extension>/Content/ContentPacks/`.

## Service-mode Git content

A content pack can declare a Git source instead of a developer-machine path.
ContentForge accepts only an HTTPS repository, a safe declared ref, and a
matching `allowedHosts` entry. It asks GitAgent to make a shallow clone into
the ContentForge runtime root:

`$CELESTIA_RUNTIME_ROOT/sources/<content-id>/<ref>/`

In Linux service mode this is `/var/lib/celestianova/content`. GitAgent is
loaded lazily only when an orchestrator materializes the pack, avoiding a
startup dependency cycle through optional hosting/status infrastructure.
Existing source caches are reused without a pull or fetch, so a running host
cannot change its application source merely because a remote branch changed.
Materialized releases remain copy-only and still exclude `.env` and private
key material; KeyForge owns the later secret-injection stage.

An incomplete cache is intentionally fail-closed. A future content-maintenance
action, with an audited cache replacement policy, is required to refresh it.

## Verified package registry

Open **ContentForge → Package Registry** in the Celestia console. The package
server field accepts an HTTPS origin and uses `CELESTIA_PACKAGE_REGISTRY_URL`
when left empty. The isolated InfrastructureBoot profile configures
`http://registry:8080` and enables `CELESTIA_PACKAGE_REGISTRY_ALLOW_ISOLATED_HTTP`
on the private artifacts network.

```sh
CelestiaNova --load-extension contentforge --run-once --package-fetch \
  --package-name epic-nova-core --package-version 0.2.2 --package-sha256 "$TRUSTED_SHA256"
```

Use `--package-registry-url https://registry.example.net` to override the
configured address for the invocation. Select a flat npm tarball by its
published prefix. For a version directory, provide its package key and exact
version plus `--package-file` with the archive filename recorded in the
manifest. Supply a lowercase SHA-256 from an independently
trusted source, such as a verified release manifest. The transport verifies
up to 512 MiB and publishes the complete artifact under
`$CELESTIA_RUNTIME_ROOT/packages/` after the digest matches. Loading or
extracting the cached file belongs to the caller's deployment workflow.

Extension-owned content belongs beside its implementation:

```text
Extensions/<extension>/Content/
  Actions/     # declarative actions owned by that extension
  Schemas/     # validated action/context inputs
  Templates/   # parameterized, non-secret artifacts
  Policies/    # safe defaults and execution policy
```

Root `Content/` contains application, API, and website packs that are operated by extensions. It is not a secret store.

Every job receives a typed injection context. `public` and `derived` values can be rendered into a staged release. `secretRefs` must use `keyforge://...`; only KeyForge may resolve them at execution time, and their resolved values must never be written to templates, command lines, state files, or logs.

Configuration depth (`auto`, `minimal`, `normal`, `advanced`) controls how many architecture decisions are exposed to the operator. It never removes platform capabilities from a deployment.
