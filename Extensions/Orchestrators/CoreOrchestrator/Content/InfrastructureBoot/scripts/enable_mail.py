"""Install the private owner Stalwart HTTPS virtual host over pinned SSH."""
import argparse
import fcntl
import json
import os
from pathlib import Path
import re
import socket
import stat
import subprocess
import sys
import tempfile
import time

ROOT=Path('/etc/celestia-owner')
HOST='mlsrv1.epicnova.net'
VPN='10.77.240.1'
EDGE=ROOT/'secrets/edge'
BLOCK=f"""server {{
listen {VPN}:443 ssl;
server_name {HOST};
ssl_certificate {EDGE}/mail-admin.crt;
ssl_certificate_key {EDGE}/mail-admin.key;
ssl_protocols TLSv1.2 TLSv1.3;
if ($ssl_server_name != {HOST}) {{ return 421; }}
if ($host != {HOST}) {{ return 421; }}
allow 10.77.240.2;
deny all;
location / {{
    proxy_buffering off;
    proxy_pass http://172.30.240.14:8080;
}}
}}
"""
ISSUE="""
import os,runpy
os.umask(0o077)
kf=runpy.run_path('/opt/infrastructureboot/owner_runtime.py')
folder=kf['ROOT']/'edge'
folder.mkdir(mode=0o700,exist_ok=True)
cert=kf['issue']('mlsrv1.epicnova.net')
for ext,file in [('crt','fullchain.pem'),('key','privkey.pem')]:
    kf['store'](folder/('mail-admin.'+ext),(cert/file).read_bytes())
"""


def configured(text):
    if BLOCK in text:
        return text
    if (HOST in text or not text.endswith('\n}\n') or
            'listen 10.77.240.1:443 ssl default_server;' not in text or
            'allow 10.77.240.2;' not in text):
        raise ValueError('Check custom proxy configuration')
    return text[:-2]+BLOCK+'}\n'


def put(path,data):
    with tempfile.NamedTemporaryFile(dir=path.parent,delete=False) as out:
        out.write(data)
        out.flush()
        os.fsync(out.fileno())
    os.replace(out.name,path)


def run(*args,timeout=30):
    return subprocess.check_output(args,timeout=timeout).decode().strip()


def configure_mac():
    if sys.platform!='darwin':
        sys.exit('Run --configure-mac on your Mac.')
    entries=set()
    for line in Path('/etc/hosts').read_text().splitlines():
        fields=line.partition('#')[0].lower().split()
        if HOST in [item.rstrip('.') for item in fields[1:]]:
            entries.add(fields[0])
    if entries and entries!={VPN}:
        sys.exit('Conflicting /etc/hosts entry for '+HOST+'. Review it manually. No changes made.')
    if not entries:
        print('This routes all traffic for '+HOST+' on this Mac to '+VPN+
              ', including IMAP and SMTP. Remove the Celestia Mail line in /etc/hosts to undo.')
        if input('Append this private mapping to /etc/hosts? [y/N] ').strip().lower()!='y':
            return False
        subprocess.run(['/usr/bin/sudo','/usr/bin/tee','-a','/etc/hosts'],
                       input=('\n'+VPN+' '+HOST+' # Celestia Mail\n').encode(),
                       stdout=subprocess.DEVNULL,check=True)
    subprocess.run(['/usr/bin/sudo','/usr/bin/dscacheutil','-flushcache'],check=True)
    return check_client()


def check_client(configure=False):
    """Check only the private address, even when public DNS points elsewhere."""
    try:
        addresses={item[4][0] for item in socket.getaddrinfo(HOST,443,type=socket.SOCK_STREAM)}
    except socket.gaierror:
        addresses=set()
    mapped=addresses=={VPN}
    print('Mac DNS:', 'private address OK' if mapped else 'missing or conflicting private mapping')
    if not mapped:
        print('Set one private DNS or /etc/hosts entry on this Mac:',VPN,HOST)
    try:
        result=run('/usr/bin/curl','-q','--noproxy','*','--connect-timeout','4','--max-time','20',
                   '--resolve',HOST+':443:'+VPN,'-sS','-o','/dev/null','-w','%{http_code} %{content_type}',
                   'https://'+HOST+'/admin/')
    except subprocess.CalledProcessError as error:
        print('Private HTTPS:',{
            7:'Connection refused. Check the VPN and nginx listener.',
            28:'Timeout. Check the WireGuard route to '+VPN+' and server reachability.',
            35:'TLS handshake failed. Check the nginx listener.',
            60:'Certificate rejected. Check KeyForge root trust and mail listener setup.'
        }.get(error.returncode,'curl error '+str(error.returncode)))
        return False
    status=result.split()[0]
    print('Private HTTPS: HTTP',status)
    if result.lower().startswith('200 text/html'):
        if not mapped and configure:
            return configure_mac()
        print('Stalwart web UI responded over the VPN.' if mapped else
              'The web UI works by private address. Fix local DNS before opening the browser.')
        return mapped
    print({'403':'Check that the WireGuard peer uses 10.77.240.2.',
           '421':'The mail virtual host is missing or the hostname does not match.',
           '502':'Check cn-owner-stalwart and its HTTP listener on port 8080.',
           '504':'Stalwart timed out. Check the server and its web UI bundle download.'
           }.get(status,'Check the Stalwart admin bundle. Expected HTTP 200 and HTML.'))
    return False


