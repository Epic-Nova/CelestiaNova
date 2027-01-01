import sys
import unittest
from pathlib import Path
import enable_mail as mail

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'deploy/celestia'))
import dashboard


class OwnerMail(unittest.TestCase):
    def test_private_domain_approvals_do_not_change_live_mail(self):
        import json
        import tempfile
        from unittest.mock import patch
        with tempfile.TemporaryDirectory() as work, patch.object(mail,'ROOT',Path(work).resolve()):
            folder=mail.ROOT/'mail-setup'
            folder.mkdir(mode=0o700)
            marker=mail.ROOT/'installed.json'
            marker.write_text('{"mail_domains":["example.org"]}')
            path=folder/'domains.json'
            for domain in ('a.test','b.example.org','a.test'):
                mail.update_domains(domain,False)
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)
            self.assertEqual(json.loads(path.read_text()),['a.test','b.example.org'])
            mail.update_domains('a.test',True)
            self.assertEqual(json.loads(path.read_text()),['b.example.org'])
            self.assertEqual(json.loads(marker.read_text()),{'mail_domains':['example.org']})
            for value in ('','-d.org','domain','ok.test/..','bad..name','*.example.org'):
                with self.assertRaises(ValueError):
                    mail.update_domains(value,False)
            path.write_text(json.dumps(['d'+str(i)+'.test' for i in range(32)]))
            with self.assertRaises(ValueError):
                mail.update_domains('extra.test',False)
            path.chmod(0o644)
            with self.assertRaises(ValueError):
                mail.update_domains('d0.test',True)
            path.unlink()
            path.symlink_to(marker)
            with self.assertRaises(OSError):
                mail.update_domains('a.test',False)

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
        def rows(grant=True,network='internal',owner=True):
            return list(dashboard.deployment_rows(cfg,dict(packages=grant,owner_routes=owner),[network],[]))
        self.assertEqual(rows(False),[])
        self.assertEqual(rows(True,'first'),[])
        self.assertEqual(rows()[-1]['attributes'][0]['value'],'Setup required')
        catalog['mail_admin']=True
        self.assertEqual(rows(owner=False)[-1]['attributes'][0]['value'],'Setup required')
        self.assertEqual(rows()[-1]['attributes'][0]['value'],'VPN only')
        self.assertIn('mail',[s['id'] for s in dashboard.menu_sections(rows(),[],[])])

    def test_client_checks_only_the_vpn_and_requires_private_dns_and_html(self):
        from unittest.mock import patch
        with patch.object(mail.socket,'getaddrinfo',return_value=[(0,0,0,'',(mail.VPN,443))]) as dns, \
                patch.object(mail,'run',return_value='200 text/html; charset=utf-8') as curl:
            self.assertTrue(mail.check_client())
            self.assertIn(mail.HOST+':443:'+mail.VPN,curl.call_args.args)
            self.assertNotIn('-k',curl.call_args.args)
            curl.return_value='403 text/html'
            self.assertFalse(mail.check_client())
            curl.return_value='200 text/html'
            dns.side_effect=mail.socket.gaierror()
            self.assertFalse(mail.check_client())

    def test_mac_mapping_requires_verified_html_and_does_not_replace_hosts(self):
        from unittest.mock import patch
        with patch.object(mail.sys,'platform','darwin'), patch.object(mail.Path,'read_text') as hosts, \
                patch.object(mail.socket,'getaddrinfo',side_effect=mail.socket.gaierror()), \
                patch.object(mail,'run',return_value='403 text/html') as curl, \
                patch.object(mail.subprocess,'run') as command, patch('builtins.input',return_value='y'):
            self.assertFalse(mail.check_client(True))
            command.assert_not_called()
            curl.return_value='200 text/html'
            hosts.return_value='192.0.2.1 example.org MLSRV1.EPICNOVA.NET # existing'
            with self.assertRaises(SystemExit):
                mail.check_client(True)
            command.assert_not_called()
            hosts.return_value='127.0.0.1 localhost'
            with patch.object(mail,'check_client',return_value=True):
                self.assertTrue(mail.configure_mac())
            self.assertEqual(command.call_args_list[0].kwargs['input'],b'\n10.77.240.1 mlsrv1.epicnova.net # Celestia Mail\n')
