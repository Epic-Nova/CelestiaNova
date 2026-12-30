"""One-host, first install receiver. Runs only after the hardware key handoff."""
import base64
import fcntl
import hashlib
import ipaddress
import json
import secrets
import os
from pathlib import Path
import re
import socket
import subprocess
import sys
import tempfile
import time

ROOT=Path('/etc/celestia-owner')
ADMIN='10.77.240.1'
STATE=Path('/var/lib/celestia-bootstrap/state.json')
DATA={'auth-api':10, 'novaverse':11, 'everything-gorgeous-api':12,'portfolio-api':13,
      'stalwart':14, 'coredns':15, 'celestia':16, 'gateway':17}
BRIDGES={'app':241,'data':240,'portal':242,'docs':243,'web':244,'studio':245}
EXTERNAL={'document-center':'docs','portfolio-web':'web','studio-web':'studio','network-portal':'portal'}
ORDER=('keyforge','redis','rabbitmq','celestia','provider-host','auth-api','package-service',
       'fleet-registry','coredns','stalwart','gateway','network-portal','novaverse','document-center',
       'everything-gorgeous-api','portfolio-api','portfolio-web','studio-web')
VOLUMES={'redis':'/data','rabbitmq':'/var/lib/rabbitmq','document-center':'/app/data',
         'stalwart':'/opt/stalwart','celestia':'/state','gateway':'/state','keyforge':'/state',
         'fleet-registry':'/state','package-service':'/state','coredns':'/state'}
MAIL=(25,110,143,465,587,993,995,4190)


def require(ok, why):
    if not ok:
        raise RuntimeError(why)


def run(*cmd, data=None, stdin=None, timeout=600):
    # Never relay docker build output or environment data to the client or audit logs.
    proc=subprocess.run(cmd,input=data,stdin=stdin,stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,
                        timeout=timeout,check=False)
    require(proc.returncode==0,'Operation failed: '+' '.join(str(x) for x in cmd[:2]))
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
    state=json.loads(STATE.read_text())
    require(state['phase']=='locked' and state['config']['owner']==os.environ.get('SUDO_USER'),
            'Finish verified owner enrollment first')
    ip=ipaddress.IPv4Address(state['config']['address'])
    require(ip.is_global and not ip.is_multicast,'Public address required')
    run('systemctl','is-active','--quiet','celestia-bootstrap-firewall.service')
    run('wg','show','wg-celestia','public-key')
    require(not (ROOT/'installed.json').exists(),'This is an initial install. Use the normal release workflow for upgrades.')
    return str(ip)


def install():
    os.environ.update(DEBIAN_FRONTEND='noninteractive',NEEDRESTART_MODE='l')
    apt=('apt-get','-q','-y','--no-install-recommends','install')
    run('apt-get','-q','update')
    run(*apt,'ca-certificates','curl','gpg','iproute2','nftables','openssl')
    # Jammy's default PG14 is below the coordination service support floor.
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
    run('systemctl','mask','nginx.service')
    run(*apt,'nginx-core','docker.io','mariadb-server','postgresql-15',timeout=1200)
    run('systemctl','enable','--now','docker.service')
    require(not run('docker','ps','-aq','--filter','name=^/cn-owner-'),'Previous installation detected. Inspect the host first.')
    names=run('docker','network','ls','--format','{{.Name}}').splitlines()
    for name,prefix in BRIDGES.items():
        subnet=f'172.30.{prefix}.0/24'
        network='cn-'+name
        if network not in names:
            run('docker','network','create','--driver','bridge','--subnet',subnet,
                '--opt','com.docker.network.bridge.name=br-'+network,network)
        spec=json.loads(run('docker','network','inspect',network))[0]
        require(spec['Options']['com.docker.network.bridge.name']=='br-'+network and
                spec['IPAM']['Config'][0]['Subnet']==subnet and not spec['Containers'],'Unexpected Docker network')


def receive(stream,work):
    raw=stream.readline(8*1024*1024+1)
    require(raw.endswith(b'\n'),'Invalid deployment metadata')
    req=json.loads(raw)
    require(set(req['archives'])==set(req['sources']) and
            not (req['sources'].keys() & req['images'].keys()) and
            set(req['env'])==set(req['images'])|set(req['sources']) and
            set(req['env'])<=set(ORDER),'Unexpected service selection')
    for name,meta in req['archives'].items():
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


