import { spawnSync } from 'node:child_process';
import { existsSync, lstatSync, mkdirSync, readFileSync, realpathSync, writeFileSync } from 'node:fs';
import { join, posix } from 'node:path';

export const project = 'infrastructureboot';

function identity(path) {
    const portable = path.replaceAll('\\', '/').replace(/^\/mnt\/([a-z])\//i, '$1:/');
    const normalized = posix.normalize(portable);
    return /^[a-z]:\//i.test(normalized) ? normalized.toLowerCase() : normalized;
}

function readDocker(args, cwd, env) {
    const result = spawnSync('docker', args, {
        cwd, env, shell: false, windowsHide: true, encoding: 'utf8', timeout: 10_000,
        stdio: ['ignore', 'pipe', 'pipe'], maxBuffer: 32 * 1024,
    });
    if (result.error || result.status !== 0) {
        throw new Error('Could not verify the local Docker endpoint and workspace.');
    }
    return result.stdout.trim();
}

export function selectLocalDocker(workspace, { claim = false } = {}) {
    const canonical = realpathSync(workspace);
    const owner = identity(canonical);
    const env = { ...process.env };
    const host = !env.DOCKER_CONTEXT && env.DOCKER_HOST
        ? env.DOCKER_HOST
        : readDocker(['context', 'inspect', '--format', '{{.Endpoints.docker.Host}}'], canonical, env);
    const localEndpoint = process.platform === 'win32'
        ? /^npipe:\/\/\/\/\.\/pipe\/[A-Za-z0-9_.-]+$/
        : /^unix:\/\/\/[^\x00-\x20?#]+$/;
    if (host.length > 1024 || !localEndpoint.test(host)) {
        throw new Error('Select a local Docker Unix socket or Windows named pipe.');
    }
    delete env.DOCKER_CONTEXT;
    delete env.DOCKER_HOST;
    delete env.BUILDKIT_HOST;
    delete env.BUILDX_BUILDER;
    const prefix = ['--host', host];
    const label = 'label=com.docker.compose.project=' + project;
    const labels = readDocker([...prefix, 'ps', '-a', '--filter', label, '--format',
        '{{.Label "com.docker.compose.project.working_dir"}}\t{{.Label "com.docker.compose.service"}}'], canonical, env);
    const containers = labels ? labels.split(/\r?\n/).map(line => line.split('\t')) : [];
    if (containers.some(([existing, service]) => identity(existing) !== owner || !service)) {
        throw new Error('The existing Docker project belongs to a different operator workspace.');
    }
    const runtime = join(canonical, '.runtime');
    const identityPath = join(runtime, 'celestia-compose-owner.json');
    const binding = JSON.stringify({ schema_version: 1, project, workspace: owner }) + '\n';
    if (existsSync(identityPath)) {
        const metadata = lstatSync(identityPath);
        if (!metadata.isFile() || metadata.size > 4096 || readFileSync(identityPath, 'utf8') !== binding) {
            throw new Error('The saved infrastructure ownership record does not match this workspace.');
        }
    } else if (containers.length === 0) {
        const volumes = readDocker([...prefix, 'volume', 'ls', '--filter', label, '--quiet'], canonical, env);
        if (volumes) throw new Error('The existing Docker project volumes have no matching operator workspace record.');
    }
    if (claim && !existsSync(identityPath)) {
        mkdirSync(runtime, { recursive: true, mode: 0o700 });
        try {
            writeFileSync(identityPath, binding, { flag: 'wx', mode: 0o600, flush: true });
        } catch (error) {
            if (error.code !== 'EEXIST' || readFileSync(identityPath, 'utf8') !== binding) throw error;
        }
    }
    return { prefix, env, services: new Set(containers.map(([, service]) => service)) };
}
