import assert from 'node:assert/strict';
import { createHash } from 'node:crypto';
import { chmodSync, mkdirSync, mkdtempSync, rmSync, symlinkSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import test from 'node:test';
import { isCanonicalDestination, prepareRemotePlacement, readRemotePolicy } from '../Content/InfrastructureBoot/scripts/remote-placement.mjs';

const host = 'gateway.example.test';
const localPlacement = { id: 'keyforge', target: 'local', install: 'container' };
const remotePlacement = { id: 'gateway', target: host, install: 'native' };
const configuration = { extension_id: 'novagatewayservice', schema_version: 1, values: {} };
const sha256 = (value) => createHash('sha256').update(value).digest('hex');

function fixture(nodes = [localPlacement, remotePlacement]) {
    const plan = {
        version: 2, catalog: { base_url: 'https://catalog.example.test', fingerprint: 'a'.repeat(64) },
        nodes, edges: [],
    };
    const planBytes = Buffer.from(`${JSON.stringify(plan, null, 2)}\n`);
    const ssh = { user: 'celestia-operator', port: 2222, known_hosts_file: join(tmpdir(), 'operator hosts') };
    const native = {
        role: 'gateway', bundle_directory: join(tmpdir(), 'gateway-shipping'),
        sha256sums_sha256: 'b'.repeat(64), platform: 'linux-amd64',
    };
    const policy = { version: 1, plan_sha256: sha256(planBytes), destinations: { [host]: { ssh, native } } };
    return { plan, planBytes, policy, ssh, native };
}

function prepare({ plan, planBytes, policy }, offeringId = 'gateway') {
    return prepareRemotePlacement(plan, planBytes, policy, { offeringId });
}

function workspaceFixture(t) {
    const workspace = mkdtempSync(join(tmpdir(), 'celestia-remote-policy-'));
    t.after(() => rmSync(workspace, { recursive: true, force: true }));
    const runtime = join(workspace, '.runtime');
    mkdirSync(runtime, { mode: 0o700 });
    return { workspace, runtime, path: join(runtime, 'infrastructure-remote-policy.json') };
}

test('accepts only canonical destination values and IPv4 addresses', () => {
    const maximal = ['a'.repeat(63), 'b'.repeat(63), 'c'.repeat(63), 'd'.repeat(61)].join('.');
    for (const valid of ['local', 'node', '1-west.example', host, '127.0.0.1', '0.255.9.1', maximal]) {
        assert.equal(isCanonicalDestination(valid), true, valid);
    }
    for (const invalid of [undefined, 127, '', 'Example.test', '127.1', '01.2.3.4', '1.2.3.256',
        '1..2.3', '1.2.3.4.5', '65535', '127.0.0.1\n', 'host\n', '.node', 'node.', 'a..b',
        '-route.test', 'route-.test', 'a_b.test', 'host:22', 'https://example.test', 'ü.test',
        'a'.repeat(64), `${maximal}d`]) {
        assert.equal(isCanonicalDestination(invalid), false, String(invalid));
    }
});

test('prepares only the requested native role with its exact approved destination and plan digest', () => {
    const input = fixture([localPlacement, { ...remotePlacement, configuration }]);
    const { ssh, native, policy } = input;
    assert.deepEqual(prepare(input), {
        offeringId: 'gateway', host, install: 'native', planSha256: policy.plan_sha256,
        ssh: { user: ssh.user, port: ssh.port, knownHostsFile: ssh.known_hosts_file },
        native: { role: native.role, bundleDirectory: native.bundle_directory,
            sha256sumsSha256: native.sha256sums_sha256, platform: native.platform },
    });
    assert.deepEqual(prepare({ ...input, planBytes: input.planBytes.toString('utf8') }), prepare(input));
});

test('refuses implicit, absent, duplicated, or local selections', () => {
    const { plan, planBytes, policy } = fixture();
    assert.throws(() => prepareRemotePlacement(plan, planBytes, policy), /exactly one offering by ID/);
    assert.throws(() => prepare(fixture(), 'gateway\n'), /exactly one offering by ID/);
    assert.throws(() => prepare(fixture(), 'coredns'), /must occur exactly once/);
    assert.throws(() => prepare(fixture([remotePlacement, remotePlacement])), /must occur exactly once/);
    assert.throws(() => prepare(fixture(), 'keyforge'), /remote destination/);
});

test('refuses remote container apply before reading or requiring an SSH policy', () => {
    const { plan, planBytes } = fixture([{ ...remotePlacement, install: 'container' }]);
    assert.throws(() => prepareRemotePlacement(plan, planBytes, undefined, { offeringId: 'gateway' }),
        /verified authenticated Celestia Docker apply receiver/);
});

test('refuses legacy credentials, unapplied settings, and multiple native services on the same host', () => {
    const legacy = { ...localPlacement, credential_ref: 'keyforge://legacy/logical' };
    assert.throws(() => prepare(fixture([legacy, remotePlacement])), /legacy credential references/);
    const configured = { ...remotePlacement, configuration: { ...configuration, values: { PORT: 8443 } } };
    assert.throws(() => prepare(fixture([configured])), /configuration overrides/);
    const collocated = { id: 'celestia', target: host, install: 'native' };
    assert.throws(() => prepare(fixture([remotePlacement, collocated])), /one native Celestia installation/);
    assert.doesNotThrow(() => prepare(fixture([remotePlacement, { ...collocated, target: 'primary.example.test' }])));
});

test('refuses an unsupported native offering and an absent or mismatched approved role', () => {
    const unsupported = { ...remotePlacement, id: 'redis' };
    assert.throws(() => prepare(fixture([unsupported]), 'redis'), /no supported native Celestia Shipping role/);
    const input = fixture();
    input.native.role = 'primary';
    assert.throws(() => prepare(input), /does not match the selected offering/);
    delete input.native.role;
    assert.throws(() => prepare(input), /Invalid Shipping role/);
});

test('binds approval to exact plan bytes and the selected host', () => {
    const input = fixture();
    const differentBytes = Buffer.from(JSON.stringify(input.plan));
    assert.throws(() => prepare({ ...input, planBytes: differentBytes }), /does not approve these exact plan bytes/);
    const substituted = { ...input.plan, edges: [{ from: 'gateway', to: 'keyforge' }] };
    assert.throws(() => prepare({ ...input, plan: substituted }), /does not match its original bytes/);
    input.policy.destinations = { 'other.example.test': input.policy.destinations[host] };
    assert.throws(() => prepare(input), /does not approve the selected destination/);
});

test('rejects unexpected policy fields and unsafe or untyped SSH and bundle inputs', () => {
    const mutations = [
        [({ policy }) => { policy.plan_sha256 += '\n'; }, /plan digest/],
        [({ policy }) => { policy.destinations.local = policy.destinations[host]; }, /destination declaration/],
        [({ ssh }) => { ssh.password = 'fixture-only'; }, /Invalid SSH account/],
        [({ ssh }) => { ssh.user = '-root'; }, /Invalid SSH account/],
        [({ ssh }) => { ssh.port = '22'; }, /Invalid SSH account/],
        [({ ssh }) => { ssh.port = 65536; }, /Invalid SSH account/],
        [({ ssh }) => { ssh.known_hosts_file = join(tmpdir(), '%h'); }, /Invalid SSH account/],
        [({ ssh }) => { ssh.known_hosts_file = 'relative/known_hosts'; }, /Invalid SSH account/],
        [({ native }) => { native.bundle_directory = 'relative/shipping'; }, /Invalid Shipping role/],
        [({ native }) => { native.platform = 'windows-amd64'; }, /Invalid Shipping role/],
    ];
    for (const [mutate, message] of mutations) {
        const input = fixture();
        mutate(input);
        assert.throws(() => prepare(input), message);
    }
});

test('reads the fixed policy path and rejects malformed, oversized, or non-regular input', (t) => {
    const { workspace, path } = workspaceFixture(t);
    const { policy } = fixture();
    assert.throws(() => readRemotePolicy(workspace), /Could not read infrastructure-remote-policy.json/);
    mkdirSync(path);
    assert.throws(() => readRemotePolicy(workspace), /regular file/);
    rmSync(path, { recursive: true });
    writeFileSync(path, Buffer.from([0xff, 0xfe]), { mode: 0o600 });
    assert.throws(() => readRemotePolicy(workspace), /valid UTF-8 JSON/);
    writeFileSync(path, Buffer.alloc(256 * 1024 + 1));
    assert.throws(() => readRemotePolicy(workspace), /bounded regular file/);
    writeFileSync(path, JSON.stringify(policy));
    assert.deepEqual(readRemotePolicy(workspace), policy);
});

test('rejects POSIX group-readable policies, writable runtime directories, and symbolic links',
    { skip: process.getuid === undefined }, (t) => {
        const { workspace, runtime, path } = workspaceFixture(t);
        const contents = JSON.stringify(fixture().policy);
        writeFileSync(path, contents, { mode: 0o600 });
        chmodSync(path, 0o640);
        assert.throws(() => readRemotePolicy(workspace), /private permissions/);
        chmodSync(path, 0o600);
        chmodSync(runtime, 0o770);
        assert.throws(() => readRemotePolicy(workspace), /operator-owned runtime directory/);
        chmodSync(runtime, 0o700);
        rmSync(path);
        const alternate = join(workspace, 'alternate.json');
        writeFileSync(alternate, contents, { mode: 0o600 });
        symlinkSync(alternate, path);
        assert.throws(() => readRemotePolicy(workspace), /regular file/);
    });
