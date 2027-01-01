"""Upgrade the stock owner Auth API. Use --apply only with a current MariaDB backup."""
import argparse
import fcntl
import json
import os
from pathlib import Path
import re
import secrets
import signal
import sys
import tempfile
import uuid

import owner_novaverse as site

ROLE = 'auth-api'
NAME = 'cn-owner-' + ROLE
SETTINGS = 'AUTH_ACCOUNT_SETTINGS_CLIENT_IDS'


def check(ok, message):
    if not ok:
        raise RuntimeError(message)


def configuration(r, text, client):
    portal = site.private(r.ROOT/'secrets'/ROLE/'infra_portal_client_id').strip()
    values = site.variables(text)
    check(values.get('APP_KEY') and values.get('INFRA_PORTAL_NOVA_ID_CLIENT_ID_FILE') == '/run/auth/portal-client-id'
          and values.get('INFRA_PORTAL_NOVA_ID_CLIENT_SECRET_FILE') == '/run/auth/portal-client-secret',
          'Check the existing Auth key and portal credential mounts.')
    text = r.settings_clients(text, portal)
    if not client:
        return text
    check(client.lower() not in site.variables(text)[SETTINGS].lower().split(',')
          and values.get(site.INBOX, client) == client, 'Review conflicting NovaVerse grants.')
    return site.registration_grants(text, client)


def inspect(r):
    return json.loads(r.run('docker', 'inspect', '--type', 'container', NAME))[0]


def validate(r, old, image, text):
    conf, host = old['Config'], old['HostConfig']
    values = dict(item.split('=', 1) for item in conf['Env'] if '=' in item)
    networks = {'cn-'+name: addr for name, addr in r.networks(ROLE)}
    check(old['State']['Running'] and old['Image'] == image and re.fullmatch('sha256:[a-f0-9]{64}', image)
          and conf['Entrypoint'] == ['/usr/local/bin/auth-entrypoint'] and conf['WorkingDir'] == '/srv/auth'
          and not conf.get('Cmd') and not host['Privileged'] and not host.get('PortBindings')
          and not host.get('CapAdd') and host.get('SecurityOpt') in (['no-new-privileges'], ['no-new-privileges:true'])
          and values.get('CELESTIA_AUTH_REPLICA') == '1'
          and {k: v['IPAddress'] for k, v in old['NetworkSettings']['Networks'].items()} == networks,
          'Expected the stock running Auth replica.')
    check(all(values.get(k) == v for k, v in site.variables(text).items()),
          'Auth configuration differs from the running container. Reconcile it before updating.')
    check(all(not m.get('RW') and m['Type']=='bind' and m['Source'].startswith(str(r.ROOT)+'/')
              for m in old['Mounts'] if m['Type']!='tmpfs'), 'Unexpected Auth mount.')
    policy = host['RestartPolicy']['Name']
    shares = host.get('CpuShares') or 1024
    check(policy in ('unless-stopped', 'always') and 128 <= shares <= 8192, 'Unexpected Auth runtime policy.')
    return dict(cpu_shares=shares, restart=policy)


def publish(r):
    # Also repair stale publications when Docker has reused the current image.
    for command in (('infra:seed-auth','--reconcile-owner'), ('auth:permissions', '--sync'), ('nova:publish-api-schema',)):
        r.run('docker','exec','--user','www-data',NAME,'php','artisan',*command,'--no-interaction',timeout=120)


def owner_menus(r, marker, grant=False):
    account = str(uuid.UUID(marker['initial_account']))
    check(json.loads((r.ROOT/'secrets/celestia/dashboard-owner.json').read_bytes())['account'] == account,
          'Owner identity does not match the dashboard. No role change.')
    args = ['php','artisan','infra:owner-menus','--account='+account,'--no-interaction']
    if grant:
        args.append({True: '--grant-platform-admin', 'sessions': '--grant-session-management',
                     'data': '--grant-data-management'}[grant])
    try:
        result = r.run('docker','exec','--user','www-data',NAME,*args,timeout=45)
    except RuntimeError:
        raise RuntimeError('Check the installed Auth release, published schema and activated initial network owner. '
                           'Run upgrade_auth.py --apply before checking owner menus.') from None
    for line in result.splitlines():
        if line.startswith(('Published Auth sections:', 'Initial owner has ', 'Network administration only.',
                            'Session management: ', 'Data management: ')):
            print(line)


