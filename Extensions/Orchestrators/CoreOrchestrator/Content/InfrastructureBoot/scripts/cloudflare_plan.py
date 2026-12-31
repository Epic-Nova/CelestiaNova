"""List public A records from an installed owner server over the pinned VPN connection."""
import argparse
import ipaddress
import json
from pathlib import Path
import re
import subprocess
import sys

import owner

# Project public fields on the server. Never transfer the install marker or owner config.
READ = b"""
import json
from pathlib import Path
root = Path('/etc/celestia-owner')
sources = json.loads((root/'installed.json').read_bytes())['sources']
cfg = json.loads((root/'secrets/celestia/dashboard-owner.json').read_bytes())
print(json.dumps([cfg['public_ip'], {role: row['domain'] for role, row in sources.items()}]))
"""


def records(address, domains):
    ip = ipaddress.IPv4Address(address)
    if not ip.is_global or ip.is_multicast:
        raise ValueError('Expected public server IPv4')
    portal = domains['network-portal'].lower().rstrip('.')
    rows = []
    for role, domain in sorted(domains.items()):
        if role == 'network-portal':
            continue
        name = domain.lower().rstrip('.')
        if (name == portal or len(name) > 253 or not re.fullmatch('[a-z0-9-]+', role)
                or not re.fullmatch(r'(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}', name)):
            raise ValueError('Check installed domains')
        rows.append(f'{name:<45} A  {ip}  DNS only  300  {role}')
    return rows


def main(workspace):
    config = json.loads(owner.private(workspace, 'owner.json'))
    identity = Path(config['identity']).expanduser()
    if not identity.is_absolute():
        raise ValueError('Invalid identity path')
    host_key = workspace / Path(config.get('host_key') or 'host.pub').expanduser()
    with owner.bootstrap.owner_connection(identity, host_key) as ssh:
        data = subprocess.run([*ssh, 'sudo -n /usr/bin/python3 -IB -'], input=READ,
                              stdout=subprocess.PIPE, check=True, env=owner.bootstrap.fido_env())
    rows = records(*json.loads(data.stdout))
    print('Proposed Cloudflare records for installed applications. Verify public TLS before switching.')
    print(*rows, sep='\n')
    print('Keep dashboard DNS private. Leave NS, DS and MX unchanged. No changes made.')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('workspace', nargs='?', type=Path, default=Path.home()/'.celestia-owner')
    try:
        main(parser.parse_args().workspace.expanduser().resolve())
    except (OSError, ValueError, KeyError, owner.bootstrap.Invalid, subprocess.CalledProcessError) as exc:
        sys.exit('Check VPN, owner identity and installed server configuration. '+type(exc).__name__)
