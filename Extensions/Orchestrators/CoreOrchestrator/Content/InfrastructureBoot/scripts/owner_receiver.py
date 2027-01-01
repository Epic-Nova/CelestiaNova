"""One-host, first install receiver. Runs only after the hardware key handoff."""
import base64
import contextlib
import fcntl
import hashlib
import http.client
import ipaddress
import json
import secrets
import os
from pathlib import Path
import re
import socket
import ssl
import stat
import subprocess
import sys
import tempfile
import time
import uuid

ROOT=Path('/etc/celestia-owner')
ADMIN='10.77.240.1'
STATE=Path('/var/lib/celestia-bootstrap/state.json')
DATA={'auth-api':10, 'novaverse':11, 'everything-gorgeous-api':12,'portfolio-api':13,
      'stalwart':14, 'coredns':15, 'celestia':16, 'gateway':17}
BRIDGES={'app':241,'data':240,'portal':242,'docs':243,'web':244,'studio':245,'sites':246}
EXTERNAL={'document-center':'docs','portfolio-web':'web','studio-web':'studio','network-portal':'portal'}
ORDER=('keyforge','redis','rabbitmq','celestia','provider-host','auth-api','package-service',
       'fleet-registry','coredns','stalwart','gateway','network-portal','novaverse','document-center',
       'everything-gorgeous-api','portfolio-api','portfolio-web','studio-web')
# Preserve existing bridge addresses. Seed OAuth clients before the host's first heartbeat.
START_ORDER=ORDER[:3]+('auth-api','provider-host','celestia')+ORDER[6:]
VOLUMES={'redis':'/data','rabbitmq':'/var/lib/rabbitmq','document-center':'/app/data',
         'stalwart':'/opt/stalwart','celestia':'/state','gateway':'/state','keyforge':'/state',
         'fleet-registry':'/state','package-service':'/state','coredns':'/state'}
MAIL=(25,110,143,465,587,993,995,4190)


def require(ok, why):
    if not ok:
        raise RuntimeError(why)


TOTP_FLAG = 'AUTH_ACCOUNT_SETTINGS_TOTP_ENROLLMENT_ENABLED'


def totp_setting(text, *, enable=False):
    """Default on for the owner stack. Respect an explicit operator opt-out on upgrades."""
    key = TOTP_FLAG + '='
    lines = text.splitlines(keepends=True)
    found = [i for i, line in enumerate(lines) if line.startswith(key)]
    require(len(found) <= 1, 'Duplicate Authenticator enrollment setting.')
    if not found:
        return text + ('' if not text or text.endswith('\n') else '\n') + key + 'true\n'
    index = found[0]
    require(lines[index][len(key):].strip().lower() in ('true', 'false', '0', '1'),
            'Check the Authenticator enrollment setting.')
    if enable:
        lines[index] = key + 'true\n'
    return ''.join(lines)


def settings_clients(text, portal):
    """Allow only the private portal client and deliberately configured peers."""
    key = 'AUTH_ACCOUNT_SETTINGS_CLIENT_IDS='
    lines = text.splitlines()
    current = [line[len(key):] for line in lines if line.startswith(key)]
    require(len(current) <= 1, 'Duplicate account settings client list')
    clients = [v.strip() for v in current[0].split(',') if v.strip()] if current else []
    if portal not in clients:
        clients.append(portal)
    require(all(re.fullmatch(r'[A-Fa-f0-9]{8}(?:-[A-Fa-f0-9]{4}){3}-[A-Fa-f0-9]{12}', v)
                for v in clients), 'Account settings requires Nova ID client UUIDs')
    value = key+','.join(clients)
    if current:
        lines[lines.index(key+current[0])] = value
    else:
        lines.append(value)
    return totp_setting('\n'.join(lines)+'\n')


# Only these category names and numeric metadata may cross the diagnostics channel.
SIGNALS = {
    'disk-full': (b'no space left',),
    'out-of-memory': (b'out of memory', b'oom-kill', b'killed signal terminated'),
    'registry-limit': (b'toomanyrequests', b'pull rate limit', b'429 too many requests'),
    'registry-auth': (b'pull access denied', b'failed to authorize', b'unauthorized:'),
    'image-platform': (b'no matching manifest', b'no match for platform'),
    'image-missing': (b'manifest unknown', b'manifest not found'),
    'portal-schema': (b'could not resolve "../schemas/', b"could not resolve '../schemas/",
                      b'could not resolve "../../schemas/', b"could not resolve '../../schemas/"),
    'asset-import': (b'unresolved_import', b'could not resolve import', b'could not resolve ".', b"could not resolve '."),
    'npm-lock': (b'can only install packages when your package.json', b'npm error missing:', b'npm error invalid: lock file'),
    'npm-integrity': (b'npm error code eintegrity',),
    'npm-fetch': (b'npm error code eai_again', b'npm error code enotfound', b'npm error code etimedout'),
    'dns': (b'could not resolve host', b'temporary failure resolving', b'no such host', b'temporary failure in name resolution'),
    'tls': (b'x509:', b'certificate verify failed', b'certificate signed by unknown'),
    'connection': (b'connection refused', b'connection reset', b'network is unreachable'),
    'timeout': (b'timed out', b'deadline exceeded', b'i/o timeout'),
    'bridge-overlap': (b'pool overlaps', b'address already in use'),
    'firewall': (b'failed to program', b'iptables failed'),
    'apt-lock': (b'could not get lock',),
    'package-missing': (b'unable to locate package', b'no installation candidate'),
    'ambiguous-context': (b'ambiguous dockerfile source',),
    'buildx': (b'buildx component is missing', b'buildkit is enabled but'),
    'permission': (b'permission denied', b'operation not permitted'),
    'cmake': (b'cmake error',),
    'cargo-offline': (b'no matching package named', b'but --offline was specified', b"you're using offline mode"),
    'rust-build': (b'could not compile', b'failed to get `'),
    'missing-file': (b'no such file or directory', b'failed to calculate checksum'),
}
OPS = {'apt-get','systemctl','curl','gpg','openssl','wg','python3','docker',
       'docker-build','docker-pull','docker-network','docker-image','docker-run',
       'docker-create','docker-start','docker-exec','docker-inspect','docker-wait'}
REASONS = set(SIGNALS) | {'command','validation','missing-tool','exception','busy','already-installed'}


def operation(cmd):
    name = Path(cmd[0]).name
    if name == 'docker' and len(cmd)>1 and 'docker-'+cmd[1] in OPS:
        return 'docker-'+cmd[1]
    return name if name in OPS else 'other'


def failure(cmd, code, reason):
    print('NOVA_FAIL',operation(cmd),code,reason,flush=True)


def build_step(line):
    """Only numeric counters and fixed activities may cross the SSH boundary."""
    match=re.match(rb'#(\d{1,5}) (?:\d+(?:\.\d+)? +)?(.*)',line)
    if not match:
        return
    vertex=int(match[1])
    text=match[2].strip()
    step=re.match(rb'\[(?:[\w.-]+ +)?(\d{1,6})/ *(\d{1,6})\] +(.*)',text)
    current=total=0
    if step:
        current,total=int(step[1]),int(step[2])
        text=step[3]
    for prefix,kind in (
        (b'RUN cargo fetch','fetch'),(b'RUN apt','packages'),(b'RUN mkdir /work','native'),
        (b'RUN npm ci','npm'),(b'> node scripts/build.mjs','foundation'),(b'> astro build','astro'),
        (b'RUN ','run'),(b'COPY ','copy'),(b'FROM ','base'),(b'WORKDIR ','workdir'),
        (b'Compiling ','rust'),(b'Downloaded ','fetch'),(b'Updating crates.io','fetch'),
        (b'Building CXX','cpp'),(b'Building C ','cpp'),(b'Linking ','link'),
        (b'Generating nova-rust','rust'),(b'Building CanvasCore','rust'),
        (b'-- Configuring','configure'),(b'[internal] load','context'),
        (b'transferring context','context'),(b'exporting','export'),(b'CACHED','cached'),
        (b'ERROR:','error'),(b'FAILED:','error'),(b'DONE','done')):
        if text.startswith(prefix):
            return kind,vertex,current,total


def stream_build(cmd,stdin,timeout):
    import selectors
    start=last_output=last_report=time.monotonic()
    state=('starting',0,0,0)
    reported=None
    tail=partial=b''
    with selectors.DefaultSelector() as selector, subprocess.Popen(
            cmd,stdin=stdin,stdout=subprocess.PIPE,stderr=subprocess.STDOUT) as proc:
        try:
            selector.register(proc.stdout,selectors.EVENT_READ)
            while True:
                left=start+timeout-time.monotonic()
                if left<=0:
                    raise subprocess.TimeoutExpired(cmd,timeout)
                ready=selector.select(min(1,left))
                if ready:
                    block=os.read(proc.stdout.fileno(),32768)
                    if not block:
                        break
                    last_output=time.monotonic()
                    tail=(tail+block)[-65536:]
                    lines=(partial+block).split(b'\n')
                    partial=lines.pop()[-4096:]
                    for line in lines:
                        state=build_step(line) or state
                now=time.monotonic()
                if (state!=reported and now-last_report>=1) or now-last_report>=10:
                    print('NOVA_BUILD',*state,int(now-start),int(now-last_output),flush=True)
                    reported,last_report=state,now
            code=proc.wait(timeout=max(0,start+timeout-time.monotonic()))
            if state!=reported:
                print('NOVA_BUILD',*state,int(time.monotonic()-start),0,flush=True)
            if not code:
                print('NOVA_BUILD complete 0 0 0',int(time.monotonic()-start),0,flush=True)
            return subprocess.CompletedProcess(cmd,code,b'',tail)
        except BaseException:
            proc.kill()
            raise


