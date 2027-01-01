<?php

declare(strict_types=1);

// Like PasswordProvider, this returns an opaque credential.v1 document. No
// network listener, user directory, database, application key or password.
const PROVIDER = 'com.epicnova.authentication_provider.registration_code';
const LIFETIME = 1800;
const ATTEMPTS = 5;

function performAction(string $action, #[SensitiveParameter] array $fields): array
{
    $binding = $fields['binding'] ?? null;
    if (!is_string($binding) || !preg_match('/\A[a-f0-9]{64}\z/', $binding)) {
        throw new InvalidArgumentException();
    }

    if ($action === 'registration.issue' && count($fields) === 1) {
        $code = sprintf('%010d', random_int(0, 9999999999));
        $expires = time() + LIFETIME;
        // Prehash the bound input to stay below bcrypt's byte limit.
        $hash = password_hash(hash('sha256', "$binding|$expires|$code"), PASSWORD_BCRYPT, ['cost' => 12]);
        $document = json_encode(['version' => 1, 'expires' => $expires, 'hash' => $hash], JSON_THROW_ON_ERROR);
        return ['code' => $code, 'expires_at' => $expires, 'attempts' => ATTEMPTS, 'replacement_document' => $document];
    }

    if ($action !== 'credential.verify' || count($fields) !== 4
        || ($fields['contract_version'] ?? null) !== 'credential.v1'
        || !is_string($fields['credential_document'] ?? null) || strlen($fields['credential_document']) > 1024
        || !is_string($fields['code'] ?? null)) {
        throw new InvalidArgumentException();
    }

    $doc = json_decode($fields['credential_document'], true, 4, JSON_THROW_ON_ERROR);
    $expires = $doc['expires'] ?? null;
    $hash = $doc['hash'] ?? null;
    $verified = ($doc['version'] ?? null) === 1 && count($doc) === 3
        && is_int($expires) && $expires > time() && $expires <= time() + LIFETIME
        && is_string($hash) && preg_match('~\A\$2y\$12\$[./A-Za-z0-9]{53}\z~', $hash)
        && preg_match('/\A[0-9]{10}\z/', $fields['code'])
        && password_verify(hash('sha256', "$binding|$expires|".$fields['code']), $hash)
        && $expires > time();

    return ['verified' => $verified, 'replacement_document' => null];
}

if (PHP_SAPI !== 'cli' || $argc !== 1) {
    exit(1);
}
try {
    $packet = json_decode(stream_get_contents(STDIN, 4097), true, 5, JSON_THROW_ON_ERROR);
    if (($packet['provider_id'] ?? null) !== PROVIDER || count($packet) !== 3) {
        throw new InvalidArgumentException();
    }
    echo json_encode(performAction($packet['action'], $packet['fields']), JSON_THROW_ON_ERROR);
} catch (Throwable) {
    exit(1);
}
