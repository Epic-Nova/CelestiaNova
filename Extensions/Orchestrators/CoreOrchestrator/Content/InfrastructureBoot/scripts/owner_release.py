"""Closed owner package format. The trusted client pins the entire file before parsing it."""
import argparse
import gzip
import hashlib
import io
import json
import os
from pathlib import Path
import stat
import tarfile
import tempfile
import zipfile

import owner_sources
import upgrade_controls

HERE = Path(__file__).resolve().parent
BASE = HERE.parent
ROLES = ('network-portal', 'auth-api', 'novaverse')
MAX_PACKAGE = 128 * 1024 * 1024
RELEASE = 'owner-2.0.8'
# 2.0.2 and 2.0.3 differed only in the NovaVerse updater. 2.0.4 needs
# its own signed-off archive, including the new website build context.
PREVIOUS_202 = '9495c5d5488b09a480941fd39f2371f82cf687293fb1726820b24a916157fc99'
REPAIR_203 = '85ffa83f0377acecc0ae87a341291581cb2b812cc9ea55911bb28ccfa6d4e070'
GATEWAY_204 = 'c684d2b0bacaa9c78ebd0453ed4bc1a39969174f1828de8407b95f925b3cbfe4'
WORKER = 'Celestia-Worker-Ubuntu22-amd64-2.0.1.tar.gz'
PULSE = 'PulseCore-Traefik-2.0.2.tar.gz'
LOCK = HERE / 'owner_release.sha256'
RECIPE = '.celestia/Dockerfile'
WORKER_FILES = (
    'owner_management.py', 'owner_mail.py', 'owner_dns_broker.py', 'owner_dns_records.json',
    'owner_vpn.py', 'owner_vpn_auth.php', 'server-bootstrap/ubuntu22.sh', 'owner_novaverse_client.php',
)
# The uploader runs exclusively from the checked-out, trusted client. Require the
# exact receiver and migration logic that the publisher tested alongside the images.
HELPERS = ('owner_update_remote.py', 'upgrade_portal.py', 'upgrade_auth.py', 'upgrade_novaverse.py', 'upgrade_controls.py',
           'owner_receiver.py', 'owner_sources.py', 'owner_novaverse.py', 'enable_dns.py', 'enable_vpn.py', 'check_services.sh',
           'enable_team_vpn.py', 'team_vpn_worker.py', 'publish_vpn.py', 'dashboard_notice.py', 'owner/dashboard.html', 'cloudflare_tls.py',
           'team-vpn/Windows.cmd', 'team-vpn/macOS.command', 'team-vpn/Linux.sh',
           'team-vpn/setup.py', 'team-vpn/README.txt')


class Invalid(ValueError):
    pass


def require(ok):
    if not ok:
        raise Invalid('Package and client do not match.')


def sha(data):
    return hashlib.sha256(data).hexdigest()


def sources():
    plan = json.loads((BASE/'examples/ubuntu22-owner.infraboot').read_bytes())
    return {role: next(n['source'] for n in plan['nodes'] if n['id'] == role) for role in ROLES}


def modules():
    return [BASE/'deploy/celestia'/name for name in upgrade_controls.ORIGINAL] + [
        HERE/name for name in (*WORKER_FILES, *HELPERS)]


def manifest(entries):
    doc = dict(format='celestia.owner.v1', release=RELEASE, target='ubuntu-22.04', sources=sources(),
               files={name: dict(bytes=len(data), sha256=sha(data)) for name, data in entries.items()})
    return (json.dumps(doc, sort_keys=True, indent=2)+'\n').encode()


def create(entries):
    files = {'manifest.json': manifest(entries), **entries}
    out = io.BytesIO()
    with zipfile.ZipFile(out, 'w', compression=zipfile.ZIP_STORED) as target:
        for name, data in sorted(files.items()):
            target.writestr(zipfile.ZipInfo(name), data)
    require(len(out.getvalue()) <= MAX_PACKAGE)
    return out.getvalue()


def worker_bundle():
    # Keep the source tree structure for the bundled ContentForge build.
    repo = HERE.parents[5]
    kit = repo/'Tools/DeploymentKit'
    files = [kit/(name+'.py') for name in (
        'celestia_release', 'role_bundle', 'fleet_bootstrap', 'fleet_prerequisites', 'fleet_common',
        'fleet_host', 'fleet_download', 'fleet_secrets', 'fleet_runtime', 'fleet_traffic', 'fleet_updates')]
    files.extend(kit/'fleet'/name for name in (
        'install-barebone.sh','build-contentforge.sh','ContentForgeBootstrap.cpp','identity.example.json',
        'celestia-bootstrap.service','celestia-bootstrap.timer','celestia-role@.service'))
    files.extend(repo/'Extensions/Core/ContentForge/Source'/('ArtifactRegistry.'+ext) for ext in ('h','cpp'))
    files.append(repo/'Source/Public/ExtensionSpecific/IVerifiedArtifactTransport.h')
    content = {p.relative_to(repo).as_posix():p.read_bytes() for p in files}
    heading = '## Barebone'
    instructions = (kit/'fleet/README.md').read_text(encoding='utf-8').split(heading,1)[1].split('## Getrennte private Dienste',1)[0]
    content['Tools/DeploymentKit/fleet/README.md'] = (heading + instructions).encode()
    return bundle('Celestia-Worker/',content)


