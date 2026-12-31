"""Public catalog is a projection. Never return local deployment secrets."""
import json
import unittest

from owner_receiver import public_catalog


class OwnerRegistryTest(unittest.TestCase):
    def test_only_pins_and_public_project_fields(self):
        image = 'sha256:' + 64 * '1'
        src = dict(repository='git@github.com:Test/Website.git', domain='example.test', ref=40*'a',
                   context='Frontend', env_file='private.env', dockerfile='private')
        req = dict(images={'novaverse':image, 'network-portal':image, 'redis':'registry/redis@'+image},
                   sources={'novaverse':src, 'network-portal':src})
        catalog = public_catalog(req)
        self.assertNotIn('private', json.dumps(catalog))
        self.assertEqual(catalog['packages']['network-portal'], {'digest':image})
        self.assertEqual(catalog['packages']['redis'], {'digest':image})
        self.assertEqual(catalog['packages']['novaverse'],
                         dict(digest=image, repository='https://github.com/Test/Website.git', ref=40*'a',
                              context='Frontend', domain='example.test'))
        for invalid in [dict(repository='https://secret@github.com/Test/Website.git'),
                        dict(context='../private'), dict(ref='main'), dict(domain='*.example.test')]:
            req['sources']['novaverse'] = dict(src, **invalid)
            self.assertEqual(public_catalog(req)['packages']['novaverse'], {'digest': image})

    def test_gateway_catalog_link(self):
        import owner_receiver as r
        import repair_catalog
        from unittest.mock import patch
        from pathlib import Path
        import tempfile
        compile(repair_catalog.script().split(b'\n',2)[2].rsplit(b'PYTHON',1)[0],'remote','exec')
        with tempfile.TemporaryDirectory() as tmp, patch.object(r,'ROOT',Path(tmp)), \
                patch.object(r,'run',return_value='10001') as run, patch.object(r,'wait_service'), \
                patch.object(r.os,'chown'), patch.object(r,'put'):
            edge=Path(tmp)/'secrets/edge'
            edge.mkdir(parents=True)
            for ext in ['crt','key']:
                (edge/('gateway.'+ext)).write_bytes(b'test')
            r.launch('gateway','image','',dict(attempt='test',native_roles=True,owner_email_hash=True,
                     sources={'auth-api':{'domain':'auth.api.epicnova.net'}}))
            args=next(c.args for c in run.call_args_list if c.args[:2]==('docker','create'))
            self.assertIn('celestia-primary:172.30.240.16',args)
            self.assertIn('GATEWAY_PRIMARY_CATALOG_URL=http://celestia-primary:19080/catalog',args)
            self.assertNotIn('-p',args)
