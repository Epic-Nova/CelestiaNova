"""Repair the installed portal through the existing pinned owner VPN connection."""
import argparse
import json
from pathlib import Path
import subprocess
import sys

import owner


def main(workspace, check_control=False, inventory=False, gateway=False, cloudflare=None, restore=None, website=False, services=False, catalog=False):
    config = json.loads(owner.private(workspace, 'owner.json'))
    identity = Path(config['identity']).expanduser()
    if not identity.is_absolute():
        raise ValueError('Missing absolute owner identity path')
    host_key = workspace / Path(config.get('host_key') or 'host.pub').expanduser()
    script = Path(__file__).with_name('repair-portal.sh').read_bytes()
    if cloudflare or restore:
        import repair_cloudflare
        pair = repair_cloudflare.pair_of(cloudflare or restore)
        mode = 'restore' if restore else 'apply'
        command = 'set -eu\n/usr/bin/python3 -IB - '+mode+' '+' '.join(pair)+" <<'PYTHON'\n"
        script = command.encode() + Path(__file__).with_name('repair_cloudflare.py').read_bytes() + b"\nPYTHON\n"
    if catalog:
        import repair_catalog
        script = repair_catalog.script()
    if services:
        script = Path(__file__).with_name('check_services.sh').read_bytes()
    if website:
        import owner_receiver
        code='ERRORS='+repr(owner_receiver.NOVAVERSE_ERRORS)+'\n'+Path(__file__).with_name('repair_website.py').read_text()
        script=b"set -eu\npython3 -IB - <<'PYTHON'\n"+code.encode()+b"\nPYTHON\n"
    if gateway:
        script = b"set -eu\npython3 -IB - <<'PYTHON'\n" + Path(__file__).with_name('repair_gateway.py').read_bytes() + b"\nPYTHON\n"
    if inventory:
        import repair_inventory
        script = repair_inventory.script()
    if check_control:
        # Run only if repair completed successfully. The remote shell reads its script on stdin.
        script = b'set -e\n(\n' + script + b'\n)\n' + Path(__file__).with_name('check-operator.sh').read_bytes()
    with owner.bootstrap.owner_connection(identity, host_key) as ssh:
        return subprocess.run([*ssh, 'sudo -n /bin/bash -s'], input=script,
                              env=owner.bootstrap.fido_env()).returncode


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('workspace', nargs='?', type=Path, default=Path.home()/'.celestia-owner')
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument('--repair-gateway', action='store_true', help='Check portal to Gateway TLS and reload the owner nginx proxy if needed')
    modes.add_argument('--repair-inventory', action='store_true', help='Repair local image inventory and briefly restart the Primary')
    modes.add_argument('--check-control', action='store_true', help='Request one disposable, unapproved device challenge after repair')
    modes.add_argument('--cloudflare', nargs=2, metavar=('NS1','NS2'), help='Verify Cloudflare NS for epicnova.net and restart the Primary with this policy')
    modes.add_argument('--restore-mirai', nargs=2, metavar=('NS1','NS2'), help='Undo the temporary Epic Nova policy for the supplied pair')
    modes.add_argument('--website', action='store_true', help='Install NovaVerse outage page and check the owner origin')
    modes.add_argument('--check-services', action='store_true', help='Read-only portal, gateway and Auth discovery diagnostics')
    modes.add_argument('--repair-catalog', action='store_true', help='Connect the stock gateway to the Primary catalog')
    args = parser.parse_args()
    try:
        sys.exit(main(args.workspace.expanduser().resolve(), args.check_control, args.repair_inventory, args.repair_gateway, args.cloudflare, args.restore_mirai, args.website, args.check_services, args.repair_catalog))
    except (OSError, ValueError, KeyError, owner.bootstrap.Invalid) as exc:
        sys.exit('Check owner.json, the VPN and SSH identity. '+type(exc).__name__)
