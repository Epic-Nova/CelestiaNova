import { createHash, randomUUID } from 'node:crypto';
import { createReadStream } from 'node:fs';
import { lstat, mkdir, open, readdir, realpath, rename, rmdir, unlink, writeFile } from 'node:fs/promises';
import { join } from 'node:path';
import { directoryBackend, maximumBytes, s3Backend, verifyStream } from './backends.mjs';
import { trustedOrigin } from './keyforge.mjs';
import { archiveMetadata } from './install-catalog.mjs';

const id = /^[a-zA-Z0-9][a-zA-Z0-9._-]{0,145}$/;
const fileName = /^[a-zA-Z0-9][a-zA-Z0-9._-]{0,109}\.(tar|tgz|zip)$/;
const stateVersion = 1;
const initialState = () => ({ schema_version: stateVersion, selected: 'mounted', configs: {}, destinations: {} });
const booleanField = { key: 'migrate', label: 'Copy existing package versions and verify every checksum', type: 'boolean' };
export class RegistryError extends Error {
  constructor(status, message) { super(message); this.status = status; }
}

async function boundedJson(path, limit, fallback) {
  const file = await open(path, 'r').catch(error => {
    if (error.code === 'ENOENT' && fallback) return;
    throw error;
  });
  if (!file) return fallback();
  try {
    const info = await file.stat();
    if (!info.isFile() || info.size < 1 || info.size > limit) throw new Error('invalid_registry_metadata');
    return JSON.parse(await file.readFile('utf8'));
  } finally { await file.close(); }
}

async function localArchive(root, name, staged = false) {
  if (staged ? !/^\.upload-[A-Za-z0-9]{6}$/.test(name) : !id.test(name) || name.includes('..')) {
    throw new RegistryError(422, 'invalid_package_key');
  }
  const entry = join(root, name);
  const entryStat = await lstat(entry);
  let source = entry;
  let expected;
  let identity;
  if (entryStat.isDirectory()) {
    const manifestPath = join(entry, 'manifest.json');
    if (await realpath(manifestPath) !== manifestPath) throw new Error('invalid_archive_path');
    const manifest = await boundedJson(manifestPath, 16384);
    identity = { name: manifest.packageId, version: manifest.version };
    expected = manifest.archive;
    if (!expected || !fileName.test(expected.name) || expected.name.includes('..')) throw new Error('invalid_archive_metadata');
    source = join(entry, expected.name);
  } else if (!entryStat.isFile() || !name.endsWith('.tgz')) {
    throw new Error('invalid_archive_path');
  }
  if (await realpath(source) !== source) throw new Error('invalid_archive_path');
  const stats = await lstat(source);
  if (!stats.isFile() || stats.size < 1 || stats.size > maximumBytes) throw new Error('invalid_archive_size');
  const hash = createHash('sha256');
  for await (const bytes of createReadStream(source)) hash.update(bytes);
  const digest = hash.digest('hex');
  if (expected && (expected.sha256 !== digest || expected.size !== stats.size)) throw new Error('archive_integrity_mismatch');
  return { source, digest, size: stats.size, identity };
}

function s3Location(values, previous) {
  const { region, bucket, prefix = '', access_key_id, secret_access_key, session_token } = values;
  if (typeof region !== 'string' || !/^[a-z]{2}(?:-[a-z0-9]+){2,5}$/.test(region) ||
      typeof bucket !== 'string' || !/^[a-z0-9][a-z0-9-]{1,61}[a-z0-9]$/.test(bucket) ||
      typeof prefix !== 'string' || prefix.length > 180 ||
      (prefix !== '' && !/^[a-zA-Z0-9_-]+(?:\/[a-zA-Z0-9_-]+)*$/.test(prefix))) {
    throw new RegistryError(422, 'invalid_s3_parameters');
  }
  let credentials;
  if (access_key_id || secret_access_key || session_token) {
    if (typeof access_key_id !== 'string' || !/^[A-Z0-9]{16,128}$/.test(access_key_id) ||
        typeof secret_access_key !== 'string' || !/^[A-Za-z0-9/+_=.-]{20,256}$/.test(secret_access_key) ||
        (session_token && (typeof session_token !== 'string' || !/^[\x21-\x7e]{1,4096}$/.test(session_token)))) {
      throw new RegistryError(422, 'invalid_s3_credentials');
    }
    credentials = { accessKeyId: access_key_id, secretAccessKey: secret_access_key, ...(session_token ? { sessionToken: session_token } : {}) };
  } else if (!previous?.credentialRef) {
    throw new RegistryError(422, 's3_credentials_required');
  }
  return { configuration: { region, bucket, prefix, credentialRef: previous?.credentialRef }, credentials };
}

