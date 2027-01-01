import test from 'node:test';
import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import {ownerPlan,ownerCatalog,validateOwner} from './owner-catalog.mjs';
import {currentPlanCatalog,validatePlan,localArguments,developmentCatalog} from './control.mjs';

const source=(plan,id)=>plan.nodes.find(n=>n.id===id).source;

test('one repository, two isolated project roots and separate runtime settings',()=>{
    const plan=ownerPlan();
    const api=source(plan,'portfolio-api'), web=source(plan,'portfolio-web');
    assert.equal(api.repository,'https://github.com/Epgenix/Portfolio.git');
    assert.equal(web.repository,api.repository);
    assert.deepEqual([api.context,api.dockerfile,api.port],['Backend','@celestia/laravel','8080']);
    assert.deepEqual([web.context,web.dockerfile,web.port],['Frontend','@celestia/astro','4321']);
    assert.notEqual(api.env_file,web.env_file);
    assert.ok(validateOwner(plan).includes('portfolio-api.ref'));
    source(plan,'studio-web').enabled=false;
    source(plan,'everything-gorgeous-api').domain='api.example.test';
    Object.assign(web,{domain:'site.example.test',ref:'a'.repeat(40)});
    Object.assign(api,{domain:'backend.example.test',ref:web.ref});
    assert.deepEqual(validateOwner(plan,true),[]);
    for (const patch of [{port:'80'}, {dockerfile:api.dockerfile}, {domain:api.domain},
            {context:'../Backend'}, {env_file:api.env_file}]) {
        const copy=structuredClone(plan);
        Object.assign(source(copy,'portfolio-web'),patch);
        assert.throws(()=>validateOwner(copy,true));
    }
    web.repository='https://github.com/Epgenix/Portfolio/tree/master/Frontend';
    assert.throws(()=>validateOwner(plan));
    web.ref='';
    assert.deepEqual(validateOwner(plan),['portfolio-web.ref']);
    assert.throws(()=>validateOwner(plan,true));
    for (const tail of ['master/../Backend','master/folder/.git','master/foo?token=x','../secret']) {
        web.repository='https://github.com/Epgenix/Portfolio/tree/'+tail;
        assert.throws(()=>validateOwner(plan));
    }
});

test('private Ubuntu plan resolves offline, pins service placement and blocks local Compose',async()=>{
    const plan=JSON.parse(readFileSync(new URL('../examples/ubuntu22-owner.infraboot',import.meta.url)));
    assert.deepEqual(plan,ownerPlan());
    const catalog=await currentPlanCatalog(plan,'owner',()=>assert.fail('unexpected external lookup'));
    assert.equal(validatePlan(plan,undefined,catalog),plan);
    assert.throws(()=>localArguments(plan,undefined,catalog));
    assert.throws(()=>validatePlan(plan,undefined,developmentCatalog()));
    assert.equal(plan.nodes.length,22);
    assert.equal(plan.nodes.filter(n=>n.source).length,8);
    assert.ok(plan.nodes.every(n=>n.target==='10.77.240.1'));
    assert.throws(()=>validateOwner(plan,true),/portfolio.*studio/);
    for(const id of ['studio-web','portfolio-api','portfolio-web'])source(plan,id).enabled=false;
    source(plan,'everything-gorgeous-api').domain='api.example.test';
    assert.deepEqual(validateOwner(plan,true),[]);
    source(plan,'network-portal').enabled=false;
    assert.throws(()=>validateOwner(plan,true),/dependency/);
});

test('reject unsafe Git, paths, alternate targets, shared dotenv and port overrides',()=>{
    for(const patch of [{repository:'https://token@github.com/org/site.git'}, {repository:'file:///etc'},
        {ref:'master'},{env_file:'env/../.env'},{env_file:'env/Redis.env'},{env_file:'env/network-portal.env'},
        {env_file:'/var/.env'},{env_file:'env/test.env\n'},{env:'danger'},{domain:'a.test;return'},
        {domain:'dashboard.network.epicnova.net'},{context:'../bad'},{dockerfile:'../foo'},{port:'80'}]){
        const plan=ownerPlan();Object.assign(source(plan,'auth-api'),patch);
        assert.throws(()=>validatePlan(plan,undefined,ownerCatalog()));
    }
    const plan=ownerPlan();plan.nodes[0].target='local';
    assert.throws(()=>validatePlan(plan,undefined,ownerCatalog()));
});

