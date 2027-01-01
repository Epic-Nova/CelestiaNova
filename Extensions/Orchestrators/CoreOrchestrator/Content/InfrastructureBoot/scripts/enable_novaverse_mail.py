"""Check the NovaVerse submission mailbox, or configure it with --apply --mailbox ADDRESS."""
import argparse
import fcntl
import getpass
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import warnings

import owner_novaverse as site

UNIT='celestia-novaverse-inbox'
SYSTEM=Path('/etc/systemd/system')
PASSWORD='stalwart-password'
CONFIG='novaverse-mail.json'
SERVICE=f"""[Unit]
Description=Deliver pending NovaVerse team inbox notices
Requires=docker.service
After=docker.service
ConditionPathExists=/etc/celestia-owner/secrets/novaverse/{CONFIG}
ConditionPathExists=/etc/celestia-owner/secrets/novaverse/{PASSWORD}

[Service]
Type=oneshot
TimeoutStartSec=5min
NoNewPrivileges=yes
PrivateTmp=yes
ProtectSystem=strict
ProtectHome=yes
ExecStart=/usr/bin/docker exec --user www-data --workdir /srv/site cn-owner-novaverse php artisan inbox:deliver-mail --no-interaction
StandardOutput=null
StandardError=null
"""
TIMER=f"""[Unit]
Description=Retry pending NovaVerse team mail each minute

[Timer]
OnActiveSec=1min
OnUnitInactiveSec=1min
AccuracySec=5s
Unit={UNIT}.service

[Install]
WantedBy=timers.target
"""

# Authenticate inside the intended app container, with the site's PHP libraries
# and CA bundle. Never submit MAIL FROM/RCPT/DATA or relay an exception trace.
PROBE=r"""
try {
    require 'vendor/autoload.php';
    $app = require 'bootstrap/app.php';
    $console = $app->make(Illuminate\Contracts\Console\Kernel::class);
    $console->bootstrap();
    if (!isset($console->all()['inbox:deliver-mail'])) exit(2);
    $pair = json_decode(stream_get_contents(STDIN), true, 4, JSON_THROW_ON_ERROR);
    $inbox = new App\Services\Inbox\StalwartMailbox();
    if ($pair) {
        config($inbox->validatedSettings(json_encode($pair['mail'], JSON_THROW_ON_ERROR)));
        config(['mail.mailers.smtp.password' => $pair['password']]);
    } else {
        $inbox->configure();
    }
    $m = config('mail.mailers.smtp');
    if ($m['host'] !== 'mlsrv1.epicnova.net' || gethostbyname($m['host']) !== '172.30.240.14'
        || $m['port'] !== 465 || $m['scheme'] !== 'smtps' || empty($m['password'])) exit(3);
    $smtp = new class($m['host'],465,true) extends Symfony\Component\Mailer\Transport\Smtp\EsmtpTransport {
        public function supportsAuth(): bool { return isset($this->getCapabilities()['AUTH']); }
    };
    $smtp->getStream()->setTimeout(10);
    $smtp->setUsername($m['username'])->setPassword($m['password'])->setRequireTls(true);
    $smtp->start();
    $auth = $smtp->supportsAuth();
    $smtp->stop();
    exit($auth ? 0 : 4);
} catch (Throwable) { exit(5); }
"""


QUEUE=r"""
try {
    require 'vendor/autoload.php';
    $app = require 'bootstrap/app.php';
    $app->make(Illuminate\Contracts\Console\Kernel::class)->bootstrap();
    $queue = Illuminate\Support\Facades\DB::table('inbox_deliveries')->whereNull('sent_at');
    echo json_encode([
        (clone $queue)->whereNotNull('available_at')->where('event','reply')->count(),
        (clone $queue)->whereNotNull('available_at')->where('event','!=','reply')->count(),
        (clone $queue)->whereNull('available_at')->where('attempts','>=',6)->count()
    ], JSON_THROW_ON_ERROR);
} catch (Throwable) { exit(6); }
"""


def queue_status(r, container):
    # Never forward an exception, ticket, address or message from PHP.
    counts=json.loads(r.run('docker','exec','--user','www-data','--workdir','/srv/site',container,
                            'php','-r',QUEUE,timeout=30))
    check(type(counts) is list and len(counts)==3 and all(type(n) is int and n>=0 for n in counts),
          'Unexpected inbox queue result.')
    print('Pending replies: %d | Pending team notices: %d | Retry limit reached: %d' % tuple(counts))


