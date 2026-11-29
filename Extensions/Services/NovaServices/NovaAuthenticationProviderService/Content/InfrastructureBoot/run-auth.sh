#!/bin/sh
set -eu

if [ "${CELESTIA_AUTH_REPLICA:-0}" = 1 ]; then
    exec supervisord -c /etc/auth-supervisord.conf
fi

php artisan migrate --force --no-interaction --database=AuthConnection \
    --path=database/migrations/AuthConnection
php artisan migrate --force --no-interaction --database=RestrictionsConnection \
    --path=database/migrations/RestrictionsConnection
php artisan infra:seed-auth --no-interaction
php artisan db:seed --force --no-interaction
php artisan infra:seed-portal-nova-id-client --no-interaction
if [ -n "${AUTH_PROVIDER_GATEWAY_TOKEN_FILE:-}" ]; then
    php artisan infra:seed-provider-mesh-clients --no-interaction
fi
if [ "${INFRA_DEV_SANDBOX:-}" = development ]; then
    php artisan infra:seed-dev-nova-id --no-interaction
    if [ -n "${INFRA_STORAGE_DASHBOARD_FILE:-}" ]; then
        php artisan nova:publish-storage-dashboard "$INFRA_STORAGE_DASHBOARD_FILE" --dev-profile-key="$INFRA_STORAGE_DEV_PROFILE_KEY_FILE" --no-interaction
    fi
fi
exec supervisord -c /etc/auth-supervisord.conf
