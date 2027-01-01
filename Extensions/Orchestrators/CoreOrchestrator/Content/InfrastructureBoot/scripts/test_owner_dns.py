import copy
import json
from pathlib import Path
import socket
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

import enable_dns as enable
import owner_dns_broker as dns

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT/'deploy/celestia'))
import dashboard
import dashboard_dns as client
import dashboard_ops

ZONE = 'example.net'
ZONE_ID = 'a' * 32
OWNER = '11111111-2222-4333-8444-555555555555'
NS = ['jade.ns.cloudflare.com', 'jake.ns.cloudflare.com']
SCHEMA = json.loads((ROOT/'scripts/owner_dns_records.json').read_text())
CONFIG = dict(account=OWNER, zones={
    ZONE: dict(network='first', nameservers=['ns.' + ZONE], cloudflare_nameservers=NS, subdomains=True),
    'third.example.net': dict(network='third', nameservers=NS),
    'private.example.net': dict(network='internal', nameservers=['internal.example.net']),
})
MARKER = dict(initial_account=OWNER, sources={'network-portal': {'domain': 'dashboard.example.net'}})
POLICY = enable.grants(CONFIG, MARKER, [ZONE + '=' + ZONE_ID], False)


def values(**changes):
    return dict(dict(type='A', name='www', value='1.1.1.1', ttl='300', proxy='DNS only', comment=''), **changes)


def body(fields):
    return dns.payload(SCHEMA, ZONE, POLICY['zones'][ZONE], fields)


class FakeApi:
    def __init__(self):
        self.rows = [dict(body(values()), id='3' * 32, modified_on='2027-01-01', tags=['retained'])]
        self.calls = []
        self.timeout = False

    def snapshot(self, zone, grant):
        assert zone == ZONE and grant['id'] == ZONE_ID
        return copy.deepcopy(self.rows)

    def publish(self, grant, before, payload):
        self.calls.append((grant['id'], before, payload))
        key = before['id'] if before else '1' * 32
        if before:
            self.rows.remove(before)
        if payload:
            self.rows.append({**(before or {}), **payload, 'id': key})
        if self.timeout:
            raise OSError
        return key


