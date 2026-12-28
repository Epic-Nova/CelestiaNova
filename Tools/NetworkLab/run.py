"""Disposable PostgreSQL + two-site WireGuard lab. See README.md."""
import argparse
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import subprocess
import tempfile

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[1]
DNS = REPO / 'Extensions/Orchestrators/Networking/CoreDNSOrchestrator'
FIREWALL = REPO / 'Extensions/Core/KeyForge/Content/check-service-vpn-firewall'


def checked(*cmd, **kwargs):
    return subprocess.run(cmd, check=True, capture_output=True, timeout=90, **kwargs).stdout.decode()


def binary(name, folder):
    path = shutil.which(name)
    if not path:
        raise RuntimeError(f'{name} missing from PATH')
    with open(path, 'rb') as exe:
        if exe.read(4) != b'\x7fELF':
            raise RuntimeError(f'Provide the ELF binary, not a wrapper, for {name}')
    shutil.copy(path, folder / 'bin' / name)
    for line in checked('ldd', path).splitlines():
        if 'not found' in line:
            raise RuntimeError(line.strip())
        if '=> /' in line:
            lib = Path(line.split('=> ')[1].split(' (')[0])
            dest = folder / 'lib' / lib.name
            if not dest.exists():
                shutil.copy(lib, dest)


