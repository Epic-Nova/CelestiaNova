#!/usr/bin/env python3
"""Mac operator. Only committed Git trees cross into Docker's build contexts."""
import contextlib
import base64
import hashlib
import ipaddress
import secrets
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
import tempfile
import uuid

import owner_build
import owner_sources
import owner_receiver
import owner_databases
import owner_providers
import dashboard_notice

HERE = Path(__file__).resolve().parent
sys.path.insert(0,str(HERE/'mac-bootstrap'))
import bootstrap

AUTH_FILES = ("infra_auth_jwk", "infra_keyforge_authority", "infra_auth_profile", "infra_workload_verifier",
              "infra_portal_client_id", "infra_portal_client_secret")
NATIVE = ("celestia","keyforge","gateway","fleet-registry","package-service")
CORE = ("keyforge", "redis", "rabbitmq", "celestia", "provider-host", "package-service", "fleet-registry",
        "coredns", "stalwart", "gateway")
DIGEST = re.compile(r"[a-z0-9][a-z0-9._/-]{1,200}@sha256:[0-9a-f]{64}")
TEMPLATES = {
    'auth-api': """APP_KEY=
REDIS_CLIENT=predis
REDIS_HOST=redis
REDIS_PORT=6379
REDIS_PASSWORD=
CACHE_STORE=redis
SESSION_DRIVER=redis
QUEUE_CONNECTION=redis
INFRA_AUTH_READINESS_ENABLED=true
INFRA_BOOT_ENABLE_DEMO_ACCESS=false
INFRA_BOOT_AUTH_SHARD_ID=infra.auth-api
INFRA_BOOT_AUTH_IDENTITY_UUID=
INFRA_AUTH_JWK_FILE=/run/auth/auth-jwk.json
INFRA_KEYFORGE_AUTHORITY_TOKEN_FILE=/run/auth/authority.token
INFRA_BOOT_AUTH_PROFILE_KEY_FILE=/run/auth/profile.pem
INFRA_WORKLOAD_VERIFIER_TOKEN_FILE=/run/auth/workload-verifier.token
INFRA_PORTAL_NOVA_ID_CLIENT_ID_FILE=/run/auth/portal-client-id
INFRA_PORTAL_NOVA_ID_CLIENT_SECRET_FILE=/run/auth/portal-client-secret
INFRA_KEYFORGE_AUTHORITY_URL=http://keyforge:8070
INFRA_KEYFORGE_AUTHORITY_ALLOW_INTERNAL_HTTP=true
NATIVE_DEVICE_VERIFICATION_URI=https://dashboard.network.epicnova.net/network/device/
""",
    'network-portal':"""EPIC_NOVA_CONTROL_ORIGIN=https://auth.api.epicnova.net
EPIC_NOVA_NOVA_ID_AUTH_ORIGIN=https://auth.api.epicnova.net
EPIC_NOVA_NOVA_ID_REDIRECT_URI=https://dashboard.network.epicnova.net/network/login/
EPIC_NOVA_NOVA_ID_CLIENT_SECRET_FILE=/run/secrets/client-secret
EPIC_NOVA_NOVA_ID_SESSION_KEY_FILE=/run/secrets/session-key
""",
    'novaverse':'APP_KEY=\n', 'everything-gorgeous-api':'APP_KEY=\n',
    'portfolio-api':'APP_KEY=\n',
    'document-center':'DATA_DIR=/app/data\nTRUST_PROXY=1\nCOOKIE_SECURE=true\n',
    'gateway':'''GATEWAY_DEFAULT_HOST=auth.api.epicnova.net
GATEWAY_AUTHORITY_URL=http://auth-api:8080
GATEWAY_ALLOW_INTERNAL_HTTP=true
GATEWAY_AUTH_PUBLISHED_ROUTING_ENABLED=1
GATEWAY_SHARD=infra.auth-api
GATEWAY_STATE_DIRECTORY=/state
GATEWAY_BIND_ADDRESS=0.0.0.0
GATEWAY_PORT=443
INFRA_AUTHORITY_TOKEN_FILE=/run/secrets/authority
GATEWAY_MESH_CONTROL_URL=https://celestia:19444/gateway/v1/mesh/control
GATEWAY_MESH_CA_FILE=/run/secrets/ca.pem
GATEWAY_MESH_CERT_FILE=/run/secrets/client.pem
GATEWAY_MESH_KEY_FILE=/run/secrets/client-key.pem
''',
}


