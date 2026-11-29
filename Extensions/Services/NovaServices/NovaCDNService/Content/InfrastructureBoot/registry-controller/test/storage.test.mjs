import assert from 'node:assert/strict';
import test from 'node:test';
import { createHash } from 'node:crypto';
import { createServer } from 'node:http';
import { mkdtemp, mkdir, readFile, rename, rm, writeFile } from 'node:fs/promises';
import { join } from 'node:path';
import { tmpdir } from 'node:os';
import { create } from 'tar';
import { createRegistryStorage } from '../storage.mjs';
import { registryServer } from '../server.mjs';
import { installCatalog } from '../install-catalog.mjs';

async function fixture(t) {
  const dir = await mkdtemp(join(tmpdir(), 'registry-storage-'));
  const root = join(dir, 'packages');
  await mkdir(root);
  t.after(() => rm(dir, { recursive: true, force: true }));
  return { dir, root };
}

async function release(root, staging, version) {
  const parent = join(root, staging);
  await mkdir(join(parent, 'package'), { recursive: true });
  await writeFile(join(parent, 'package', 'package.json'), JSON.stringify({ name: '@test/smoke', version, license: 'MIT' }));
  const path = join(parent, 'artifact.tgz');
  await create({ file: path, gzip: true, cwd: parent }, ['package']);
  const bytes = await readFile(path);
  const digest = createHash('sha256').update(bytes).digest('hex');
  await writeFile(join(parent, 'manifest.json'), JSON.stringify({ packageId: '@test/smoke', version,
    archive: { name: 'artifact.tgz', size: bytes.length, sha256: digest } }));
  return { bytes, digest };
}

async function listen(t, server) {
  await new Promise((resolve, reject) => server.once('error', reject).listen(0, '127.0.0.1', resolve));
  t.after(() => new Promise(resolve => { server.closeAllConnections(); server.close(resolve); }));
  return 'http://127.0.0.1:' + server.address().port;
}

test('uses KeyForge references, keeps existing destinations on a new-upload switch, and verifies bulk migration', async t => {
  const { dir, root } = await fixture(t);
  const objects = new Map();
  const vaultValues = new Map();
  const endpoint = await listen(t, createServer(async (req, res) => {
    assert.match(req.headers.authorization ?? '', /^AWS4-HMAC-SHA256 /);
    if (req.method === 'HEAD') { res.end(); return; }
    const key = new URL(req.url, 'http://localhost').pathname;
    if (req.method === 'PUT') {
      const chunks = [];
      for await (const chunk of req) chunks.push(chunk);
      if (objects.has(key)) { res.statusCode = 412; res.end('<Error><Code>PreconditionFailed</Code></Error>'); return; }
      const bytes = Buffer.concat(chunks);
      assert.equal(req.headers['if-none-match'], '*');
      assert.equal(req.headers['x-amz-checksum-sha256'], createHash('sha256').update(bytes).digest('base64'));
      objects.set(key, bytes);
      res.end();
      return;
    }
    const object = objects.get(key);
    if (!object) { res.statusCode = 404; res.end(); return; }
    res.setHeader('content-length', object.length);
    res.end(object);
  }));
  const vault = { async put(key, value) { vaultValues.set(key, value); }, async get(key) { return vaultValues.get(key); } };
  await release(root, 'smoke-1.0.0', '1.0.0');
  const service = await createRegistryStorage({ packagesRoot: root, stateDirectory: join(dir, 'state'), vault, s3Endpoint: endpoint });
  const secret = 'f'.repeat(40);
  await service.select('s3', { region: 'eu-central-1', bucket: 'test-registry', prefix: 'archives', access_key_id: 'A'.repeat(20), secret_access_key: secret, migrate: false });
  assert.equal(objects.size, 0);
  assert.equal(vaultValues.size, 1);
  assert.equal(await service.downloadLink('smoke-1.0.0'), null);
  const next = await release(root, '.upload-ABCDEF', '2.0.0');
  await service.stageUpload('.upload-ABCDEF', 'smoke-2.0.0');
  await rename(join(root, '.upload-ABCDEF'), join(root, 'smoke-2.0.0'));
  assert.deepEqual(objects.get('/test-registry/archives/' + next.digest), next.bytes);
  assert.match(await service.downloadLink('smoke-2.0.0'), /X-Amz-Signature=/);
  await service.select('s3', { region: 'eu-central-1', bucket: 'test-registry', prefix: 'archives', migrate: true });
  assert.equal(objects.size, 2);
  assert.equal((await readFile(join(dir, 'state', 'storage.json'), 'utf8')).includes(secret), false);
  assert.equal(JSON.stringify(await service.settings()).includes(secret), false);
  await assert.rejects(() => service.select('cdn', { migrate: true }), { status: 503 });
  assert.equal((await service.settings()).selected, 's3');
});

