import sys
import unittest
from pathlib import Path
import enable_mail as mail

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'deploy/celestia'))
import dashboard


class OwnerMail(unittest.TestCase):
    def test_listener(self):
        old='http {\nserver { listen 10.77.240.1:443 ssl default_server; allow 10.77.240.2; deny all; }\n}\n'
        new=mail.configured(old)
        self.assertEqual(new,mail.configured(new))
        self.assertIn('listen 10.77.240.1:443 ssl;', mail.BLOCK)
        self.assertIn('allow 10.77.240.2;\ndeny all;',mail.BLOCK)
        self.assertIn('$ssl_server_name',mail.BLOCK)
        for custom in [old.replace('10.77.240.2','10.77.240.3'),old.replace('http {','http { # '+mail.HOST)]:
            with self.assertRaises(ValueError):
                mail.configured(custom)

    def test_mail_uses_internal_grant(self):
        catalog=dict(version=1,packages={'stalwart':{}})
        cfg=dict(packages={'stalwart':'sha256:'+'1'*64},catalog=catalog)
        def rows(grant=True,network='internal'):
            return list(dashboard.deployment_rows(cfg,dict(packages=grant),[network],[]))
        self.assertEqual(rows(False),[])
        self.assertEqual(rows(True,'first'),[])
        self.assertEqual(rows()[-1]['attributes'][0]['value'],'Setup required')
        catalog['mail_admin']=True
        self.assertEqual(rows()[-1]['attributes'][0]['value'],'VPN only')
        self.assertIn('mail',[s['id'] for s in dashboard.menu_sections(rows(),[],[])])
