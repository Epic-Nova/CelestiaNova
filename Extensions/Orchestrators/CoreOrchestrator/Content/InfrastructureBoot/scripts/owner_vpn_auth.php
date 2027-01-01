<?php

// Private CLI entrypoint. Uses the same credential, provider, and atomic
// revision change as Nova ID sign-in. No password, secret or grant output.
use App\Http\Middleware\ConfirmPublishedAuthOperation;
use App\Models\Authorisation\BannedAuthenticatable;
use App\Models\Authentication\Account;
use App\Models\Authentication\AttachedAuthenticationProvider;
use App\Models\Authentication\EmailIdentity;
use App\Models\Authentication\IssuedToken;
use App\Models\Authentication\Profile;
use App\Services\Authentication\LoginFactorPolicy;
use App\Services\Authentication\LoginProfileSelection;
use App\Services\Authentication\NativeOperatorAccess;
use App\Services\Authentication\NovaVerseTeam;
use App\Services\Authentication\PortalAccountAccess;
use App\Services\Authentication\ProviderCredentialAttachments;
use App\Services\Authentication\ProviderVerificationClient;
use App\Services\Identity\EmailAddressRegistry;
use Illuminate\Contracts\Console\Kernel;
use Illuminate\Http\Request;
use Illuminate\Support\Str;

// Resolve one existing Nova ID. No directory listing, invitations or role grants.
// The operator identity, authorization and TOTP always stay with the issuer.
function vpnRecipient(string $target): array
{
    if ($target === '' || strlen($target) > 254 || preg_match('/[\p{C}\s]/u', $target) !== 0) {
        throw new RuntimeException();
    }
    $registry = app(EmailAddressRegistry::class);
    $email = EmailIdentity::query()->where('bIsPrimary', true)->whereNotNull('VerifiedAt');
    if (Str::isUuid($target)) {
        $email->where('AuthenticatableIdentifier', strtolower($target));
    } else {
        $key = $registry->canonicalKey($target);
        if ($key === null) {
            throw new RuntimeException();
        }
        $email->where('CanonicalIdentityKey', $key);
    }
    $identity = $email->sole();
    $id = $identity->AuthenticatableIdentifier;
    $address = $identity->OriginalEmailAddress;
    if (! Str::isUuid($id) || ! is_string($address) || strlen($address) > 254
        || $registry->canonicalKey($address) !== $identity->CanonicalIdentityKey
        || ! Account::query()->whereNull('ClosedAt')->whereKey($id)
            ->whereHas('authenticatable', fn ($query) => $query->where('AuthenticatableType', 'Account'))->exists()
        || BannedAuthenticatable::blocksGlobalAccess($id)) {
        throw new RuntimeException();
    }
    $profile = Profile::query()->where('AccountIdentifier', $id)->where('ProfileStatus', 'Active')
        ->orderBy('ProfileIdentifier')->first();
    $name = $profile ? app(LoginProfileSelection::class)->displayName($profile) : '';
    $name = trim(preg_replace('/[\p{C}\s]+/u', ' ', $name));

    return ['id' => $id, 'email' => $address, 'name' => mb_strcut($name, 0, 96, 'UTF-8')];
}

function vpnAuthenticator(string $id)
{
    return AttachedAuthenticationProvider::query()->where('AuthenticatableIdentifier', $id)
        ->where('ProviderState', 'Verified')->where('bIsPrimary', false)
        ->whereHas('authenticationProvider', fn ($provider) => $provider
            ->where('ProviderFriendlyIdentifier', ProviderVerificationClient::TOTP)
            ->where('ProviderState', 'PublicAvailable')->where('bCanUserLoginWithProvider', true));
}