def create(path, content):
    if not path.exists():
        with path.open('x') as out:
            out.write(content)


def env_template(service, recipe=None):
    if service=='portfolio-api' and recipe not in (None,'@celestia/laravel'):
        return ''
    return TEMPLATES.get(service,'')


def init(root, *, create_plan=True, draft=None):
    # draft has passed the owner catalog validator. Never take role names from
    # the file or interpolate arbitrary fields into a Docker environment.
    apps = {n['id']: n['source'] for n in (draft or {}).get('nodes', []) if 'source' in n}
    def domain(service, fallback):
        value = apps.get(service, {}).get('domain') or fallback
        if not re.fullmatch(r'[a-z0-9.-]+', value):
            raise ValueError('Unsafe service domain')
        return value

    auth = domain('auth-api', 'auth.api.epicnova.net')
    portal = domain('network-portal', 'dashboard.network.epicnova.net')
    root.mkdir(mode=0o700,parents=True,exist_ok=True)
    if root.is_symlink() or root.stat().st_mode & 0o077:
        raise ValueError("Choose a private workspace with permissions 0700")
    for folder in ("env","secrets","secrets/keyforge","secrets/edge","secrets/database"):
        (root/folder).mkdir(mode=0o700,exist_ok=True)
        if (root/folder).is_symlink() or (root/folder).stat().st_mode & 0o077:
            raise ValueError("Expected private workspace directories")
    plan = root/'owner.infraboot'
    if create_plan and not plan.exists():
        subprocess.run(["node",HERE/'control.mjs',root,"create",plan,"owner"],check=True)
    create(root/'owner.json',json.dumps(dict(identity="",host_key="host.pub",images={k:"" for k in CORE}), indent=2)+"\n")
    for k in list(CORE)+[r['id'] for r in json.loads((HERE/'../examples/ubuntu22-owner.infraboot').read_text())['nodes'] if 'source' in r]:
        directory=root/'secrets'/k
        directory.mkdir(mode=0o700,exist_ok=True)
        if directory.is_symlink() or directory.stat().st_mode&0o077:
            raise ValueError('Unsafe service secret directory')
        name = apps.get(k, {}).get('env_file') or 'env/'+k+'.env'
        if not re.fullmatch(r'env/(?:[A-Za-z0-9_-][A-Za-z0-9_.-]*/)*[A-Za-z0-9_-][A-Za-z0-9_.-]*\.env',name):
            raise ValueError("Invalid environment file for "+k)
        folder = root
        for component in Path(name).parts[:-1]:
            folder /= component
            folder.mkdir(mode=0o700, exist_ok=True)
            info = folder.lstat()
            if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
                raise ValueError("Expected private environment directory for "+k)
        template = env_template(k, apps.get(k,{}).get('dockerfile')).replace("IDENTITY_UUID=\n","IDENTITY_UUID="+str(uuid.uuid4())+"\n")
        template = re.sub(r'auth\.api\.epicnova\.net|dashboard\.network\.epicnova\.net',
                          lambda m: auth if m[0].startswith('auth.') else portal, template)
        create(root/name, "# "+k+" · Docker env-file · read only at runtime\n"+template)
    create(root/'secrets/network-portal/session-key',secrets.token_urlsafe(32)+"\n")
    auth_secrets=root/'secrets/auth-api'
    for name in ('infra_keyforge_authority','infra_workload_verifier'):
        create(auth_secrets/name, secrets.token_urlsafe(32)+'\n')
    if not any((auth_secrets/('infra_portal_client_'+key)).exists() for key in ('id','secret')):
        create(auth_secrets/'infra_portal_client_id',str(uuid.uuid4())+'\n')
        create(auth_secrets/'infra_portal_client_secret',secrets.token_urlsafe(32)+'\n')
    owner_providers.init(root)
    create(root/'.gitignore',"*\n")


