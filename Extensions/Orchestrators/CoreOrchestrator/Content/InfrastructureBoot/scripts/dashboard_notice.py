"""Install the public Rust Gateway dashboard response on one stock owner socket."""
import base64
import http.client
import ipaddress
import json
import os
from pathlib import Path
import re
import socket
import ssl
import subprocess
import tempfile
import time

HOST = 'dashboard.network.epicnova.net'
PUBLIC = Path('/var/lib/celestia-dashboard-notice')
TLS = Path('/etc/celestia-owner/dashboard-tls')
HTML = b''  # cloudflare_tls.py embeds the reviewed Rust export into the renewal script.
INPUTS = {ext: 'edge/dashboard-notice.' + ext for ext in ('crt', 'key')}
PRIVATE = """server {
listen 10.77.240.1:443 ssl;
server_name dashboard.network.epicnova.net;
ssl_certificate /etc/celestia-owner/secrets/edge/network-portal.crt;
ssl_certificate_key /etc/celestia-owner/secrets/edge/network-portal.key;
ssl_protocols TLSv1.2 TLSv1.3;
if ($host != dashboard.network.epicnova.net) { return 421; }
allow 10.77.240.2;
deny all;
location = / { return 302 /network/control/; }
location / { proxy_pass http://172.30.242.10:4321; }
}
"""


def bundle():
    here = Path(__file__).resolve()
    page = (here.parent/'owner/dashboard.html').read_bytes()
    return ('import types\n_dashboard_notice=types.ModuleType("dashboard_notice")\n'
            f'exec({here.read_bytes()!r},_dashboard_notice.__dict__)\n_dashboard_notice.HTML={page!r}\n')


def collect(request, settings):
    """Reserve public certificate files only for an explicitly opted-in fresh install."""
    enabled = settings.get('dashboard_notice', False)
    if type(enabled) is not bool:
        raise ValueError('Use a boolean dashboard_notice setting.')
    if not enabled:
        for name in INPUTS.values():
            request['files'].pop(name, None)
        return
    src = request['sources']['network-portal']
    if (src.get('domain') != HOST or src.get('port') != '4321'
            or not set(INPUTS.values()).issubset(request['files'])):
        raise ValueError('Public dashboard notice needs the stock private portal and a separate public certificate pair.')
    request['public_dashboard'] = {ext: request['files'].pop(name) for ext, name in INPUTS.items()}


def block(ip):
    # deny runs in the access phase AFTER limit_req. A rewrite-phase "return 403"
    # would silently bypass both budgets. The named location has no upstream.
    return f"""limit_req_zone $binary_remote_addr zone=dashboard_peer:1m rate=3r/s;
limit_req_zone $server_name zone=dashboard_all:1m rate=30r/s;
map $status $dashboard_error {{ default ""; 403 vpn_profile_required; 429 rate_limited; }}
map $status $dashboard_wait {{ default ""; 429 1; }}
server {{
listen {ip}:443 ssl;
server_name {HOST};
ssl_certificate {TLS}/site.crt;
ssl_certificate_key {TLS}/site.key;
ssl_protocols TLSv1.2 TLSv1.3;
if ($ssl_server_name != {HOST}) {{ return 421; }}
if ($host != {HOST}) {{ return 421; }}
access_log off;
error_log /dev/null;
client_max_body_size 8k;
limit_req_status 429;
add_header Cache-Control "private, no-store" always;
add_header Referrer-Policy no-referrer always;
add_header X-Content-Type-Options nosniff always;
add_header X-Request-ID $request_id always;
add_header X-Nova-Error $dashboard_error always;
add_header Retry-After $dashboard_wait always;
add_header Content-Security-Policy "default-src 'none'; style-src 'unsafe-inline'; font-src data:; img-src data:; frame-ancestors 'none'; base-uri 'none'; form-action 'none'" always;
location / {{
    limit_req zone=dashboard_peer burst=6 nodelay;
    limit_req zone=dashboard_all burst=60 nodelay;
    deny all;
    error_page 403 =403 @dashboard_notice;
}}
location @dashboard_notice {{
    root {PUBLIC};
    types {{ text/html html; }}
    charset utf-8;
    etag off;
    if_modified_since off;
    max_ranges 0;
    try_files /notice.html =404;
}}
}}
"""


def config(text):
    sockets = re.findall(r'listen ([0-9.]+):443 ssl default_server;', text)
    if len(sockets) != 2 or sockets[1] != '10.77.240.1':
        raise ValueError('Expected the public and owner VPN sockets.')
    ip = str(ipaddress.IPv4Address(sockets[0]))
    notice = block(ip)
    existing = text.count(notice)
    baseline = text.replace(notice, '')
    direct = PRIVATE.replace('allow 10.77.240.2;', 'allow 10.77.241.0/24;\nallow 10.77.240.2;')
    if (existing > 1 or not baseline.endswith('\n}\n') or ip.startswith('10.77.')
            or baseline.count(PRIVATE) + baseline.count(direct) != 1
            or baseline.lower().count(HOST) != 2 or baseline.count('172.30.242.10:4321') != 1
            or re.search(r'dashboard_(?:peer|all|notice)|real_ip_header|set_real_ip_from|proxy_protocol', baseline)):
        raise ValueError('Review the custom dashboard or source address policy.')
    return (text if existing else text[:-2] + notice + '}\n'), ip


