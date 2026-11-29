# MariaDB Orchestrator

MariaDBOrchestrator manages a local MariaDB 11 deployment on a Linux Docker host with the Compose plugin. Celestia Nova loads KeyForge and TerminalAgent as extension dependencies.

Set `CELESTIA_RUNTIME_ROOT` to an existing directory owned by the operator, with no write access for group or other users. Set `MARIADB_USER`, `MARIADB_ROOT_PASSWORD` and `MARIADB_PASSWORD` for validation and application. The two password fields accept distinct KeyForge references. Optional `DB_DATABASE`, `AUTH_DB_DATABASE` and `RESTRICTIONS_DB_DATABASE` default to `application`, `Auth` and `Restrictions`. The schemas must be distinct.

```sh
export CELESTIA_RUNTIME_ROOT=/var/lib/celestia
export MARIADB_USER=nova_app
export MARIADB_ROOT_PASSWORD=keyforge://mariadb/local-root
export MARIADB_PASSWORD=keyforge://mariadb/local-app

CelestiaNova --load-extension mariadborchestrator --run-once --mariadb-validate local
CelestiaNova --load-extension mariadborchestrator --run-once --mariadb-apply local
CelestiaNova --load-extension mariadborchestrator --run-once --mariadb-probe local
CelestiaNova --load-extension mariadborchestrator --run-once --mariadb-stop local
```

The deployment stores its plan under `$CELESTIA_RUNTIME_ROOT/mariadb/<id>` and uses a dedicated internal network and named volume. The plan stores only references. KeyForge writes the resolved credentials to a separate mode-0600 file inside a private directory. MariaDB limits root access to the local container and grants the application account access to the three declared schemas. Readiness checks InnoDB and connects to each schema as that account over TCP. A consuming service must join the deployment network through its own orchestration.

Reapply the original plan to restart the existing deployment. Apply rejects changes to a saved plan. Probe and stop read the saved deployment identity without requiring the original environment variables. Stop retains the volume. Credential rotation, backup and restore require separate workflows.

Build the plan tests via `cmake -S Tests -B /tmp/mariadb-plan-tests`, then run `cmake --build /tmp/mariadb-plan-tests` and `ctest --test-dir /tmp/mariadb-plan-tests --output-on-failure`. On Linux, run `bash Tests/smoke-linux.sh /path/to/packaged/CelestiaNova` with the extension and its dependencies packaged. The smoke test uses temporary local KeyForge credentials and cleans up its own Docker project and volume.
