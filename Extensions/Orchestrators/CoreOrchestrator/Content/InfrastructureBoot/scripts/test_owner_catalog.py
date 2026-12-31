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
