#!/bin/sh
set -eu

read_password() {
    if [ -n "${REDIS_PASSWORD_FILE:-}" ]; then
        {
            IFS= read -r record
            case "$record" in
                REDIS_PASSWORD=?*) password=${record#REDIS_PASSWORD=} ;;
                *) exit 1 ;;
            esac
            extra=
            if IFS= read -r extra || [ -n "$extra" ]; then exit 1; fi
        } < "$REDIS_PASSWORD_FILE"
    else
        password=${REDIS_PASSWORD:?Set REDIS_PASSWORD}
    fi
}

read_password
unset REDIS_PASSWORD REDISCLI_AUTH

if [ "${1:-}" = probe ]; then
    unauthenticated=$(timeout 3 redis-cli --raw PING)
    case "$unauthenticated" in NOAUTH\ *) ;; *) exit 1 ;; esac
    [ "$(REDISCLI_AUTH=$password timeout 3 redis-cli -e --raw PING)" = PONG ]
    persistence=$(REDISCLI_AUTH=$password timeout 3 redis-cli -e --raw INFO persistence | tr -d '\r')
    printf '%s\n' "$persistence" | grep -Fxq 'aof_enabled:1'
    printf '%s\n' "$persistence" | grep -Fxq 'aof_last_write_status:ok'
    exit 0
fi

umask 077
directory=$(mktemp -d /tmp/celestia-redis.XXXXXXXX)
acl="$directory/users.acl"
password_hash=$(printf '%s' "$password" | sha256sum | cut -d ' ' -f 1)
printf 'user default on #%s ~* &* +@all -config -shutdown -module -debug -acl -replicaof -slaveof -cluster\n' "$password_hash" > "$acl"
if [ -n "${REDIS_STATUS_PASSWORD_FILE:-}" ]; then
    IFS= read -r status_password < "$REDIS_STATUS_PASSWORD_FILE"
    case "$status_password" in *[!0-9a-f]*) exit 1 ;; esac
    [ "${#status_password}" -eq 64 ]
    status_hash=$(printf '%s' "$status_password" | sha256sum | cut -d ' ' -f 1)
    printf 'user novaverse_status on #%s ~novaverse-status:* -@all +get +set +setex +del +select +ping +client|setinfo\n' "$status_hash" >> "$acl"
    unset status_password status_hash
fi
chown redis:redis "$directory" "$acl"

exec docker-entrypoint.sh redis-server --appendonly yes --aclfile "$acl" "$@"
