"""Enable an audited service image catalog on the owner host after management setup."""
import argparse
import fcntl
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile

SCRIPTS = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPTS))
import owner_services as builder

UNIT = b"""[Unit]
Description=Build one approved Celestia service image
After=docker.service
Requires=docker.service
[Service]
Type=oneshot
TimeoutStartSec=1200
ExecStart=/usr/bin/python3 -IB /usr/local/lib/celestia-owner/owner_services.py
UMask=0077
NoNewPrivileges=yes
ProtectSystem=strict
ProtectHome=yes
PrivateTmp=yes
PrivateDevices=yes
RestrictAddressFamilies=AF_UNIX
ReadWritePaths=/var/lib/celestia-owner-builds/queue /var/lib/celestia-owner-builds/work
StandardOutput=null
StandardError=null
"""


PLACEMENT = b"""[Unit]
Description=Apply reviewed Celestia placements and verify receipts
After=network-online.target
ConditionPathExists=/var/lib/celestia-owner-builds/placement.json
[Service]
Type=oneshot
TimeoutStartSec=900
ExecStart=/usr/bin/python3 -IB /usr/local/lib/celestia-owner/owner_placement.py --worker
UMask=0077
NoNewPrivileges=yes
ProtectSystem=strict
ProtectHome=yes
PrivateTmp=yes
PrivateDevices=yes
RestrictAddressFamilies=AF_UNIX AF_INET AF_INET6
ReadWritePaths=/var/lib/celestia-owner-builds/queue
"""

TIMER = b"""[Unit]
Description=Collect Celestia fleet placement receipts
[Timer]
OnBootSec=60
OnUnitInactiveSec=60
AccuracySec=5
[Install]
WantedBy=timers.target
"""


def install(path, data):
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as out:
        out.write(data)
        out.flush()
        os.fchmod(out.fileno(), 0o644)
        os.fsync(out.fileno())
        os.replace(out.name, path)


def approve(specs):
    builder.check(isinstance(specs, dict) and 1 <= len(specs) <= 12)
    result = {}
    for extension, spec in specs.items():
        builder.check(set(spec) == {'network','release','base','packages','binaries','env'})
        builder.options(spec)
        meta = builder.release(extension, spec)
        with tempfile.TemporaryDirectory(dir=builder.ROOT/'work') as tmp:
            packs = Path(tmp)/'packages'
            builder.unpack(spec, spec['packages'], packs)
            for binary in spec['binaries']:
                builder.resolve(binary, packs, spec['packages'], True)
            for choices in spec['env'].values():
                for ref in choices:
                    builder.resolve(ref, packs, spec['packages'])
        result[extension] = dict(spec, **meta)
    builder.check(sum(len(builder.rings(spec)) for spec in result.values()) <= 32)
    builder.check(len(json.dumps(result).encode()) <= 65536)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('policy', type=Path, nargs='?', help='root-owned approved service image catalog')
    parser.add_argument('--placement', type=Path, help='root-owned placement policy for approved packages')
    args = parser.parse_args()
    if not (args.policy or args.placement):
        parser.error('Pass a catalog or --placement POLICY')
    os.umask(0o077)
    builder.check(os.geteuid() == 0)
    builder.trusted(builder.LIB, True)
    builder.trusted(builder.LIB/'owner_management.py')
    for folder in (builder.ROOT, builder.ROOT/'packages', builder.ROOT/'releases',
                   builder.ROOT/'queue', builder.ROOT/'work'):
        folder.mkdir(mode=0o700, exist_ok=True)
        builder.check(builder.trusted(folder, True).st_mode & 0o077 == 0)
    with (builder.OWNER.parent/'.deployment.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        builder.check(not builder.busy(builder.current()))
        specs = approve(builder.read(args.policy.absolute())) if args.policy else {}
        sources = [SCRIPTS/name for name in ('owner_services.py','service_runtime.py')]
        if args.placement:
            import owner_placement as placement
            cfg = builder.read(args.placement.absolute(), 1024**2)
            builder.check(0 < len(cfg['offerings']) <= 32 and len(cfg['hosts']) <= 128 and len(cfg.get('capacity', {})) <= 64)
            for offering in cfg['offerings']:
                placement.resource(cfg, {}, offering)
            kit = SCRIPTS.parents[5]/'Tools/DeploymentKit'
            sources.extend((SCRIPTS/'owner_placement.py', kit/'fleet_common.py', kit/'fleet_secrets.py'))
        for source in sources:
            name = source.name
            data = source.read_bytes()
            compile(data, name, 'exec')
            install(builder.LIB/name, data)
        install(Path('/etc/systemd/system')/builder.UNIT, UNIT)
        if args.placement:
            install(Path('/etc/systemd/system')/placement.UNIT, PLACEMENT)
            install(Path('/etc/systemd/system/celestia-placement.timer'), TIMER)
        subprocess.run(['/usr/bin/systemctl','daemon-reload'], check=True)
        if args.policy:
            builder.save(builder.ROOT/'catalog.json', specs)
            print('Approved service image builders:', ', '.join(sorted(specs)))
        if args.placement:
            builder.save(builder.ROOT/placement.POLICY, cfg)
            subprocess.run(['/usr/bin/systemctl','enable','--now','celestia-placement.timer'], check=True)
            print('Placement policy installed. Open Services to review a placement.')


if __name__ == '__main__':
    main()
