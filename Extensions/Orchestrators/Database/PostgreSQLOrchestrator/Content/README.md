# Local PostgreSQL orchestration

The PostgreSQL extension provisions an isolated PostgreSQL 17 project per
instance. It supplies a typed `IPostgreSQLProvider` interface to consumers
such as Stalwart. The service uses a persistent volume, an internal Docker
network and authenticated readiness checks. It publishes no host port.

Use the Linux package with Docker Compose v2 and the `postgres:17-alpine`
image. Set `CELESTIA_RUNTIME_ROOT` to an existing absolute, owned mode-0700
directory. Provide two separate high-entropy credentials to KeyForge through
`CREDENTIALS_DIRECTORY`. For instance `example` the filenames are
`keyforge_postgresql-example-admin` and `keyforge_postgresql-example-application`.
Use 32–256 characters each, hex or unpadded base64url. Use private files with
mode 0600 or stricter. The PostgreSQL extension prepares separate
administrator and workload roles. The `celestia` login has schema creation
and connection privileges in its database, without superuser, database
creation, role administration or replication privileges.

```bash
pg_action() {
  ./bin/CelestiaNova --load-extension postgresqlorchestrator --run-once "$@"
}
pg_action --postgresql-prepare example
pg_action --postgresql-up example
pg_action --postgresql-status example
pg_action --postgresql-down example
```

`up` prepares and waits for authenticated connectivity without forcing a
restart. Instance IDs accept lowercase letters, digits and interior dashes,
up to 40 characters. The resulting Docker network, database hostname and
application username are included in the public receipt. Consumers obtain
their application password separately through KeyForge. On-host transport
uses a private Docker bridge with SCRAM authentication. Use a separate
TLS-enabled database provider across hosts.

Stop attached applications before `down`. The volume survives shutdown.
Back up its contents together with the protected instance folder under
`$CELESTIA_RUNTIME_ROOT/postgresql/`. The service refuses a changed local
credential or a missing or replaced volume after initialization. Plan a
coordinated maintenance event for password changes and storage recovery.
For mail instances, use the [Stalwart registry commands](../../Networking/StalwartOrchestrator/Content/MANAGED-REGISTRY.md)
to stop Redis before PostgreSQL.