def run(*cmd, data=None, stdin=None, timeout=600):
    # Never relay raw command arguments, output or environment data.
    try:
        if cmd[:3]==('docker','build','--progress=plain'):
            proc=stream_build(cmd,stdin,timeout)
        else:
            proc=subprocess.run(cmd,input=data,stdin=stdin,stdout=subprocess.PIPE,stderr=subprocess.PIPE,
                                timeout=timeout,check=False)
    except subprocess.TimeoutExpired:
        failure(cmd,124,'timeout')
        raise
    except FileNotFoundError:
        failure(cmd,127,'missing-tool')
        raise
    if proc.returncode:
        tail=(proc.stderr[-65536:] + proc.stdout[-65536:]).lower()
        reason=next((k for k,patterns in SIGNALS.items() if any(x in tail for x in patterns)), 'command')
        failure(cmd,proc.returncode,reason)
        raise RuntimeError('Operation failed: '+operation(cmd))
    return proc.stdout.decode().strip()


def put(path, data):
    path.parent.mkdir(mode=0o700,parents=True,exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent,delete=False) as out:
        out.write(data if isinstance(data,bytes) else data.encode())
        out.flush()
        os.fsync(out.fileno())
    os.replace(out.name,path)


def host():
    release=Path('/etc/os-release').read_text().splitlines()
    require('ID=ubuntu' in release and 'VERSION_ID="22.04"' in release and os.geteuid()==0,'Ubuntu 22.04 required')
    check=subprocess.run(['/usr/local/sbin/celestia-bootstrap','verify'],stdin=subprocess.DEVNULL,
                         stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,timeout=60)
    require(check.returncode==0 and check.stdout==b'locked\n','Verify live SSH, WireGuard and firewall before installation')
    state=json.loads(STATE.read_text())
    require(state['phase']=='locked' and state['config']['owner']==os.environ.get('SUDO_USER'),
            'Finish verified owner enrollment first')
    ip=ipaddress.IPv4Address(state['config']['address'])
    require(ip.is_global and not ip.is_multicast,'Public address required')
    run('systemctl','is-active','--quiet','celestia-bootstrap-firewall.service')
    run('wg','show','wg-celestia','public-key')
    return str(ip)


def install():
    os.environ.update(DEBIAN_FRONTEND='noninteractive',NEEDRESTART_MODE='l')
    apt=('apt-get','-q','-y','--no-install-recommends','install')
    run('apt-get','-q','update')
    run(*apt,'ca-certificates','curl','gpg','iproute2','nftables','openssl')
    # Jammy's default PG14 is below the coordination service support floor.
    print('NOVA_STAGE postgres-repo',flush=True)
    key=run('curl','--proto','=https','--tlsv1.2','-fsS','https://www.postgresql.org/media/keys/ACCC4CF8.asc')
    listing=run('gpg','--batch','--with-colons','--show-keys',data=key.encode()).splitlines()
    require(sum(s.startswith('pub:') for s in listing)==1 and
            next(s for s in listing if s.startswith('fpr:')).split(':')[9]=='B97B0AFCAA1A47F044F244A07FCC7D46ACCC4CF8',
            'Check PostgreSQL repository signing key')
    ring=Path('/usr/share/keyrings/celestia-pgdg.asc')
    put(ring,key+'\n')
    ring.chmod(0o644)
    entry=Path('/etc/apt/sources.list.d/celestia-pgdg.list')
    put(entry,f'deb [signed-by={ring}] https://apt.postgresql.org/pub/repos/apt jammy-pgdg main\n')
    entry.chmod(0o644)
    run('apt-get','-q','update')
    # Keep the distribution's wildcard web listener down from the first package start.
    if not (ROOT/'provisioning').exists():
        require(not Path('/etc/nginx/nginx.conf').exists() and not Path('/var/lib/mysql/mysql').exists()
                and not list(Path('/etc/postgresql').glob('*/*/postgresql.conf')),
                'Requires a fresh, dedicated host')
        put(ROOT/'provisioning','owner-v1\n')
    print('NOVA_STAGE ubuntu-install',flush=True)
    run('systemctl','mask','nginx.service')
    run(*apt,'nginx-core','docker.io','mariadb-server','postgresql-15',timeout=1200)
    if subprocess.run(['apt-cache','show','docker-buildx'],stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL).returncode==0:
        print('NOVA_STAGE buildx',flush=True)
        run(*apt,'docker-buildx',timeout=600)
    print('NOVA_STAGE docker-start',flush=True)
    run('systemctl','enable','--now','docker.service')
    require(not run('docker','ps','-aq','--filter','name=^/cn-owner-'),'Previous installation detected. Inspect the host first.')
    names=run('docker','network','ls','--format','{{.Name}}').splitlines()
    for name,prefix in BRIDGES.items():
        subnet=f'172.30.{prefix}.0/24'
        network='cn-'+name
        print('NOVA_STAGE bridge-'+name,flush=True)
        if network not in names:
            run('docker','network','create',*(['--internal'] if name=='sites' else []),'--driver','bridge','--subnet',subnet,
                '--opt','com.docker.network.bridge.name=br-'+network,network)
        spec=json.loads(run('docker','network','inspect',network))[0]
        require((name!='sites' or spec['Internal']) and spec['Options']['com.docker.network.bridge.name']=='br-'+network and
                spec['IPAM']['Config'][0]['Subnet']==subnet and not spec['Containers'],'Unexpected Docker network')


def receive(stream,work):
    raw=stream.readline(8*1024*1024+1)
    require(raw.endswith(b'\n'),'Invalid deployment metadata')
    req=json.loads(raw)
    require(set(req['archives'])==set(req['sources']) and
            not (req['sources'].keys() & req['images'].keys()) and
            set(req['env'])==set(req['images'])|set(req['sources']) and
            set(req['env'])<=set(ORDER),'Unexpected service selection')
    streams=dict(req['archives'])
    if 'server_build' in req:
        require(req.get('native_roles') and set(req['images'])==set(ORDER[:5]+ORDER[6:11])
                and not any(req['images'].values()) and set(req['builds'])=={'owner','provider-host','redis','rabbitmq','coredns','stalwart'},
                'Incomplete infrastructure build')
        streams.update(('build-'+name,meta) for name,meta in req['builds'].items())
    for name,meta in streams.items():
        size=meta['length']
        require(0<size<=520*1024*1024,'Invalid build size')
        digest=hashlib.sha256()
        with (work/name).open('xb') as f:
            while size:
                block=stream.read(min(1024*1024,size))
                require(block,'Truncated build input')
                size-=len(block)
                digest.update(block)
                f.write(block)
        require(digest.hexdigest()==meta['digest'],'Build input changed')
    require(not stream.read(1),'Trailing deployment input')
    return req


def tls_hosts(req):
    # Auth is always served through the Rust Gateway. The portal has a different socket.
    for name,src in req['sources'].items():
        yield name,src['domain'],('gateway' if name=='auth-api' else name)
    for domain in req.get('dashboard_hosts', []):
        require(re.fullmatch(r'(?:[a-z0-9][a-z0-9-]{0,62}\.)+[a-z]{2,63}',domain) and
                domain not in {src['domain'] for src in req['sources'].values()},'Invalid website domain')
        yield 'static-origin',domain,'site-'+domain


def edge_hostname(domain):
    return (isinstance(domain,str) and len(domain)<=253 and not domain.endswith('.internal')
            and re.fullmatch(r'(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}',domain) is not None)


def edge_plan(req):
    wanted=req.get('internal_tls',{})
    if not wanted:
        return {}
    allowed={label:domain for _,domain,label in tls_hosts(req)}
    require(req.get('native_roles') and isinstance(wanted,dict) and
            len(set(wanted.values()))==len(wanted) and all(
                re.fullmatch('[a-z0-9][a-z0-9.-]{0,245}',label) and edge_hostname(domain)
                and allowed.get(label)==domain
                and all('edge/'+label+suffix not in req['files'] for suffix in ('.key','.crt'))
                for label,domain in wanted.items()),'Invalid KeyForge TLS assignment')
    return wanted


# Executed only in the isolated server job. Use the existing runtime API even
# for a checkout pinned by an older wizard, without changing its Git revision.
EDGE_JOB = """
import json, os, runpy, sys
kf=runpy.run_path('/opt/infrastructureboot/owner_runtime.py')
kf['initialize'](json.loads(sys.argv[1]),sys.argv[3:],os.environ['OWNER_PROVIDER_TLS']=='1')
folder=kf['ROOT']/'edge'
folder.mkdir(mode=0o700,exist_ok=True)
for label,domain in json.loads(sys.argv[2]).items():
    cert=kf['issue'](domain)
    for suffix,name in [('.crt','fullchain.pem'),('.key','privkey.pem')]:
        kf['store'](folder/(label+suffix),(cert/name).read_bytes())
"""


def public_ca(folder):
    # Re-encode just the public X.509 certificate. Never mount a PKI directory.
    path=folder/'auth/ca.pem'
    require(path.resolve()==path and path.is_file(),'Missing owner CA')
    cert=run('openssl','x509','-in',path,'-outform','PEM')+'\n'
    require(cert.startswith('-----BEGIN CERTIFICATE-----') and cert.count('-----BEGIN ')==1,'Invalid owner CA')
    directory=ROOT/'trust'
    put(directory/'keyforge.crt',cert)
    system=Path('/etc/ssl/certs/ca-certificates.crt').read_bytes()
    require(b'PRIVATE KEY' not in system and b'BEGIN CERTIFICATE' in system,'Missing system root certificates')
    put(directory/'bundle.pem',system.rstrip()+b'\n'+cert.encode())
    for name in ('keyforge.crt','bundle.pem'):
        (directory/name).chmod(0o644)


def trust_args(req):
    if not req.get('native_roles'):
        return []
    ca='/usr/local/share/ca-certificates/celestia-keyforge.crt'
    bundle='/etc/ssl/certs/ca-certificates.crt'
    args=[]
    for src,dst in [('keyforge.crt',ca),('bundle.pem',bundle)]:
        args.extend(('--mount',f'type=bind,src={ROOT}/trust/{src},dst={dst},readonly'))
    for key in ('SSL_CERT_FILE','CURL_CA_BUNDLE','REQUESTS_CA_BUNDLE'):
        args.extend(('-e',key+'='+bundle))
    return args+['-e','NODE_EXTRA_CA_CERTS='+ca]


