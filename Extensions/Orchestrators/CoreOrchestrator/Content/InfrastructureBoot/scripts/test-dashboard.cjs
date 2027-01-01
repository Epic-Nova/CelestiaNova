// Production-built portal against the real Primary. Only Auth, DNS and host observations use fixtures.
const { chromium } = require('playwright');
const assert = require('node:assert/strict');
const { spawn } = require('node:child_process');
const { randomBytes, randomUUID, createHash } = require('node:crypto');
const { once } = require('node:events');
const { createInterface } = require('node:readline');
const fs = require('node:fs');
const http = require('node:http');
const https = require('node:https');
const { tmpdir } = require('node:os');
const { join, resolve } = require('node:path');
const { setTimeout: delay } = require('node:timers/promises');
const host='127.0.0.1';
const nonce=()=>randomBytes(32).toString('base64url');

async function checkStorageSources(page,origin,click){
  await page.goto(origin+'/network/packages/');
  await page.locator('.pkg-main').first().waitFor();
  await page.getByLabel('Find a package').fill('novaverse');
  assert.equal(await page.locator('.pkg-main').count(),1);
  await page.getByRole('link',{name:'Inspect source'}).click();
  await page.locator('.sx-preview').waitFor();
  assert.match(await page.locator('.sx-preview').innerText(),/package:novaverse/);
  await click('Add source');
  await page.getByLabel('Source name').fill('Approved build');
  await page.getByLabel('Approved source').selectOption('package:novaverse');
  await click('Review change');
  await page.locator('.sx-dialog pre').waitFor();
  assert.match(await page.locator('.sx-dialog pre').innerText(),/Approved build/);
  await click('Confirm change');
  const alias=page.getByRole('button',{name:'Approved build',exact:true});
  await alias.waitFor();
  await page.reload();
  await alias.click();
  await page.locator('.sx-preview').waitFor();
  assert.match(await page.locator('.sx-preview').innerText(),/package:novaverse/);
  await click('Remove source');
  await click('Review change');
  await click('Confirm change');
  await alias.waitFor({state:'detached'});
  await page.locator('.sx-folder').filter({hasText:'Git revisions'}).click();
  assert.match(await page.locator('.sx-list').innerText(),/novaverse/);
  await page.locator('.sx-folder').filter({hasText:'Public CDN'}).click();
  assert.match(await page.locator('.sx-list').innerText(),/cdn:public/);
  console.log('Operator inspected the installed catalog, reviewed a new source, reloaded and removed it.');
}