def probe(r, with_inbox):
    # Exercise the actual Laravel boot, routes and migration result. No token or user data leaves the host.
    code = """require "vendor/autoload.php";
$app = require "bootstrap/app.php";
$app->make(Illuminate\\Contracts\\Console\\Kernel::class)->bootstrap();
if (!in_array(trim(file_get_contents("/run/auth/portal-client-id")),
   config("authentication-providers.account_settings.client_ids", []), true)) exit(2);
if (!Illuminate\\Support\\Facades\\Schema::connection("AuthConnection")->hasColumn("AttachedData","ClientAttachmentSlot")) exit(3);
"""
    code += r"""if (!app(App\Services\Authentication\RegistrationProvider::class)->installed()
    || !Illuminate\Support\Facades\Schema::connection("AuthConnection")->hasTable("AccountInvitations")) exit(5);
$publication = app(App\Services\EndpointSchemaPublication::class)->publishedSchema();
$contracts = App\Services\EndpointSchemaManifest::contracts();
$expected = App\Services\DashboardSchemaPublication::project(App\Services\DashboardSchemaPublication::auth(), array_keys($contracts));
if (($publication["route_prefix"] ?? null) !== "auth" || ($publication["dashboard"] ?? null) !== $expected
    || count($publication["operations"] ?? []) !== count($contracts)) exit(7);
foreach ($contracts as $operation => $contract) if (($publication["operations"][$operation] ?? null) !== $contract) exit(8);
$ids = array_column($publication["dashboard"]["sections"] ?? [], "id");
if (array_diff(["accounts","invitations","roles","permissions","scopes"],$ids)) exit(6);
"""
    if with_inbox:
        code += """if (!config("services.novaverse_registration_client")
    || !in_array("api/v1/internal/novaverse/team/access",
       array_map(fn($route) => $route->uri(), app("router")->getRoutes()->getRoutes()), true)
    || !in_array("api/v1/internal/novaverse/invitations/claim",
       array_map(fn($route) => $route->uri(), app("router")->getRoutes()->getRoutes()), true)
    || !in_array("api/v1/internal/novaverse/inbox/attachments/{action}",
    array_map(fn($route) => $route->uri(), app("router")->getRoutes()->getRoutes()), true)) exit(4);
"""
    r.run('docker','exec','--user','www-data',NAME,'php','-r',code,timeout=60)
    check(r.run('curl','-q','--noproxy','*','--max-time','10','-fsS','-o','/dev/null','-w','%{http_code}',
          '-H','Host: auth.api.epicnova.net','-H','X-Forwarded-Proto: https','-H','Accept: application/json',
          'http://'+r.networks(ROLE)[0][1]+':8080/api/v1/discovery/endpoints?page=1&per_page=10')=='200', 'Auth discovery failed.')


def remove_attempt(r, name, attempt):
    found = r.run('docker','ps','-aq','--no-trunc','--filter','label=celestia.bootstrap='+attempt,
                  '--filter','name=^/'+name+'$')
    if found:
        check(re.fullmatch('[a-f0-9]{64}', found), 'Review replacement container manually.')
        r.run('docker','rm','-f',found)


def enrollment_state(r):
    # Check the effective Laravel policy and the QR provider, without starting
    # an enrollment or emitting an account identifier or credential.
    code = r"""use App\Services\Authentication\LoginFactorPolicy;
use App\Services\Authentication\ProviderVerificationClient as Provider;
require 'vendor/autoload.php';
$app = require 'bootstrap/app.php';
$app->make(Illuminate\Contracts\Console\Kernel::class)->bootstrap();
if (!in_array(trim(file_get_contents('/run/auth/portal-client-id')),
        config('authentication-providers.account_settings.client_ids', []), true)) echo 'client';
elseif (!isset(config('authentication-providers.providers', [])[Provider::TOTP])) echo 'provider';
elseif (!app(LoginFactorPolicy::class)->canFollow(Provider::PASSWORD, Provider::TOTP)) echo 'policy';
else echo config('authentication-providers.account_settings.totp_enrollment_enabled') ? 'enabled' : 'disabled';
"""
    state = r.run('docker','exec','--user','www-data',NAME,'php','-r',code,timeout=30)
    problems = {'client':'Portal account settings client is missing.',
                'provider':'The Authenticator provider is missing.',
                'policy':'The login policy must allow Password followed by Authenticator.'}
    check(state in ('enabled','disabled'),problems.get(state, 'Cannot check Authenticator policy.'))
    try:
        r.run('docker','exec','cn-owner-provider-host','python3','-c',
              'import os,qrcode,sys; p=os.getenv("PROVIDERS_HOST_TOTP_ENROLLMENT_KEY_FILE"); '
              'sys.exit(0 if p=="/run/secrets/totp-enrollment-key" and os.path.isfile(p) and os.access(p,os.R_OK) else 1)',
              timeout=15)
    except RuntimeError:
        raise RuntimeError('Check the provider host, its QR support and its enrollment key mount.') from None
    return state