def settings(req):
    for sub in ('env','secrets','keyforge'):
        (ROOT/sub).mkdir(mode=0o700,parents=True,exist_ok=True)
    for name,data in req['env'].items():
        # Keep the previous runtime value until KeyForge verifies a retry.
        if name not in req.get('app_keys',{}):
            put(ROOT/'env'/(name+'.env'),data)
    # Keep read-only mounts exact, including when a failed installation is retried.
    inputs={'provider-input':{'provider-contracts.json','auth-gateway.token','mesh-reader-id','mesh-reader-secret',
                              'mesh-writer-id','mesh-writer-secret'}, 'provider-packages':set()}
    for group,allowed in inputs.items():
        names={name.split('/',1)[1] for name in req['files'] if name.startswith(group+'/')}
        if group=='provider-packages':
            require(len(names)==2 and all(re.fullmatch(r'[a-f0-9]{64}\.php',n) for n in names),'Invalid provider packages')
            allowed.update(names)
        folder=ROOT/'secrets'/group
        require(names==allowed and (not folder.exists() or {p.name for p in folder.iterdir()}<=allowed),
                'Unexpected provider input set')
    for name,encoded in req['files'].items():
        group,leaf=name.split('/')
        require(group in {*ORDER,*inputs,'edge','database'} and re.fullmatch('[a-zA-Z0-9_-][a-zA-Z0-9_.-]*',leaf),'Invalid mount')
        folder=ROOT/'keyforge' if group=='database' else ROOT/'secrets'/group
        put(folder/leaf,base64.b64decode(encoded,validate=True))

def verify_edge(req):
    for name,domain,cert in tls_hosts(req):
        base=ROOT/'secrets/edge'
        leaf=base/(cert+'.crt')
        if cert in req.get('internal_tls',{}):
            run('openssl','verify','-purpose','sslserver','-verify_hostname',domain,
                '-CAfile',ROOT/'trust/keyforge.crt',leaf)
        run('openssl','x509','-noout','-checkend','3600','-in',leaf)
        require('does match' in run('openssl','x509','-noout','-in',leaf,'-checkhost',domain),
                'Certificate does not match '+domain)
        require(run('openssl','x509','-in',leaf,'-pubkey','-noout')==
                run('openssl','pkey','-in',base/(cert+'.key'),'-passin','pass:','-pubout'),'TLS key mismatch')


def build_image(work,name,source,meta,recipe,extra=(),timeout=2400):
    # The protected journal binds the entire verified archive, recipe and build
    # options to an immutable local image ID. Never authorize reuse by tag alone.
    signature=hashlib.sha256(json.dumps([source,meta['digest'],recipe,extra]).encode()).hexdigest()
    checkpoint=ROOT/'builds'/(name+'.json')
    if checkpoint.is_file():
        saved=json.loads(checkpoint.read_bytes())
        ref=saved.get('image','')
        if saved.get('signature')==signature and re.fullmatch('sha256:[0-9a-f]{64}',ref):
            check=subprocess.run(['docker','image','inspect','--format','{{.Id}}',ref],
                                 capture_output=True,timeout=30)
            if check.returncode==0 and check.stdout.strip()==ref.encode():
                print('Reusing',name,flush=True)
                return ref
    print('Building',name,flush=True)
    iid=work/('iid-'+name)
    with (work/source).open('rb') as src:
        run('docker','build','--progress=plain','--pull',*extra,'--file',recipe,'--iidfile',str(iid),
            '-t','cn-owner/'+name+':'+meta['digest'][:24],'-',stdin=src,timeout=timeout)
    ref=iid.read_text().strip()
    require(re.fullmatch('sha256:[0-9a-f]{64}',ref),'Invalid local build result for '+name)
    put(checkpoint,json.dumps(dict(signature=signature,image=ref)))
    return ref


def local_images(req,work):
    result={}
    for role,meta in req['builds'].items():
        dockerfile='Host/Dockerfile' if role=='provider-host' else 'Dockerfile'
        extra=[]
        if role=='provider-host':
            extra=['--build-arg','PROVIDER_HOST_BASE=php:8.4-cli-bookworm@sha256:eec8e51a94704052a2f2bee0eac0338b2b7c232428c0a6cc5f7d3374165de4bf']
        result[role]=build_image(work,role,'build-'+role,meta,dockerfile,extra,7200)
    native=result.pop('owner')
    result.update(dict.fromkeys([*ROLES,'celestia'],native))
    require(result.keys()==req['images'].keys(),'Unexpected built role set')
    return result


def build(req, work):
    if 'server_build' in req:
        req['images']=local_images(req,work)
    print('NOVA_STAGE image-check',flush=True)
    images=dict(req['images'])
    pulled=set()
    for name,ref in images.items():
        if ref in pulled:
            continue
        pulled.add(ref)
        if 'server_build' not in req:
            print('Pulling',name,flush=True)
            run('docker','pull',ref,timeout=1200)
        config=json.loads(run('docker','image','inspect','--format','{{json .Config}}',ref))
        health=(config.get('Healthcheck') or {}).get('Test',[])
        # The provider image has no built-in probe. Supply its TLS probe in launch().
        require(name=='provider-host' or health and health[0] in ('CMD','CMD-SHELL'),
                'Expected role image with HEALTHCHECK: '+name)
        require(config.get('Cmd') or config.get('Entrypoint'),'Missing default runtime command: '+name)
        if name in ('gateway','celestia') and 'CelestiaNova' in str(config.get('Entrypoint')):
            require(config.get('Cmd'),'Provide role arguments in your Celestia image: '+name)
    for name,archive in req['archives'].items():
        extra=[]
        if name=='network-portal':
            domain=req['sources'][name]['domain']
            require(re.fullmatch('[a-z0-9.-]+',domain) and '.' in domain,'Invalid portal host')
            extra=['--build-arg','PORTAL_HOST='+domain]
        images[name]=build_image(work,name,name,archive,archive['recipe'],extra)
    return images


def networks(name):
    if name in EXTERNAL:
        net=EXTERNAL[name]
        return [(net,f'172.30.{BRIDGES[net]}.10')]
    result=[]
    if name in DATA:
        result.append(('data',f'172.30.240.{DATA[name]}'))
    # Application and database bridges are separate. Public sites can run without
    # access to the application network unless explicitly provisioned for Redis.
    if name not in ('portfolio-api','everything-gorgeous-api'):
        result.append(('app',f'172.30.241.{ORDER.index(name)+10}'))
    return result


def download_mount(keys, primary_uid):
    """Only share the KeyForge IPC socket directory with the Primary."""
    endpoint = Path('/run/keyforge-download/worker.sock')
    require(primary_uid == 10001 and keys == dict(socket=str(endpoint), uid=10002),
            'Check dashboard download worker identities')
    folder = endpoint.parent
    info = folder.lstat()
    require(folder.resolve() == folder and info.st_uid == 10002 and info.st_gid == primary_uid
            and info.st_mode & 0o7777 == 0o750 and endpoint.is_socket() and not endpoint.is_symlink()
            and endpoint.stat().st_uid == 10002 and endpoint.stat().st_gid == primary_uid
            and endpoint.stat().st_mode & 0o7777 == 0o660,
            'Check KeyForge download socket permissions')
    return ('--mount', f'type=bind,src={folder},dst={folder},readonly')


def public_catalog(req):
    """Project installed packages and their fixed listeners for the owner dashboard."""
    packages, routes, containers = {}, {}, {}
    for role, image in sorted(req['images'].items()):
        if not re.fullmatch(r'[a-z0-9][a-z0-9-]{0,62}', role):
            continue
        digest = image.rsplit('@', 1)[-1]
        if not re.fullmatch(r'sha256:[a-f0-9]{64}', digest):
            continue
        row = packages[role] = dict(digest=digest)
        containers[role] = 'cn-owner-' + role
        src = req['sources'].get(role)
        if not src or src.get('enabled', True) is not True:
            continue
        repo = re.fullmatch(r'(?:https://github\.com/|git@github\.com:)([a-zA-Z0-9_-]+/[a-zA-Z0-9_-][a-zA-Z0-9_.-]*\.git)',
                            src.get('repository',''))
        context = src.get('context','')
        domain = src.get('domain','')
        if (repo and len(repo[1]) <= 256 and re.fullmatch('[a-f0-9]{40}', src.get('ref',''))
                and len(domain) <= 253 and re.fullmatch(r'(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}', domain)
                and len(context) <= 256 and (context == '.' or
                    all(re.fullmatch('[a-zA-Z0-9_][a-zA-Z0-9_.-]*', part) for part in context.split('/')))):
            # Only the portal listener binds to the bootstrap tunnel. Keep its
            # hostname out of the public website picker and Git metadata.
            private = role == 'network-portal'
            routes[role] = dict(domain=domain, digest=digest, access='vpn' if private else 'public')
            if not private:
                row.update(domain=domain, repository='https://github.com/'+repo[1], ref=src['ref'], context=context)
    return dict(version=1, packages=packages, routes=routes, containers=containers)


def owner_identity_file(path):
    meta = path.lstat()
    require(stat.S_ISREG(meta.st_mode) and meta.st_nlink == 1 and meta.st_uid == os.geteuid()
            and not meta.st_mode & 0o077 and meta.st_size <= 8192 and path.resolve() == path,
            'Restore the protected owner identity files.')
    return path.read_text().strip()


