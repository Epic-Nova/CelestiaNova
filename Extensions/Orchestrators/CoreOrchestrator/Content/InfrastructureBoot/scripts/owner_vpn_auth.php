<?php

// Private CLI entrypoint. Uses the same credential, provider, and atomic
// revision change as Nova ID sign-in. No password, secret or grant output.
use App\Http\Middleware\ConfirmPublishedAuthOperation;
use App\Models\Authorisation\BannedAuthenticatable;
use App\Models\Authentication\AttachedAuthenticationProvider;
use App\Models\Authentication\IssuedToken;
use App\Services\Authentication\LoginFactorPolicy;
use App\Services\Authentication\NativeOperatorAccess;
use App\Services\Authentication\ProviderCredentialAttachments;
use App\Services\Authentication\ProviderVerificationClient;
use Illuminate\Contracts\Console\Kernel;
use Illuminate\Http\Request;

if (PHP_SAPI !== 'cli') {
    exit(1);
}
try {
    require 'vendor/autoload.php';
    $app = require 'bootstrap/app.php';
    $app->make(Kernel::class)->bootstrap();
    $request = json_decode(stream_get_contents(STDIN, 2049), true, 4, JSON_THROW_ON_ERROR);
    if ($request === ['command' => 'vpn.check']) {
        $totp = ProviderVerificationClient::TOTP;
        if (isset(config('authentication-providers.providers')[$totp])
            && app(LoginFactorPolicy::class)->canFollow(ProviderVerificationClient::PASSWORD, $totp)) {
            echo 'OK';
        }
        exit;
    }
    $id = $request['account'];
    $jti = $request['jti'];
    $role = 'com.epicnova.roles.network-administrator';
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
    if ($request['command'] === 'vpn.create') {
        $attachment = AttachedAuthenticationProvider::query()->where('AuthenticatableIdentifier', $id)
            ->where('ProviderState', 'Verified')->where('bIsPrimary', false)
            ->whereHas('authenticationProvider', fn ($provider) => $provider
                ->where('ProviderFriendlyIdentifier', ProviderVerificationClient::TOTP)
                ->where('ProviderState', 'PublicAvailable')->where('bCanUserLoginWithProvider', true))->sole();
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
        echo 'OK';
    }
} catch (Throwable) {
    exit(1);
}
