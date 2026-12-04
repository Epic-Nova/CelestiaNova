<?php

declare(strict_types=1);

// Run inside the staged Novaverse app container with the old app stopped.
const SOURCE = '/var/opt/novaverse/site.sqlite';
const SNAPSHOT = '/var/opt/novaverse/.pre-mariadb-site-20261129.sqlite';
const DATABASE = 'NovaverseApp';
const PASSWORD_FILE = '/run/secrets/site-db-password';
const APP_ROOT = '/srv/novaverse';
const APP_TABLES = [
    'users', 'password_reset_tokens', 'sessions', 'personal_access_tokens', 'contact_messages',
    'contact_replies', 'check_ins', 'hero_slides', 'jobs', 'job_batches', 'failed_jobs',
    'status_services', 'status_sub_services', 'status_service_metrics', 'status_sub_service_metrics',
    'status_incidents', 'status_incident_updates', 'status_notices', 'status_service_user',
];
const EXCLUDED = ['migrations', 'cache', 'cache_locks'];
const ROW_LIMIT = 150000;
const BATCH_SIZE = 64;
const ROW_BYTES = 4 * 1024 * 1024;
const DATABASE_BYTES = 512 * 1024 * 1024;

function identifier(string $value): string
{
    if (!preg_match('/\A[a-zA-Z_][a-zA-Z0-9_]{0,63}\z/', $value)) {
        throw new RuntimeException('Invalid schema identifier');
    }

    return chr(96).$value.chr(96);
}

function targetTables(PDO $target): array
{
    return $target->query("SELECT TABLE_NAME FROM information_schema.TABLES WHERE TABLE_SCHEMA = DATABASE() AND TABLE_TYPE = 'BASE TABLE'")->fetchAll(PDO::FETCH_COLUMN);
}

function requireEmptyTarget(PDO $target): array
{
    $tables = targetTables($target);
    if (array_diff($tables, [...APP_TABLES, ...EXCLUDED]) !== []) {
        throw new RuntimeException('Unexpected tables in the dedicated MariaDB database');
    }
    foreach ($tables as $table) {
        if ($table !== 'migrations' && (int) $target->query('SELECT COUNT(*) FROM '.identifier($table))->fetchColumn() !== 0) {
            throw new RuntimeException('MariaDB target is not empty');
        }
    }

    return $tables;
}

function openSource(string $path): PDO
{
    clearstatcache(true, $path);
    $size = @filesize($path);
    if ($size === false || $size === 0 || $size > DATABASE_BYTES || !is_file($path)) {
        throw new RuntimeException('Source SQLite database is missing or outside the allowed size');
    }
    $db = new PDO('sqlite:'.$path, options: [
        Pdo\Sqlite::ATTR_OPEN_FLAGS => Pdo\Sqlite::OPEN_READONLY,
        PDO::ATTR_ERRMODE => PDO::ERRMODE_EXCEPTION,
        PDO::ATTR_STRINGIFY_FETCHES => true,
    ]);
    $db->exec('PRAGMA query_only = ON');
    $db->exec('PRAGMA busy_timeout = 3000');

    return $db;
}

function decimal(string $value): string
{
    if (!preg_match('/\A-?[0-9]+(?:\.[0-9]+)?\z/', $value)) {
        throw new RuntimeException('Unexpected decimal format');
    }
    $value = str_contains($value, '.') ? rtrim(rtrim($value, '0'), '.') : $value;

    return $value === '-0' ? '0' : $value;
}

function valuesEqual(array $source, array $target, array $types): bool
{
    foreach ($source as $key => $value) {
        $other = $target[$key];
        if ($value === $other) continue;
        if ($types[$key] !== 'decimal' || $value === null || $other === null || decimal($value) !== decimal($other)) {
            return false;
        }
    }

    return true;
}