def swap(r, public, old, runtime, marker, original, before, after, *, enrollment_only=False):
    installed = r.ROOT/'installed.json'
    env = r.ROOT/'env/auth-api.env'
    check(installed.read_bytes()==original and env.read_text()==before and inspect(r)['Id']==old['Id'],
          'The installation changed during the build.')
    image = marker['images'][ROLE]
    website = site.INBOX in site.variables(after)
    if enrollment_only:
        check(image == old['Image'] and before != after and after == r.totp_setting(before,enable=True),
              'Unexpected Auth configuration change.')
    if image == old['Image'] and before == after:
        publish(r)
        probe(r, website)
        r.put(installed,json.dumps(marker,indent=2))
        print('Auth API already current.')
        return
    attempt = secrets.token_hex(16)
    previous = NAME+'-previous-'+attempt
    req = dict(sources=marker['sources'], images=marker['images'], novaverse_login=website, attempt=attempt, runtime={ROLE: runtime}, auth_upgrade=True,
               native_roles=any(m['Destination']=='/etc/ssl/certs/ca-certificates.crt' for m in old['Mounts']))
    print('Restarting the existing Auth image for Authenticator setup.' if enrollment_only else
          'Stopping Auth for pending migrations. Reconciling API profiles without rotating keys.', flush=True)
    r.run('docker','rename',old['Id'],previous)
    try:
        r.run('docker','update','--restart','no',old['Id'])
        r.run('docker','stop',old['Id'])
        r.put(env,after)
        if enrollment_only:
            r.launch(ROLE,image,public,req,existing_auth_env=old['Config']['Env'])
        else:
            r.launch(ROLE,image,public,req,migrate=True)
            r.launch(ROLE,image,public,req)
        fresh = inspect(r)
        check(validate(r,fresh,image,after)==runtime, 'Auth runtime changed.')
        # In particular, keep the same app key and all SQL credentials.
        new = set(fresh['Config']['Env'])
        keep = ('APP_KEY=','DB_','AUTH_DB_','RESTRICTIONS_DB_','INFRA_','MYSQL_','REDIS_')
        check(all(value in new for value in old['Config']['Env'] if value.startswith(keep)),
              'Auth bindings changed during deployment.')
        probe(r, website)
        check(installed.read_bytes()==original,'Installation marker changed.')
        if enrollment_only:
            other = lambda replica: sorted(v for v in replica['Config']['Env'] if not v.startswith(r.TOTP_FLAG+'='))
            check(other(fresh) == other(old), 'Unexpected Auth environment change.')
            check(enrollment_state(r) == 'enabled', 'Auth did not enable enrollment.')
        else:
            r.put(installed,json.dumps(marker,indent=2))
    except BaseException:
        for name in ((NAME,) if enrollment_only else (NAME+'-migration', NAME)):
            remove_attempt(r,name,attempt)
        r.put(env,before)
        r.run('docker','rename',old['Id'],NAME)
        r.run('docker','update','--restart',runtime['restart'],old['Id'])
        r.run('docker','start',old['Id'])
        r.wait_service(NAME,ROLE,req)
        print('Previous Auth replica restored.' if enrollment_only else
              'Previous Auth replica restored. Review MariaDB migrations before retrying.',file=sys.stderr)
        raise
    print('Auth upgraded. Stopped previous container retained as',previous)


