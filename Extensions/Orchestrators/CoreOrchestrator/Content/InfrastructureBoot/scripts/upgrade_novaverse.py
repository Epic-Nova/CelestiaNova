"""Check or update NovaVerse on an enrolled Ubuntu owner using its private SSH connection."""
import argparse
import contextlib
import fcntl
import json
import os
import re
import secrets
import signal
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import owner_novaverse as site
from owner_novaverse import AUTH, NAME, ROLE, check
from upgrade_portal import settings


def proxy(r, original, public):
    """Match the stock private Auth listener, preserving VPN, public certificates and other routes."""
    sources = {AUTH: {'domain': site.AUTH_HOST, 'port': '8080'}}
    listener = 'server {\nlisten 172.30.241.1:443 ssl;\n'
    def private(enabled):
        text = r.proxy_config(dict(sources=sources, novaverse_login=enabled), public)
        return listener + text.split(listener)[1].split('\n}\n')[0] + '\n}'
    before, after = private(False), private(True)
    existing = after.replace(site.STATUS_READ, '')
    previous = existing.replace('|internal/novaverse/invitations/claim', '')
    earlier = after.replace('|internal/novaverse/invitations/claim', '')
    check(original.count(listener) == 1 and any(block in original for block in (before, previous, earlier, existing, after))
          and original.count('location ^~ /api/v1/ { allow 172.30.242.10; deny all; '
                             'proxy_pass http://172.30.240.10:8080; }') == 1,
          'Review the custom Auth listener before enabling NovaVerse.')
    route = 'location / { proxy_pass http://172.30.240.11:8080; }'
    blocks = [b for b in original.split('\nserver {') if route in b]
    check(len(blocks) == 1 and original.count(route) == 1 and
          re.match(r'\nlisten ' + re.escape(public) + r':443 ssl;\nserver_name epicnova\.net(?: www\.epicnova\.net)?;\n',
                   blocks[0]) and ('/api/nova-id/' not in blocks[0] or site.API + '\n' + route in blocks[0]),
          'Review the custom NovaVerse HTTPS route.')
    text = original.replace(before, after).replace(previous, after).replace(existing, after).replace(earlier, after)
    acl = 'location ^~ /api/v1/ { allow 172.30.242.10; deny all; proxy_pass http://172.30.240.10:8080; }'
    if site.STATUS not in text:
        check('/api/status/network-' not in text, 'Review custom status routes.')
        text = text.replace(acl, site.STATUS + '\n' + acl)
    check(text.count(site.STATUS) == 1, 'Review duplicate status routes.')
    if site.API + '\n' + route not in text:
        text = text.replace(route, site.API + '\n' + route)
    if site.DENY_STATUS not in text:
        check('/api/status/health-probes/' not in text, 'Review custom status ingress.')
        text = text.replace(site.API, site.DENY_STATUS + '\n' + site.API)
    return text


def inspect(r, name):
    return json.loads(r.run('docker', 'inspect', '--type', 'container', 'cn-owner-' + name))[0]


def installed(r, marker, name):
    item = inspect(r, name)
    check(site.stock(name, marker['sources'][name]) and item['Name'] == '/cn-owner-' + name
          and item['State']['Running'] and not item['State']['Restarting']
          and item['Image'] == marker['images'][name] and re.fullmatch('sha256:[a-f0-9]{64}', item['Image'])
          and re.fullmatch('[a-f0-9]{64}', item['Id'])
          and not item['HostConfig']['Privileged'] and not item['HostConfig']['PortBindings']
          and {k: v['IPAddress'] for k, v in item['NetworkSettings']['Networks'].items()}
          == {'cn-' + bridge: ip for bridge, ip in r.networks(name)}, 'Unexpected installed ' + name + '.')
    return item


def cpu_shares(container):
    # Owners installed before runtime profiles have Docker's unset value (0).
    # Like the Auth and portal updaters, launch them with the plan default.
    shares = container['HostConfig']['CpuShares']
    check(type(shares) is int and (shares == 0 or 128 <= shares <= 8192),
          'Review the installed NovaVerse CPU shares.')
    return shares or 1024