def storage_identity():
    """Only the public profile crosses the Auth API mount. Never replace a lost key."""
    home = ROOT/'storage-profile'
    target = ROOT/'secrets/auth-api/infra_storage_profile'
    if not os.path.lexists(home):
        require(not os.path.lexists(target), 'Restore the existing Storage identity before upgrading.')
        with tempfile.TemporaryDirectory(dir=ROOT) as temp:
            path = Path(temp)
            run('openssl','genpkey','-algorithm','RSA','-pkeyopt','rsa_keygen_bits:3072','-out',path/'private.pem')
            (path/'private.pem').chmod(0o600)
            put(path/'application-id',str(uuid.uuid4()))
            path.rename(home)
    meta = home.lstat()
    require(stat.S_ISDIR(meta.st_mode) and meta.st_uid == os.geteuid() and not meta.st_mode & 0o077
            and home.resolve() == home, 'Check the protected Storage identity directory.')
    identity = owner_identity_file(home/'application-id')
    require(str(uuid.UUID(identity,version=4)) == identity, 'Invalid Storage identity.')
    owner_identity_file(home/'private.pem')
    public = run('openssl','pkey','-in',home/'private.pem','-passin','pass:', '-pubout')
    require(public.startswith('-----BEGIN PUBLIC KEY-----') and
            (not os.path.lexists(target) or owner_identity_file(target) == public),
            'Restore the original Storage profile key.')
    put(target,public+'\n')
    return identity


def grant_inventory(req):
    """IDs only. The OAuth catalog never has to read deployment secrets or the Docker socket."""
    catalog = public_catalog(req)
    items = {}
    def add(kind, key, label=None):
        require(re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9._:-]{0,95}',key), 'Invalid grant resource ID.')
        items[kind,key] = dict(type=kind,id=key,label=label or key)
    add('server','owner-host','Owner server')
    add('network','owner','Owner network')
    add('vpn','owner','Owner VPN')
    for role in catalog['packages']:
        add('package', role)
        add('service', role)
    if 'package-service' in catalog['packages']:
        add('registry','package-service','Private package registry')
    for row in catalog['routes'].values():
        host = row['domain']
        if len(host) <= 96:
            add('domain',host)
            add('site',host)
            add('certificate',host)
    plan = ROOT/'secrets/celestia/dashboard-owner.json'
    zones = json.loads(plan.read_bytes()).get('zones',{}) if plan.exists() else req.get('dashboard_zones',{})
    for zone, policy in sorted(zones.items()):
        if len(zone) <= 96 and re.fullmatch(r'(?:[a-z0-9][a-z0-9-]*\.)+[a-z]{2,63}',zone):
            add('domain',zone)
            add('dns',zone)
            if 'stalwart' in catalog['packages'] and policy.get('network') == 'first':
                add('mail',zone)
    require(len(items) <= 128,'Too many OAuth resources for this owner inventory.')
    return list(items.values())


def auth_profile_args(req, migrate):
    folder = ROOT/'secrets/auth-api'
    identity = storage_identity()
    verifier = folder/'infra_cdn_verifier'
    if not os.path.lexists(verifier):
        put(verifier,secrets.token_urlsafe(32)+'\n')
    token = owner_identity_file(verifier)
    workload = folder/'infra_workload_verifier'
    require(re.fullmatch(r'[A-Za-z0-9_-]{43}',token)
            and (not workload.exists() or owner_identity_file(workload)!=token),
            'Restore the distinct CDN verifier.')
    put(folder/'oauth-grant-resources.json',json.dumps(grant_inventory(req)))
    args = ['-e','INFRA_CDN_VERIFIER_TOKEN_FILE=/run/auth/cdn-verifier.token',
            '-e','INFRA_STORAGE_CATALOG_APPLICATION_UUID='+identity,
            '-e','INFRA_STORAGE_CATALOG_SHARD=infra.storage-api',
            '-e','INFRA_BOOT_STORAGE_PROFILE_KEY_FILE=/run/auth/storage-profile.pem',
            '-e','NOVA_OAUTH_GRANT_RESOURCES_FILE=/run/auth/oauth-grant-resources.json']
    if req.get('novaverse_login'):
        import owner_novaverse
        owner_novaverse.provision_reporter(sys.modules[__name__])
        args.extend(('-e','INFRA_SYNTHETIC_PROBE_CLIENT_ID_FILE=/run/auth/synthetic-probe.id',
                     '-e','INFRA_SYNTHETIC_PROBE_TOKEN_FILE=/run/auth/synthetic-probe.token'))
        if not migrate:
            args.extend(('-e','CELESTIA_STATUS_REPORTER=1'))
    return args


def dashboard(req, public):
    """Use one server-generated account UUID for the Auth claim and Mesh ACL."""
    digest = req.get('owner_email_hash')
    if 'owner_email_hash' not in req:
        return {}
    require(digest is None or re.fullmatch('[a-f0-9]{64}', digest), 'Invalid administrator binding')
    account = str(uuid.uuid4())
    services = req['sources']
    folder = ROOT/'secrets/celestia'
    gateway = ROOT/'secrets/gateway'
    # Share only the gateway public certificate and its issuer with the control plane.
    run('openssl','verify','-purpose','sslclient','-CAfile',gateway/'ca.pem',gateway/'client.pem')
    put(folder/'gateway-client.pem', (gateway/'client.pem').read_bytes())
    put(folder/'gateway-ca.pem', (gateway/'ca.pem').read_bytes())
    zones = req.get('dashboard_zones', {})
    if not zones and services['auth-api']['domain'] == 'auth.api.epicnova.net':
        zones = {'epicnova.net':dict(network='first', nameservers=['mirai.epicnova.net'],
                                     addresses=[public], subdomains=True)}
    cfg = dict(account=account, address=networks('celestia')[-1][1],
               auth_origin='https://'+services['auth-api']['domain'], public_ip=public,
               zones=zones, packages=req['images'], catalog=public_catalog(req))
    put(folder/'dashboard-owner.json', json.dumps(cfg))
    return dict(initial_account=account, owner_email_hash=digest,
                mail_domains=sorted(name for name, policy in zones.items() if policy['network']=='first'))


def launch_origin(image, req):
    # Jammy Docker may not support volume-subpath. Resolve only the sites subtree.
    volume = Path(run('docker','volume','inspect','--format','{{.Mountpoint}}','cn-owner-celestia'))
    sites = volume/'dashboard/sites'
    require(volume.is_absolute() and sites.resolve(strict=True)==sites and sites.is_dir()
            and sites.stat().st_uid==10001 and sites.stat().st_mode & 0o7777==0o700
            and (sites/'origin.json').is_file(), 'Invalid website release directory')
    target='/state/dashboard/sites'
    run('docker','run','-d','--name','cn-owner-static-origin','--label','celestia.bootstrap='+req['attempt'],
        '--security-opt','no-new-privileges','--cap-drop','ALL','--user','10001:10001','--read-only',
        '--network','cn-sites','--ip','172.30.246.10','--restart','unless-stopped','--no-healthcheck',
        '--mount',f'type=bind,src={sites},dst={target},readonly',
        '-e','CELESTIA_DASHBOARD_FILE='+target+'/origin.json','-e','CELESTIA_ORIGIN_ADDRESS=172.30.246.10',
        *trust_args(req),'--entrypoint','python3',image,'-B','/opt/infrastructureboot/dashboard_origin.py')
    for _ in range(30):
        try:
            with socket.create_connection(('172.30.246.10',9081),timeout=1):
                return
        except OSError:
            time.sleep(0.5)
    raise RuntimeError('Private website origin unavailable')


# The first assignments come from the pinned Plan, before a catalog or broker exists.
ROLES = {'keyforge':('keyforge',), 'gateway':('novagatewayservice',),
         'fleet-registry':('novafleetregistryservice','--fleet-serve'),
         'package-service':('novapackageservice','--package-serve')}
BINARY = '/opt/celestianova/bin/CelestiaNova'


def provision_native(req):
    image=req['images']['celestia']
    require(all(req['images'][k]==image for k in ROLES),'Expected one approved native runtime')
    folder=ROOT/'native'
    folder.mkdir(mode=0o700,exist_ok=True)
    require(folder.resolve()==folder and folder.stat().st_mode & 0o777==0o700,'Invalid native workspace')
    os.chown(folder,10001,10001)
    mounts=ROOT/'secrets'
    # Existing operator-provided JWK must match a retry and is never replaced.
    inputs=(('auth-api','infra_auth_jwk','auth','auth-jwk.json'),
            ('package-service','release.gpg','package-service','release.gpg'),
            ('package-service','fingerprint','package-service','fingerprint'))
    for src,name,role,target in inputs:
        if src+'/'+name in req['files']:
            data=(mounts/src/name).read_bytes()
            destination=folder/role/target
            require(not destination.exists() or destination.read_bytes()==data,'Native input changed during retry')
            put(destination,data)
            for path in (destination.parent,destination):
                os.chown(path,10001,10001)
    endpoints={k:networks(k)[-1][1] for k in ('fleet-registry','package-service')}
    edge=edge_plan(req)
    job=['-IB','/opt/infrastructureboot/owner_runtime.py',json.dumps(endpoints)]
    if edge:
        job=['-IB','-c',EDGE_JOB,json.dumps(endpoints),json.dumps(edge)]
    automatic='server_build' in req and 'celestia/primary.key' not in req['files']
    run('docker','run','--rm','--network','none','--read-only','--cap-drop','ALL',
        '--security-opt','no-new-privileges','--user','10001:10001','--tmpfs','/tmp:rw,noexec,nosuid,nodev,mode=1777',
        '-e','CELESTIA_RUNTIME_ROOT=/tmp/runtime','-e','CELESTIA_LOG_DIRECTORY=/tmp/logs',
        '--mount','type=bind,src='+str(folder)+',dst=/bootstrap','--entrypoint','python3',
        '-e','OWNER_PROVIDER_TLS='+str(int(automatic)),
        image,*job,*sorted(req['env']),timeout=max(600,60*(len(edge)+12)))
    public_ca(folder)
    def copy(role, name, source):
        require(source.resolve()==source and source.is_file() and source.stat().st_size<=65536,'Invalid bootstrap output')
        put(mounts/role/name,source.read_bytes())
    for label in edge:
        for ext in ('.crt','.key'):
            copy('edge',label+ext,folder/'edge'/(label+ext))
    if automatic:
        for role,stem in [('celestia','primary'),('provider-host','host')]:
            for ext in ('.crt','.key'):
                copy(role,stem+ext,folder/'providers'/(stem+ext))
        for role in ('celestia','gateway','provider-host'):
            copy(role,'provider-ca.pem',folder/'auth/ca.pem')
    copy('auth-api','infra_auth_jwk',folder/'auth/auth-jwk.json')
    if 'auth-api/infra_auth_profile' not in req['files']:
        copy('auth-api','infra_auth_profile',folder/'auth/profile.pem')
    copy('auth-api','owner-ca.pem',folder/'auth/ca.pem')
    if 'gateway/client.pem' not in req['files']:
        for name,src in [('ca.pem','ca.pem'),('client.pem','client.pem'),('client-key.pem','client.key')]:
            copy('gateway',name,folder/'gateway'/src)
    for name,src in [('authority-token','infra_keyforge_authority'),('workload-verifier-token','infra_workload_verifier')]:
        copy('keyforge',name,mounts/'auth-api'/src)


