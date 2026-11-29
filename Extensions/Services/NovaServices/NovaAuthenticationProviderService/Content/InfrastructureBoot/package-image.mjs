import { createHash } from 'node:crypto';
import { chmodSync, createReadStream, existsSync, mkdirSync, mkdtempSync, renameSync, rmdirSync, rmSync, statSync, writeFileSync } from 'node:fs';
import { isAbsolute, join, resolve } from 'node:path';
import { spawnSync } from 'node:child_process';

const repository = 'infrastructureboot/auth-api';
const version = process.argv[2];
const workspace = process.argv[3];
if (process.argv.length !== 4 || ! /^\d+\.\d+\.\d+(?:-[0-9A-Za-z]+(?:[.-][0-9A-Za-z]+)*)?$/.test(version)
    || !isAbsolute(workspace)) {
    throw new Error('Use package-image.mjs <MAJOR.MINOR.PATCH[-prerelease]> <absolute-operator-workspace>.');
}
const root = resolve(workspace);
if (!existsSync(root) || !statSync(root).isDirectory()) {
    throw new Error('Select the existing operator workspace that owns the local registry.');
}

const registryPath = 'http://registry:8080/packages';
const packageName = 'auth-api-' + version;
const packages = join(root, '.runtime', 'artifacts', 'packages');
const destination = join(packages, packageName);
const image = repository + ':' + version;
mkdirSync(packages, { recursive: true, mode: 0o755 });
if (existsSync(destination)) {
    throw new Error('That Auth API artifact version already exists.');
}

function docker(args, { capture = false, allowMissing = false } = {}) {
    const result = spawnSync('docker', args, {
        cwd: root,
        encoding: 'utf8',
        stdio: capture ? ['ignore', 'pipe', 'pipe'] : 'inherit',
        windowsHide: true,
    });
    if (allowMissing && result.status === 1 && /No such image/i.test(result.stderr)) {
        return null;
    }
    if (result.error || result.status !== 0) {
        throw new Error('Docker could not complete: ' + args.slice(0, 2).join(' '));
    }
    return capture ? result.stdout.trim() : '';
}

const imageFields = '{{.Id}} {{.Os}}/{{.Architecture}}';
const inspection = docker(['image', 'inspect', '--format', imageFields, repository + ':local'], { capture: true });
const [imageId, platform] = inspection.split(' ');
if (! /^sha256:[a-f0-9]{64}$/.test(imageId) || ! /^[a-z0-9]+\/[a-z0-9]+$/.test(platform)) {
    throw new Error('Could not identify the local Auth API image.');
}

const secretCheck = String.raw`
set -eu
test -f /srv/auth/artisan
test -f /srv/auth/vendor/autoload.php
test ! -e /srv/auth/.env
test ! -e /run/secrets/infra_auth_jwk
test ! -e /run/secrets/infra_keyforge_authority
test ! -e /run/secrets/infra_workload_verifier
test ! -e /run/auth/auth-jwk.json
test ! -e /run/auth/authority.token
test ! -e /run/auth/workload-verifier.token
secret_files=$(find /srv/auth -path /srv/auth/vendor -prune -o \( -name '.env*' -o -name '*.pem' -o -name '*.key' -o -name '*.pfx' -o -name '*.p12' \) -type f -print)
test -z "$secret_files"
`;
docker(['run', '--rm', '--network', 'none', '--read-only', '--cap-drop', 'ALL', '--entrypoint', '/bin/sh', imageId, '-c', secretCheck]);

const previous = docker(['image', 'inspect', '--format', '{{.Id}}', image], { capture: true, allowMissing: true });
if (previous !== null && previous !== imageId) {
    throw new Error('The requested version already tags a different image.');
}
if (previous === null) {
    docker(['image', 'tag', imageId, image]);
}

const pending = mkdtempSync(join(packages, '.auth-api-'));
try {
    const archiveName = 'auth-api.tar';
    const archive = join(pending, archiveName);
    docker(['image', 'save', '--output', archive, image]);

    const hash = createHash('sha256');
    for await (const chunk of createReadStream(archive)) {
        hash.update(chunk);
    }
    const digest = hash.digest('hex');
    writeFileSync(join(pending, archiveName + '.sha256'), digest + '  ' + archiveName + '\n', { mode: 0o644 });
    const manifest = {
        schemaVersion: 1,
        kind: 'docker-image-archive',
        channel: 'development',
        packageId: 'net.epicnova.auth-api',
        version,
        image,
        imageId,
        platform,
        archive: {
            name: archiveName,
            size: statSync(archive).size,
            sha256: digest,
        },
    };
    writeFileSync(join(pending, 'manifest.json'), JSON.stringify(manifest, null, 2) + '\n', { mode: 0o644 });

    // mkdtemp protects in-progress files; the private-network registry must read the completed package.
    if (process.platform !== 'win32') {
        chmodSync(pending, 0o755);
        chmodSync(archive, 0o644);
    }
    renameSync(pending, destination);
    process.stdout.write(registryPath + '/' + packageName + '/manifest.json\n');
} finally {
    if (existsSync(pending)) {
        for (const name of ['auth-api.tar', 'auth-api.tar.sha256', 'manifest.json']) {
            rmSync(join(pending, name), { force: true });
        }
        rmdirSync(pending);
    }
}
