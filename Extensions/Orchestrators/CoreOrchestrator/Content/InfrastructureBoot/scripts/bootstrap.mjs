import { sharedAuthKey, verifyExistingAuthKey } from './auth-key.mjs';
import { generateKeyPairSync, randomBytes, randomUUID } from 'node:crypto';
import { chmodSync, existsSync, mkdirSync, renameSync, rmdirSync, writeFileSync } from 'node:fs';
import { join } from 'node:path';
import { fileURLToPath } from 'node:url';
import { findCelestia, releaseDirectory, runCelestia } from './celestia-process.mjs';
import { requireWorkspace, root } from './workspace.mjs';

const runtime = join(root, '.runtime');
const files = ['compose.env', 'auth.env', 'auth-profile.pem', 'keyforge-root.key', 'keyforge-authority.token', 'keyforge-admin.token'];
const signingFiles = ['auth-jwk.json', 'auth-jwks.json'];
const makeSecret = () => randomBytes(32).toString('base64url');
const portalDirectory = join(runtime, 'portal-nova-id');
const portalFiles = ['client-id', 'client-secret', 'session-key'];
const portalReady = () => portalFiles.every(name => existsSync(join(portalDirectory, name)));

export function prepareRuntime() {
    mkdirSync(runtime, { recursive: true, mode: 0o700 });
    if (process.platform !== 'win32') chmodSync(runtime, 0o700);
    mkdirSync(join(runtime, 'artifacts', 'packages'), { recursive: true, mode: 0o755 });
    mkdirSync(join(runtime, 'keyforge-state'), { recursive: true, mode: 0o700 });
    mkdirSync(join(runtime, 'gateway-state'), { recursive: true, mode: 0o700 });
    const key = sharedAuthKey();
    if (key && existsSync(join(runtime, 'auth.env'))) verifyExistingAuthKey(join(runtime, 'auth.env'), key);
    const present = (name) => existsSync(join(runtime, name));
    if ([...files, ...signingFiles, 'workload-verifier.token', 'cdn-verifier.token'].every(present) && portalReady()) return;
    const lock = join(runtime, '.bootstrap-lock');
    try {
        mkdirSync(lock, { mode: 0o700 });
    } catch (error) {
        if (error.code === 'EEXIST') throw new Error('Another InfrastructureBoot initialization holds the runtime lock.');
        throw error;
    }
    try {
        const fresh = !files.some(present);
        if (!fresh && (!files.every(present) || !present('auth-jwk.json'))) {
            throw new Error('The runtime contains a partial bootstrap. Restore its missing files from the same deployment.');
        }
        if (!signingFiles.every(present)) provisionSigningMaterial();
        if (key && !fresh) verifyExistingAuthKey(join(runtime, 'auth.env'), key);
        if (fresh) writeRuntimeConfiguration(key);
        if (!present('workload-verifier.token')) writeRuntimeFile('workload-verifier.token', makeSecret());
        if (!present('cdn-verifier.token')) writeRuntimeFile('cdn-verifier.token', makeSecret());
        if (!portalReady()) preparePortalIdentity();
    } finally {
        rmdirSync(lock);
    }
}

function preparePortalIdentity() {
    if (existsSync(portalDirectory)) throw new Error('Restore the missing Nova ID portal files from the same deployment.');
    const staging = join(runtime, '.portal-nova-id-' + randomUUID());
    mkdirSync(staging, { mode: 0o700 });
    for (const [name, value] of Object.entries({
        'client-id': randomUUID(),
        'client-secret': makeSecret(),
        'session-key': makeSecret(),
    })) {
        writeFileSync(join(staging, name), value, { mode: 0o600, flag: 'wx', flush: true });
    }
    renameSync(staging, portalDirectory);
}

