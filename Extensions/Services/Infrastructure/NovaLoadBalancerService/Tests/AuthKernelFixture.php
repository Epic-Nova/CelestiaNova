<?php

use App\Models\Authentication\Account;
use App\Models\Authentication\Authenticatable;
use App\Models\Authentication\Server;
use App\Models\Authorisation\AuthenticatablePermissionReference;
use App\Models\Authorisation\AuthenticatableRoleReference;
use App\Models\Authorisation\Permission;
use App\Models\Authorisation\Role;
use App\Models\Authorisation\RoleScopeReference;
use App\Models\Authorisation\Scope;
use App\Models\Authorisation\Shard;
use App\Services\Authentication\RefreshSession;
use App\Services\EndpointSchemaPublication;
use App\Traits\IssuedTokenTrait;
use App\Traits\LoginTokenTrait;
use Illuminate\Contracts\Http\Kernel;
use Illuminate\Database\Schema\Blueprint;
use Illuminate\Http\Request;
use Illuminate\Support\Facades\DB;
use Illuminate\Support\Facades\Schema;
use Illuminate\Support\Str;
use Jose\Component\KeyManagement\JWKFactory;

// CLI only. The caller creates a private test directory, a Redis Unix
// socket and fresh framework caches. Never load a provisioned application.
if (PHP_SAPI !== 'cli' || getenv('APP_ENV') !== 'testing' ||
    ! getenv('NOVA_FIXTURE_DIR') || ! is_dir(getenv('NOVA_FIXTURE_DIR')) ||
    getenv('DB_DATABASE') !== ':memory:' || ! getenv('APP_CONFIG_CACHE')) {
    exit(2);
}
define('LARAVEL_START', microtime(true));
require getcwd().'/vendor/autoload.php';
$app = require getcwd().'/bootstrap/app.php';
$app->useEnvironmentPath(getenv('NOVA_FIXTURE_DIR'));
$app->instance('request', Request::create('/'));
$kernel = $app->make(Kernel::class);
$kernel->bootstrap();
$dir = getenv('NOVA_FIXTURE_DIR');
$authority = Str::random(43);
file_put_contents($dir.'/authority', $authority."\n");
config([
    'infrastructure.workload_verifier_token_file' => $dir.'/authority',
    'database.redis.client' => 'predis',
    'database.redis.cache' => ['scheme' => 'unix', 'path' => $dir.'/redis.sock'],
]);
$database = [
    'driver' => 'sqlite', 'database' => ':memory:', 'foreign_key_constraints' => true,
];
config([
    'database.default' => 'AuthConnection',
    'database.connections.AuthConnection' => $database,
    'database.connections.RestrictionsConnection' => $database,
    'auth.jwk' => JWKFactory::createRSAKey(2048, ['alg' => 'PS512', 'use' => 'sig', 'kid' => 'deployment-test'])->all(),
]);
foreach (['AuthConnection', 'RestrictionsConnection'] as $name) {
    DB::purge($name);
    if (DB::connection($name)->getDriverName() !== 'sqlite' || DB::connection($name)->getDatabaseName() !== ':memory:') {
        throw new RuntimeException('An isolated test database is required.');
    }
}
foreach ([
    '2026_05_18_230606_create_authenticatable_table.php', '2026_05_18_230608_create_accounts_table.php',
    '2026_05_18_230609_create_profiles_table.php', '2026_05_18_230621_create_issued_tokens_table.php',
] as $file) {
    (require database_path('migrations/AuthConnection/'.$file))->up();
}
DB::usingConnection('RestrictionsConnection', function (): void {
    foreach (glob(database_path('migrations/RestrictionsConnection/2026_05_18_2306[45][0-5]_*.php')) as $migration) {
        (require $migration)->up();
    }
    foreach (glob(database_path('migrations/RestrictionsConnection/2026_05_18_23064[6-9]_*.php')) as $migration) {
        (require $migration)->up();
    }
    foreach (glob(database_path('migrations/RestrictionsConnection/2026_05_18_23065[78]*_table.php')) as $migration) {
        (require $migration)->up();
    }
});

function gatewayAccount(): array
{
    $id = (string) Str::uuid();
    $identity = Authenticatable::query()->create(['AuthenticatableIdentifier' => $id, 'AuthenticatableType' => 'Account']);
    Account::query()->create(['AccountIdentifier' => $id, 'Region' => 'Europe']);
    $role = 'com.epicnova.role.tester';
    $scope = 'com.epicnova.scope.deployments';
    $shard = 'com.epicnova.shard.core';
    Role::query()->create(['RoleIdentifier' => $role]);
    Shard::query()->create(['ShardIdentifier' => $shard, 'ShardPublicKey' => 'test']);
    Scope::query()->create(['ScopeIdentifier' => $scope, 'ScopeShard' => $shard]);
    RoleScopeReference::query()->create([
        'RoleScopeReferenceIdentifier' => (string) Str::ulid(), 'RoleIdentifier' => $role, 'ScopeIdentifier' => $scope,
    ]);
    AuthenticatableRoleReference::query()->create([
        'AuthenticatableRoleReferenceIdentifier' => (string) Str::ulid(), 'RoleIdentifier' => $role, 'AuthenticatableIdentifier' => $id,
    ]);
    foreach (['deployments.gateway_bypass', 'environments.development', 'deployments.testing', 'deployments.release', 'deployment.approved'] as $name) {
        $permission = 'com.epicnova.permissions.'.$name;
        Permission::query()->create(['PermissionIdentifier' => $permission]);
        AuthenticatablePermissionReference::query()->create([
            'AuthenticatablePermissionReferenceIdentifier' => (string) Str::ulid(),
            'AuthenticatableIdentifier' => $id,
            'PermissionIdentifier' => $permission,
        ]);
    }

    config([
        'infrastructure.gateway_access.environment.development.Roles' => [$role],
        'infrastructure.gateway_access.deployment.testing.Permissions' => ['com.epicnova.permissions.deployment.approved'],
    ]);
    $issuer = new class
    {
        use IssuedTokenTrait, LoginTokenTrait;
    };
    $grants = RefreshSession::privileges($identity);
    $session = $issuer->generateTokenPair($grants['aud'], $grants['Scopes'], $grants['Permissions'], $grants['Roles'],
        ['authenticatable_id:'.$id, 'account_id:'.$id], 900);

    return [$session, ['environment' => 'development', 'deployment' => 'testing', 'shard' => $shard], $id];
}

