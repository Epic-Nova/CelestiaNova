#!/bin/sh
set -eu

if [ "${CELESTIA_AUTH_REPLICA:-0}" = 1 ]; then
    exec supervisord -c /etc/auth-supervisord.conf
fi

# Only the primary initializes Auth. The installer uses a separate migration
# history per connection and seeds the workload before publishing contracts.
php artisan infra:install-auth --with-profile --force --no-interaction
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