def prepare(work, package):
    data = work / 'guest'
    seeds, vault, pki = (work / key for key in ('seeds', 'vault', 'pki'))
    for d in (data, seeds, vault, pki, data / 'bin', data / 'lib'):
        d.mkdir(mode=0o700)
    env = {k: v for k, v in os.environ.items() if not k.startswith(
        ('KEYFORGE_', 'CELESTIA_', 'PG', 'STALWART_', 'WIREGUARD_'))}
    env.update(KEYFORGE_SEED_ROOT=str(seeds), CREDENTIALS_DIRECTORY=str(vault),
               KEYFORGE_PKI_ROOT=str(pki), CELESTIA_LOG_DIRECTORY=str(work / 'logs'))
    (vault / 'keyforge_pki-ca-password').write_text(secrets.token_hex(32))

    def keyforge(command, value):
        out = checked(package / 'bin/CelestiaNova', '--run-once', '--load-extension', 'keyforge',
                      '--status-file', work / 'status', '--keyforge-' + command, value, cwd=package, env=env)
        return next(json.loads(line) for line in out.splitlines() if line.startswith('{'))

    def seed(service, cluster='staging', **params):
        request = work / 'seed.json'
        request.write_text(json.dumps(dict(service=service, cluster=cluster, **params)))
        keyforge('seed', request)
        return seeds / (service + '-' + cluster)

    keyforge('ca', 'init')
    name = 'pg.staging.epicnova.net'
    issuance = keyforge('internal', name)['id']
    shutil.copy(pki / 'authority/ca.pem', data / 'ca.pem')
    shutil.copy(pki / issuance / 'fullchain.pem', data / 'server.pem')
    shutil.copy(pki / issuance / 'privkey.pem', data / 'server.key')
    # Prepare the actual tunnel, nginx rules and internal certificate without
    # bringing up Docker Compose. Only synthetic keys enter this isolated lab.
    runtime = work / 'runtime'
    runtime.mkdir(mode=0o700)
    for device in ('portal', 'alice', 'carol'):
        folder = seed('wireguard', device)
        shutil.copy(folder / ('keyforge_wireguard-' + device), vault if device == 'portal' else data)
        shutil.copy(folder / 'wireguard.pub', data / (device + '.pub'))
    (vault / 'keyforge_stalwart-bootstrap-first').write_text(secrets.token_hex(32))
    env.update(CELESTIA_RUNTIME_ROOT=str(runtime), STALWART_MAIL_ADDRESS='127.0.0.1',
               WIREGUARD_ADDRESS='10.77.1.1/29', WIREGUARD_LISTEN_PORT='51820',
               WIREGUARD_PEER_ADDRESS='10.77.1.2', WIREGUARD_PRIVATE_KEY='keyforge://wireguard/portal',
               WIREGUARD_PEER_PUBLIC_KEY=(data / 'alice.pub').read_text().strip(),
               WIREGUARD_ADDITIONAL_PEERS='10.77.1.3:' + (data / 'carol.pub').read_text().strip())
    checked(package / 'bin/CelestiaNova', '--run-once', '--load-extension', 'stalwartorchestrator',
            '--status-file', work / 'status', '--stalwart-prepare', 'first', cwd=package, env=env)
    portal = keyforge('internal', 'mlsrv1.epicnova.net')['id']
    shutil.copy(pki / portal / 'fullchain.pem', data / 'portal.pem')
    shutil.copy(pki / portal / 'privkey.pem', data / 'portal.key')
    shutil.copy(runtime / 'wireguard/mail-first/wg0.conf', data / 'wg0.conf')
    for asset in ('nginx.conf', 'tunnel'):
        shutil.copy(runtime / 'stalwart/first' / asset, data)
    mail = seed('mail', host=name, redisHost='redis.example.test')
    dns = seed('dnsdb')
    vpn = seed('dbvpn', mail=['mlsrv1', 'mlsrv2'], dns=['mirai', 'east'], endpoint='192.0.2.1')
    for f in [*vpn.glob('*.conf'), vpn / 'database.nft', FIREWALL]:
        shutil.copy(f, data / f.name)
    for label, src in [('mail', mail), ('dns', dns)]:
        shutil.copy(src / 'postgresql.sql', data / (label + '.sql'))
    for access in ('reader', 'writer'):
        shutil.copy(dns / ('keyforge_postgresql-dns-staging-' + access), data / access)
    shutil.copy(mail / 'keyforge_postgresql-mail-staging-application', data / 'mail')
    password = secrets.token_hex(32)
    (data / 'redis-password').write_text(password)
    (data / 'redis.conf').write_text('bind 127.0.0.1\nsave ""\nrequirepass ' + password + '\n')
    (data / 'postgres.json').write_text(json.dumps(dict(namespace='staging', host=name,
                                                         address='10.76.20.1', port=5432)))
    header = (DNS / 'Source/DnsSync.h').read_text()
    image = re.search(r'PluginImage = "([^"]+)"', header).group(1)
    container = checked('docker', 'create', '--network=none', '--pull=never', image).strip()
    try:
        checked('docker', 'cp', container + ':/coredns', data / 'bin/coredns')
    finally:
        checked('docker', 'rm', container)
    for exe in ('postgres', 'psql', 'pg_ctl', 'redis-server'):
        binary(exe, data)
    shutil.copy('/usr/share/zoneinfo/Etc/UTC', data / 'UTC')
    share = Path(shutil.which('postgres')).resolve().parents[4] / 'share/postgresql/15'
    if not (share / 'timezonesets').is_dir():
        raise RuntimeError('This lab requires the Debian PostgreSQL 15 installation layout')
    shutil.copytree(share / 'timezonesets', data / 'timezonesets')
    env['TZ'] = 'UTC'
    checked('initdb', '-U', 'postgres', '--no-locale', '--encoding=UTF8', '--no-sync',
            '--auth-local=trust', '--auth-host=reject', '-D', data / 'data', env=env)
    (data / 'data/pg_hba.conf').write_text('local all postgres trust\n' + (vpn / 'pg_hba.conf').read_text())
    with (data / 'data/postgresql.conf').open('a') as f:
        f.write((vpn / 'postgresql.conf').read_text())
        f.write("ssl_cert_file = '/nova/server.pem'\nssl_key_file = '/nova/server.key'\n"
                "timezone = 'UTC'\nlog_timezone = 'UTC'\n"
                "unix_socket_directories = '/tmp'\njit = off\nshared_buffers = '16MB'\n"
                "log_min_error_statement = panic\nmax_connections = 30\n")
    for rev in (1, 2):
        zone = (f'example.test. 300 IN SOA ns.example.test. hostmaster.example.test. {rev} 3600 900 604800 60\n'
                'example.test. 300 IN NS ns.example.test.\nns.example.test. 300 IN A 192.0.2.53\n'
                f'mail.example.test. 120 IN A 192.0.2.{rev}\n'
                f'fresh.example.test. 120 IN A 192.0.2.{rev}\n')
        rows = [dict(name='example.test', records=[dict(name=host, type='A', value=ip) for host, ip in
                [('ns', '192.0.2.53'), ('mail', f'192.0.2.{rev}'), ('fresh', f'192.0.2.{rev}')]])]
        (data / f'zone{rev}.json').write_text(json.dumps(dict(revision=rev, zones=rows,
                                                             rendered={'example.test': zone})))
    return data


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('package', type=Path)
    parser.add_argument('--image', default='celestia-netlab:test')
    args = parser.parse_args()
    os.umask(0o077)
    with tempfile.TemporaryDirectory(prefix='nova-vpn-') as tmp:
        data = prepare(Path(tmp), args.package.resolve())
        result = subprocess.run(['docker', 'run', '--rm', '--pull=never', '--network=none',
                                 '--tmpfs', '/lab:exec,size=600m', '--tmpfs', '/ram:size=600m',
                                 '-v', f'{HERE}:/test:ro', '-v', f'{data}:/data:ro',
                                 args.image, 'bash', '/test/boot.sh'], timeout=400,
                                stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        print(result.stdout, end='')
        if result.returncode or 'LAB PASSED' not in result.stdout.splitlines():
            raise SystemExit('Network lab failed or incomplete')


if __name__ == '__main__':
    main()
