import {createHash} from 'node:crypto';
import {readFileSync} from 'node:fs';

const profiles = JSON.parse(readFileSync(new URL('./owner-profiles.json',import.meta.url)));
export const configurationDepths = Object.freeze(Object.keys(profiles.depths));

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
    'auth-api':git('Auth-API','a22dd7068a618c77130bd21fae0ff6551c66398b','@celestia/auth','auth.api.epicnova.net','8080','auth-api'),
    'network-portal':git('Nova-Web-Foundation','5f0e081f540ae72470150ebf7eda9b23e40f20e7','@celestia/portal','dashboard.network.epicnova.net','4321','network-portal'),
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
// Profiles come only from the shipped catalog. The plan selects a depth and
// supplies field values. It cannot change the rules governing those values.
export function ownerProfile(id, depth='auto') {
    const placement = placements.find(o => o.id === id);
    if (!placement || !configurationDepths.includes(depth)) throw new OwnerIssue('Choose a valid configuration depth.');
    const {target,install} = placement;
    const defaults = {target,install};
    const required = ['target','install'];
    const extra = profiles.services[id]?.[depth] ?? {};
    required.push(...(extra.required ?? []));
    if (install === 'container') {
        Object.assign(defaults, profiles.containers[depth], extra.runtime);
        for (const k of extra.required ?? []) delete defaults[k];
    }
    if (sources[id]) {
        const base = profiles.depths[depth];
        required.push(...base.required);
        for (const k of extra.defaults ?? base.defaults) {
            if (sources[id][k] && !required.includes(k)) defaults[k] = sources[id][k];
        }
    }
    return {defaults,required};
}

export const ownerCatalog=()=>({base_url:'https://owner.invalid',schema_version:2,fingerprint,
    data:{offerings:structuredClone(placements).map(o=>({...o,
        configuration_profiles:Object.fromEntries(configurationDepths.map(d=>[d,ownerProfile(o.id,d)]))})),minimum_groups:placements.map(({id})=>({label:id,options:[id]}))}});
export const ownerPlan=()=>({
    version:2, catalog:{base_url:'https://owner.invalid',fingerprint},
    nodes:placements.map(({id,install,target})=>({id,install,target,configuration_depth:'auto',...(sources[id]?{source:structuredClone(sources[id])}:{})})),
    edges:placements.flatMap(({id,requires})=>requires.map(to=>({from:id,to}))),
});
const path = /^(?:[A-Za-z0-9_][A-Za-z0-9_.-]*\/)*[A-Za-z0-9_][A-Za-z0-9_.-]*$/;
const domain = /^(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}$/;
// Tree links are draft inputs only. Pin Git resolves their branch before a build.
const treeLink = /^https:\/\/github\.com\/[a-zA-Z0-9_-]+\/[a-zA-Z0-9_-][a-zA-Z0-9_.-]*\/tree\/([A-Za-z0-9_][A-Za-z0-9_.-]*)\/(.+)$/;
// Messages of this type may cross into the native menu. Only use catalog
// identifiers, known field names and constant hints. Never echo plan values.
export class OwnerIssue extends Error {}

