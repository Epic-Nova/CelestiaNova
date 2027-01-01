import base64
import contextlib
import json
import os
from pathlib import Path
import socket
import ssl
import subprocess
import tempfile
import time
import unittest
from unittest.mock import Mock, patch

import cloudflare_tls as tls
import dashboard_notice as notice
import enable_mail
import enable_vpn
import owner_receiver

HTML = Path(__file__).with_name('owner').joinpath('dashboard.html').read_bytes()


class Dashboard(unittest.TestCase):
    def setUp(self):
        self.ip = '192.0.2.1'
        self.sources = {
            'network-portal': dict(domain=notice.HOST, port='4321'),
            'auth-api': dict(domain='auth.api.epicnova.net', port='8080'),
            'novaverse': dict(domain='epicnova.net', port='8080'),
        }
        self.base = owner_receiver.proxy_config({'sources': self.sources}, self.ip)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.path = self.root/'nginx.conf'
        self.path.write_text(self.base)
        (self.root/'installed.json').write_text(json.dumps({'sources': self.sources}))
        self.tls = self.root/'dashboard-tls'
        self.tls.mkdir()
        self.public = self.root/'public'
        self.public.mkdir()
        stack = contextlib.ExitStack()
        self.addCleanup(stack.close)
        for key, value in [('TLS', self.tls), ('PUBLIC', self.public), ('HTML', HTML)]:
            stack.enter_context(patch.object(notice, key, value))
        real_stat = Path.stat

        def private(path, *args, **kwargs):
            info = real_stat(path, *args, **kwargs)
            if not path.is_relative_to(self.root):
                return info
            row = list(info)
            row[4] = 0
            return os.stat_result(row)
        stack.enter_context(patch.object(Path, 'stat', private))
        self.tls.chmod(0o700)
        self.public.chmod(0o755)
        self.path.chmod(0o600)
        (self.root/'installed.json').chmod(0o600)

    def test_exact_listener_coexists_with_vpn_mail_and_site(self):
        for text in [self.base, enable_mail.configured(self.base),
                     enable_vpn.proxy(self.base, notice.HOST),
                     tls.config(enable_vpn.proxy(enable_mail.configured(self.base), notice.HOST))[0]]:
            changed, ip = notice.config(text)
            self.assertEqual(ip, self.ip)
            self.assertEqual(notice.config(changed), (changed, ip))
            self.assertEqual(changed.replace(notice.block(ip), '').replace(notice.PROBE, ''), text)
            self.assertEqual(changed.count('proxy_pass http://172.30.242.10:4321;'), 1)
            self.assertNotIn('proxy_pass', notice.block(ip))
            self.assertNotIn('network-portal', notice.block(ip))
        enabled = notice.config(self.base)[0]
        later = enable_mail.configured(enable_vpn.proxy(tls.config(enabled)[0], notice.HOST))
        self.assertEqual(notice.config(later), (later, self.ip))

    def test_custom_security_changes_are_refused(self):
        enabled = notice.config(self.base)[0]
        for text in [self.base.replace('allow 10.77.240.2;', 'allow all;'),
                     self.base.replace('http {', 'http { real_ip_header X-Forwarded-For;'),
                     self.base.replace('http {', 'http { server_name ' + notice.HOST + ';'),
                     self.base.replace('10.77.240.1:443', '127.0.0.1:443'),
                     enabled.replace('rate=3r/s', 'rate=300r/s'),
                     enabled.replace('deny all;', 'allow all;'),
                     enabled.replace('try_files /notice.html =404;', 'proxy_pass http://private;')]:
            with self.assertRaises(ValueError):
                notice.config(text)

    def test_fresh_requires_explicit_opt_in_and_pair(self):
        request = dict(sources=self.sources, files={})
        notice.collect(request, {})
        self.assertNotIn('public_dashboard', request)
        for flag in ('yes', True):
            with self.assertRaises(ValueError):
                notice.collect(request, {'dashboard_notice': flag})
        request['files'] = {name: ext for ext, name in notice.INPUTS.items()}
        notice.collect(request, {'dashboard_notice': True})
        self.assertEqual(request['public_dashboard'], {'crt': 'crt', 'key': 'key'})
        self.assertEqual(request['files'], {})
        compile(notice.bundle()+Path(owner_receiver.__file__).read_text(), 'fresh', 'exec')

    def test_dedicated_bundle_and_renewal(self):
        cfg = {'__name__': 'test'}
        exec(tls.bundle(True), cfg)
        self.assertEqual(cfg['STATE'], Path('/etc/celestia-owner/dashboard-tls'))
        self.assertEqual(cfg['DASHBOARD'].HTML, HTML)
        self.assertIn('dashboard-tls/renew.py --renew', cfg['SERVICE'])
        self.assertNotIn('href=', HTML.decode())
        self.assertIn('Betriebsnetz', HTML.decode())
        self.assertNotIn('_dashboard_notice=types.', tls.bundle(False))
        live = self.tls/'acme/live'/cfg['NAME']
        live.mkdir(parents=True)
        for file in ('fullchain.pem', 'privkey.pem'):
            (live/file).write_bytes(b'placeholder')
        cfg.update(STATE=self.tls, ROOT=self.root, run=Mock())
        token = 'isolated-test-token-secret'
        work = tempfile.TemporaryDirectory
        with patch.object(cfg['DASHBOARD'], 'deploy') as deploy, \
                patch.object(tempfile, 'TemporaryDirectory', side_effect=lambda **kw: work(dir=self.root)):
            cfg['issue']('owner@example.org', token)
            cfg['issue'](None, None)
            self.assertEqual(deploy.call_count, 2)
        self.assertEqual(cfg['run'].call_count, 3)
        self.assertNotIn(token, str(cfg['run'].call_args_list))
        self.assertNotIn(token.encode(), (self.tls/'cloudflare.sealed').read_bytes())
        for call in cfg['run'].call_args_list:
            self.assertEqual(call.args[0], 'certbot')
            self.assertEqual(call.args.count('-d'), 1)
            self.assertIn(notice.HOST, call.args)

    def test_rolls_back_first_install_and_renewal(self):
        run = Mock()
        with patch.object(notice, 'verify', side_effect=RuntimeError), self.assertRaises(RuntimeError):
            notice.deploy(self.root, b'first', b'key', tls.put, run)
        self.assertEqual(self.path.read_text(), self.base)
        self.assertFalse((self.tls/'site.key').exists())
        self.assertFalse((self.public/'notice.html').exists())
        with patch.object(notice, 'verify'):
            notice.deploy(self.root, b'first', b'key', tls.put, run)
            run.reset_mock()
            notice.deploy(self.root, b'first', b'key', tls.put, run)
            run.assert_not_called()
        self.assertEqual((self.public/'notice.html').read_bytes(), notice.waiting_page())
        self.assertEqual((self.public/'notice.html').stat().st_mode & 0o777, 0o644)
        self.assertEqual((self.tls/'site.key').stat().st_mode & 0o777, 0o600)
        with patch.object(notice, 'verify', side_effect=RuntimeError), self.assertRaises(RuntimeError):
            notice.deploy(self.root, b'second', b'secret', tls.put, run)
        self.assertEqual((self.tls/'site.crt').read_bytes(), b'first')
        self.assertEqual((self.tls/'site.key').read_bytes(), b'key')

    def test_external_certificate_must_use_distinct_matching_key(self):
        pair = {k: base64.b64encode(k.encode()).decode() for k in ('crt', 'key')}
        for private, leaf, portal, accepted in [(1, 2, 3, False), (1, 1, 1, False), (1, 1, 2, True)]:
            with patch.object(subprocess, 'check_output', side_effect=[None, None, private, leaf, portal]) as cmd, \
                    patch.object(notice, 'deploy') as deploy:
                try:
                    notice.supplied(self.root, pair, tls.put, Mock())
                except ValueError:
                    self.assertFalse(accepted)
                self.assertEqual(deploy.called, accepted)
                self.assertIn('-verify_hostname', cmd.call_args_list[0].args[0])
                self.assertIn(notice.HOST, cmd.call_args_list[0].args[0])
        (self.tls/'renew.py').touch()
        with self.assertRaises(ValueError):
            notice.supplied(self.root, pair, tls.put, Mock())


