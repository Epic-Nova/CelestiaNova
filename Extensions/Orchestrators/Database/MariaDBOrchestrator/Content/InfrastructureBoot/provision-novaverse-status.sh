#!/bin/sh
set -eu
IFS= read -r status_password
case "$status_password" in *[!0-9a-f]*) exit 1 ;; esac
[ "${#status_password}" -eq 64 ]
{
    printf 'CREATE DATABASE IF NOT EXISTS NovaverseStatus CHARACTER SET utf8mb4 COLLATE utf8mb4_bin;\n'
    printf "CREATE USER IF NOT EXISTS 'novaverse_status'@'%%' IDENTIFIED BY '%s';\n" "$status_password"
    printf "ALTER USER 'novaverse_status'@'%%' IDENTIFIED BY '%s';\n" "$status_password"
    printf "GRANT SELECT, INSERT, UPDATE, DELETE, CREATE, ALTER, INDEX ON NovaverseStatus.* TO 'novaverse_status'@'%%';\n"
} | MYSQL_PWD="$MARIADB_ROOT_PASSWORD" mariadb --protocol=socket --user=root --batch --silent
