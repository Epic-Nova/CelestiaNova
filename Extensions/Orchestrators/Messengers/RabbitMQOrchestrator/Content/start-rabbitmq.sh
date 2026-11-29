#!/bin/sh
set -eu
set -o pipefail
umask 077

public_password=
private_password=
while IFS= read -r line; do
    case $line in
        RABBITMQ_PASSWORD=*) public_password=${line#*=} ;;
        RABBITMQ_PRIVATE_PASSWORD=*) private_password=${line#*=} ;;
        *) printf 'Unexpected RabbitMQ credential entry.\n' >&2; exit 1 ;;
    esac
done < /opt/celestia-rabbitmq/secrets/.env

test -n "$public_password"
definition=/opt/celestia-rabbitmq/definitions.template.json
directory=/tmp/celestia-rabbitmq
mkdir -p "$directory"

password_hash() {
    openssl rand -out "$directory/salt" 4
    {
        cat "$directory/salt"
        { cat "$directory/salt"; printf '%s' "$1"; } | openssl dgst -sha256 -binary
    } | openssl base64 -A
    rm -f "$directory/salt"
}

public_hash=$(password_hash "$public_password")
if grep -q '@PRIVATE_HASH@' "$definition"; then
    if [ -z "$private_password" ] || [ "$private_password" = "$public_password" ]; then
        printf 'RabbitMQ requires a distinct private principal password.\n' >&2
        exit 1
    fi
    private_hash=$(password_hash "$private_password")
    sed -e "s|@PUBLIC_HASH@|$public_hash|" -e "s|@PRIVATE_HASH@|$private_hash|" \
        "$definition" > "$directory/definitions.json"
else
    sed -e "s|@PUBLIC_HASH@|$public_hash|" "$definition" > "$directory/definitions.json"
fi

chown rabbitmq:rabbitmq "$directory" "$directory/definitions.json"
exec docker-entrypoint.sh rabbitmq-server
