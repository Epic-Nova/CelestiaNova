import { spawnSync } from 'node:child_process';
import { existsSync } from 'node:fs';
import { basename, dirname, posix, resolve } from 'node:path';

const wsl = ['-d', 'Ubuntu-24.04'];
const options = {
    shell: false, windowsHide: true, encoding: 'utf8', timeout: 6_500,
    maxBuffer: 256 * 1024, stdio: ['ignore', 'pipe', 'pipe'],
};

export const roleReleases = {
    keyforge: '.runtime/celestia-keyforge-shipping',
    gateway: '.runtime/celestia-gateway-shipping',
};

export function findCelestia(directory) {
    const candidates = process.platform === 'win32'
        ? ['bin/CelestiaNova.exe', 'bin/CelestiaNova-Production.exe', 'CelestiaNova-Shipping.exe', 'CelestiaNova.exe', 'bin/CelestiaNova']
        : ['bin/CelestiaNova', 'CelestiaNova'];
    return candidates.map((candidate) => resolve(directory, candidate)).find(existsSync);
}

export function releaseDirectory(root, role) {
    const override = role === 'keyforge' ? process.env.CELESTIA_KEYFORGE_RELEASE_DIRECTORY : process.env.CELESTIA_GATEWAY_RELEASE_DIRECTORY;
    return resolve(root, override ?? roleReleases[role]);
}

function wslPath(value) {
    if (value.startsWith('/') && !value.startsWith('//')) return value;
    const result = spawnSync('wsl.exe', [...wsl, '--exec', 'wslpath', '-a', '-u', value], options);
    if (result.error || result.status !== 0 || !result.stdout?.trim().startsWith('/')) {
        throw new Error('The Linux Shipping executable requires WSL Ubuntu-24.04.');
    }
    return result.stdout.trim();
}

export function runCelestia(executable, arguments_, { timeout = options.timeout, runtimeDirectory } = {}) {
    const useWsl = process.platform === 'win32' && !/\.exe$/i.test(executable);
    const paths = useWsl ? posix : { basename, dirname };
    const program = useWsl ? wslPath(executable) : executable;
    const directory = paths.dirname(program);
    const cwd = ['bin', 'binaries'].includes(paths.basename(directory).toLowerCase()) ? paths.dirname(directory) : directory;
    let args = arguments_;
    let runtimeEnvironment = {};
    if (runtimeDirectory) {
        const target = useWsl ? wslPath(runtimeDirectory) : runtimeDirectory;
        const boot = target + '/.celestia-bootstrap';
        runtimeEnvironment = { CELESTIA_RUNTIME_ROOT: boot, CELESTIA_LOG_DIRECTORY: boot + '/logs' };
        args = [...arguments_, target, '--status-file', boot + '/status.json'];
    }
    if (useWsl) {
        const environment = Object.entries(runtimeEnvironment).map(([key, value]) => key + '=' + value);
        const invocation = environment.length ? ['env', ...environment, program, ...args] : [program, ...args];
        return spawnSync('wsl.exe', [...wsl, '--cd', cwd, '--exec', ...invocation], { ...options, timeout });
    }
    return spawnSync(program, args, { ...options, timeout, cwd, env: { ...process.env, ...runtimeEnvironment } });
}
