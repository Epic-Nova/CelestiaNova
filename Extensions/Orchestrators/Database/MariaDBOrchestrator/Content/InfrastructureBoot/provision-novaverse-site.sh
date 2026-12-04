#!/bin/sh
set -eu
IFS= read -r site_password
case "$site_password" in *[!0-9a-f]*) exit 1 ;; esac
[ "${#site_password}" -eq 64 ]
{
    printf 'CREATE DATABASE IF NOT EXISTS NovaverseApp CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci;\n'
    printf "CREATE USER IF NOT EXISTS 'novaverse_site'@'%%' IDENTIFIED BY '%s';\n" "$site_password"
    printf "ALTER USER 'novaverse_site'@'%%' IDENTIFIED BY '%s';\n" "$site_password"
    printf "GRANT SELECT, INSERT, UPDATE, DELETE, CREATE, ALTER, INDEX, REFERENCES ON NovaverseApp.* TO 'novaverse_site'@'%%';\n"
} | MYSQL_PWD="$MARIADB_ROOT_PASSWORD" mariadb --protocol=socket --user=root --batch --silent
