"""One serial, unprivileged Cloudflare broker with a fixed, host-only zone grant."""
import base64
import hashlib
import http.client
import ipaddress
import json
import os
from pathlib import Path
import re
import secrets
import socket
import ssl
import struct
import time

ID = re.compile('[a-f0-9]{32}')
LABEL = re.compile(r'[a-z0-9_](?:[a-z0-9_-]{0,61}[a-z0-9_])?')
COMMANDS = ('dns.record.add', 'dns.record.edit', 'dns.record.remove')
NETWORKS = {'first', 'second', 'third'}
LIMIT = 1024
MAX_REPLY = 5 * 1024 * 1024


class Conflict(Exception):
    pass


def check(ok):
    if not ok:
        raise ValueError('Invalid DNS request')


def allowed(ok):
    if not ok:
        raise PermissionError


def current(ok):
    if not ok:
        raise Conflict


def digest(item):
    return hashlib.sha256(json.dumps(item, sort_keys=True, separators=(',', ':'), allow_nan=False).encode()).hexdigest()


def domain(value, owner=False):
    name = value.lower().removesuffix('.')
    parts = name.split('.')
    check(0 < len(name) <= 253 and len(parts) >= 2 and name.isascii())
    check(all((owner and not i and word == '*') or LABEL.fullmatch(word)
              for i, word in enumerate(parts)))
    return name


def inside(name, zone):
    return name == zone or name.endswith('.' + zone)


def owner(name, zone):
    if name == '@':
        return zone
    if not name.endswith('.') and not inside(name.lower(), zone):
        name += '.' + zone
    result = domain(name, owner=True)
    check(inside(result, zone))
    return result


def numeric(value, low, high, decimal=False):
    check(re.fullmatch(r'-?[0-9]{1,10}(?:\.[0-9]{1,3})?' if decimal else r'[0-9]{1,10}', value))
    number = float(value) if decimal else int(value)
    check(low <= number <= high)
    return number


def quoted(value):
    text, at = json.JSONDecoder().raw_decode(value)
    check(isinstance(text, str) and text.isprintable())
    return text, value[at:].lstrip()


def txt(value):
    if value.startswith('"'):
        segments = []
        while value:
            text, value = quoted(value)
            check(len(text.encode()) <= 255)
            segments.append(text)
    else:
        segments = ['']
        for character in value:
            if len((segments[-1] + character).encode()) > 255:
                segments.append('')
            segments[-1] += character
    return ' '.join(json.dumps(s, ensure_ascii=False) for s in segments)


def part(kind, value):
    maximum = {'byte': 255, 'word': 65535, 'selector': 1, 'usage': 3,
               'match': 2, 'lat': 90, 'long': 180, 'minute': 59}
    if kind in maximum:
        return numeric(value, 0, maximum[kind])
    if kind in ('metres', 'alt', 'second'):
        bounds = {'metres': (0, 90000000), 'alt': (-100000, 42849672.95), 'second': (0, 59.999)}
        return numeric(value, *bounds[kind], decimal=True)
    if kind == 'protocol':
        return numeric(value, 3, 3)
    if kind in ('ns', 'ew'):
        check(value in list(kind.upper()))
    elif kind in ('ipv4', 'ipv6'):
        ip = ipaddress.ip_address(value)
        check('%' not in value and ip.version == int(kind[-1]) and not ip.is_multicast)
        return str(ip)
    elif kind in ('domain', 'target'):
        if kind == 'target' and value == '.':
            return '.'
        return domain(value)
    elif kind == 'hex':
        check(re.fullmatch(r'(?:[a-fA-F0-9]{2})+', value))
        return value.upper()
    elif kind == 'base64':
        check(value and base64.b64encode(base64.b64decode(value, validate=True)).decode() == value)
    elif kind == 'caa':
        check(re.fullmatch('[a-zA-Z0-9]{1,15}', value))
    elif kind == 'text':
        check(value and '"' not in value)
    elif kind == 'txt':
        return txt(value)
    elif kind == 'uri':
        check(re.fullmatch(r'[A-Za-z][A-Za-z0-9+.-]*:[^\s"]+', value))
    elif kind == 'params':
        check(not value or re.fullmatch(r'[a-z0-9-]+(?:[= ].+)?', value))
    else:
        raise ValueError
    return value


