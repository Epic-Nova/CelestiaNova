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
