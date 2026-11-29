import { randomUUID } from 'node:crypto';
import { open, rename, unlink, writeFile } from 'node:fs/promises';
import { join } from 'node:path';
import { setTimeout as delay } from 'node:timers/promises';
import { trustedOrigin } from './keyforge.mjs';

const opaqueToken = /^[A-Za-z0-9_-]{43}$/;
const stopped = new AbortController();
for (const signal of ['SIGINT', 'SIGTERM']) process.on(signal, () => stopped.abort());

async function readOpaqueToken(path) {
  const file = await open(path, 'r');
  try {
    const info = await file.stat();
    if (!info.isFile() || info.size > 64) throw new Error('invalid_credential_file');
    const value = (await file.readFile('utf8')).trim();
    if (!opaqueToken.test(value)) throw new Error('invalid_workload_credential');
    return value;
  } finally { await file.close(); }
}

async function replacePrivateFile(destination, value) {
  const staged = destination + '.' + randomUUID();
  try {
    await writeFile(staged, value + '\n', { flag: 'wx', mode: 0o600 });
    await rename(staged, destination);
  } finally { await unlink(staged).catch(error => { if (error.code !== 'ENOENT') throw error; }); }
}

async function post(url, input, bearer, jose = false) {
  const response = await fetch(url, {
    method: 'POST',
    redirect: 'error',
    signal: AbortSignal.any([stopped.signal, AbortSignal.timeout(8000)]),
    headers: {
      'content-type': 'application/json',
      accept: jose ? 'application/jose' : 'application/json',
      ...(bearer && { authorization: 'Bearer ' + bearer }),
    },
    body: JSON.stringify(input),
  });
  if (!response.ok) {
    await response.body?.cancel();
    throw new Error('workload_authority_unavailable');
  }
  const chunks = [];
  let length = 0;
  for await (const chunk of response.body) {
    length += chunk.length;
    if (length > 32768) throw new Error('workload_authority_response_too_large');
    chunks.push(chunk);
  }
  const body = Buffer.concat(chunks).toString('utf8');
  return jose ? body : JSON.parse(body);
}

async function run() {
  const env = process.env;
  const isolated = env.REGISTRY_ISOLATED_DEV === 'true';
  const keyForge = trustedOrigin(env.REGISTRY_KEYFORGE_ORIGIN, isolated ? ['http://keyforge:8070'] : []);
  const auth = trustedOrigin(env.REGISTRY_AUTH_ORIGIN, isolated ? ['http://auth-api:8080'] : []);
  const shard = env.REGISTRY_KEYFORGE_SHARD ?? '';
  const instance = env.REGISTRY_KEYFORGE_INSTANCE ?? '';
  if (!/^[a-z0-9][a-z0-9._-]{1,95}$/.test(shard) || !/^[a-z0-9][a-z0-9._:-]{0,127}$/.test(instance)) {
    throw new Error('invalid_registry_identity');
  }
  const identity = { shard_id: shard, instance_id: instance };
  const leaseFile = join('/var/lib/registry-identity', 'lease-token');
  const output = join('/run/registry-identity', 'workload-token');
  let lease = await readOpaqueToken(leaseFile).catch(error => {
    if (error.code !== 'ENOENT') throw error;
  });
  if (!lease) {
    const enrollment = await readOpaqueToken('/run/secrets/registry-enrollment');
    const registered = await post(keyForge + '/v1/register', identity, enrollment);
    lease = registered.lease_token;
    if (typeof lease !== 'string' || !opaqueToken.test(lease)) throw new Error('invalid_registry_lease');
    await replacePrivateFile(leaseFile, lease);
  }

  let refreshAt = 0;
  while (!stopped.signal.aborted) {
    await post(keyForge + '/v1/heartbeat', identity, lease);
    if (Date.now() >= refreshAt) {
      const envelope = await post(auth + '/api/v1/server-login', { application_id: shard, instance_id: instance }, null, true);
      const { token } = await post(keyForge + '/v1/decrypt', { ...identity, ciphertext: envelope }, lease);
      if (typeof token !== 'string' || !/^[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+$/.test(token)) throw new Error('invalid_workload_token');
      const claims = JSON.parse(Buffer.from(token.split('.')[1], 'base64url').toString('utf8'));
      const expires = claims.exp * 1000;
      if (claims.application_id !== shard || claims.instance_id !== instance || claims.token_use !== 'workload' ||
          !Number.isSafeInteger(expires) || expires <= Date.now() + 5000) throw new Error('invalid_registry_workload_claims');
      await replacePrivateFile(output, token);
      refreshAt = expires - Math.min(30000, Math.floor((expires - Date.now()) / 2));
    }
    await delay(Math.max(500, Math.min(15000, refreshAt - Date.now())), undefined, { signal: stopped.signal });
  }
}

run().catch(() => {
  if (!stopped.signal.aborted) {
    process.stderr.write('The Registry workload identity could not be established or renewed.\n');
    process.exitCode = 1;
  }
});
