import test from 'node:test';
import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import {ownerPlan,ownerCatalog,validateOwner} from './owner-catalog.mjs';
import {currentPlanCatalog,validatePlan,localArguments,developmentCatalog} from './control.mjs';

const source=(plan,id)=>plan.nodes.find(n=>n.id===id).source;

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