def check(valid, error):
    if not valid:
        raise RuntimeError(error)


def mailbox(address):
    check(re.fullmatch(r'[a-z0-9][a-z0-9._+-]{0,62}[a-z0-9]@epicnova\.net', address)
          and '..' not in address and address.split('@')[0] not in ('admin','postmaster','root'),
          'Use a dedicated non-admin sender mailbox at epicnova.net.')
    return dict(MAIL_MAILER='smtp',MAIL_SCHEME='smtps',MAIL_HOST=site.MAIL_ALIAS.split(':')[0],
                MAIL_PORT=465,MAIL_USERNAME=address,MAIL_FROM_ADDRESS=address,
                MAIL_FROM_NAME='Epic Nova',MAIL_PASSWORD_FILE='/run/secrets/'+PASSWORD)


def probe(r, container, packet):
    try:
        r.run('docker','exec','-i','--user','www-data','--workdir','/srv/site',container,'php','-r',PROBE,
              data=json.dumps(packet).encode(),timeout=40)
    except Exception:
        raise RuntimeError('SMTP login failed. Run check_submission.py and verify the sender mailbox and its app password.') from None


def units():
    return {SYSTEM/(UNIT+'.service'):SERVICE,SYSTEM/(UNIT+'.timer'):TIMER}


def commit(r, folder, password, mail, old):
    timer=UNIT+'.timer'
    service=UNIT+'.service'
    paths=units()
    previous={}
    for path, text in paths.items():
        if os.path.lexists(path):
            check(path.resolve(strict=True)==path and path.is_file() and path.stat().st_uid==0
                  and not path.stat().st_mode & 0o022 and path.read_text()==text,
                  'Review the existing inbox service and timer.')
            previous[path]=text
    check(not previous or len(previous)==len(paths), 'Incomplete existing timer installation.')
    def secret(name, text):
        path=folder/name
        r.put(path,text)
        os.chown(path,82,-1)
    if previous:
        r.run('systemctl','stop',timer)
        # Do not interrupt a delivery in progress.
        if r.run('systemctl','show','-p','ActiveState','--value',service) not in ('inactive','failed'):
            r.run('systemctl','start',timer)
            raise RuntimeError('A mail delivery is still running. Retry after it completes.')
    try:
        # Keep the sending identity unchanged across password rotations.
        secret(PASSWORD,password)
        secret(CONFIG,json.dumps(mail))
        for path, text in paths.items():
            if path not in previous:
                r.put(path,text)
                path.chmod(0o644)
        r.run('systemctl','daemon-reload')
        r.run('systemctl','enable','--now',timer)
        r.run('systemctl','is-active','--quiet',timer)
    except BaseException:
        if not previous:
            subprocess.run(['systemctl','disable','--now',timer],capture_output=True,check=False)
            for path in paths:
                path.unlink(missing_ok=True)
        for name in (CONFIG,PASSWORD):
            if name in old:
                secret(name,old[name])
            else:
                (folder/name).unlink(missing_ok=True)
        r.run('systemctl','daemon-reload')
        if previous:
            r.run('systemctl','start',timer)
        raise