def content(rule, value):
    result = {}
    if rule.get('priority'):
        priority, _, value = value.partition(' ')
        result['priority'] = part('word', priority)
    if 'content' in rule:
        result['content'] = part(rule['content'], value)
    else:
        data = result['data'] = {}
        for key, kind in rule['data'].items():
            if kind == 'quoted':
                data[key], value = quoted(value)
                continue
            if kind in ('text', 'params'):
                raw, value = value, ''
            else:
                raw, _, value = value.partition(' ')
            data[key] = part(kind, raw)
        check(not value)
    return result


def fields_for(record, rule):
    if 'content' in rule:
        value = record['content']
    else:
        words = []
        for key, kind in rule['data'].items():
            raw = record['data'][key]
            words.append(json.dumps(raw, ensure_ascii=False) if kind == 'quoted' else str(raw))
        value = ' '.join(words).rstrip()
    if rule.get('priority'):
        value = str(record['priority']) + ' ' + value
    return dict(name=record['name'], type=record['type'], value=value, ttl=str(record['ttl']),
                proxy='Proxied' if record.get('proxied') else 'DNS only', comment=record.get('comment') or '')


def writable(name, zone, grant):
    if not inside(name, zone) or (name != zone and not grant['subdomains']):
        return False
    if any(inside(name, child) for child in grant['exclude']):
        return False
    if name.startswith('*.') and any(inside(child, name[2:]) for child in grant['exclude']):
        return False
    return not name.startswith('_acme-challenge.')


def payload(schema, zone, grant, fields):
    check(isinstance(fields, dict) and set(fields) == {f['id'] for f in schema['fields']})
    for field in schema['fields']:
        value = fields[field['id']]
        check(isinstance(value, str) and value.isprintable() and (value or not field['required']))
        if field['type'] == 'text':
            check(len(value.encode()) <= field['max'])
        if 'options' in field:
            check(value in field['options'])
    kind = fields['type']
    check(kind in schema['types'])
    rule = schema['types'][kind]
    name = owner(fields['name'], zone)
    allowed(writable(name, zone, grant))
    check(kind != 'NS' or name != zone)
    if kind == 'SRV':
        check(re.match(r'^_[a-z0-9-]+\._[a-z0-9-]+\.', name))
    body = content(rule, fields['value'])
    check(kind != 'CNAME' or name != body['content'])
    if kind in ('A', 'AAAA'):
        check(ipaddress.ip_address(body['content']).is_global)
    if kind == 'DS':
        data = body['data']
        check(len(data['digest']) == {1: 40, 2: 64, 4: 96}.get(data['digest_type']))
    if kind == 'SSHFP':
        data = body['data']
        check(len(data['fingerprint']) == {1: 40, 2: 64}.get(data['type']))
    if kind in ('TLSA', 'SMIMEA') and body['data']['matching_type']:
        check(len(body['data']['certificate']) == 64 * body['data']['matching_type'])
    ttl = numeric(fields['ttl'], 1, 86400)
    check(ttl == 1 or ttl >= 60)
    if rule.get('proxy'):
        body['proxied'] = fields['proxy'] == 'Proxied'
        if body['proxied']:
            ttl = 1
    else:
        check(fields['proxy'] == 'DNS only')
    return dict(body, name=name, type=kind, ttl=ttl, comment=fields['comment'])


