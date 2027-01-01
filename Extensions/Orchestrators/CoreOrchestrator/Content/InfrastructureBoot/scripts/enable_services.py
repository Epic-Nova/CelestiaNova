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
    builder.check(len(json.dumps(result).encode()) <= 65536)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('policy', type=Path, help='root-owned approved JSON file')
    args = parser.parse_args()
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
        specs = approve(builder.read(args.policy.absolute()))
        for name in ('owner_services.py','service_runtime.py'):
            data = (SCRIPTS/name).read_bytes()
            compile(data, name, 'exec')
            install(builder.LIB/name, data)
        install(Path('/etc/systemd/system')/builder.UNIT, UNIT)
        subprocess.run(['/usr/bin/systemctl','daemon-reload'], check=True)
        builder.save(builder.ROOT/'catalog.json', specs)
    print('Approved service image builders:', ', '.join(sorted(specs)))


if __name__ == '__main__':
    main()