function migrate(): void
{
    if (getenv('APP_ENV') !== 'local' || getenv('DB_SOCKET')) {
        throw new RuntimeException('Migrations require the dedicated Dev TCP connection');
    }
    if (is_file(APP_ROOT.'/bootstrap/cache/config.php')) {
        throw new RuntimeException('Cached app configuration prevents verifying the migration connection');
    }
    $null = '/dev/null';
    $process = proc_open([PHP_BINARY, 'artisan', 'migrate', '--force', '--no-interaction'],
        [0 => ['file', $null, 'r'], 1 => ['file', $null, 'w'], 2 => ['file', $null, 'w']], $pipes, APP_ROOT);
    if (!is_resource($process) || proc_close($process) !== 0) {
        throw new RuntimeException('Novaverse app migrations failed');
    }
}

function planTable(PDO $source, PDO $target, string $table): array
{
    $name = identifier($table);
    $sourceMetadata = $source->query('PRAGMA table_info('.$name.')')->fetchAll(PDO::FETCH_ASSOC);
    if ($sourceMetadata === [] || count($sourceMetadata) > 128) {
        throw new RuntimeException('Unsupported source columns');
    }
    $columns = array_column($sourceMetadata, 'name');
    $keys = [];
    foreach ($sourceMetadata as $field) {
        if ((int) $field['pk'] > 0) $keys[(int) $field['pk']] = $field['name'];
    }
    ksort($keys);
    $keys = array_values($keys);
    if ($keys === []) {
        throw new RuntimeException('Source table has no primary key');
    }
    $statement = $target->prepare('SELECT COLUMN_NAME, DATA_TYPE, COLUMN_KEY, EXTRA FROM information_schema.COLUMNS WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = ? ORDER BY ORDINAL_POSITION');
    $statement->execute([$table]);
    $targetMetadata = $statement->fetchAll(PDO::FETCH_ASSOC);
    $types = array_column($targetMetadata, 'DATA_TYPE', 'COLUMN_NAME');
    $targetKeys = array_column(array_filter($targetMetadata, static fn (array $field): bool => $field['COLUMN_KEY'] === 'PRI'), 'COLUMN_NAME');
    if (array_diff($columns, array_keys($types)) !== [] || $keys !== $targetKeys) {
        throw new RuntimeException('Source and target schema are incompatible');
    }
    $engine = $target->prepare('SELECT ENGINE FROM information_schema.TABLES WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = ?');
    $engine->execute([$table]);
    if (strtolower((string) $engine->fetchColumn()) !== 'innodb') {
        throw new RuntimeException('Target table is not transactional');
    }
    $sequenceQuery = $source->prepare('SELECT seq FROM sqlite_sequence WHERE name = ?');
    $sequenceQuery->execute([$table]);
    $sequence = $sequenceQuery->fetchColumn();
    if ($sequence !== false && (count($keys) !== 1 || (string) $sequence !== (string) (int) $sequence
        || (int) $sequence < 0 || (int) $sequence >= PHP_INT_MAX - 1
        || !in_array('auto_increment', array_column($targetMetadata, 'EXTRA', 'COLUMN_NAME'), true))) {
        throw new RuntimeException('Source sequence cannot be preserved');
    }
    $count = (int) $source->query('SELECT COUNT(*) FROM '.$name)->fetchColumn();

    return compact('name', 'columns', 'keys', 'types', 'sequence', 'count');
}