def expected(r, old, env, target):
    """Permit only the reviewed environment delta, private Auth mapping and read-only website secret."""
    config = settings(old)
    values = site.variables('\n'.join(config['env']))
    database = site.variables(site.private(r.ROOT/'db/novaverse.env'))
    current = site.variables(env)
    cpu_shares(old)
    check(config['user'] == 'www-data' and old['Config']['Labels'].get('celestia.bootstrap')
          and config['NetworkMode'] == 'cn-data' and config['SecurityOpt'] in
          (['no-new-privileges'], ['no-new-privileges:true']) and not config['CapAdd']
          and config['RestartPolicy']['Name'] in ('always', 'unless-stopped')
          and all(values.get(k) == v for k, v in {**database, **current}.items())
          and values['DB_DATABASE'] == 'NovaverseApp' and values['DB_USERNAME'] == 'cn_novaverse'
          and values['APP_URL'] == 'https://' + site.HOST
          and values['APP_ENV'] == 'production' and values['APP_DEBUG'] == 'false'
          and not set(database).intersection(current), 'Website settings drift. No changes made.')
    check(config['ExtraHosts'] in (None, [], [site.ALIAS], [site.ALIAS, site.MAIL_ALIAS]),
          'Review additional website host mappings.')
    config['ExtraHosts'] = [site.ALIAS, site.MAIL_ALIAS]
    expected_mounts = [
        (str(r.ROOT/'db/db-ca.crt'), '/run/celestia/db-ca.crt', False),
        (str(r.ROOT/'trust/bundle.pem'), '/etc/ssl/certs/ca-certificates.crt', False),
        (str(r.ROOT/'trust/keyforge.crt'), '/usr/local/share/ca-certificates/celestia-keyforge.crt', False),
    ]
    secret = (str(r.ROOT/'secrets'/ROLE), '/run/secrets', False)
    check(config['mounts'] in (sorted(expected_mounts), sorted([*expected_mounts, secret])),
          'Review custom NovaVerse mounts and KeyForge trust.')
    config['mounts'] = sorted([*expected_mounts, secret])
    for key in current:
        values.pop(key)
    values.update(site.variables(target))
    config['env'] = sorted(k + '=' + v for k, v in values.items())
    return config


def reload_proxy(r):
    r.run('systemctl', 'kill', '--kill-who=main', '--signal=HUP', 'celestia-portal.service', timeout=15)


@contextlib.contextmanager
def publish(r, original, candidate):
    path = r.ROOT/'nginx.conf'
    if original != candidate:
        with tempfile.NamedTemporaryFile('w', dir=r.ROOT) as temp:
            temp.write(candidate)
            temp.flush()
            r.run('nginx', '-t', '-q', '-c', temp.name, timeout=15)
        check(site.private(path) == original, 'The proxy changed during the upgrade.')
        r.put(path, candidate)
    try:
        if original != candidate:
            reload_proxy(r)
        # The host itself has no grant. A 403 confirms the new private ACL has loaded.
        for _ in range(10):
            status = r.run('curl', '-q', '--noproxy', '*', '--silent', '--max-time', '5', '-o', '/dev/null',
                           '-w', '%{http_code}', '--cacert', r.ROOT/'trust/bundle.pem',
                           '--resolve', site.AUTH_HOST + ':443:172.30.241.1',
                           'https://' + site.AUTH_HOST + '/api/v1/authentication/bootstrap', timeout=8)
            if status == '403':
                break
            time.sleep(0.5)
        check(status == '403', 'Private Auth TLS or source restriction failed.')
        yield
    except BaseException:
        if original != candidate:
            check(site.private(path) == candidate, 'Proxy changed during rollback. Inspect nginx.')
            r.put(path, original)
            reload_proxy(r)
        raise