export function validateOwner(plan, ready=false) {
    if (Object.hasOwn(plan, 'owner_email')) {
        const email = plan.owner_email;
        if (typeof email !== 'string' || email.length > 254 || !/^[A-Za-z0-9_+-]+(?:\.[A-Za-z0-9_+-]+)*@[a-zA-Z0-9.-]+$/.test(email)
            || email.split('@')[0].length > 64 || !domain.test(email.split('@')[1].toLowerCase()))
            throw new OwnerIssue('Enter a valid first administrator email address.');
    }
    const domains = new Map();
    const enabled = new Set();
    const envFiles = new Map();
    const pending = [];
    for (const {id, source:s, configuration_depth:depth, app_key_ref:ref, app_key_policy:policy, runtime, ...node} of plan.nodes) {
        const expected = placements.find(o => o.id === id);
        if (!expected) throw new OwnerIssue('Unknown service. Import the current Ubuntu example.');
        const invalid = hint => { throw new OwnerIssue(id + ' / ' + hint); };
        const profile = ownerProfile(id, depth);
        if (node.install !== expected.install || node.target !== host ||
                Object.keys(node).some(k => !['target','install'].includes(k))) {
            invalid('Placement must match the Ubuntu catalog.');
        }
        if (runtime !== undefined) {
            if (node.install !== 'container' || !runtime || typeof runtime !== 'object' || Array.isArray(runtime) ||
                    Object.keys(runtime).some(k => !['cpu_shares','restart'].includes(k))) {
                invalid('Unexpected runtime settings.');
            }
            if (Object.hasOwn(runtime,'cpu_shares') && (!Number.isInteger(runtime.cpu_shares) ||
                    runtime.cpu_shares < 128 || runtime.cpu_shares > 8192)) invalid('CPU shares must be 128 to 8192.');
            if (Object.hasOwn(runtime,'restart') && !['always','unless-stopped'].includes(runtime.restart))
                invalid('Choose a supported restart policy.');
        }
        for (const key of ['cpu_shares','restart']) {
            if (profile.required.includes(key) && !Object.hasOwn(runtime ?? {},key) && s?.enabled !== false)
                pending.push(id+'.'+key);
        }
        if (!sources[id]) {
            if (ref !== undefined || policy !== undefined) invalid('APP_KEY requires a Laravel service.');
            if (s !== undefined) invalid('This service cannot have a Git source.');
            enabled.add(id);
            continue;
        }
        if (!s || typeof s !== 'object' || Object.keys(s).length !== 8 || typeof s.enabled !== 'boolean') {
            invalid('Restore the eight source fields from the Ubuntu example.');
        }
        for (const key of ['repository','context','dockerfile','domain','ref','env_file','port']) {
            if (typeof s[key] !== 'string' || s[key].length > 256 || /[^ -~]/.test(s[key])) {
                invalid(key + ' must be printable ASCII text up to 256 characters.');
            }
        }
        // Resolve blank preset fields before both validation and deployment.
        // Never infer a Git revision, change a custom recipe or overwrite an edit.
        for (const [k,v] of Object.entries(profile.defaults)) {
            if (s[k] === '' && (k !== 'port' || s.dockerfile === sources[id].dockerfile)) s[k] = v;
        }
        const laravel = ['@celestia/laravel','@celestia/auth'].includes(s.dockerfile);
        if (ref !== undefined || policy !== undefined) {
            if (!laravel || ref !== 'keyforge://'+id+'/APP_KEY' ||
                    (policy !== undefined && !['existing','create'].includes(policy))) {
                invalid('Select the service APP_KEY in KeyForge.');
            }
        }
        if (s.enabled && laravel && profile.required.includes('app_key_ref') && !ref) pending.push(id+'.app_key_ref');
        const tree = s.repository.match(treeLink);
        if (tree) {
            if (!path.test(tree[2]) || tree[1].includes('..') || tree[1].endsWith('.') || tree[1].endsWith('.lock')) {
                invalid('Repository needs a valid /tree/branch/folder path.');
            }
            if (s.ref || ready) invalid('Repository tree link requires an empty Commit. Save, then F3 Pin Git.');
        } else if (s.repository && !/^(?:https:\/\/github\.com\/|git@github\.com:)[a-zA-Z0-9_-]+\/[a-zA-Z0-9_-][a-zA-Z0-9_.-]*\.git$/.test(s.repository)) {
            invalid('Repository needs a GitHub clone URL ending in .git or a /tree/branch/folder link. Check Edit services and save.');
        }
        if (s.ref && !/^[0-9a-f]{40}$/.test(s.ref)) {
            invalid('Commit needs 40 lowercase hex digits. Clear the field, save and use F3 Pin Git for HEAD.');
        }
        if (s.domain && (!domain.test(s.domain) || s.domain.length > 253)) {
            invalid('Domain needs a lowercase hostname without scheme, port or path. Check Edit services and save.');
        }
        if (s.port && (!/^[1-9][0-9]{0,4}$/.test(s.port) || Number(s.port) > 65535)) {
            invalid('Container port must be between 1 and 65535.');
        }
        if (s.context && s.context !== '.' && !path.test(s.context)) invalid('Build context needs . or a relative directory.');
        if (s.dockerfile && !(s.dockerfile === sources[id].dockerfile || path.test(s.dockerfile) ||
                (id === 'studio-web' && s.dockerfile === '@celestia/astro'))) {
            invalid('Dockerfile needs the matching preset or a relative file path.');
        }
        const recipePort = s.dockerfile === '@celestia/astro' ? '4321' : sources[id].port;
        if (s.dockerfile.startsWith('@celestia/') && s.port && s.port !== recipePort) {
            invalid('Container port for this preset must be ' + recipePort + '.');
        }
        if (s.env_file) {
            if (!path.test(s.env_file) || !s.env_file.startsWith('env/') || !s.env_file.endsWith('.env')) {
                invalid('Environment file must be a relative path under env/ ending in .env.');
            }
            const file = s.env_file.toLowerCase();
            const other = placements.find(p => p.id !== id && file === 'env/' + p.id + '.env')?.id ?? envFiles.get(file);
            if (other) invalid('Environment file conflicts with ' + other + '. Use a separate file.');
            envFiles.set(file,id);
        }
        if (!s.enabled) continue;
        enabled.add(id);
        if (s.domain && domains.has(s.domain)) invalid('Domain already used by ' + domains.get(s.domain) + '. Choose a distinct hostname.');
        if (s.domain) domains.set(s.domain,id);
        for (const [key,value] of Object.entries(s)) if (value === '') pending.push(id + '.' + key);
    }
    for (const id of enabled) {
        const missing = graph[id].find(dep => !enabled.has(dep));
        if (missing) throw new OwnerIssue(id + ' requires disabled dependency ' + missing + '. Enable it in Edit services.');
    }
    if (ready && pending.length) throw new OwnerIssue('Complete the plan first: ' + pending.join(', '));
    return pending;
}