class LiveNginx(unittest.TestCase):
    @unittest.skipUnless(os.environ.get('OWNER_TEST_NGINX'), 'needs nginx with TLS and limit_req')
    def test_https_socket_without_upstreams(self):
        nginx = os.environ['OWNER_TEST_NGINX']
        with tempfile.TemporaryDirectory() as work:
            folder = Path(work)
            html = Path(__file__).with_name('owner').joinpath('dashboard.html').read_bytes()
            with patch.object(notice, 'HTML', html):
                html = notice.waiting_page()
            (folder/'notice.html').write_bytes(html)
            subprocess.run(['openssl', 'req', '-x509', '-newkey', 'rsa:2048', '-sha256', '-days', '1',
                            '-nodes', '-subj', '/CN=' + notice.HOST, '-addext', 'subjectAltName=DNS:' + notice.HOST,
                            '-keyout', folder/'site.key', '-out', folder/'site.crt'], check=True, capture_output=True)
            with socket.socket() as sock:
                sock.bind(('127.0.0.1', 0))
                port = sock.getsockname()[1]
            block = notice.block('127.0.0.1').replace(':443 ssl', f':{port} ssl')
            block = block.replace(str(notice.TLS), work).replace(str(notice.PUBLIC), work)
            conf = folder/'test.conf'
            conf.write_text(f"""error_log stderr; pid {work}/nginx.pid; daemon off;
events {{}}
http {{
client_body_temp_path {work}/body;
proxy_temp_path {work}/proxy;
fastcgi_temp_path {work}/fastcgi;
uwsgi_temp_path {work}/uwsgi;
scgi_temp_path {work}/scgi;
{block}
}}
""")
            with subprocess.Popen([nginx, '-c', conf], stdout=subprocess.PIPE, stderr=subprocess.PIPE) as p:
                try:
                    time.sleep(.25)
                    if p.poll() is not None:
                        self.fail(p.stderr.read().decode())
                    tls = ssl.create_default_context(cafile=str(folder/'site.crt'))
                    with patch.object(ssl, 'create_default_context', return_value=tls), patch.object(notice, 'HTML', HTML):
                        notice.verify('127.0.0.1', (folder/'site.crt').read_bytes(), port)

                    def ask(uri='/', method='GET', ip=2, header=notice.HOST):
                        with socket.create_connection(('127.0.0.1', port), 2, ('127.0.0.' + str(ip), 0)) as conn:
                            with tls.wrap_socket(conn, server_hostname=notice.HOST) as stream:
                                stream.sendall(f'{method} {uri} HTTP/1.1\r\nHost: {header}\r\nConnection: close\r\n'
                                               f'X-Forwarded-For: 10.77.240.2\r\n\r\n'.encode())
                                data = stream.makefile('rb').read()
                        headers, _, body = data.partition(b'\r\n\r\n')
                        return int(headers.split()[1]), headers.lower(), body

                    for route in ['/', '/network/control/', '/network/vpn/?token=private']:
                        status, headers, body = ask(route)
                        self.assertEqual(status, 403)
                        self.assertIn(b'no-store', headers)
                        self.assertIn(b'x-nova-error: vpn_profile_required', headers)
                        self.assertIn(b'content-security-policy:', headers)
                        self.assertEqual(body, html)
                    self.assertEqual(ask(method='HEAD')[2], b'')
                    self.assertEqual(ask(header='example.test')[0], 421)
                    self.assertIn(ask(method='POST')[0], (403, 405))
                    denied = [headers for status, headers, _ in (ask() for _ in range(10)) if status == 429]
                    self.assertTrue(denied)
                    self.assertIn(b'retry-after: 1', denied[0])
                    self.assertEqual(ask(ip=3)[0], 403)
                    self.assertTrue(any(ask(ip=n)[0] == 429 for n in range(4, 255)))
                finally:
                    p.terminate()
                    p.wait(timeout=5)