export async function createRegistryStorage({ packagesRoot, stateDirectory, vault, s3Endpoint, cdn, attachment } = {}) {
  const root = await realpath(packagesRoot);
  await mkdir(stateDirectory, { recursive: true, mode: 0o700 });
  const statePath = join(stateDirectory, 'storage.json');
  const lock = join(stateDirectory, 'storage.lock');
  const cdnOrigin = cdn?.origin ? trustedOrigin(cdn.origin, cdn.isolated ? ['http://cdn:8091'] : []) : undefined;
  const readLocal = () => boundedJson(statePath, 4 * 1024 * 1024, initialState);
  async function readSnapshot() {
    if (!attachment) return { state: await readLocal(), revision: undefined };
    const snapshot = await attachment.read();
    return snapshot.revision === 0 ? { state: await readLocal(), revision: 0 } : snapshot;
  }
  const read = async () => (await readSnapshot()).state;
  async function transaction(operation) {
    try { await mkdir(lock, { mode: 0o700 }); }
    catch (error) { if (error.code === 'EEXIST') throw new RegistryError(409, 'registry_busy'); throw error; }
    const pending = join(lock, 'storage.json');
    try {
      const { state, revision } = await readSnapshot();
      if (state.schema_version !== stateVersion) throw new Error('invalid_storage_state');
      const result = await operation(state);
      if (attachment) {
        await attachment.commit(state, revision);
        return result;
      }
      const output = JSON.stringify(state) + '\n';
      if (Buffer.byteLength(output) > 4 * 1024 * 1024) throw new RegistryError(409, 'registry_state_limit');
      await writeFile(pending, output, { mode: 0o600, flag: 'wx' });
      await rename(pending, statePath);
      return result;
    } finally {
      await unlink(pending).catch(() => {});
      await rmdir(lock);
    }
  }
  async function backend(provider, config) {
    if (provider === 'mounted') return { async put() {} };
    if (provider === 's3') {
      if (!vault) throw new RegistryError(503, 'keyforge_not_configured');
      return s3Backend(config, await vault.get(config.credentialRef), s3Endpoint);
    }
    if (provider === 'cdn' && cdn?.directory && cdnOrigin && cdn.bearer) {
      const local = await directoryBackend(cdn.directory);
      return {
        async probe() {
          const response = await fetch(cdnOrigin + '/v1/cdn/registry/ready', { signal: AbortSignal.timeout(4000),
            redirect: 'error', headers: { authorization: 'Bearer ' + cdn.bearer } });
          await response.body?.cancel();
          if (!response.ok) throw new RegistryError(503, 'cdn_readback_unavailable');
        },
        async put(source, artifact) {
          await local.put(source, artifact);
          const response = await fetch(cdnOrigin + '/v1/cdn/registry/objects/' + artifact.digest + '/' + artifact.size, {
            signal: AbortSignal.timeout(120000), redirect: 'error',
            headers: { authorization: 'Bearer ' + cdn.bearer },
          });
          if (!response.ok) { await response.body?.cancel(); throw new RegistryError(503, 'cdn_readback_unavailable'); }
          await verifyStream(response.body, artifact);
        },
      };
    }
    throw new RegistryError(503, 'provider_not_available');
  }
  return {
    async settings() {
      const state = await read();
      const s3 = state.configs.s3 ?? {};
      const available = Boolean(vault) && (vault.ready ? await vault.ready().catch(() => false) : true);
      const knownCredentials = Boolean(s3.credentialRef && available);
      return { schema_version: stateVersion, selected: state.selected, providers: [
        { id: 'mounted', label: 'Mounted package directory', available: true, configured: true, fields: [booleanField] },
        { id: 'cdn', label: 'Nova CDN', available: Boolean(cdn?.directory && cdnOrigin && cdn.bearer),
          configured: Boolean(cdn?.directory && cdnOrigin && cdn.bearer),
          unavailableReason: 'This deployment has no registry publication endpoint on Nova CDN.', fields: [booleanField] },
        { id: 's3', label: 'Amazon S3', available, configured: knownCredentials,
          unavailableReason: 'The registry workload needs access to KeyForge before it can save S3 credentials.', fields: [
          { key: 'region', label: 'AWS region', type: 'text', required: true, value: s3.region },
          { key: 'bucket', label: 'Bucket', type: 'text', required: true, value: s3.bucket },
          { key: 'prefix', label: 'Object prefix', type: 'text', value: s3.prefix },
          { key: 'access_key_id', label: 'AWS access key ID', type: 'secret', required: true, configured: knownCredentials },
          { key: 'secret_access_key', label: 'AWS secret access key', type: 'secret', required: true, configured: knownCredentials },
          { key: 'session_token', label: 'AWS session token', type: 'secret', configured: knownCredentials },
          booleanField,
        ] },
      ] };
    },
    async select(provider, values) {
      if (!['mounted', 'cdn', 's3'].includes(provider) || !values || typeof values !== 'object' || Array.isArray(values)) {
        throw new RegistryError(422, 'invalid_provider');
      }
      const permitted = provider === 's3'
        ? ['region', 'bucket', 'prefix', 'access_key_id', 'secret_access_key', 'session_token', 'migrate'] : ['migrate'];
      if (Object.keys(values).some(key => !permitted.includes(key)) ||
          (values.migrate !== undefined && typeof values.migrate !== 'boolean')) throw new RegistryError(422, 'invalid_provider_values');
      return transaction(async state => {
        let config;
        if (provider === 's3') {
          if (!vault) throw new RegistryError(503, 'keyforge_not_configured');
          const { configuration, credentials } = s3Location(values, state.configs.s3);
          config = configuration;
          if (credentials) {
            config.credentialRef = 'registry.s3.' + randomUUID().replaceAll('-', '');
            const probe = s3Backend(config, credentials, s3Endpoint);
            try { await probe.probe(); }
            finally { probe.close(); }
            await vault.put(config.credentialRef, credentials);
          }
        }
        const storage = await backend(provider, config);
        try {
          if (storage.probe) await storage.probe();
          if (values.migrate) {
            const entries = await readdir(root, { withFileTypes: true });
            if (entries.length > 5000) throw new RegistryError(409, 'too_many_local_versions');
            for (const entry of entries) {
              if (entry.name.startsWith('.') || !(entry.isDirectory() || entry.isFile() && entry.name.endsWith('.tgz'))) continue;
              const artifact = await localArchive(root, entry.name);
              await storage.put(artifact.source, artifact);
              state.destinations[entry.name] = { provider, ...(config && { config }), digest: artifact.digest, size: artifact.size };
            }
          }
        } finally { storage.close?.(); }
        if (config) state.configs.s3 = config;
        state.selected = provider;
        return { saved: true, provider, migrated: Boolean(values.migrate) };
      });
    },
    async stageUpload(staged, key) {
      if (!id.test(key) || key.includes('..')) throw new RegistryError(422, 'invalid_package_key');
      return transaction(async state => {
        const artifact = await localArchive(root, staged, true);
        try {
          if (!artifact.identity?.name || !artifact.identity?.version) throw new Error();
          await archiveMetadata(artifact.source, artifact.source.endsWith('.tgz') ? 'npm' : 'composer', artifact.identity);
        } catch { throw new RegistryError(422, 'invalid_archive_identity'); }
        const prior = Object.hasOwn(state.destinations, key) ? state.destinations[key] : undefined;
        if (prior && prior.digest !== artifact.digest) throw new RegistryError(409, 'archive_version_conflict');
        const provider = state.selected;
        const config = state.configs[provider];
        const storage = await backend(provider, config);
        try {
          await storage.put(artifact.source, artifact);
        } finally { storage.close?.(); }
        state.destinations[key] = { provider, ...(config && { config }), digest: artifact.digest, size: artifact.size };
        return { digest: artifact.digest, provider };
      });
    },
    artifact(key) { return localArchive(root, key); },
    async cdnRead(key) {
      const state = await read();
      const destination = Object.hasOwn(state.destinations, key) ? state.destinations[key] : undefined;
      if (destination?.provider !== 'cdn') return null;
      if (!cdnOrigin || !cdn?.bearer) throw new RegistryError(503, 'cdn_readback_unavailable');
      const response = await fetch(cdnOrigin + '/v1/cdn/registry/objects/' + destination.digest + '/' + destination.size, {
        redirect: 'error', signal: AbortSignal.timeout(120000), headers: { authorization: 'Bearer ' + cdn.bearer },
      });
      if (!response.ok || !response.body || Number(response.headers.get('content-length')) !== destination.size) {
        await response.body?.cancel();
        throw new RegistryError(503, 'cdn_readback_unavailable');
      }
      return response.body;
    },
    async downloadLink(key) {
      if (!id.test(key) || key.includes('..')) throw new RegistryError(422, 'invalid_package_key');
      const state = await read();
      const destination = Object.hasOwn(state.destinations, key) ? state.destinations[key] : undefined;
      if (destination?.provider !== 's3') return null;
      const storage = await backend('s3', destination.config);
      try { return await storage.url(destination); }
      finally { storage.close?.(); }
    },
  };
}
