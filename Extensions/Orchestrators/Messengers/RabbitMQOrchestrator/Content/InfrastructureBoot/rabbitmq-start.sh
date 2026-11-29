#!/bin/sh
set -eu
set -o pipefail

validate_name() {
    case $1 in
        ''|*[!A-Za-z0-9_.-]*) printf 'Invalid %s. Use letters, numbers, dots, underscores and hyphens.\n' "$2" >&2; exit 1 ;;
    esac
    if [ "${#1}" -gt 128 ]; then
        printf '%s exceeds 128 characters.\n' "$2" >&2
        exit 1
    fi
}

password_hash() {
    salt=$(mktemp)
    trap 'rm -f "$salt"' EXIT
    openssl rand 4 > "$salt"
    {
        cat "$salt"
        { cat "$salt"; printf '%s' "$1"; } | openssl dgst -sha256 -binary
    } | openssl base64 -A
}

regex_json_literal() {
    printf '%s' "$1" | sed 's/\./\\\\./g'
}

: "${RABBITMQ_VHOST:?Set RABBITMQ_VHOST}"
: "${RABBITMQ_USER:?Set RABBITMQ_USER}"
: "${RABBITMQ_PASSWORD:?Set RABBITMQ_PASSWORD}"
validate_name "$RABBITMQ_VHOST" RABBITMQ_VHOST
validate_name "$RABBITMQ_USER" RABBITMQ_USER
RABBITMQ_PUBLIC_SHARDS=${RABBITMQ_PUBLIC_SHARDS:-}
if [ "${#RABBITMQ_PUBLIC_SHARDS}" -gt 3647 ]; then
    printf 'Public Shard inbox list is too long.\n' >&2
    exit 1
fi
if [ "$RABBITMQ_USER" = guest ]; then
    printf 'RABBITMQ_USER must differ from the broker guest account.\n' >&2
    exit 1
fi

umask 077
directory=/tmp/infrastructureboot-rabbitmq
mkdir -p "$directory"
public_hash=$(password_hash "$RABBITMQ_PASSWORD")
private_user_definition=
private_permission=
private_topic_permission=
private_exchange=
private_queue=
private_binding=
public_queues=
public_bindings=
separator=
configured_shards=
shard_count=0

remaining=$RABBITMQ_PUBLIC_SHARDS
while [ -n "$remaining" ]; do
    shard=${remaining%%,*}
    case "$remaining" in
        *,) printf 'Empty public Shard identifier.\n' >&2; exit 1 ;;
        *,*) remaining=${remaining#*,} ;;
        *) remaining= ;;
    esac
    validate_name "$shard" RABBITMQ_PUBLIC_SHARDS
    case "$shard" in
        .*|*.|*..*) printf 'Invalid public Shard identifier.\n' >&2; exit 1 ;;
    esac
    case ",$configured_shards," in
        *,"$shard",*) printf 'Duplicate public Shard identifier.\n' >&2; exit 1 ;;
    esac
    shard_count=$((shard_count + 1))
    if [ "$shard_count" -gt 32 ]; then
        printf 'At most 32 public Shard inboxes may be declared.\n' >&2
        exit 1
    fi
    inbox="celestia.public.$shard"
    validate_name "$inbox" 'public inbox'
    configured_shards="$configured_shards,$shard"
    public_queues="$public_queues$separator$(printf '{"name":"%s","vhost":"%s","durable":true,"auto_delete":false,"arguments":{}}' "$inbox" "$RABBITMQ_VHOST")"
    public_bindings="$public_bindings$separator$(printf '{"source":"celestia.public","vhost":"%s","destination":"%s","destination_type":"queue","routing_key":"%s","arguments":{}}' "$RABBITMQ_VHOST" "$inbox" "$inbox")"
    separator=,
done