def verify_assignments(expected, port=8444):
    """The host never accepts arbitrary commands or out-of-Plan roles from the registry."""
    host=ROOT/'native/host'
    tls=ssl.create_default_context(cafile=str(host/'ca.pem'))
    tls.minimum_version=ssl.TLSVersion.TLSv1_3
    tls.load_cert_chain(host/'client.pem',host/'client.key')
    name='fleet-registry.internal'
    with socket.create_connection((networks('fleet-registry')[-1][1],port),timeout=5) as sock:
        client=http.client.HTTPConnection(name,port,timeout=5)
        try:
            client.sock=tls.wrap_socket(sock,server_hostname=name)
            client.request('POST','/v1/fleet/view',b'{"host":"owner-host"}',
                           {'Content-Type':'application/json','Authorization':'Bearer '+(host/'view').read_text().strip()})
            reply=client.getresponse()
            require(reply.status==200,'Fleet did not authorize this host')
            rows=json.loads(reply.read(65536))['items']
            require(len(rows)==len(expected) and
                    {r['role'] for r in rows if r['host']=='owner-host' and r['assigned'] is True}==set(expected),
                    'Fleet assignment does not match the reviewed Plan')
        finally:
            client.close()


def role_args(name, args, req):
    extension,*flags=ROLES[name]
    args.extend(('--entrypoint',BINARY,'--cap-drop','ALL','--init','--read-only',
                 '--tmpfs','/tmp:rw,noexec,nosuid,nodev,mode=1777','-e','CELESTIA_RUNTIME_ROOT=/tmp/runtime',
                 '-e','CELESTIA_LOG_DIRECTORY=/tmp/logs','-e','CELESTIA_STATUS_API_ENABLED=0',
                 '--network-alias',name+'.internal'))
    if name!='gateway':
        args.extend(('--mount',f'type=bind,src={ROOT}/native/{name},dst=/run/owner,readonly'))
    if name=='keyforge':
        for key,value in dict(HOST='0.0.0.0',PORT='8070',STATE_PATH='/state/registry.json',
                ROOT_KEY_FILE='/run/owner/root-key',ADMIN_TOKEN_FILE='/run/owner/admin-token',
                AUTHORITY_TOKEN_FILE='/run/secrets/authority-token',TLS_CERT_FILE='/run/owner/tls.pem',
                TLS_KEY_FILE='/run/owner/tls.key',WORKLOAD_AUTHORITY_URL='http://auth-api:8080',
                WORKLOAD_ALLOW_INTERNAL_HTTP='true',WORKLOAD_AUTHORITY_TOKEN_FILE='/run/secrets/workload-verifier-token',
                WORKLOAD_JWKS_FILE='/run/owner/auth-jwks').items():
            args.extend(('-e','KEYFORGE_'+key+'='+value))
        probe='curl -fsS --noproxy "*" --cacert /run/owner/ca.pem --resolve keyforge.internal:8070:127.0.0.1 https://keyforge.internal:8070/health'
    elif name=='gateway':
        domain=req['sources']['auth-api']['domain']
        require(re.fullmatch('[a-z0-9.-]+',domain),'Invalid Gateway health name')
        probe=f'curl -fsS --noproxy "*" --resolve {domain}:443:127.0.0.1 https://{domain}/gateway/v1/status'
    else:
        key='FLEET_REGISTRY' if name=='fleet-registry' else 'PACKAGE'
        args.extend(('-e',f'CELESTIA_{key}_CONFIG=/run/owner/service.json','-e','CELESTIA_HEALTH_HOST='+name+'.internal'))
        probe='python3 -IB /opt/infrastructureboot/private_health.py /run/owner/service.json'
    args.extend(('--health-cmd',probe,'--health-interval','5s','--health-timeout','4s','--health-retries','12'))
    return ['--service-mode','--load-extension',extension,'--status-file','/tmp/runtime/status.json',*flags]


KEYFORGE_UID=10001


def resolve_app_keys(req):
    """Project service-bound Laravel credentials after the offline KeyForge job."""
    assignments=req.get('app_keys',{})
    if not assignments:
        return
    vault=ROOT/'native/vault'
    require(req.get('native_roles') and vault.resolve()==vault and vault.is_dir() and
            vault.stat().st_uid==KEYFORGE_UID and stat.S_IMODE(vault.stat().st_mode)==0o700,'Private KeyForge vault required')

    def credential(path):
        with os.fdopen(os.open(path,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK),'rb') as f:
            info=os.fstat(f.fileno())
            require(stat.S_ISREG(info.st_mode) and info.st_nlink==1 and stat.S_IMODE(info.st_mode)==0o600 and
                    info.st_uid==KEYFORGE_UID and info.st_size==51,'Invalid Laravel credential file')
            return f.read(52).decode('ascii')

    def app_key(env):
        values=[line[8:] for line in env.splitlines() if line.startswith('APP_KEY=')]
        require(len(values)==1,'Expected a single APP_KEY')
        return values[0]

    for name,assignment in assignments.items():
        require(name in ('auth-api','novaverse','portfolio-api','everything-gorgeous-api') and
                req['sources'][name]['dockerfile'] in ('@celestia/auth','@celestia/laravel') and
                assignment['ref']=='keyforge://'+name+'/APP_KEY' and
                assignment['policy'] in ('existing','create'),'Invalid KeyForge assignment')
        env=ROOT/'env'/(name+'.env')
        path=vault/('keyforge_content-'+name+'-owner-app-key')
        # Refuse to rotate a value from a supplied environment or previous attempt.
        values={app_key(req['env'][name])}
        if os.path.lexists(env):
            require(env.resolve()==env and env.is_file() and env.stat().st_mode & 0o077==0,'Unsafe environment')
            values.add(app_key(env.read_text()))
        exists=os.path.lexists(path)
        if exists:
            values.add(credential(path))
        else:
            require(assignment['policy']=='create','Restore the original KeyForge credential')
        values.discard('')
        require(len(values)<=1,'Conflicting Laravel credentials')
        value=values.pop() if values else 'base64:'+base64.b64encode(secrets.token_bytes(32)).decode()
        require(re.fullmatch(r'base64:[A-Za-z0-9+/]{43}=',value) and
                base64.b64encode(base64.b64decode(value[7:])).decode()==value[7:],'Invalid Laravel credential')
        if not exists:
            # Atomically publish without replacing even a concurrently created key.
            with tempfile.NamedTemporaryFile(dir=vault,delete=False) as out:
                temporary=Path(out.name)
                try:
                    out.write(value.encode('ascii'))
                    out.flush()
                    os.fchmod(out.fileno(),0o600)
                    os.fchown(out.fileno(),KEYFORGE_UID,KEYFORGE_UID)
                    os.fsync(out.fileno())
                    os.link(temporary,path)
                finally:
                    temporary.unlink(missing_ok=True)
        put(env,'\n'.join('APP_KEY='+value if line.startswith('APP_KEY=') else line
                           for line in req['env'][name].splitlines())+'\n')


def generated_services(req):
    # Credentials are added only after Docker finished building all contexts.
    secrets_dir=ROOT/'secrets'
    auth=dict(x.split('=',1) for x in req['env']['auth-api'].splitlines() if '=' in x)
    password=auth['REDIS_PASSWORD']
    require(re.fullmatch(r'[A-Za-z0-9_-]{16,128}',password),'Use a URL-safe Redis password (16 to 128 characters)')
    def token(name):
        path=ROOT/'native/vault'/name
        if not path.exists():
            put(path,secrets.token_hex(32))
            os.chown(path,10001,10001)
        value=path.read_text()
        require(re.fullmatch('[a-f0-9]{64}',value),'Invalid service credential')
        return value
    dns=token('dns-cache')
    for role,secret in [('redis',password),('coordinator',token('mail-cache'))]:
        folder=secrets_dir/role
        config='bind 0.0.0.0\nappendonly yes\nrequirepass '+secret+'\n'
        if role=='redis':
            config+='user dns on >'+dns+' ~nova-owner-* +get +ttl +set +setex +psetex +ping +select +hello +client|setinfo\n'
        put(folder/'password',secret)
        put(folder/'redis.conf',config)
        for path in (folder,folder/'password',folder/'redis.conf'):
            os.chown(path,999,999)
    put(secrets_dir/'coredns/redis-password',dns)
    zones=req.get('dashboard_zones')
    if zones is None:
        zones={'epicnova.net':{}} if req['sources']['auth-api']['domain']=='auth.api.epicnova.net' else {}
    config='.:53 {\n    health 127.0.0.1:8080\n    template ANY ANY {\n        rcode REFUSED\n    }\n}\n'
    for zone,policy in zones.items():
        require(re.fullmatch(r'(?:[a-z0-9][a-z0-9-]{0,62}\.)+[a-z]{2,63}',zone),'Invalid authoritative DNS name')
        if policy.get('network')=='internal':
            continue
        config+=zone+''':53 {
    errors
    redis_cache {
        endpoint redis:6379
        username dns
        password {$CELESTIA_DNS_REDIS_PASSWORD}
        key_prefix nova-owner-'''+zone+'''-
        success 60s
        denial 15s
    }
    nova_postgres '''+zone+'\n}\n'
    put(secrets_dir/'coredns/Corefile',config)
    put(ROOT/'env/rabbitmq-owner.env','RABBITMQ_DEFAULT_USER=celestia\nRABBITMQ_DEFAULT_PASS='+token('rabbit-admin')+'\n')


