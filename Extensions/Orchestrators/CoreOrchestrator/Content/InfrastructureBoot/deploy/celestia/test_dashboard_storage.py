"""Owner shortcuts never grant remote access or delete underlying objects."""
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest

import dashboard_storage as storage
from dashboard_ops import Conflict


class StorageDirectory(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.registry = SimpleNamespace(directory=Path(tmp.name), config=dict(
            owner_account='owner', environment='production', deployment='release'))
        self.args = (self.registry, 'owner', ['internal'])
        self.catalog = dict(version=1, packages=dict(web=dict(digest='sha256:' + 'a'*64,
            context='.', ref='a'*40, repository='https://github.com/example/web.git')))
        self.fields = dict(name='Web', source='git:web')

    def add(self):
        return storage.prepare(*self.args, 'storage:new', 'storage.add', self.fields, catalog=self.catalog)[1]

    def save(self, state):
        storage.confirm(*self.args, state, lambda: None, catalog=self.catalog)

    def test_owner_scope_and_source_revision(self):
        for name, rings in [('other', ['internal']), ('owner', ['third'])]:
            with self.assertRaises(PermissionError):
                storage.view(self.registry, name, rings, catalog=self.catalog)
        state = self.add()
        self.catalog['packages']['web']['ref'] = 'b'*40
        with self.assertRaises(Conflict):
            self.save(state)
        self.save(self.add())
        with self.assertRaises(Conflict):
            self.add()
        self.registry.config['deployment'] = 'beta'
        with self.assertRaises(ValueError):
            storage.view(*self.args, catalog=self.catalog)

    def test_unavailable_item_is_removable_without_source_authority(self):
        self.save(self.add())
        self.catalog['packages'].clear()
        row, = storage.view(*self.args, catalog=self.catalog)
        self.assertEqual(row['status'], 'degraded')
        state = storage.prepare(*self.args, row['id'], 'storage.remove', {}, catalog=self.catalog)[1]
        self.save(state)
        self.assertEqual(storage.view(*self.args, catalog=self.catalog), [])

    def test_untrusted_or_unproven_origins(self):
        for origin in ['https://outside.test/', 'git:not-installed', 'cdn:public', 'git:../']:
            self.fields['source'] = origin
            with self.assertRaises((Conflict, ValueError)):
                self.add()