[$parent, $target] = gatewayAccount();
Schema::connection('AuthConnection')->create('AttachableData', function (Blueprint $table): void {
    $table->string('AttachableDataName', 64)->primary();
    $table->string('AttachableDataCategory')->nullable();
    $table->string('AttachableDataDescription')->nullable();
    $table->string('AttachableForType');
    $table->string('AttachmentPossibility')->default('InSettings');
    $table->string('AccessType')->default('NeedsAuthentication');
    $table->boolean('bCanHaveMultiple')->default(true);
    $table->integer('MaxAllowedCharacters')->default(128);
});
foreach ([
    '2026_05_18_230616_create_attached_data_table.php',
    '2026_07_23_000001_create_oauth_clients_table.php',
    '2026_07_23_000004_add_endpoint_discovery_to_attachable_data.php',
    '2026_07_23_000006_add_application_endpoint_schema_attachable.php',
    '2026_11_29_160000_create_published_auth_contracts.php',
] as $file) {
    (require database_path('migrations/AuthConnection/'.$file))->up();
}
DB::usingConnection('RestrictionsConnection', function (): void {
    (require database_path('migrations/RestrictionsConnection/2026_11_02_184815_add_public_route_prefix_to_shards.php'))->up();
});

$authId = (string) Str::uuid();
Authenticatable::query()->create(['AuthenticatableIdentifier' => $authId, 'AuthenticatableType' => 'Application']);
$server = Server::unguarded(fn () => Server::query()->create([
    'ServerAuthenticatableIdentifier' => $authId, 'ShardIdentifier' => 'infra.auth-api',
    'ShardPublicKey' => 'fixture', 'PublicRoutePrefix' => 'auth',
]));
config(['infrastructure.auth_identity_uuid' => $server->getKey(), 'infrastructure.auth_shard_identifier' => $server->ShardIdentifier]);
app(EndpointSchemaPublication::class)->publish(app('router'));

function localRequest(array $data): array
{
    global $kernel;
    $path = $data['path'] ?? '/api/v1/internal/deployment/context';
    $method = strtoupper($data['method'] ?? 'POST');
    if (! in_array(parse_url($path, PHP_URL_PATH), [
        '/api/v1/internal/deployment/context', '/api/v1/internal/deployment/verify',
        '/api/v1/authentication/deployment-token', '/api/v1/authentication/validate', '/api/v1/authentication/revoke',
        '/api/v1/discovery/endpoints/resolve',
    ], true) || ! str_starts_with($path, '/api/v1/')) {
        return ['status' => 404, 'body' => ['allowed' => false]];
    }
    $body = $data['body'] ?? '{}';
    if (! is_string($body)) {
        $body = json_encode((object) $body, JSON_THROW_ON_ERROR);
    }
    $server = ['CONTENT_TYPE' => 'application/json', 'HTTP_ACCEPT' => 'application/json', 'REMOTE_ADDR' => '127.0.0.1', 'HTTPS' => 'on'];
    foreach (($data['headers'] ?? []) as $name => $value) {
        $key = strtoupper(str_replace('-', '_', $name));
        if (in_array($key, ['AUTHORIZATION', 'X_INFRA_AUTHORITY', 'X_EPIC_NOVA_AUTH_OPERATION'], true)) {
            $server['HTTP_'.$key] = $value;
        }
    }
    $req = Request::create($path, $method, [], [], [], $server, $body);
    $resp = $kernel->handle($req);
    $status = $resp->getStatusCode();
    $doc = json_decode($resp->getContent(), true);
    $kernel->terminate($req, $resp);

    return ['headers' => $resp->headers->all(), 'status' => $status, 'body' => $doc ?? ['allowed' => false]];
}
$record = $target + ['authority' => $authority, 'parent' => $parent['access_token']];

$result = localRequest(['path' => '/api/v1/authentication/deployment-token',
    'headers' => ['Authorization' => 'Bearer '.$parent['access_token']],
    'body' => $target + ['bMinimizeTokenSize' => false]]);
if ($result['status'] !== 200) {
    throw new RuntimeException('Issuance failed with status '.$result['status']);
}
$record['revoked'] = $result['body']['access_token'];
$revocation = localRequest(['path' => '/api/v1/authentication/revoke', 'method' => 'DELETE',
    'headers' => ['Authorization' => 'Bearer '.$record['revoked']]]);
if ($revocation['status'] !== 200) {
    throw new RuntimeException('Revocation failed');
}
// The private pipe is owned by the parent test process.
echo json_encode($record, JSON_THROW_ON_ERROR)."\n";
fflush(STDOUT);
while (($line = fgets(STDIN)) !== false) {
    try {
        $result = localRequest(json_decode($line, true, 16, JSON_THROW_ON_ERROR));
        echo json_encode($result, JSON_THROW_ON_ERROR | JSON_UNESCAPED_SLASHES)."\n";
    } catch (Throwable $e) {
        echo '{"status":500,"body":{"allowed":false}}'."\n";
    }
    fflush(STDOUT);
}
