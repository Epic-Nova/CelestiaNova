#!/usr/bin/env bash
set -euo pipefail
umask 077

package=$(realpath "${1:?Usage: smoke-linux.sh /path/to/packaged/CelestiaNova}")
work=$(mktemp -d /tmp/celestia-mariadb-smoke.XXXXXX)
mkdir "$work/runtime" "$work/credentials"
export CELESTIA_RUNTIME_ROOT="$work/runtime"
export CELESTIA_LOG_DIRECTORY="$work/runtime/logs"
export CREDENTIALS_DIRECTORY="$work/credentials"
export MARIADB_USER=celestia_fixture
export DB_DATABASE=App_Schema
export AUTH_DB_DATABASE=Auth_Schema
export RESTRICTIONS_DB_DATABASE=Restrictions_Schema
export MARIADB_ROOT_PASSWORD=keyforge://mariadb/root-fixture
export MARIADB_PASSWORD=keyforge://mariadb/app-fixture

deployment=smoke-$$
project="$CELESTIA_RUNTIME_ROOT/mariadb/$deployment"
docker_cmd=(docker --host unix:///var/run/docker.sock)
compose() {
    "${docker_cmd[@]}" compose --env-file /dev/null --project-name "$project_name" \
        -f "$project/compose.yaml" "$@"
}
cleanup() {
    if [[ -f "$project/compose.yaml" && -f "$project/.managed" ]]; then
        project_name=$(sed -n 2p "$project/.managed")
        if [[ "$project_name" =~ ^celestia-mariadb-$deployment-[0-9a-f]{16}$ ]]; then
            compose logs --no-color > "$work/database.log" 2>&1 || true
            compose down --volumes > "$work/cleanup.log" 2>&1 || true
        fi
    fi
    printf 'Fixture logs: %s\n' "$work"
}
trap cleanup EXIT

cd "$package"
cli() {
    timeout 140 ./bin/CelestiaNova --load-extension mariadborchestrator --run-once \
        --status-file "$work/status.json" "$1" "$deployment" > "$work/${1#--}.log" 2>&1
}

cli --mariadb-validate
test ! -e "$project"
if AUTH_DB_DATABASE=APP_SCHEMA cli --mariadb-validate; then
    echo "MariaDB accepted duplicate schema names." >&2
    exit 1
fi
if cli --mariadb-apply; then
    echo "MariaDB started before KeyForge credentials were available." >&2
    exit 1
fi
printf '%s' 'root-fixture-$#=ok' > "$work/credentials/keyforge_mariadb-root-fixture"
printf '%s' 'application-fixture-$#=ok' > "$work/credentials/keyforge_mariadb-app-fixture"
printf '%s' 'incomplete fixture' > "$project/secrets/staging/.env"
chmod 644 "$project/secrets/staging/.env"
cli --mariadb-apply
project_name=$(sed -n 2p "$project/.managed")
test "$(stat -c %a "$project/secrets/.env")" = 600
test "$(stat -c %a "$project/secrets")" = 700
test -z "$(compose port mariadb 3306 2>/dev/null || true)"
test "$("${docker_cmd[@]}" network inspect -f '{{.Internal}}' "${project_name}_data")" = true
if "${docker_cmd[@]}" inspect -f '{{range .Config.Env}}{{println .}}{{end}}' "$(compose ps -q mariadb)" |
    grep -Eq '^MARIADB_(ROOT_)?PASSWORD='; then
    echo "MariaDB credentials were exposed through container configuration." >&2
    exit 1
fi

sql() {
    compose exec -T mariadb sh -euc '
        while IFS= read -r entry; do
            case "$entry" in
                "$1="*) MYSQL_PWD=${entry#*=}; export MYSQL_PWD ;;
            esac
        done < /run/secrets/celestia-mariadb.env
        shift
        exec mariadb --no-defaults --batch --skip-column-names "$@"
    ' sh "$@"
}
root_sql() {
    sql MARIADB_ROOT_PASSWORD --protocol=socket --user=root --execute="$1"
}
app_sql() {
    sql MARIADB_PASSWORD --protocol=tcp --host=127.0.0.1 --user="$MARIADB_USER" --execute="$1"
}

cli --mariadb-probe
test "$(root_sql "SELECT COUNT(*) FROM mysql.user WHERE User = 'root' AND Host <> 'localhost'")" = 0
root_sql 'CREATE DATABASE AppXSchema; CREATE DATABASE AuthXSchema; CREATE DATABASE RestrictionsXSchema'
test -z "$(app_sql "SELECT SCHEMA_NAME FROM INFORMATION_SCHEMA.SCHEMATA WHERE SCHEMA_NAME IN ('AppXSchema','AuthXSchema','RestrictionsXSchema')")"
app_sql 'CREATE TABLE Auth_Schema.persistence_fixture (value INT PRIMARY KEY); INSERT INTO Auth_Schema.persistence_fixture VALUES (42)'
cli --mariadb-stop
test "$("${docker_cmd[@]}" volume inspect -f '{{.Name}}' "${project_name}_data")" = "${project_name}_data"
cli --mariadb-apply
test "$(app_sql 'SELECT value FROM Auth_Schema.persistence_fixture')" = 42
(
    unset MARIADB_ROOT_PASSWORD MARIADB_PASSWORD MARIADB_USER DB_DATABASE AUTH_DB_DATABASE RESTRICTIONS_DB_DATABASE
    cli --mariadb-probe
)
if AUTH_DB_DATABASE=OtherAuth cli --mariadb-apply; then
    echo "MariaDB applied a plan that differs from the established deployment." >&2
    exit 1
fi
cli --mariadb-stop
echo "MariaDB lifecycle, exact schema isolation, protected credentials and data persistence passed."
