"""Install and renew public NovaVerse or dashboard notice TLS on the stock Ubuntu owner."""
import argparse
import getpass
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import time

ROOT=Path('/etc/celestia-owner')
# Only the explicitly selected dashboard bundle defines this module. The
# renewal timer runs that exact bundle, even after the Mac goes offline.
DASHBOARD=globals().get('_dashboard_notice')
PURPOSE='dashboard-tls' if DASHBOARD else 'public-tls'
STATE=ROOT/PURPOSE
EDGE=ROOT/'secrets/edge'
DOMAIN='epicnova.net'
NAME='celestia-dashboard' if DASHBOARD else 'celestia-novaverse'
IMPORT="""
import sys,json,os,runpy,base64,tempfile
os.umask(0o077)
kf=runpy.run_path('/opt/infrastructureboot/owner_runtime.py')
with tempfile.TemporaryDirectory() as d:
    os.environ['KEYFORGE_IMPORT_DIRECTORY']=d
    for name,value in json.load(sys.stdin).items():
        kf['store'](kf['Path'](d)/name,base64.b64decode(value))
    kf['forge']('--keyforge-import','epicnova.net')
"""
TIMER="""[Unit]
Description=Renew NovaVerse public HTTPS
[Timer]
OnCalendar=*-*-* 02,14:00:00
RandomizedDelaySec=1h
Persistent=true
[Install]
WantedBy=timers.target
"""
SERVICE="""[Unit]
Description=Celestia Cloudflare DNS-01 and KeyForge certificate deployment
After=network-online.target docker.service celestia-portal.service
[Service]
Type=oneshot
UMask=0077
TimeoutStartSec=20min
ExecStart=/usr/bin/python3 -IB /etc/celestia-owner/public-tls/renew.py --renew
"""
if DASHBOARD:
    TIMER=TIMER.replace('NovaVerse','dashboard notice')
    SERVICE=SERVICE.replace('/public-tls/','/dashboard-tls/').replace(' and KeyForge',' dashboard')


def put(path,data):
    with tempfile.NamedTemporaryFile(dir=path.parent,delete=False) as out:
        out.write(data)
        out.flush()
        os.fsync(out.fileno())
    os.replace(out.name,path)


def config(text):
    pair='server_name epicnova.net www.epicnova.net;'
    single='server_name epicnova.net;'
    if 'www.epicnova.net' in text.replace(pair,''):
        raise ValueError('Custom www route. Review nginx first.')
    text=text.replace(single,pair)
    block=next((b for b in text.split('\nserver {') if pair in b and 'ssl_certificate ' in b),'')
    listen=re.search(r'listen ([0-9.]+):443 ssl;',block)
    if not listen or text.count(pair)!=2 or 'proxy_pass http://172.30.240.11:8080;' not in block:
        raise ValueError('Expected stock NovaVerse HTTP and HTTPS routes')
    for ext in ['crt','key']:
        target=str(STATE/('site.'+ext))+';'
        text=text.replace(str(EDGE/('novaverse.'+ext))+';',target)
        if text.count(target)!=1 or target not in block.replace(str(EDGE/'novaverse.'),str(STATE/'site.')):
            raise ValueError('Unexpected NovaVerse TLS paths')
    # Both names are explicitly allowed. Keep other host guards intact.
    guard='if ($host != epicnova.net) { return 421; }'
    return text.replace(guard,'if ($host !~ ^(www[.])?epicnova[.]net$) { return 421; }'),listen[1]


def run(*args,**kwargs):
    subprocess.run(args,check=True,**kwargs)


def deploy(cert,key):
    path=ROOT/'nginx.conf'
    original=path.read_bytes()
    updated,ip=config(original.decode())
    files={STATE/'site.crt':cert,STATE/'site.key':key,path:updated.encode()}
    previous={p:p.read_bytes() if p.exists() else None for p in files}
    def reload():
        run('nginx','-t','-q','-c',path)
        run('systemctl','kill','--kill-who=main','--signal=HUP','celestia-portal.service')
    try:
        if files!=previous:
            for p,data in files.items():
                put(p,data)
            reload()
        for host in (DOMAIN,'www.'+DOMAIN):
            for attempt in range(6):
                time.sleep(1)
                probe=subprocess.run(['curl','-q','--noproxy','*','--max-time','10','--resolve',host+':443:'+ip,
                                      '-s','-o','/dev/null','-w','%{http_code}','https://'+host+'/'],stdout=subprocess.PIPE)
                if probe.returncode==0 and probe.stdout[:1] in (b'2',b'3'):
                    break
            else:
                raise RuntimeError('Origin HTTPS probe failed for '+host)
    except BaseException:
        if files!=previous:
            for p,data in previous.items():
                if data is not None:
                    put(p,data)
            reload()
        raise


