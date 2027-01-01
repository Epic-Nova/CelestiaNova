"""Verify the Stalwart SMTP listener from NovaVerse without credentials or mail."""
import argparse
from datetime import datetime, timezone
import fcntl
import json
from pathlib import Path
import re
import subprocess
import sys

import owner_novaverse as site

HOST, ADDRESS = site.MAIL_ALIAS.split(':')
BUNDLE = '/etc/ssl/certs/ca-certificates.crt'

# Verify the private address separately from the TLS name. The only SMTP
# commands in this diagnostic are EHLO and QUIT. Never echo peer responses.
PROBE = r"""
function response($socket, $code) {
    $lines = [];
    for ($i = 0; $i < 64; ++$i) {
        $line = fgets($socket, 1024);
        if ($line === false || !str_ends_with($line, "\r\n")
            || substr($line, 0, 3) !== $code || !in_array($line[3], ['-', ' '], true)) {
            exit('smtp');
        }
        $lines[] = trim(substr($line, 4));
        if ($line[3] === ' ') return $lines;
    }
    exit('smtp');
}

function probe($host, $address, $port, $bundle) {
    $context = stream_context_create(['ssl' => [
        'peer_name' => $host, 'SNI_enabled' => true, 'cafile' => $bundle,
        'verify_peer' => true, 'verify_peer_name' => true, 'allow_self_signed' => false,
        'capture_peer_cert' => true,
    ]]);
    $socket = @stream_socket_client("tcp://$address:$port", $errno, $error, 5, STREAM_CLIENT_CONNECT, $context);
    if (!$socket) exit('tcp');
    stream_set_timeout($socket, 5);
    $tls = STREAM_CRYPTO_METHOD_TLSv1_2_CLIENT | STREAM_CRYPTO_METHOD_TLSv1_3_CLIENT;
    if (@stream_socket_enable_crypto($socket, true, $tls) !== true) exit('tls');
    $cert = openssl_x509_parse(stream_context_get_options($socket)['ssl']['peer_certificate']);
    if (!isset($cert['validTo_time_t'])) exit('tls');
    response($socket, '220');
    fwrite($socket, "EHLO [172.30.240.11]\r\n");
    $reply = response($socket, '250');
    fwrite($socket, "QUIT\r\n");
    fclose($socket);
    foreach (array_slice($reply, 1) as $extension) {
        if (preg_match('/^AUTH(?:\s+\S+)*\s+(?:PLAIN|LOGIN)(?:\s|$)/i', $extension)) {
            exit('ok ' . $cert['validTo_time_t']);
        }
    }
    exit('auth');
}
"""

ERRORS = {
    'mapping': 'NovaVerse must resolve the submission hostname to the private Stalwart address only.',
    'tcp': 'Check cn-data connectivity and the Stalwart submissions listener on port 465.',
    'tls': 'Verify implicit TLS, the certificate name, dates and full trusted chain. See OWNER-SUBMISSION.md.',
    'smtp': 'Expected an SMTP greeting and successful EHLO over verified TLS.',
    'auth': 'Stalwart must advertise AUTH PLAIN or LOGIN on the secure submissions listener.',
}


def container(r, marker):
    site.check(site.stock(site.ROLE, marker['sources'][site.ROLE]), 'Expected the stock NovaVerse deployment.')
    for name in ('stalwart', site.ROLE):
        item = json.loads(r.run('docker', 'inspect', '--type', 'container', 'cn-owner-' + name))[0]
        site.check(item['Name'] == '/cn-owner-' + name and re.fullmatch('[a-f0-9]{64}', item['Id'])
                   and item['State']['Running'] and not item['State']['Restarting']
                   and item['Image'] == marker['images'][name] and not item['HostConfig']['Privileged']
                   and item['NetworkSettings']['Networks']['cn-data']['IPAddress'] == dict(r.networks(name))['data'],
                   'Review the installed ' + name + ' image and network.')
    site.check(item['Config']['User'] == 'www-data' and site.MAIL_ALIAS in (item['HostConfig']['ExtraHosts'] or [])
               and [(m['Source'], m['RW']) for m in item['Mounts'] if m['Destination'] == BUNDLE]
               == [(str(r.ROOT/'trust/bundle.pem'), False)],
               'Check the NovaVerse mail address and read-only CA mount. Run upgrade_novaverse.py first.')
    return item['Id']


def remote(r):
    r.host()
    site.check(r.ROOT.resolve(strict=True) == r.ROOT and r.ROOT.stat().st_uid == 0
               and not r.ROOT.stat().st_mode & 0o077, 'Unsafe owner directory.')
    with (r.ROOT/'.deployment.lock').open('rb') as lock:
        fcntl.flock(lock, fcntl.LOCK_SH | fcntl.LOCK_NB)
        cid = container(r, json.loads(site.private(r.ROOT/'installed.json')))
        php = PROBE + f"""
if (gethostbynamel('{HOST}') !== ['{ADDRESS}']) exit('mapping');
probe('{HOST}', '{ADDRESS}', 465, '{BUNDLE}');
"""
        result = r.run('docker', 'exec', '--user', 'www-data', cid, 'php', '-d', 'display_errors=0',
                       '-r', php, timeout=25)
        site.check(re.fullmatch(r'ok [0-9]{1,11}', result), ERRORS.get(result, 'Unexpected SMTP check result.'))
        expiry = datetime.fromtimestamp(int(result.split()[1]), timezone.utc)
        print(f'NovaVerse → {HOST}:465 ({ADDRESS}) TLS verified. Certificate expires {expiry:%Y-%m-%d %H:%M UTC}.')
        print('SMTP password authentication advertised. No login attempted or message sent.')


def send(workspace):
    import owner
    import owner_receiver
    cfg = json.loads(owner.private(workspace, 'owner.json'))
    pin = workspace/Path(cfg.get('host_key') or 'host.pub').expanduser()
    identity = Path(cfg['identity']).expanduser()
    site.check(identity.is_absolute(), 'Check the owner identity path.')
    code = ('import types, sys\nr = types.ModuleType("receiver")\n'
            f'exec({Path(owner_receiver.__file__).read_bytes()!r}, r.__dict__)\n'
            's = types.ModuleType("owner_novaverse")\nsys.modules[s.__name__] = s\n'
            f'exec({Path(site.__file__).read_bytes()!r}, s.__dict__)\n'
            f'exec({Path(__file__).read_bytes()!r}, dict(__name__="submission", receiver=r))\n')
    with owner.bootstrap.owner_connection(identity, pin) as ssh:
        status = subprocess.run([*ssh, 'sudo -n /usr/bin/python3 -IB -'], input=code.encode(),
                                env=owner.bootstrap.fido_env()).returncode
        site.check(not status, 'Submission check failed.')


if __name__ == 'submission':
    try:
        remote(receiver)
    except Exception as exc:
        sys.exit(str(exc) if type(exc) is RuntimeError else 'Submission check stopped (' + type(exc).__name__ + ')')
elif __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('workspace', nargs='?', type=Path, default=Path.home()/'.celestia-owner')
    args = parser.parse_args()
    try:
        send(args.workspace.expanduser().resolve())
    except Exception as exc:
        sys.exit(str(exc) if type(exc) is RuntimeError else 'Check the owner workspace and pinned SSH connection.')
