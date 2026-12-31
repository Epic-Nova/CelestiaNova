"""Reconcile the default Epic Nova owner policy with an explicitly approved Cloudflare pair."""
import fcntl
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
import tempfile
import time

PRIMARY = 'cn-owner-celestia'
ZONE = 'epicnova.net'
STAGED = ['mirai.epicnova.net']


def pair_of(names):
    pair = sorted(n.lower().removesuffix('.') for n in names)
    if len(set(pair)) != 2 or len(pair) != 2 or not all(
            re.fullmatch(r'[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.ns\.cloudflare\.com', n) for n in pair):
        raise ValueError('Provide the two distinct Cloudflare nameservers.')
    return pair


def change(policy, pair, modern, undo):
    if policy['network'] != 'first':
        raise ValueError('Unexpected network')
    if policy['nameservers'] == pair and 'cloudflare_nameservers' not in policy:
        if undo or modern:
            policy['nameservers'] = STAGED
        else:
            return
    if policy['nameservers'] != STAGED or policy.get('cloudflare_nameservers', pair) != pair:
        raise ValueError('Custom DNS policy. Review manually.')
    if undo:
        policy.pop('cloudflare_nameservers', None)
    elif modern:
        policy['cloudflare_nameservers'] = pair
    else:
        # Legacy builds use this one list for verification and the zone editor.
        policy['nameservers'] = pair


def docker(*args):
    return subprocess.check_output(['docker', *args], timeout=60, text=True).strip()


def healthy():
    return docker('inspect', '--format', '{{.State.Health.Status}}', PRIMARY) == 'healthy'


def restart():
    docker('restart', PRIMARY)
    for _ in range(45):
        time.sleep(2)
        if healthy():
            return
    raise RuntimeError('Primary health timeout')


def save(path, data, info):
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as out:
        os.fchown(out.fileno(), info.st_uid, info.st_gid)
        out.write(data)
        out.flush()
        os.fsync(out.fileno())
    os.replace(out.name, path)


def apply(path, pair, undo):
    if path.resolve(strict=True) != path or not healthy():
        raise ValueError('Check Primary health and owner path')
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), 'rb') as src:
        info = os.fstat(src.fileno())
        if not stat.S_ISREG(info.st_mode) or stat.S_IMODE(info.st_mode) != 0o600 or info.st_nlink != 1:
            raise ValueError('Unexpected configuration permissions')
        raw = src.read()
    cfg = json.loads(raw)
    policy = cfg['zones'][ZONE]
    before = policy.copy()
    modern = docker('exec', PRIMARY, 'python3', '-IBc',
                    "from pathlib import Path; print('cloudflare_nameservers' in Path('/opt/infrastructureboot/dashboard_sites.py').read_text())") == 'True'
    if not undo:
        observed = docker('exec', PRIMARY, 'dig', '+short', '+tries=1', '+time=4', ZONE+'.', 'NS')
        if pair_of(observed.splitlines()) != pair:
            raise ValueError('Observed delegation differs from the approved pair')
    change(policy, pair, modern, undo)
    if not modern and not undo:
        print('Legacy Primary. Keep CoreDNS edits paused until upgrade or restoration.')
    if before == policy:
        print('Owner policy already matches.')
        return
    data = json.dumps(cfg, indent=2).encode()
    if path.lstat().st_ino != info.st_ino or path.read_bytes() != raw:
        raise ValueError('Configuration changed during verification')
    save(path, data, info)
    try:
        restart()
        actual = docker('exec', PRIMARY, 'python3', '-IBc',
                        "import json; p=json.load(open('/state/dashboard/dashboard.json'))['sites']['zones']['epicnova.net']; "
                        "print(' '.join(p.get('cloudflare_nameservers',p['nameservers'])))")
        if actual.split() != (STAGED if undo else pair):
            raise RuntimeError('Running policy mismatch')
    except BaseException:
        print('Primary verification failed. Restoring previous policy.', file=sys.stderr)
        save(path, raw, info)
        restart()
        raise
    print('Primary healthy. Reconnect and reload Network control. Public DNS unchanged.')


if __name__ == '__main__':
    root = Path('/etc/celestia-owner')
    with (root/'.dns-policy.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        apply(root/'secrets/celestia/dashboard-owner.json', pair_of(sys.argv[2:]), sys.argv[1]=='restore')