class Cloudflare:
    """No caller-supplied path, redirects, proxy configuration or endpoint."""
    def __init__(self, token):
        check(re.fullmatch('[a-zA-Z0-9_-]{20,128}', token))
        self.headers = {'Authorization': 'Bearer ' + token, 'Accept': 'application/json',
                        'Content-Type': 'application/json'}
        self.connection = http.client.HTTPSConnection('api.cloudflare.com', timeout=2,
                                                      context=ssl.create_default_context())

    def request(self, zone_id, suffix='', method='GET', body=None):
        check(ID.fullmatch(zone_id))
        try:
            self.connection.request(method, '/client/v4/zones/' + zone_id + suffix,
                                    json.dumps(body).encode() if body is not None else None, self.headers)
            response = self.connection.getresponse()
            raw = response.read(MAX_REPLY + 1)
            if (response.status < 200 or response.status >= 300 or len(raw) > MAX_REPLY or
                    response.headers.get_content_type() != 'application/json'):
                raise OSError
            data = json.loads(raw)
            if data.get('success') is not True:
                raise OSError
            return data
        except (http.client.HTTPException, OSError, ValueError):
            self.connection.close()
            raise OSError('Cloudflare did not confirm the operation') from None

    def snapshot(self, zone, grant):
        identifier = grant['id']
        info = self.request(identifier)['result']
        current(info['name'] == zone and info['id'] == identifier and info['status'] == 'active'
                and sorted(info['name_servers']) == sorted(grant['nameservers']))
        records = []
        for page in range(1, 4):
            result = self.request(identifier, '/dns_records?per_page=500&page=' + str(page))
            pagination = result['result_info']
            rows = result['result']
            current(isinstance(rows, list) and pagination['page'] == page and pagination['count'] == len(rows)
                    and pagination['total_count'] <= LIMIT and 0 <= pagination['total_pages'] <= 3)
            for record in rows:
                current(re.fullmatch('[A-Z0-9-]{1,32}', record['type'])
                        and ID.fullmatch(record['id']) and inside(domain(record['name'], owner=True), zone)
                        and record.get('zone_id', identifier) == identifier)
            records.extend(rows)
            if page >= pagination['total_pages']:
                break
        current(len(records) == pagination['total_count'] == len({r['id'] for r in records}))
        return sorted(records, key=lambda row: (row['name'], row['type'], row['id']))

    def publish(self, grant, before, body):
        method = 'POST' if not before else ('PATCH' if body else 'DELETE')
        suffix = '/dns_records'
        if before:
            check(ID.fullmatch(before['id']))
            suffix += '/' + before['id']
        if body and not body['comment'] and not (before and before.get('comment')):
            body = {key: value for key, value in body.items() if key != 'comment'}
        result = self.request(grant['id'], suffix, method, body)['result']
        current(ID.fullmatch(result['id']) and (not before or result['id'] == before['id']))
        return result['id']


def attrs(values):
    return [{'label': key, 'value': str(value)} for key, value in values]


def action(schema, command, existing=None):
    if command == COMMANDS[2]:
        return dict(id=command, label='Delete record', fields=[], danger=True)
    inputs = []
    for field in schema['fields']:
        spec = dict(field)
        key = field['id']
        if key == 'type':
            spec['options'] = [existing['type']] if existing else list(schema['types'])
            if not existing:
                spec['optionHints'] = {name: rule['hint'] for name, rule in schema['types'].items()}
        if key == 'proxy' and not existing:
            spec['enabledWhen'] = dict(field='type', values=[
                name for name, rule in schema['types'].items() if rule.get('proxy')])
        if existing:
            spec['value'] = existing[key]
            rule = schema['types'][existing['type']]
            if key == 'value':
                spec['label'] = rule['hint']
            if key == 'proxy' and not rule.get('proxy'):
                spec['options'] = ['DNS only']
        inputs.append(spec)
    return dict(id=command, label='Edit record' if existing else 'Add record', fields=inputs)


def revision(zone, grant, records):
    return digest([zone, grant, records])


def resource_id(version, identifier):
    return 'dns:' + digest([version, identifier])


def line(fields):
    ttl = fields['ttl'] if fields['ttl'] != '1' else 'Auto'
    return ('{type} {name} → {value} · TTL '.format(**fields) + ttl + ' · ' + fields['proxy']
            + (' · ' + fields['comment'] if fields['comment'] else ''))