@contextlib.contextmanager
def maintenance(r, public):
    """Keep external writers off the new schema until the owner probes succeed."""
    path = r.ROOT/'nginx.conf'
    original = site.private(path)
    check(original.count(site.API) == 1, 'Expected exactly one NovaVerse login route.')
    uri = '/owner-ready-' + secrets.token_hex(16)
    rule = ('if ($remote_addr != ' + public + ') { return 503; }\n'
            'location = ' + uri + ' { return 204; }\n')
    candidate = original.replace(site.API, rule + site.API)
    with tempfile.NamedTemporaryFile('w', dir=r.ROOT) as temp:
        temp.write(candidate)
        temp.flush()
        r.run('nginx', '-t', '-q', '-c', temp.name, timeout=15)
    r.put(path, candidate)
    try:
        reload_proxy(r)
        for _ in range(10):
            status = r.run('curl', '-q', '--noproxy', '*', '--silent', '--max-time', '5', '-o', '/dev/null',
                           '-w', '%{http_code}', '--cacert', r.ROOT/'trust/bundle.pem',
                           '--resolve', site.HOST + ':443:' + public, 'https://' + site.HOST + uri, timeout=8)
            if status == '204':
                break
            time.sleep(0.5)
        check(status == '204', 'Could not verify the NovaVerse maintenance window.')
        yield
    finally:
        check(site.private(path) == candidate, 'Unexpected change to the website maintenance route.')
        r.put(path, original)
        reload_proxy(r)


def remove_attempt(r, attempt):
    for name in (NAME + '-migration', NAME):
        cid = r.run('docker', 'ps', '-aq', '--no-trunc', '--filter', 'label=celestia.bootstrap=' + attempt,
                    '--filter', 'name=^/' + name + '$')
        if cid:
            check(re.fullmatch('[0-9a-f]{64}', cid), 'Check replacement containers before retrying.')
            r.run('docker', 'rm', '-f', cid)


def swap(r, old, image, marker, public, desired, env, target, original):
    previous = NAME + '-previous-' + secrets.token_hex(8)
    attempt = secrets.token_hex(16)
    runtime = dict(cpu_shares=cpu_shares(old), restart=desired['RestartPolicy']['Name'])
    req = dict(sources=marker['sources'], attempt=attempt, novaverse_login=True, native_roles=True,
               runtime={ROLE: runtime})
    path = r.ROOT/'env/novaverse.env'
    installation = r.ROOT/'installed.json'
    check(site.private(path) == env and installation.read_bytes() == original and inspect(r, ROLE)['Id'] == old['Id'],
          'The website changed during the upgrade.')
    print('Stopping only NovaVerse for the database migration and website upgrade.', flush=True)
    r.run('docker', 'rename', old['Id'], previous)
    try:
        with maintenance(r, public), contextlib.ExitStack() as cleanup:
            # A retained "always" replica must never reclaim the website addresses after a reboot.
            r.run('docker', 'update', '--restart', 'no', old['Id'])
            r.run('docker', 'stop', old['Id'])
            r.put(path, target)
            cleanup.callback(remove_attempt, r, attempt)
            print('NOVA_STEP migration', flush=True)
            r.launch(ROLE, image, public, req, migrate=True)
            print('NOVA_STEP activation', flush=True)
            r.launch(ROLE, image, public, req)
            fresh = inspect(r, ROLE)
            check(fresh['Image'] == image and settings(fresh) == desired, 'Unexpected replacement settings.')
            check(fresh['HostConfig']['CpuShares'] == runtime['cpu_shares'], 'Unexpected replacement CPU shares.')
            print('NOVA_STEP login-probes', flush=True)
            site.verify(r, public)
            check(installation.read_bytes() == original, 'Installation changed during the probes.')
            r.put(installation, json.dumps(marker, indent=2))
            cleanup.pop_all()
    except BaseException:
        print('Restoring previous NovaVerse settings and container.', file=sys.stderr)
        if installation.read_text() == json.dumps(marker, indent=2):
            r.put(installation, original)
        r.put(path, env)
        remove_attempt(r, attempt)
        r.run('docker', 'rename', old['Id'], NAME)
        r.run('docker', 'update', '--restart', runtime['restart'], old['Id'])
        r.run('docker', 'start', old['Id'])
        r.wait_service(NAME, ROLE, req)
        print('NOVA_STEP container-restored', flush=True)
        raise
    print('NovaVerse upgraded. Previous stopped container retained as', previous)