def settings(req):
    for sub in ('env','secrets','keyforge'):
        (ROOT/sub).mkdir(mode=0o700,parents=True,exist_ok=True)
    for name,data in req['env'].items():
        put(ROOT/'env'/(name+'.env'),data)
    for name,encoded in req['files'].items():
        group,leaf=name.split('/')
        require(group in {*ORDER,'edge','database'} and re.fullmatch('[a-zA-Z0-9_-][a-zA-Z0-9_.-]*',leaf),'Invalid mount')
        folder=ROOT/'keyforge' if group=='database' else ROOT/'secrets'/group
        put(folder/leaf,base64.b64decode(encoded,validate=True))
    for name,domain,cert in tls_hosts(req):
        base=ROOT/'secrets/edge'
        leaf=base/(cert+'.crt')
        run('openssl','x509','-noout','-checkend','3600','-in',leaf)
        require('does match' in run('openssl','x509','-noout','-in',leaf,'-checkhost',domain),
                'Certificate does not match '+domain)
        require(run('openssl','x509','-in',leaf,'-pubkey','-noout')==
                run('openssl','pkey','-in',base/(cert+'.key'),'-passin','pass:','-pubout'),'TLS key mismatch')


def build(req, work):
    images=dict(req['images'])
    for name,ref in images.items():
        print('Pulling',name,flush=True)
        run('docker','pull',ref,timeout=1200)
        config=json.loads(run('docker','image','inspect','--format','{{json .Config}}',ref))
        health=(config.get('Healthcheck') or {}).get('Test',[])
        require(health and health[0] in ('CMD','CMD-SHELL'), 'Expected role image with HEALTHCHECK: '+name)
        require(config.get('Cmd') or config.get('Entrypoint'),'Missing default runtime command: '+name)
        if name in ('gateway','celestia') and 'CelestiaNova' in str(config.get('Entrypoint')):
            require(config.get('Cmd'),'Provide role arguments in your Celestia image: '+name)
    for name,archive in req['archives'].items():
        print('Building',name,flush=True)
        image='cn-owner/'+name+':'+archive['digest'][:24]
        with (work/name).open('rb') as src:
            run('docker','build','--pull','--file',archive['recipe'],'-t',image,'-',stdin=src,timeout=2400)
        images[name]=image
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


def launch(name,image,public,req,migrate=False):
    container='cn-owner-'+name+('-migration' if migrate else '')
    links=networks(name)
    args=['docker','create','--name',container,'--label','celestia.bootstrap='+req['attempt'],'--security-opt','no-new-privileges',
          '--network','cn-'+links[0][0],'--ip',links[0][1],'--network-alias',name,
          '--env-file',str(ROOT/'env'/(name+'.env'))]
    if name in DATA:
        suffix='-migration.env' if migrate else '.env'
        args.extend(('--env-file',str(ROOT/'db'/(name+suffix)),'-v',str(ROOT/'db/db-ca.crt')+':/run/celestia/db-ca.crt:ro'))
    folder=ROOT/'secrets'/name
    uid=run('docker','image','inspect','--format','{{.Config.User}}',image).split(':')[0]
    numeric=0
    if folder.exists():
        if uid not in ('','0','root'):
            # No chmod 0644 workaround for non-root images.
            numeric={'node':1000,'www-data':82}.get(uid)
            if numeric is None:
                require(uid.isdecimal(), 'Use a numeric container UID for '+name)
                numeric=int(uid)
            require(numeric>0,'Expected numeric service user')
            for path in [folder,*folder.iterdir()]:
                os.chown(path,numeric,-1)
        args.extend(('-v',str(folder)+':/run/secrets:ro'))
    if name in VOLUMES:
        args.extend(('-v','cn-owner-'+name+':'+VOLUMES[name]))
    if name=='gateway':
        for ext,setting in [('crt','CERT'),('key','KEY')]:
            # The proxy retains its own root-only TLS material.
            path=ROOT/('gateway.'+ext)
            put(path,(ROOT/'secrets/edge'/('gateway.'+ext)).read_bytes())
            if numeric:
                os.chown(path,numeric,-1)
            args.extend(('-v',str(path)+':/run/gateway.'+ext+':ro','-e','GATEWAY_TLS_'+setting+'_FILE=/run/gateway.'+ext))
    if name=='celestia':
        args.extend(('--add-host',req['sources']['auth-api']['domain']+':172.30.241.1'))
    if name=='network-portal':
        args.extend(('--add-host',req['sources']['auth-api']['domain']+':'+public))
    if name=='auth-api':
        args.extend(('-e','CELESTIA_AUTH_REPLICA='+('0' if migrate else '1')))
    if name in req['sources']:
        src=req['sources'][name]
        args.extend(('-e','APP_URL=https://'+src['domain'],'-e','PORT='+src['port'],'-e','APP_DEBUG=false','-e','APP_ENV=production'))
    if name in ('stalwart','coredns'):
        for port in MAIL if name=='stalwart' else (53,):
            args.extend(('-p',f'{public}:{port}:{port}/tcp'))
        if name=='coredns':
            args.extend(('-p',f'{public}:53:53/udp'))
    if not migrate:
        args.extend(('--restart','unless-stopped'))
    args.append(image)
    if migrate and name!='auth-api':
        args.extend(('php','artisan','migrate','--force','--no-interaction'))
    run(*args)
    for network,ip in links[1:]:
        run('docker','network','connect','--ip',ip,'--alias',name,'cn-'+network,container)
    run('docker','start',container)
    if migrate:
        status=run('docker','wait',container,timeout=900)
        require(status=='0','Migration failed for '+name)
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


