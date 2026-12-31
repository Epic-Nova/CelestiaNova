"""Optional smoke test against an installed Linux Celestia runtime."""
import http.client
import os
import ssl
import secrets
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

import owner_receiver as receiver
sys.path.insert(0, str(Path(__file__).resolve().parents[1]/'deploy/celestia'))
import owner_runtime as runtime
import private_health


@unittest.skipUnless(os.getenv('NOVA_SPLIT_RUNTIME'), 'needs installed Linux runtime')
class NativeFleet(unittest.TestCase):
    def test_bootstrap(self):
        install = Path(os.environ['NOVA_SPLIT_RUNTIME']).resolve()
        binary = str(install/'bin/CelestiaNova')
        roles = [*receiver.ROLES, 'celestia', 'auth-api']
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        base = Path(tmp.name)
        root = base/'native'
        root.mkdir(mode=0o700)
        mask = os.umask(0o077)
        self.addCleanup(os.umask, mask)
        with patch.object(runtime, 'ROOT', root), patch.object(runtime, 'NATIVE', binary), \
                patch.dict(os.environ, CELESTIA_RUNTIME_ROOT=str(base/'runtime'),
                           CELESTIA_LOG_DIRECTORY=str(base/'logs'),
                           LD_LIBRARY_PATH=f'{install}/Binaries:{install}/lib'):
            addresses = dict.fromkeys([runtime.FLEET,runtime.PACKAGES],'127.0.0.1')
            runtime.initialize(addresses, roles, providers=True)
            pins = [root/'host/ca.pem', root/'auth/auth-jwk.json', root/'host/view', root/'keyforge/root-key']
            first = [path.read_bytes() for path in pins]
            runtime.initialize(addresses, roles, providers=True)
            self.assertTrue(first == [path.read_bytes() for path in pins])
            for name in ('authority-token', 'workload-verifier-token'):
                (root/'keyforge'/name).write_text(secrets.token_urlsafe(32))
            for service in ['keyforge', runtime.FLEET, runtime.PACKAGES]:
                folder = root/service
                with socket.socket() as sock:
                    sock.bind(('127.0.0.1', 0))
                    port = sock.getsockname()[1]
                for filename in ([] if service=='keyforge' else ['policy.json', 'service.json']):
                    path = folder/filename
                    content = path.read_text().replace('/run/owner/', str(folder)+'/').replace('/state/', str(base)+'/')
                    path.write_text(content.replace('"port": 8444', f'"port": {port}').replace('"port": 8443', f'"port": {port}'))
                args = []
                command = receiver.role_args(service,args,{})
                def local(value):
                    for prefix, destination in [('/tmp/',base/'tmp'),('/run/owner/',folder),
                                                ('/run/secrets/',folder),('/state/',base)]:
                        if value.startswith(prefix):
                            return str(destination/value[len(prefix):])
                    return value
                env = os.environ.copy()
                for value in args:
                    if value.startswith(('CELESTIA_', 'KEYFORGE_')):
                        key, val = value.split('=',1)
                        env[key] = local(val)
                if service == 'keyforge':
                    env.update(KEYFORGE_HOST='127.0.0.1',KEYFORGE_PORT=str(port))
                proc = subprocess.Popen([binary,*map(local,command)],cwd=install,env=env)
                try:
                    for _ in range(100):
                        self.assertIsNone(proc.poll())
                        try:
                            if service == 'keyforge':
                                result = subprocess.run(['curl','-fsS','--noproxy','*','--cacert',folder/'ca.pem',
                                    '--resolve',f'keyforge.internal:{port}:127.0.0.1',f'https://keyforge.internal:{port}/health'],
                                    capture_output=True, timeout=3)
                                if result.returncode == 7:
                                    time.sleep(.1)
                                    continue
                                self.assertIn(b'keyforge-workload',result.stdout)
                                break
                            os.environ['CELESTIA_HEALTH_HOST'] = env['CELESTIA_HEALTH_HOST']
                            if private_health.healthy(str(path)):
                                break
                        except ConnectionRefusedError:
                            time.sleep(.1)
                    else:
                        self.fail('Listener not healthy')
                    if service == runtime.FLEET:
                        with patch.object(receiver,'ROOT',base), patch.object(receiver,'networks',return_value=[('', '127.0.0.1')]):
                            receiver.verify_assignments(roles,port)
                            with self.assertRaisesRegex(RuntimeError,'assignment'):
                                receiver.verify_assignments(roles[:-1],port)
                    elif service == runtime.PACKAGES:
                        tls = ssl.create_default_context(cafile=str(folder/'ca.pem'))
                        tls.load_cert_chain(folder/'client.pem',folder/'client.key')
                        conn = http.client.HTTPConnection('package-service.internal',port,timeout=3)
                        with socket.create_connection(('127.0.0.1',port)) as sock:
                            conn.sock = tls.wrap_socket(sock,server_hostname=conn.host)
                            conn.request('PUT','/',b'')
                            self.assertEqual(conn.getresponse().status,503)
                            conn.close()
                finally:
                    proc.terminate()
                    proc.wait(timeout=10)


if __name__ == '__main__':
    unittest.main()
