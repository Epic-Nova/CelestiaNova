import { spawnSync } from 'node:child_process';
import {
    closeSync, constants, fstatSync, lstatSync, mkdtempSync, openSync, readSync,
    realpathSync, rmSync, rmdirSync, statSync, writeFileSync,
} from 'node:fs';
import { isIPv4 } from 'node:net';
import { tmpdir } from 'node:os';
import { isAbsolute, join, sep } from 'node:path';

const receiver = '/usr/local/lib/celestianova/receive-infrastructure-release';
const maximumTrustBytes = 1024 * 1024;
const maximumRequestBytes = 2 * 1024 * 1024 * 1024;
const maximumReceiptBytes = 64 * 1024;
const destinationLabel = /^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$/;
const hostKeyTypes = new Set([
    'ssh-ed25519', 'ssh-rsa', 'ecdsa-sha2-nistp256', 'ecdsa-sha2-nistp384', 'ecdsa-sha2-nistp521',
    'sk-ssh-ed25519@openssh.com', 'sk-ecdsa-sha2-nistp256@openssh.com',
]);

export function isRemoteHost(host) {
    if (typeof host !== 'string' || !host.length || host.length > 253 || host === 'local' || /[^a-z0-9.-]/u.test(host)) return false;
    if (/^[0-9.]+$/.test(host)) return isIPv4(host);
    return host.split('.').every((label) => destinationLabel.test(label));
}

function openRegularFile(path, maximum, message) {
    let descriptor;
    try {
        if (typeof path !== 'string' || !isAbsolute(path) || path.length > 4096
            || /[\u0000-\u001f\u007f]/u.test(path) || !lstatSync(path).isFile()) throw new Error();
        descriptor = openSync(path, constants.O_RDONLY | (constants.O_NOFOLLOW ?? 0) | (constants.O_NONBLOCK ?? 0));
        const status = fstatSync(descriptor);
        if (!status.isFile() || !status.size || status.size > maximum) throw new Error();
        return { descriptor, size: status.size };
    } catch {
        if (descriptor !== undefined) closeSync(descriptor);
        throw new Error(message);
    }
}

function validHostKey(type, key) {
    if (!hostKeyTypes.has(type) || !/^[A-Za-z0-9+/]+={0,2}$/.test(key)) return false;
    const wire = Buffer.from(key, 'base64');
    return wire.toString('base64') === key && wire.length > 4 + type.length
        && wire.readUInt32BE(0) === type.length && wire.subarray(4, 4 + type.length).toString('ascii') === type;
}

function readHostPins(path, host, port) {
    const message = 'Use a dedicated SSH host-key pin file with exact entries for this destination.';
    const { descriptor, size } = openRegularFile(path, maximumTrustBytes, message);
    try {
        const contents = Buffer.alloc(size + 1);
        let offset = 0;
        while (offset < contents.length) {
            const count = readSync(descriptor, contents, offset, contents.length - offset, null);
            if (!count) break;
            offset += count;
        }
        if (offset !== size) throw new Error();
        const expected = port === 22 ? host : `[${host}]:${port}`;
        const pins = [];
        for (const line of contents.subarray(0, size).toString('utf8').split(/\r?\n/)) {
            const entry = line.trim();
            if (!entry || entry.startsWith('#')) continue;
            const [name, type, key] = entry.split(/[ \t]+/, 3);
            if (name !== expected || !key || !validHostKey(type, key)) throw new Error();
            pins.push(`${name} ${type} ${key}`);
        }
        if (!pins.length) throw new Error();
        return `${pins.join('\n')}\n`;
    } catch {
        throw new Error(message);
    } finally {
        closeSync(descriptor);
    }
}

function localAgent() {
    if (process.platform !== 'linux') throw new Error('Run remote SSH provisioning from Linux with an active SSH agent.');
    try {
        const socket = process.env.SSH_AUTH_SOCK;
        if (!socket || !isAbsolute(socket)) throw new Error();
        const resolved = realpathSync(socket);
        const status = statSync(resolved);
        if (!status.isSocket() || status.uid !== process.getuid()) throw new Error();
        return resolved;
    } catch {
        throw new Error('Start the operator’s local SSH agent and load an authorized identity before provisioning.');
    }
}

