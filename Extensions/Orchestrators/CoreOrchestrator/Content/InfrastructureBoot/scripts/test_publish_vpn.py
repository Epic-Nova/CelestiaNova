"""Offline handoff and installer checks. No system hosts or trust store changes."""
import base64
import hashlib
import importlib.util
import io
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
import zipfile

import publish_vpn as delivery

HERE = Path(__file__).parent/'team-vpn'
spec = importlib.util.spec_from_file_location('desktop_setup',HERE/'setup.py')
desktop = importlib.util.module_from_spec(spec)
spec.loader.exec_module(desktop)
PROFILE = """[Interface]
PrivateKey = {private}
Address = 10.77.241.2/32

[Peer]
PublicKey = {public}
Endpoint = 93.184.216.34:51821
AllowedIPs = 10.77.240.1/32
PersistentKeepalive = 25
""".format(private=base64.b64encode(b'a'*32).decode(), public=base64.b64encode(b'b'*32).decode())


class Delivery(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.ca = self.root/'ca.pem'
        subprocess.run(['openssl','req','-new','-newkey','ec','-pkeyopt','ec_paramgen_curve:prime256v1',
                        '-nodes','-x509','-days','1','-subj','/CN=Fixture','-addext','basicConstraints=critical,CA:TRUE',
                        '-keyout', self.root/'key','-out',self.ca],check=True,capture_output=True)

    def test_only_exact_live_peer_with_a_target(self):
        issuer = 'issuer'
        subject = '11111111-2222-4333-8444-555555555555'
        policy = dict(accounts=[issuer], public=PROFILE.split('PublicKey = ')[1].splitlines()[0], endpoint='93.184.216.34')
        peers = {'peer':dict(account=issuer,address='10.77.241.2/32',target=dict(id=subject))}
        live = {'peer':peers['peer']['address']}
        with patch.object(delivery,'command',return_value='peer'):
            self.assertEqual(delivery.recipient(PROFILE,policy,peers,live),subject)
            for wrong in ({}, {'peer':'10.77.241.3/32'}):
                with self.assertRaises(RuntimeError):
                    delivery.recipient(PROFILE,policy,peers,wrong)
            del peers['peer']['target']
            with self.assertRaises(RuntimeError):
                delivery.recipient(PROFILE,policy,peers,live)

    def test_no_owner_default_routes_extra_peers_or_directives(self):
        self.assertEqual(desktop.validated(PROFILE.encode()),PROFILE.encode())
        for wrong in (PROFILE.replace('10.77.241.2','10.77.240.2'), PROFILE.replace('10.77.240.1/32','0.0.0.0/0'),
                      PROFILE+'PostUp = do-not-execute\n',PROFILE+'\n[Peer]\n'):
            with self.assertRaises(RuntimeError):
                desktop.validated(wrong.encode())
            with self.assertRaises(RuntimeError):
                delivery.recipient(wrong,{}, {}, {})

    def test_hosts_reversible_with_other_entries(self):
        hosts = b'127.0.0.1 localhost\r\n# existing comment\r\n'
        updated = desktop.edit_hosts(hosts,True)
        self.assertEqual(desktop.edit_hosts(updated,True),updated)
        self.assertEqual(desktop.edit_hosts(updated,False),hosts)
        with self.assertRaises(RuntimeError):
            desktop.edit_hosts(hosts+b'127.0.0.1 other Dashboard.Network.EpicNova.net.\n',True)

    def test_invalid_fingerprint_stops_before_writing(self):
        (self.root/desktop.CONF.name).write_text(PROFILE)
        (self.root/desktop.CA.name).write_bytes(self.ca.read_bytes())
        with (patch.object(desktop,'SOURCE',self.root), patch.object(sys,'argv',['setup.py']),
              patch.object(desktop.os,'geteuid',return_value=0),patch.object(desktop.os,'umask'),
              patch.dict(desktop.os.environ),patch.object(desktop.shutil,'which',return_value='fixture'),
              patch('builtins.input',return_value='0'*64),patch.object(desktop,'prepare') as prepare,
              patch.object(desktop,'run') as run, self.assertRaisesRegex(RuntimeError,'Cancelled')):
            desktop.main()
        prepare.assert_not_called()
        run.assert_not_called()

    def test_tls_failure_removes_route_without_installing_trust(self):
        (self.root/desktop.CONF.name).write_text(PROFILE)
        (self.root/desktop.CA.name).write_bytes(self.ca.read_bytes())
        hosts = self.root/'hosts'
        hosts.write_bytes(b'127.0.0.1 localhost\n')
        with (patch.object(desktop,'SOURCE',self.root),patch.object(desktop,'HOSTS',hosts),
              patch.object(sys,'argv',['setup.py']),patch.object(desktop.os,'geteuid',return_value=0),
              patch.object(desktop.os,'umask'),patch.dict(desktop.os.environ),
              patch.object(desktop.shutil,'which',return_value='fixture'),
              patch('builtins.input',return_value=desktop.certificate(self.ca.read_bytes())[1]),
              patch.object(desktop,'prepare'),patch.object(desktop,'trust') as trust,
              patch.object(desktop,'check_private_tls',side_effect=RuntimeError('tls')),
              patch.object(desktop,'tunnel') as tunnel,self.assertRaisesRegex(RuntimeError,'tls')):
            desktop.main()
        trust.assert_not_called()
        self.assertEqual([c.args for c in tunnel.call_args_list],[(True,),(False,)])
        self.assertEqual(hosts.read_bytes(),b'127.0.0.1 localhost\n')

    def test_sealed_zip_matches_web_crypto_and_all_three_launchers(self):
        files = {f:(HERE/f).read_text() for f in delivery.FILES}
        packet, key, digest = delivery.seal(files,PROFILE,self.ca.read_text(),'recipient')
        payload = json.dumps(packet)
        self.assertNotIn(key,payload)
        self.assertNotIn('PrivateKey',payload)
        self.assertLess(len(payload),50000)
        # Interoperate with the browser's Web Crypto API rather than a Python decryptor.
        program = """
const {subtle}=require('node:crypto').webcrypto;
(async () => {
  const {packet,key}=JSON.parse(require('node:fs').readFileSync(0,'utf-8'));
  const raw=Buffer.from(key,'base64url'), data=Buffer.from(packet.envelope,'base64');
  if (Buffer.from(await subtle.digest('SHA-256',raw)).toString('hex')!==packet.proof) process.exit(1);
  const k=await subtle.importKey('raw',raw,'AES-GCM',false,['decrypt']);
  process.stdout.write(Buffer.from(await subtle.decrypt({name:'AES-GCM',iv:data.subarray(0,12),
    additionalData:new TextEncoder().encode('NovaVerse Team VPN v1')},k,data.subarray(12))));
})();
"""
        result = subprocess.run(['node','-e',program],input=json.dumps(dict(packet=packet,key=key)).encode(),
                                check=True,capture_output=True)
        self.assertEqual(hashlib.sha256(result.stdout).hexdigest(),digest)
        with zipfile.ZipFile(io.BytesIO(result.stdout)) as package:
            self.assertEqual(set(package.namelist()),set(delivery.FILES)|{desktop.CONF.name,desktop.CA.name})
            self.assertEqual(package.read(desktop.CONF.name),PROFILE.encode())
            self.assertEqual(package.read(desktop.CA.name),self.ca.read_bytes())
            self.assertNotIn(b'PRIVATE KEY',package.read(desktop.CA.name))
            package.extractall(self.root/'unzipped')
        subprocess.run([sys.executable,'-I',self.root/'unzipped/setup.py','check'],check=True,capture_output=True)
        for name in ('Linux.sh','macOS.command'):
            subprocess.run(['sh','-n',HERE/name],check=True)

    def test_platform_commands(self):
        for windows,mac in ((True,False),(False,True),(False,False)):
            with (patch.object(desktop,'WINDOWS',windows),patch.object(desktop,'MAC',mac),
                  patch.object(desktop,'run') as run):
                desktop.tunnel(True)
                self.assertIn('/installtunnelservice' if windows else 'up',run.call_args.args)
                desktop.tunnel(False)
                self.assertIn('/uninstalltunnelservice' if windows else 'down',run.call_args.args)
