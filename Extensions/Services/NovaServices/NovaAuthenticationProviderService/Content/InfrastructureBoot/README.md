# Auth API runtime

Celestia's infrastructure deployment builds the sibling Auth API checkout using this directory for the Auth runtime. LaravelOrchestrator supplies the shared Nginx, PHP-FPM and web supervision configuration. This extension supplies the Auth site, startup, scheduler and recovery worker. The build includes only application source and locked PHP dependencies. Auth API listens on internal port 8080. The PHP runtime uses GMP for RSA-based workload token issuance. Celestia publishes service status and checks Auth API readiness on the internal `/up` endpoint. Readiness checks the Auth and Restrictions schemas, Redis, signing-key configuration and authority wiring.

The root bootstrap creates `.runtime/auth.env`, the KeyForge signing JWK, and separate enrollment, instance authority, and workload verifier credentials. The public profile PEM identifies the Shard. At startup, the entrypoint copies read-only mounts into a protected runtime file area and drops privileges. It applies both database migration groups, provisions the Auth API's Shard and minimal workload audience, and publishes the current API schema on that server Application. The local Compose overlay enables demo access for the seeded Shard. The Gateway and KeyForge check the JWT scope and the current profile grants through a private Auth API route.

## Auth endpoint status

The Owner installer enables one production worker with `CELESTIA_STATUS_REPORTER=1`. The dedicated OAuth client belongs to the first activated network owner. The worker obtains a 60-second `nova.probes.read` token with audience `nova.probes` from the local Auth API. No portal or user credentials are involved. A separate NovaVerse ingest file permits reading the selected check IDs and submitting samples for Auth API only.

Every 30 seconds the worker reads the selection from the private NovaVerse bridge at `172.30.240.11:8080`. It performs reviewed GET requests on Auth loopback at `127.0.0.1:8080`. The public reads are readiness, login options and provider contracts. Protected checks cover runtime, profiles, discovery, databases, Redis, signing and password provider readiness. The client never follows redirects or forwards its credentials on public checks. Probe response bodies are discarded with a 256 KiB cap and a 1.4 second deadline per endpoint.

The default set is `ready,bootstrap,contracts,runtime,auth-database,redis`. An installation can override that set using `CELESTIA_STATUS_PROBES` with `all` or comma-separated reviewed IDs. Network editor selections take precedence. Successful reads contribute to mean latency. An unavailable or unauthorized reporter leaves previous measurements to expire. Development Compose keeps its separate local health collector.

Run `php test-synthetic-status.php` with PHP 8.4, cURL and pcntl to check selection, authorization, error handling and an isolated loopback HTTP fixture.

## Local package delivery

Enable the `packages` Compose profile to start `registry:8080` on the artifacts network using the [NovaCDNService package registry image](../../../NovaCDNService/Content/InfrastructureBoot/Registry.Dockerfile). For example, a tarball placed at `.runtime/artifacts/packages/nova-id-login-ui-1.0.0.tgz` can be installed by internal npm clients from `http://registry:8080/packages/nova-id-login-ui-1.0.0.tgz`. Choose names that identify exact versions and grant the service read access to this directory. Keep credentials outside it.

A Celestia deployment ZIP, its canonical release JSON and detached signature can be stored beside tarballs. Verify the pinned signature and package hash with the existing Celestia Deployment Kit before installing. The package service serves fixed files on GET or HEAD. It has no upload endpoint or npm package metadata.

## Portable development image

After building `infrastructureboot/auth-api:local`, supply the local registry's absolute operator workspace.

```sh
node package-image.mjs 0.1.0-dev.2 <absolute-operator-workspace>
```

The packager checks the image for source environment files and mounted runtime credentials in a network-disabled container. It saves a version-tagged Docker archive, its SHA-256 checksum and an unsigned development manifest under `.runtime/artifacts/packages/auth-api-0.1.0-dev.2/`. The existing archive version is preserved on retry.

Use the internal registry's `/packages/auth-api-0.1.0-dev.2/manifest.json` to locate the archive. Verify its SHA-256 checksum through a trusted channel before `docker load --input auth-api.tar`. A loaded image still requires an external Auth API environment, runtime secrets and internal dependencies. Production release signatures and channel management belong to the Celestia Deployment Kit.
