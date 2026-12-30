import { strict as assert } from 'node:assert';
import { chmodSync, mkdirSync, mkdtempSync, statSync, readFileSync, rmSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import test from 'node:test';
import { execFileSync } from 'node:child_process';
import { assets, extensions } from './workspace.mjs';
import { checkDevelopmentIdentity, developmentClientOverlays, createPlan, currentPlanCatalog, developmentCatalog, localArguments, savePlan, validatePlan } from './control.mjs';

test('local catalog works before the first network and expands API dependencies', async () => {
    const catalog=developmentCatalog();
    const minimum=createPlan(catalog);
    assert.ok(!minimum.nodes.some(n=>n.id==='storage-api'));
    const plan=createPlan(catalog,'storage-api');
    assert.ok(plan.edges.some(e=>e.from==='storage-api' && e.to==='cdn'));
    const fresh=await currentPlanCatalog(plan,'local',()=>assert.fail('offline plan fetched a catalog'));
    assert.ok(localArguments(plan,undefined,fresh).services.includes('storage-api'));
    assert.throws(()=>validatePlan({...plan,catalog:{...plan.catalog,fingerprint:'0'.repeat(64)}},undefined,fresh));
    const remote=createPlan(catalog,'gateway@host.example@native');
    assert.throws(()=>localArguments(remote,undefined,catalog));
    for (const id of ['gateway,gateway','unknown','cdn@../out@native','gateway@@bad']) assert.throws(()=>createPlan(catalog,id));
});
test('minimum group, remote placement, exclusive export and round trip', t=>{
    const catalog=developmentCatalog();
    catalog.data.minimum_groups.push({label:'target',options:['cdn','storage-api']});
    assert.throws(()=>createPlan(catalog,'cdn,storage-api'));
    const plan=createPlan(catalog,'cdn@host.example@native');
    const dir=mkdtempSync(join(tmpdir(),'nova-plan-'));
    t.after(()=>rmSync(dir,{recursive:true,force:true}));
    const path=join(dir,'plan.infraboot');
    savePlan(path,plan);
    assert.throws(()=>savePlan(path,plan));
    assert.deepEqual(JSON.parse(readFileSync(path)),plan);
    if(process.platform!=='win32')assert.equal(statSync(path).mode&0o777,0o600);
});

function operatorDirectory(t) {
    const dir = mkdtempSync(join(tmpdir(), 'nova-dev-'));
    t.after(() => rmSync(dir, { recursive: true, force: true }));
    mkdirSync(join(dir, '.runtime'));
    return dir;
}

test('Dev Compose keeps API and browser approval on loopback with isolated TLS binds', t => {
    const root = operatorDirectory(t);
    writeFileSync(join(root, '.runtime/auth.env'), '', { mode: 0o600 });
    const options = { CELESTIA_DEV_NOVAVERSE_APPROVAL: '1' };
    assert.deepEqual(developmentClientOverlays(root, {}), ['deploy/dev-client.compose.yaml']);
    assert.throws(() => developmentClientOverlays(root, options), /valid Novaverse/);
    const credential = join(root, '.runtime/novaverse-nova-id-dev');
    mkdirSync(credential);
    writeFileSync(join(credential, 'client-id'), 'beee314a-89e1-4f4f-9ea1-a25d3e51b943');
    const files = ['compose.yaml', ...['datastores','network','auth','gateway-runtime','storage',
        'document-center','providers','dev-auth'].map(name => 'deploy/' + name + '.compose.yaml'),
        ...developmentClientOverlays(root, options)];
    const args = ['compose', '--project-directory', root, ...files.flatMap(file => ['-f', join(assets,file)]),
        '--profile', 'native', '--profile', 'packages', '--profile', 'providers', '--profile', 'storage',
        'config', '--format', 'json'];
    const env = { PATH: process.env.PATH, HOME: process.env.HOME, CELESTIA_INFRASTRUCTURE_ASSETS: assets,
        CELESTIA_EXTENSIONS_DIRECTORY: extensions, INFRA_RUN_UID: '1102', INFRA_RUN_GID: '1103' };
    for (const key of ['MARIADB_PASSWORD','MARIADB_ROOT_PASSWORD','MARIADB_USER','RABBITMQ_PASSWORD',
        'RABBITMQ_USER','REDIS_PASSWORD']) env[key] = 'fixture';
    const {services} = JSON.parse(execFileSync('docker', args, { env }));
    assert.equal(services['auth-api'].environment.NATIVE_DEVICE_VERIFICATION_URI, 'http://127.0.0.1:4321/network/device/');
    assert.equal(services['auth-api'].environment.NATIVE_DEVICE_NOVAVERSE_CLIENT_ID_FILE,
        '/run/secrets/dev-native-device-client-id');
    const gateway = services.gateway;
    assert.ok(gateway.ports.every(p => p.host_ip === '127.0.0.1'));
    const dynamic = gateway.volumes.filter(v => v.target.startsWith('/etc/traefik/dynamic/'));
    assert.equal(dynamic.length, 2);
    assert.ok(dynamic.every(v => v.read_only));
    const approval = readFileSync(dynamic.find(v => v.target.endsWith('dev-approval.yml')).source, 'utf8');
    assert.ok(approval.includes('Host(`127.0.0.1`) && Method(`POST`) && Path(`/api/v1/native-login/decision`)'));
    assert.ok(approval.includes('!HeaderRegexp(`Origin`') && approval.includes('HeaderRegexp(`Authorization`'));
    assert.ok(!readFileSync(join(assets, 'deploy/network/routes.yml'),'utf8').includes('native-login/decision'));
    assert.ok(!readFileSync(join(assets, 'deploy/network.compose.yaml'),'utf8').includes('dev-approval'));
    const endpoint = services['dev-client'];
    assert.equal(endpoint.user, '1102:1103');
    assert.equal(endpoint.ports.length, 1);
    assert.equal(endpoint.ports[0].host_ip, '127.0.0.1');
    assert.equal(String(endpoint.ports[0].published), '8443');
    assert.equal(endpoint.depends_on.gateway.condition, 'service_healthy');
    assert.deepEqual(Object.keys(endpoint.networks), ['edge']);
    assert.equal(endpoint.volumes.length, 3);
    assert.ok(endpoint.volumes.every(v => v.read_only && !v.bind.create_host_path));
    assert.deepEqual(endpoint.volumes.filter(v => v.target.endsWith('.pem')).map(v => v.source).sort(),
        ['localhost-chain.pem','localhost-key.pem'].map(file => join(root, '.runtime/dev-client-tls', file)));
});

test('Local apply rejects absent, mismatched and exposed TLS keys before Docker', t => {
    const root = operatorDirectory(t);
    const dir = join(root, '.runtime/dev-client-tls');
    mkdirSync(dir, { mode: 0o700 });
    const key = join(dir, 'localhost-key.pem');
    const cert = join(dir, 'localhost-chain.pem');
    const issue = name => execFileSync('openssl', ['req','-x509','-newkey','ec','-pkeyopt','ec_paramgen_curve:prime256v1',
        '-nodes','-days','1','-subj','/CN=localhost','-addext','basicConstraints=CA:FALSE',
        '-addext','subjectAltName=DNS:' + name,'-out',cert,'-keyout',key], { stdio: 'ignore' });
    assert.throws(() => checkDevelopmentIdentity(root), /localhost TLS/);
    issue('other.example');
    assert.throws(() => checkDevelopmentIdentity(root), /localhost TLS/);
    const wrongKey = readFileSync(key);
    issue('localhost');
    checkDevelopmentIdentity(root);
    if (process.platform !== 'win32') {
        chmodSync(key, 0o644);
        assert.throws(() => checkDevelopmentIdentity(root), /localhost TLS/);
        chmodSync(key, 0o600);
    }
    writeFileSync(key, wrongKey);
    assert.throws(() => checkDevelopmentIdentity(root), /localhost TLS/);
});

test('Control CLI creates and validates offline plans without a running Docker daemon', t => {
    const root = operatorDirectory(t);
    const file = join(root, 'test.infraboot');
    const run = action => execFileSync(process.execPath, [join(assets, 'scripts/control.mjs'), root, action,
        file, 'local', ...(action === 'create' ? ['storage-api'] : [])], { encoding: 'utf8', stdio: 'pipe' });
    assert.match(run('create'), /plan saved/);
    assert.match(run('validate'), /plan validated/);
    assert.throws(() => run('apply'), /localhost TLS/);
    const plan = JSON.parse(readFileSync(file));
    plan.catalog.fingerprint = '0'.repeat(64);
    writeFileSync(file, JSON.stringify(plan));
    assert.throws(() => run('validate'), /catalog has changed/);
});

test('Canvas child leaves the terminal to the menu on success and failure', t => {
    const root = operatorDirectory(t);
    const run = action => execFileSync(process.execPath, [join(assets, 'scripts/control.mjs'), root, 'canvas-' + action,
        join(root, 'test.infraboot'), 'local'], { encoding: 'utf8', stdio: 'pipe' });
    assert.equal(run('create'), '');
    assert.equal(run('validate'), '');
    assert.throws(() => run('create'), error => error.stderr === '' && error.status === 1);
});