function transferTable(PDO $source, PDO $target, array $plan): int
{
    $columns = implode(', ', array_map(identifier(...), $plan['columns']));
    $name = $plan['name'];
    $predicate = implode(' AND ', array_map(static fn (string $key): string => identifier($key).' = ?', $plan['keys']));
    $verify = $target->prepare('SELECT '.$columns.' FROM '.$name.' WHERE '.$predicate);
    $read = $source->query('SELECT '.$columns.' FROM '.$name);
    $copied = 0;
    while (true) {
        // Keep bytes bounded even when individual text or JSON values are large.
        $batch = [];
        $bytes = 0;
        while (count($batch) < BATCH_SIZE && $bytes < ROW_BYTES && ($row = $read->fetch(PDO::FETCH_ASSOC)) !== false) {
            $rowBytes = array_sum(array_map(static fn (?string $value): int => strlen($value ?? ''), $row));
            if ($rowBytes > ROW_BYTES) throw new RuntimeException('Source row exceeds the allowed size');
            $bytes += $rowBytes;
            $batch[] = $row;
        }
        if ($batch === []) break;
        $placeholder = '('.implode(',', array_fill(0, count($plan['columns']), '?')).')';
        $insert = $target->prepare('INSERT INTO '.$name.' ('.$columns.') VALUES '.implode(',', array_fill(0, count($batch), $placeholder)));
        $insert->execute(array_merge(...array_map(array_values(...), $batch)));
        if ($insert->rowCount() !== count($batch)) throw new RuntimeException('Inserted row count diverged');
        foreach ($batch as $row) {
            $verify->execute(array_map(static fn (string $key): ?string => $row[$key], $plan['keys']));
            $result = $verify->fetch(PDO::FETCH_ASSOC);
            if ($result === false || !valuesEqual($row, $result, $plan['types']) || $verify->fetch() !== false) {
                throw new RuntimeException('Target rows differ after insertion');
            }
            $verify->closeCursor();
        }
        $copied += count($batch);
    }
    if ($copied !== $plan['count'] || (int) $target->query('SELECT COUNT(*) FROM '.$name)->fetchColumn() !== $copied) {
        throw new RuntimeException('Source and target row counts differ');
    }

    return $copied;
}

