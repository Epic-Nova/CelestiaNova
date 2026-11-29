import assert from 'node:assert/strict';
import { spawnSync } from 'node:child_process';
import { createHash } from 'node:crypto';
import { existsSync, mkdirSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { dirname, join } from 'node:path';
import test from 'node:test';
import { fileURLToPath } from 'node:url';
import { currentPlanCatalog, validatePlan } from '../Content/InfrastructureBoot/scripts/control.mjs';
import { stageRemoteShipping } from '../Content/InfrastructureBoot/scripts/remote-release.mjs';

const script = fileURLToPath(new URL('../Content/InfrastructureBoot/scripts/remote-shipping.py', import.meta.url));
const digest = (data) => createHash('sha256').update(data).digest('hex');
const baseUrl = 'http://127.0.0.1:18080';
const fingerprint = 'a'.repeat(64);
const catalog = {
    base_url: baseUrl, fingerprint, schema_version: 2,
    data: {
        offerings: [{ id: 'gateway', requires: [] }],
        minimum_groups: [{ label: 'Gateway', options: ['gateway'] }],
    },
};

function planFor(install) {
    return {
        version: 2, catalog: { base_url: baseUrl, fingerprint },
        nodes: [{ id: 'gateway', target: 'gateway.example', install }], edges: [],
    };
}

function python(args, input) {
    const result = spawnSync(process.platform === 'win32' ? 'python' : 'python3', ['-B', ...args], {
        input, encoding: 'utf8', timeout: 15000,
    });
    assert.ifError(result.error);
    assert.equal(result.status, 0, result.stderr);
    return result.stdout;
}

test('stages an approved Shipping bundle into the disposable Celestia receiver and checks its receipt', async (t) => {
    const plan = planFor('native');
    const bytes = Buffer.from(JSON.stringify(plan));
    const loaded = await currentPlanCatalog(plan, baseUrl, async (selected) => {
        assert.equal(selected, baseUrl);
        return catalog;
    });
    validatePlan(plan, () => assert.fail('No override requires schema discovery.'), loaded);
    const root = mkdtempSync(join(tmpdir(), 'celestia-remote-test-'));
    t.after(() => rmSync(root, { recursive: true, force: true }));
    const bundle = join(root, 'bundle');
    const staged = join(root, 'staged');
    const temporary = join(root, 'outgoing');
    mkdirSync(staged);
    const files = {
        'bin/CelestiaNova': Buffer.from('7f454c4602010100000000000000000000003e00', 'hex'),
        'Binaries/libNovaGatewayService-Production.so': 'gateway extension test data',
        'Binaries/libNovaCore-Production.so': 'core test data',
        'Extensions/Services/NovaGatewayService/NovaGatewayService.json': '{"id":"novagatewayservice","file":"libNovaGatewayService.so"}',
        'share/celestianova/shipping-extensions.json': JSON.stringify({
            schema_version: 1, requested: ['novagatewayservice'], extensions: ['novagatewayservice'],
        }),
        'share/celestianova/systemd/celestianova.service': 'service definition test data',
    };
    for (const [name, data] of Object.entries(files)) {
        const path = join(bundle, name);
        mkdirSync(dirname(path), { recursive: true });
        writeFileSync(path, data);
    }
    const sums = Object.entries(files).map(([name, data]) => `${digest(data)}  ./${name}\n`).join('');
    writeFileSync(join(bundle, 'SHA256SUMS'), sums);
    const knownHosts = join(root, 'known_hosts');
    const policy = {
        version: 1, plan_sha256: digest(bytes), destinations: {
            'gateway.example': {
                ssh: { user: 'operator', port: 22, known_hosts_file: knownHosts },
                native: { role: 'gateway', bundle_directory: bundle, sha256sums_sha256: digest(sums), platform: 'linux-amd64' },
            },
        },
    };
    let request;
    let corruptReceipt = false;
    const dependencies = {
        loadPolicy: (workspace) => {
            assert.equal(workspace, root);
            return policy;
        },
        requestDirectory: () => {
            mkdirSync(temporary);
            return temporary;
        },
        pack: (header, directory, output) => {
            request = header;
            python([script, 'pack', JSON.stringify(header), directory, output]);
        },
        openSession: (target) => {
            assert.deepEqual(target, { host: 'gateway.example', user: 'operator', port: 22, knownHostsFile: knownHosts });
            return {
                run(operation, payload) {
                    assert.equal(operation, 'stage-shipping');
                    const fixture = [
                        'import json, pathlib, runpy, sys',
                        'receive = runpy.run_path(sys.argv[1])["receive"]',
                        'print(json.dumps(receive(sys.stdin.buffer, json.loads(sys.argv[2]), pathlib.Path(sys.argv[3]), "linux-amd64")))',
                    ].join('\n');
                    const output = python(['-c', fixture, script, JSON.stringify(request), staged], readFileSync(payload));
                    return corruptReceipt ? '{"status":"staged"}' : output;
                },
            };
        },
    };
    assert.deepEqual(stageRemoteShipping(plan, bytes, root, 'gateway', dependencies), { status: 'staged', ...request });
    assert.equal(readFileSync(join(staged, `gateway-${digest(sums)}`, 'Binaries/libNovaGatewayService-Production.so'), 'utf8'),
        files['Binaries/libNovaGatewayService-Production.so']);
    assert.equal(existsSync(temporary), false);

    corruptReceipt = true;
    assert.throws(() => stageRemoteShipping(plan, bytes, root, 'gateway', dependencies), /matching Shipping staging receipt/);
    assert.equal(existsSync(temporary), false);
});

test('fails closed for a remote Docker choice before authorizing or opening a session', () => {
    const plan = planFor('container');
    validatePlan(plan, () => assert.fail('Unexpected schema discovery'), catalog);
    const unexpected = () => assert.fail('No policy, temporary files or SSH calls may be used for this placement');
    assert.throws(() => stageRemoteShipping(plan, JSON.stringify(plan), '/operator', 'gateway', {
        loadPolicy: unexpected, requestDirectory: unexpected, openSession: unexpected,
    }), /authenticated Celestia Docker apply receiver/);
});
