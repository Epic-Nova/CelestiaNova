import { closeSync, constants, fstatSync, openSync, readFileSync } from 'node:fs';
import { isAbsolute, join } from 'node:path';

// KeyForge projects only this environment's credential into the bootstrap job.
// A missing credential in cluster mode must never trigger per-host generation.
export function sharedAuthKey(env = process.env) {
    if (env.CELESTIA_AUTH_CLUSTER === undefined) return null;
    const cluster = env.CELESTIA_AUTH_CLUSTER;
    const directory = env.CREDENTIALS_DIRECTORY ?? '';
    if (!/^[a-z0-9]{1,24}$/.test(cluster) || !isAbsolute(directory)) {
        throw new Error('Provide the Auth cluster name and a KeyForge credential directory.');
    }
    const path = join(directory, 'keyforge_content-auth-api-' + cluster + '-app-key');
    const fd = openSync(path, constants.O_RDONLY | constants.O_NOFOLLOW | constants.O_NONBLOCK);
    try {
        const file = fstatSync(fd);
        if (!file.isFile() || (file.mode & 0o077) || file.size !== 51 ||
            (process.getuid && ![0, process.getuid()].includes(file.uid))) {
            throw new Error('The Auth API credential must be a protected Laravel key file.');
        }
        const key = readFileSync(fd, 'utf8');
        if (!key.startsWith('base64:') || Buffer.from(key.slice(7), 'base64').length !== 32 ||
            Buffer.from(key.slice(7), 'base64').toString('base64') !== key.slice(7)) {
            throw new Error('Invalid Laravel APP_KEY format.');
        }
        return key;
    } finally {
        closeSync(fd);
    }
}

export function verifyExistingAuthKey(envPath, expected) {
    const lines = readFileSync(envPath, 'utf8').split(/\r?\n/).filter(line => /^\s*(?:export\s+)?APP_KEY\s*=/.test(line));
    if (lines.length !== 1 || lines[0] !== 'APP_KEY=' + expected)
        throw new Error('Existing Auth key does not match KeyForge. Restore the original key or plan a coordinated rotation.');
}
