<?php

declare(strict_types=1);

use App\Services\Authentication\ProviderVerificationClient;
use App\Services\Authentication\ProviderVerificationUnavailable;
use Illuminate\Contracts\Console\Kernel;

require '/srv/auth/vendor/autoload.php';
$app = require '/srv/auth/bootstrap/app.php';
$app->make(Kernel::class)->bootstrap();
$provider = $app->make(ProviderVerificationClient::class);

$fixture = config('authentication-providers.development_credential_file');
$passwordDocument = is_string($fixture) && is_file($fixture) ? file_get_contents($fixture, length: 1025) : false;
if (! is_string($passwordDocument) || strlen($passwordDocument) > 1024) {
    fwrite(STDERR, "The Password Provider development fixture is unavailable.\n");
    exit(1);
}

// RFC 6238 test material. This secret is unrelated to any enrolled identity.
$testSecret = '12345678901234567890';
$testSecretBase32 = 'GEZDGNBVGY3TQOJQGEZDGNBVGY3TQOJQ';
$totpDocument = json_encode([
    'version' => 1, 'secret' => $testSecretBase32, 'last_accepted_timestep' => null,
], JSON_THROW_ON_ERROR);
$deadline = hrtime(true) + 30_000_000_000;
$pending = ['password' => true, 'totp' => true];

do {
    foreach (array_keys($pending) as $kind) {
        try {
            if ($kind === 'password') {
                $decision = $provider->verifyCredential(ProviderVerificationClient::PASSWORD, $passwordDocument, ['password' => 'None']);
                $verified = $decision['verified'] && $decision['replacement_document'] === null;
            } else {
                $timestep = intdiv(time(), 30);
                $digest = hash_hmac('sha1', pack('J', $timestep), $testSecret, true);
                $offset = ord($digest[19]) & 0x0f;
                $code = (unpack('N', $digest, $offset)[1] & 0x7fff_ffff) % 1_000_000;
                $fields = ['code' => sprintf('%06d', $code)];
                $accepted = $provider->verifyCredential(ProviderVerificationClient::TOTP, $totpDocument, $fields);
                $replacement = $accepted['replacement_document'];
                $verified = $accepted['verified'] && $replacement !== null
                    && ! $provider->verifyCredential(ProviderVerificationClient::TOTP, $replacement, $fields)['verified'];
            }
        } catch (ProviderVerificationUnavailable) {
            continue;
        }

        if (! $verified) {
            fwrite(STDERR, "Hosted Dev {$kind} provider rejected its readiness test.\n");
            exit(1);
        }

        unset($pending[$kind]);
    }
    if ($pending === []) {
        echo "Hosted Dev Password and TOTP providers are ready.\n";
        exit(0);
    }
    sleep(1);
} while (hrtime(true) < $deadline);

fwrite(STDERR, 'Hosted Dev providers unavailable: '.implode(', ', array_keys($pending)).".\n");
exit(1);
