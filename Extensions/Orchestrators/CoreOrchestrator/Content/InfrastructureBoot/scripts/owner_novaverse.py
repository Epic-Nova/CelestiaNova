"""Shared NovaVerse configuration for the paired Ubuntu owner images."""
import contextlib
import fcntl
import hashlib
import json
import os
import re
import secrets
import stat
import tempfile
import uuid
from pathlib import Path

ROLE = 'novaverse'
AUTH = 'auth-api'
HOST = 'epicnova.net'
AUTH_HOST = 'auth.api.epicnova.net'
ALIAS = AUTH_HOST + ':172.30.241.1'
MAIL_ALIAS = 'mlsrv1.epicnova.net:172.30.240.14'
SECRET = 'novaverse-client-secret'
INBOX = 'NOVAVERSE_INBOX_CLIENT_IDS'
REGISTRATION = 'NOVAVERSE_REGISTRATION_CLIENT_ID'
SUBJECTS = 'EPICNOVA_TEAM_SUBJECTS'
NAME = 'cn-owner-' + ROLE
PREVIOUS = ('f69c42506cd39b1e0a0d926d8830fb0a85ce6d42b68e3f7e8c487d25221cf7c8',
               '5236d67c3b41003f13224b423ebd85588ff7c92cc52962c8bcc9355693202b7e',
            '2b5679f4b86042a3517bebb2a60f2fe3b27af7b9cd1f6f0d0fbf050544b61f8a',
            '92d558483ac75009d81a88e0498d2fbb250d2c8cce51f7ad8b14115093d545fd')
# The exact listener and the source-specific rule are both required. In
# particular the public /api/v1/ ACL must remain exclusive to the portal.
STATUS_READ = '|network-admin/applications|authorisation/list|account/settings/status-roles'
DENY_STATUS = 'location ^~ /api/status/health-probes/ { return 404; }'
READ = 'authentication/bootstrap|authentication-providers/contracts' + STATUS_READ
STATUS = '\n'.join('location ^~ /api/status/' + uri + '/ { allow 172.30.242.10; deny all; '
                   'proxy_pass http://172.30.240.11:8080; }' for uri in ('network-admin','network-policy'))
WRITE = ('authentication/exchange|authentication/challenges'
         '(/[A-Za-z0-9_-]{43}/steps/(password|totp|profile-selection))?'
         '|internal/novaverse/inbox/attachments/(read|store)'
         '|internal/novaverse/invitations/claim|internal/novaverse/team/access')
PRIVATE = '\n'.join(
    'location ~ "^/api/v1/(' + paths + ')$" { if ($request_uri != $uri) { return 404; } '
    'allow 172.30.241.22; deny all; limit_except ' + method + ' { deny all; } '
    'proxy_pass http://172.30.240.10:8080; }' for paths, method in ((READ, 'GET'), (WRITE, 'POST')))
# The website's maintenance page must not replace the login flow's JSON errors.
API = 'location ^~ /api/nova-id/ { proxy_intercept_errors off; proxy_pass http://172.30.240.11:8080; }'
BOOTSTRAP = SEED = ''  # Set by bundle() on the Ubuntu host.


def check(ok, message):
    if not ok:
        raise RuntimeError(message)


def pins():
    path = Path(__file__).resolve().parents[1]/'examples/ubuntu22-owner.infraboot'
    return {n['id']: n['source'] for n in json.loads(path.read_bytes())['nodes'] if n['id'] in (ROLE, AUTH)}


def stock(name, source):
    repo, recipe, domain = {
        ROLE: ('Novaverse-Website', '@celestia/laravel', HOST),
        AUTH: ('Auth-API', '@celestia/auth', AUTH_HOST),
    }[name]
    return (source.get('repository') in [prefix + 'Epic-Nova/' + repo + '.git'
                                         for prefix in ('https://github.com/', 'git@github.com:')]
            and source.get('context') == '.' and source.get('dockerfile') == recipe
            and source.get('domain') == domain and source.get('port') == '8080'
            and re.fullmatch('[a-f0-9]{40}', source.get('ref', '')) is not None)


def bundle():
    """Package the reviewed local handlers alongside the self-contained receiver."""
    here = Path(__file__).resolve().parent
    helper = (here/'server-bootstrap/ubuntu22.sh').read_text().split("<<'PYTHON'\n", 1)[1].split("\nPYTHON\n", 1)[0] + '\n'
    php = (here/'owner_novaverse_client.php').read_text().removeprefix('<?php')
    return ('import sys, types\n'
            'website = types.ModuleType("owner_novaverse")\n'
            'sys.modules["owner_novaverse"] = website\n'
            f'exec({Path(__file__).read_bytes()!r}, website.__dict__)\n'
            f'website.BOOTSTRAP = {helper!r}\nwebsite.SEED = {php!r}\n').encode()


