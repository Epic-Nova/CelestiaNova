import { generateKeyPairSync, randomUUID } from 'node:crypto';
import { existsSync, mkdirSync, readFileSync, renameSync, writeFileSync } from 'node:fs';
import { join } from 'node:path';
import { extensions, requireWorkspace, root } from './workspace.mjs';

requireWorkspace();
const runtime = join(root, '.runtime');
const profile = join(runtime, 'cdn-portal-profile');
const dev = join(runtime, 'active-portal-sandbox');

if (!existsSync(dev) || readFileSync(dev, 'utf8').trim() !== 'development') {
    throw new Error('Select the local Development sandbox before preparing a CDN profile.');
}

const cdn = JSON.parse(readFileSync(join(extensions, 'Services/NovaServices/NovaCDNService/NovaCDNService.json'), 'utf8'));
const publication = cdn.optional?.publicApi;
if (!Array.isArray(publication?.endpoints) || publication.dashboard?.version !== 1) {
    throw new Error('The CDN extension has no supported Dashboard publication.');
}
const key = join(profile, 'public.pem');
const identity = join(profile, 'application-id');
if (existsSync(profile)) {
    if (!existsSync(key) || !existsSync(identity)) throw new Error('Restore the existing CDN profile before publishing a new schema.');
} else {
    const staging = join(runtime, '.cdn-portal-profile-' + randomUUID());
    mkdirSync(staging, { mode: 0o700 });
    const publicKey = generateKeyPairSync('rsa', { modulusLength: 2048 }).publicKey.export({ type: 'spki', format: 'pem' });
    writeFileSync(join(staging, 'public.pem'), publicKey, { mode: 0o600, flag: 'wx', flush: true });
    writeFileSync(join(staging, 'application-id'), randomUUID() + '\n', { mode: 0o600, flag: 'wx', flush: true });
    renameSync(staging, profile);
}

const authorityFile = process.argv[3];
const authorityOperations = authorityFile ? JSON.parse(readFileSync(authorityFile, 'utf8')) : [];
if (!Array.isArray(authorityOperations) || authorityOperations.length > 3 ||
    authorityOperations.some(entry => !/^cdn\.policies\.(show|update|revoke)$/.test(entry?.operation) ||
        entry.path !== '/api/auth/v1/cdn/read-policies' || entry.authentication !== 'required')) {
    throw new Error('The CDN policy contracts must come from the matching Auth API manifest.');
}
const operations = [...publication.endpoints, ...authorityOperations];
const enabled = new Set(operations.map(entry => entry.operation));
const dashboard = {
    version: publication.dashboard.version,
    sections: publication.dashboard.sections.map(section => ({
        ...section, operations: section.operations.filter(action => enabled.has(action.operation)),
    })).filter(section => section.operations.length),
};

const document = join(profile, 'dashboard.json');
const staging = join(profile, '.dashboard-' + randomUUID());
writeFileSync(staging, JSON.stringify({ operations, dashboard }, null, 2) + '\n', {
    mode: 0o600, flag: 'wx', flush: true,
});
renameSync(staging, document);
console.log('Dev CDN profile and Dashboard publication prepared.');
