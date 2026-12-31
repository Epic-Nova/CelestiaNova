"""Repair the installed portal through the existing pinned owner VPN connection."""
import json
from pathlib import Path
import subprocess
import sys

import owner


def main(workspace):
    config = json.loads(owner.private(workspace, 'owner.json'))
    identity = Path(config['identity']).expanduser()
    if not identity.is_absolute():
        raise ValueError('Missing absolute owner identity path')
    host_key = workspace / Path(config.get('host_key') or 'host.pub').expanduser()
    script = Path(__file__).with_name('repair-portal.sh').read_bytes()
    with owner.bootstrap.owner_connection(identity, host_key) as ssh:
        return subprocess.run([*ssh, 'sudo -n /bin/bash -s'], input=script,
                              env=owner.bootstrap.fido_env()).returncode


if __name__ == '__main__':
    try:
        sys.exit(main((Path(sys.argv[1]) if len(sys.argv)>1 else Path.home()/'.celestia-owner').expanduser().resolve()))
    except (OSError, ValueError, KeyError, owner.bootstrap.Invalid) as exc:
        sys.exit('Check owner.json, the VPN and SSH identity. '+type(exc).__name__)