def with_owner(marker, env):
    subject = marker.get('initial_account')
    check(isinstance(subject, str) and subject, 'No reserved installation owner. Use explicit --team-subject UUIDs.')
    current = site.variables(env).get(site.SUBJECTS, '')
    ids = current.split(',') if current else []
    if subject not in ids:
        ids.append(subject)
    site.subjects(ids)
    return ids


def remote(r, release, apply, team, include_owner=False):
    os.umask(0o077)
    public = r.host()
    check(r.ROOT.resolve(strict=True) == r.ROOT and r.ROOT.stat().st_uid == 0
          and not r.ROOT.stat().st_mode & 0o077, 'Unsafe owner directory.')
    with contextlib.ExitStack() as stack:
        lock = stack.enter_context((r.ROOT/'.deployment.lock').open('rb'))
        fcntl.flock(lock, (fcntl.LOCK_EX if apply else fcntl.LOCK_SH) | fcntl.LOCK_NB)
        original = (r.ROOT/'installed.json').read_bytes()
        marker = json.loads(original)
        old = installed(r, marker, ROLE)
        auth = installed(r, marker, AUTH)
        env = site.private(r.ROOT/'env/novaverse.env')
        nginx = site.private(r.ROOT/'nginx.conf')
        amended = proxy(r, nginx, public)
        check(all(site.stock(name, release[name]) for name in (ROLE, AUTH)), 'Unexpected bundled website release.')
        paired = marker['sources'][AUTH]['ref'] == release[AUTH]['ref']
        if not apply:
            print('Reviewed Auth API image:', 'current' if paired else 'upgrade required')
            print('Reviewed NovaVerse image:', 'current' if marker['sources'][ROLE]['ref'] == release[ROLE]['ref']
                  else 'upgrade required')
            print('Private Auth routes:', 'configured' if nginx == amended else 'missing')
            print('Website login settings:', 'present' if 'NOVA_ID_CLIENT_SECRET_FILE' in site.variables(env)
                  else 'missing')
        check(paired, 'Upgrade Auth API to the paired release first.')
        pair = site.client(r)
        check(site.variables('\n'.join(auth['Config']['Env'])).get(site.INBOX) == pair['id'],
              'Check the running Auth API inbox allowlist.')
        if include_owner:
            check(apply and team is None, 'Choose one explicit team change with --apply.')
            team = with_owner(marker, env)
        target = site.configuration(env, pair, team)
        desired = expected(r, old, env, target)
        if not apply:
            check(nginx == amended and settings(old) == desired
                  and marker['sources'][ROLE]['ref'] == release[ROLE]['ref'], 'Run the reviewed NovaVerse upgrade.')
            site.mount(r, pair, create=False)
            site.register(r)
            site.verify(r)
            return
        work = Path(stack.enter_context(tempfile.TemporaryDirectory()))
        incoming = r.receive(sys.stdin.buffer, work)
        check(incoming['sources'] == {ROLE: release[ROLE]} and not incoming['images']
              and incoming['archives'][ROLE]['recipe'] == '.celestia/Dockerfile'
              and set(incoming) == {'sources', 'env', 'images', 'archives'}, 'Expected one pinned NovaVerse snapshot.')
        check(not r.run('docker', 'ps', '-aq', '--filter', 'name=^/' + NAME + '-migration$'),
              'Inspect the existing NovaVerse migration container.')
        image = r.build(incoming, work)[ROLE]
        check(r.run('docker', 'image', 'inspect', '--format', '{{.Config.User}}', image) == 'www-data',
              'Unexpected website image user.')
        proxy_lock = stack.enter_context((r.ROOT/'gateway-repair.lock').open('a'))
        fcntl.flock(proxy_lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        check(site.private(r.ROOT/'nginx.conf') == nginx and (r.ROOT/'installed.json').read_bytes() == original,
              'Installation changed during the build.')
        signal.signal(signal.SIGHUP, signal.SIG_IGN)
        print('NOVA_STEP registration', flush=True)
        site.register(r, apply=True)
        site.mount(r, pair)
        site.provision_reporter(r, website=True)
        print('NOVA_STEP private-routes', flush=True)
        stack.enter_context(site.bridge(r))
        stack.enter_context(publish(r, nginx, amended))
        marker['images'][ROLE] = image
        marker['sources'][ROLE]['ref'] = release[ROLE]['ref']
        if image == old['Image'] and settings(old) == desired and env == target:
            r.run('docker','exec','--user','www-data',NAME,'php','artisan','status:register-celestia','--gateway-feed','--no-interaction')
            print('NOVA_STEP login-probes', flush=True)
            site.verify(r, public)
            if marker != json.loads(original):
                r.put(r.ROOT/'installed.json', json.dumps(marker, indent=2))
            print('NovaVerse is current.')
        else:
            swap(r, old, image, marker, public, desired, env, target, original)


def program(release, apply, team, include_owner=False):
    import inspect as introspection
    code = Path(__file__).read_text().split('\ndef program(')[0]
    return site.bundle() + (
        code.replace('from upgrade_portal import settings', introspection.getsource(settings))
        + "\ntry:\n"
        f"    remote(receiver, {release!r}, {apply!r}, {team!r}, {include_owner!r})\n"
        "except Exception as exc:\n"
        "    sys.exit(str(exc) if type(exc) is RuntimeError else 'NovaVerse check stopped (' + type(exc).__name__ + ')')\n"
    ).encode()


def send(workspace, apply=False, checkout=None, team=None, include_owner=False, *, package=None):
    import owner
    import owner_receiver
    import upgrade_portal
    release = site.pins()
    check(all(site.stock(name, release[name]) for name in (ROLE, AUTH)), 'Check the bundled website pins.')
    helper = program(release, apply, team, include_owner)
    if apply:
        return upgrade_portal.upload(workspace, ROLE, release[ROLE], helper, 'NovaVerse', checkout, package=package)
    code = ("import sys, types\nreceiver = types.ModuleType('receiver')\nsys.modules['receiver'] = receiver\n"
            f"exec({Path(owner_receiver.__file__).read_bytes()!r}, receiver.__dict__)\n").encode() + helper
    with upgrade_portal.connection(workspace, package) as ssh:
        result = subprocess.run([*ssh, 'sudo -n /usr/bin/python3 -I -'], input=code,
                                env=owner.bootstrap.fido_env(), **(package.output if package else {}), check=False)
        check(result.returncode == 0, 'NovaVerse checks did not pass. See the last owner message.')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('workspace', nargs='?', type=Path, default=Path.home()/'.celestia-owner')
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument('--check', action='store_true', help='read-only diagnosis (default)')
    mode.add_argument('--apply', action='store_true', help='build and activate the paired NovaVerse revision')
    parser.add_argument('--checkout', type=Path, help='local Git checkout containing the pinned NovaVerse commit')
    grants = parser.add_mutually_exclusive_group()
    grants.add_argument('--team-subject', action='append', metavar='UUID',
                        help='replace team access with this Nova ID subject list (repeatable)')
    grants.add_argument('--include-owner', action='store_true',
                        help='add the original installation owner to the team inbox and preserve other subjects')
    grants.add_argument('--clear-team-subjects', action='store_true', help='remove explicit subject grants')
    args = parser.parse_args()
    team = [] if args.clear_team_subjects else args.team_subject
    if not args.apply and (args.checkout or args.include_owner or team is not None):
        parser.error('Checkout and team options require --apply.')
    try:
        if team:
            site.subjects(team)
        send(args.workspace.expanduser().resolve(), args.apply, args.checkout, team, args.include_owner)
    except RuntimeError as exc:
        sys.exit(str(exc))
    except Exception as exc:
        sys.exit('Check the workspace, pinned sources, team UUIDs and owner connection (' + type(exc).__name__ + ')')