ini_set('display_errors', '0');
ini_set('log_errors', '0');
umask(0077);
$source = $target = null;
$lock = false;
$stage = 'configuration';
try {
    $flags = array_slice($argv, 1);
    if (count(array_unique($flags)) !== count($flags) || array_diff($flags, ['--migrate', '--dry-run', '--snapshot']) !== []) {
        throw new RuntimeException('Unsupported command options');
    }
    $dryRun = in_array('--dry-run', $flags, true);
    $snapshot = in_array('--snapshot', $flags, true);
    if ($snapshot && !$dryRun) throw new RuntimeException('Snapshot is available only for dry runs');
    $sourcePath = $snapshot ? SNAPSHOT : SOURCE;
    $host = getenv('DB_HOST') ?: '';
    $user = getenv('DB_USERNAME') ?: '';
    $port = filter_var(getenv('DB_PORT') ?: '3306', FILTER_VALIDATE_INT, ['options' => ['min_range' => 1, 'max_range' => 65535]]);
    if (getenv('DB_DATABASE') !== DATABASE || !preg_match('/\A[a-zA-Z0-9.-]{1,253}\z/', $host)
        || !preg_match('/\A[a-zA-Z0-9_]{1,64}\z/', $user) || $port === false || getenv('DB_URL')) {
        throw new RuntimeException('Expected the dedicated NovaverseApp connection');
    }
    $raw = @file_get_contents(PASSWORD_FILE, false, null, 0, 4097);
    $password = is_string($raw) ? rtrim($raw, "\r\n") : '';
    if ($password === '' || strlen($raw) > 4096 || preg_match('/[\x00-\x20\x7f]/', $password)) {
        throw new RuntimeException('Invalid private MariaDB credential file');
    }
    if (!putenv('DB_PASSWORD='.$password) || !putenv('DB_CONNECTION=mariadb')) {
        throw new RuntimeException('Could not configure the migration connection');
    }
    $options = [
        PDO::ATTR_ERRMODE => PDO::ERRMODE_EXCEPTION,
        PDO::ATTR_TIMEOUT => 5,
        PDO::ATTR_EMULATE_PREPARES => false,
        PDO::ATTR_STRINGIFY_FETCHES => true,
        Pdo\Mysql::ATTR_MULTI_STATEMENTS => false,
    ];
    if ($tlsCa = getenv('MYSQL_ATTR_SSL_CA')) $options[Pdo\Mysql::ATTR_SSL_CA] = $tlsCa;
    $stage = 'connect';
    $target = new PDO('mysql:host='.$host.';port='.$port.';dbname='.DATABASE.';charset=utf8mb4', $user, $password, $options);
    unset($password, $raw);
    if ((string) $target->query('SELECT DATABASE()')->fetchColumn() !== DATABASE) {
        throw new RuntimeException('Connected to an unexpected database');
    }
    $lock = (int) $target->query("SELECT GET_LOCK('novaverseapp.sqlite-adoption', 0)")->fetchColumn() === 1;
    if (!$lock) throw new RuntimeException('Another adoption holds the target lock');
    $target->exec("SET SESSION time_zone = '+00:00'");
    $target->exec("SET SESSION sql_mode = CONCAT_WS(',', NULLIF(@@sql_mode, ''), 'STRICT_ALL_TABLES', 'NO_AUTO_VALUE_ON_ZERO')");
    if ((int) $target->query('SELECT @@foreign_key_checks')->fetchColumn() !== 1) {
        throw new RuntimeException('Target is not enforcing foreign keys');
    }
    requireEmptyTarget($target);
    if (in_array('--migrate', $flags, true)) {
        $stage = 'migrate';
        migrate();
    }
    putenv('DB_PASSWORD');
    if (array_diff([...APP_TABLES, ...EXCLUDED], requireEmptyTarget($target)) !== []) {
        throw new RuntimeException('Apply the Novaverse app migrations first');
    }

    $stage = 'source snapshot';
    $source = openSource($sourcePath);
    $watch = openSource($sourcePath);
    $version = $watch->query('PRAGMA data_version')->fetchColumn();
    $source->beginTransaction();
    $tables = $source->query("SELECT name FROM sqlite_schema WHERE type = 'table' AND name NOT LIKE 'sqlite\\_%' ESCAPE '\\'")->fetchAll(PDO::FETCH_COLUMN);
    if (array_diff($tables, [...APP_TABLES, ...EXCLUDED]) !== [] || array_diff(APP_TABLES, $tables) !== []) {
        throw new RuntimeException('Source has unexpected or missing app tables');
    }
    if ($source->query('PRAGMA quick_check(1)')->fetchColumn() !== 'ok' ||
        $source->query('PRAGMA foreign_key_check')->fetchColumn() !== false) {
        throw new RuntimeException('Source integrity or foreign keys failed validation');
    }
    $plans = [];
    $count = 0;
    foreach (APP_TABLES as $table) {
        $stage = 'plan '.$table;
        $plans[$table] = planTable($source, $target, $table);
        $count += $plans[$table]['count'];
        if ($count > ROW_LIMIT) throw new RuntimeException('Source exceeds the allowed row count');
    }
    if (!$dryRun) {
        foreach ($plans as $table => $plan) {
            $stage = 'sequence '.$table;
            if ($plan['sequence'] !== false) {
                $target->exec('ALTER TABLE '.$plan['name'].' AUTO_INCREMENT = '.((int) $plan['sequence'] + 1));
            }
        }
    }
    $target->exec('SET TRANSACTION ISOLATION LEVEL SERIALIZABLE');
    $target->beginTransaction();
    requireEmptyTarget($target);
    $receipt = [];
    foreach ($plans as $table => $plan) {
        $stage = 'copy '.$table;
        $receipt[$table] = transferTable($source, $target, $plan);
    }
    $stage = 'verify snapshot';
    if ($watch->query('PRAGMA data_version')->fetchColumn() !== $version) {
        throw new RuntimeException('Source changed while it was being copied');
    }
    $stage = 'finish transaction';
    $dryRun ? $target->rollBack() : $target->commit();
    $source->rollBack();
    if ($dryRun) requireEmptyTarget($target);
    foreach ($receipt as $table => $rows) printf("%s %d\n", $table, $rows);
    printf("total %d\n", array_sum($receipt));
} catch (Throwable $error) {
    if ($target?->inTransaction()) $target->rollBack();
    if ($source?->inTransaction()) $source->rollBack();
    fwrite(STDERR, "Novaverse adoption failed during {$stage}.\n");
    exit(1);
} finally {
    putenv('DB_PASSWORD');
    if ($lock) $target?->query("SELECT RELEASE_LOCK('novaverseapp.sqlite-adoption')");
}