def valid_domain(value):
    return isinstance(value, str) and len(value)<=144 and bool(re.fullmatch(
        r'(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}',value))


def update_domains(name, remove):
    """Edit only supplemental owner approvals. Never touch the live registry."""
    if not valid_domain(name) or type(remove) is not bool:
        raise ValueError('Use a lowercase, fully-qualified mail domain.')
    folder=ROOT/'mail-setup'
    for parent in (ROOT,folder):
        info=parent.lstat()
        if (parent.resolve(strict=True)!=parent or not stat.S_ISDIR(info.st_mode)
                or info.st_uid!=os.geteuid() or stat.S_IMODE(info.st_mode)!=0o700):
            raise ValueError('Expected private owner mail configuration')
    marker=ROOT/'installed.json'
    if marker.is_symlink() or not marker.is_file():
        raise ValueError('Check the existing owner installation.')
    path=folder/'domains.json'
    values=[]
    if os.path.lexists(path):
        with os.fdopen(os.open(path,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK),'rb') as current:
            info=os.fstat(current.fileno())
            if (not stat.S_ISREG(info.st_mode) or info.st_nlink!=1 or info.st_uid!=os.geteuid()
                    or stat.S_IMODE(info.st_mode)!=0o600 or not 0<info.st_size<=8192):
                raise ValueError('Check private mail domain approvals')
            values=json.loads(current.read(8193))
        if (not isinstance(values,list) or not all(map(valid_domain,values))
                or len(values)>32 or len(set(values))!=len(values)):
            raise ValueError('Check existing mail domain approvals')
    approved=set(values)
    if remove:
        approved.discard(name)
    else:
        approved.add(name)
    if len(approved)>32:
        raise ValueError('At most 32 additional mail domains are supported.')
    if set(values)!=approved:
        put(path,(json.dumps(sorted(approved))+'\n').encode())
    print('Supplemental mail approvals updated. Plan approvals, Stalwart and DNS unchanged. Refresh Mail.')