def verify(ip, cert, port=443):
    # Validate a normal browser request and a private-looking path. Ignore DNS,
    # cookies and proxies. Wait for the new leaf certificate after a HUP.
    context = ssl.create_default_context(cafile='/etc/ssl/certs/ca-certificates.crt')
    end = '-----END CERTIFICATE-----'
    expected = ssl.PEM_cert_to_DER_cert(cert.decode('ascii').partition(end)[0] + end)
    for path in ('/', '/network/control/'):
        for _ in range(8):
            conn = http.client.HTTPSConnection(HOST, port, context=context, timeout=8)
            try:
                with socket.create_connection((ip, port), timeout=8) as raw:
                    conn.sock = context.wrap_socket(raw, server_hostname=HOST)
                    leaf = conn.sock.getpeercert(binary_form=True)
                    conn.request('GET', path, headers={'Accept': 'text/html'})
                    with conn.getresponse() as reply:
                        if (leaf == expected and reply.status == 403
                                and reply.getheader('X-Nova-Error') == 'vpn_profile_required'
                                and reply.read(65537) == HTML):
                            break
            except (OSError, http.client.HTTPException):
                pass
            finally:
                conn.close()
            time.sleep(1)
        else:
            raise RuntimeError('Public dashboard TLS or response verification failed.')


def preflight(root):
    for path in (root, root/'installed.json', root/'nginx.conf'):
        info = path.lstat()
        if path.resolve(strict=True) != path or info.st_uid or info.st_mode & 0o077:
            raise ValueError('Unsafe owner configuration.')
    source = json.loads((root/'installed.json').read_bytes())['sources']['network-portal']
    if source.get('domain') != HOST or source.get('port') != '4321':
        raise ValueError('Unexpected owner portal.')
    _, ip = config((root/'nginx.conf').read_text())
    if not ipaddress.IPv4Address(ip).is_global:
        raise ValueError('Expected a public IPv4 listener.')


def supplied(root, pair, put, run):
    """Validate an externally renewed chain using only Ubuntu public trust."""
    TLS.mkdir(mode=0o700, exist_ok=True)
    if (TLS.resolve() != TLS or TLS.stat().st_uid or TLS.stat().st_mode & 0o077
            or (TLS/'renew.py').exists() or (TLS/'cloudflare.sealed').exists()):
        raise ValueError('Check the dashboard TLS directory and its existing Cloudflare renewal policy.')
    cert, key = (base64.b64decode(pair[ext], validate=True) for ext in ('crt', 'key'))
    with tempfile.TemporaryDirectory(dir=TLS) as tmp:
        chain = Path(tmp)/'chain.pem'
        secret = Path(tmp)/'key.pem'
        put(chain, cert)
        put(secret, key)

        def openssl(*args):
            return subprocess.check_output(['openssl', *args], stderr=subprocess.DEVNULL,
                                           stdin=subprocess.DEVNULL, timeout=15)
        openssl('verify', '-verify_hostname', HOST, '-purpose', 'sslserver', '-CAfile',
                '/etc/ssl/certs/ca-certificates.crt', '-untrusted', chain, chain)
        openssl('x509', '-in', chain, '-noout', '-checkend', '86400')
        public = openssl('pkey', '-in', secret, '-passin', 'pass:', '-pubout')
        if (public != openssl('x509', '-in', chain, '-noout', '-pubkey')
                or public == openssl('x509', '-in', root/'secrets/edge/network-portal.crt', '-noout', '-pubkey')):
            raise ValueError('Expected a matching public dashboard key distinct from the private portal.')
    deploy(root, cert, key, put, run)


def deploy(root, cert, key, put, run):
    path = root/'nginx.conf'
    original = path.read_bytes()
    text, ip = config(original.decode())
    if not (b'Betriebsnetz' in HTML and b'WireGuard' in HTML and b'href=' not in HTML
            and b'<script' not in HTML and len(HTML) < 65536):
        raise ValueError('Check the Rust dashboard export.')
    # Only the public HTML goes into the worker-readable directory. Never
    # relax permissions on the owner configuration, ACME data or TLS key.
    PUBLIC.mkdir(exist_ok=True)
    if (PUBLIC.resolve(strict=True) != PUBLIC or PUBLIC.stat().st_uid or PUBLIC.stat().st_mode & 0o022
            or any(p.name != 'notice.html' or p.is_symlink() or not p.is_file()
                   or p.stat().st_uid or p.stat().st_nlink != 1 for p in PUBLIC.iterdir())):
        raise ValueError('Unexpected public notice directory.')
    PUBLIC.chmod(0o755)
    page = PUBLIC/'notice.html'
    files = {TLS/'site.crt': cert, TLS/'site.key': key, page: HTML, path: text.encode()}
    previous = {p: p.read_bytes() if p.exists() else None for p in files}

    def write(p, data):
        if data is None:
            p.unlink(missing_ok=True)
        elif p == page:
            with tempfile.NamedTemporaryFile(dir=PUBLIC, delete=False) as tmp:
                try:
                    tmp.write(data)
                    tmp.flush()
                    os.fchmod(tmp.fileno(), 0o644)
                    os.fsync(tmp.fileno())
                    os.replace(tmp.name, p)
                finally:
                    Path(tmp.name).unlink(missing_ok=True)
        else:
            put(p, data)

    def reload():
        run('nginx', '-t', '-q', '-c', path)
        run('systemctl', 'kill', '--kill-who=main', '--signal=HUP', 'celestia-portal.service')

    try:
        if files != previous:
            for p, data in files.items():
                write(p, data)
            reload()
        verify(ip, cert)
    except BaseException:
        if files != previous:
            for p, data in previous.items():
                write(p, data)
            reload()
        raise