test('private first owner address is optional and activation secrets are outside the plan',()=>{
    const plan=ownerPlan();
    plan.owner_email='operator+first@example.org';
    validateOwner(plan);
    for(const email of ['','bad','a@b.c\n','a b@c.org',null,7]){
        assert.throws(()=>validateOwner({...plan,owner_email:email}));
    }
    assert.throws(()=>validatePlan({...plan,owner_code:'0123456789'},undefined,ownerCatalog()));
});

test('every owner service exposes five depths and only trusted defaults resolve',()=>{
    const catalog=ownerCatalog();
    const legacy=ownerPlan();
    assert.ok(legacy.nodes.every(n=>n.configuration_depth==='auto'));
    for (const node of legacy.nodes) delete node.configuration_depth;
    validatePlan(legacy,undefined,catalog);
    for (const {id,configuration_profiles:profiles} of catalog.data.offerings) {
        assert.deepEqual(Object.keys(profiles),['auto','minimal','normal','intermediate','advanced']);
        assert.equal(profiles.auto.defaults.target,'10.77.240.1');
        assert.ok(profiles.auto.required.includes('install'));
        const plan=ownerPlan();
        for (const depth of Object.keys(profiles)) {
            plan.nodes.find(n=>n.id===id).configuration_depth=depth;
            validatePlan(plan,undefined,catalog);
        }
    }
    const plan=ownerPlan();
    const app=plan.nodes.find(n=>n.id==='portfolio-api');
    Object.assign(app.source,{context:'',dockerfile:'',port:'',env_file:''});
    validatePlan(plan,undefined,catalog);
    assert.deepEqual(app.source,source(ownerPlan(),'portfolio-api'));
    app.configuration_depth='normal';
    Object.assign(app.source,{context:'',env_file:'env/custom.env'});
    assert.ok(validateOwner(plan).includes('portfolio-api.context'));
    assert.equal(app.source.env_file,'env/custom.env');
    const gateway=plan.nodes.find(n=>n.id==='gateway');
    gateway.configuration_depth='advanced';
    assert.ok(validateOwner(plan).includes('gateway.cpu_shares'));
    gateway.runtime={cpu_shares:4096,restart:'always'};
    assert.ok(!validateOwner(plan).includes('gateway.cpu_shares'));
    for (const patch of [{configuration_depth:'user'}, {configuration_depth:null}, {runtime:{cpu_shares:127}},
        {runtime:{cpu_shares:8193}}, {runtime:{cpu_shares:true}}, {runtime:{restart:'bad'}},
        {runtime:{APP_KEY:'unsafe'}}, {runtime:null}]) {
        const bad=structuredClone(plan);
        Object.assign(bad.nodes.find(n=>n.id==='gateway'),patch);
        assert.throws(()=>validatePlan(bad,undefined,catalog));
    }
    plan.nodes[0].runtime={cpu_shares:512};
    assert.throws(()=>validatePlan(plan,undefined,catalog));
});

test('Advanced Laravel requires a service-bound KeyForge reference and forbids plaintext',()=>{
    const plan=ownerPlan();
    const auth=plan.nodes.find(n=>n.id==='auth-api');
    auth.configuration_depth='advanced';
    assert.ok(validateOwner(plan).includes('auth-api.app_key_ref'));
    auth.app_key_ref='keyforge://auth-api/APP_KEY';
    assert.ok(!validateOwner(plan).includes('auth-api.app_key_ref'));
    for (const policy of ['existing','create']) {
        auth.app_key_policy=policy;
        validatePlan(plan,undefined,ownerCatalog());
    }
    for (const patch of [{app_key_ref:'base64:never-display'}, {app_key_ref:'keyforge://novaverse/APP_KEY'},
        {app_key_ref:null}, {app_key_policy:'rotate'}, {app_key_policy:null}]) {
        const invalid=structuredClone(plan);
        Object.assign(invalid.nodes.find(n=>n.id==='auth-api'),patch);
        assert.throws(()=>validatePlan(invalid,undefined,ownerCatalog()),e=>!e.message.includes('never-display'));
    }
    plan.nodes.find(n=>n.id==='redis').app_key_ref='keyforge://redis/APP_KEY';
    assert.throws(()=>validatePlan(plan,undefined,ownerCatalog()));
});