def bootstrap_mail(req,images):
    folder=ROOT/'mail-setup'
    folder.mkdir(mode=0o700,exist_ok=True)
    env=dict(x.split('=',1) for x in (ROOT/'db/stalwart.env').read_text().splitlines())
    registry={'@type':'PostgreSql','database':env['PGDATABASE'],'host':env['PGHOST'],'port':5432,
              'authUsername':env['PGUSER'],'authSecret':{'@type':'Value','secret':env['PGPASSWORD']},
              'useTls':True,'allowInvalidCerts':False,'tlsSettings':{'@type':'Custom','verifyHostname':True,
              'caCertificates':{'@type':'Text','value':(ROOT/'db/db-ca.crt').read_text()}}}
    raw=json.dumps(registry,separators=(',',':'))
    put(folder/'registry','REGISTRY='+raw+'\n')
    put(folder/'coordinator',(ROOT/'secrets/coordinator/password').read_text()+'\n')
    put(ROOT/'secrets/stalwart/config.json',raw)
    os.chown(ROOT/'secrets/stalwart/config.json',2000,2000)
    cache='cn-owner-coordinator'
    run('docker','run','-d','--name',cache,'--network','cn-app','--network-alias','coordinator',
        '--label','celestia.bootstrap='+req['attempt'],'--restart','unless-stopped',
        '-v',str(ROOT/'secrets/coordinator')+':/run/secrets:ro','-v','cn-owner-coordinator:/data',*trust_args(req),images['redis'])
    wait_service(cache,'coordinator',req)
    if (folder/'ready').exists():
        return
    for mode,method in [('bootstrap','x:Bootstrap/set'),('coordinate','x:Coordinator/set')]:
        if mode=='coordinate':
            admin=json.loads((folder/'admin.json').read_bytes())
            require(re.fullmatch('[a-zA-Z0-9]+',admin['secret']) and admin['username']=='admin@epicnova.net','Unexpected mail login')
            put(folder/'auth','user = "admin@epicnova.net:'+admin['secret']+'"\n')
        elif (folder/'admin.json').exists():
            continue
        output=folder/mode
        output.mkdir(mode=0o700,exist_ok=True)
        if not (output/'response').exists():
            job='cn-owner-mail-'+mode
            run('docker','create','--name',job,'--label','celestia.bootstrap='+req['attempt'],'--log-driver','none',
                '--network','cn-data','--ip',networks('stalwart')[0][1],'--user','0:0','--read-only',
                '--tmpfs','/tmp:mode=1777,noexec,nosuid,nodev','--tmpfs','/etc/stalwart:mode=0777',
                '-v',str(folder)+':/run/keyforge:ro','-v',str(output)+':/output',
                '-e','STALWART_RECOVERY_MODE_BIND=127.0.0.1','-e','STALWART_HOSTNAME=mlsrv1.epicnova.net',
                *trust_args(req),'--entrypoint','/bin/sh',images['stalwart'],'/run/bootstrap',mode)
            run('docker','network','connect','cn-app',job)
            run('docker','start',job)
            require(run('docker','wait',job,timeout=240)=='0','Mail setup failed during '+mode)
            run('docker','rm','-v',job)
        response=json.loads((output/'response').read_bytes())['methodResponses'][0]
        if response[0]!=method or 'singleton' not in response[1].get('updated',{}):
            (output/'response').unlink()
            raise RuntimeError('Mail registry rejected '+mode)
        if mode=='bootstrap':
            put(folder/'admin.json',json.dumps(response[1]['updated']['singleton']))
        else:
            put(folder/'ready','ok')
            (folder/'auth').unlink()
        (output/'response').unlink()


# Docker removes the failed one-shot container during rollback. Only relay
# known stages and error codes, never SQL, stack traces or credential values.
MIGRATION_PHASES = {'bootstrap','schema','profile','seed','portal','mesh'}
MIGRATION_ERRORS = {
    'profile-config': (b'configure the auth api shard',),
    'profile-conflict': (b'shard conflicts', b'identity conflicts', b'capability conflicts', b'bootstrap role already'),
    'profile-init': (b'profile could not be initialized',),
    'portal-config': (b'mounted portal nova id credentials',),
    'portal-seed': (b'portal nova id client could not be provisioned',),
    'mesh-config': (b'provider mesh client identifiers',),
    'mesh-seed': (b'provider mesh clients could not be provisioned',),
    'db-login': (b'access denied for user',b'[1045]'),
    'db-permissions': (b'command denied',b'[1142]',b'[1044]'),
    'db-tls': (b'certificate verify failed',b'ssl connection',b'cannot connect to mysql using ssl'),
    'db-duplicate': (b'duplicate entry',b'already exists',b'duplicate column'),
    'db-connect': (b'[2002]',b'[2003]',b'server has gone away'),
    'db-invalid-default': (b'1067 invalid default value',),
    'db-schema': (b'sqlstate[',),
    'php-runtime': (b'uncaught error',b'php fatal error',b'could not find driver'),
    'redis-connect': (b'predis',b'redisexception',b'wrongpass'),
    'app-key': (b'unsupported cipher',b'no application encryption key'),
    'permission': (b'permission denied',b'operation not permitted'),
    'missing-file': (b'no such file or directory',b"can't stat"),
    'disk-full': (b'no space left',),
}
REASONS.update(MIGRATION_ERRORS)
REASONS.update({'migration-exit','migration-logs-unavailable'})


def report_migration(container,status):
    phase='bootstrap'
    category='migration-logs-unavailable'
    stamp='-'
    sql='-'
    try:
        proc=subprocess.run(['docker','logs','--tail','160',container],capture_output=True,timeout=10)
        if proc.returncode==0:
            output=(proc.stdout[-65536:]+b'\n'+proc.stderr[-65536:]).lower()
            for marker,step in [(b'running migrations','schema'),(b'preparing database','schema'),
                                (b'auth api shard','profile'),(b'infrastructure profile','profile'),
                                (b'auth api workload shard','seed'),(b'seeding database','seed'),
                                (b'portal nova id','portal'),(b'provider mesh','mesh')]:
                if marker in output:
                    phase=step
            failed=re.search(rb'\b(\d{4}_\d{2}_\d{2}_\d{6})_[a-z0-9_]+[^\n]{0,180}\bfail\b',output)
            if failed:
                stamp=failed[1].decode()
                phase='schema'
            state=re.search(rb'sqlstate\[([a-z0-9]{5})\]',output)
            if state:
                sql=state[1].decode().upper()
            category=next((k for k,patterns in MIGRATION_ERRORS.items()
                           if any(x in output for x in patterns)), 'migration-exit')
    except (OSError,subprocess.TimeoutExpired):
        pass
    print('NOVA_MIGRATION',phase,stamp,sql,flush=True)
    failure(('docker','wait'),int(status) if re.fullmatch('[0-9]{1,3}',status) else -1,category)