def remote(r, apply, menus=False, grant=False, totp=None):
    os.umask(0o077)
    public = r.host()
    check(r.ROOT.resolve(strict=True)==r.ROOT and r.ROOT.stat().st_uid==0
          and not r.ROOT.stat().st_mode & 0o077, 'Unsafe owner directory.')
    with (r.ROOT/'.deployment.lock').open('a') as lock, tempfile.TemporaryDirectory() as folder:
        fcntl.flock(lock,fcntl.LOCK_EX | fcntl.LOCK_NB)
        work = Path(folder)
        incoming = r.receive(sys.stdin.buffer,work)
        check(set(incoming['sources'])=={ROLE} and incoming['archives'][ROLE]['recipe']=='.celestia/Dockerfile'
              and not incoming['images'], 'Expected a single Auth API snapshot.')
        original = (r.ROOT/'installed.json').read_bytes()
        marker = json.loads(original)
        source = marker['sources'][ROLE]
        update = incoming['sources'][ROLE]
        check(site.stock(ROLE,source) and site.stock(ROLE,update),'Custom Auth source or host.')
        before = site.private(r.ROOT/'env/auth-api.env')
        old = inspect(r)
        runtime = validate(r,old,marker['images'][ROLE],before)
        check(not r.run('docker','ps','-aq','--filter','name=^/'+NAME+'-migration$'), 'Check the existing Auth migration job.')
        if totp is not None:
            check(totp in ('check','enable') and not (apply or menus or grant) and source['ref'] == update['ref'],
                  'Use the matching Auth release for the 2FA check.')
            state = enrollment_state(r)
            print('Portal Authenticator enrollment:',state,flush=True)
            if totp == 'enable' and state == 'disabled':
                after = r.totp_setting(before,enable=True)
                probe(r, site.INBOX in site.variables(before))
                signal.signal(signal.SIGHUP, signal.SIG_IGN)
                swap(r,public,old,runtime,marker,original,before,after,enrollment_only=True)
                print('Portal Authenticator enrollment: enabled. Reopen Nova ID account settings.')
            return
        if menus or grant:
            check(not apply and source['ref'] == update['ref'], 'Run upgrade_auth.py --apply first.')
            owner_menus(r, marker, grant)
            return
        pair = None
        if site.stock(site.ROLE,marker['sources'].get(site.ROLE,{})):
            if apply or os.path.lexists(r.ROOT/'novaverse-client.json'):
                pair = site.client(r,create=apply)
        after = configuration(r,before,pair and pair['id'])
        if not apply:
            print('Stock Auth replica checked. No changes. Back up MariaDB before --apply.')
            return
        source['ref'] = update['ref']
        incoming['sources'][ROLE] = source
        marker['images'][ROLE] = r.build(incoming,work)[ROLE]
        signal.signal(signal.SIGHUP, signal.SIG_IGN)
        swap(r,public,old,runtime,marker,original,before,after)
        print('Published Auth menus verified. No roles changed. Use --check-menus to inspect owner access.')


def send(workspace,apply=False,checkout=None,menus=False,grant=False,*,package=None,totp=None):
    import upgrade_portal
    source = site.pins()[ROLE]
    check(site.stock(ROLE,source), 'Check the bundled Auth pin.')
    code = ('import types,sys\nsite = types.ModuleType("owner_novaverse")\n'
            'sys.modules["owner_novaverse"] = site\n'
            f'exec({Path(site.__file__).read_bytes()!r},site.__dict__)\napply={apply!r}\nmenus={menus!r}\ngrant={grant!r}\ntotp={totp!r}\n').encode()
    upgrade_portal.upload(workspace,ROLE,source,code+Path(__file__).read_bytes(),'Auth API',checkout,package=package)


if __name__ == 'upgrade':
    try:
        remote(receiver,apply,menus,grant,totp)
    except Exception as exc:
        sys.exit(str(exc) if isinstance(exc,RuntimeError) else 'Auth upgrade stopped: '+type(exc).__name__)
elif __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('workspace',nargs='?',type=Path,default=Path.home()/'.celestia-owner')
    mode=parser.add_mutually_exclusive_group()
    mode.add_argument('--check-2fa',dest='totp',action='store_const',const='check',help='Check Authenticator enrollment and provider readiness')
    mode.add_argument('--enable-2fa',dest='totp',action='store_const',const='enable',help='Enable portal Authenticator setup on the existing Auth image. No migration or role changes.')
    mode.add_argument('--check-menus',action='store_true',help='Read published Auth menus and initial owner access')
    mode.add_argument('--grant-owner-admin',action='store_true',help='Explicitly grant platform administration to the activated first network owner only')
    mode.add_argument('--grant-owner-sessions',action='store_true',help='Also allow the verified platform owner to audit and revoke sessions')
    mode.add_argument('--grant-owner-data',action='store_true',help='Also grant the verified platform owner the trusted role and generic attachment management')
    mode.add_argument('--apply',action='store_true',help='Build, migrate MariaDB and replace the Auth replica')
    parser.add_argument('--checkout',type=Path,help='Local repository containing the pinned revision')
    args=parser.parse_args()
    try:
        grant = 'sessions' if args.grant_owner_sessions else 'data' if args.grant_owner_data else args.grant_owner_admin
        send(args.workspace.expanduser().resolve(),args.apply,args.checkout,args.check_menus,grant,totp=args.totp)
    except RuntimeError as exc:
        sys.exit(str(exc))
    except Exception as exc:
        sys.exit('Check Git, WireGuard and the owner workspace. '+type(exc).__name__)
