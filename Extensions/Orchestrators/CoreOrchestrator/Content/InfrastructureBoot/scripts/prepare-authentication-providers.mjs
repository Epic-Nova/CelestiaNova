import { randomBytes, randomUUID } from 'node:crypto';
import { spawnSync } from 'node:child_process';
import { existsSync, lstatSync, mkdirSync, readFileSync, renameSync, writeFileSync } from 'node:fs';
import { dirname, join, resolve } from 'node:path';
import { requireWorkspace, root } from './workspace.mjs';

requireWorkspace();
const release = process.argv[3] ?? '1.4.0';
const runtime = resolve(root, '.runtime');
const provisioned = join(runtime, 'authentication-providers');
const output = resolve(root, process.env.CELESTIA_PROVIDER_RELEASE_DIRECTORY || provisioned);
if (dirname(output) !== runtime) {
    throw new Error('Select a provider release directory directly inside the infrastructure runtime.');
}
if (existsSync(output) && !lstatSync(output).isDirectory()) {
    throw new Error('The provider release path must be a directory owned by the infrastructure workspace.');
}
const secrets = join(provisioned, 'credentials');
if (output !== provisioned && !existsSync(secrets)) {
    throw new Error('Provision the infrastructure provider credentials before staging a separate release.');
}
const providerProject = resolve(root, '../AuthenticationProviders');
const packaged = spawnSync(process.execPath, [resolve(providerProject, 'package-providers.mjs'), output, release], { stdio: 'inherit' });
if (packaged.status !== 0) throw new Error('The authentication provider packages could not be prepared.');

if (!existsSync(secrets)) {
    const staging = join(output, '.credentials-' + randomUUID());
    mkdirSync(staging, { mode: 0o700 });
    for (const name of ['auth-gateway.token', 'gateway-primary.token', 'primary-host.token', 'gateway-host.token',
        'mesh-reader-id', 'mesh-reader-secret', 'mesh-writer-id', 'mesh-writer-secret']) {
        const value = name.endsWith('-id') ? randomUUID() : randomBytes(32).toString('base64url');
        writeFileSync(join(staging, name), value, { flag: 'wx', mode: 0o600, flush: true });
    }
    renameSync(staging, secrets);
}

const enrollmentKeyFile = join(secrets, 'totp-enrollment-key');
if (!existsSync(enrollmentKeyFile)) {
    try {
        writeFileSync(enrollmentKeyFile, randomBytes(32).toString('base64url'), { flag: 'wx', mode: 0o600, flush: true });
    } catch (error) {
        if (error.code !== 'EEXIST') throw error;
    }
}

const published = JSON.parse(readFileSync(join(output, 'providers-' + release + '.json'), 'utf8'));
const contracts = JSON.parse(readFileSync(join(output, 'contracts-' + release + '.json'), 'utf8'));
const packages = new Map(published.providers.map((provider) => [provider.provider_id, provider]));
const contractProviders = contracts.providers;
if (contracts.schema_version !== 1 || !Array.isArray(contractProviders) || contractProviders.length !== packages.size ||
    new Set(contractProviders.map((entry) => entry.provider_id)).size !== packages.size ||
    contractProviders.some(({ provider_id, version, sha256, contract }) => {
        const artifact = packages.get(provider_id);
        return !artifact || version !== release || artifact.version !== version || artifact.sha256 !== sha256 ||
            !contract || typeof contract !== 'object' || Array.isArray(contract) || contract.id !== provider_id;
    })) {
    throw new Error('The authentication provider contracts do not match this packaged release.');
}
const providerHost = { host_id: 'local-provider-host', origin: 'http://provider-host:8094' };
function configuration(file, document) {
    const pending = join(output, '.' + file + '-' + randomUUID());
    writeFileSync(pending, JSON.stringify(document, null, 2) + '\n', { flag: 'wx', mode: 0o600, flush: true });
    renameSync(pending, join(output, file));
}
configuration('host.json', published);
configuration('contracts.json', contracts);
configuration('primary.json', {
    schema_version: 1, hosts: [{ ...providerHost, token_file: '/run/provider-credentials/primary-host.token' }],
    packages: published.providers.map(provider => ({ ...provider, hosts: [providerHost.host_id] })),
});
configuration('gateway.json', {
    schema_version: 1, hosts: [{ ...providerHost, token_file: '/run/provider-credentials/gateway-host.token' }],
});
console.log('Prepared the local provider catalog and independent credentials.');