async function run(){
 const dir=fs.mkdtempSync(join(tmpdir(),'portal-test-'));
 const web=resolve(process.argv[2], 'apps/network-portal');
 const children=[];
 let browser, auth;
 const write=(name,data)=>{const file=join(dir,name);fs.writeFileSync(file,data,{mode:0o600});return file};
 const child=(cmd,args,opts)=>{
   const proc=spawn(cmd,args,{stdio:['pipe','pipe','inherit'],...opts});
   children.push(proc);return proc;
 };
 try{
   const backend=child('python3',['-B',resolve(__dirname,'../deploy/celestia/test_portal_backend.py')],{cwd:dir});
   const line=async proc=>(await once(createInterface({input:proc.stdout}),'line'))[0];
   const {env,token,account,otp,profileDigest}=JSON.parse(await line(backend));
   const challenge=nonce(), client=randomUUID(), secret=nonce(), submission=nonce(), code=nonce(), device=nonce();
   const bearer=[nonce(),nonce(),nonce()].join('.');
   const bind=async()=>{const probe=http.createServer().listen(0,host); await once(probe,'listening');
     const value=probe.address().port; await new Promise(resolve=>probe.close(resolve));return value};
   const port=await bind();
   const origin='http://'+host+':'+port;
   let pkce, approved=false;
   let controlUrl=env.GATEWAY_MESH_CONTROL_URL;
   let tls={ca:fs.readFileSync(env.GATEWAY_MESH_CA_FILE),cert:fs.readFileSync(env.GATEWAY_MESH_CERT_FILE),
     key:fs.readFileSync(env.GATEWAY_MESH_KEY_FILE)};
   if(process.argv[3]){
     const gateway=await bind();
     const native=child(resolve(process.argv[3]),[],{cwd:dir,env:{
       ...env,GATEWAY_TLS_CERT_FILE:env.GATEWAY_MESH_CERT_FILE,GATEWAY_TLS_KEY_FILE:env.GATEWAY_MESH_KEY_FILE,
       GATEWAY_DEFAULT_HOST:'gateway.example.test',GATEWAY_PORT:String(gateway),GATEWAY_CATALOG_ENVIRONMENT:'production',
       GATEWAY_CATALOG_DEPLOYMENT:'release',GATEWAY_SHARD:'core',GATEWAY_ROLE:'primary',GATEWAY_STATE_DIRECTORY:dir,
       INFRA_AUTHORITY_TOKEN_FILE:write('fixture-authority',nonce()),GATEWAY_AUTHORITY_URL:'https://127.0.0.1:1'}});
     assert.equal(await line(native),'ready');
     tls={ca:tls.ca,headers:{Host:'gateway.example.test'}};
     controlUrl='https://127.0.0.1:'+gateway+'/gateway/v1/mesh/control';
   }
   let limitedOnce=false, revoked=0;
   const cert=join(dir,'auth.pem'), key=join(dir,'auth.key');
   require('node:child_process').execFileSync('openssl',['req','-x509','-newkey','rsa:2048',
     '-nodes','-days','1','-subj','/CN=localhost','-addext','subjectAltName=IP:127.0.0.1',
     '-keyout',key,'-out',cert],{stdio:'ignore'});
   auth=https.createServer({key:fs.readFileSync(key),cert:fs.readFileSync(cert)},async(req,res)=>{
     let data='';for await(const part of req)data+=part;
     const body=JSON.parse(data||'{}');
     const reply=(status,out)=>{res.writeHead(status,{'Content-Type':'application/json'});res.end(JSON.stringify(out))};
     if(req.url==='/api/v1/authentication/validate' && req.headers.authorization==='Bearer '+bearer)
       return reply(200,{valid:true,payload:{sub:['authenticatable_id:'+account,'account_id:'+account],
         Roles:['com.epicnova.roles.network-administrator'],aud:['com.epicnova.portal'],token_use:'portal_account',
         client_id:client,Scopes:['portal.network.read']}});
     if(req.url==='/api/v1/authentication/challenges' && body.client_id===client) return reply(201,{
       challenge_id:challenge,provider_id:'com.epicnova.authentication_provider.password',
       submission_nonce:submission,expires_in:300,step:{id:'password',type:'knowledge',label_key:'auth.step.password.label',
       fields:[{id:'password',type:'password',required:true,masked:true,label_key:'auth.field.password.label',
         autocomplete:'current-password',input_mode:'text',validation:{min_length:1,max_length:512}}]}});
     if(req.url==='/api/v1/authentication/challenges/'+challenge+'/steps/password'&&body.submission_nonce===submission)
       return reply(200,{status:'complete',challenge_id:challenge,authorization_code:code});
     if(req.url==='/api/v1/authentication/exchange'&&body.code===code&&req.headers.authorization==='Basic '+Buffer.from(client+':'+secret).toString('base64'))
       return reply(200,{response_mode:'identity_only',identity:{authenticatable_id:account,email:'member@example.test',
         email_verified:true,display_name:'Nova Operator'},portal_access:{access_token:bearer,expires_in:300}});
     if(req.url==='/api/v1/native-login/device-authorization'&&body.client_id==='celestia-native'){
       pkce=body.code_challenge; approved=false;
       return reply(200,{user_code:'ABCDE-FGHJK',device_code:device,expires_in:300,interval:5,verification_uri:origin+'/network/device/'});
     }
     if(req.url==='/api/v1/native-login/decision'&&req.headers.authorization==='Bearer '+bearer&&body.user_code==='ABCDE-FGHJK'&&body.decision==='approve'){
       approved=true;return reply(200,{status:'approved'});
     }
     if(req.url==='/api/v1/native-login/device-token'&&approved&&body.device_code===device&&
       createHash('sha256').update(body.code_verifier).digest('base64url')===pkce){
       approved=false;return reply(200,{access_token:token,token_type:'Bearer',expires_in:300});
     }
     if(req.url==='/api/auth/v1/authentication/logout' && req.headers.authorization==='Bearer '+token) {
       revoked++; return reply(200,{});
     }
     if(req.url==='/gateway/v1/mesh/control'&&req.headers.authorization==='Bearer '+token){
       if(body.op==='upload'&&!limitedOnce){
         limitedOnce=true;
         return reply(429,{version:1,schema_version:1,error:{code:'rate_limited'}});
       }
       const proxied=https.request(controlUrl,{...tls,method:'POST',headers:{...tls.headers,Authorization:'Bearer '+token,
         'Content-Length':Buffer.byteLength(data),'Content-Type':'application/json'}},upstream=>{
          console.log('mesh',upstream.statusCode);res.writeHead(upstream.statusCode,{'Content-Type':'application/json'});upstream.pipe(res);
       });
       proxied.on('error',err=>{console.log('test relay',err.code);reply(503,{})});proxied.end(data);return;
     }
     reply(403,{error:'denied'});
   }).listen(0,host);
   await once(auth,'listening');
   const address='https://'+host+':'+auth.address().port;
   const server=child(process.execPath,[join(web,'dist/server/entry.mjs')],{cwd:web,env:{
     ...(process.env.TEST_OWNER_MANAGEMENT?{EPIC_NOVA_PORTAL_ENVIRONMENT:'development'}:{}),
     NODE_EXTRA_CA_CERTS:cert,EPIC_NOVA_NOVA_ID_REDIRECT_URI:origin+'/network/login/',HOST:host,PORT:String(port),PATH:process.env.PATH,HOME:dir,EPIC_NOVA_NOVA_ID_AUTH_ORIGIN:address,
     EPIC_NOVA_NOVA_ID_CLIENT_ID:client,EPIC_NOVA_NOVA_ID_CLIENT_SECRET_FILE:write('oauth',secret),
     EPIC_NOVA_NOVA_ID_SESSION_KEY_FILE:write('key',nonce()),EPIC_NOVA_CONTROL_ORIGIN:address}});
   for(let i=0;i<80;i++){
     if(await fetch(origin+'/network/control/',{redirect:'manual'}).then(r=>r.status===302).catch(()=>false))break;
     await delay(120);
   }
   browser=await chromium.launch({executablePath:process.env.CHROMIUM||'/usr/bin/chromium',args:['--disable-dev-shm-usage']});
   const page=await browser.newPage({viewport:{width:1460,height:1000},reducedMotion:'reduce'});
   page.setDefaultTimeout(15000);
   const errs=[];page.on('pageerror',err=>errs.push(err.message));
   page.on('response',resp=>{if(resp.url().endsWith('/api/control')) console.log('operator response',resp.status())});
   await page.route('**/*',r=>new URL(r.request().url()).origin===origin?r.continue():r.abort());
   const screenshot=async name=>{
     if(!process.env.CELESTIA_SCREENSHOTS)return;
     // Keep exports restricted to these synthetic fixtures. Never capture a failure,
     // a challenge or a list of tenants.
     const rows={control:['blue'],mobile:otp?['mail · pc']:['blue'],vpn:['mail · pc'],onboarding:['Demo project']};
     assert.deepEqual(await page.locator('#nc-rows .nc-row b').allTextContents(),rows[name]);
     assert.equal(await page.locator('input[autocomplete=one-time-code], input[type=password]').count(),0);
     assert.deepEqual((await page.locator('#nc-network option').allTextContents()).sort(),
       ['All networks','Core infrastructure','Demo tenant','Epic Nova','Partner sandbox']);
     await page.screenshot({path:join(process.env.CELESTIA_SCREENSHOTS,name+'.png'),animations:'disabled',fullPage:name!=='onboarding'});
   };
   try{
     await page.goto(origin+'/network/control/');
     const signed=await page.evaluate(async()=>{
       const post=(path,payload)=>fetch('/network/api/nova-id/'+path,{method:'POST',headers:{
         'Content-Type':'application/json','X-Requested-With':'XMLHttpRequest'},body:JSON.stringify(payload)});
       const c=await post('challenges',{provider_id:'com.epicnova.authentication_provider.password',identifier:{type:'email',value:'member@example.test'}});
       const result=await post('challenges/'+(await c.json()).challenge_id+'/steps/password',{fields:{password:'fixture'}});
       return [c.status,result.status];
     });
     assert.deepEqual(signed,[201,200]);
     await page.goto(origin+'/network/control/');
     const click=name=>page.getByRole('button',{name,exact:true}).click();
     const stale=await page.evaluate(async()=>(await fetch('/network/api/control',{method:'POST',body:'{}'})).status);
     assert.equal(stale,403);
     await click('Connect to Celestia');
     await click('Approve connection');
     await page.locator('#nc-explore').waitFor();
     assert.equal(await page.locator('#nc-workspace').isVisible(),false);
     await click('Explore resources');
     await page.locator('#nc-rows .nc-row').first().waitFor();
     assert.equal(await page.locator('#nc-layers button').count(),4);
     assert.ok(!(await page.content()).includes(token));
     if(process.env.TEST_OWNER_SERVERS==='1'){
       await page.goto(origin+'/network/servers/');
       await click('Add server');
       await page.getByPlaceholder('edge-02').fill('edge-02');
       await page.getByPlaceholder('fra-1').fill('fra-1');
       await page.getByLabel('Third party').check();
       await click('Review change');
       await click('Confirm change');
       await page.locator('.mh-host[data-state="Pending"]').waitFor();
       assert.match(await page.locator('.mh-host[data-state="Pending"]').innerText(),/edge-02/);
       if(process.env.CELESTIA_SCREENSHOTS)
         await page.screenshot({path:join(process.env.CELESTIA_SCREENSHOTS,'servers.png'),animations:'disabled'});
       await page.reload();
       await page.locator('.mh-host[data-state="Pending"]').click();
       await click('Remove server approval');
       await click('Review change');
       await click('Confirm change');
       await page.locator('.mh-host[data-state="Pending"]').waitFor({state:'detached'});
       await page.locator('.mh-host[data-state="Local"]').waitFor();
       await page.locator('.mh-host[data-state="Verified"]').click();
       await click('Approve recipe');
       await page.locator('[name=ring]').selectOption('third');
       await page.locator('[name=role]').fill('site-web');
       await page.locator('[name=packageId]').fill('net.example.role.web');
       await page.locator('[name=channel]').selectOption('beta');
       await page.locator('[name=version]').fill('1.0.0');
       await page.locator('[name=sha256]').fill('c'.repeat(64));
       if(process.env.CELESTIA_SCREENSHOTS)
         await page.screenshot({path:join(process.env.CELESTIA_SCREENSHOTS,'recipe.png'),animations:'disabled',fullPage:true});
       await click('Review change');
       await click('Confirm change');
       await page.getByText('Awaiting worker',{exact:true}).waitFor();
       await click('Clear recipe');
       await click('Review change');
       await click('Confirm change');
       await page.getByText('Awaiting worker',{exact:true}).waitFor({state:'detached'});
       await checkStorageSources(page,origin,click);
       assert.deepEqual(errs,[]);
       console.log('Operator connected. Registered, refreshed and withdrew a pending host.');
       return;
     }
     const management=!!process.env.TEST_OWNER_MANAGEMENT;
     assert.equal(await page.locator('[data-depth="auto"]').getAttribute('aria-pressed'),'true');
     await page.locator('#portal-menu-toggle').click();
     await click('Advanced');
     assert.equal(await page.locator('[data-depth="advanced"]').getAttribute('aria-pressed'),'true');
     assert.deepEqual(await page.locator('#nc-tabs button').evaluateAll(tabs=>tabs.map(t=>t.dataset.section)),
       ['', 'instances', 'gateways', 'sites', 'dns', 'mail', 'vpn', 'certificates', 'fleet', 'backups', ...(management?['keyforge','services']:[]), 'packages']);
     for (const id of ['mail','vpn','certificates','sites','instances','dns','fleet','gateways','backups']) {
       await page.goto(origin+'/network/management/');
       await page.locator('a[href="/network/control/'+id+'/"]').first().click();
       await page.locator('[data-control][data-section="'+id+'"] #nc-workspace').waitFor({timeout:6000});
       assert.equal(await page.locator('.nc-orbits').isVisible(),false);
       assert.equal(await page.locator('#nc-tabs').isVisible(),false);
       if(id!=='dns')assert.equal(await page.locator('#nc-guide').isVisible(),false);
       if(id==='gateways' && management){
         await page.locator('#nc-rows button').filter({hasText:'Traefik · ingress'}).click({timeout:4000});
         const measurements=page.locator('#nc-details .nc-observations');
         await measurements.waitFor({timeout:4000});
         assert.match(await measurements.innerText(),/≤ 100 ms/);
         assert.match(await measurements.innerText(),/5.00%/);
         assert.equal(await page.locator('#nc-details .nc-actions button').count(),0);
       }
       if(id==='dns' && management){
         const editor=page.locator('#nc-zone-editor');
         const managed=editor.locator('.dz-managed');
         await managed.getByText('Managed by Cloudflare').waitFor();
         assert.equal(await managed.locator('.dz-ops button').count(),0);
         assert.ok((await managed.textContent()).includes('jade.ns.cloudflare.com'));
         assert.ok((await managed.textContent()).includes('managed-origin.example.net'));
         await page.locator('#nc-record').click();
         assert.equal(await page.locator('dialog[open]').count(),0);
         const proxy=editor.locator('[name=proxy]');
         await proxy.selectOption('Proxied');
         assert.equal(await editor.locator('[name=ttl]').isDisabled(),true);
         await editor.locator('[name=type]').selectOption('SRV');
         assert.equal(await editor.locator('.dz-parts input').count(),4);
         await editor.locator('[name=type]').selectOption('TXT');
         assert.equal(await proxy.isDisabled(),true);
         assert.equal(await proxy.inputValue(),'DNS only');
         await editor.locator('[name=name]').fill('_portal');
         await editor.locator('[name=value]').fill('operator-test');
         await click('Review change');
         await editor.getByRole('button',{name:'Confirm change'}).waitFor();
         assert.equal(await page.locator('dialog[open]').count(),0);
         await click('Confirm change');
         await page.getByText(/Cloudflare confirmed the record change/).waitFor();
         await editor.locator('[data-type=TXT]').click();
         assert.deepEqual(await editor.locator('.dz-name').allTextContents(),['_portal.example.net']);
         await editor.locator('[data-type=""]').click();
         await page.setViewportSize({width:390,height:844});
         assert.ok(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth));
         await page.setViewportSize({width:1460,height:1000});
       }
       if(id==='vpn'){
         const panel=page.locator('#nc-vpn');
         await panel.waitFor();
         assert.doesNotMatch(await page.locator('#nc-workspace').textContent(),/owner\.conf/);
         assert.equal(await page.locator('#nc-count').textContent(),otp?'1':'0');
         assert.equal(await page.locator('#nc-rows .nc-row').count(),otp?1:0);
         if(management){
           await panel.getByRole('button',{name:'New VPN profile'}).click();
           const target=page.locator('#nc-form [name=target]');
           assert.ok(await target.isDisabled());
           await page.getByLabel('Another account').check();
           assert.ok(await target.isVisible());
           await target.fill('alice@example.test');
           await page.locator('#nc-form [name=device]').fill('lab');
           await page.setViewportSize({width:390,height:844});
           assert.ok(await page.locator('#nc-modal').evaluate(dialog=>dialog.scrollWidth<=dialog.clientWidth));
           assert.match(await page.locator('#nc-form').textContent(),/encrypted channel/);
           await page.locator('#nc-form [name=otp]').fill('000000');
           const file=page.waitForEvent('download');
           await click('Create and download .conf');
           const issued=await file;
           assert.equal(issued.suggestedFilename(),'vpn-123456789ab.conf');
           await issued.delete();
           const device=page.locator('#nc-rows .nc-row').filter({hasText:'alice@example.test'});
           await device.waitFor();
           assert.match(await page.locator('#nc-feedback').textContent(),/verified account holder/);
           assert.equal(await page.locator('#nc-count').textContent(),otp?'2':'1');
           assert.equal(await page.locator('#nc-form [name=otp]').count(),0);
           await page.locator('#nc-search').fill('10000000-0000-0000-0000-000000000001');
           await device.click();
           const details=await page.locator('#nc-details').textContent();
           assert.match(details,/Alice/);
           assert.match(details,/alice@example\.test/);
           assert.ok(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth));
           await page.setViewportSize({width:1460,height:1000});
           await click('Revoke device');
           await click('Review');
           await page.getByRole('dialog').getByText(/alice@example\.test/).waitFor();
           await click('Confirm change');
           await device.waitFor({state:'detached'});
         }else{
           assert.equal(await panel.locator('button').count(),0);
           await panel.locator('summary').click();
           assert.match(await panel.textContent(),/python3 enable_vpn.py --check/);
         }
       }
       if(id==='mail'){
         await page.locator('#nc-mail a[href="/network/control/vpn/"]').waitFor({timeout:3000});
         await page.locator('#nc-mail a[href="https://mlsrv1.epicnova.net/admin/"]').waitFor({timeout:3000});
         if(management){
           const selectDomain=name=>page.locator('#nc-rows .nc-row').filter({has:page.getByText(name,{exact:true})}).click();
           const verifySecret=async(address,notice)=>{
             await click('Review');
             await click('Confirm change');
             const panel=page.locator('.nc-issued');
             await panel.waitFor({timeout:5000});
             assert.equal(await panel.locator('strong').textContent(),address);
             assert.equal(await panel.locator('code').textContent(),'Z'.repeat(43));
             await click('I saved the password');
             await panel.waitFor({state:'detached'});
             await page.getByText(notice,{exact:true}).waitFor({timeout:5000});
             assert.ok(!(await page.content()).includes('Z'.repeat(43)));
           };
           await selectDomain('customer.test');
           await click('Create mailbox');
           await page.locator('#nc-form [name=name]').fill('support');
           await verifySecret('support@customer.test','Created mailbox.');
           const directory=page.locator('.nc-mail-directory');
           await directory.getByRole('searchbox').fill('ali');
           assert.equal(await directory.locator('li').count(),1);
           await click('New password · alice@customer.test');
           assert.equal(await page.locator('#nc-form [name=user]').inputValue(),'alice');
           await verifySecret('alice@customer.test','Changed mailbox password.');
           await selectDomain('example.test');
           await click('Create mail domain');await click('Review');await click('Confirm change');
           await page.getByText('Created mail domain.',{exact:true}).waitFor({timeout:5000});
           await page.getByRole('button',{name:'Create mailbox',exact:true}).waitFor({timeout:5000});
         }
         await page.setViewportSize({width:390,height:844});
         assert.ok(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth));
         await page.setViewportSize({width:1460,height:1000});
       }
     }
     if(management){
       await page.goto(origin+'/network/plan/');
       await page.locator('.rp-button[data-action=inventory]:enabled').waitFor();
       assert.ok(await page.locator('.pc-board [data-node]').count()>0);
       assert.ok(await page.locator('.pc-wires').evaluate(svg=>svg.getBoundingClientRect().width>0));
       assert.ok(await page.locator('.pc-stroke').count()>0);
       await page.locator('[data-type="vpn"]').click();
       await page.locator('[name=name]').fill('Developers');
       await page.locator('[name=scope]').selectOption('Shared');
       await page.locator('[name=principal]').fill('devs');
       await page.locator('[name=principal]').press('Tab');
       await page.locator('.rp-routes select').selectOption({index:0});
       await click('Connect');
       const [download]=await Promise.all([page.waitForEvent('download'),click('Save draft')]);
       const saved=JSON.parse(fs.readFileSync(await download.path(),'utf8'));
       const dev=saved.nodes.find(n=>n.label==='Developers');
       assert.equal(dev.fields.scope,'Shared');
       assert.equal(dev.fields.principal,'devs');
       assert.ok(saved.edges.some(e=>e.from===dev.id));
       await page.locator('.rp-tools input[type=file]').setInputFiles(await download.path());
       await page.getByText('Draft opened.',{exact:false}).first().waitFor();
     }
     await page.goto(origin+'/network/control/');
     await page.locator('#nc-tabs [data-section=instances]').click();
     if(management){
       await page.locator('#nc-rows .nc-row').filter({hasText:'novaverse'}).click();
       await page.locator('#portal-menu-toggle').click();
       await click('Auto');
       assert.equal(await page.locator('.nc-key-ref').count(),0);
       await page.locator('#portal-menu-toggle').click();
       await click('Advanced');
       await page.locator('#nc-details button').filter({hasText:'KeyForge'}).click();
       await click('Create key version');
       await page.locator('[name=alias]').fill('rotation-2');
       await click('Review');
       await click('Confirm change');
       await page.getByText('Version created in test vault.').waitFor();
       await click('Tune container');
       assert.equal(await page.locator('[name=weight]').inputValue(),'1024');
       await click('Cancel');
       await page.locator('#nc-tabs button[data-section=keyforge]').click();
       await page.locator('#nc-rows .nc-row').filter({hasText:'auth-api'}).click();
       await click('Rotate Auth key');
       const backup=page.locator('[name=backup]');
       assert.equal(await backup.isChecked(),false);
       await backup.check();
       await click('Review');
       await page.getByText(/Pause Auth, re-encrypt/).waitFor();
       await click('Confirm change');
       await page.getByText('Rotation approved in test vault.').waitFor();
       await page.locator('#nc-tabs [data-section=services]').click();
       await click('New service');
       await click('Continue');
       await page.locator('[name=name]').fill('sample');
       await click('Continue');
       assert.equal(await page.locator('.en-reference-editor input[type=checkbox]').isChecked(),true);
       await click('Continue');
       await page.locator('.en-reference-editor select').selectOption('keyforge://test/token');
       await click('Review');
       await click('Confirm change');
       await page.getByText('Test image built.').waitFor();
       await page.locator('#nc-tabs [data-section=instances]').click();
     }
     await screenshot('control');
     await click('VPN profiles');
     await page.locator('#nc-vpn').waitFor();
     assert.equal(await page.locator('#nc-tabs [data-section=vpn] small').textContent(),otp?'1':'0');
     const mobile=async()=>{
       await page.setViewportSize({width:390,height:844});
       await page.evaluate(()=>window.scrollTo({top:0,behavior:'instant'}));
       assert.ok(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth));
       await screenshot('mobile');
       await page.setViewportSize({width:1460,height:1000});
     };
     if(management){
       await click('New VPN profile');
       assert.ok(await page.getByLabel('My account').isChecked());
       assert.equal(await page.locator('[name=target]').inputValue(),'');
       await page.locator('[name=device]').fill('lab');
       await page.locator('[name=otp]').fill('000000');
       const saving=page.waitForEvent('download');
       await click('Create and download .conf');
       const file=await saving;
       assert.equal(file.suggestedFilename(),'vpn-123456789ab.conf');
       await file.delete();
       const device=page.locator('#nc-rows .nc-row').filter({has:page.getByText('lab',{exact:true})});
       await device.click();
       assert.match(await page.locator('#nc-details').textContent(),/My account/);
       assert.equal(await page.locator('#nc-tabs [data-section=vpn] small').textContent(),otp?'2':'1');
       await click('Revoke device');
       await click('Review');
       await click('Confirm change');
       await device.waitFor({state:'detached'});
     }else if(otp){
       await page.getByRole('button',{name:'Download .conf'}).waitFor();
       await screenshot('vpn');
       await mobile();
       await click('Download .conf');
       const field=page.locator('#nc-form input[name=otp]');
       await field.fill('000000');await click('Download');
       await page.locator('#nc-error').waitFor();
       assert.equal(await field.inputValue(),'');
       await field.fill(otp);
       const ready=page.waitForEvent('download');
       await click('Download');
       const profile=await ready;
       assert.ok(profile.suggestedFilename().endsWith('.conf'));
       assert.equal(createHash('sha256').update(fs.readFileSync(await profile.path())).digest('hex'),profileDigest);
       await profile.delete();
     }else{
       await page.locator('#nc-rows .nc-empty').waitFor();
       assert.equal(await page.locator('#nc-details button').count(),0);
       await page.locator('#nc-tabs [data-section=instances]').click();
       await mobile();
     }
     await page.locator('#nc-layers .nc-third').click();
     assert.equal(await page.locator('#nc-rows .nc-row').count(),3);
     await page.locator('#nc-rows .nc-row').filter({hasText:'app.customer.test'}).click();
     const associated=page.locator('#sd-hosting');
     await associated.waitFor();
     assert.equal(await associated.getByRole('link',{name:'Open service'}).getAttribute('href'),
       '/network/control/instances/?service=novaverse');
     assert.equal(await page.locator('#nc-details').getByRole('button',{name:'Upload release'}).count(),0);
     await click('All layers');
     await page.locator('#nc-tabs [data-section=instances]').click();
     await page.locator('#nc-rows .nc-row').filter({hasText:'blue'}).click();
     await click('Edit weight');
     await page.locator('[name=weight]').fill('33');
     await click('Review');
     await click('Confirm change');
     await page.getByText('blue · ready · weight 33').waitFor();
     await click('Certificates');
     const download=page.waitForEvent('download');
     await click('Download PEM');
     await click('Download');
     const pem=await download;
     assert.equal(pem.suggestedFilename(),'root-ca.pem');
     assert.ok(fs.readFileSync(await pem.path(),'utf8').startsWith('-----BEGIN CERTIFICATE-----'));
     await click('New website');await click('Continue');
     await page.locator('#nc-form [name=name]').fill('Demo project');
     await page.locator('#nc-form [name=domain]').fill('studio.customer.test');
     await click('Review');await click('Confirm change');
     await click('Check DNS');await click('Review');await click('Confirm change');
     await page.locator('#nc-feedback').filter({hasText:'DNS verified.'}).waitFor();
     await click('Upload release');
     await page.locator('input[type=file]').setInputFiles({name:'index.html',mimeType:'text/html',
        buffer:Buffer.from('<html><body>'+' '.repeat(13000)+'<h1>Test</h1></body></html>')});
     assert.equal(await page.locator('[name=legal_page]').isVisible(),false);
     await page.locator('[name=legal]').check();await page.locator('[name=account]').check();
     assert.equal(await page.locator('[name=legal_page]').isVisible(),true);
     assert.equal(await page.locator('[name=account_page]').isVisible(),true);
     await screenshot('onboarding');
     await click('Review');await click('Confirm change');
     await click('Publish release');await click('Review');await click('Confirm change');
     await page.getByText(/Published release/).waitFor();
     assert.ok(limitedOnce);
     await page.locator('a[href="https://studio.customer.test/"]').waitFor();
     await click('New website');await click('Browse packages and Git sources');
     await click('Git sources');await click('Continue');
     assert.equal(await page.locator('#nc-form [name=domain]').inputValue(),'app.customer.test');
     await click('Review');await click('Confirm change');
     await click('Assign source');await click('Git sources');await click('Review');
     await page.getByText(/link app.customer.test to git:novaverse/).waitFor();
     await click('Confirm change');
     await page.getByText('git:novaverse',{exact:true}).waitFor();
     const detail='/network/control/instances/?service=novaverse';
     if(management){
       assert.match(await associated.textContent(),/cn-owner-novaverse/);
       assert.equal(await associated.getByRole('link',{name:'APP_KEY settings'}).getAttribute('href'),detail+'#sd-app-key');
     }
     await associated.getByRole('link',{name:'Open service'}).click();
     await page.locator('#sd-package').waitFor();
     assert.equal(page.url(),origin+detail);
     assert.equal(await page.locator('#nc-heading').textContent(),'NovaVerse');
     assert.equal(await page.locator('#nc-workspace').isVisible(),false);
     assert.equal(await page.locator('#sd-access a').first().getAttribute('href'),'https://app.customer.test/');
     assert.match(await page.locator('#sd-package').textContent(),/Test\/Website\.git/);
     assert.match(await page.locator('#sd-websites').textContent(),/git:novaverse/);
     assert.equal(await page.locator('#nc-service a[href="/network/plan/"]').count(),1);
     await click('Check DNS');
     await click('Cancel');
     if(management){
       await click('Tune container');
       assert.equal(await page.locator('[name=weight]').inputValue(),'1024');
       await click('Cancel');
       await click('Assign version');
       assert.deepEqual(await page.locator('dialog [name=alias] option').allTextContents(),['current','next']);
       await click('Cancel');
     }else{
       assert.equal(await page.locator('#sd-app-key').count(),0);
       assert.equal(await page.locator('#sd-containers button').count(),0);
     }
     await page.locator('#sd-dns').getByRole('link',{name:'Open DNS'}).first().click();
     const chosen=await page.locator('#nc-zone-editor select').first().inputValue();
     assert.deepEqual(JSON.parse(chosen),['client','customer.test','CoreDNS']);
     await page.goto(origin+'/network/control/');
     await page.locator('#nc-rows .nc-row').first().waitFor();
     await click('Disconnect');
     await page.locator('#nc-connect').waitFor();
     assert.equal(revoked,1);
     await click('Connect to Celestia'); await click('Approve connection');
     await page.locator('#nc-rows .nc-row').first().waitFor();
     assert.equal(await page.evaluate(async()=>(await fetch('/network/api/nova-id/logout',{method:'POST',
       headers:{'Content-Type':'application/json','X-Requested-With':'XMLHttpRequest'},body:'{}'})).status),200);
     assert.equal(revoked,2);
     await click('Refresh');
     await page.getByText('Sign in to Nova ID again to continue.').waitFor();
     assert.equal(await page.locator('#nc-rows .nc-row').count(),0);
     assert.deepEqual(errs,[]);
     console.log('PASS portal login, CSRF, approval, four networks, owner menus, Git source assignment, scoped weight, PEM, website and logout',management?'with personal and delegated VPN enrollment':otp?'with verified KeyForge profile':'with empty VPN');
   }catch(error){
     console.log('Feedback:',await page.locator('#nc-feedback').textContent().catch(()=>''),await page.locator('#nc-error').textContent().catch(()=>''),errs);
     throw error;
   }
 }finally{
   await browser?.close();
   auth?.close();
   for(const proc of children){proc.stdin.end();proc.kill()}
   fs.rmSync(dir,{recursive:true,force:true});
 }
}
run().catch(e=>{console.error(e.message);process.exitCode=1});
