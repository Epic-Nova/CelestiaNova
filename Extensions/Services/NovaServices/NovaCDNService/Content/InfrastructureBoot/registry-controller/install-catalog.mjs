import { createHash } from 'node:crypto';
import { createReadStream } from 'node:fs';
import { readdir } from 'node:fs/promises';
import { createGunzip } from 'node:zlib';
import { list } from 'tar';
import yauzl from 'yauzl';
import semver from 'semver';

const npmName = /^(?:@[a-z0-9][a-z0-9._-]*\/)?[a-z0-9][a-z0-9._-]*$/;
const composerName = /^[a-z0-9][a-z0-9._-]*\/[a-z0-9][a-z0-9._-]*$/;
const maximumManifest = 128 * 1024;
const maximumInflated = 512 * 1024 * 1024;

async function npmManifest(file) {
  const source = createReadStream(file);
  const stream = source.pipe(createGunzip());
  let total = 0;
  let entries = 0;
  let manifest;
  try {
    const input = (async function* () {
      for await (const chunk of stream) {
        total += chunk.length;
        if (total > maximumInflated) throw new Error('archive_inflated_limit');
        yield chunk;
      }
    })();
    await list({ input, strict: true, async onEntry(entry) {
      if (++entries > 10000) throw new Error('archive_entry_limit');
      if (entry.path !== 'package/package.json') return;
      if (manifest || entry.type !== 'File' || entry.size > maximumManifest) throw new Error('invalid_archive_manifest');
      manifest = JSON.parse(await entry.text());
    } });
  } finally {
    source.destroy();
    stream.destroy();
  }
  return manifest;
}

async function composerManifest(file) {
  const zip = await yauzl.openPromise(file, { autoClose: false, validateEntrySizes: true, strictFileNames: true });
  try {
    if (zip.entryCount > 10000) throw new Error('archive_entry_limit');
    let manifest;
    for await (const entry of zip.eachEntry()) {
      if (!/^(?:[^/]+\/)?composer\.json$/.test(entry.fileName)) continue;
      if (manifest || entry.uncompressedSize > maximumManifest) throw new Error('invalid_archive_manifest');
      const chunks = [];
      let size = 0;
      for await (const bytes of await zip.openReadStreamPromise(entry)) {
        size += bytes.length;
        if (size > maximumManifest) throw new Error('invalid_archive_manifest');
        chunks.push(bytes);
      }
      manifest = JSON.parse(Buffer.concat(chunks).toString('utf8'));
    }
    return manifest;
  } finally { zip.close(); }
}

export async function archiveMetadata(file, type, expected = {}) {
  if (type !== 'npm' && type !== 'composer') throw new Error('invalid_package_type');
  const manifest = await (type === 'npm' ? npmManifest(file) : composerManifest(file));
  const name = manifest?.name;
  const version = semver.valid(manifest?.version ?? expected.version);
  if (typeof name !== 'string' || name.length > 161 || !(type === 'npm' ? npmName : composerName).test(name) ||
      !version || (expected.name && name !== expected.name) || (expected.version && version !== expected.version)) {
    throw new Error('archive_identity_mismatch');
  }
  const included = type === 'npm'
    ? ['description', 'license', 'main', 'exports', 'types', 'bin', 'engines', 'os', 'cpu',
      'dependencies', 'optionalDependencies', 'peerDependencies', 'peerDependenciesMeta', 'bundleDependencies']
    : ['description', 'license', 'type', 'require', 'require-dev', 'autoload', 'autoload-dev',
      'provide', 'replace', 'conflict', 'suggest', 'extra', 'bin'];
  return { ...Object.fromEntries(included.filter(key => Object.hasOwn(manifest, key)).map(key => [key, manifest[key]])), name, version };
}

async function integrity(path) {
  const sha1 = createHash('sha1');
  const sha512 = createHash('sha512');
  for await (const data of createReadStream(path)) {
    sha1.update(data);
    sha512.update(data);
  }
  return { shasum: sha1.digest('hex'), integrity: 'sha512-' + sha512.digest('base64') };
}

export function installCatalog(packagesRoot, registryOrigin, resolveArchive) {
  let cached;
  let expires = 0;
  let pending;
  async function scan() {
    const index = new Map();
    const entries = await readdir(packagesRoot, { withFileTypes: true });
    if (entries.length > 5000) throw new Error('archive_catalog_size_limit');
    for (const entry of entries) {
      if (!/^[a-zA-Z0-9][a-zA-Z0-9._-]{0,145}$/.test(entry.name) || entry.name.includes('..')) continue;
      try {
        const artifact = await resolveArchive(entry.name);
        const type = artifact.source.endsWith('.tgz') ? 'npm' : artifact.source.endsWith('.zip') ? 'composer' : undefined;
        if (!type) continue;
        const meta = await archiveMetadata(artifact.source, type, artifact.identity);
        const url = registryOrigin + '/registry/dist/' + encodeURIComponent(entry.name);
        const info = type === 'npm' ? { ...meta, dist: { tarball: url, ...await integrity(artifact.source) } }
          : { ...meta, dist: { type: 'zip', url, reference: artifact.digest, shasum: (await integrity(artifact.source)).shasum } };
        const key = type + ':' + meta.name;
        const versions = index.get(key) ?? {};
        if (Object.hasOwn(versions, meta.version)) throw new Error('duplicate_registry_version');
        versions[meta.version] = info;
        index.set(key, versions);
      } catch { /* An invalid or withdrawn archive cannot be installed through the index. */ }
    }
    return index;
  }
  async function getIndex() {
    if (cached && expires > Date.now()) return cached;
    if (!pending) pending = scan().then(value => { cached = value; expires = Date.now() + 10000; return value; })
      .finally(() => { pending = undefined; });
    return pending;
  }
  return {
    root() { return { 'metadata-url': registryOrigin + '/composer/p2/%package%.json' }; },
    async packument(type, name) {
      if (name.length > 161 || !(type === 'npm' ? npmName : composerName).test(name)) return null;
      const versions = (await getIndex()).get(type + ':' + name);
      if (!versions) return null;
      if (type === 'composer') return { packages: { [name]: Object.values(versions) } };
      const ordered = Object.keys(versions).sort(semver.rcompare);
      const latest = ordered.find(version => !semver.prerelease(version)) ?? ordered[0];
      return { name, 'dist-tags': { latest }, versions };
    },
  };
}
