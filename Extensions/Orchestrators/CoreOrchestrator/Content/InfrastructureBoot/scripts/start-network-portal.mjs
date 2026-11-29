import { spawn } from 'node:child_process';
import { existsSync, readFileSync } from 'node:fs';
import { resolve } from 'node:path';
import { prepareRuntime } from './bootstrap.mjs';
import { requireWorkspace, root } from './workspace.mjs';

requireWorkspace();
const portal = resolve(root, '../EpicNovaWebFoundation/apps/network-portal');
const entrypoint = resolve(portal, 'dist/server/entry.mjs');
const identity = resolve(root, '.runtime/portal-nova-id');
const sandbox = resolve(root, '.runtime/active-portal-sandbox');
if (!existsSync(entrypoint)) throw new Error('Build Epic Nova Network Portal before starting the local server.');
prepareRuntime();

const port = Number(process.env.INFRA_PORTAL_PORT ?? '4321');
if (!Number.isInteger(port) || port < 1 || port > 65535) throw new Error('Invalid local portal port.');
const environment = process.env.EPIC_NOVA_PORTAL_ENVIRONMENT ??
    (existsSync(sandbox) && readFileSync(sandbox, 'utf8').trim() === 'development' ? 'development' : 'production');
let registryControl = process.env.EPIC_NOVA_PACKAGE_STORAGE_CONTROL_ORIGIN;
if (!registryControl && environment === 'development') {
    const registryPort = Number(process.env.INFRA_REGISTRY_CONTROL_PORT ?? '18076');
    if (Number.isInteger(registryPort) && registryPort > 0 && registryPort <= 65535) {
        const local = 'http://127.0.0.1:' + registryPort;
        const ready = await fetch(local + '/healthz', { signal: AbortSignal.timeout(1500), redirect: 'error' })
            .then(async response => {
                await response.body?.cancel();
                return response.ok;
            }).catch(() => false);
        if (ready) registryControl = local;
    }
}
const composeEnv = resolve(root, '.runtime/compose.env');
const localRegistry = environment === 'development' && Boolean(registryControl);
const registryShared = localRegistry && (process.env.REGISTRY_SHARED_ASSIGNMENTS === 'true' ||
    (process.env.REGISTRY_SHARED_ASSIGNMENTS === undefined && existsSync(composeEnv) &&
        /^REGISTRY_SHARED_ASSIGNMENTS=true\r?$/m.test(readFileSync(composeEnv, 'utf8'))));
const sharedAssignments = process.env.EPIC_NOVA_PACKAGE_ASSIGNMENTS_SHARED ?? (registryShared ? 'true' : undefined);
const child = spawn(process.execPath, [entrypoint], {
    cwd: portal,
    stdio: 'inherit',
    windowsHide: true,
    env: {
        ...process.env,
        HOST: '127.0.0.1',
        PORT: String(port),
        EPIC_NOVA_PORTAL_ENVIRONMENT: environment,
        ...(registryControl && { EPIC_NOVA_PACKAGE_STORAGE_CONTROL_ORIGIN: registryControl }),
        ...(sharedAssignments && {
            EPIC_NOVA_PACKAGE_ASSIGNMENTS_SHARED: sharedAssignments,
            EPIC_NOVA_PACKAGE_ASSIGNMENTS_IMPORT_LOCAL: process.env.EPIC_NOVA_PACKAGE_ASSIGNMENTS_IMPORT_LOCAL ?? 'true',
        }),
        EPIC_NOVA_LEGACY_REGISTRY_PACKAGES: process.env.EPIC_NOVA_LEGACY_REGISTRY_PACKAGES ??
            resolve(root, '.runtime/artifacts/packages'),
        EPIC_NOVA_ENDPOINT_TEST_LOCAL_INSTANCES: 'novagatewayservice/local-gateway-1,auth-api/local-auth-1,celestia-primary/local-primary',
        EPIC_NOVA_NOVA_ID_CLIENT_ID: readFileSync(resolve(identity, 'client-id'), 'utf8').trim(),
        EPIC_NOVA_NOVA_ID_CLIENT_SECRET_FILE: resolve(identity, 'client-secret'),
        EPIC_NOVA_NOVA_ID_SESSION_KEY_FILE: resolve(identity, 'session-key'),
    },
});
for (const signal of ['SIGINT', 'SIGTERM']) process.on(signal, () => child.kill());
child.on('error', () => { console.error('The local Portal process could not start.'); process.exitCode = 1; });
child.on('exit', code => { process.exitCode = code ?? 1; });