def private(root, name, maximum=131072):
    path=root/name
    if not path.is_relative_to(root) or path.resolve()!=path:
        raise ValueError("Invalid local credential path")
    with os.fdopen(os.open(path,os.O_NOFOLLOW|os.O_RDONLY|os.O_NONBLOCK),'rb') as f:
        info=os.fstat(f.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_uid!=os.getuid() or info.st_mode&0o077 or info.st_size>maximum:
            raise ValueError("Expected private file, mode 0600: "+name)
        return f.read(maximum+1)


def environment(raw, service, recipe=None, *, vault_key=False):
    # Docker reads literal values. Do not evaluate shell substitutions or inherit host keys.
    text=raw.decode('utf-8')
    result={}
    for line in text.splitlines():
        if not line.strip() or line.startswith("#"):
            continue
        key, sep, value=line.partition("=")
        blank_key = vault_key and key == "APP_KEY" and value == ""
        if not sep or not re.fullmatch("[A-Z_][A-Z_0-9]*",key) or key in result or (not value and not blank_key) or not value.isprintable():
            raise ValueError("Incomplete or invalid environment for "+service)
        if vault_key and key == "APP_KEY" and value and not re.fullmatch(r"base64:[A-Za-z0-9+/]{43}=",value):
            raise ValueError("Incomplete or invalid environment for "+service)
        result[key]=value
    if vault_key and "APP_KEY" not in result:
        result["APP_KEY"] = ""
        text += "\nAPP_KEY=\n"
    for line in env_template(service,recipe).splitlines():
        if line.partition('=')[0] not in result:
            raise ValueError("Required environment missing for "+service)
    if result.get("APP_DEBUG","false").lower() not in ("false","0"):
        raise ValueError("Disable debugging on the server")
    return text


def validate_zones(zones):
    domain = re.compile(r'(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}')
    try:
        if not isinstance(zones,dict) or not 1 <= len(zones) <= 32:
            raise ValueError
        for zone, policy in zones.items():
            if (not domain.fullmatch(zone) or len(zone)>144 or not isinstance(policy,dict)
                    or policy.get('network') not in ('internal','first','second','third')
                    or set(policy)-{'network','addresses','nameservers','subdomains','cloudflare_nameservers'}
                    or type(policy.get('subdomains',False)) is not bool):
                raise ValueError
            for key in ('nameservers','addresses'):
                values=policy[key]
                if (not isinstance(values,list) or not 1<=len(values)<=16 or
                        not all(isinstance(v,str) for v in values) or len(set(values))!=len(values)):
                    raise ValueError
            if 'cloudflare_nameservers' in policy:
                pair=policy['cloudflare_nameservers']
                if (policy['network']=='internal' or not isinstance(pair,list) or len(pair)!=2
                        or len(set(pair))!=2 or not all(isinstance(n,str) and domain.fullmatch(n)
                        and n.endswith('.ns.cloudflare.com') and n.count('.')==3 for n in pair)):
                    raise ValueError
            for name in policy['nameservers']:
                if len(name)>253 or not domain.fullmatch(name):
                    raise ValueError
            for value in policy['addresses']:
                ip=ipaddress.ip_address(value)
                if '%' in value or ip.is_unspecified or ip.is_multicast:
                    raise ValueError
    except (ValueError,TypeError,KeyError):
        raise ValueError('Invalid dashboard_zones in owner.json') from None


def collect(root,plan):
    if root.stat().st_mode&0o077 or root.stat().st_uid!=os.getuid():
        raise ValueError("Expected a private owner workspace (0700)")
    settings=json.loads(private(root,'owner.json'))
    images=settings['images']
    if 'server_build' in settings:
        owner_build.check(settings['server_build'])
        if any(images.values()):
            raise ValueError('Choose server builds or registry images')
        images=dict.fromkeys(CORE,'')
    elif set(images)!=set(CORE) or any(not DIGEST.fullmatch(it) for it in images.values()):
        raise ValueError("Provide the ten trusted registry image digests in owner.json")
    identity=Path(settings['identity']).expanduser()
    if not identity.is_absolute():
        raise ValueError("Select the absolute path of your SSH security key handle")
    pin=Path(settings['host_key']).expanduser()
    if not pin.is_absolute():
        pin=root/pin
    sources={r["id"]:r["source"] for r in plan["nodes"] if r.get("source",{}).get("enabled")}
    app_keys={row['id']:dict(ref=row['app_key_ref'],policy=row.get('app_key_policy','existing'))
              for row in plan['nodes'] if row['id'] in sources and 'app_key_ref' in row}
    env={}
    files={}
    for k in [*images,*sources]:
        filename=sources[k]["env_file"] if k in sources else 'env/'+k+'.env'
        env[k]=environment(private(root,filename),k,sources.get(k,{}).get('dockerfile'),vault_key=k in app_keys)
    for k in [*env,'edge','database']:
        folder=root/'secrets'/k
        if folder.is_symlink() or folder.resolve()!=folder or folder.stat().st_mode & 0o077:
            raise ValueError('Unsafe secret directory')
        for path in folder.iterdir():
            # Finder creates these files during normal navigation. Never open
            # or transmit their contents. Symlinks and other dotfiles still fail.
            if path.name == '.DS_Store' and stat.S_ISREG(path.lstat().st_mode):
                continue
            if not re.fullmatch('[a-zA-Z0-9_-][a-zA-Z0-9_.-]{0,80}',path.name):
                raise ValueError("Only named secret files are supported in "+k)
            data=private(root,str(path.relative_to(root)))
            if not data:
                raise ValueError("Empty file in "+k)
            files[k+'/'+path.name]=base64.b64encode(data).decode()
    shared=all(images[name]==images['celestia'] for name in NATIVE)
    if app_keys and not shared:
        raise ValueError('KeyForge APP_KEY references require the native owner runtime')
    required=set(AUTH_FILES)
    mesh={'gateway/ca.pem','gateway/client.pem','gateway/client-key.pem'}
    if shared:
        required-={'infra_auth_jwk','infra_auth_profile'}
        if not mesh.intersection(files):
            mesh.clear()
        if any(line.startswith('KEYFORGE_') for line in env['keyforge'].splitlines()):
            raise ValueError('Remove conflicting KeyForge settings from env/keyforge.env')
        env['auth-api']='\n'.join(line for line in env['auth-api'].splitlines()
            if not line.startswith(('INFRA_KEYFORGE_AUTHORITY_URL=', 'INFRA_KEYFORGE_AUTHORITY_ALLOW_INTERNAL_HTTP=')))
        env['auth-api']+='\nINFRA_KEYFORGE_AUTHORITY_URL=https://keyforge.internal:8070\nINFRA_KEYFORGE_AUTHORITY_ALLOW_INTERNAL_HTTP=false\n'
        signer={'package-service/release.gpg','package-service/fingerprint'}
        if signer.intersection(files) and not signer<=files.keys():
            raise ValueError('Provide the public keyring and signer fingerprint together')
    needed=['auth-api/'+name for name in required]+list(mesh)+['network-portal/session-key']
    internal={}
    def edge_pair(label,domain):
        pair={'edge/'+label+suffix for suffix in ('.crt','.key')}
        if shared and not pair.intersection(files):
            if not owner_receiver.edge_hostname(domain):
                raise ValueError('Invalid TLS hostname')
            internal[label]=domain
        else:
            needed.extend(pair)
    for name,src in sources.items():
        edge_pair('gateway' if name=='auth-api' else name,src['domain'])
    missing=set(needed)-files.keys()
    if missing:
        raise ValueError("Missing credentials under secrets/: "+", ".join(sorted(missing)))
    client=base64.b64decode(files['auth-api/infra_portal_client_id']).decode().strip()
    if not re.fullmatch(r"[a-fA-F0-9]{8}(?:-[a-fA-F0-9]{4}){3}-[a-fA-F0-9]{12}",client):
        raise ValueError("Invalid Nova ID client identifier")
    if not re.fullmatch(rb'[A-Za-z0-9_-]{43}',base64.b64decode(files['network-portal/session-key']).strip()):
        raise ValueError('Invalid portal session key')
    files['gateway/authority']=files['auth-api/infra_workload_verifier']
    if not re.fullmatch(rb'[A-Za-z0-9_-]{43}',base64.b64decode(files['gateway/authority']).strip()):
        raise ValueError('Invalid gateway token')
    if not re.fullmatch(rb'[A-Za-z0-9_-]{43}(?:\r?\n)?',base64.b64decode(files['auth-api/infra_portal_client_secret'])):
        raise ValueError('Invalid Nova ID portal client secret')
    files['network-portal/client-secret']=files['auth-api/infra_portal_client_secret']
    env['network-portal']+='\nEPIC_NOVA_NOVA_ID_CLIENT_ID='+client+'\n'
    env['auth-api']=owner_receiver.settings_clients(env['auth-api'],client)
    expected=sources['auth-api']['domain']
    dashboard=sources['network-portal']['domain']
    bindings={'auth-api':{'NATIVE_DEVICE_VERIFICATION_URI':'https://'+dashboard+'/network/device/'},
              'network-portal':{'EPIC_NOVA_CONTROL_ORIGIN':'https://'+expected,
                                'EPIC_NOVA_NOVA_ID_AUTH_ORIGIN':'https://'+expected,
                                'EPIC_NOVA_NOVA_ID_REDIRECT_URI':'https://'+dashboard+'/network/login/'},
              'gateway':{'GATEWAY_DEFAULT_HOST':expected,'GATEWAY_PORT':'443','GATEWAY_BIND_ADDRESS':'0.0.0.0'}}
    for service,values in bindings.items():
        if any((key+'='+value) not in env[service].splitlines() for key,value in values.items()):
            raise ValueError('Match hostnames and ports to the plan in '+service+'.env')
    owner_providers.configure(root,private,env,files,expected,client,auto_tls='server_build' in settings)
    result=dict(images=images,sources=sources,env=env,files=files)
    dashboard_notice.collect(result,settings)
    if app_keys:
        result['app_keys']=app_keys
    profiles=json.loads((HERE/'owner-profiles.json').read_bytes())
    depths={}
    runtime={}
    for node in plan['nodes']:
        name=node['id']
        depth=depths[name]=node.get('configuration_depth','auto')
        if name in env and node['install']=='container':
            extra=profiles['services'].get(name,{}).get(depth,{})
            runtime[name]={**profiles['containers'][depth], **extra.get('runtime',{}), **node.get('runtime',{})}
    result.update(configuration_depths=depths,runtime=runtime)
    if 'server_build' in settings:
        result['server_build']=settings['server_build']
    if shared:
        authority=base64.b64decode(files['auth-api/infra_keyforge_authority']).strip()
        if not re.fullmatch(rb'[a-zA-Z0-9_-]{43}',authority) or authority==base64.b64decode(files['gateway/authority']).strip():
            raise ValueError('Expected a separate KeyForge authority credential')
        result['native_roles']=True
    # A blank address on the current paired release defers enrollment until after install.
    defaults=json.loads((HERE/'../examples/ubuntu22-owner.infraboot').read_bytes())
    paired=all(all(sources.get(n['id'],{}).get(k)==n['source'][k] for k in ('repository','ref','context','dockerfile'))
               for n in defaults['nodes'] if n['id'] in ('auth-api','network-portal'))
    if plan.get('owner_email') or paired:
        if 'INFRA_BOOT_AUTH_SHARD_ID=infra.auth-api' not in env['auth-api'].splitlines():
            raise ValueError('Match hostnames and ports to the plan in auth-api.env')
        if 'dashboard_zones' in settings:
            zones=settings['dashboard_zones']
            validate_zones(zones)
            result['dashboard_zones']=zones
        if 'dashboard_hosts' in settings:
            hosts=settings['dashboard_hosts']
            zones=result.get('dashboard_zones',{})
            if not isinstance(hosts,list) or len(hosts)>64 or not all(isinstance(h,str) for h in hosts) or len(set(hosts))!=len(hosts):
                raise ValueError('Invalid dashboard_hosts in owner.json')
            for host in hosts:
                zone=max((z for z in zones if host==z or host.endswith('.'+z)),key=len,default=None)
                if (not zone or zones[zone]['network']=='internal' or
                        (zone!=host and zones[zone].get('subdomains') is not True)
                        or host in {src['domain'] for src in sources.values()}
                        or not owner_receiver.edge_hostname(host)):
                    raise ValueError('Check dashboard_hosts, zone permissions and site certificates')
                edge_pair('site-'+host,host)
                if set(needed)-files.keys():
                    raise ValueError('Check dashboard_hosts, zone permissions and site certificates')
            result['dashboard_hosts']=hosts
            try:
                list(owner_receiver.tls_hosts(result))
            except RuntimeError:
                raise ValueError('Invalid dashboard_hosts in owner.json') from None
        result['owner_email_hash']=(hashlib.sha256(plan['owner_email'].lower().encode()).hexdigest()
                                    if plan.get('owner_email') else None)
    if internal:
        result['internal_tls']=internal
    return identity,pin,result


def validate(root, plan, ready):
    # The same allowlist must also guard a direct python3 invocation.
    validator="""import {ownerCatalog,validateOwner} from './owner-catalog.mjs';
import {validatePlan} from './control.mjs';
import fs from 'node:fs';
const p=JSON.parse(fs.readFileSync(0,'utf-8'));
if(p.version!==2)throw new Error('Expected owner plan v2');
validatePlan(p,undefined,ownerCatalog());
const missing=validateOwner(p,process.argv[1]==='deploy');
process.stdout.write(JSON.stringify({nodes:p.nodes,missing}));"""
    validated=subprocess.run(["node","--input-type=module","-e",validator,"deploy" if ready else "draft"],
                             cwd=HERE,input=json.dumps(plan).encode(),stdout=subprocess.PIPE,check=True,timeout=30)
    # The catalog fills only empty preset fields. Use exactly this resolved
    # snapshot for provisioning, without rewriting the reviewed draft on disk.
    result=json.loads(validated.stdout)
    plan['nodes']=result['nodes']
    return result['missing']


@contextlib.contextmanager
def source_panel(wizard, plan, spec, deploying):
    if not wizard:
        yield None
        return
    from owner_language import tr
    total = sum(1 for n in plan['nodes'] if n.get('source',{}).get('enabled')) + bool(spec)
    with wizard.busy(tr('Review build inputs', 'Build-Dateien prüfen'), terminal=True,
                     title=tr('Git snapshots', 'Git-Quellen'), subtitle=f'Git   /   0 · {total}', percent=0) as update:
        def progress(name, index):
            if deploying:
                print('NOVA_STAGE source-'+name,flush=True)
            update(tr('Check sources','Quellen prüfen')+'   /   '+name,
                   f'Git   /   {index+1} · {total}', index*100//total)
        yield progress


def execute(root, action, plan, *, wizard=None):
    validate(root,plan,action!='fetch')
    if action!='fetch':
        identity,pin,request=collect(root,plan)
        bootstrap.check_identity(identity)
        bootstrap.pin(pin)
        db=owner_databases.install_payload().encode()
        request['db']=base64.b64encode(db).decode()
        if action=='check':
            print('Local settings and service references checked. Server not contacted.')
            return
    with tempfile.TemporaryDirectory() as tmp:
        archives={}
        snapshots=owner_sources.Snapshots(Path(tmp))
        api_domain=next((node['source']['domain'] for node in plan['nodes']
                         if node['id']=='portfolio-api' and node['source']['enabled']), '')
        spec=json.loads(private(root,'owner.json')).get('server_build') if action=='fetch' else request.get('server_build')
        with source_panel(wizard, plan, spec, action=='deploy') as progress:
            for node in plan['nodes']:
                src=node.get('source')
                if not src or not src['enabled'] or not src['repository'] or not src['ref']:
                    continue
                name=node['id']
                path=Path(tmp)/name
                if progress:
                    progress(name, len(archives))
                recipe=snapshots.fetch(src,path,api_domain=api_domain if name=='portfolio-web' else '')
                with path.open('rb') as stream:
                    checksum=hashlib.sha256()
                    for block in iter(lambda:stream.read(1024*1024),b''):
                        checksum.update(block)
                archives[name]=dict(recipe=recipe,length=path.stat().st_size,digest=checksum.hexdigest())
                if not progress: print('Git snapshot ready:',name,src['ref'][:12],src['context'],flush=True)
            builds={}
            if spec:
                if progress:
                    progress('celestia', len(archives))
                else:
                    print('Preparing reviewed infrastructure sources',flush=True)
                builds=owner_build.contexts(spec,Path(tmp),snapshots)
        if action=='fetch':
            if not progress: print('Validated configured Git snapshots. No server changes.')
            return
        if set(archives)!=set(request['sources']):
            raise ValueError('A source is missing')
        if builds:
            request['builds']=builds
        request['archives']=archives
        import owner_novaverse
        code=owner_novaverse.initial(Path(owner_receiver.__file__).read_bytes(),request)
        if 'public_dashboard' in request:
            code=dashboard_notice.bundle().encode()+code
        payload=json.dumps(request,separators=(',',':')).encode()+b'\n'
        if len(payload)>8*1024*1024:
            raise ValueError('Combined settings exceed 8 MiB')
        remote="sudo -n /usr/bin/python3 -I -c 'import sys;exec(sys.stdin.buffer.read("+str(len(code))+"))'"
        # A single private SSH connection carries code, settings and archives in order.
        # No password, secret value or Git credential is placed on either command line.
        if wizard:
            print('NOVA_STAGE ssh-connect',flush=True)
        with bootstrap.owner_connection(identity,pin) as ssh, subprocess.Popen([*ssh,remote],stdin=subprocess.PIPE,env=bootstrap.fido_env()) as process:
            with process.stdin as target:
                target.write(code)
                target.write(payload)
                for name in [*archives,*('build-'+k for k in builds)]:
                    with (Path(tmp)/name).open('rb') as stream:
                        for block in iter(lambda:stream.read(1024*1024),b''):
                            target.write(block)
            if process.wait():
                raise ValueError("Server deployment failed. Review the last stage before retrying.")


def main():
    os.umask(0o077)
    if len(sys.argv)<3 or sys.argv[1] not in ('init','fetch','check','deploy'):
        raise ValueError("Use init|fetch|check WORKSPACE [PLAN]. Apply via InfrastructureBoot.")
    action=sys.argv[1]
    root=Path(sys.argv[2]).expanduser().resolve()
    if action=='init':
        init(root)
        return
    if action=='deploy':
        raw=sys.stdin.buffer.read(262145)
    else:
        raw=(Path(sys.argv[3]) if len(sys.argv)>3 else root/'owner.infraboot').read_bytes()
    if len(raw)>262144:
        raise ValueError("Plan too large")
    wizard = None
    if action=='deploy' and os.environ.get('CELESTIA_OWNER_CANVAS')=='1':
        import owner_canvas
        wizard = owner_canvas.Wizard(bootstrap.canvas_tool(), bootstrap.Invalid)
    execute(root,action,json.loads(raw),wizard=wizard)


if __name__=='__main__':
    try:
        main()
    except (ValueError,bootstrap.Invalid) as exc:
        sys.exit(str(exc) if type(exc) in (ValueError,bootstrap.Invalid) else "Invalid configuration")
    except (OSError,KeyError,TypeError,subprocess.SubprocessError) as exc:
        sys.exit("Operator failed during file, Git or SSH validation: "+type(exc).__name__)