function provisionSigningMaterial() {
    const executable = findCelestia(releaseDirectory(root, 'keyforge'));
    if (!executable) throw new Error('Build the Celestia KeyForge Shipping role before initializing InfraBoot.');
    const result = runCelestia(executable, ['--run-once', '--load-extension', 'keyforge', '--keyforge-provision-signing'], {
        timeout: 20_000, runtimeDirectory: runtime,
    });
    if (result.error || result.status !== 0 || !signingFiles.every((name) => existsSync(join(runtime, name)))) {
        throw new Error('The native KeyForge extension could not provision the Auth API signing files.');
    }
}

function writeRuntimeConfiguration(sharedKey) {
    const profileKey = generateKeyPairSync('rsa', { modulusLength: 2048 }).publicKey.export({ type: 'spki', format: 'pem' });
    const datasource = {
        MARIADB_ROOT_PASSWORD: makeSecret(),
        MARIADB_USER: 'infra_app',
        MARIADB_PASSWORD: makeSecret(),
        AUTH_DB_DATABASE: 'Auth',
        RESTRICTIONS_DB_DATABASE: 'Restrictions',
        DB_DATABASE: 'application',
        REDIS_PASSWORD: makeSecret(),
        RABBITMQ_VHOST: 'celestia',
        RABBITMQ_USER: 'infra_public',
        RABBITMQ_PASSWORD: makeSecret(),
        INFRA_RUN_UID: process.getuid?.() ?? 1000,
        INFRA_RUN_GID: process.getgid?.() ?? 1000,
    };
    const database = (prefix, name) => ({
        [prefix + '_DB_HOST']: 'mariadb',
        [prefix + '_DB_PORT']: 3306,
        [prefix + '_DB_DATABASE']: name,
        [prefix + '_DB_USERNAME']: datasource.MARIADB_USER,
        [prefix + '_DB_PASSWORD']: datasource.MARIADB_PASSWORD,
    });
    const auth = {
        APP_NAME: 'InfrastructureBoot',
        APP_ENV: 'production',
        APP_DEBUG: 'false',
        APP_KEY: sharedKey ?? ('base64:' + randomBytes(32).toString('base64')),
        APP_URL: 'http://auth-api:8080',
        INFRA_BOOT_AUTH_SHARD_ID: 'infra.auth-api',
        INFRA_BOOT_AUTH_IDENTITY_UUID: randomUUID(),
        ...database('AUTH', datasource.AUTH_DB_DATABASE),
        ...database('RESTRICTIONS', datasource.RESTRICTIONS_DB_DATABASE),
        DB_HOST: 'mariadb',
        DB_PORT: 3306,
        DB_DATABASE: datasource.DB_DATABASE,
        DB_USERNAME: datasource.MARIADB_USER,
        DB_PASSWORD: datasource.MARIADB_PASSWORD,
        CACHE_STORE: 'redis',
        SESSION_DRIVER: 'redis',
        QUEUE_CONNECTION: 'redis',
        REDIS_CLIENT: 'predis',
        REDIS_HOST: 'redis',
        REDIS_PORT: 6379,
        REDIS_PASSWORD: datasource.REDIS_PASSWORD,
        LOG_CHANNEL: 'stderr',
    };
    const asEnv = (values) => Object.entries(values).map(([name, value]) => name + '=' + value).join('\n') + '\n';
    const contents = {
        'compose.env': asEnv(datasource),
        'auth.env': asEnv(auth),
        'auth-profile.pem': profileKey,
        'keyforge-root.key': makeSecret(),
        'keyforge-authority.token': makeSecret(),
        'keyforge-admin.token': makeSecret(),
    };
    for (const [name, content] of Object.entries(contents)) writeRuntimeFile(name, content);
}

function writeRuntimeFile(name, content) {
    const staging = join(runtime, name + '.' + randomUUID());
    writeFileSync(staging, content, { mode: 0o600, flag: 'wx', flush: true });
    renameSync(staging, join(runtime, name));
}

if (process.argv[1] && fileURLToPath(import.meta.url) === process.argv[1]) {
    requireWorkspace();
    prepareRuntime();
    console.log('Bootstrap credentials and the local deployment profile are ready.');
}
