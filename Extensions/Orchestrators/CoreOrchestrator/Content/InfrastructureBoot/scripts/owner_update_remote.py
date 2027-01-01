"""Read the installed owner release over the pinned VPN. Emit no environment or keys."""
import fcntl
import json
import os
from pathlib import Path
import re
import subprocess


def selection(env):
    # Use the same defaults as the installed Primary's owner_dashboard.configure.
    values = {}
    for entry in env:
        key, _, value = entry.partition('=')
        if key in ('CELESTIA_CATALOG_ENVIRONMENT', 'CELESTIA_CATALOG_DEPLOYMENT'):
            if key in values or not re.fullmatch('[a-z0-9][a-z0-9.-]{0,62}', value):
                raise RuntimeError('Ambiguous Primary selection')
            values[key] = value
    return dict(environment=values.get('CELESTIA_CATALOG_ENVIRONMENT', 'production'),
                deployment=values.get('CELESTIA_CATALOG_DEPLOYMENT', 'release'))


def inspect_target():
    root = Path('/etc/celestia-owner')
    if (root.resolve(strict=True) != root or root.stat().st_uid or root.stat().st_mode & 0o077
            or os.geteuid() or os.environ.get('SUDO_USER') != 'celestia-admin'):
        raise RuntimeError('Unexpected owner directory or user')
    check = subprocess.check_output(['/usr/local/sbin/celestia-bootstrap', 'verify'],
                                    stdin=subprocess.DEVNULL, timeout=60)
    if check != b'locked\n':
        raise RuntimeError('Owner verification failed')
    with (root/'.deployment.lock').open('rb') as lock:
        fcntl.flock(lock, fcntl.LOCK_SH | fcntl.LOCK_NB)
        current = json.loads((root/'installed.json').read_bytes())
        cfg = json.loads((root/'secrets/celestia/dashboard-owner.json').read_bytes())
        state = json.loads(Path('/var/lib/celestia-bootstrap/state.json').read_bytes())
        if (not current.get('initial_account') or cfg['account'] != current['initial_account']
                or state['phase'] != 'locked'):
            raise RuntimeError('Unexpected deployment')
        versions = {}
        for role in ('network-portal', 'auth-api', 'novaverse', 'celestia', 'gateway'):
            inspection = subprocess.check_output(['docker','inspect','--type','container','cn-owner-'+role], timeout=20)
            row, = json.loads(inspection)
            if (not row['State']['Running'] or (role not in ('gateway', 'celestia') and row['Image'] != current['images'][role])
                    or row['State'].get('Health', {}).get('Status', 'healthy') != 'healthy'):
                raise RuntimeError('Check running containers')
            if role == 'celestia':
                scope = selection(row['Config']['Env'])
            if role in ('gateway', 'celestia'):
                continue
            source = current['sources'][role]
            ref = source['ref']
            if not re.fullmatch('[a-f0-9]{40}', ref):
                raise RuntimeError('Missing revision')
            versions[role] = dict(ref=ref, image=row['Image'], **{name:source[name] for name in
                ('repository','context','port','domain','dockerfile')})
        return dict(**scope, versions=versions, dns=(root/'dns/policy').is_file(),
                    vpn=state['config'].get('dashboard_vpn') is True)


if __name__ == '__main__':
    print(json.dumps(inspect_target()))
