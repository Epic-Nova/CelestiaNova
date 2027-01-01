#!/bin/sh
set -eu
umask 077

mkdir -p /srv/auth/storage/framework/cache/data /srv/auth/storage/framework/sessions \
    /srv/auth/storage/framework/views /srv/auth/storage/logs /run/auth

# The owner runtime supplies only the public CA. Keep the system bundle intact.
if [ -f /run/secrets/owner-ca.pem ]; then
    cat /etc/ssl/certs/ca-certificates.crt /run/secrets/owner-ca.pem >/run/auth/owner-bundle.pem
    chmod 0644 /run/auth/owner-bundle.pem
    printf '%s\n' 'openssl.cafile=/run/auth/owner-bundle.pem' 'curl.cainfo=/run/auth/owner-bundle.pem' > /usr/local/etc/php/conf.d/owner-tls.ini
    chmod 0644 /usr/local/etc/php/conf.d/owner-tls.ini
fi

cp /run/secrets/infra_auth_jwk /run/auth/auth-jwk.json
cp /run/secrets/infra_keyforge_authority /run/auth/authority.token
cp /run/secrets/infra_auth_profile /run/auth/profile.pem
if [ -n "${INFRA_BOOT_STORAGE_PROFILE_KEY_FILE:-}" ]; then
    install -m 0600 /run/secrets/infra_storage_profile /run/auth/storage-profile.pem
    install -m 0600 /run/secrets/oauth-grant-resources.json /run/auth/oauth-grant-resources.json
fi
if [ -n "${INFRA_SYNTHETIC_PROBE_CLIENT_ID_FILE:-}" ]; then
    install -m 0600 /run/secrets/synthetic-probe.id /run/auth/synthetic-probe.id
    install -m 0600 /run/secrets/synthetic-probe.token /run/auth/synthetic-probe.token
    if [ "${CELESTIA_STATUS_REPORTER:-0}" = 1 ]; then
        install -d -m 0700 /run/auth/supervisord
        install -m 0600 /run/secrets/auth-status-reporter /run/auth/status-reporter-token
        install -m 0600 /etc/auth-status-reporter.conf /run/auth/supervisord/status-reporter.conf
    fi
fi
cp /run/secrets/infra_workload_verifier /run/auth/workload-verifier.token
if [ -n "${INFRA_CDN_VERIFIER_TOKEN_FILE:-}" ]; then
    install -m 0600 /run/secrets/infra_cdn_verifier "$INFRA_CDN_VERIFIER_TOKEN_FILE"
fi
if [ -n "${INFRA_STORAGE_DASHBOARD_FILE:-}" ]; then
    install -m 0600 /run/storage-input/dashboard.json "$INFRA_STORAGE_DASHBOARD_FILE"
    install -m 0600 /run/storage-input/profile.pem "$INFRA_STORAGE_DEV_PROFILE_KEY_FILE"
    install -m 0600 /run/storage-input/catalog.token "$INFRA_STORAGE_CATALOG_TOKEN_FILE"
fi
if [ -n "${AUTH_PROVIDER_GATEWAY_TOKEN_FILE:-}" ]; then
    install -m 0600 /run/provider-input/auth-gateway.token "$AUTH_PROVIDER_GATEWAY_TOKEN_FILE"
    for name in mesh-reader-id mesh-reader-secret mesh-writer-id mesh-writer-secret; do
        install -m 0600 "/run/provider-input/$name" "/run/auth/$name"
    done
fi
if [ -n "${AUTH_PROVIDER_CONTRACT_MANIFEST_FILE:-}" ]; then
    install -m 0600 /run/provider-input/provider-contracts.json "$AUTH_PROVIDER_CONTRACT_MANIFEST_FILE"
fi
if [ "${AUTH_PASSWORD_RECOVERY_ENABLED:-false}" = true ]; then
    install -m 0600 /run/secrets/dev-password-reset-callbacks "$AUTH_PASSWORD_RESET_CALLBACKS_FILE"
    install -d -m 0700 /run/auth/supervisord
    install -m 0600 /etc/auth-recovery-worker.conf /run/auth/supervisord/recovery.conf
fi
if [ "${CELESTIA_AUTH_REPLICA:-0}" != 1 ] && [ "${INFRA_DEV_SANDBOX:-}" = development ] && [ -f /run/secrets/dev-auth-status-reporter ]; then
    install -d -m 0700 /run/auth/supervisord
    install -m 0600 /run/secrets/dev-auth-status-reporter /run/auth/status-reporter-token
    install -m 0600 /etc/auth-status-reporter.conf /run/auth/supervisord/status-reporter.conf
fi
cp /run/secrets/infra_portal_client_id /run/auth/portal-client-id
cp /run/secrets/infra_portal_client_secret /run/auth/portal-client-secret
chmod 0600 /run/auth/auth-jwk.json /run/auth/authority.token /run/auth/profile.pem /run/auth/workload-verifier.token \
    /run/auth/portal-client-id /run/auth/portal-client-secret
chown -R www-data:www-data /run/auth /srv/auth/storage

exec su-exec www-data:www-data /usr/local/bin/run-auth
