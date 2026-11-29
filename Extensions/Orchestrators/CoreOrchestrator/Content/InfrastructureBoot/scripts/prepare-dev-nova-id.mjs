import { existsSync, readFileSync, writeFileSync } from 'node:fs';
import { resolve } from 'node:path';
import { prepareRuntime } from './bootstrap.mjs';
import { requireWorkspace, root } from './workspace.mjs';

requireWorkspace();
prepareRuntime();
const target = resolve(root, '.runtime/dev-nova-id-reset-callbacks.json');
if (!existsSync(target)) {
    const client = readFileSync(resolve(root, '.runtime/portal-nova-id/client-id'), 'utf8').trim();
    if (!/^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/.test(client)) {
        throw new Error('The Dev Sandbox portal client identifier is invalid.');
    }
    writeFileSync(target, JSON.stringify({ [client]: 'http://127.0.0.1:4321/network/login/' }) + '\n',
        { flag: 'wx', mode: 0o600, flush: true });
}
console.log('Dev Sandbox password recovery callback is ready.');
