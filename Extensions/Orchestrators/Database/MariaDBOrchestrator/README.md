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

## Rotating the Auth API application key

The Linux owner worker runs `Content/InfrastructureBoot/rotate-auth-key.rs` to coordinate one Auth database at a time. This rotates Laravel's outer envelope. The PHP adapter handles the supported columns in `AttachedData`, `TemporarilyAttachedData` and `HostedProviderCredentialInvocations` using the application's encrypter and a database transaction. A credential inside the envelope, including an independently encrypted 2FA secret, stays opaque. The adapter checks the stored plaintext bytes after re-encryption. MariaDB account passwords have a separate lifecycle.

Use the dashboard to choose the staged KeyForge version and check readiness. Keep a restorable database backup and both key versions through recovery. Drain pending owner activations, device authorizations, interactive challenges and encrypted mail jobs. The owner worker must hold the deployment lock and stop all Auth writers, including queue consumers, before migration or recovery. It supplies the full container ID of an isolated replica with the same image, private mounts, database and Redis connections. No other replicas or external writers may share that database during the change.

The host installs three root-owned files in `/usr/local/lib/celestia-owner`. Build the executable with `rustc --edition 2021 -O Content/InfrastructureBoot/rotate-auth-key.rs -o rotate-auth-key` and install the matching Auth API sources `app/Services/Authentication/ApplicationKeyRotation.php` and `scripts/rotate-app-key.php` under their basenames. Protect the directory and files from group and other writes. The coordinator loads those files so an older compatible Auth image can run the adapter. It invokes PHP as `www-data` under `/srv/auth`. The two keys pass through pipes, with the original first and the candidate second even during rollback. Each must be a canonical 51-byte Laravel key followed by a single LF. Keep key material out of command arguments, terminal transcripts and job records.

| Worker action | Database behavior |
| --- | --- |
| `preflight` | Read the inventory under both keys and reject incompatible settings, unreadable data or pending work. |
| `migrate` | Require an original-only inventory. Re-encrypt, check counts, then verify every supported envelope in a separate process. |
| `resume` | Inspect again and migrate only remaining original envelopes. Repeating this after a commit is safe. |
| `verify` | Read every supported envelope under the candidate without writing. |
| `rollback` | Reverse key direction, restore candidate envelopes to the original and verify the result. |

An exit status of 0 returns `OK` and the total envelope count. Otherwise the worker receives `BLOCKED` and a fixed diagnostic code. Status 1 denotes an adapter refusal or mixed inventory, 2 invalid input, 3 unsafe or missing installation, 4 transport failure or timeout, and 5 an invalid response or inconsistent counts. Treat interruption as an unknown commit outcome. Keep writers offline and use the same staged key pair for resume or rollback. The owner worker must confirm the selected key matches the verified database before reopening the service.

### Local tests

From this extension directory, run the dependency-free Rust tests on Linux. For the integration test use a trusted Auth API checkout with Composer dependencies, PHP 8.4 and PDO SQLite. It creates a private synthetic database, checks opaque binary payloads and timestamps after a round trip, and exercises recovery with a partially migrated inventory.

```sh
testdir=$(mktemp -d)
rustc --edition 2021 -D warnings --test Content/InfrastructureBoot/rotate-auth-key.rs -o "$testdir/check"
"$testdir/check"
AUTH_API_ROOT=/path/to/Auth-API AUTH_ROTATION_PHP="$(command -v php)" "$testdir/check" --ignored
```