def launch(name,image,public,req,migrate=False,*,existing_auth_env=None):
    container='cn-owner-'+name+('-migration' if migrate else '')
    links=networks(name)
    args=['docker','create','--name',container,'--label','celestia.bootstrap='+req['attempt'],'--security-opt','no-new-privileges',
          '--network','cn-'+links[0][0],'--ip',links[0][1],'--network-alias',name,
          '--env-file',str(ROOT/'env'/(name+'.env'))]
    args.extend(trust_args(req))
    if name in DATA:
        suffix='-migration.env' if migrate else '.env'
        args.extend(('--env-file',str(ROOT/'db'/(name+suffix)),'-v',str(ROOT/'db/db-ca.crt')+':/run/celestia/db-ca.crt:ro'))
    folder=ROOT/'secrets'/name
    uid=run('docker','image','inspect','--format','{{.Config.User}}',image).split(':')[0]
    # Fleet and package roles use /run/owner without a /run/secrets mount.
    # Validate the image identity before changing ownership of any host files.
    numeric=int(uid) if uid.isdecimal() else {'node':1000,'www-data':82}.get(uid,0)
    if req.get('native_roles') and name in ROLES:
        require(numeric==10001,'Expected Celestia owner runtime user 10001')
    if folder.exists():
        if uid not in ('','0','root'):
            require(numeric>0,'Expected numeric service user for '+name)
            for path in [folder,*folder.iterdir()]:
                os.chown(path,numeric,-1)
        args.extend(('-v',str(folder)+':/run/secrets:ro'))
    if 'server_build' in req:
        if name=='rabbitmq':
            args.extend(('--hostname','rabbitmq','--env-file',str(ROOT/'env/rabbitmq-owner.env')))
        if name=='coredns':
            args.extend(('-e','CELESTIA_OWNER_DB=1'))
        if name=='stalwart':
            args.extend(('-e','STALWART_HOSTNAME=mlsrv1.epicnova.net','-v','cn-owner-mail-data:/var/lib/stalwart'))
    if name in VOLUMES:
        args.extend(('-v','cn-owner-'+name+':'+VOLUMES[name]))
    if 'owner_email_hash' in req:
        if name=='celestia':
            args.extend(('-e','CELESTIA_OWNER_DASHBOARD=/run/secrets/dashboard-owner.json'))
            workers = folder/'dashboard-workers.json'
            if workers.exists() and 'keys' in (config := json.loads(workers.read_bytes())):
                args.extend(download_mount(config['keys'], numeric))
        elif name=='gateway':
            args.extend(('--add-host','celestia:'+networks('celestia')[-1][1],
                         '-e','GATEWAY_MESH_CA_FILE=/run/secrets/provider-ca.pem'))
    if name=='gateway':
        args.extend(('--add-host','celestia-primary:'+networks('celestia')[0][1],
                     '-e','GATEWAY_PRIMARY_CATALOG_URL=http://celestia-primary:19080/catalog'))
        for ext,setting in [('crt','CERT'),('key','KEY')]:
            # The proxy retains its own root-only TLS material.
            path=ROOT/('gateway.'+ext)
            put(path,(ROOT/'secrets/edge'/('gateway.'+ext)).read_bytes())
            if numeric:
                os.chown(path,numeric,-1)
            args.extend(('-v',str(path)+':/run/gateway.'+ext+':ro','-e','GATEWAY_TLS_'+setting+'_FILE=/run/gateway.'+ext))
    if name in ('celestia','provider-host') or (name=='novaverse' and req.get('novaverse_login')):
        args.extend(('--add-host',req['sources']['auth-api']['domain']+':172.30.241.1'))
    if name=='novaverse' and req.get('novaverse_login'):
        import owner_novaverse
        args.extend(('--add-host',owner_novaverse.MAIL_ALIAS))
    if name=='provider-host':
        require(numeric>0,'Expected unprivileged provider host')
        packages=ROOT/'secrets/provider-packages'
        for path in [packages,*packages.iterdir()]:
            os.chown(path,numeric,-1)
        probe=('python3 -c "import ssl,urllib.request; '
               'c=ssl.create_default_context(cafile=\'/run/secrets/provider-ca.pem\'); '
               'r=urllib.request.urlopen(\'https://provider-host:8094/health\',context=c,timeout=2); '
               'raise SystemExit(r.status!=200)"')
        args.extend(('-v',str(packages)+':/run/provider-packages:ro','--read-only','--init','--cap-drop','ALL',
                     '--tmpfs','/tmp:rw,noexec,nosuid,nodev,mode=1777,size=16m',
                     '--health-cmd',probe,'--health-interval','5s','--health-timeout','4s','--health-retries','12'))
    if name=='network-portal':
        args.extend(('--add-host',req['sources']['auth-api']['domain']+':'+public))
    if name=='auth-api':
        if req['sources'][name].get('dockerfile') == '@celestia/auth':
            if existing_auth_env is None:
                args.extend(auth_profile_args(req,migrate))
            else:
                # A configuration-only replacement cannot regenerate credentials,
                # grant inventory or status clients. Reuse just the profile bindings.
                require(not migrate, 'Cannot reuse replica settings for migrations.')
                bindings = {'INFRA_CDN_VERIFIER_TOKEN_FILE','INFRA_STORAGE_CATALOG_APPLICATION_UUID',
                            'INFRA_STORAGE_CATALOG_SHARD','INFRA_BOOT_STORAGE_PROFILE_KEY_FILE',
                            'NOVA_OAUTH_GRANT_RESOURCES_FILE','INFRA_SYNTHETIC_PROBE_CLIENT_ID_FILE',
                            'INFRA_SYNTHETIC_PROBE_TOKEN_FILE','CELESTIA_STATUS_REPORTER'}
                for entry in existing_auth_env:
                    if entry.partition('=')[0] in bindings:
                        args.extend(('-e', entry))
        args.extend(('-e','CELESTIA_AUTH_REPLICA='+('migrate' if migrate and req.get('auth_upgrade') else '0' if migrate else '1'),
                     '--add-host',req['sources']['auth-api']['domain']+':'+networks('gateway')[0][1],
                     '-v',str(ROOT/'secrets/provider-input')+':/run/provider-input:ro',
                     '--tmpfs','/run/auth:rw,noexec,nosuid,nodev,mode=0700'))
    if name in req['sources']:
        src=req['sources'][name]
        if name=='portfolio-web' and src['dockerfile']=='@celestia/astro':
            args.extend(('-e','PUBLIC_API_URL=https://'+req['sources']['portfolio-api']['domain']))
        args.extend(('-e','APP_URL=https://'+src['domain'],'-e','PORT='+src['port'],'-e','APP_DEBUG=false','-e','APP_ENV=production'))
    if name in ('stalwart','coredns'):
        for port in MAIL if name=='stalwart' else (53,):
            args.extend(('-p',f'{public}:{port}:{port}/tcp'))
        if name=='coredns':
            args.extend(('-p',f'{public}:53:53/udp'))
    if not migrate:
        runtime=req.get('runtime',{}).get(name,{})
        shares=runtime.get('cpu_shares',1024)
        restart=runtime.get('restart','unless-stopped')
        require(type(shares) is int and 128<=shares<=8192 and restart in ('always','unless-stopped'),
                'Invalid container runtime settings')
        args.extend(('--cpu-shares',str(shares),'--restart',restart))
    command=[]
    if req.get('native_roles') and name in ROLES:
        command=role_args(name,args,req)
    args.extend([image,*command])
    if migrate and name=='novaverse':
        status = ' && php artisan status:register-celestia --gateway-feed --no-interaction' if req.get('novaverse_login') else ''
        args.extend(('sh','-ec','php artisan migrate --force --no-interaction && '
                     'php artisan migrate --database=status --path=database/migrations/status --force --no-interaction'+status))
    elif migrate and name!='auth-api':
        args.extend(('php','artisan','migrate','--force','--no-interaction'))
    run(*args)
    for network,ip in links[1:]:
        run('docker','network','connect','--ip',ip,'--alias',name,'cn-'+network,container)
    run('docker','start',container)
    if migrate:
        status=run('docker','wait',container,timeout=900)
        if status!='0':
            report_migration(container,status)
            raise RuntimeError('Migration failed for '+name)
        run('docker','rm',container)
    else:
        wait_service(container, name, req)
    return container


def wait_service(container,name,req):
    end=time.monotonic()+180
    port=443 if name=='gateway' else int(req['sources'].get(name,{}).get('port',0))
    while time.monotonic()<end:
        inspect=json.loads(run('docker','inspect','--format','{{json .State}}',container))
        require(inspect['Running'] and not inspect.get('Restarting'),'Service failed: '+name)
        if 'Health' in inspect:
            if inspect['Health']['Status']=='healthy':
                return
        elif port:
            try:
                with socket.create_connection((networks(name)[0][1],port),timeout=1):
                    return
            except OSError:
                pass
        else:
            raise RuntimeError('Infrastructure images require a HEALTHCHECK: '+name)
        time.sleep(2)
    raise RuntimeError('Timed out waiting for '+name)


NOVAVERSE_ERRORS = """proxy_intercept_errors on;
error_page 500 502 503 504 = @nova_unavailable;
location @nova_unavailable {
default_type text/html;
add_header Cache-Control "no-store" always;
add_header Retry-After 60 always;
return 503 '<!doctype html><html lang="en"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>Epic Nova | Temporarily unavailable</title><style>body{margin:0;min-height:100svh;display:grid;place-items:center;background:radial-gradient(ellipse at top,#252045,#0c0e1e 70%);color:#f4f3ff;font:18px system-ui}main{padding:8vw;max-width:36rem}strong,a{color:#beaaff}h1{font-size:clamp(2rem,6vw,4rem);line-height:1.04;letter-spacing:-.05em}p{color:#c6c7df;margin-bottom:2em}</style><main><strong>&#10022; Epic Nova &nbsp; / &nbsp; REF_GTW 503</strong><h1>Website temporarily unavailable</h1><p>NovaVerse could not complete your request. Please try again in a minute.</p><a href="/">Try again</a></main></html>';
}"""


