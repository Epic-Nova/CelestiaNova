"""Basic Stalwart controls for the owner management worker on Ubuntu 22.04.

The caller authorizes the owner and holds the deployment lock for writes.
Use only the pinned local container and its own loopback JMAP listener. Neither
the Stalwart management credential nor the JMAP response crosses the socket.
"""
import base64
import hashlib
import json
import os
import re
import secrets
import stat
import subprocess
import time
from pathlib import Path

ROOT = Path('/etc/celestia-owner')
ZONE = re.compile(r'(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}')
IDENTIFIER = re.compile(r'[A-Za-z0-9_][A-Za-z0-9_-]{0,63}')
FIELDS = {'mail.domain-create': set(), 'mail.user-create': {'name'}, 'mail.user-password': {'user'}}
DOMAIN = 'x:Domain'
ACCOUNT = 'x:Account'
PROPERTIES = {
    DOMAIN: ['id', 'name', 'enable'],
    ACCOUNT: ['id', 'name', '@type', 'domainId', 'createdAt', 'roles', 'permissions',
              'memberGroupIds', 'memberTenantId', 'externalId'],
}
FORMAT = ('{{.Name}} {{.Id}} {{.Image}} {{.State.Status}} {{.Config.User}} {{.HostConfig.Privileged}} '
          '{{(index .NetworkSettings.Networks "cn-data").IPAddress}} {{index .Config.Labels "celestia.bootstrap"}}')


def check(ok):
    if not ok:
        raise ValueError('Check the approved domain, Stalwart installation and current mailbox list.')


def private(folder, name, maximum):
    path = folder / name
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), 'rb') as f:
        info = os.fstat(f.fileno())
        check(stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and info.st_uid == 0
              and stat.S_IMODE(info.st_mode) == 0o600 and 0 < info.st_size <= maximum)
        value = f.read(maximum + 1)
        check(len(value) == info.st_size)
        return value


def domains(marker):
    folder = ROOT/'mail-setup'
    for path in (ROOT, folder):
        info = path.lstat()
        check(path.resolve(strict=True) == path and stat.S_ISDIR(info.st_mode) and info.st_uid == 0
              and stat.S_IMODE(info.st_mode) == 0o700)
    legacy = ['epicnova.net'] if marker['sources']['auth-api']['domain'] == 'auth.api.epicnova.net' else []
    extra = json.loads(private(folder, 'domains.json', 8192)) if os.path.lexists(folder/'domains.json') else []
    approved = set()
    for names in (marker.get('mail_domains', legacy), extra):
        check(isinstance(names, list) and len(names) <= 32 and len(set(names)) == len(names)
              and all(isinstance(d, str) and len(d) <= 144 and ZONE.fullmatch(d) for d in names))
        approved.update(names)
    return sorted(approved)


def mailbox(name):
    return (isinstance(name, str) and re.fullmatch('[a-z0-9._-]{1,64}', name) and name != 'admin'
            and not name.startswith('.') and not name.endswith('.') and '..' not in name)


def ordinary(row):
    # Leave administrators, custom grants, group/tenant members, external
    # identities and accounts with explicit login policies in Stalwart.
    return (row.get('@type') == 'User' and row.get('roles') == {'@type': 'User'}
            and row.get('permissions') == {'@type': 'Inherit'}
            and row.get('memberGroupIds') in ({}, []) and row.get('memberTenantId') is None
            and row.get('externalId') is None and mailbox(row.get('name')))