test('requires an operator for settings and serves npm installs through a separate client credential', async t => {
  const { dir, root } = await fixture(t);
  const expected = await release(root, 'smoke-1.0.0', '1.0.0');
  const service = await createRegistryStorage({ packagesRoot: root, stateDirectory: join(dir, 'state') });
  const catalog = installCatalog(root, 'https://registry.example.invalid', service.artifact);
  const origin = await listen(t, registryServer({ service, catalog, installToken: 'fixture-client',
    async verifyAdmin(value) { return value === 'Bearer allowed.fixture.operator'; } }));
  const settings = origin + '/v1/registry/storage';
  assert.equal((await fetch(settings)).status, 401);
  assert.equal((await fetch(settings, { headers: { authorization: 'Bearer wrong.fixture.operator' } })).status, 403);
  const allowed = await fetch(settings, { headers: { authorization: 'Bearer allowed.fixture.operator' } });
  assert.deepEqual((await allowed.json()).providers.map(item => item.id), ['mounted', 'cdn', 's3']);
  const npm = origin + '/npm/%40test%2fsmoke';
  assert.equal((await fetch(npm)).status, 401);
  const headers = { authorization: 'Bearer fixture-client' };
  const response = await fetch(npm, { headers });
  assert.equal(response.status, 200);
  assert.equal((await response.json())['dist-tags'].latest, '1.0.0');
  const tar = await fetch(origin + '/registry/dist/smoke-1.0.0', { headers });
  assert.deepEqual(Buffer.from(await tar.arrayBuffer()), expected.bytes);
});

test('uses an existing local snapshot for initial import and then observes shared configuration', async t => {
  const { dir, root } = await fixture(t);
  const firstDirectory = join(dir, 'first');
  const secondDirectory = join(dir, 'second');
  const local = await createRegistryStorage({ packagesRoot: root, stateDirectory: firstDirectory });
  await local.select('mounted', { migrate: false });

  let revision = 0;
  let value = null;
  const attachment = {
    async read() { return { revision, state: value && structuredClone(value) }; },
    async commit(state, expectedRevision) {
      assert.equal(expectedRevision, revision);
      value = structuredClone(state);
      revision += 1;
    },
  };
  const first = await createRegistryStorage({ packagesRoot: root, stateDirectory: firstDirectory, attachment });
  const second = await createRegistryStorage({ packagesRoot: root, stateDirectory: secondDirectory, attachment });
  assert.equal((await first.settings()).selected, 'mounted');
  await first.select('mounted', { migrate: false });
  assert.equal(revision, 1);
  assert.equal((await second.settings()).selected, 'mounted');
  const published = await release(root, '.upload-ABCDEF', '2.0.0');
  await second.stageUpload('.upload-ABCDEF', 'smoke-2.0.0');
  assert.equal(revision, 2);
  assert.equal(value.destinations['smoke-2.0.0'].digest, published.digest);
  assert.equal(JSON.parse(await readFile(join(firstDirectory, 'storage.json'), 'utf8')).destinations['smoke-2.0.0'], undefined);
});

test('protects the shared assignment snapshot with the registry operator check', async t => {
  const { dir, root } = await fixture(t);
  const service = await createRegistryStorage({ packagesRoot: root, stateDirectory: join(dir, 'state') });
  const state = { version: 1, assignments: [], grace: {}, descriptions: {} };
  const attachment = {
    async assignmentState() { return { revision: 1, state }; },
    async commitAssignments(input) {
      assert.deepEqual(input, { expected_revision: 1, state });
      return { revision: 2, state };
    },
  };
  const origin = await listen(t, registryServer({ service, attachment, verifyAdmin: async token => token === 'Bearer valid.test.admin' }));
  const endpoint = origin + '/v1/registry/assignments';
  assert.equal((await fetch(endpoint)).status, 401);
  assert.equal((await fetch(endpoint, { headers: { authorization: 'Bearer invalid.test.admin' } })).status, 403);
  const headers = { authorization: 'Bearer valid.test.admin', 'content-type': 'application/json' };
  assert.deepEqual(await (await fetch(endpoint, { headers })).json(), { revision: 1, state });
  const response = await fetch(endpoint, { method: 'PUT', headers, body: JSON.stringify({ expected_revision: 1, state }) });
  assert.equal(response.status, 200);
  assert.deepEqual(await response.json(), { revision: 2, state });
});
