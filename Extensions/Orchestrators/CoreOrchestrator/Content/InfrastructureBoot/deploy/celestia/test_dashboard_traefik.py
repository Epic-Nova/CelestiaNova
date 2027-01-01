"""Ingress telemetry stays scoped, passive, bounded and fresh."""
import os
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch

import dashboard
import dashboard_traefik as ingress
from server_registry import write_json


def sample(at, **counters):
    return dict(version=1, streams=[['traefik.gateway-tls', k, ingress.UNITS[k], [[at * 1000, v]]]
                                   for k, v in counters.items()])


class IngressTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name) / 'pulse-traefik'
        self.enterContext(patch.object(ingress, 'ROOT', self.root))
        self.now = int(time.time())
        self.snapshot = sample(self.now, state=2, window=60, requests=120,
                               **{'http.4xx': 3, 'http.5xx': 6, 'duration.mean': .23, 'duration.p95.upper': .5})

    def test_owner_view_is_scoped_to_network_menu_and_access(self):
        def view(networks=('internal',), **changes):
            access = dict(packages=True, owner_routes=True, ingress=True, menus=['gateways'])
            access.update(changes)
            return list(dashboard.deployment_rows({}, access, networks, set()))
        self.assertIn('Not configured',view()[0]['detail'])
        self.assertEqual(view(('first',)), [])
        self.assertEqual(view(ingress=False), [])
        self.assertEqual(view(packages=False), [])
        self.assertEqual(view(menus=[]), [])
        self.assertEqual(view(owner_routes=False,ingress=True)[0]['actions'], [])
        (self.root/'edge').mkdir(parents=True)
        write_json(self.root/'edge/samples-v1.json', self.snapshot)
        row, = view()
        self.assertEqual(row['id'], 'pulse:traefik:edge')
        self.assertEqual(row['status'], 'degraded')
        self.assertFalse(row['actions'])
        fields = {a['label']:a['value'] for a in row['attributes']}
        self.assertEqual(fields['Requests/s'], '2.00')
        self.assertEqual(fields['5xx rate'], '5.00%')
        self.assertEqual(fields['Mean latency'], '230.00 ms')
        self.assertEqual(fields['p95 bound'], '≤ 500 ms')

    def test_failed_or_idle_does_not_repeat_a_previous_latency(self):
        for state in [0,1,2,3]:
            next_row = dict(state=state, window=60, requests=0, **{'http.4xx':0, 'http.5xx':0})
            for _,name,_,values in self.snapshot['streams']:
                if name in next_row:
                    values.append([(self.now+1)*1000, next_row[name]])
            row = ingress.resource('local', self.snapshot, self.now+1)
            fields = {a['label']:a['value'] for a in row['attributes']}
            self.assertNotIn('230.00 ms',fields.values())
            if state == 2:
                self.assertEqual(fields['p95 bound'],'—')
                self.assertEqual(fields['5xx rate'],'—')
                self.assertEqual(fields['Requests/s'],'0.00')
            else:
                self.assertNotIn('Requests/s',fields)
        self.assertIn('Stale',ingress.resource('local',self.snapshot,self.now+47)['detail'])

    def test_only_complete_fresh_private_same_source_rows(self):
        for name in ('good','public','wrong','linked','future','mixed'):
            (self.root/name).mkdir(parents=True)
        write_json(self.root/'good/samples-v1.json',self.snapshot)
        write_json(self.root/'public/samples-v1.json',self.snapshot)
        (self.root/'public/samples-v1.json').chmod(0o644)
        os.symlink(self.root/'good/samples-v1.json',self.root/'linked/samples-v1.json')
        write_json(self.root/'future/samples-v1.json',sample(self.now+90,state=1))
        self.snapshot['streams'][1][-1][-1][0] -= 15000
        write_json(self.root/'mixed/samples-v1.json',self.snapshot)
        self.snapshot['streams'][1][0] = 'secret'
        write_json(self.root/'wrong/samples-v1.json',self.snapshot)
        observations = list(ingress.observations())
        self.assertEqual(len(observations),6)
        for row in observations:
            if row['id'].endswith(':good'):
                self.assertIn('req/s',row['detail'])
            else:
                self.assertIn('No trusted sample',row['detail'])
                self.assertNotIn('secret',str(row))
