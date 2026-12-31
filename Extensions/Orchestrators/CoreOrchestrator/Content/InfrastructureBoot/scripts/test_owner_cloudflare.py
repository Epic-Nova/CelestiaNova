import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import repair_cloudflare as cf


class CloudflareRepairTests(unittest.TestCase):
    pair = ['alice.ns.cloudflare.com', 'bob.ns.cloudflare.com']

    def test_scoped_policy(self):
        for modern in [True, False]:
            original = dict(network='first', nameservers=cf.STAGED, addresses=['192.0.2.1'])
            policy = original.copy()
            cf.change(policy, self.pair, modern, False)
            self.assertEqual(policy['nameservers'], cf.STAGED if modern else self.pair)
            self.assertEqual(policy.get('cloudflare_nameservers',policy['nameservers']), self.pair)
            cf.change(policy, self.pair, modern, True)
            self.assertEqual(policy, original)
        for invalid in [self.pair[:1]*2, ['a.b.ns.cloudflare.com',self.pair[1]],['bad;id', self.pair[1]]]:
            with self.assertRaises(ValueError):
                cf.pair_of(invalid)
        with self.assertRaises(ValueError):
            cf.change(dict(network='first',nameservers=['other.example.org']),self.pair,False,False)

    def test_apply_and_rollback(self):
        with tempfile.TemporaryDirectory() as folder, patch.object(cf,'docker') as docker, patch.object(cf,'restart') as restart:
            path = Path(folder).resolve()/'cfg'
            raw = json.dumps(dict(zones={cf.ZONE:dict(network='first',nameservers=cf.STAGED)},account='keep')).encode()
            path.write_bytes(raw)
            path.chmod(0o600)
            docker.side_effect = ['healthy','False','other.ns.cloudflare.com.\nbob.ns.cloudflare.com.']
            with self.assertRaises(ValueError):
                cf.apply(path,self.pair,False)
            restart.assert_not_called()
            observed = 'Bob.ns.cloudflare.com.\nalice.ns.cloudflare.com.'
            docker.side_effect = ['healthy','True',observed,'wrong']
            with self.assertRaises(RuntimeError):
                cf.apply(path,self.pair,False)
            self.assertEqual(restart.call_count,2)
            self.assertEqual(path.read_bytes(),raw)
            docker.side_effect = ['healthy','False',observed,' '.join(self.pair)]
            cf.apply(path,self.pair,False)
            cfg = json.loads(path.read_bytes())
            self.assertEqual(cfg['account'],'keep')
            self.assertEqual(cfg['zones'][cf.ZONE]['nameservers'],self.pair)
            self.assertEqual(path.stat().st_mode & 0o777,0o600)