def pulse_bundle():
    # Only the publisher needs the native sources. The client can export this
    # pinned Docker context without giving the proxy access to its repository.
    repo = HERE.parents[5]
    pulse = repo/'Extensions/Core/PulseCore'
    files = [pulse/'Source'/name for name in ('IPulseTelemetryProvider.h','TelemetryStore.h','TelemetryStore.cpp',
                                              'TraefikTelemetry.h','TraefikTelemetry.cpp')]
    files.extend(pulse/'Content/Traefik'/name for name in (
        'Dockerfile','collector.cpp','pulse.compose.yaml','pulse-network.compose.yaml','README.md'))
    files.extend(BASE/'deploy/network'/name for name in ('traefik.yml','host-proxy.yml'))
    files.append(repo/'Source/ThirdParty/json.hpp')
    return bundle('',{path.name:path.read_bytes() for path in files})


def bundle(prefix, content):
    out = io.BytesIO()
    with gzip.GzipFile(fileobj=out,mode='wb',mtime=0) as zipped, tarfile.open(fileobj=zipped,mode='w|') as tar:
        for name, data in sorted(content.items()):
            item = tarfile.TarInfo(prefix+name)
            item.size = len(data)
            item.mode = 0o755 if name.endswith('.sh') else 0o644
            tar.addfile(item, io.BytesIO(data))
    return out.getvalue()


def publish():
    entries = {path.relative_to(BASE).as_posix(): path.read_bytes() for path in modules()}
    entries[WORKER] = worker_bundle()
    entries[PULSE] = pulse_bundle()
    with tempfile.TemporaryDirectory() as tmp:
        snapshots = owner_sources.Snapshots(Path(tmp))
        for role, source in sources().items():
            dest = Path(tmp)/role
            require(snapshots.fetch(source, dest) == RECIPE)
            with tarfile.open(dest, 'r:gz') as arc:
                require(arc.getmember(RECIPE).isfile())
            entries['images/'+role+'.tar.gz'] = dest.read_bytes()
    return create(entries)


def read(path, *, resume=False):
    if path.suffix != '.cnupdate' or not stat.S_ISREG(path.lstat().st_mode):
        raise Invalid('Select a regular .cnupdate file.')
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), 'rb') as raw:
        info = os.fstat(raw.fileno())
        require(stat.S_ISREG(info.st_mode) and 0 < info.st_size <= MAX_PACKAGE)
        data = raw.read(MAX_PACKAGE + 1)
    # No key or program supplied by the package gets to decide its own trust.
    approved = LOCK.read_text(encoding='ascii').strip()
    digest = sha(data)
    if resume and approved == REPAIR_203 and digest == PREVIOUS_202:
        # Reconstruct the exact publisher artifact in memory. Never run the
        # superseded helper, write over the original file or accept a local
        # substitution without rechecking the complete current release pin.
        with zipfile.ZipFile(io.BytesIO(data)) as previous:
            parts = {k: previous.read(k) for k in previous.namelist() if k != 'manifest.json'}
        parts['scripts/upgrade_novaverse.py'] = (HERE/'upgrade_novaverse.py').read_bytes()
        data = create(parts)
        digest = sha(data)
    require(digest == approved)
    expected = {p.relative_to(BASE).as_posix(): p for p in modules()}
    names = set(expected) | {WORKER, PULSE} | {'images/'+role+'.tar.gz' for role in ROLES}
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        require(sorted(archive.namelist()) == sorted(names | {'manifest.json'}))
        require(all(entry.compress_type == zipfile.ZIP_STORED for entry in archive.infolist()))
        entries = {name: archive.read(name) for name in names}
        require(archive.read('manifest.json') == manifest(entries))
        require(all(entries[name] == path.read_bytes() for name, path in expected.items()))
    with tarfile.open(fileobj=io.BytesIO(entries['images/network-portal.tar.gz']), mode='r:gz') as portal:
        owner_sources.check_portal_schemas(portal)
    return digest, entries


if __name__ == '__main__':
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument('--verify', type=Path)
    mode.add_argument('--build', type=Path, help='Publisher only. Write an archive to a new .cnupdate file and print its digest.')
    parser.add_argument('--export-worker', type=Path, help='With --verify, copy the barebone Linux worker to a new file.')
    parser.add_argument('--export-pulse', type=Path, help='With --verify, export the optional private Traefik collector.')
    args = parser.parse_args()
    if (args.export_worker or args.export_pulse) and not args.verify:
        parser.error('Choose the trusted .cnupdate package with --verify.')
    if args.build:
        require(args.build.suffix == '.cnupdate')
        package = publish()
        with args.build.open('xb') as stream:
            stream.write(package)
        print(sha(package))
    else:
        digest, files = read(args.verify)
        for path, name in ((args.export_worker, WORKER), (args.export_pulse, PULSE)):
            if path:
                with path.open('xb') as stream:
                    stream.write(files[name])
        print(digest)
