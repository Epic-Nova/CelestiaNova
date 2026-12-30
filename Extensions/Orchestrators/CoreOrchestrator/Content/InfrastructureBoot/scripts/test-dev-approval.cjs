// Pass the locally built Nova-Web-Foundation root and a Traefik v3.7 executable.
// The operator directory, API replies, client credentials and device are disposable.
const { chromium } = require('playwright');
const assert = require('node:assert/strict');
const { spawn } = require('node:child_process');
const { randomBytes, randomUUID } = require('node:crypto');
const { once } = require('node:events');
const fs = require('node:fs');
const http = require('node:http');
const { tmpdir } = require('node:os');
const { join, resolve } = require('node:path');
const { setTimeout: delay } = require('node:timers/promises');
const host = '127.0.0.1';
const device = '/api/v1/native-login/decision';
const nonce = () => randomBytes(32).toString('base64url');

async function port() {
    const server = http.createServer().listen(0, host);
    await once(server,'listening');
    const chosen = server.address().port;
    await new Promise(resolve => server.close(resolve));
    return chosen;
}

async function main() {
    const foundation = resolve(process.argv[2]);
    const traefik = resolve(process.argv[3]);
    const directory = fs.mkdtempSync(join(tmpdir(), 'nova-approval-'));
    const network = resolve(__dirname, '../deploy/network');
    const read = file => fs.readFileSync(join(network,file),'utf8');
    const write = (file, value) => fs.writeFileSync(join(directory, file),value,{mode:0o600});
    const services = [];
    let browser;
    let approvals = 0;
    const client = randomUUID(), secret = nonce(), challenge = nonce(), submission = nonce(), code = nonce();
    const bearer = [nonce(),nonce(),nonce()].join('.');
    const auth = http.createServer(async (req,res) => {
        let data = '';
        for await(const part of req) data += part;
        const body = JSON.parse(data || '{}');
        const reply = (status, payload) => {
            res.writeHead(status, {'Content-Type':'application/json'});
            res.end(JSON.stringify(payload));
        };
        if (req.method === 'POST' && req.url === '/api/v1/authentication/challenges' && body.client_id === client) {
            return reply(201,{challenge_id:challenge, provider_id:body.provider_id,
                submission_nonce:submission, expires_in:300, step:{id:'password', type:'knowledge',
                label_key:'auth.step.password.label',fields:[{id:'password',type:'password',required:true,
                masked:true, label_key:'auth.field.password.label',autocomplete:'current-password',
                input_mode:'text',validation:{min_length:1,max_length:512}}]}});
        }
        if (req.url === '/api/v1/authentication/challenges/'+challenge+'/steps/password'
                && body.submission_nonce === submission && body.fields.password === 'fixture') {
            return reply(200,{status:'complete',challenge_id:challenge,authorization_code:code});
        }
        if (req.url === '/api/v1/authentication/exchange' && body.code === code
                && req.headers.authorization === 'Basic '+Buffer.from(client+':'+secret).toString('base64')) {
            return reply(200,{response_mode:'identity_only',identity:{authenticatable_id:'fixture-identity',
                email:'member@example.test', email_verified:true,display_name:'Test Member'},
                portal_access:{access_token:bearer,expires_in:300}});
        }
        if (req.url === device && req.method === 'POST' && req.headers.authorization === 'Bearer '+bearer
                && body.user_code === 'ABCDE-FGHJK' && body.decision === 'approve') {
            approvals++;
            return reply(200,{status:'approved'});
        }
        reply(403,{error:'denied'});
    });
    try {
        fs.symlinkSync(foundation,join(directory,'Nova-Web-Foundation'),'dir');
        fs.mkdirSync(join(directory,'dynamic'));
        const runtime = 'client/.runtime/';
        fs.mkdirSync(join(directory,runtime,'portal-nova-id'),{recursive:true});
        for (const f of ['compose.env','auth.env','auth-profile.pem','keyforge-root.key','keyforge-authority.token',
                'keyforge-admin.token','auth-jwk.json','auth-jwks.json','workload-verifier.token','cdn-verifier.token']) write(runtime+f,'fixture');
        write(runtime+'active-portal-sandbox','development');
        write(runtime+'dev-client-approval','local');
        write(runtime+'portal-nova-id/client-id',client);
        write(runtime+'portal-nova-id/client-secret',secret);
        write(runtime+'portal-nova-id/session-key',nonce());
        auth.listen(0,host);
        await once(auth,'listening');
        const gateway = await port();
        const origin = 'http://'+host+':'+gateway;
        const portal = 'http://127.0.0.1:4321';
        write('static.yml',read('traefik.yml').replace('":8080"','"127.0.0.1:'+gateway+'"')
            .replace('127.0.0.1:8082','127.0.0.1:'+await port()).replace('/etc/traefik/dynamic',join(directory,'dynamic')));
        write('dynamic/routes.yml',read('routes.yml').replace('http://auth-api:8080','http://127.0.0.1:'+auth.address().port));
        write('dynamic/dev-approval.yml',read('dev-approval.yml'));
        const start = async (binary,args,route) => {
            const proc = spawn(binary,args,{cwd:directory,stdio:'inherit',
                env:{PATH:process.env.PATH,HOME:directory,INFRA_GATEWAY_PORT:String(gateway),
                    EPIC_NOVA_NOVA_ID_AUTH_ORIGIN:'http://127.0.0.1:1',ASTRO_TELEMETRY_DISABLED:'1'}});
            services.push(proc);
            for (let i=0;i<100;i++) {
                await delay(100);
                if (proc.exitCode !== null) throw new Error('test server unavailable');
                if (await fetch(route).then(async r=>{await r.body?.cancel(); return r.status !== 404}).catch(()=>false)) return;
            }
            throw new Error('local server startup timed out');
        };
        await start(traefik,['--configFile='+join(directory,'static.yml')],origin+'/api/v1/authentication/bootstrap');
        const headers = {authorization:'Bearer '+bearer};
        for (const options of [{method:'GET',headers},{method:'POST'},{method:'POST',headers:{...headers,origin:portal}}]) {
            assert.equal((await fetch(origin+device,options)).status,404);
        }
        assert.equal((await fetch(origin+device,{method:'POST',headers,body:'x'.repeat(1200)})).status,413);
        await start(process.execPath,[join(__dirname,'start-network-portal.mjs'),join(directory,'client')],portal+'/network/device/');
        browser = await chromium.launch({executablePath:process.env.CHROMIUM || '/usr/bin/chromium',
            args:['--disable-background-networking','--disable-dev-shm-usage']});
        const page = await browser.newPage();
        await page.route('**/*', route => new URL(route.request().url()).origin === portal ? route.continue() : route.abort());
        await page.goto(portal+'/network/device/');
        const login = await page.evaluate(async () => {
            const call = (path,payload) => fetch('/network/api/nova-id/'+path,{method:'POST',
                headers:{'X-Requested-With':'XMLHttpRequest','Content-Type':'application/json'},body:JSON.stringify(payload)});
            const begin = await call('challenges',{provider_id:'com.epicnova.authentication_provider.password',
                identifier:{type:'email',value:'member@example.test'}});
            if (begin.status !== 201) return [begin.status];
            const step = await call('challenges/'+(await begin.json()).challenge_id+'/steps/password',{fields:{password:'fixture'}});
            return [begin.status,step.status];
        });
        assert.deepEqual(login,[201,200]);
        await page.goto(portal+'/network/device/');
        await page.locator('#native-device-code').fill('ABCDE-FGHJK',{timeout:5000});
        await page.locator('button[value="approve"]').click();
        await page.getByText('Sign-in approved. Return to Celestia Nova.').waitFor({timeout:8000});
        assert.equal(approvals,1);
        assert.ok(!(await page.content()).includes(bearer));
        console.log('PASS local portal, browser session, Traefik rules and device approval with test authority');
    } finally {
        await browser?.close();
        for(const proc of services.reverse()) {
            if (proc.exitCode === null && proc.pid) {const wait = once(proc,'exit'); proc.kill(); await wait;}
        }
        auth.close();
        fs.rmSync(directory,{recursive:true,force:true});
    }
}
main().catch(e=>{console.error(e);process.exitCode=1;});
