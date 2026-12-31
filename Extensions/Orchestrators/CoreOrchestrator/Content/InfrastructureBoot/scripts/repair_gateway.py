"""Owner-only repair. Sent over pinned SSH by repair_portal.py --repair-gateway."""
import fcntl
import os
from pathlib import Path
import subprocess
import tempfile
import time

CONFIG = Path('/etc/celestia-owner/nginx.conf')
DIRECTIVE = 'proxy_ssl_protocols TLSv1.3;'
MARKER = 'proxy_ssl_server_name on;'
PROBE = """
const target=process.env.EPIC_NOVA_CONTROL_ORIGIN;
if(!target || !target.startsWith('https://') || new URL(target).origin!==target) process.exit(2);
fetch(target+'/gateway/v1/status',{signal:AbortSignal.timeout(6000),redirect:'error'})
.then(async r=>{
  if(r.status!==200) return console.log(r.status);
  const data=await r.json();
  console.log(data.status==='ready' && data.version===1 ? 'ready' : 'unexpected');
}).catch(()=>console.log('transport'));
"""


def updated(text):
    if (text.count(MARKER) != 1 or 'proxy_ssl_verify on;' not in text or
            'location / { proxy_pass https://172.30.240.17:443; }' not in text):
        raise SystemExit('Unrecognized owner gateway configuration. No changes made.')
    if 'proxy_ssl_protocols' in text:
        if text.count('proxy_ssl_protocols') == 1 and DIRECTIVE+'\n'+MARKER in text:
            return text
        raise SystemExit('Custom upstream TLS policy detected. No changes made.')
    return text.replace(MARKER, DIRECTIVE+'\n'+MARKER)


def probe():
    result = subprocess.run(['docker','exec','cn-owner-network-portal','node','-e',PROBE],
                            capture_output=True, timeout=12)
    status = result.stdout.strip().decode('ascii','replace')
    if result.returncode or status not in ('ready','unexpected','transport') and not (
            len(status)==3 and status.isdecimal()):
        return 'probe-failed'
    return status


def reload_proxy():
    subprocess.run(['systemctl','kill','--kill-who=main','--signal=HUP','celestia-portal.service'],
                   check=True, timeout=12)


def check(path):
    subprocess.run(['/usr/sbin/nginx','-t','-q','-c',str(path)],check=True,timeout=12)


def repair(path):
    original = path.read_text()
    candidate = updated(original)
    before = probe()
    print('Portal → Rust gateway before:',before,flush=True)
    if before == 'ready':
        print('Gateway already reachable. No change needed.')
        return
    if candidate == original or before != '502':
        raise SystemExit('No matching upstream TLS failure. Configuration unchanged.')
    backup = path.with_suffix('.conf.before-gateway-tls13')
    if backup.exists():
        raise SystemExit('Previous backup exists. Configuration unchanged.')
    with tempfile.NamedTemporaryFile(dir=path.parent,mode='w',delete=False) as out:
        out.write(candidate)
        tmp = Path(out.name)
    try:
        check(tmp)
        if path.read_text()!=original:
            raise SystemExit('Configuration changed during check.')
        os.link(path,backup)
        os.replace(tmp,path)
    finally:
        tmp.unlink(missing_ok=True)
    success=False
    try:
        reload_proxy()
        for _ in range(6):
            time.sleep(1)
            after=probe()
            if after=='ready':
                success=True
                print('Portal → Rust gateway after: ready (HTTP 200)')
                return
        raise SystemExit('Gateway after reload: '+after)
    finally:
        if not success:
            os.replace(backup,path)
            reload_proxy()
            print('Restored previous proxy configuration.')


if __name__ == '__main__':
    if os.geteuid()!=0 or CONFIG.resolve(strict=True)!=CONFIG or CONFIG.stat().st_uid!=0:
        raise SystemExit('Expected the root-owned owner proxy configuration.')
    with (CONFIG.parent/'gateway-repair.lock').open('a') as lock:
        fcntl.flock(lock,fcntl.LOCK_EX)
        repair(CONFIG)
    # Verify both remaining TLS hops without an operator token or an inventory request.
    tls_check = """
import os, socket, ssl, json, pathlib
if os.getenv('GATEWAY_MESH_CONTROL_URL'):
    host,port='celestia',19444
    ctx=ssl.create_default_context(cafile=os.environ['GATEWAY_MESH_CA_FILE'])
    ctx.load_cert_chain(os.environ['GATEWAY_MESH_CERT_FILE'], os.environ['GATEWAY_MESH_KEY_FILE'])
else:
    from urllib.parse import urlsplit
    host=urlsplit(json.loads(pathlib.Path('/state/dashboard/control.json').read_bytes())['auth_origin']).hostname
    port=443
    ctx=ssl.create_default_context()
ctx.minimum_version=ssl.TLSVersion.TLSv1_3
with socket.create_connection((host,port),timeout=5) as raw:
    with ctx.wrap_socket(raw,server_hostname=host) as sock:
        assert sock.version()=='TLSv1.3'
"""
    for service, label in [('gateway','Gateway → Primary'), ('celestia','Primary → Auth API')]:
        try:
            result = subprocess.run(['docker','exec','cn-owner-'+service,'python3','-IB','-c',tls_check],
                                    capture_output=True,timeout=12)
            print(label, 'TLS OK' if result.returncode==0 else 'TLS check failed')
        except subprocess.TimeoutExpired:
            print(label, 'TLS timeout')
