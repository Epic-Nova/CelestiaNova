import { isAbsolute, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';

export const assets = fileURLToPath(new URL('../', import.meta.url));
export const extensions = resolve(assets, '../../../..');
export const root = resolve(process.argv[2] ?? process.cwd());

export function requireWorkspace() {
    if (!process.argv[2] || !isAbsolute(process.argv[2])) {
        throw new Error('Select the absolute Celestia infrastructure operator workspace.');
    }
}