def initial(receiver, request):
    release = pins()
    if request.get('native_roles') and all(
            stock(name, request['sources'].get(name, {}))
            and request['sources'][name]['ref'] == release[name]['ref'] for name in (ROLE, AUTH)):
        request['novaverse_login'] = True
        return bundle() + receiver
    return receiver


def private(path, uid=0):
    info = path.lstat()
    check(path.resolve(strict=True) == path and stat.S_ISREG(info.st_mode) and info.st_nlink == 1
          and info.st_uid == uid and not info.st_mode & 0o077 and 0 < info.st_size <= 131072,
          'Expected intact private owner files.')
    return path.read_text()


def exclusive(path, data):
    """Make the one recoverable copy durable before provisioning either app."""
    with tempfile.NamedTemporaryFile('w', dir=path.parent, delete=False) as out:
        try:
            out.write(data)
            out.flush()
            os.fsync(out.fileno())
            os.link(out.name, path)
        finally:
            Path(out.name).unlink(missing_ok=True)
    fd = os.open(path.parent, os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def client(r, create=False):
    """Use only with the verified owner deployment lock held."""
    path = r.ROOT/'novaverse-client.json'
    if not os.path.lexists(path):
        check(create, 'Upgrade Auth API first. The NovaVerse client file is missing.')
        for name, prefix in ((ROLE, 'NOVA_ID_CLIENT_'), (AUTH, INBOX + '=')):
            env = r.ROOT/'env'/(name + '.env')
            check(not os.path.lexists(env) or not any(s.startswith(prefix) for s in private(env).splitlines()),
                  'Restore the original NovaVerse client file. Credentials cannot be adopted or rotated.')
        check(not os.path.lexists(r.ROOT/'secrets'/ROLE/SECRET), 'Restore the NovaVerse client file.')
        exclusive(path, json.dumps(dict(id=str(uuid.uuid4()), secret=secrets.token_urlsafe(32))) + '\n')
    pair = json.loads(private(path))
    check(set(pair) == {'id', 'secret'} and str(uuid.UUID(pair['id'], version=4)) == pair['id']
          and re.fullmatch('[A-Za-z0-9_-]{43}', pair['secret']), 'Invalid NovaVerse client file.')
    for field in ('id', 'secret'):
        other = private(r.ROOT/'secrets'/AUTH/('infra_portal_client_' + field)).strip()
        check(pair[field] != (other.lower() if field == 'id' else other), 'Portal credentials cannot be shared.')
    return pair


def variables(text):
    result = {}
    for line in text.splitlines():
        if line.startswith('#') or not line.strip():
            continue
        key, sep, value = line.partition('=')
        check(sep and re.fullmatch('[A-Za-z_][A-Za-z0-9_]*', key) and key not in result,
              'Unexpected or duplicate owner environment setting.')
        result[key] = value
    return result


def subjects(values):
    check(0 < len(values) <= 128 and len(set(values)) == len(values)
          and all(str(uuid.UUID(v)) == v and uuid.UUID(v).int != 0 for v in values),
          'Use unique canonical Nova ID account UUIDs.')
    return ','.join(values)


def configuration(text, pair, team=None):
    values = variables(text)
    settings = dict(STATUS_AUTH_API_REPORTER_SECRET_FILE='/run/secrets/auth-status-reporter',
                    STATUS_HISTORY_CONNECTION='status',
                    STATUS_GATEWAY_PROBE_HOST=AUTH_HOST, STATUS_GATEWAY_PROBE_IP='172.30.240.17',
                    NOVA_ID_AUTH_API_URL='https://' + AUTH_HOST, NOVA_ID_CLIENT_ID=pair['id'],
                    NOVA_ID_CLIENT_SECRET_FILE='/run/secrets/' + SECRET,
                    NOVA_ID_AUTO_PROVISION='true', NOVA_ID_LEGACY_LOCAL_AUTH_ENABLED='false',
                    NOVA_TRUSTED_PROXY='172.30.240.1', SESSION_DRIVER='database', SESSION_SECURE_COOKIE='true',
                    SANCTUM_STATEFUL_DOMAINS=HOST + ',www.' + HOST)
    check(values.get('APP_KEY') and not any(k.startswith('NOVA_ID_') and k not in settings
                                             for k in values), 'Check custom Nova ID settings and the APP_KEY.')
    check(all(values.get(k, v) == v for k, v in settings.items()),
          'Conflicting Nova ID, session or proxy setting. Review the installed environment.')
    if team is not None:
        if team:
            settings[SUBJECTS] = subjects(team)
        text = ''.join(line for line in text.splitlines(True) if not line.startswith(SUBJECTS + '='))
        values.pop(SUBJECTS, None)
    elif SUBJECTS in values:
        subjects(values[SUBJECTS].split(','))
    extra = ''.join(f'{k}={v}\n' for k, v in settings.items() if k not in values)
    return text.rstrip('\n') + '\n' + extra


def registration_grants(current, client):
    values = variables(current)
    for name in (INBOX, REGISTRATION):
        check(values.get(name, client) == client, 'Review conflicting NovaVerse grants.')
        if name not in values:
            current = current.rstrip('\n') + '\n' + name + '=' + client + '\n'
    return current


def provision_reporter(r, *, website=False):
    """A distinct ingest token, never the owner's or portal's credential."""
    path = r.ROOT/'status-client.json'
    auth = r.ROOT/'secrets'/AUTH
    site = r.ROOT/'secrets'/ROLE
    files = ('synthetic-probe.id', 'synthetic-probe.token', 'auth-status-reporter')
    if not os.path.lexists(path):
        check(not any(os.path.lexists(auth/f) for f in files) and not os.path.lexists(site/files[2]),
              'Restore the original status client. Credentials will not be rotated.')
        exclusive(path,json.dumps([str(uuid.uuid4()),secrets.token_hex(32),secrets.token_hex(32)]))
    values = json.loads(private(path))
    check(isinstance(values,list) and len(values)==3 and str(uuid.UUID(values[0],version=4))==values[0]
          and values[1]!=values[2] and all(re.fullmatch('[a-f0-9]{64}',s) for s in values[1:]),
          'Invalid owner status credentials.')
    for folder, name, value in ([(site,files[2],values[2])] if website else
                                [(auth,key,val) for key,val in zip(files,values)]):
        target = folder/name
        check(folder.resolve() == folder and folder.stat().st_uid in ((0,82) if website else (0,))
              and not folder.stat().st_mode & 0o077, 'Review status credential directory.')
        if not os.path.lexists(target):
            exclusive(target,value)
            if website and folder.stat().st_uid == 82:
                os.chown(target,82,-1)
        check(private(target,folder.stat().st_uid)==value,'Restore the original status credential.')


def mount(r, pair, *, create=True):
    folder = r.ROOT/'secrets'/ROLE
    if create:
        folder.mkdir(mode=0o700, exist_ok=True)
    check(folder.resolve() == folder and folder.stat().st_uid in (0, 82)
          and not folder.stat().st_mode & 0o077
          and all(p.name in (SECRET, 'stalwart-password', 'novaverse-mail.json', 'auth-status-reporter')
                  or (p.name == 'team-vpn.sock' and not p.is_symlink() and p.is_socket()
                      and p.stat().st_uid == 82 and stat.S_IMODE(p.stat().st_mode) == 0o600)
                  for p in folder.iterdir()),
          'Unexpected NovaVerse secret directory.')
    if os.path.lexists(folder/'novaverse-mail.json'):
        private(folder/'novaverse-mail.json', 82)
    if os.path.lexists(folder/'stalwart-password'):
        check(private(folder/'stalwart-password', 82).strip() != pair['secret'], 'Use a separate mail credential.')
    path = folder/SECRET
    if create and not os.path.lexists(path):
        exclusive(path, pair['secret'])
        if folder.stat().st_uid == 82:
            os.chown(path, 82, -1)
    check(private(path, path.lstat().st_uid) == pair['secret'] and path.lstat().st_uid in (0, 82),
          'Restore the original NovaVerse secret.')
    # The receiver chowns this read-only mount to the image's www-data user.


def prepare(r):
    pair = client(r, create=True)
    auth = r.ROOT/'env/auth-api.env'
    site = r.ROOT/'env/novaverse.env'
    updated = configuration(private(site), pair)
    current = private(auth)
    amended = registration_grants(current, pair['id'])
    if amended != current:
        r.put(auth, amended)
    mount(r, pair)
    provision_reporter(r, website=True)
    r.put(site, updated)


def register(r, apply=False):
    data = json.dumps(dict(client(r), apply=apply)).encode()
    try:
        result = r.run('docker', 'exec', '-i', '--user', 'www-data', '--workdir', '/srv/auth',
                       'cn-owner-auth-api', 'php', '-r', SEED, data=data, timeout=45)
    except RuntimeError:
        raise RuntimeError('Auth API rejected the website registration. Check for an existing client or grant.') from None
    check(result == 'ready', 'NovaVerse OAuth registration unavailable. Review the Auth allowlist and client.')


@contextlib.contextmanager
def bridge(r):
    """Verify the sealed baseline, apply just the website rule and roll it back with the site."""
    b = {'__name__': 'bootstrap'}
    exec(BOOTSTRAP, b)
    paths = [b[k] for k in ('HELPER', 'RULES', 'STATE')]
    with (b['BASE']/'lock').open('rb') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        helper, rules, original = [private(p) for p in paths]
        check(helper == BOOTSTRAP or hashlib.sha256(helper.encode()).hexdigest() in PREVIOUS,
              'Unrecognized server enrollment helper. No firewall changes.')
        state = json.loads(original)
        check(state['phase'] == 'locked', 'Finish owner enrollment first.')
        b['verify_control_plane'](state)
        if state['config'].get('novaverse_login') is True:
            yield
            return
        state['config']['novaverse_login'] = True
        updated = b['firewall'](state['config'], True)
        r.run('nft', '-c', '-f', '-', data=updated.encode())
        try:
            r.run('nft', '-f', '-', data=updated.encode())
            state['firewall'] = b['verified_rules']()
            for path, body in zip(paths, (BOOTSTRAP, updated, json.dumps(state) + '\n')):
                b['put'](path, body, 0o700 if path == b['HELPER'] else 0o600)
            b['verify_control_plane'](state)
            yield
        except BaseException:
            r.run('nft', '-f', '-', data=rules.encode())
            for path, body in zip(paths, (helper, rules, original)):
                b['put'](path, body, 0o700 if path == b['HELPER'] else 0o600)
            b['verify_control_plane'](json.loads(original))
            raise


PROBE = r"""
$step = 'startup';
try {
    require 'vendor/autoload.php';
    $app = require 'bootstrap/app.php';
    $app->make(Illuminate\Contracts\Console\Kernel::class)->bootstrap();
    $api = app(App\Services\NovaId\NovaIdApiClient::class);
    if (gethostbyname('auth.api.epicnova.net') !== '172.30.241.1') {
        exit('mapping');
    }
    if (config('nova-id.base_url') !== 'https://auth.api.epicnova.net'
        || config('nova-id.auto_provision') !== true || config('nova-id.legacy_local_auth_enabled')
        || config('session.driver') !== 'database' || ! config('session.secure')) {
        exit('settings');
    }
    $step = 'transport';
    $bootstrap = $api->bootstrap();
    $contracts = $api->contracts();
    if (! $bootstrap->ok() || $bootstrap->json('sign_in.enabled') !== true || ! $contracts->ok()
        || ! in_array('com.epicnova.authentication_provider.password',
            array_column($contracts->json('providers'), 'id'), true)) {
        exit('contracts');
    }
    if (isset($argv[1])) {
        // A random, unissued code must get past client authentication and fail at the code check.
        $step = 'exchange';
        $exchange = $api->exchangeIdentity(substr(bin2hex(random_bytes(22)), 0, 43));
        if ($exchange->status() !== 400 || $exchange->json('error.code') !== 'auth.invalid_authorization_code') {
            exit('exchange');
        }
        $step = 'inbox';
        $inbox = $api->inboxAttachments(false, [[
            'kind' => 'message', 'id' => strtolower((string) Illuminate\Support\Str::ulid()),
        ]]);
        if (! $inbox->ok() || $inbox->json('entries') !== []) {
            exit('inbox');
        }
    }
    echo 'ready';
} catch (Throwable) {
    echo $step;
}
"""


def verify(r, public=None):
    status = r.run('docker', 'exec', NAME, 'php', '-r', PROBE, *(['exchange'] if public else []), timeout=40)
    check(status == 'ready', {
        'startup': 'Check Laravel startup in the website container.',
        'mapping': 'The website is missing the private Auth hostname mapping.',
        'settings': 'Check website settings, verified account provisioning and secure database sessions.',
        'transport': 'Check the private Auth listener, bridge firewall and certificate trust.',
        'contracts': 'Check Auth sign-in policy and the password provider contract.',
        'exchange': 'The confidential Nova ID client failed the authorization code exchange probe.',
        'inbox': 'The inbox read probe failed. Check migrations and the dedicated Auth allowlist.',
    }.get(status, 'Unexpected website diagnostic result.'))
    if public:
        # Exercise the actual browser route at the origin with normal TLS verification.
        data = r.run('curl', '-q', '--noproxy', '*', '--max-time', '25', '--fail', '--silent',
                     '--resolve', HOST + ':443:' + public, '--cacert', r.ROOT/'trust/bundle.pem',
                     '-H', 'Accept: application/json', '-H', 'X-Requested-With: XMLHttpRequest',
                     'https://' + HOST + '/api/nova-id/configuration', timeout=30)
        document = json.loads(data)
        check(document['bootstrap']['sign_in']['enabled'] is True
              and any(provider['id'] == 'com.epicnova.authentication_provider.password'
                      and provider['status'] == 'available' for provider in document['providers']),
              'Website Nova ID configuration probe failed.')
    print('NovaVerse login checks passed.', flush=True)
