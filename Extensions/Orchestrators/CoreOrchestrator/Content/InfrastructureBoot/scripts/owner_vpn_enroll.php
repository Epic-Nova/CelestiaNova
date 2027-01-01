<?php

// This entrypoint is sent only through the pinned owner SSH connection. The
// server selects the reserved owner UUID. No enrollment operation on VPN IPC.
use App\Models\Authentication\Account;
use App\Models\Authorisation\BannedAuthenticatable;
use App\Services\Authentication\AccountTotpEnrollment;
use App\Services\Authentication\PortalAccountAccess;
use App\Services\Authentication\ProviderCredentialAttachments;
use App\Services\Authentication\ProviderVerificationClient;
use Illuminate\Contracts\Console\Kernel;

try {
    require 'vendor/autoload.php';
    $app = require 'bootstrap/app.php';
    $app->make(Kernel::class)->bootstrap();
    // Enable enrollment for this administrator CLI invocation only. The web
    // account-settings grant and its client allowlist remain unchanged.
    config(['authentication-providers.account_settings.totp_enrollment_enabled' => true]);
    $owner = Account::query()->whereNull('ClosedAt')->findOrFail($argv[1]);
    if (BannedAuthenticatable::blocksGlobalAccess($owner->getKey())
        || ! in_array('com.epicnova.roles.network-administrator',
            app(PortalAccountAccess::class)->privileges($owner->authenticatable)['Roles'], true)) {
        exit(1);
    }
    $password = $owner->attachedAuthenticationProviders()->where('ProviderState', 'Verified')
        ->whereHas('authenticationProvider', fn ($p) => $p
            ->where('ProviderFriendlyIdentifier', ProviderVerificationClient::PASSWORD))->sole();
    $credential = app(ProviderCredentialAttachments::class)->read($password);
    $session = ['account' => $owner, 'client' => 'owner-ssh', 'digest' => bin2hex(random_bytes(32)),
        'expires' => time() + 300, 'credentialRevision' => $credential['revision']];
    $enrollment = app(AccountTotpEnrollment::class);
    $totp = ProviderVerificationClient::TOTP;
    $pending = $enrollment->start($session, $totp, json_decode(fgets(STDIN, 4096), true, 2, JSON_THROW_ON_ERROR));
    echo json_encode($pending['qr'], JSON_THROW_ON_ERROR)."\n";
    flush();
    $code = trim(fgets(STDIN, 10));
    if (! preg_match('/\A[0-9]{6}\z/', $code)) {
        exit(1);
    }
    $enrollment->confirm($session, $totp, $pending['ticket'], $code);
    echo "OK\n";
} catch (Throwable) {
    exit(1);
}