def issue(email,token):
    import base64
    from cryptography.fernet import Fernet
    wrapping=STATE/'wrap.key'
    vault=STATE/'cloudflare.sealed'
    if not wrapping.exists() and not vault.exists():
        put(wrapping,Fernet.generate_key())
    box=Fernet(wrapping.read_bytes())
    credential=token.encode() if token else box.decrypt(vault.read_bytes())
    with tempfile.TemporaryDirectory(dir='/run') as tmp:
        ini=Path(tmp)/'cloudflare.ini'
        put(ini,b'dns_cloudflare_api_token = '+credential+b'\n')
        args=['certbot','certonly','--non-interactive','--keep-until-expiring','--config-dir',STATE/'acme',
              '--work-dir',STATE/'work','--logs-dir',tmp,'--cert-name',NAME,'--dns-cloudflare',
              '--dns-cloudflare-credentials',ini,'--dns-cloudflare-propagation-seconds','60']
        args.extend(['-d',DASHBOARD.HOST] if DASHBOARD else ['-d',DOMAIN,'-d','www.'+DOMAIN])
        if email:
            args.extend(['--email',email,'--agree-tos'])
            print('Validating token and DNS-01 with staging first. Allow several minutes.',flush=True)
            run(*args,'--dry-run',stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
        print('Checking Let’s Encrypt production certificate.',flush=True)
        run(*args,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
    live=STATE/'acme/live'/NAME
    cert=(live/'fullchain.pem').read_bytes()
    key=(live/'privkey.pem').read_bytes()
    if DASHBOARD:
        # A separate public lineage must never replace the portal's KeyForge identity.
        DASHBOARD.deploy(ROOT,cert,key,put,run)
        if token:
            put(vault,box.encrypt(credential))
        return
    if token or not (STATE/'site.crt').exists() or (STATE/'site.crt').read_bytes()!=cert:
        image=json.loads((ROOT/'installed.json').read_bytes())['images']['celestia']
        if not re.fullmatch('sha256:[a-f0-9]{64}',image):
            raise ValueError('Expected pinned owner image')
        print('Importing public certificate into KeyForge.',flush=True)
        run('docker','run','--rm','-i','--network','none','--read-only','--cap-drop','ALL',
            '--security-opt','no-new-privileges','--user','10001:10001','--tmpfs','/tmp:rw,noexec,nosuid,nodev,mode=1777',
            '-e','CELESTIA_RUNTIME_ROOT=/tmp/runtime','-e','CELESTIA_LOG_DIRECTORY=/tmp/logs',
            '--mount','type=bind,src='+str(ROOT/'native')+',dst=/bootstrap','--entrypoint','python3',
            image,'-IB','-c',IMPORT,input=json.dumps({n:base64.b64encode(v).decode() for n,v in
            [('fullchain.pem',cert),('privkey.pem',key)]}).encode())
    deploy(cert,key)
    if token:
        put(vault,box.encrypt(credential))


def server(payload=None):
    import fcntl
    os.umask(0o077)
    with (ROOT/'.deployment.lock').open('a') as lock,(ROOT/'gateway-repair.lock').open('a') as proxy:
        for f in (lock,proxy):
            fcntl.flock(f,fcntl.LOCK_EX)
        if DASHBOARD:
            DASHBOARD.preflight(ROOT)
        else:
            config((ROOT/'nginx.conf').read_text())
        STATE.mkdir(mode=0o700,exist_ok=True)
        if STATE.resolve()!=STATE or STATE.stat().st_uid or STATE.stat().st_mode&0o077:
            raise ValueError('Unsafe public TLS directory')
        if DASHBOARD and payload and 'pair' in payload:
            DASHBOARD.supplied(ROOT,payload['pair'],put,run)
            print('Verified the public dashboard notice. Renew this certificate externally.')
            return
        if payload:
            print('Installing DNS-01 tools on Ubuntu.',flush=True)
            run('apt-get','update','-qq',stdin=subprocess.DEVNULL)
            run('apt-get','install','-y','-qq','certbot','python3-certbot-dns-cloudflare','python3-cryptography',
                stdin=subprocess.DEVNULL,env=dict(os.environ,DEBIAN_FRONTEND='noninteractive'))
        issue(payload['email'],payload['token']) if payload else issue(None,None)
        if payload:
            put(STATE/'renew.py',payload['code'].encode())
            for ext,data in [('service',SERVICE),('timer',TIMER)]:
                put(Path('/etc/systemd/system/celestia-'+PURPOSE+'.'+ext),data.encode())
            run('systemctl','daemon-reload')
            run('systemctl','enable','--now','celestia-'+PURPOSE+'.timer')
            run('systemctl','is-active','--quiet','celestia-'+PURPOSE+'.timer')
        if DASHBOARD:
            print('Verified the public 403 notice at '+DASHBOARD.HOST+'. Keep VPN DNS private.')
            return
        print('Verified origin HTTPS for epicnova.net and www.epicnova.net.')


def bundle(dashboard):
    path=Path(__file__).resolve()
    code=path.read_text()
    if not dashboard:
        return code
    import dashboard_notice
    return dashboard_notice.bundle()+code


def client():
    import owner
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('workspace',nargs='?',type=Path,default=Path.home()/'.celestia-owner')
    parser.add_argument('--dashboard',action='store_true',
                        help='issue a separate public TLS certificate for the static VPN notice only')
    parser.add_argument('--certificate-files',action='store_true',
                        help='with --dashboard, use an externally renewed dashboard-notice.crt and .key')
    args=parser.parse_args()
    workspace=args.workspace.expanduser().resolve()
    cfg=json.loads(owner.private(workspace,'owner.json'))
    pin=workspace/Path(cfg.get('host_key') or 'host.pub').expanduser()
    identity=Path(cfg['identity']).expanduser()
    if not identity.is_absolute():
        sys.exit('Check the absolute path of the owner SSH identity.')
    command="""sudo -n /usr/bin/python3 -IB -c 'import json,sys; p=json.load(sys.stdin); exec(p["code"],{"__name__":"remote","payload":p})'"""
    if args.certificate_files:
        import base64
        import dashboard_notice
        if not args.dashboard:
            parser.error('--certificate-files requires --dashboard')
        pair={ext:base64.b64encode(owner.private(workspace,'secrets/'+name)).decode()
              for ext,name in dashboard_notice.INPUTS.items()}
        with owner.bootstrap.owner_connection(identity,pin) as ssh:
            run(*ssh,command,input=json.dumps(dict(pair=pair,code=bundle(True))).encode(),env=owner.bootstrap.fido_env())
        return
    email=input('Let’s Encrypt contact email: ').strip()
    if not re.fullmatch(r'[^@\s-][^@\s]*@[^@\s]+[.][^@\s]+',email):
        sys.exit('Invalid email')
    names='dashboard.network.epicnova.net (public VPN notice)' if args.dashboard else 'epicnova.net + www'
    if input('Accept https://letsencrypt.org/repository/ terms and issue for '+names+'? [y/N] ').lower()!='y':
        return
    print('Checking owner key, WireGuard and SSH before requesting the Cloudflare token.')
    with owner.bootstrap.owner_connection(identity,pin) as ssh:
        run(*ssh,'sudo -n /usr/bin/test -f /etc/celestia-owner/nginx.conf',
            stdin=subprocess.DEVNULL,env=owner.bootstrap.fido_env())
        import warnings
        with warnings.catch_warnings():
            warnings.simplefilter('error',getpass.GetPassWarning)
            token=getpass.getpass('Cloudflare DNS edit API token (hidden): ').strip()
        if not re.fullmatch('[A-Za-z0-9_-]{20,256}',token):
            sys.exit('Invalid API token format')
        code=bundle(args.dashboard)
        run(*ssh,command,input=json.dumps(dict(email=email,token=token,code=code)).encode(),env=owner.bootstrap.fido_env())


if __name__=='remote':
    server(globals()['payload'])
elif __name__=='__main__':
    if sys.argv[1:]==['--renew'] and os.geteuid()==0:
        server()
    else:
        import owner
        try:
            client()
        except owner.bootstrap.PivReadError as error:
            sys.exit(str(error)+' No token sent. Close smart-card apps, reconnect the key and run ykman piv info.')
        except owner.bootstrap.Invalid as error:
            sys.exit(str(error))
        except subprocess.CalledProcessError as error:
            sys.exit(f'Owner connection or TLS setup failed (exit {error.returncode}). Check the last step above.')
