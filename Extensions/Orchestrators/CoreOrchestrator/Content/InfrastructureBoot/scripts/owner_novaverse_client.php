<?php

// Sent to the installed Auth container's console kernel through owner SSH.
// Only a status word leaves this process. No secret goes on a command line.
use App\Models\Authentication\Authenticatable;
use App\Models\Authentication\OAuthClient;
use Illuminate\Contracts\Console\Kernel;
use Illuminate\Support\Facades\DB;
use Illuminate\Support\Facades\Hash;
use Illuminate\Support\Str;

try {
    require 'vendor/autoload.php';
    $app = require 'bootstrap/app.php';
    $app->make(Kernel::class)->bootstrap();
    $input = json_decode(stream_get_contents(STDIN, 256), true, 3, JSON_THROW_ON_ERROR);
    $id = $input['id'];
    $secret = $input['secret'];
    if (! Str::isUuid($id) || ! preg_match('/\A[A-Za-z0-9_-]{43}\z/', $secret)
        || config('services.novaverse_inbox_clients') !== [$id]
        || in_array($id, config('authentication-providers.account_settings.client_ids', []), true)) {
        exit(1);
    }

    echo DB::connection('AuthConnection')->transaction(function () use ($id, $secret, $input): string {
        $name = 'Epic Nova NovaVerse';
        $identity = Authenticatable::withTrashed()->whereKey($id);
        $client = OAuthClient::query()->whereKey($id);
        if ($input['apply'] === true) {
            $identity->lockForUpdate();
            $client->lockForUpdate();
        }
        $identity = $identity->first();
        $client = $client->first();
        if ($client !== null) {
            if ($identity?->AuthenticatableType !== 'Application' || $identity->trashed()
                || $identity->ApplicationOwnerAccountIdentifier !== null || $client->ApplicationIdentity !== null
                || $client->DeveloperOwnerId !== null
                || $client->getKey() !== $id || $client->ClientName !== $name || ! $client->IsActive
                || $client->AllowedScopes !== [] || $client->AllowedAudiences !== []
                || (int) $client->AccessTokenTtlSeconds !== 60 || ! Hash::check($secret, $client->ClientSecretHash)) {
                throw new RuntimeException();
            }

            return 'ready';
        }

        if ($identity !== null || OAuthClient::query()->where('ClientName', $name)->exists()) {
            throw new RuntimeException();
        }
        if ($input['apply'] !== true) {
            return 'missing';
        }

        Authenticatable::query()->create([
            'AuthenticatableIdentifier' => $id,
            'AuthenticatableType' => 'Application',
        ]);
        OAuthClient::query()->create([
            'OAuthClientIdentifier' => $id,
            'ApplicationIdentity' => null,
            'ClientName' => $name,
            'ClientSecretHash' => Hash::make($secret),
            'AllowedScopes' => [],
            'AllowedAudiences' => [],
            'AccessTokenTtlSeconds' => 60,
            'IsActive' => true,
        ]);

        return 'ready';
    });
} catch (Throwable) {
    exit(1);
}