def proxy_config(req,public):
    lines=['user www-data;', 'worker_processes auto;', 'pid /run/celestia-portal.pid;',
           'events { worker_connections 2048; }','http {','access_log off;', 'server_tokens off;',
           'client_max_body_size 32m;', 'proxy_http_version 1.1;',
           'proxy_set_header Host $host;','proxy_set_header X-Forwarded-Proto https;',
           'proxy_set_header X-Forwarded-Host "";','proxy_set_header X-Forwarded-Port "";',
           'proxy_set_header X-Forwarded-For $remote_addr;', 'proxy_set_header X-Real-IP $remote_addr;',
           f'server {{ listen {public}:80 default_server; server_name _; return 404; }}']
    for ip,cert in ((public,'gateway'),(ADMIN,'network-portal')):
        path=str(ROOT/'secrets/edge'/cert)
        lines.append('server { listen '+ip+':443 ssl default_server; ssl_certificate '+path+'.crt; '
                     'ssl_certificate_key '+path+'.key; ssl_protocols TLSv1.2 TLSv1.3; return 421; }')
    # Split the reader and heartbeat writer by bridge address as well as OAuth scope.
    certificate=str(ROOT/'secrets/edge/gateway')
    lines.extend(['server {','listen 172.30.241.1:443 ssl;', 'server_name '+req['sources']['auth-api']['domain']+';',
                  'ssl_certificate '+certificate+'.crt;', 'ssl_certificate_key '+certificate+'.key;',
                  'ssl_protocols TLSv1.2 TLSv1.3;',
                  'if ($host != '+req['sources']['auth-api']['domain']+') { return 421; }',
                  'location = /api/v1/authentication/validate { allow 172.30.241.13; deny all; proxy_pass http://172.30.240.10:8080; }',
                  'location = /api/v1/oauth/token { allow 172.30.241.13; allow 172.30.241.14; deny all; proxy_pass http://172.30.240.10:8080; }',
                  'location = /api/v1/celestia-instances { allow 172.30.241.13; deny all; proxy_pass http://172.30.240.10:8080; }',
                  'location = /api/v1/celestia-instances/heartbeat { allow 172.30.241.14; deny all; proxy_pass http://172.30.240.10:8080; }'])
    if req.get('novaverse_login'):
        import owner_novaverse
        lines.append(owner_novaverse.PRIVATE)
    lines.extend(['location / { return 404; }', '}'])
    for name,domain,cert in tls_hosts(req):
        private=name=='network-portal'
        addr=ADMIN if private else public
        require(re.fullmatch('[a-z0-9.-]+',domain) and domain.count('.')>0,'Invalid host name')
        if not private:
            lines.append('server { listen '+addr+':80; server_name '+domain+'; return 308 https://'+domain+'$request_uri; }')
        path=str(ROOT/'secrets/edge'/cert)
        lines.extend(['server {','listen '+addr+':443 ssl;', 'server_name '+domain+';',
                      'ssl_certificate '+path+'.crt;', 'ssl_certificate_key '+path+'.key;',
                      'ssl_protocols TLSv1.2 TLSv1.3;',
                      'if ($host != '+domain+') { return 421; }'])
        if private:
            lines.extend(['allow 10.77.240.2;', 'deny all;', 'location = / { return 302 /network/control/; }'])
        if name=='static-origin':
            lines.extend(['if ($ssl_server_name != '+domain+') { return 421; }',
                          'location / { limit_except GET { deny all; } proxy_pass_request_headers off;',
                          'proxy_pass_request_body off; proxy_set_header Content-Length ""; proxy_set_header Host '+domain+';',
                          'proxy_pass http://172.30.246.10:9081; }'])
        elif name=='auth-api':
            lines.append('location ^~ /providers/ { return 404; }')
            if req.get('novaverse_login'):
                lines.append(owner_novaverse.STATUS)
            lines.extend(['location ^~ /api/v1/ { allow 172.30.242.10; deny all; proxy_pass http://'+networks('auth-api')[0][1]+':8080; }',
                          # Jammy nginx 1.18 omits TLS 1.3 by default. Rust accepts only TLS 1.3.
                          'proxy_ssl_protocols TLSv1.3;', 'proxy_ssl_server_name on;', 'proxy_ssl_name '+domain+';', 'proxy_ssl_verify on;',
                          'proxy_ssl_trusted_certificate '+(str(ROOT/'trust/keyforge.crt') if 'gateway' in req.get('internal_tls',{}) else '/etc/ssl/certs/ca-certificates.crt')+';',
                          'location / { proxy_pass https://'+networks('gateway')[0][1]+':443; }'])
        else:
            if name=='novaverse':
                lines.append(NOVAVERSE_ERRORS)
                if req.get('novaverse_login'):
                    lines.extend((owner_novaverse.DENY_STATUS,owner_novaverse.API))
            lines.append('location / { proxy_pass http://'+networks(name)[0][1]+':'+req['sources'][name]['port']+'; }')
        lines.append('}')
    return '\n'.join(lines+['}'])+'\n'


def publish(req,public):
    path=ROOT/'nginx.conf'
    put(path,proxy_config(req,public))
    run('nginx','-t','-c',path)
    put(Path('/etc/systemd/system/celestia-portal.service'),"""[Unit]
Description=Celestia owner HTTPS listeners
Requires=wg-quick@wg-celestia.service celestia-bootstrap-firewall.service docker.service
After=wg-quick@wg-celestia.service celestia-bootstrap-firewall.service docker.service
[Service]
Type=simple
ExecStart=/usr/sbin/nginx -c /etc/celestia-owner/nginx.conf -g 'daemon off;'
Restart=on-failure
[Install]
WantedBy=multi-user.target
""")
    run('systemctl','daemon-reload')
    run('systemctl','enable','--now','celestia-portal.service')
    run('systemctl','is-active','--quiet','celestia-portal.service')


def await_providers():
    # A healthy worker alone does not prove that the private OAuth registry,
    # Primary and approved PHP package agree. Check each release before success.
    credentials=ROOT/'secrets/gateway'
    context=ssl.create_default_context(cafile=str(credentials/'provider-ca.pem'))
    token=(credentials/'gateway-primary.token').read_text().strip()
    packages=json.loads((ROOT/'secrets/provider-host/host.json').read_text())['providers']
    deadline=time.monotonic()+120
    for package in packages:
        while time.monotonic()<deadline:
            connection=http.client.HTTPSConnection('celestia',8093,timeout=5,context=context)
            try:
                # The host cannot use Docker DNS. Pin the bridge IP while verifying TLS name.
                with socket.create_connection((networks('celestia')[-1][1],8093),timeout=5) as raw:
                    connection.sock=context.wrap_socket(raw,server_hostname='celestia')
                    connection.request('POST','/providers/v1/ensure',json.dumps({'provider_id':package['provider_id']}),
                                       {'Content-Type':'application/json','Authorization':'Bearer '+token})
                    response=connection.getresponse()
                    require(response.status in (200,503),'Provider placement denied')
                    if response.status==200:
                        require(json.loads(response.read(4097))==dict(package,state='ready',host_id='provider-host'),
                                'Unexpected provider release or host')
                        break
            except ssl.SSLError:
                raise RuntimeError('Provider placement TLS validation failed') from None
            except (OSError,http.client.HTTPException):
                pass
            finally:
                connection.close()
            time.sleep(2)
        else:
            raise RuntimeError('Provider placement timed out. Check private Auth, Mesh heartbeat and PHP workers.')


def main():
    os.umask(0o077)
    print('NOVA_STAGE host-check',flush=True)
    public=host()
    ROOT.mkdir(mode=0o700,exist_ok=True)
    require(ROOT.stat().st_uid==0 and not ROOT.is_symlink() and ROOT.stat().st_mode&0o077==0,'Unsafe owner directory')
    with (ROOT/'.deployment.lock').open('a') as lock, tempfile.TemporaryDirectory() as tmp:
        fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        require(not (ROOT/'installed.json').exists(),'This is an initial install. Use the normal release workflow for upgrades.')
        print('NOVA_STAGE receive',flush=True)
        req=receive(sys.stdin.buffer,Path(tmp))
        print('NOVA_STAGE settings',flush=True)
        edge_plan(req)
        settings(req)
        if not req.get("internal_tls"):
            verify_edge(req)
        print('Ubuntu packages and private bridges',flush=True)
        install()
        images=build(req,Path(tmp))
        if req.get('native_roles'):
            print('Initializing KeyForge and private Fleet roles',flush=True)
            provision_native(req)
            if req.get("internal_tls"):
                verify_edge(req)
        resolve_app_keys(req)
        if req.get('novaverse_login'):
            import owner_novaverse
            owner_novaverse.prepare(sys.modules[__name__])
        if 'server_build' in req:
            generated_services(req)
        print('NOVA_STAGE dashboard',flush=True)
        req['images']=images
        binding=dashboard(req,public)
        print('Provisioning databases',flush=True)
        run('/usr/bin/python3','-I','-',data=base64.b64decode(req['db'],validate=True))
        req['attempt']=secrets.token_hex(16)
        try:
            order=START_ORDER
            if req.get('native_roles'):
                # Offline trust and the private registry cannot depend on themselves.
                for role in ('keyforge','fleet-registry'):
                    print('Starting',role,flush=True)
                    launch(role,images[role],public,req)
                verify_assignments(images)
                order=tuple(role for role in START_ORDER if role not in ('keyforge','fleet-registry'))
            for name in order:
                if name not in images:
                    continue
                print('Starting',name,flush=True)
                if name=='stalwart' and 'server_build' in req:
                    bootstrap_mail(req,images)
                if req['sources'].get(name,{}).get('dockerfile') in ('@celestia/laravel','@celestia/auth'):
                    launch(name,images[name],public,req,True)
                launch(name,images[name],public,req)
                if name=='auth-api' and req.get('novaverse_login'):
                    owner_novaverse.register(sys.modules[__name__],apply=True)
            if binding:
                launch_origin(images['celestia'],req)
            print('NOVA_STAGE publish',flush=True)
            publish(req,public)
            print('Checking provider placement',flush=True)
            await_providers()
            if 'server_build' in req:
                binding.update(server_build=req['server_build'],builds=req['builds'])
            for key in ('configuration_depths','runtime','app_keys'):
                if key in req:
                    binding[key]=req[key]
            with contextlib.ExitStack() as release:
                if req.get('novaverse_login'):
                    release.enter_context(owner_novaverse.bridge(sys.modules[__name__]))
                    owner_novaverse.verify(sys.modules[__name__],public)
                if 'public_dashboard' in req:
                    globals()['_dashboard_notice'].supplied(ROOT,req['public_dashboard'],put,run)
                put(ROOT/'installed.json',json.dumps({'images':images,'sources':req['sources'],**binding},indent=2))
        except BaseException:
            subprocess.run(['systemctl','disable','--now','celestia-portal.service'],capture_output=True)
            owned=run('docker','ps','-aq','--filter','label=celestia.bootstrap='+req['attempt'])
            for container in owned.splitlines():
                subprocess.run(['docker','rm','-f',container],capture_output=True)
            raise
        print('Installed. Use https://'+req['sources']['network-portal']['domain']+'/network/control/ through WireGuard.')
        if 'public_dashboard' in req:
            print('Public dashboard VPN notice verified. Renew its public certificate externally.')
        elif req['sources']['network-portal']['domain']=='dashboard.network.epicnova.net':
            print('Run cloudflare_tls.py --dashboard on the owner Mac to enable the optional public VPN notice.')


if __name__=='__main__':
    try:
        main()
    except Exception as exc:
        tb=exc.__traceback__
        # Report the failing check, not the shared require() helper.
        while (tb.tb_next and tb.tb_next.tb_frame.f_code.co_filename==tb.tb_frame.f_code.co_filename
               and tb.tb_next.tb_frame.f_code is not require.__code__):
            tb=tb.tb_next
        reason='validation' if isinstance(exc,RuntimeError) else 'exception'
        if isinstance(exc,BlockingIOError):
            reason='busy'
        if str(exc).startswith('This is an initial install.'):
            reason='already-installed'
        print('NOVA_STOP',tb.tb_lineno,reason,flush=True)
        sys.exit(1)
