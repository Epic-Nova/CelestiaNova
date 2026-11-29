import assert from 'node:assert/strict';
import { spawnSync } from 'node:child_process';
import { existsSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import test from 'node:test';
import { isRemoteHost, SshAgentSession } from '../Content/InfrastructureBoot/scripts/remote-ssh.mjs';

const keyType = 'ssh-ed25519';
const key = Buffer.concat([
    Buffer.from([0, 0, 0, keyType.length]), Buffer.from(keyType),
    Buffer.from([0, 0, 0, 32]), Buffer.alloc(32, 42),
]).toString('base64');
const defaultHost = 'shipping.example.test';
const agent = () => '/run/operator/agent.sock';

function files(t, hostPin = defaultHost) {
    const directory = mkdtempSync(join(tmpdir(), 'celestia-ssh-test-'));
    t.after(() => rmSync(directory, { recursive: true, force: true }));
    const knownHostsFile = join(directory, 'verified hosts');
    const pin = `${hostPin} ${keyType} ${key}\n`;
    writeFileSync(knownHostsFile, `# Independently verified\n\n${pin}`);
    const request = join(directory, 'shipping request');
    writeFileSync(request, 'fixture-release');
    return { knownHostsFile, pin, request };
}

test('remote destinations require canonical DNS names or IPv4 literals', () => {
    for (const host of [defaultHost, 'node-1', '10.0.0.42', '0.0.0.0']) assert.ok(isRemoteHost(host), host);
    for (const host of [false, '', 'local', 'bad..test', '-o', 'node-', 'host.', 'UPPER', '1.9.03.2',
        '127.1', '10.0.0.999', '127.0.0.1:22', '\nnode', 'u@node', 'h;id', '::1', `${'x'.repeat(64)}.test`]) {
        assert.equal(isRemoteHost(host), false, String(host));
    }
});

test('passes a fixed command, an exact host pin and the streaming request to a reusable agent', (t) => {
    const { knownHostsFile, pin, request } = files(t, `[${defaultHost}]:2202`);
    const ephemeralPins = [];
    const session = new SshAgentSession({ host: defaultHost, port: 2202, user: 'operator', knownHostsFile }, {
        resolveAgent: agent,
        runProcess(executable, args, options) {
            assert.equal(executable, '/usr/bin/ssh');
            assert.deepEqual(args.slice(0, 3), ['-F', 'none', '-T']);
            assert.deepEqual(args.slice(-7), ['-p', '2202', '-l', 'operator', '--', defaultHost,
                '/usr/local/lib/celestianova/receive-infrastructure-release']);
            for (const option of ['StrictHostKeyChecking=yes', 'GlobalKnownHostsFile=none', 'VerifyHostKeyDNS=no',
                'IdentityAgent=SSH_AUTH_SOCK', 'IdentityFile=none', 'PreferredAuthentications=publickey',
                'PasswordAuthentication=no', 'KbdInteractiveAuthentication=no', 'ForwardAgent=no',
                'ForwardX11=no', 'ClearAllForwardings=yes', 'ProxyCommand=none', 'ProxyJump=none', 'ControlPath=none']) {
                assert.ok(args.includes(option), option);
            }
            const pinArgument = args.find((arg) => arg.startsWith('UserKnownHostsFile='));
            const pinFile = pinArgument.slice('UserKnownHostsFile="'.length, -1);
            ephemeralPins.push(pinFile);
            assert.equal(readFileSync(pinFile, 'utf8'), pin);
            assert.ok(!args.includes(request));
            assert.ok(!args.includes(knownHostsFile));
            assert.deepEqual(options.env, { SSH_AUTH_SOCK: agent(), LANG: 'C', LC_ALL: 'C' });
            assert.equal(options.shell, false);
            assert.equal(options.maxBuffer, 65536);
            assert.equal(options.timeout, 600000);
            assert.deepEqual(options.stdio.slice(1), ['pipe', 'ignore']);
            return spawnSync(process.execPath, ['-e', "process.stdout.write(require('node:fs').readFileSync(0))"], {
                ...options, env: process.env,
            });
        },
    });
    assert.equal(session.run('stage-shipping', request), 'fixture-release');
    assert.equal(session.run('stage-shipping', request), 'fixture-release');
    assert.equal(new Set(ephemeralPins).size, 2);
    assert.ok(ephemeralPins.every((file) => !existsSync(file)));
});

test('rejects wildcard, revoked, foreign, invalid and missing host keys before opening a connection', (t) => {
    const { knownHostsFile } = files(t);
    for (const entry of [
        `* ${keyType} ${key}`, `@revoked ${defaultHost} ${keyType} ${key}`, `other.test ${keyType} ${key}`,
        `${defaultHost},other.test ${keyType} ${key}`, `[${defaultHost}]:2202 ${keyType} ${key}`,
        `${defaultHost} ${keyType} fake-key`, `${defaultHost} ssh-rsa ${key}`, '# no pin',
    ]) {
        writeFileSync(knownHostsFile, `${entry}\n`);
        assert.throws(() => new SshAgentSession({ host: defaultHost, user: 'operator', knownHostsFile }), /host-key pin/);
    }
});

test('rejects invalid target metadata, commands and request files before a spawn', (t) => {
    const { knownHostsFile, request } = files(t);
    const destination = { host: defaultHost, user: 'operator', knownHostsFile };
    for (const overrides of [{ user: 'root;id' }, { port: 0 }, { port: 22.1 }, { port: '22' }, { host: 'local' }]) {
        assert.throws(() => new SshAgentSession({ ...destination, ...overrides }), /Invalid SSH destination/);
    }
    const session = new SshAgentSession(destination, { resolveAgent: agent, runProcess: () => assert.fail('unexpected SSH spawn') });
    assert.throws(() => session.run('sh', request), /Unsupported SSH provisioning operation/);
    assert.throws(() => session.run('stage-shipping', 'relative'), /bounded SSH release request/);
    assert.throws(() => session.run('stage-shipping', tmpdir()), /bounded SSH release request/);
    writeFileSync(request, '');
    assert.throws(() => session.run('stage-shipping', request), /bounded SSH release request/);
});

test('returns bounded errors for process, timeout and receipt failures', (t) => {
    const { knownHostsFile, request } = files(t);
    const destination = { host: defaultHost, user: 'operator', knownHostsFile };
    for (const [result, expected] of [
        [{ status: 255, stdout: 'untrusted remote output' }, /SSH release staging failed/],
        [{ status: 0, stdout: 'x'.repeat(65537) }, /SSH release staging failed/],
        [{ error: { code: 'ETIMEDOUT', message: 'untrusted error' } }, /SSH release staging timed out/],
    ]) {
        const session = new SshAgentSession(destination, { resolveAgent: agent, runProcess: () => result });
        assert.throws(() => session.run('stage-shipping', request), (error) => {
            assert.match(error.message, expected);
            assert.doesNotMatch(error.message, /untrusted/);
            return true;
        });
    }
});