def enable():
    path=ROOT/'nginx.conf'
    if path.resolve(strict=True)!=path or path.stat().st_uid!=0 or EDGE.resolve(strict=True)!=EDGE:
        raise ValueError('Unexpected owner layout')
    old=path.read_text()
    candidate=configured(old)
    marker=json.loads((ROOT/'installed.json').read_bytes())
    image=marker['images']['celestia']
    if (not re.fullmatch('sha256:[a-f0-9]{64}',image) or marker['sources']['auth-api']['domain']!='auth.api.epicnova.net'
        or run('docker','inspect','--format','{{.Image}}','cn-owner-celestia')!=image or
        run('docker','inspect','--format','{{(index .NetworkSettings.Networks "cn-data").IPAddress}}','cn-owner-stalwart')!='172.30.240.14'):
        raise ValueError('Expected stock Epic Nova owner containers')
    print('Checking Stalwart health on the private Docker bridge.',flush=True)
    run('curl','--noproxy','*','--max-time','6','-fsS','-o','/dev/null','http://172.30.240.14:8080/healthz/live')
    print('Checking /admin/ and the Stalwart web UI bundle.',flush=True)
    admin=run('curl','--noproxy','*','--max-time','45','-fsS','-H','Host: '+HOST,
              '-H','X-Forwarded-Proto: https','-o','/dev/null','-w','%{http_code} %{content_type}',
              'http://172.30.240.14:8080/admin/',timeout=50)
    if not admin.lower().startswith('200 text/html'):
        raise RuntimeError('Stalwart web admin unavailable. Check its webui bundle and egress.')
    ca=ROOT/'trust/keyforge.crt'
    cert=EDGE/'mail-admin.crt'
    key=EDGE/'mail-admin.key'
    if old!=candidate:
        if cert.exists() or key.exists():
            raise ValueError('Existing mail certificate requires review')
        print('Issuing the mail certificate using KeyForge.',flush=True)
        run('docker','run','--rm','--network','none','--read-only','--cap-drop','ALL',
            '--security-opt','no-new-privileges','--user','10001:10001','--tmpfs','/tmp:rw,noexec,nosuid,nodev,mode=1777',
            '-e','CELESTIA_RUNTIME_ROOT=/tmp/runtime','-e','CELESTIA_LOG_DIRECTORY=/tmp/logs',
            '--mount','type=bind,src='+str(ROOT/'native')+',dst=/bootstrap','--entrypoint','python3',
            image,'-IB','-c',ISSUE,timeout=120)
        for dest in (cert,key):
            src=ROOT/'native/edge'/dest.name
            if src.resolve(strict=True)!=src or not src.is_file() or src.stat().st_size>65536:
                raise ValueError('Unexpected KeyForge output')
        for dest in (cert,key):
            put(dest,(ROOT/'native/edge'/dest.name).read_bytes())
    def reload():
        run('/usr/sbin/nginx','-t','-q','-c',path)
        run('systemctl','kill','--kill-who=main','--signal=HUP','celestia-portal.service')
    try:
        run('openssl','verify','-CAfile',ca,'-purpose','sslserver','-verify_hostname',HOST,cert)
        if candidate!=old:
            put(path,candidate.encode())
            reload()
        for attempt in range(10):
            time.sleep(1)
            try:
                status=run('curl','--noproxy','*','--connect-timeout','3','--max-time','10','--cacert',ca,
                           '--resolve',HOST+':443:'+VPN,'-s','-o','/dev/null','-w','%{http_code}','https://'+HOST+'/admin/')
                # The host itself has source .1. Only the Mac at .2 should pass nginx.
                if status=='403':
                    break
            except subprocess.CalledProcessError:
                pass
        else:
            raise RuntimeError('Private TLS or source restriction check failed')
    except BaseException:
        if old!=candidate:
            put(path,old.encode())
            reload()
            cert.unlink(missing_ok=True)
            key.unlink(missing_ok=True)
        raise
    print('VPN listener verified. Add the Mac private DNS mapping: 10.77.240.1 mlsrv1.epicnova.net')


if __name__=='__main__' and sys.argv[1:]==['--remote'] and os.geteuid()==0:
    with (ROOT/'.deployment.lock').open('a') as lock, (ROOT/'gateway-repair.lock').open('a') as proxy:
        for f in (lock,proxy):
            fcntl.flock(f,fcntl.LOCK_EX|fcntl.LOCK_NB)
        change=globals().get('mail_change')
        if change is None:
            enable()
        else:
            update_domains(*change)
elif __name__=='__main__':
    import owner
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('workspace',nargs='?',type=Path,default=Path.home()/'.celestia-owner')
    actions=parser.add_mutually_exclusive_group()
    actions.add_argument('--configure-mac',action='store_true',help='Check VPN HTTPS and offer to append the private Mac hosts mapping')
    actions.add_argument('--check',action='store_true',help='Test DNS, VPN and HTTPS from the Mac without SSH or changes')
    actions.add_argument('--allow-domain',metavar='DOMAIN',help='Approve an additional managed mail domain in the portal')
    actions.add_argument('--remove-domain',metavar='DOMAIN',help='Remove a supplemental approval without deleting any mail')
    args=parser.parse_args()
    domain=args.allow_domain if args.allow_domain is not None else args.remove_domain
    if domain is not None and not valid_domain(domain):
        parser.error('Use a lowercase, fully-qualified mail domain.')
    change=(domain,args.remove_domain is not None) if domain is not None else None
    remote=('mail_change='+repr(change)+'\n').encode()+Path(__file__).read_bytes()
    if args.check or args.configure_mac:
        sys.exit(0 if check_client(args.configure_mac) else 1)
    workspace=args.workspace.expanduser().resolve()
    cfg=json.loads(owner.private(workspace,'owner.json'))
    pin=workspace/Path(cfg.get('host_key') or 'host.pub').expanduser()
    identity=Path(cfg['identity']).expanduser()
    if not identity.is_absolute():
        sys.exit('Check the owner identity')
    with owner.bootstrap.owner_connection(identity,pin) as ssh:
        subprocess.run([*ssh,'sudo -n /usr/bin/python3 -IB - --remote'],input=remote,
                       env=owner.bootstrap.fido_env(),check=True)