if [ -n "${RABBITMQ_PRIVATE_QUEUE:-}${RABBITMQ_PRIVATE_USER:-}${RABBITMQ_PRIVATE_PASSWORD:-}${RABBITMQ_PRIVATE_ROUTING_KEY:-}" ]; then
    : "${RABBITMQ_PRIVATE_QUEUE:?Set RABBITMQ_PRIVATE_QUEUE for the private broker topology}"
    : "${RABBITMQ_PRIVATE_USER:?Set RABBITMQ_PRIVATE_USER for the private broker topology}"
    : "${RABBITMQ_PRIVATE_PASSWORD:?Set RABBITMQ_PRIVATE_PASSWORD for the private broker topology}"
    RABBITMQ_PRIVATE_ROUTING_KEY=${RABBITMQ_PRIVATE_ROUTING_KEY:-$RABBITMQ_PRIVATE_QUEUE}
    validate_name "$RABBITMQ_PRIVATE_QUEUE" RABBITMQ_PRIVATE_QUEUE
    validate_name "$RABBITMQ_PRIVATE_USER" RABBITMQ_PRIVATE_USER
    validate_name "$RABBITMQ_PRIVATE_ROUTING_KEY" RABBITMQ_PRIVATE_ROUTING_KEY
    case "$RABBITMQ_PRIVATE_QUEUE:$RABBITMQ_PRIVATE_ROUTING_KEY" in
        celestia.private.?*:celestia.private.?*) ;;
        *) printf 'The private queue and routing key must start with celestia.private.\n' >&2; exit 1 ;;
    esac
    if [ "$RABBITMQ_PRIVATE_USER" = "$RABBITMQ_USER" ] || [ "$RABBITMQ_PRIVATE_USER" = guest ]; then
        printf 'RABBITMQ_PRIVATE_USER must be a distinct non-guest account.\n' >&2
        exit 1
    fi
    if [ "$RABBITMQ_PRIVATE_PASSWORD" = "$RABBITMQ_PASSWORD" ]; then
        printf 'Use distinct public and private broker passwords.\n' >&2
        exit 1
    fi

    hashed=$(password_hash "$RABBITMQ_PRIVATE_PASSWORD")
    queue_regex=$(regex_json_literal "$RABBITMQ_PRIVATE_QUEUE")
    key_regex=$(regex_json_literal "$RABBITMQ_PRIVATE_ROUTING_KEY")
    private_user_definition=$(cat <<EOF
,{"name":"$RABBITMQ_PRIVATE_USER","password_hash":"$hashed","hashing_algorithm":"rabbit_password_hashing_sha256","tags":[]}
EOF
)
    private_permission=$(cat <<EOF
,{"user":"$RABBITMQ_PRIVATE_USER","vhost":"$RABBITMQ_VHOST","configure":"^$","write":"^celestia\\\\.private$","read":"^$queue_regex$"}
EOF
)
    private_topic_permission=$(cat <<EOF
,{"user":"$RABBITMQ_PRIVATE_USER","vhost":"$RABBITMQ_VHOST","exchange":"celestia.private","write":"^$key_regex$","read":"^$"}
EOF
)
    private_exchange=$(cat <<EOF
,{"name":"celestia.private","vhost":"$RABBITMQ_VHOST","type":"topic","durable":true,"auto_delete":false,"internal":false,"arguments":{}}
EOF
)
    private_queue=$(cat <<EOF
$separator{"name":"$RABBITMQ_PRIVATE_QUEUE","vhost":"$RABBITMQ_VHOST","durable":true,"auto_delete":false,"arguments":{}}
EOF
)
    private_binding=$(cat <<EOF
$separator{"source":"celestia.private","vhost":"$RABBITMQ_VHOST","destination":"$RABBITMQ_PRIVATE_QUEUE","destination_type":"queue","routing_key":"$RABBITMQ_PRIVATE_ROUTING_KEY","arguments":{}}
EOF
)
fi

cat > "$directory/definitions.json" <<EOF
{
  "vhosts": [{"name":"$RABBITMQ_VHOST"}],
  "users": [{"name":"$RABBITMQ_USER","password_hash":"$public_hash","hashing_algorithm":"rabbit_password_hashing_sha256","tags":[]} $private_user_definition],
  "permissions": [
    {"user":"$RABBITMQ_USER","vhost":"$RABBITMQ_VHOST","configure":"^celestia\\\\.public\\\\.[A-Za-z0-9_-]+(?:\\\\.[A-Za-z0-9_-]+)*$","write":"^celestia\\\\.public(?:\\\\.[A-Za-z0-9_-]+)*$","read":"^celestia\\\\.public(?:\\\\.[A-Za-z0-9_-]+)*$"} $private_permission
  ],
  "topic_permissions": [
    {"user":"$RABBITMQ_USER","vhost":"$RABBITMQ_VHOST","exchange":"celestia.public","write":"^celestia\\\\.public\\\\.[A-Za-z0-9_-]+(?:\\\\.[A-Za-z0-9_-]+)*$","read":"^celestia\\\\.public\\\\.[A-Za-z0-9_.#*-]+$"} $private_topic_permission
  ],
  "exchanges": [
    {"name":"celestia.public","vhost":"$RABBITMQ_VHOST","type":"topic","durable":true,"auto_delete":false,"internal":false,"arguments":{}} $private_exchange
  ],
  "queues": [$public_queues$private_queue],
  "bindings": [$public_bindings$private_binding]
}
EOF
chown rabbitmq:rabbitmq "$directory" "$directory/definitions.json"

exec docker-entrypoint.sh rabbitmq-server
