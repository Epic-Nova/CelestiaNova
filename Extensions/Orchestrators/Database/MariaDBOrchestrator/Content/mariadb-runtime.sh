#!/bin/sh
set -eu

load_credentials() {
    secret_file=/run/secrets/celestia-mariadb.env
    [ -s "$secret_file" ] || exit 1
    length=$(wc -c < "$secret_file")
    [ "$length" -le 4096 ] &&
        [ "$(LC_ALL=C tr -d '\000' < "$secret_file" | wc -c)" -eq "$length" ] || exit 1

    root_password=
    app_password=
    while IFS= read -r entry || [ -n "$entry" ]; do
        case $entry in
            MARIADB_ROOT_PASSWORD=*)
                [ -z "$root_password" ] || exit 1
                root_password=${entry#*=}
                [ -n "$root_password" ] || exit 1
                ;;
            MARIADB_PASSWORD=*)
                [ -z "$app_password" ] || exit 1
                app_password=${entry#*=}
                [ -n "$app_password" ] || exit 1
                ;;
            *) exit 1 ;;
        esac
    done < "$secret_file"
    [ -n "$root_password" ] && [ -n "$app_password" ] && [ "$root_password" != "$app_password" ]
}

load_credentials
case ${1:-} in
    start)
        MARIADB_ROOT_PASSWORD=$root_password
        MARIADB_PASSWORD=$app_password
        export MARIADB_ROOT_PASSWORD MARIADB_PASSWORD
        exec docker-entrypoint.sh mariadbd
        ;;
    probe)
        healthcheck.sh --connect --innodb_initialized || exit 1
        for schema in "$MARIADB_DATABASE" "$AUTH_DB_DATABASE" "$RESTRICTIONS_DB_DATABASE"; do
            selected=$(MYSQL_PWD="$app_password" mariadb --no-defaults \
                --protocol=tcp --host=127.0.0.1 --connect-timeout=2 \
                --user="$MARIADB_USER" --database="$schema" \
                --batch --skip-column-names --execute='SELECT DATABASE()') || exit 1
            [ "$selected" = "$schema" ] || exit 1
        done
        ;;
    *) exit 2 ;;
esac