function privateTemporaryDirectory() {
    const base = process.platform === 'linux' ? '/tmp' : tmpdir();
    if (process.platform === 'linux') {
        const status = lstatSync(base);
        if (!status.isDirectory() || status.uid !== 0 || ((status.mode & 0o022) && !(status.mode & 0o1000))) {
            throw new Error('The system temporary directory cannot protect the SSH host-key pin.');
        }
    }
    return mkdtempSync(join(base, 'celestia-ssh-'));
}

function sshArguments(host, port, user, pins) {
    const normalized = pins.split(sep).join('/');
    if (!/^(?:[A-Za-z]:)?\/[^"\\%$\u0000-\u001f\u007f]+$/u.test(normalized)) {
        throw new Error('Invalid temporary SSH host-key pin path.');
    }
    const options = [
        'BatchMode=yes', 'PreferredAuthentications=publickey', 'PubkeyAuthentication=yes',
        'IdentityAgent=SSH_AUTH_SOCK', 'IdentityFile=none', 'IdentitiesOnly=no', 'PKCS11Provider=none',
        'PasswordAuthentication=no', 'KbdInteractiveAuthentication=no', 'GSSAPIAuthentication=no',
        'HostbasedAuthentication=no', 'NumberOfPasswordPrompts=0',
        'StrictHostKeyChecking=yes', `UserKnownHostsFile="${normalized}"`, 'GlobalKnownHostsFile=none',
        'CheckHostIP=no', 'VerifyHostKeyDNS=no', 'UpdateHostKeys=no', 'CanonicalizeHostname=no',
        'ForwardAgent=no', 'ForwardX11=no', 'ClearAllForwardings=yes', 'PermitLocalCommand=no',
        'ProxyCommand=none', 'ProxyJump=none', 'ControlMaster=no', 'ControlPath=none', 'ControlPersist=no',
        'ConnectTimeout=10', 'ServerAliveInterval=15', 'ServerAliveCountMax=2',
    ];
    return [
        '-F', 'none', '-T', ...options.flatMap((option) => ['-o', option]),
        '-p', String(port), '-l', user, '--', host, receiver,
    ];
}

export class SshAgentSession {
    #host;
    #port;
    #user;
    #pins;
    #runProcess;
    #resolveAgent;

    constructor({ host, port = 22, user, knownHostsFile }, { runProcess = spawnSync, resolveAgent = localAgent } = {}) {
        if (!isRemoteHost(host) || !Number.isInteger(port) || port < 1 || port > 65535
            || typeof user !== 'string' || !/^[a-z_][a-z0-9_-]{0,31}$/.test(user)) {
            throw new Error('Invalid SSH destination hostname, port or account.');
        }
        this.#host = host;
        this.#port = port;
        this.#user = user;
        this.#pins = readHostPins(knownHostsFile, host, port);
        this.#runProcess = runProcess;
        this.#resolveAgent = resolveAgent;
    }

    run(operation, requestPath) {
        if (operation !== 'stage-shipping') throw new Error('Unsupported SSH provisioning operation.');
        const agentSocket = this.#resolveAgent();
        const input = openRegularFile(requestPath, maximumRequestBytes, 'Use a readable, bounded SSH release request file.');
        try {
            const directory = privateTemporaryDirectory();
            const pinPath = join(directory, 'known_hosts');
            try {
                writeFileSync(pinPath, this.#pins, { flag: 'wx', mode: 0o600 });
                const args = sshArguments(this.#host, this.#port, this.#user, pinPath);
                const result = this.#runProcess('/usr/bin/ssh', args, {
                    shell: false,
                    stdio: [input.descriptor, 'pipe', 'ignore'],
                    encoding: 'utf8',
                    maxBuffer: maximumReceiptBytes,
                    timeout: 10 * 60 * 1000,
                    killSignal: 'SIGKILL',
                    env: { SSH_AUTH_SOCK: agentSocket, LANG: 'C', LC_ALL: 'C' },
                });
                if (result.error?.code === 'ETIMEDOUT') throw new Error('SSH release staging timed out.');
                if (result.error || result.status !== 0 || typeof result.stdout !== 'string'
                    || Buffer.byteLength(result.stdout) > maximumReceiptBytes) {
                    throw new Error('SSH release staging failed. Verify the pinned host, agent authorization and receiver.');
                }
                return result.stdout;
            } finally {
                rmSync(pinPath, { force: true });
                rmdirSync(directory);
            }
        } finally {
            closeSync(input.descriptor);
        }
    }
}