def resources(schema, zone, grant, records):
    version = revision(zone, grant, records)
    commands = grant['commands']
    base = dict(network=grant['network'], section='dns', status='healthy')
    details = [('Zone', zone), ('Provider', 'Cloudflare')]
    hints = [(key, rule['hint']) for key, rule in schema['types'].items()]
    yield dict(base, id=resource_id(version, None), name=zone, kind='Cloudflare zone',
               detail='Public DNS · revision ' + version[:12],
               attributes=attrs(details + [('Nameservers', ', '.join(grant['nameservers'])),
                                           ('Records', len(records)), ('TTL', '1 = Auto, or 60–86400 seconds')] + hints),
               actions=[action(schema, COMMANDS[0])] if COMMANDS[0] in commands else []), None
    for record in records:
        name, kind = record['name'], record['type']
        if not writable(name, zone, grant):
            continue
        row = dict(base, id=resource_id(version, record['id']), name=name, kind=kind,
                   attributes=attrs(details + [('Name', name), ('Type', kind)]), actions=[])
        meta = record.get('meta') or {}
        managed = (record.get('locked') or (kind in ('NS','SOA') and name == zone)
                   or not isinstance(meta, dict) or any(meta.get(key) for key in
                   ('auto_added', 'managed_by_apps', 'managed_by_argo_tunnel', 'managed_by_cloudflare')))
        try:
            check(not managed)
            values = fields_for(record, schema['types'][kind])
            payload(schema, zone, grant, values)
            row['attributes'].extend(attrs([('Value', values['value']),
                                            ('TTL', 'Auto' if values['ttl'] == '1' else values['ttl']),
                                            ('Proxy', values['proxy']), ('Comment', values['comment'])]))
            row.update(detail=line(values),
                       actions=[action(schema, cmd, values) for cmd in COMMANDS[1:] if cmd in commands])
        except (ValueError, KeyError, TypeError, AttributeError):
            # Unknown or provider-managed records remain visible without granting
            # destructive actions or accepting their data as defaults.
            row['attributes'].extend(attrs([('Access', 'Cloudflare managed' if managed else 'Unsupported format'),
                                            ('TTL', 'Auto' if record.get('ttl') == 1 else record.get('ttl', '')),
                                            ('Proxy', 'Proxied' if record.get('proxied') else 'DNS only')]))
            value = record.get('content')
            try:
                value = fields_for(record, schema['types'][kind])['value']
            except (KeyError, TypeError, AttributeError, ValueError):
                pass
            if isinstance(value, str) and value.isprintable() and len(value.encode()) <= 8192:
                row['attributes'].append(dict(label='Value', value=value))
            row.update(detail='Read only · provider-managed or unsupported format', status='unknown')
        yield row, record


def compatible(records, before, body):
    if before:
        check(before['type'] == body['type'])
        if before.get('proxiable') is False:
            check(not body.get('proxied'))
    for other in records:
        if other == before or other['name'] != body['name']:
            continue
        kinds = {other['type'], body['type']}
        check('NS' not in kinds or kinds == {'NS'} or kinds == {'NS', 'DS'})
        check('CNAME' not in kinds or (not kinds.intersection({'A', 'AAAA'}) and len(kinds) > 1))
        if len(kinds) == 1:
            check(any(other.get(k) != body[k] for k in ('data', 'content', 'priority') if k in body))


