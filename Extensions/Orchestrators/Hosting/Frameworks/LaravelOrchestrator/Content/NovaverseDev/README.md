# Novaverse Dev

The LaravelOrchestrator hosts a prepared Novaverse build in a separate local Docker Compose project. PHP-FPM and Nginx run as unprivileged users. The site listens on IPv4 loopback and uses the shared `NovaverseApp` MariaDB schema for sessions, status configuration and application data. The app calls Auth API at `http://auth-api:8080` through the local infrastructure control network. Public ingress, certificate configuration and production releases have separate owners.

Use a prepared website containing compiled Vite assets and a trusted Novaverse PHP-FPM image with SQLite, PDO MySQL, phpredis, pcntl and the production Composer dependencies. Build checks the image's Composer lockfile against the website's before using those dependencies. Register the pack in a dedicated Celestia Linux Shipping bundle that includes `laravelorchestrator`, ContentForge and DockerOrchestrator. Create an empty staging directory and select a separate, protected runtime directory containing the `app-key`, `client-id` and `client-secret` files. The runtime files must be readable by the app container user (82) through their file mounts. Staging creates or reuses the scoped reporter, site database, history database and Redis credentials in that directory.

```sh
python3 stage.py --source "$PREPARED_WEBSITE" --bundle "$CELESTIA_BUNDLE" \
  --work "$NOVAVERSE_STAGE" --secrets "$NOVAVERSE_SECRETS" \
  --php-image "$NOVAVERSE_PHP_IMAGE" --port 4331
docker exec -i infrastructureboot-mariadb-1 sh -c "$(cat "$MARIADB_ORCHESTRATOR/Content/InfrastructureBoot/provision-novaverse-status.sh")" \
  < "$NOVAVERSE_SECRETS/status-db-password"
docker exec -i infrastructureboot-mariadb-1 sh -c "$(cat "$MARIADB_ORCHESTRATOR/Content/InfrastructureBoot/provision-novaverse-site.sh")" \
  < "$NOVAVERSE_SECRETS/site-db-password"
export CELESTIA_RUNTIME_ROOT="$NOVAVERSE_RUNTIME"
"$CELESTIA_BUNDLE/bin/CelestiaNova" --load-extension laravelorchestrator \
  --run-once --deploy-local-content novaverse-dev
```

Use `--local-content-dry-run`, `--local-content-status` or `--stop-local-content` with the same registered pack and runtime directory. Check HTTP readiness at `/up` on the selected port and Nova ID routing at `/api/nova-id/configuration`. The confidential client needs the corresponding website login callback for email flows and permission to use account settings if desired. Use a Dev client. When adopting a previous SQLite installation, back up and drain the old app, migrate the prepared MariaDB schema, and import the current application rows before starting the new app. Keep the old state volume as a cutover backup.

### Adopt an existing Dev database

The SQLite adoption command copies site records into an empty, migrated
`NovaverseApp` schema. It preserves record IDs, sessions and status data,
with per-row verification before committing. Keep the old data volume and
stop the old app before the final import.

With the prepared compose project, start a one-off copy of the built app
and mount `adopt-sqlite.php` read-only. Do this before starting the new app,
whose bootstrap registers default status rows.

```sh
docker compose run --rm --no-deps --entrypoint php \
  -v "$NOVAVERSE_ADOPTION_SCRIPT:/opt/novaverse/adopt-sqlite.php:ro" \
  app /opt/novaverse/adopt-sqlite.php --migrate --dry-run
docker compose run --rm --no-deps --entrypoint php \
  -v "$NOVAVERSE_ADOPTION_SCRIPT:/opt/novaverse/adopt-sqlite.php:ro" \
  app /opt/novaverse/adopt-sqlite.php
```

The first command verifies the transfer and rolls back the copied rows.
After the second succeeds, start the prepared Celestia deployment. Existing
health history stays in `NovaverseStatus`. The old SQLite database is kept
in the state volume for the cutover rollback.


The infrastructure Dev deployment enables the status reporter and Redis ACL when its operator workspace has the staged status credentials under `.runtime/novaverse-nova-id-dev`. The status schema migrates on the `NovaverseStatus` MariaDB connection. Raw health samples are retained for 30 days and recent reads are cached for eight seconds under the restricted Redis account.
