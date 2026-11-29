import { createServer } from 'node:http';
import { createReadStream } from 'node:fs';
import { open } from 'node:fs/promises';
import { timingSafeEqual } from 'node:crypto';
import { pipeline } from 'node:stream/promises';
import { installCatalog } from './install-catalog.mjs';
import { createRegistryStorage, RegistryError } from './storage.mjs';
import { keyForgeVault, trustedOrigin } from './keyforge.mjs';
import { attachmentState } from './attachment-state.mjs';

function reply(response, status, value) {
  response.writeHead(status, { 'content-type': 'application/json', 'cache-control': 'no-store',
    'x-content-type-options': 'nosniff' });
  response.end(JSON.stringify(value));
}

async function readInput(request, maximum = 16384) {
  if (request.headers['content-type'] !== 'application/json') throw new RegistryError(415, 'invalid_content_type');
  const chunks = [];
  let size = 0;
  for await (const chunk of request) {
    size += chunk.length;
    if (size > maximum) throw new RegistryError(413, 'request_too_large');
    chunks.push(chunk);
  }
  try {
    const value = JSON.parse(new TextDecoder('utf-8', { fatal: true }).decode(Buffer.concat(chunks)));
    if (!value || typeof value !== 'object' || Array.isArray(value)) throw new Error();
    return value;
  } catch { throw new RegistryError(400, 'invalid_json'); }
}

function sameSecret(left, right) {
  if (typeof left !== 'string' || !right) return false;
  const candidate = Buffer.from(left);
  const expected = Buffer.from(right);
  return candidate.length === expected.length && timingSafeEqual(candidate, expected);
}