def remote(r, packet, release):
    os.umask(0o077)
    r.host()
    check(r.ROOT.resolve(strict=True)==r.ROOT and r.ROOT.stat().st_uid==0 and not r.ROOT.stat().st_mode & 0o077,
          'Unsafe owner directory.')
    with (r.ROOT/'.deployment.lock').open('rb') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        marker=json.loads(site.private(r.ROOT/'installed.json'))
        role=site.ROLE
        folder=r.ROOT/'secrets'/role
        check(site.stock(role,marker['sources'][role]) and marker['sources'][role]['ref']==release,
              'Run upgrade_novaverse.py first.')
        for name in ('stalwart',role):
            item=json.loads(r.run('docker','inspect','--type','container','cn-owner-'+name))[0]
            check(item['State']['Running'] and item['Image']==marker['images'][name] and
                  item['NetworkSettings']['Networks']['cn-data']['IPAddress']==dict(r.networks(name))['data'],
                  'Unexpected '+name+' image or network.')
        check(item['Config']['User']=='www-data' and site.MAIL_ALIAS in (item['HostConfig']['ExtraHosts'] or [])
              and not item['HostConfig']['Privileged'] and folder.resolve(strict=True)==folder
              and folder.stat().st_uid==82 and not folder.stat().st_mode & 0o077
              and [(m['Source'],m['RW']) for m in item['Mounts'] if m['Destination']=='/run/secrets']==[(str(folder),False)],
              'Review the private Stalwart mapping and website mount.')
        old={n:site.private(folder/n,82) for n in (CONFIG,PASSWORD) if os.path.lexists(folder/n)}
        check(not old or len(old)==2,'Restore the previous mailbox configuration first.')
        if packet == {'queue':True}:
            queue_status(r,item['Id'])
            return
        if packet is None:
            check(old,'Mailbox has not been configured. Use --mailbox ADDRESS --apply.')
            check(all(p.read_text()==s for p,s in units().items()),'Review the inbox service and timer.')
            r.run('systemctl','is-active','--quiet',UNIT+'.timer')
            probe(r,item['Id'],None)
        else:
            password=packet['password']
            mail=mailbox(packet['address'])
            check(not old or json.loads(old[CONFIG])==mail, 'Review sender change before replacing the mailbox.')
            check(0<len(password.encode())<=4096 and password.strip() and password.isprintable()
                  and password!=site.private(folder/site.SECRET,82),'Use a dedicated mail password.')
            probe(r,item['Id'],dict(mail=mail,password=password))
            commit(r,folder,password,mail,old)
        print('NovaVerse → Stalwart SMTP authenticated. Delivery timer active. No test message sent.')


def send(workspace,address=None,queue=False):
    import owner
    import owner_receiver
    cfg=json.loads(owner.private(workspace,'owner.json'))
    pin=workspace/Path(cfg.get('host_key') or 'host.pub').expanduser()
    identity=Path(cfg['identity']).expanduser()
    check(identity.is_absolute(),'Check the owner identity path.')
    packet=dict(queue=True) if queue else None
    if address:
        mailbox(address)
        with warnings.catch_warnings():
            warnings.simplefilter('error',getpass.GetPassWarning)
            packet=dict(address=address,password=getpass.getpass('Stalwart mailbox app password (hidden): '))
    modules=[Path(p).read_bytes() for p in (owner_receiver.__file__,site.__file__,__file__)]
    # Only module lengths and the reviewed revision go in argv.
    release=site.pins()[site.ROLE]['ref']
    check(re.fullmatch('[a-f0-9]{40}',release),'Review the NovaVerse release.')
    command=('sudo -n /usr/bin/python3 -IB -c \'import sys,types,json; r=types.ModuleType("receiver");'
             's=types.ModuleType("owner_novaverse"); sys.modules[s.__name__]=s; src=sys.stdin.buffer;'
             f'exec(src.read({len(modules[0])}),r.__dict__);exec(src.read({len(modules[1])}),s.__dict__);'
             f'exec(src.read({len(modules[2])}),dict(__name__="mail_upgrade",receiver=r,packet=json.load(src),release="{release}"))\'')
    with owner.bootstrap.owner_connection(identity,pin) as ssh:
        status=subprocess.run([*ssh,command], input=b''.join(modules)+json.dumps(packet).encode(),
                              env=owner.bootstrap.fido_env()).returncode
        check(not status,'Mailbox check or installation did not complete.')


if __name__=='mail_upgrade':
    try:
        remote(receiver,packet,release)
    except Exception as exc:
        sys.exit(str(exc) if type(exc) is RuntimeError else 'Mailbox setup stopped: '+type(exc).__name__)
elif __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('workspace',nargs='?',type=Path,default=Path.home()/'.celestia-owner')
    action=parser.add_mutually_exclusive_group()
    action.add_argument('--queue',action='store_true',help='Only count pending and exhausted deliveries, without contacting SMTP')
    action.add_argument('--apply',action='store_true',help='Enable real delivery, including eligible pending notices')
    parser.add_argument('--mailbox')
    args=parser.parse_args()
    if args.apply!=bool(args.mailbox):
        parser.error('Use --apply together with --mailbox ADDRESS, or omit both to check.')
    try:
        send(args.workspace.expanduser().resolve(),args.mailbox,args.queue)
    except Exception as exc:
        sys.exit(str(exc) if type(exc) is RuntimeError else 'Check the owner workspace and VPN. '+type(exc).__name__)
