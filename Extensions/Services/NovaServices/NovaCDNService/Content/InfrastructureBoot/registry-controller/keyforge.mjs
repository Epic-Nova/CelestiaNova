import { open } from 'node:fs/promises';

export function trustedOrigin(value, devAllowlist = []) {
  const url = new URL(value);
  if (url.username || url.password || url.pathname !== '/' || url.search || url.hash ||
      (url.protocol !== 'https:' && !devAllowlist.includes(url.origin))) throw new Error('invalid_service_origin');
  return url.origin;
}

export function keyForgeVault({ url, shard, bearerFile, isolated = false }) {
  const origin = trustedOrigin(url, isolated ? ['http://keyforge:8070'] : []);
  if (!/^[a-z0-9][a-z0-9._-]{1,95}$/i.test(shard)) throw new Error('invalid_registry_shard');
  async function workloadToken() {
    const file = await open(bearerFile, 'r');
    let bearer;
    try {
      const info = await file.stat();
      if (!info.isFile() || info.size < 32 || info.size > 16384) throw new Error('invalid_workload_token_file');
      bearer = (await file.readFile('utf8')).trim();
    } finally { await file.close(); }
    if (!/^[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+$/.test(bearer)) throw new Error('invalid_workload_token');
    return bearer;
  }
  async function access(operation, reference, value) {
    if (!/^registry\.s3\.[a-f0-9]{32}$/.test(reference)) throw new Error('invalid_secret_reference');
    const bearer = await workloadToken();
    const response = await fetch(origin + '/v1/kvs/' + operation, {
      method: 'POST', redirect: 'error', signal: AbortSignal.timeout(5000),
      headers: { 'content-type': 'application/json', authorization: 'Bearer ' + bearer },
      body: JSON.stringify({ shard_id: shard, key: reference, ...(operation === 'write' ? { value } : {}) }),
    });
    if (!response.ok) { await response.body?.cancel(); throw new Error('keyforge_request_denied'); }
    return response.json();
  }
  return {
    workloadToken,
    async ready() {
      const bearer = await workloadToken();
      const claims = JSON.parse(Buffer.from(bearer.split('.')[1], 'base64url').toString('utf8'));
      return claims.application_id === shard && claims.token_use === 'workload'
        && Number.isSafeInteger(claims.exp) && claims.exp * 1000 > Date.now();
    },
    async put(reference, value) { await access('write', reference, value); },
    async get(reference) { return (await access('read', reference)).value; },
  };
}