if (PHP_SAPI !== 'cli') {
    exit(1);
}
try {
    require 'vendor/autoload.php';
    $app = require 'bootstrap/app.php';
    $app->make(Kernel::class)->bootstrap();
    $request = json_decode(stream_get_contents(STDIN, 2049), true, 4, JSON_THROW_ON_ERROR);
    $role = 'com.epicnova.roles.network-administrator';
    if ($request['command'] === 'vpn.check') {
        $totp = ProviderVerificationClient::TOTP;
        if (isset(config('authentication-providers.providers')[$totp])
            && app(LoginFactorPolicy::class)->canFollow(ProviderVerificationClient::PASSWORD, $totp)) {
            $id = $request['account'];
            $owner = Account::query()->whereNull('ClosedAt')->find($id);
            if ($owner === null || BannedAuthenticatable::blocksGlobalAccess($id)
                || ! in_array($role, app(PortalAccountAccess::class)->privileges($owner->authenticatable)['Roles'], true)) {
                echo 'DENIED';
            } else {
                echo vpnAuthenticator($id)->count() === 1 ? 'OK' : 'ENROLL';
            }
        }
        exit;
    }
    $id = $request['account'];
    if ($request['command'] === 'vpn.pickup') {
        $issuer = Account::query()->whereNull('ClosedAt')->find($id);
        $client = config('services.novaverse_registration_client');
        if (! $issuer || ! is_string($client) || $client === '' || BannedAuthenticatable::blocksGlobalAccess($id)
            || ! in_array($role, app(PortalAccountAccess::class)->privileges($issuer->authenticatable)['Roles'], true)) {
            exit(1);
        }
        $grant = NovaVerseTeam::check($client, $request['ticket'], $request['subject']);
        if ($grant['dashboard'] && $grant['download'] && $grant['recent']) {
            echo 'OK';
        }
        exit;
    }
    $jti = $request['jti'];
    $token = IssuedToken::query()->where('TokenState', 'Active')->where('TokenType', 'Access')
        ->where('IssuedToAuthenticatable', $id)->whereNull('IssuedRefreshTokenJTI')->findOrFail($jti);
    $claims = json_decode($token->TokenPayload, true, 16, JSON_THROW_ON_ERROR);
    // Reuse the Auth service's live operator validation, including the
    // profile, expiry, published route, current role and token's original scope.
    $route = Request::create('/api/v1/authentication/validate', 'POST');
    $route->headers->set(ConfirmPublishedAuthOperation::HEADER, 'authentication.validate');
    $route->setRouteResolver(fn () => app('router')->getRoutes()->match($route));
    $current = app(NativeOperatorAccess::class)->verify($claims, $token, $route);
    if ($claims['jti'] !== $jti || BannedAuthenticatable::blocksGlobalAccess($id)
        || ! in_array($role, $current['Roles'], true)) {
        exit(1);
    }
    $reply = 'OK';
    if (in_array($request['command'], ['vpn.create', 'vpn.reserve', 'vpn.collect'], true)) {
        if (isset($request['target'])) {
            $recipient = vpnRecipient($request['target']);
            if ($request['command'] === 'vpn.reserve') {
                $owner = Account::query()->findOrFail($recipient['id']);
                $grants = app(PortalAccountAccess::class)->privileges($owner->authenticatable)['Permissions'];
                if (! in_array(NovaVerseTeam::DASHBOARD, $grants, true)
                    || ! in_array(NovaVerseTeam::DOWNLOAD, $grants, true)) {
                    exit(1);
                }
            }
            $reply = json_encode($recipient, JSON_THROW_ON_ERROR | JSON_UNESCAPED_UNICODE);
        }
        $attachment = vpnAuthenticator($id)->sole();
        $store = app(ProviderCredentialAttachments::class);
        $credential = $store->read($attachment);
        if ($credential === null || ! preg_match('/\A[0-9]{6}\z/', $request['otp'])) {
            exit(1);
        }
        $decision = app(ProviderVerificationClient::class)->verifyCredential(
            ProviderVerificationClient::TOTP, $credential['document'], ['code' => $request['otp']]
        );
        if (! $decision['verified'] || $decision['replacement_document'] === null
            || ! $store->replace($attachment, $credential['revision'], $decision['replacement_document'])) {
            exit(1);
        }
    } elseif ($request['command'] !== 'vpn.revoke') {
        exit(1);
    }
    if ($claims['exp'] > time() && $token->fresh()?->TokenState === 'Active') {
        echo $reply;
    }
} catch (Throwable) {
    exit(1);
}
