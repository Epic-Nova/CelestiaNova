#!/bin/sh

infrastructure_validate_db_identifier() {
    case $1 in
        ''|*[!A-Za-z0-9_]*) printf 'Invalid %s. Use letters, numbers and underscores.\n' "$2" >&2; exit 1 ;;
    esac
    if [ "${#1}" -gt "$3" ]; then
        printf '%s exceeds its length limit.\n' "$2" >&2
        exit 1
    fi
}

(
    set -eu
    infrastructure_validate_db_identifier "$MARIADB_USER" MARIADB_USER 32
    if [ "$MARIADB_USER" = root ]; then
        printf 'MARIADB_USER must be a non-root account.\n' >&2
        exit 1
    fi

    for database in "$MARIADB_DATABASE" "$AUTH_DB_DATABASE" "$RESTRICTIONS_DB_DATABASE"; do
        infrastructure_validate_db_identifier "$database" 'database name' 64
    done

    {
        for database in "$MARIADB_DATABASE" "$AUTH_DB_DATABASE" "$RESTRICTIONS_DB_DATABASE"; do
            grant_database=$(printf '%s' "$database" | sed 's/_/\\_/g')
            printf 'CREATE DATABASE IF NOT EXISTS `%s` CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci;\n' "$database"
            printf "GRANT ALL PRIVILEGES ON \`%s\`.* TO '%s'@'%%';\n" "$grant_database" "$MARIADB_USER"
        done
    } | MYSQL_PWD="$MARIADB_ROOT_PASSWORD" mariadb --protocol=socket --user=root
)