class Dns(unittest.TestCase):
    def setUp(self):
        self.api = FakeApi()
        self.worker = dns.Broker(SCHEMA, copy.deepcopy(POLICY), self.api)
        self.base = dict(networks=['first', 'internal'], account=OWNER)

    def call(self, **args):
        return self.worker.handle({**self.base, **args})

    def prepare(self, command, fields, row=None):
        if not row:
            row = self.call(op='view')[int(command != dns.COMMANDS[0])]
        return self.call(op='prepare', id=row['id'], command=command, fields=fields)

    def confirm(self, data, **args):
        return self.call(op='confirm', ticket=data['ticket'], until=time.time() + 10, **args)

    def test_schema_projects_through_dashboard_and_no_provider_ids_or_tokens(self):
        rows = self.call(op='view')
        self.assertEqual(len(rows), 2)
        for row in rows:
            dashboard_ops.checked_projection(row)
            for action in row['actions']:
                self.assertTrue(dashboard.declared(row, action))
        self.assertNotIn(ZONE_ID, json.dumps(rows))
        self.assertNotIn(self.api.rows[0]['id'], json.dumps(rows))
        self.assertEqual([a['id'] for a in rows[1]['actions']], list(dns.COMMANDS[1:]))
        self.assertEqual(dns.COMMANDS[0], rows[0]['actions'][0]['id'])
        fields = {f['id']: f['value'] for f in rows[1]['actions'][0]['fields']}
        self.assertEqual(fields, values(name='www.example.net'))
        dashboard.allowed_inputs(rows[1]['actions'][0], fields)

    def test_all_record_formats_roundtrip(self):
        samples = {
            'A': '1.1.1.1', 'AAAA': '2606:4700:4700::1111', 'CAA': '0 issue letsencrypt.org',
            'CERT': '1 123 8 YQ==', 'CNAME': 'target.example.org', 'DNSKEY': '257 3 8 YQ==',
            'DS': '123 8 2 ' + 'A1' * 32, 'HTTPS': '1 . alpn="h2,h3"',
            'LOC': '48 8 0 N 11 34 0 E 500 1 10 1', 'MX': '10 mail.example.org',
            'NAPTR': '1 2 "s" "SIP+D2U" "" srv.example.org', 'NS': 'ns.example.org',
            'OPENPGPKEY': 'YQ==', 'PTR': 'host.example.org', 'SMIMEA': '3 0 0 A1',
            'SRV': '10 20 443 service.example.org', 'SSHFP': '4 2 ' + 'AB' * 32,
            'SVCB': '0 svc.example.org', 'TLSA': '3 0 1 ' + 'BC' * 32,
            'TXT': 'v=spf1 include:mail.example.org -all', 'URI': '10 20 https://example.org/',
        }
        self.assertEqual(set(samples), set(SCHEMA['types']))
        for kind, value in samples.items():
            with self.subTest(kind=kind):
                record = body(values(type=kind, value=value, name='_sip._udp' if kind == 'SRV' else 'host'))
                self.assertEqual(record, body(dns.fields_for(record, SCHEMA['types'][kind])))
        self.assertEqual(body(values(type='URI', value=samples['URI']))['priority'], 10)
        self.assertEqual(body(values(type='MX', value=samples['MX']))['content'], 'mail.example.org')
        self.assertEqual(body(values(type='TXT', value='a' * 300))['content'], '"' + 'a' * 255 + '" "' + 'a' * 45 + '"')

    def test_rejects_malformed_values_and_off_zone_records(self):
        cases = [
            dict(type='A', value='::1'), dict(value='10.1.2.3'), dict(name='example.org.'),
            dict(name='bad..name'), dict(name='evil\nname'), dict(name='bad*'),
            dict(type='CNAME', value='www.example.net'), dict(type='NS', value='ns.example.org', name='@'),
            dict(type='MX', value='65536 mail.example.org'), dict(type='MX', value='mail.example.org'),
            dict(type='TXT', value='"unterminated'), dict(type='TXT', proxy='Proxied'),
            dict(type='SSHFP', value='4 2 00'), dict(type='DS', value='1 1 2 DEAF'),
            dict(type='SRV', value='1 1 53 server.example.org'), dict(type='NOT_A_RECORD'),
            dict(ttl='59'), dict(ttl='86401'), dict(ttl='0'), dict(comment='a' * 101), dict(path='injected'),
        ]
        for change in cases:
            with self.subTest(change=change), self.assertRaises((ValueError, PermissionError)):
                body(values(**change))
        for name in ('third', 'a.third', 'private', 'dashboard', '_acme-challenge', '*'):
            with self.subTest(name=name), self.assertRaises(PermissionError):
                body(values(name=name))
        self.assertEqual(body(values(name='@'))['name'], ZONE)
        self.assertEqual(body(values(name='*.host'))['name'], '*.host.example.net')

    def test_add_edit_and_remove_are_reviewed_and_read_back(self):
        create = self.prepare(dns.COMMANDS[0], values(name='cdn', proxy='Proxied', comment='live'))
        self.assertIn('TTL Auto', create['preview'])
        self.assertFalse(self.api.calls)
        self.assertIn('confirmed', self.confirm(create))
        self.assertTrue(self.api.rows[-1]['proxied'])
        self.assertEqual(self.api.rows[-1]['ttl'], 1)
        with self.assertRaises(dns.Conflict):
            self.confirm(create)
        edit = self.prepare(dns.COMMANDS[1], values(value='8.8.8.8'))
        self.assertIn('1.1.1.1', edit['preview'])
        self.assertIn('8.8.8.8', edit['preview'])
        self.confirm(edit)
        self.assertEqual(self.api.rows[-1]['tags'], ['retained'])
        delete = self.prepare(dns.COMMANDS[2], {}, row=self.call(op='view')[-1])
        self.assertIn('8.8.8.8', delete['preview'])
        self.confirm(delete)
        self.assertEqual(len(self.api.calls), 3)
        self.assertEqual(len(self.api.rows), 1)

    def test_rejects_duplicates_conflicting_aliases_and_managed_rows(self):
        with self.assertRaises(ValueError):
            self.prepare(dns.COMMANDS[0], values())
        with self.assertRaises(ValueError):
            self.prepare(dns.COMMANDS[0], values(type='CNAME', value='origin.example.org'))
        self.api.rows[0]['locked'] = True
        self.worker.cache.clear()
        self.assertFalse(self.call(op='view')[1]['actions'])
        with self.assertRaises(PermissionError):
            self.prepare(dns.COMMANDS[2], {})

    def test_managed_records_are_visible_without_provider_metadata_or_commands(self):
        for flag in ['auto_added','managed_by_apps','managed_by_argo_tunnel','managed_by_cloudflare']:
            self.api.rows[0]['meta'] = {flag:True, 'opaque':'hidden'}
            self.worker.cache.clear()
            row = self.call(op='view')[1]
            fields = {a['label']:a['value'] for a in row['attributes']}
            self.assertEqual(fields['Access'],'Cloudflare managed')
            self.assertEqual(fields['Value'],'1.1.1.1')
            self.assertNotIn('hidden',json.dumps(row))
            self.assertFalse(row['actions'])
            with self.assertRaises(PermissionError):
                self.prepare(dns.COMMANDS[2], {})

    def test_policy_is_independent_of_browser_and_rechecked(self):
        for change in (dict(account='other'), dict(networks=['second']), dict(networks='first')):
            with self.assertRaises(PermissionError):
                self.call(op='view', **change)
        with self.assertRaises(ValueError):
            self.call(op='view', role='admin')
        change = self.prepare(dns.COMMANDS[2], {})
        self.worker.policy['zones'][ZONE]['commands'] = []
        with self.assertRaises(PermissionError):
            self.confirm(change)
        self.assertFalse(any(row['actions'] for row in self.call(op='view')))
        self.assertFalse(self.api.calls)

    def test_stale_selection_and_provider_drift_are_blocked(self):
        row = self.call(op='view')[1]
        change = self.prepare(dns.COMMANDS[2], {}, row)
        self.api.rows[0]['modified_on'] = 'updated'
        with self.assertRaises(dns.Conflict):
            self.confirm(change)
        with self.assertRaises(dns.Conflict):
            self.prepare(dns.COMMANDS[2], {}, row)
        self.assertFalse(self.api.calls)

    def test_ambiguous_write_cannot_be_retried(self):
        change = self.prepare(dns.COMMANDS[2], {})
        self.api.timeout = True
        with self.assertRaises(OSError):
            self.confirm(change)
        with self.assertRaises(dns.Conflict):
            self.confirm(change)
        self.assertEqual(len(self.api.calls), 1)
        self.assertEqual(len(self.call(op='view')), 1)

    def test_expired_ticket_and_readback_mismatch(self):
        change = self.prepare(dns.COMMANDS[2], {})
        with self.assertRaises(dns.Conflict):
            self.call(op='confirm', ticket=change['ticket'], until=time.time() - 1)
        self.assertFalse(self.api.calls)
        edit = self.prepare(dns.COMMANDS[1], values(value='8.8.8.8'))
        with patch.object(self.api, 'publish', return_value=self.api.rows[0]['id']), self.assertRaises(dns.Conflict):
            self.confirm(edit)

    def test_provider_identity_and_pagination_checked_before_write(self):
        api = dns.Cloudflare('j' * 32)
        zone = dict(name=ZONE, id=ZONE_ID, status='active', name_servers=NS)
        rows = self.api.rows
        second = dict(rows[0], id='9' * 32)
        pages = [dict(result=zone)]
        for i, batch in enumerate([rows, [second]], 1):
            pages.append(dict(result=batch, result_info=dict(count=1, total_count=2, total_pages=2, page=i)))
        with patch.object(api, 'request', side_effect=pages):
            self.assertEqual(api.snapshot(ZONE, POLICY['zones'][ZONE]), rows + [second])
        for bad in (dict(status='pending'), dict(name='other.example.net'), dict(name_servers=[])):
            with patch.object(api, 'request', return_value=dict(result={**zone, **bad})), self.assertRaises(dns.Conflict):
                api.snapshot(ZONE, POLICY['zones'][ZONE])
        with patch.object(api, 'request', return_value=dict(result={'id': second['id']})) as request:
            api.publish(POLICY['zones'][ZONE], second, body(values()))
            self.assertEqual(request.call_args.args[1:3], ('/dns_records/' + second['id'], 'PATCH'))

    def test_installer_does_not_infer_other_domains_or_internal_access(self):
        with self.assertRaises(RuntimeError):
            enable.grants(CONFIG, MARKER, ['private.example.net=' + ZONE_ID], False)
        with self.assertRaises(RuntimeError):
            enable.grants(CONFIG, MARKER, ['unlisted.net=' + ZONE_ID], False)
        with self.assertRaises(RuntimeError):
            enable.grants(CONFIG, dict(MARKER, initial_account='08080808-2222-4333-8444-555555555555'),
                          [ZONE + '=' + ZONE_ID], False)
        read = enable.grants(CONFIG, MARKER, [ZONE + '=' + ZONE_ID], True)
        self.assertEqual(read['zones'][ZONE]['commands'], [])

    def test_client_and_live_socket_round_trip(self):
        def serve(listener):
            for _ in range(3):
                conn, _ = listener.accept()
                with conn:
                    dns.serve(conn, self.worker)
        import struct
        original = struct.unpack
        def peer(fmt, value):
            if fmt == 'iII':
                return 0, (0 if threading.current_thread() is threading.main_thread() else 10001), 0
            return original(fmt, value)
        with tempfile.TemporaryDirectory() as tmp, socket.socket(socket.AF_UNIX) as sock:
            path = str(Path(tmp)/'dns.sock')
            sock.bind(path)
            sock.listen()
            with patch.object(client, 'SOCKET', path), patch('struct.unpack', side_effect=peer):
                thread = threading.Thread(target=serve, args=(sock,), daemon=True)
                thread.start()
                grant = dict(dns=['first'])
                row = client.view(grant, OWNER)[1]
                _, state = client.prepare(grant, OWNER, row['id'], dns.COMMANDS[2], {})
                self.assertIn('confirmed', client.confirm(grant, OWNER, state, time.time() + 20))
                thread.join(1)
                self.assertFalse(thread.is_alive())
