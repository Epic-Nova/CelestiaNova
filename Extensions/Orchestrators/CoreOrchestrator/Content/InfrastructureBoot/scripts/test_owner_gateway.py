from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import repair_gateway as gateway


class GatewayRepairTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name)/'nginx.conf'
        self.config = ('proxy_ssl_server_name on;\nproxy_ssl_verify on;\n'
                       'location / { proxy_pass https://172.30.240.17:443; }\n')
        self.path.write_text(self.config)

    def test_reload_and_repeat(self):
        with patch.object(gateway,'check') as check, patch.object(gateway,'reload_proxy') as reload, \
             patch('time.sleep'), patch.object(gateway,'probe',side_effect=['502','ready','ready']):
            gateway.repair(self.path)
            gateway.repair(self.path)
            reload.assert_called_once()
            check.assert_called_once()
        self.assertEqual(self.path.read_text(),gateway.DIRECTIVE+'\n'+self.config)
        self.assertEqual(self.path.with_suffix('.conf.before-gateway-tls13').read_text(),self.config)

    def test_rollback(self):
        with patch.object(gateway,'check'), patch.object(gateway,'reload_proxy') as reload, \
             patch('time.sleep'), patch.object(gateway,'probe',return_value='502'):
            with self.assertRaises(SystemExit):
                gateway.repair(self.path)
            self.assertEqual(reload.call_count,2)
        self.assertEqual(self.path.read_text(),self.config)

    def test_unrelated_failure_and_custom_config(self):
        with patch.object(gateway,'probe',return_value='403'), self.assertRaises(SystemExit):
            gateway.repair(self.path)
        self.assertEqual(self.path.read_text(),self.config)
        with self.assertRaises(SystemExit):
            gateway.updated('proxy_ssl_protocols TLSv1.2;\n'+self.config)
