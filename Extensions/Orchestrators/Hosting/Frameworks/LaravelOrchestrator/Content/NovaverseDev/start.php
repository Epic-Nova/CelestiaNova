<?php

declare(strict_types=1);

umask(0077);

foreach (['APP_KEY' => 'app-key', 'NOVA_ID_CLIENT_ID' => 'client-id', 'NOVA_ID_CLIENT_SECRET' => 'client-secret',
    'STATUS_AUTH_API_REPORTER_SECRET' => 'status-reporter-token', 'STATUS_DB_PASSWORD' => 'status-db-password',
    'STATUS_REDIS_PASSWORD' => 'status-redis-password', 'DB_PASSWORD' => 'site-db-password'] as $key => $file) {
    $raw = @file_get_contents('/run/secrets/'.$file, false, null, 0, 4097);
    $value = is_string($raw) ? rtrim($raw, "\r\n") : '';
    if ($value === '' || strlen($raw) > 4096 || preg_match('/[\x00-\x20\x7f]/', $value)) {
        fwrite(STDERR, "Missing or invalid runtime credential for Laravel.\n");
        exit(1);
    }
    putenv($key.'='.$value);
}
unset($raw, $value);

foreach (['app/private', 'app/public', 'framework/cache', 'framework/sessions', 'framework/views', 'logs'] as $directory) {
    if (!is_dir('/srv/novaverse/storage/'.$directory) && !mkdir('/srv/novaverse/storage/'.$directory, 0700, true)) {
        exit(1);
    }
}
try {
    $database = new PDO(
        'mysql:host='.getenv('DB_HOST').';port='.(getenv('DB_PORT') ?: '3306').';dbname='.getenv('DB_DATABASE'),
        getenv('DB_USERNAME'), getenv('DB_PASSWORD'),
        [PDO::ATTR_TIMEOUT => 5, PDO::ATTR_ERRMODE => PDO::ERRMODE_EXCEPTION],
    );
    if ((int) $database->query("SELECT GET_LOCK('novaverse:site-bootstrap', 60)")->fetchColumn() !== 1) {
        throw new RuntimeException();
    }
} catch (Throwable) {
    fwrite(STDERR, "The shared Novaverse database bootstrap lock is unavailable.\n");
    exit(1);
}
$streams = [STDIN, STDOUT, STDERR];
$migration = proc_open([PHP_BINARY, 'artisan', 'migrate', '--force', '--no-interaction'], $streams, $pipes, '/srv/novaverse');
if (!is_resource($migration) || proc_close($migration) !== 0) {
    exit(1);
}
$statusMigration = proc_open([PHP_BINARY, 'artisan', 'migrate', '--database=status', '--path=database/migrations/status',
    '--force', '--no-interaction'], $streams, $pipes, '/srv/novaverse');
if (!is_resource($statusMigration) || proc_close($statusMigration) !== 0) {
    exit(1);
}
$status = proc_open([PHP_BINARY, 'artisan', 'status:register-celestia', '--gateway-feed', '--no-interaction'], $streams, $pipes, '/srv/novaverse');
if (!is_resource($status) || proc_close($status) !== 0) {
    exit(1);
}
$database->query("SELECT RELEASE_LOCK('novaverse:site-bootstrap')");
$database = null;
if (!function_exists('pcntl_exec')) {
    fwrite(STDERR, "The prepared PHP runtime requires pcntl.\n");
    exit(1);
}
pcntl_exec('/usr/local/sbin/php-fpm', ['-y', '/opt/novaverse/fpm.conf', '-F']);
exit(1);