class Registry:
    def __init__(self, marker, seconds, until=None):
        self.deadline = time.monotonic() + seconds
        self.until = until
        pin = marker['images']['stalwart']
        check(re.fullmatch('sha256:[0-9a-f]{64}', pin))
        metadata = self.run('inspect', '--type=container', '--format', FORMAT, 'cn-owner-stalwart')
        name, cid, image, state, user, privileged, ip, label = metadata.decode('ascii').split()
        check(name == '/cn-owner-stalwart' and re.fullmatch('[a-f0-9]{64}', cid) and image == pin
              and state == 'running' and user == '2000:2000' and privileged == 'false'
              and ip == '172.30.240.14' and re.fullmatch('[a-f0-9]{32}', label))
        self.cid = cid
        folder = ROOT/'mail-setup'
        check(private(folder, 'ready', 8) == b'ok')
        auth = json.loads(private(folder, 'admin.json', 4096))
        check(auth['username'] == 'admin@epicnova.net' and 1 <= len(auth['secret']) <= 512
              and auth['secret'].isprintable())
        self.authorization = base64.b64encode((auth['username'] + ':' + auth['secret']).encode()).decode()

    def remaining(self):
        left = self.deadline - time.monotonic()
        if self.until is not None:
            left = min(left, self.until - time.time())
        check(left > .05)
        return left

    def run(self, *args, data=None):
        result = subprocess.run(['/usr/bin/docker', *args], input=data, timeout=self.remaining(),
                                env={'PATH': '/usr/bin:/bin'}, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        check(result.returncode == 0 and len(result.stdout) <= 1048576)
        return result.stdout

    def call(self, calls):
        # Only the protected stdin stream transports the Basic header and JSON
        # body. Pin by immutable container ID even if the name is reused.
        methods = [[method, fields, str(i)] for i, (method, fields) in enumerate(calls)]
        document = json.dumps({'using': ['urn:ietf:params:jmap:core', 'urn:stalwart:jmap'],
                               'methodCalls': methods}, separators=(',', ':'))
        config = ('header = "Authorization: Basic ' + self.authorization + '"\ndata = ' + json.dumps(document) + '\n')
        raw = self.run('exec', '-i', '--user', '2000:2000', self.cid, '/usr/bin/curl', '-q', '--noproxy', '*',
                       '--fail', '--silent', '--max-time', '%.3f' % self.remaining(), '--max-filesize', '1048576',
                       '--config', '-', '-H', 'Content-Type: application/json', 'http://127.0.0.1:8080/jmap/',
                       data=config.encode())
        responses = json.loads(raw)['methodResponses']
        check(isinstance(responses, list) and len(responses) == len(methods))
        for (wanted, _, tag), (name, body, actual) in zip(methods, responses):
            check(name == wanted and actual == tag and isinstance(body, dict))
        return [r[1] for r in responses]

    def rows(self):
        # Collect both ID sets before requesting the exact properties in bounded
        # pages. Partial, concurrent or truncated reads must never authorize edits.
        replies = self.call([(kind + '/query', {'limit': 300, 'calculateTotal': True}) for kind in PROPERTIES])
        pages = []
        for kind, reply in zip(PROPERTIES, replies):
            ids = reply['ids']
            check(isinstance(ids, list) and len(ids) == reply['total'] <= 300 and len(set(ids)) == len(ids)
                  and all(IDENTIFIER.fullmatch(i) for i in ids))
            for pos in range(0, len(ids), 50):
                pages.append((kind, ids[pos:pos + 50]))
        results = {DOMAIN: [], ACCOUNT: []}
        if pages:
            requests = [(k + '/get', {'ids': ids, 'properties': PROPERTIES[k]}) for k, ids in pages]
            for (kind, ids), reply in zip(pages, self.call(requests)):
                entries = reply['list']
                check(not reply.get('notFound') and len(entries) == len(ids)
                      and {entry['id'] for entry in entries} == set(ids))
                results[kind].extend(entries)
        return results

    def reset(self, user, secret):
        # Stalwart 1.4 exposes credentials as a map of numeric slots. Update only
        # the password's secret and preserve OTP, app passwords, passkeys and expiry.
        uid = user['id']
        args = {'ids': [uid], 'properties': [*PROPERTIES[ACCOUNT], 'credentials']}
        result, = self.call([(ACCOUNT + '/get', args)])
        current, = result['list']
        credentials = current.pop('credentials')
        check(not result.get('notFound') and current == user and ordinary(current) and isinstance(credentials, dict))
        slot, = [key for key, entry in credentials.items() if entry['@type'] == 'Password']
        check(re.fullmatch('[0-9]{1,10}', slot))
        patch = {'credentials/' + slot + '/secret': secret}
        result, = self.call([(ACCOUNT + '/set', {'update': {uid: patch}})])
        check(not result.get('notUpdated') and set(result['updated']) == {uid})

    def create(self, kind, data):
        result, = self.call([(kind + '/set', {'create': {'entry': data}})])
        check(not result.get('notCreated') and set(result['created']) == {'entry'}
              and IDENTIFIER.fullmatch(result['created']['entry']['id']))


def snapshot(registry, approved):
    rows = registry.rows()
    result = {}
    for domain in approved:
        matches = [r for r in rows[DOMAIN] if r['name'].lower() == domain]
        check(len(matches) <= 1)
        current = matches[0] if matches else None
        if current and (current['name'] != domain or current['enable'] is not True):
            continue
        accounts = {r['id']: r for r in rows[ACCOUNT] if current and r.get('domainId') == current['id']}
        local = {}
        for row in accounts.values():
            name = row['name'].lower()
            check(name not in local)
            local[name] = row
        version = json.dumps([registry.cid, domain, current, accounts], separators=(',', ':'), sort_keys=True)
        result[domain] = (current, local, hashlib.sha256(version.encode()).hexdigest())
    return result


def inventory(marker):
    try:
        approved = domains(marker)
        if not approved:
            return {}
        info = snapshot(Registry(marker, 1.4), approved)
        result = {}
        for domain, (current, local, revision) in info.items():
            users = sorted(name for name, row in local.items() if ordinary(row))
            check(len(users) <= 250)
            result[domain] = {'present': bool(current), 'users': users, 'revision': revision}
        return result
    except Exception:
        # A fixed unavailable status lets the dashboard keep other controls active.
        raise ValueError('Mail inventory unavailable.') from None


def apply(marker, domain, revision, action, fields, until):
    try:
        now = time.time()
        check(type(until) in (int, float) and now < until <= now + 31)
        check(action in FIELDS and isinstance(fields, dict) and set(fields) == FIELDS[action]
              and all(mailbox(value) for value in fields.values()))
        check(domain in domains(marker) and re.fullmatch('[a-f0-9]{64}', revision))
        registry = Registry(marker, 3.8, until)
        current, local, latest = snapshot(registry, [domain])[domain]
        check(latest == revision)
        if action == 'mail.domain-create':
            check(not current)
            data = {field: {'@type': 'Manual'} for field in ('certificateManagement', 'dnsManagement', 'dkimManagement')}
            registry.create(DOMAIN, dict(data, name=domain))
            return {'message': 'Created mail domain.'}
        check(current)
        secret = secrets.token_urlsafe(32)
        if action == 'mail.user-create':
            name = fields['name']
            check(name not in local)
            registry.create(ACCOUNT, {'@type': 'User', 'name': name, 'domainId': current['id'],
                                      'roles': {'@type': 'User'},
                                      'credentials': {'0': {'@type': 'Password', 'secret': secret}}})
            return {'message': 'Created mailbox.', 'credential': secret}
        user = local[fields['user']]
        check(ordinary(user))
        registry.reset(user, secret)
        return {'message': 'Changed mailbox password.', 'credential': secret}
    except Exception:
        # Never pass a registry rejection, JSON document or generated secret to a log.
        raise ValueError('Mail action unconfirmed. Refresh Stalwart before retrying.') from None