def proxy_config(req,public):
    lines=['user www-data;', 'worker_processes auto;', 'pid /run/celestia-portal.pid;',
           'events { worker_connections 2048; }','http {','access_log off;', 'server_tokens off;',
           'client_max_body_size 32m;', 'proxy_http_version 1.1;',
           'proxy_set_header Host $host;','proxy_set_header X-Forwarded-Proto https;',
           'proxy_set_header X-Forwarded-For $remote_addr;', 'proxy_set_header X-Real-IP $remote_addr;',
           f'server {{ listen {public}:80 default_server; server_name _; return 404; }}']
    for ip,cert in ((public,'gateway'),(ADMIN,'network-portal')):
        path=str(ROOT/'secrets/edge'/cert)
        lines.append('server { listen '+ip+':443 ssl default_server; ssl_certificate '+path+'.crt; '
                     'ssl_certificate_key '+path+'.key; ssl_protocols TLSv1.2 TLSv1.3; return 421; }')
    # A private, source-restricted endpoint lets the Primary validate Nova ID sessions
    # without publishing the raw authentication interface.
    certificate=str(ROOT/'secrets/edge/gateway')
    lines.extend(['server {','listen 172.30.241.1:443 ssl;', 'server_name '+req['sources']['auth-api']['domain']+';',
                  'ssl_certificate '+certificate+'.crt;', 'ssl_certificate_key '+certificate+'.key;',
                  'ssl_protocols TLSv1.2 TLSv1.3;', 'allow 172.30.241.13;', 'deny all;',
                  'location = /api/v1/authentication/validate { proxy_pass http://172.30.240.10:8080; }',
                  'location / { return 404; }', '}'])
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
        if name=='auth-api':
            lines.extend(['location ^~ /api/v1/ { allow 172.30.242.10; deny all; proxy_pass http://'+networks('auth-api')[0][1]+':8080; }',
                          'proxy_ssl_server_name on;', 'proxy_ssl_name '+domain+';', 'proxy_ssl_verify on;',
                          'proxy_ssl_trusted_certificate /etc/ssl/certs/ca-certificates.crt;',
                          'location / { proxy_pass https://'+networks('gateway')[0][1]+':443; }'])
        else:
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


def main():
    os.umask(0o077)
    ROOT.mkdir(mode=0o700,exist_ok=True)
    require(ROOT.stat().st_uid==0 and not ROOT.is_symlink() and ROOT.stat().st_mode&0o077==0,'Unsafe owner directory')
    with (ROOT/'.deployment.lock').open('a') as lock, tempfile.TemporaryDirectory() as tmp:
        fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        public=host()
        req=receive(sys.stdin.buffer,Path(tmp))
        settings(req)
        print('Ubuntu packages and private bridges',flush=True)
        install()
        images=build(req,Path(tmp))
        print('Provisioning databases',flush=True)
        run('/usr/bin/python3','-I','-',data=base64.b64decode(req['db'],validate=True))
        req['attempt']=secrets.token_hex(16)
        try:
            for name in ORDER:
                if name not in images:
                    continue
                print('Starting',name,flush=True)
                if req['sources'].get(name,{}).get('dockerfile') in ('@celestia/laravel','@celestia/auth'):
                    launch(name,images[name],public,req,True)
                launch(name,images[name],public,req)
            publish(req,public)
            put(ROOT/'installed.json',json.dumps({'images':images,'sources':req['sources']},indent=2))
        except BaseException:
            subprocess.run(['systemctl','disable','--now','celestia-portal.service'],capture_output=True)
            owned=run('docker','ps','-aq','--filter','label=celestia.bootstrap='+req['attempt'])
            for container in owned.splitlines():
                subprocess.run(['docker','rm','-f',container],capture_output=True)
            raise
        print('Installed. Use https://'+req['sources']['network-portal']['domain']+'/network/control/ through WireGuard.')


if __name__=='__main__':
    try:
        main()
    except Exception as exc:
        sys.exit(str(exc) if type(exc) is RuntimeError else 'Deployment interrupted. Inspect the server privately.')