class RouteCheck(unittest.TestCase):
    def test_only_private_marker_opens_original_url(self):
        subprocess.run(['node', '-e', r"""
const vm = require('node:vm'), assert = require('node:assert/strict');
const script = process.argv[1];
async function attempt(status, marker, recent = false) {
  let reloads = 0, calls = 0;
  const nodes = {h1:{textContent:'VPN', nextElementSibling:{textContent:'Help',after(){}}},dl:{},figure:{},'.status':{}};
  nodes.h1.setAttribute=()=>{};
  const ctx = {document:{querySelector:q=>nodes[q],createElement:()=>({style:{}})},
    sessionStorage:{getItem:()=>recent ? Date.now() : null,setItem(){}},
    AbortController, setTimeout:(f,n)=>{if(n===900 || status===0)f()},clearTimeout(){},
    location:{reload:()=>reloads++},fetch:async(url,options)=>{
      calls++;
      assert.match(url,/^\/_nova\/vpn-ready\?t=\d+$/);
      assert.equal(options.credentials,'omit');
      assert.equal(options.method,'HEAD');
      if (status===0) {assert.equal(options.signal.aborted,true); throw new Error('timeout')}
      return {status, headers:{get:()=>marker}};
    }};
  vm.runInNewContext(script,ctx);
  if (!recent) assert.match(nodes.h1.textContent,/Verbindung/);
  await new Promise(resolve=>setImmediate(resolve));
  if(!reloads)assert.equal(nodes.h1.textContent,'VPN');
  return [calls,reloads];
}
(async()=>{
  assert.deepEqual(await attempt(200,'private'),[1,1]);
  assert.deepEqual(await attempt(200,null),[3,0]);
  assert.deepEqual(await attempt(403,null),[3,0]);
  assert.deepEqual(await attempt(0,null),[3,0]);
  assert.deepEqual(await attempt(429,null),[1,0]);
  assert.deepEqual(await attempt(200,'private',true),[0,0]);
})();
""", notice.CONNECT], check=True)
