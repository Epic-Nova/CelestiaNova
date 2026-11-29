import { generateKeyPairSync, randomBytes, randomUUID } from 'node:crypto';
import { existsSync, lstatSync, mkdirSync, readFileSync, renameSync, writeFileSync } from 'node:fs';
import { join, resolve } from 'node:path';

function storageDashboardPaths(workspace, release) {
    const runtime = join(workspace, '.runtime');
    return {
        runtime,
        profile: join(runtime, 'storage-portal-profile'),
        descriptor: resolve(workspace, release, 'Extensions/Services/NovaServices/NovaStorageService/NovaStorageService.json'),
        credential: join(runtime, 'storage-catalog.token'),
    };
}

function storageApplication(profile) {
    const identityFile = join(profile, 'application-id');
    if (!lstatSync(profile).isDirectory() || !lstatSync(identityFile).isFile() || lstatSync(identityFile).size !== 37
        || !lstatSync(join(profile, 'public.pem')).isFile()) {
        throw new Error('Restore the existing Storage dashboard identity.');
    }
    const application = readFileSync(identityFile, 'utf8').trim();
    if (!/^[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}$/.test(application)) throw new Error('The Storage application ID is invalid.');
    return application;
}

export function preparedStorageDashboard(workspace, release) {
    const { profile, descriptor, credential } = storageDashboardPaths(workspace, release);
    if (!existsSync(profile)) return {};
    const schema = lstatSync(join(profile, 'dashboard.json'));
    const secret = lstatSync(credential);
    if (!schema.isFile() || schema.size > 32768 || !secret.isFile() || secret.size !== 43 || !lstatSync(descriptor).isFile()) {
        throw new Error('Restore the staged Storage dashboard files.');
    }
    return { CELESTIA_STORAGE_APPLICATION_UUID: storageApplication(profile), CELESTIA_STORAGE_CATALOG_DESCRIPTOR: descriptor };
}

export function prepareStorageDashboard(workspace, release) {
    const { runtime, profile, descriptor, credential } = storageDashboardPaths(workspace, release);
    const source = lstatSync(descriptor);
    if (!source.isFile() || source.size > 32768) throw new Error('Stage a valid Storage service descriptor.');
    const service = JSON.parse(readFileSync(descriptor, 'utf8'));
    const schema = service.optional?.dashboardApi;
    if (service.id !== 'novastorageservice' || schema?.dashboard?.version !== 1 || !Array.isArray(schema.operations)) {
        throw new Error('Stage the Storage Shipping build that contains a dashboard schema.');
    }

    const atomicWrite = (path, data) => writeFileSync(path, data, { mode: 0o600, flag: 'wx', flush: true });
    if (!existsSync(profile)) {
        const staging = join(runtime, '.storage-profile-' + randomUUID());
        mkdirSync(staging, { mode: 0o700 });
        atomicWrite(join(staging, 'application-id'), randomUUID() + '\n');
        atomicWrite(join(staging, 'public.pem'), generateKeyPairSync('rsa', { modulusLength: 2048 }).publicKey.export({ type: 'spki', format: 'pem' }));
        renameSync(staging, profile);
    }
    storageApplication(profile);
    const pending = join(profile, '.dashboard-' + randomUUID());
    atomicWrite(pending, JSON.stringify(schema, null, 2) + '\n');
    renameSync(pending, join(profile, 'dashboard.json'));

    if (!existsSync(credential)) {
        try { atomicWrite(credential, randomBytes(32).toString('base64url')); }
        catch (error) { if (error.code !== 'EEXIST') throw error; }
    }
    return preparedStorageDashboard(workspace, release);
}
