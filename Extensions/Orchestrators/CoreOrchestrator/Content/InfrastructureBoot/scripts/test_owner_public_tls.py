import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch,Mock
import cloudflare_tls as tls
import owner_receiver


class PublicTLS(unittest.TestCase):
    def setUp(self):
        self.text=owner_receiver.proxy_config({'sources':{
            'novaverse':dict(domain=tls.DOMAIN,port='8080'),
            'network-portal':dict(domain='dashboard.network.epicnova.net',port='4321'),
            'auth-api':dict(domain='auth.api.epicnova.net',port='8080')}},'192.0.2.1')

    def test_scope(self):
        changed,ip=tls.config(self.text)
        self.assertEqual(tls.config(changed),(changed,ip))
        self.assertEqual(ip,'192.0.2.1')
        self.assertIn('edge/network-portal.crt',changed)
        self.assertIn('edge/gateway.crt',changed)
        with self.assertRaises(ValueError):
            tls.config(self.text+'server_name www.epicnova.net;')

    def test_probe_rollback(self):
        with tempfile.TemporaryDirectory() as temp,patch.object(tls,'ROOT',Path(temp)),patch.object(tls,'STATE',Path(temp)),patch.object(tls,'run'),patch.object(tls.time,'sleep'),patch.object(tls.subprocess,'run',return_value=Mock(returncode=60)):
            path=Path(temp)/'nginx.conf'
            path.write_text(self.text)
            with self.assertRaises(RuntimeError):
                tls.deploy(b'cert',b'key')
            self.assertEqual(path.read_text(),self.text)

    def test_issue_and_renew(self):
        with tempfile.TemporaryDirectory() as temp,patch.object(tls,'ROOT',Path(temp)),patch.object(tls,'STATE',Path(temp)),patch.object(tls,'run') as run,patch.object(tls,'deploy'),patch.object(tls.tempfile,'TemporaryDirectory',wraps=tempfile.TemporaryDirectory) as tmp:
            tmp.side_effect=lambda **kw:tmp._mock_wraps(dir=temp)
            root=Path(temp)
            (root/'installed.json').write_text('{"images":{"celestia":"sha256:'+'1'*64+'"}}')
            live=root/'acme/live'/tls.NAME
            live.mkdir(parents=True)
            for name in ('fullchain.pem','privkey.pem'):
                (live/name).write_bytes(b'test')
            token='private-example-token-123'
            tls.issue('admin@example.test',token)
            self.assertIn('--dry-run',run.call_args_list[0].args)
            self.assertNotIn(token,str(run.call_args_list))
            self.assertNotIn(token.encode(),(root/'cloudflare.sealed').read_bytes())
            tls.issue(None,None)
            self.assertFalse(list(root.rglob('cloudflare.ini')))
