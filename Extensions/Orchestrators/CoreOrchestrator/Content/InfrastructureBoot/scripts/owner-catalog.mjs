import {createHash} from 'node:crypto';

// A separate pinned topology. It can never enter the local development Compose path.
const native = new Set(['wireguard','mariadb','postgresql','portal-tls']);
const graph = {
    wireguard: [], mariadb:['wireguard'], postgresql:['wireguard'],
    keyforge:['wireguard'], redis:['keyforge'], rabbitmq:['keyforge'],
    celestia:['postgresql','keyforge','rabbitmq','redis'], 'provider-host':['keyforge'],
    'auth-api':['mariadb','redis','provider-host','keyforge'],
    'package-service':['celestia'], 'fleet-registry':['celestia'],
    coredns:['postgresql','redis','celestia'], stalwart:['postgresql','keyforge'],
    gateway:['auth-api','celestia','keyforge','postgresql','redis'],
    'network-portal':['gateway','auth-api'], 'portal-tls':['network-portal','wireguard'],
    novaverse:['auth-api','mariadb','redis'], 'document-center':['auth-api'],
    'everything-gorgeous-api':['auth-api','mariadb'],
    'portfolio-api':['auth-api','mariadb'], 'portfolio-web':['portfolio-api'], 'studio-web':['gateway'],
};
const git = (repo, ref, dockerfile, domain, port, name, context='.') => ({
    repository:repo ? 'https://github.com/'+(repo.includes('/') ? repo : 'Epic-Nova/'+repo)+'.git' : '',
    ref, context, dockerfile, env_file:'env/'+name+'.env', domain, port, enabled:true,
});
const sources = {
    'auth-api':git('Auth-API','fd61a081b018145959e2846ea034351b97ea23fe','@celestia/auth','auth.api.epicnova.net','8080','auth-api'),
    'network-portal':git('Nova-Web-Foundation','b9afa34a659d7a5d8cd1080a0fc5ad2674799733','@celestia/portal','dashboard.network.epicnova.net','4321','network-portal'),
    novaverse:git('Novaverse-Website','e673a6b8ce471f2f2c9e786529a02b0dbccc963d','@celestia/laravel','epicnova.net','8080','novaverse'),
    'document-center':git('Nova-Document-Center','69ac612fc234012694524b67f111f8c32a332341','docker/Dockerfile','docs.epicnova.net','3001','document-center'),
    'everything-gorgeous-api':git('Everything-Gorgeous','170e7985f0180094b5bc45246ad18db71f68a157','@celestia/laravel','','8080','everything-gorgeous-api'),
    'portfolio-api':git('Epgenix/Portfolio','','@celestia/laravel','','8080','portfolio-api','Backend'),
    'portfolio-web':git('Epgenix/Portfolio','','@celestia/astro','','4321','portfolio-web','Frontend'),
    'studio-web':git('','','Dockerfile','','','studio-web'),
};
const host = '10.77.240.1';
const placements = Object.entries(graph).map(([id,requires])=>({
    id,requires,availability:'planning',target:host,install:native.has(id)?'native':'container',
}));
const fingerprint = createHash('sha256').update(JSON.stringify({profile:'ubuntu22-1',placements})).digest('hex');
export const ownerCatalog=()=>({base_url:'https://owner.invalid',schema_version:2,fingerprint,
    data:{offerings:structuredClone(placements),minimum_groups:placements.map(({id})=>({label:id,options:[id]}))}});
export const ownerPlan=()=>({
    version:2, catalog:{base_url:'https://owner.invalid',fingerprint},
    nodes:placements.map(({id,install,target})=>({id,install,target,...(sources[id]?{source:structuredClone(sources[id])}:{})})),
    edges:placements.flatMap(({id,requires})=>requires.map(to=>({from:id,to}))),
});
const path = /^(?:[A-Za-z0-9_][A-Za-z0-9_.-]*\/)*[A-Za-z0-9_][A-Za-z0-9_.-]*$/;
const domain = /^(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}$/;
// Tree links are draft inputs only. Pin Git resolves their branch before a build.
const treeLink = /^https:\/\/github\.com\/[a-zA-Z0-9_-]+\/[a-zA-Z0-9_-][a-zA-Z0-9_.-]*\/tree\/([A-Za-z0-9_][A-Za-z0-9_.-]*)\/(.+)$/;
export function validateOwner(plan, ready=false) {
    const domains = new Set();
    const enabled = new Set();
    const envFiles = new Set();
    const pending = [];
    for(const node of plan.nodes) {
        const {id,source:s}=node;
        const expected=placements.find(o=>o.id===id);
        const invalid=()=>{throw new Error('Review owner placement or Git settings for '+id+'.')};
        if(!expected || node.install!==expected.install || node.target!==host ||
           Object.keys(node).some(k=>!['id','source','target','install'].includes(k))) invalid();
        if(!sources[id]) {if(s!==undefined)invalid();enabled.add(id);continue}
        if(!s || typeof s!=='object' || Object.keys(s).length!==8 || typeof s.enabled!=='boolean' ||
           ['repository','context','dockerfile','domain','ref','env_file','port'].some(k=>typeof s[k]!=='string'||s[k].length>256||/[^ -~]/.test(s[k]))) invalid();
        const tree = s.repository.match(treeLink);
        if(tree && (ready || s.ref || !path.test(tree[2]) || tree[1].includes('..') ||
                tree[1].endsWith('.') || tree[1].endsWith('.lock'))) invalid();
        if((s.repository && !tree && !/^(?:https:\/\/github\.com\/|git@github\.com:)[a-zA-Z0-9_-]+\/[a-zA-Z0-9_-][a-zA-Z0-9_.-]*\.git$/.test(s.repository)) ||
           (s.ref && !/^[0-9a-f]{40}$/.test(s.ref)) ||
           (s.domain && (!domain.test(s.domain)||s.domain.length>253)) ||
           (s.port && (!/^[1-9][0-9]{0,4}$/.test(s.port)||Number(s.port)>65535)) ||
           (s.context && s.context!=='.'&&!path.test(s.context)) ||
           (s.dockerfile && !(s.dockerfile===sources[id].dockerfile || path.test(s.dockerfile) ||
               (id==='studio-web' && s.dockerfile==='@celestia/astro'))) ||
           (s.env_file && (!path.test(s.env_file)||!s.env_file.startsWith('env/')||!s.env_file.endsWith('.env')))) invalid();
        const recipePort = s.dockerfile==='@celestia/astro' ? '4321' : sources[id].port;
        if (s.dockerfile.startsWith('@celestia/') && s.port && s.port!==recipePort)invalid();
        if (s.env_file) {
            const file=s.env_file.toLowerCase();
            if (placements.some(p=>p.id!==id && file==='env/'+p.id+'.env') || envFiles.has(file)) invalid();
            envFiles.add(file);
        }
        if (!s.enabled) continue;
        enabled.add(id);
        if(s.domain && domains.has(s.domain))invalid();
        if(s.domain)domains.add(s.domain);
        for(const [key,value] of Object.entries(s))if(value==='')pending.push(id+'.'+key);
    }
    for (const id of enabled) if(graph[id].some(dep=>!enabled.has(dep)))throw new Error('A dependency of '+id+' is disabled.');
    if (ready && pending.length)throw new Error('Complete the plan first: '+pending.join(', '));
    return pending;
}
