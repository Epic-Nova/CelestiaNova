import { RegistryError } from './storage.mjs';
import { trustedOrigin } from './keyforge.mjs';

const limit = 1048576 + 16384;
export function attachmentState({ origin, shard, workloadToken, isolated = false }) {
  const url = trustedOrigin(origin, isolated ? ['http://auth-api:8080'] : [])
    + '/api/v1/internal/package-registry/' + encodeURIComponent(shard) + '/state';

  async function request(method, value) {
    const body = value === undefined ? undefined : JSON.stringify(value);
    if (body !== undefined && Buffer.byteLength(body) > limit) throw new RegistryError(413, 'registry_attachment_size_limit');
    const token = await workloadToken().catch(() => { throw new RegistryError(503, 'registry_identity_not_ready'); });
    const response = await fetch(url, {
      method, body, redirect: 'error', signal: AbortSignal.timeout(8000),
      headers: { accept: 'application/json', authorization: 'Bearer ' + token, ...(body && { 'content-type': 'application/json' }) },
    });
    if (!response.ok) {
      await response.body?.cancel();
      if (response.status === 409) throw new RegistryError(409, 'registry_revision_conflict');
      if (response.status === 413) throw new RegistryError(413, 'registry_attachment_size_limit');
      throw new RegistryError(503, 'registry_attachment_unavailable');
    }
    const chunks = [];
    let count = 0;
    for await (const chunk of response.body) {
      count += chunk.length;
      if (count > limit) throw new RegistryError(503, 'registry_attachment_size_limit');
      chunks.push(chunk);
    }
    const snapshot = JSON.parse(Buffer.concat(chunks).toString('utf8'));
    if (!Number.isSafeInteger(snapshot.revision) || snapshot.revision < 0
      || !snapshot.storage || snapshot.storage.schema_version !== 1 || !snapshot.destinations) {
      throw new RegistryError(503, 'invalid_registry_attachment');
    }
    return { state: { ...snapshot.storage, destinations: snapshot.destinations }, revision: snapshot.revision };
  }

  return {
    read: () => request('GET'),
    commit: ({ destinations, ...storage }, expected_revision) => request('PUT', { expected_revision, storage, destinations }),
  };
}