class Broker:
    def __init__(self, schema, policy, api):
        check(schema['schema_version'] == policy['schema_version'] == 1
              and schema['provider'] == policy['provider'] == 'cloudflare')
        check(1 <= len(policy['zones']) <= 32)
        for zone, grant in policy['zones'].items():
            check(zone == domain(zone) and grant['network'] in NETWORKS and ID.fullmatch(grant['id'])
                  and isinstance(grant['commands'], list) and set(grant['commands']) <= set(COMMANDS)
                  and type(grant['subdomains']) is bool and isinstance(grant['exclude'], list)
                  and len(set(grant['nameservers'])) == len(grant['nameservers']) == 2
                  and all(re.fullmatch(r'[a-z0-9-]+\.ns\.cloudflare\.com', n) for n in grant['nameservers']))
        self.schema, self.policy, self.api = schema, policy, api
        self.cache = {}
        self.pending = {}

    def load(self, zone, grant, fresh=False):
        cached = self.cache.get(zone)
        if not fresh and cached and cached[0] > time.monotonic():
            return cached[1]
        rows = self.api.snapshot(zone, grant)
        self.cache[zone] = (time.monotonic() + 15, rows)
        return rows

    def prepare(self, request, visible):
        command, fields = request['command'], request['fields']
        check(command in COMMANDS and isinstance(fields, dict))
        for zone, grant in visible.items():
            records = self.load(zone, grant)
            for row, before in resources(self.schema, zone, grant, records):
                if row['id'] != request['id']:
                    continue
                allowed(any(a['id'] == command for a in row['actions']))
                preview = 'Cloudflare · ' + zone + ' · '
                if command == COMMANDS[2]:
                    check(not fields)
                    body = None
                    preview += 'Delete ' + row['detail']
                else:
                    body = payload(self.schema, zone, grant, fields)
                    compatible(records, before, body)
                    if before:
                        preview += 'Replace ' + row['detail'] + ' with '
                    else:
                        preview += 'Create '
                    preview += line(fields_for(body, self.schema['types'][body['type']]))
                check(len(preview.encode()) <= 4096)
                now = time.monotonic()
                self.pending = {key: data for key, data in self.pending.items() if data[0] > now}
                current(len(self.pending) < 128)
                ticket = secrets.token_urlsafe(32)
                self.pending[ticket] = (now + 30, zone, command, revision(zone, grant, records), before, body)
                return dict(ticket=ticket, preview=preview)
        raise Conflict

    def confirm(self, request, visible):
        ticket, until = request['ticket'], request['until']
        check(isinstance(ticket, str) and type(until) in (float, int))
        pending = self.pending.pop(ticket, None)
        current(pending and time.time() < until <= time.time() + 31)
        deadline, zone, command, fingerprint, before, body = pending
        grant = visible.get(zone)
        allowed(grant and command in grant['commands'])
        current(deadline > time.monotonic())
        records = self.load(zone, grant, fresh=True)
        current(fingerprint == revision(zone, grant, records))
        current(time.monotonic() < deadline and time.time() < until)
        self.cache.pop(zone, None)
        # One mutation only. A timeout is ambiguous and must never be retried.
        identifier = self.api.publish(grant, before, body)
        rows = self.load(zone, grant, fresh=True)
        saved = next((r for r in rows if r['id'] == identifier), None)
        if body is None:
            current(saved is None)
        else:
            current(saved and saved['type'] == body['type'])
            actual = fields_for(saved, self.schema['types'][body['type']])
            current(payload(self.schema, zone, grant, actual) == body)
        return 'Cloudflare confirmed the record change for ' + zone + '. Resolver caches may take longer.'

    def handle(self, request):
        allowed(request['account'] == self.policy['account'])
        networks = request['networks']
        allowed(isinstance(networks, list) and set(networks) <= NETWORKS | {'internal'})
        visible = {zone: grant for zone, grant in self.policy['zones'].items() if grant['network'] in networks}
        allowed(visible)
        base = {'op', 'networks', 'account'}
        if request['op'] == 'view':
            check(set(request) == base)
            items = []
            for zone, grant in sorted(visible.items()):
                items.extend(row for row, _ in resources(self.schema, zone, grant, self.load(zone, grant)))
                check(len(items) <= LIMIT)
            return items
        if request['op'] == 'prepare':
            check(set(request) == base | {'id', 'command', 'fields'})
            return self.prepare(request, visible)
        check(request['op'] == 'confirm' and set(request) == base | {'ticket', 'until'})
        return self.confirm(request, visible)


def serve(conn, broker):
    conn.settimeout(1)
    _, uid, _ = struct.unpack('iII', conn.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12))
    allowed(uid == 10001)
    with conn.makefile('rb') as stream:
        packet = stream.readline(8193)
    check(len(packet) <= 8192 and packet.endswith(b'\n'))
    try:
        result = dict(ok=broker.handle(json.loads(packet)))
    except Conflict:
        result = dict(error='conflict')
    except PermissionError:
        result = dict(error='denied')
    except (ValueError, KeyError, TypeError, AttributeError, RecursionError):
        result = dict(error='invalid')
    except OSError:
        result = dict(error='unavailable')
    data = json.dumps(result, ensure_ascii=False, separators=(',', ':')).encode() + b'\n'
    check(len(data) <= MAX_REPLY)
    conn.sendall(data)


def main():
    check(os.environ.get('LISTEN_FDS') == '1' and os.environ.get('LISTEN_PID') == str(os.getpid()))
    folder = Path(os.environ['CREDENTIALS_DIRECTORY'])
    schema = json.loads(Path(__file__).with_name('owner_dns_records.json').read_bytes())
    policy = json.loads((folder/'policy').read_bytes())
    api = Cloudflare((folder/'token').read_text('ascii').strip())
    broker = Broker(schema, policy, api)
    with socket.socket(fileno=3) as listener:
        while True:
            conn, _ = listener.accept()
            with conn:
                try:
                    serve(conn, broker)
                except (ValueError, OSError, TypeError, KeyError):
                    continue


if __name__ == '__main__':
    main()