export function registryServer({ service, verifyAdmin, catalog, installToken, attachment }) {
  const listener = createServer({ requestTimeout: 15000, headersTimeout: 10000 }, async (request, response) => {
    const route = request.url;
    const method = request.method;
    if (method === 'GET' && route === '/healthz') return reply(response, 200, { status: 'ok' });
    const installerRoute = method === 'GET' && (route.startsWith('/npm/') || route.startsWith('/composer/') || route.startsWith('/registry/dist/'));
    if (installerRoute && catalog) {
      if (installToken && !sameSecret(request.headers.authorization, 'Bearer ' + installToken)) return reply(response, 401, { error: 'sign_in_required' });
      try {
        if (route === '/composer/packages.json') return reply(response, 200, catalog.root());
        const php = route.startsWith('/composer/p2/') && route.endsWith('.json');
        const js = route.startsWith('/npm/');
        if (php || js) {
          const name = decodeURIComponent(php ? route.slice('/composer/p2/'.length, -5) : route.slice('/npm/'.length));
          const document = await catalog.packument(php ? 'composer' : 'npm', name);
          if (document) return reply(response, 200, document);
          return reply(response, 404, { error: 'package_not_found' });
        }
        if (route.startsWith('/registry/dist/')) {
          const key = decodeURIComponent(route.slice('/registry/dist/'.length));
          const artifact = await service.artifact(key);
          if (!artifact.source.endsWith('.tgz') && !artifact.source.endsWith('.zip')) return reply(response, 404, { error: 'package_not_found' });
          const remote = await service.downloadLink(key);
          if (remote) {
            response.writeHead(302, { location: remote, 'cache-control': 'private, no-store', 'referrer-policy': 'no-referrer' });
            return response.end();
          }
          const cdn = await service.cdnRead(key);
          response.writeHead(200, { 'content-type': 'application/octet-stream', 'content-length': artifact.size,
            'x-content-type-options': 'nosniff', 'cache-control': 'private, no-store' });
          return pipeline(cdn ?? createReadStream(artifact.source), response).catch(() => response.destroy());
        }
      } catch (error) {
        if (error instanceof URIError || error.status === 422 || error.code === 'ENOENT') {
          return reply(response, 404, { error: 'package_not_found' });
        }
        return reply(response, 503, { error: 'registry_operation_unavailable' });
      }
    }
    const settings = route === '/v1/registry/storage';
    const stage = route === '/v1/registry/artifacts/stage';
    const assignments = Boolean(attachment) && route === '/v1/registry/assignments';
    if (!settings && !stage && !assignments) return reply(response, 404, { error: 'not_found' });
    if ((settings || assignments) && method !== 'GET' && method !== 'PUT' || stage && method !== 'POST') {
      return reply(response, 405, { error: 'method_not_allowed' });
    }

    try {
      const authorization = request.headers.authorization;
      if (!authorization || authorization.length > 16384 || !/^Bearer [A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+$/.test(authorization)) {
        return reply(response, 401, { error: 'sign_in_required' });
      }
      const permitted = await verifyAdmin(authorization);
      if (!permitted) return reply(response, 403, { error: 'network_administrator_required' });
      if (method === 'GET') return reply(response, 200, await (assignments ? attachment.assignmentState() : service.settings()));
      const input = await readInput(request, assignments ? 262144 : undefined);
      if (assignments) return reply(response, 200, await attachment.commitAssignments(input));
      if (settings && Object.keys(input).length === 2 && typeof input.provider === 'string') {
        return reply(response, 200, await service.select(input.provider, input.values));
      }
      if (stage && Object.keys(input).length === 2 && typeof input.staged === 'string' && typeof input.key === 'string') {
        return reply(response, 200, await service.stageUpload(input.staged, input.key));
      }
      return reply(response, 422, { error: 'invalid_request' });
    } catch (error) {
      return reply(response, error instanceof RegistryError ? error.status : 503,
        { error: error instanceof RegistryError ? error.message : 'registry_operation_unavailable' });
    }
  });
  listener.keepAliveTimeout = 4000;
  listener.maxHeadersCount = 24;
  return listener;
}

function serviceOrigin(value, isolated, knownInternal) {
  return trustedOrigin(value, isolated ? [knownInternal] : []);
}

async function main() {
  const env = process.env;
  const isolated = env.REGISTRY_ISOLATED_DEV === 'true';
  const auth = serviceOrigin(env.REGISTRY_AUTH_ORIGIN, isolated, 'http://auth-api:8080');
  const vault = env.REGISTRY_KEYFORGE_ORIGIN ? keyForgeVault({
    url: env.REGISTRY_KEYFORGE_ORIGIN, shard: env.REGISTRY_KEYFORGE_SHARD,
    bearerFile: env.REGISTRY_KEYFORGE_BEARER_FILE, isolated,
  }) : undefined;
  const s3Endpoint = env.REGISTRY_S3_ENDPOINT
    ? serviceOrigin(env.REGISTRY_S3_ENDPOINT, isolated, 'http://registry-s3-test:9000') : undefined;
  const { REGISTRY_INSTALL_ORIGIN: installOrigin, REGISTRY_INSTALL_TOKEN_FILE: installTokenFile } = env;
  const localhostInstaller = isolated && /^http:\/\/127\.0\.0\.1:[0-9]{1,5}$/.test(installOrigin);
  const publicInstallerOrigin = installOrigin ? trustedOrigin(installOrigin, localhostInstaller ? [installOrigin] : []) : undefined;
  const readToken = async (file) => {
    if (!file) return undefined;
    const credential = await open(file, 'r');
    try {
      const info = await credential.stat();
      if (!info.isFile() || info.size < 32 || info.size > 130) throw new Error('invalid_service_token');
      const value = (await credential.readFile('utf8')).trim();
      if (!/^[A-Za-z0-9_-]{32,128}$/.test(value)) throw new Error('invalid_service_token');
      return value;
    } finally { await credential.close(); }
  };
  const installToken = await readToken(installTokenFile);
  if (publicInstallerOrigin && !installToken && !isolated) throw new Error('installer_token_required');
  const shared = env.REGISTRY_SHARED_STATE === 'true';
  const sharedAssignments = shared || env.REGISTRY_SHARED_ASSIGNMENTS === 'true';
  if (sharedAssignments && !vault) throw new Error('registry_attachment_requires_workload_identity');
  const attachment = sharedAssignments
    ? attachmentState({ origin: auth, shard: env.REGISTRY_KEYFORGE_SHARD, workloadToken: vault.workloadToken, isolated })
    : undefined;
  const service = await createRegistryStorage({
    attachment: shared ? attachment : undefined,
    packagesRoot: env.REGISTRY_PACKAGES_ROOT,
    stateDirectory: env.REGISTRY_STATE_DIRECTORY,
    vault, s3Endpoint,
    cdn: { directory: env.REGISTRY_CDN_OBJECT_ROOT, origin: env.REGISTRY_CDN_READ_ORIGIN,
      bearer: await readToken(env.REGISTRY_CDN_BEARER_FILE), isolated },
  });
  const catalog = publicInstallerOrigin ? installCatalog(env.REGISTRY_PACKAGES_ROOT, publicInstallerOrigin, service.artifact) : undefined;
  const listener = registryServer({ service, catalog, installToken, attachment, async verifyAdmin(authorization) {
    const response = await fetch(auth + '/api/v1/network-admin/applications?per_page=1', {
      signal: AbortSignal.timeout(4500), redirect: 'error',
      headers: { authorization, accept: 'application/json' },
    });
    await response.body?.cancel();
    if (response.ok) return true;
    if ([401, 403].includes(response.status)) return false;
    throw new RegistryError(503, 'authorization_unavailable');
  } });
  const port = Number(env.REGISTRY_PORT ?? 8076);
  if (!Number.isInteger(port) || port < 1 || port > 65535) throw new Error();
  listener.listen(port, env.REGISTRY_BIND_ADDRESS ?? '127.0.0.1');
}

if (process.argv[1] && process.argv[1].replaceAll('\\', '/').endsWith('/server.mjs')) {
  main().catch(() => { process.stderr.write('Registry controller initialization failed.\n'); process.exitCode = 1; });
}
