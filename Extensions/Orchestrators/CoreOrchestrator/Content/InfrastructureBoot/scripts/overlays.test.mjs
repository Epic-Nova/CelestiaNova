import { strict as assert } from 'node:assert';
import { execFileSync } from 'node:child_process';
import { mkdtempSync, mkdirSync, readFileSync, rmSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { resolve } from 'node:path';
import test from 'node:test';
import { deploymentOverlays, localArguments, stagedEnvironment, validatePlan } from './control.mjs';
import { assets, extensions } from './workspace.mjs';
import { discoverCatalog } from './infrastructure-catalog.mjs';

const roles = ['mesh-registry', 'fleet-registry', 'package-service', 'gateway-pool'];
const pin = { fingerprint: 'a'.repeat(64), base_url: 'https://catalog.internal' };
const plan = { version: 2, catalog: pin, edges: [{ from: 'package-service', to: 'fleet-registry' }],
    nodes: roles.map(id => ({ id, install: 'container', target: 'local' })) };
const catalog = { schema_version: 2, ...pin, data: {
    offerings: roles.map(id => ({ id, availability: 'local', requires: id === 'package-service' ? ['fleet-registry'] : [] })),
    minimum_groups: [{ label: 'Mesh', options: ['mesh-registry'] }],
} };

test('only opt-in v2 services can request the trusted overlays', () => {
    assert.deepEqual(deploymentOverlays(['celestia-primary', 'registry']), []);
    assert.deepEqual(localArguments(plan, undefined, catalog).services, roles);
    assert.deepEqual(deploymentOverlays(roles), roles.map(id => 'deploy/' + id + '.compose.yaml'));
    assert.throws(() => validatePlan({ version: 1, primary_count: 1, nodes: plan.nodes, edges: [] }));
    assert.throws(() => localArguments(plan, undefined, { ...catalog, fingerprint: 'b'.repeat(64) }));
    assert.throws(() => deploymentOverlays([...roles, 'celestia-primary']));
    assert.throws(() => deploymentOverlays([...roles, 'registry']));
    const legacy = { id: 'registry', install: 'container', target: 'local' };
    const published = { ...catalog, data: { ...catalog.data,
        offerings: [...catalog.data.offerings, { id: 'registry', availability: 'local', requires: [] }] } };
    assert.throws(() => validatePlan({ ...plan, nodes: [...plan.nodes, legacy] }, undefined, published),
        /only one registry/);
    const configuration = { extension_id: 'novaapiservice', schema_version: 1, values: {} };
    assert.throws(() => validatePlan({ ...plan, nodes: [{ ...plan.nodes[0], configuration }] }, undefined, catalog),
        /Invalid Celestia configuration metadata/);
});

test('release directories match build-native-role outputs without a full bundle', t => {
    const dir = mkdtempSync(resolve(tmpdir(), 'binding-'));
    t.after(() => rmSync(dir, { recursive: true, force: true }));
    assert.throws(() => stagedEnvironment(roles, {}, dir), /Build and stage/);
    const expected = {};
    for (const [prefix, role] of Object.entries({ MESH: 'primary', FLEET: 'fleet', PACKAGES: 'packages', INGRESS: 'ingress' })) {
        const path = resolve(dir, '.runtime', 'celestia-' + role + '-shipping');
        mkdirSync(resolve(path, 'bin'), { recursive: true });
        writeFileSync(resolve(path, 'bin/CelestiaNova'), '');
        expected['CELESTIA_' + prefix + '_RELEASE_DIRECTORY'] = path;
    }
    assert.deepEqual(stagedEnvironment(roles, {}, dir), expected);
});

test('Compose resolves isolated services and private mounts without Auth or public control ports', () => {
    const env = {
        PATH: process.env.PATH, HOME: process.env.HOME, CELESTIA_INFRASTRUCTURE_ASSETS: assets,
        CELESTIA_EXTENSIONS_DIRECTORY: extensions, CELESTIA_CATALOG_ENVIRONMENT: 'staging',
        CELESTIA_CATALOG_DEPLOYMENT: 'beta', CELESTIA_GATEWAY_PROBE_HOST: 'gateway.test',
        CELESTIA_INGRESS_CONFIG_DIRECTORY: '/srv/ingress', CELESTIA_GATEWAY_INGRESS_ADDRESS: '192.0.2.1',
        CELESTIA_GATEWAY_TLS_HEALTH_HOST: 'gateway.test',
    };
    for (const name of ['MESH', 'FLEET', 'PACKAGES', 'INGRESS']) {
        env['CELESTIA_' + name + '_RELEASE_DIRECTORY'] = '/srv/releases/' + name;
        env['CELESTIA_' + name + '_DIRECTORY'] = '/srv/' + name;
    }
    const files = deploymentOverlays(roles).flatMap(file => ['-f', resolve(assets, file)]);
    const render = () => JSON.parse(execFileSync('docker', ['compose', ...files, 'config', '--format', 'json'],
        { env, stdio: ['ignore', 'pipe', 'pipe'] })).services;
    const services = render();
    assert.deepEqual(Object.keys(services).sort(), [...roles, 'mesh-lease'].sort());
    const mesh = services['mesh-registry'];
    assert.equal(mesh.environment.CELESTIA_MESH_LEASE_SOURCE, 'postgres');
    assert.equal(mesh.environment.CELESTIA_PRIMARY_AUTH_DISCOVERY_ENABLED, '0');
    assert.equal(mesh.environment.CELESTIA_PRIMARY_BRIDGE_LOCAL_ONLY, '1');
    assert.equal(mesh.depends_on['mesh-lease'].condition, 'service_healthy');
    for (const [name, service] of Object.entries(services)) {
        if (name === 'gateway-pool') continue;
        assert.equal(service.read_only, true);
        assert.equal(service.ports, undefined);
        assert.deepEqual(service.cap_drop, ['ALL']);
        const binds = service.volumes.filter(v => v.type === 'bind');
        assert.equal(binds.filter(v => !v.read_only).length, 1);
        assert(binds.every(v => !v.bind.create_host_path));
        if (name === 'mesh-registry' || name === 'mesh-lease') {
            assert.equal(!!binds.find(v => v.source === '/srv/MESH/lease').read_only, name === 'mesh-registry');
            assert.equal(binds.some(v => v.source.endsWith('/voter')), name === 'mesh-lease');
        } else {
            assert(service.command.includes(name === 'fleet-registry' ? '--fleet-serve' : '--package-serve'));
            assert(binds.find(v => v.source.endsWith('/credentials')).read_only);
        }
    }
    const base = ['compose.yaml', ...['datastores', 'network', 'auth', 'gateway-runtime', 'storage',
        'document-center'].map(name => 'deploy/' + name + '.compose.yaml')].flatMap(file => ['-f', resolve(assets, file)]);
    const combined = (...extra) => execFileSync('docker',
        ['compose', ...base, ...extra, 'config', '--no-env-resolution', '--services'],
        { encoding: 'utf8', env: { ...env, MARIADB_PASSWORD: 'demo', MARIADB_ROOT_PASSWORD: 'demo',
            MARIADB_USER: 'demo', RABBITMQ_PASSWORD: 'demo', RABBITMQ_USER: 'demo', REDIS_PASSWORD: 'demo' },
        stdio: ['ignore', 'pipe', 'pipe'] }).trim().split(/\r?\n/);
    const legacy = combined('--profile', 'native', '--profile', 'packages');
    assert(legacy.includes('celestia-primary') && legacy.includes('registry'));
    assert(roles.every(id => !legacy.includes(id)));
    const optedIn = combined(...files);
    assert(roles.every(id => optedIn.includes(id)));
    assert(!optedIn.includes('celestia-primary') && !optedIn.includes('registry'));
    env.GATEWAY_PRIMARY_CATALOG_URL = 'https://primary.internal/catalog';
    env.CELESTIA_GATEWAY_CA_BUNDLE = '/srv/ca.pem';
    const privateGateway = deploymentOverlays([...roles, 'gateway-runtime']).flatMap(file => ['-f', resolve(assets, file)]);
    const combinedMesh = combined(...privateGateway);
    assert(combinedMesh.includes('mesh-registry') && combinedMesh.includes('gateway-runtime'));
    delete env.CELESTIA_MESH_DIRECTORY;
    assert.throws(render, /private MeshCore root/);
});

test('the published NovaGatewayService descriptor supports legacy and independent v2 plans', async t => {
    const descriptor = resolve(extensions, 'Services/Infrastructure/NovaGatewayService/NovaGatewayService.json');
    const { schema_version, ...data } = JSON.parse(readFileSync(descriptor, 'utf8')).optional.hostableInfrastructure;
    t.mock.method(globalThis, 'fetch', async () => Response.json({ schema_version, data }));
    const published = await discoverCatalog('https://catalog.internal');
    const { base_url, fingerprint } = published;
    const groups = Object.fromEntries(published.data.minimum_groups.map(group => [group.id, group.options]));
    assert.deepEqual(groups.packages, ['registry', 'package-service']);
    assert.deepEqual(groups.primary, ['celestia', 'mesh-registry']);
    assert.equal(published.data.offerings.find(o => o.id === 'celestia-cluster').availability, 'planning');
    for (const mesh of [false, true]) {
        for (const split of [false, true]) {
            const ids = new Set(Object.values(groups).map(opts => opts[0]));
            if (mesh) { ids.delete('celestia'); ids.add('mesh-registry'); }
            if (split) { ids.delete('registry'); ids.add('package-service'); }
            ids.add('gateway-pool');
            const edges = [];
            for (const id of ids) {
                for (const to of published.data.offerings.find(o => o.id === id).requires) {
                    ids.add(to);
                    edges.push({ from: id, to });
                }
            }
            const nodes = [...ids].map(id => ({ id, install: 'container', target: 'local' }));
            const args = localArguments({ version: 2, catalog: { base_url, fingerprint }, nodes, edges }, undefined, published);
            assert.equal(args.services.includes('celestia-primary'), !mesh);
            assert.equal(args.services.includes('registry'), !split);
            assert.equal(args.services.includes('mesh-registry'), mesh);
            assert.equal(args.services.includes('fleet-registry'), split);
            assert.equal(args.services.includes('package-service'), split);
            assert(args.services.includes('gateway-pool'));
            assert.equal(deploymentOverlays(args.services).includes('deploy/gateway-mesh.compose.yaml'), mesh);
        }
    }
});

test('operator policy folders are opt-in, read-only and separate from credentials', () => {
    const services = ['gateway-runtime', 'gateway-pool'];
    const env = {
        PATH: process.env.PATH, HOME: process.env.HOME, CELESTIA_INFRASTRUCTURE_ASSETS: assets,
        CELESTIA_GATEWAY_RELEASE_DIRECTORY: '/srv/releases/gateway', CELESTIA_INGRESS_RELEASE_DIRECTORY: '/srv/releases/ingress',
        CELESTIA_INGRESS_CONFIG_DIRECTORY: '/srv/pool', CELESTIA_GATEWAY_INGRESS_ADDRESS: '192.0.2.1',
        CELESTIA_GATEWAY_TLS_HEALTH_HOST: 'gateway.test', GATEWAY_AUTHORITY_URL: 'https://auth.test',
        GATEWAY_PRIMARY_CATALOG_URL: 'https://primary.test/catalog', CELESTIA_GATEWAY_CA_BUNDLE: '/srv/ca.pem',
        GATEWAY_CATALOG_ENVIRONMENT: 'staging', GATEWAY_CATALOG_DEPLOYMENT: 'beta',
        CELESTIA_INSTANCE_INVENTORY_FILE: '/srv/inventory', CELESTIA_GATEWAY_STATE_DIRECTORY: '/srv/state',
        CELESTIA_GATEWAY_VERIFIER_TOKEN_FILE: '/srv/token', GATEWAY_ROUTING_READERS: 'https://a.internal,https://b.internal',
    };
    const render = () => {
        const args = ['compose.yaml', 'deploy/gateway-runtime.compose.yaml', 'deploy/gateway-production.compose.yaml',
            ...deploymentOverlays(services, env)].flatMap(file => ['-f', resolve(assets, file)]);
        return JSON.parse(execFileSync('docker', ['compose', ...args, 'config', '--format', 'json'],
            { env, stdio: ['ignore', 'pipe', 'pipe'] })).services;
    };
    const legacy = render();
    for (const id of services) assert(!('NOVA_GATEWAY_POLICY_FILE' in legacy[id].environment));
    env.CELESTIA_GATEWAY_POLICY_DIRECTORY = '/srv/worker-policy';
    env.CELESTIA_INGRESS_POLICY_DIRECTORY = '/srv/ingress-policy';
    assert.throws(render, /private gateway cluster/);
    env.NOVA_GATEWAY_CLUSTER = 'eu1';
    const modern = render();
    assert.equal(modern['gateway-runtime'].environment.GATEWAY_ROUTING_READERS, env.GATEWAY_ROUTING_READERS);
    for (const id of services) {
        const service = modern[id];
        const mount = service.volumes.find(v => v.target === '/run/gateway-policy');
        assert.equal(service.environment.NOVA_GATEWAY_POLICY_FILE, mount.target + '/policy.json');
        assert.equal(service.environment.NOVA_GATEWAY_CLUSTER, 'eu1');
        assert(mount.read_only && !mount.bind.create_host_path);
        assert.equal(mount.source, id === 'gateway-runtime' ? '/srv/worker-policy' : '/srv/ingress-policy');
    }
    env.CELESTIA_CONTROL_ENDPOINT = 'http://primary.test/gateway/v1/mesh/control';
    env.CELESTIA_CONTROL_IDENTITY = '/srv/internal';
    assert.throws(render, /HTTPS control/);
    env.CELESTIA_CONTROL_ENDPOINT = 'https://primary.test/gateway/v1/mesh/control';
    env.CELESTIA_VALVE_DIRECTORY = '/srv/valve';
    const protectedNodes = render();
    const pool = protectedNodes['gateway-pool'], worker = protectedNodes['gateway-runtime'];
    assert.equal(pool.environment.NOVA_VALVE_CLUSTER_FILE, '/run/valve/cluster.json');
    assert.ok(!worker.environment.NOVA_VALVE_CLUSTER_FILE);
    assert.ok(pool.volumes.some(v=>v.target==='/run/valve' && v.read_only && !v.bind.create_host_path));
    assert.equal(worker.environment.GATEWAY_MESH_CONTROL_URL, env.CELESTIA_CONTROL_ENDPOINT);
    assert.ok(worker.volumes.some(v=>v.target==='/run/control' && v.read_only && !v.bind.create_host_path));
    assert.ok(deploymentOverlays(['gateway-runtime'],env).includes('deploy/gateway-direct-valve.compose.yaml'));
    assert.throws(()=>deploymentOverlays(['gateway-runtime'],{...env,GATEWAY_PRIVATE_POOL_WORKER:'1'}),/public listener/);
    delete env.CELESTIA_CONTROL_ENDPOINT;
    delete env.CELESTIA_CONTROL_IDENTITY;
    delete env.CELESTIA_VALVE_DIRECTORY;
    env.GATEWAY_ROLE = 'shared';
    assert.throws(render, /shared gateway role/);
    env.GATEWAY_WORKLOAD_CLUSTER = 'live-eu';
    env.GATEWAY_SHARD = 'core';
    env.GATEWAY_HTTP_THREADS = '6';
    env.GATEWAY_WORKLOAD_CONNECTIONS = '9';
    env.CELESTIA_GATEWAY_WORKLOAD_DIRECTORY = '/srv/pg-private';
    const shared = render();
    const gw = shared['gateway-runtime'];
    assert.equal(gw.environment.GATEWAY_ROLE, 'shared');
    assert.equal(gw.environment.GATEWAY_WORKLOAD_CONNECTIONS, '9');
    assert.equal(gw.environment.GATEWAY_HTTP_THREADS, '6');
    assert.equal(gw.environment.GATEWAY_WORKLOAD_CLUSTER, 'live-eu');
    const pg = gw.volumes.find(v => v.target === '/run/gateway-workload');
    assert.equal(pg.source, '/srv/pg-private');
    assert(pg.read_only && !pg.bind.create_host_path);
    assert.equal(gw.volumes.find(v => v.target === '/state').type, 'tmpfs');
    assert(!shared['gateway-pool'].volumes.some(v => v.source === pg.source));
    delete env.GATEWAY_ROLE;
    delete env.GATEWAY_WORKLOAD_CLUSTER;
    delete env.CELESTIA_GATEWAY_WORKLOAD_DIRECTORY;
    for (const bad of ['', 'http://a.internal/catalog', 'https://username@primary.test/catalog', 'https://primary.test/']) {
        assert.throws(() => stagedEnvironment([...services, 'mesh-registry'], { ...env, GATEWAY_PRIMARY_CATALOG_URL: bad }),
            /private HTTPS MeshCore/);
    }
});

test('shared credentials must be provisioned by the operator', t => {
    const dir = mkdtempSync(resolve(tmpdir(), 'shared-gateway-'));
    t.after(() => rmSync(dir, { recursive: true, force: true }));
    const settings = { GATEWAY_ROLE: 'shared', GATEWAY_SHARD: 'core', GATEWAY_WORKLOAD_CLUSTER: 'live-eu',
        CELESTIA_GATEWAY_WORKLOAD_DIRECTORY: dir };
    const prepare = overrides => stagedEnvironment(['gateway-runtime'], { ...settings, ...overrides }, dir);
    assert.throws(prepare);
    writeFileSync(resolve(dir, 'config.json'), '{}', { mode: 0o600 });
    assert.equal(prepare().GATEWAY_WORKLOAD_CLUSTER, 'live-eu');
    for (const bad of ['other network', '../secrets', 'TEST', '']) {
        assert.throws(() => prepare({ GATEWAY_WORKLOAD_CLUSTER: bad }));
    }
    assert.throws(() => prepare({ GATEWAY_ROLE: 'primary' }));
});

test('only the development profile opts into example grants and replicas skip installation', t => {
    const source = file => readFileSync(resolve(assets, 'deploy', file), 'utf8');
    assert.match(source('auth.compose.yaml'), /INFRA_BOOT_ENABLE_DEMO_ACCESS: "false"/);
    assert.match(source('dev-auth.compose.yaml'), /INFRA_BOOT_ENABLE_DEMO_ACCESS: "true"/);
    if (process.platform === 'win32') return; // Launch script is Linux-only.
    const dir = mkdtempSync(resolve(tmpdir(), 'auth-boot-'));
    t.after(() => rmSync(dir, { recursive: true, force: true }));
    const script = resolve(extensions, 'Services/NovaServices/NovaAuthenticationProviderService/Content/InfrastructureBoot/run-auth.sh');
    for (const command of ['php', 'supervisord']) {
        writeFileSync(resolve(dir, command), '#!/bin/sh\necho "' + command + ' $*"\nexit "${EXIT_CODE:-0}"\n', { mode: 0o700 });
    }
    const start = variables => execFileSync('/bin/sh', [script], { env: { PATH: dir, ...variables }, encoding: 'utf8' });
    const supervisor = 'supervisord -c /etc/auth-supervisord.conf\n';
    assert.equal(start({ CELESTIA_AUTH_REPLICA: '1' }), supervisor);
    assert.equal(start({}), 'php artisan infra:install-auth --with-profile --force --no-interaction\n'
        + 'php artisan infra:seed-portal-nova-id-client --no-interaction\n' + supervisor);
    assert.throws(() => start({ EXIT_CODE: '1' }), error => !error.stdout.includes('supervisord'));
});

test('control and shared limits require local operator files', t => {
    const dir = mkdtempSync(resolve(tmpdir(), 'operator-'));
    t.after(() => rmSync(dir, {recursive:true,force:true}));
    const settings = { CELESTIA_GATEWAY_TLS_HEALTH_HOST: 'gateway.test', CELESTIA_CONTROL_IDENTITY: dir,
        CELESTIA_CONTROL_ENDPOINT: 'https://primary.test/gateway/v1/mesh/control', CELESTIA_VALVE_DIRECTORY: dir };
    const plan = () => stagedEnvironment(['gateway-runtime'], settings);
    assert.throws(plan, /cluster.json/);
    writeFileSync(resolve(dir,'cluster.json'), '{}', {mode:0o600});
    assert.throws(plan, /ca.pem/);
    for (const name of ['ca.pem','client.pem','client-key.pem'])
        writeFileSync(resolve(dir,name),'fixture',{mode:0o600});
    assert.equal(plan().CELESTIA_CONTROL_IDENTITY,dir);
    assert.equal(plan().CELESTIA_VALVE_DIRECTORY,dir);
});
