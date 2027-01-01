#!/usr/bin/env python3
"""Install one reviewed owner bundle from the native Plan window."""
import argparse
import contextlib
import fcntl
import json
import os
from pathlib import Path
import re
import shlex
import socket
import stat
import subprocess
import sys
import tempfile
import threading
import time

import enable_team_vpn
import enable_vpn
import owner
import owner_canvas
import owner_receiver
from owner_language import tr
import owner_release as release
import upgrade_auth
import upgrade_controls
import upgrade_novaverse
import upgrade_portal


class Cancelled(Exception):
    pass


class Stopped(Exception):
    """Only explicitly safe, local text is passed to the UI."""


# Legacy 2.0.2 helpers send these fixed checks separately from NOVA_FAIL. Never
# copy arbitrary remote text, exception arguments or command output to the Mac.
WEBSITE_CHECKS = {
    b'Unexpected website image user.': 'image-user',
    b'Installation changed during the build.': 'installation-changed',
    b'Auth API rejected the website registration. Check for an existing client or grant.': 'oauth-registration',
    b'NovaVerse OAuth registration unavailable. Review the Auth allowlist and client.': 'oauth-registration',
    b'Unexpected NovaVerse secret directory.': 'secret-directory',
    b'Restore the original NovaVerse secret.': 'website-credential',
    b'Expected intact private owner files.': 'private-file',
    b'Review status credential directory.': 'reporter-directory',
    b'Restore the original status credential.': 'reporter-credential',
    b'Invalid owner status credentials.': 'reporter-credential',
    b'Restore the original status client. Credentials will not be rotated.': 'reporter-credential',
    b'Unrecognized server enrollment helper. No firewall changes.': 'enrollment-helper',
    b'Finish owner enrollment first.': 'enrollment',
    b'NovaVerse check stopped (Refused)': 'control-plane',
    b'NovaVerse check stopped (BlockingIOError)': 'lock-busy',
    b'NovaVerse check stopped (FileNotFoundError)': 'missing-file',
    b'NovaVerse check stopped (PermissionError)': 'permission',
    b'Private Auth TLS or source restriction failed.': 'private-auth-acl',
    b'Could not verify the NovaVerse maintenance window.': 'maintenance',
    b'Unexpected change to the website maintenance route.': 'maintenance-drift',
    b'Proxy changed during rollback. Inspect nginx.': 'proxy-drift',
    b'The website changed during the upgrade.': 'website-drift',
    b'Inspect the existing NovaVerse migration container.': 'migration-container',
    b'Service failed: novaverse': 'startup',
    b'Timed out waiting for novaverse': 'readiness-timeout',
    b'Unexpected replacement settings.': 'replacement-settings',
    b'Review the installed NovaVerse CPU shares.': 'cpu-configuration',
    b'Unexpected replacement CPU shares.': 'cpu-mismatch',
    b'Check Laravel startup in the website container.': 'laravel',
    b'The website is missing the private Auth hostname mapping.': 'auth-mapping',
    b'Check website settings, verified account provisioning and secure database sessions.': 'login-settings',
    b'Check the private Auth listener, bridge firewall and certificate trust.': 'auth-transport',
    b'Check Auth sign-in policy and the password provider contract.': 'auth-contracts',
    b'The confidential Nova ID client failed the authorization code exchange probe.': 'auth-exchange',
    b'The inbox read probe failed. Check migrations and the dedicated Auth allowlist.': 'inbox',
    b'Website Nova ID configuration probe failed.': 'login-probe',
    b'Unexpected website diagnostic result.': 'probe-response',
    b'Run the reviewed NovaVerse upgrade.': 'website-outdated',
}

WEBSITE_STEPS = {
    'registration': ('Checking NovaVerse credentials', 'NovaVerse-Zugang wird geprüft'),
    'private-routes': ('Checking private Auth routes', 'Private Auth-Routen werden geprüft'),
    'migration': ('Running database migrations', 'Datenbankmigrationen laufen'),
    'activation': ('Checking the replacement container', 'Neuer Container wird geprüft'),
    'login-probes': ('Testing Nova ID and inbox access', 'Nova ID und Inbox-Zugriff werden getestet'),
}


def failure_code(exc):
    if isinstance(exc, (TimeoutError, subprocess.TimeoutExpired)):
        return 'timeout'
    if isinstance(exc, (BrokenPipeError, ConnectionError)) or (
            isinstance(exc, subprocess.CalledProcessError) and exc.returncode == 255):
        return 'connection-lost'
    if isinstance(exc, Stopped):
        return 'verification-stopped'
    if isinstance(exc, OSError):
        return 'client-io'
    return 'step-incomplete'


def build_hint(reason):
    match = re.fullmatch(r'NOVA_FAIL docker-build -?\d{1,3} ([a-z0-9-]+)', reason)
    if not match:
        return ''
    hints = {
        'portal-schema': ('A portal menu schema is missing. Use a corrected update package.',
                          'Ein Menüschema des Portals fehlt. Verwende ein korrigiertes Update-Paket.'),
        'asset-import': ('The build cannot resolve a source import. Check the packaged files.',
                         'Ein Quellimport fehlt. Prüfe den Inhalt des Pakets.'),
        'npm-lock': ('The package manifest and npm lockfile disagree. Check the release.',
                     'Paketbeschreibung und npm-Lockdatei weichen ab. Prüfe das Release.'),
        'npm-integrity': ('npm rejected a dependency checksum. Check the package registry and release.',
                          'npm hat eine Prüfsumme abgelehnt. Prüfe die Paketquelle und das Release.'),
        'npm-fetch': ('npm could not fetch dependencies. Check DNS and HTTPS from the build network.',
                      'npm konnte Abhängigkeiten nicht laden. Prüfe DNS und HTTPS im Build-Netz.'),
        'command': ('Check the first error in the host’s Docker Buildx history.',
                    'Prüfe den ersten Fehler im Buildx-Verlauf auf dem Server.'),
    }
    hint = hints.get(match[1])
    return tr(*hint) if hint else ''


def select_package(ui):
    if sys.platform == 'darwin':
        # The path is returned as data, never interpolated into a shell or AppleScript.
        script = '''try
        return POSIX path of (choose file with prompt "Celestia Nova  ·  Select .cnupdate")
        on error number -128
        return ""
        end try'''
        value = subprocess.check_output(['/usr/bin/osascript', '-e', script], text=True).rstrip('\n')
    else:
        value = ui.field('Package · .cnupdate')
    if not value:
        raise Cancelled
    return Path(value).expanduser()


def prompt_network(ui):
    while True:
        options = [('connect', tr('Connect to owner network', 'Mit Owner-Netz verbinden'))]
        if sys.platform == 'darwin':
            options.append(('open', tr('Open WireGuard', 'WireGuard öffnen')))
        choice = ui.choose(tr('Activate the owner tunnel on this Mac. Connect with your registered security key.',
                              'Aktiviere auf diesem Mac den Owner-Tunnel. Verbinde dich mit deinem registrierten Sicherheitsschlüssel.')
                           + '\n\nWireGuard   ·   10.77.240.2 → 10.77.240.1\nSSH   ·   celestia-admin', options)
        if choice == 'open':
            subprocess.run(['/usr/bin/open', '-a', 'WireGuard'], check=False)
            continue
        try:
            with socket.create_connection((owner.bootstrap.TUNNEL, 22), timeout=5,
                                          source_address=(owner.bootstrap.SOURCE, 0)):
                return
        except OSError:
            ui.choose(tr('Owner VPN is unreachable. Enable the tunnel and check the route to 10.77.240.1.',
                         'Das Owner-VPN ist nicht erreichbar. Aktiviere den Tunnel und prüfe die Route zu 10.77.240.1.'),
                      [('retry', tr('Try again', 'Erneut versuchen'))])


@contextlib.contextmanager
def installation_lock(workspace):
    info = workspace.stat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise Stopped(tr('Check the workspace owner and set directory permissions to 0700.',
                         'Prüfe den Eigentümer des Arbeitsordners und die Ordnerrechte 0700.'))
    with os.fdopen(os.open(workspace/'.owner-update.lock', os.O_WRONLY | os.O_CREAT |
                           os.O_NOFOLLOW | os.O_NONBLOCK, 0o600), 'wb') as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise Stopped(tr('An owner update is already running.', 'Ein Owner-Update läuft bereits.')) from None
        yield


class Update:
    def __init__(self, workspace, digest, entries):
        self.workspace = workspace
        self.digest = digest
        self.entries = entries
        self.sources = release.sources()
        self.ssh = None
        self.output = {}
        self.stage = 'owner'
        self.reason = ''
        self.activity = None
        self.phase = 'preflight'
        self.migration = None
        self.rollback = None
        self.admin = False
        self.verified = False
        cfg = json.loads(owner.private(workspace, 'owner.json'))
        self.pin = workspace/Path(cfg.get('host_key') or 'host.pub').expanduser()
        self.identity = Path(cfg['identity']).expanduser()
        if not self.identity.is_absolute():
            raise Stopped(tr('Check your owner identity path.', 'Prüfe den Pfad zur Owner-Identität.'))
        self.host = owner.bootstrap.pin(self.pin)
        self.receipt = workspace/('update-' + digest[:16] + '.json')
        self.completed = {}
        # These releases have byte-identical Portal and Auth archives.
        # observed() still requires the live source revision and image ID.
        if os.path.lexists(self.receipt):
            self.completed = self.receipt_images(self.receipt, digest)
        else:
            predecessors = {
                release.REPAIR_203: (release.PREVIOUS_202,),
                release.GATEWAY_204: (release.REPAIR_203, release.PREVIOUS_202),
            }
            for package in predecessors.get(digest, ()):
                prior = workspace/('update-' + package[:16] + '.json')
                if os.path.lexists(prior):
                    self.completed = self.receipt_images(prior, package, previous=True)
                    break

    def receipt_images(self, path, digest, *, previous=False):
        receipt = json.loads(owner.private(self.workspace, path.name))
        if receipt['package'] != digest or receipt['host'] != release.sha(self.host.encode()):
            return {}
        if previous and (receipt.get('stage'), receipt.get('result')) not in {
            ('novaverse', 'failed'), ('health', 'complete'),
        }:
            return {}
        roles = ('network-portal','auth-api') if previous else release.ROLES
        images = receipt['images']
        return {k: v for k, v in images.items() if k in roles and isinstance(v, str)
                and re.fullmatch('sha256:[a-f0-9]{64}', v)}

    def record(self, status):
        # No identity, server output, secrets or raw exception messages in the local journal.
        data = dict(package=self.digest, host=release.sha(self.host.encode()), images=self.completed,
                    stage=self.stage, result=status, reason=self.reason, time=int(time.time()))
        if status == 'failed':
            data.update(phase=self.phase, reason=self.reason or 'step-incomplete')
            if self.activity:
                data['build'] = self.activity
            if self.migration:
                data['migration'] = self.migration
            if self.rollback:
                data['rollback'] = self.rollback
        with tempfile.NamedTemporaryFile(dir=self.workspace, delete=False) as fresh:
            fresh.write(json.dumps(data, sort_keys=True).encode()+b'\n')
            fresh.flush()
            os.fsync(fresh.fileno())
        os.replace(fresh.name, self.receipt)

    @contextlib.contextmanager
    def connect(self):
        if owner.bootstrap.pin(self.pin) != self.host:
            raise Stopped(tr('Host identity changed.', 'Host-Identität hat sich geändert.'))
        with owner.bootstrap.owner_connection(self.identity, self.pin) as ssh:
            self.ssh = tuple(ssh)
            try:
                yield
            finally:
                self.ssh = None

    def connection(self, workspace):
        if not self.ssh or self.workspace != workspace or owner.bootstrap.pin(self.pin) != self.host:
            raise Stopped(tr('Reconnect to the verified owner.', 'Verbinde dich erneut mit dem geprüften Owner.'))
        return contextlib.nullcontext(self.ssh)

    def archive(self, role, source, dest):
        release.require(role in release.ROLES and source == self.sources[role])
        with dest.open('xb') as archive:
            archive.write(self.entries['images/'+role+'.tar.gz'])
        return release.RECIPE

    def module(self, path):
        return self.entries[path.relative_to(release.BASE).as_posix()]

    def read_target(self):
        with self.connection(self.workspace) as ssh:
            raw = subprocess.check_output([*ssh, 'sudo -n /usr/bin/python3 -IB -'],
                input=self.entries['scripts/owner_update_remote.py'], env=owner.bootstrap.fido_env(),
                stderr=subprocess.DEVNULL, timeout=210)
        target = json.loads(raw)
        versions = target['versions']
        if (not all(re.fullmatch('[a-z0-9][a-z0-9.-]{0,62}', target[k]) for k in ('environment','deployment'))
                or set(versions) != set(release.ROLES)
                or not upgrade_portal.stock(versions['network-portal'])
                or versions['network-portal']['domain'] != self.sources['network-portal']['domain']
                or not all(upgrade_novaverse.site.stock(k, versions[k]) for k in ('auth-api', 'novaverse'))
                or not all(re.fullmatch('sha256:[a-f0-9]{64}', v['image']) for v in versions.values())
                or any(type(target[k]) is not bool for k in ('dns','vpn'))):
            raise Stopped(tr('Unexpected application or domain. Check the installed owner plan.',
                             'Unerwartete Anwendung oder Domain. Prüfe den installierten Owner-Plan.'))
        return target

    def observed(self, role, target):
        version = target['versions'][role]
        return version['ref'] == self.sources[role]['ref'] and self.completed.get(role) == version['image']

    def check_version(self, role, target):
        version = target['versions'][role]
        if version['ref'] != self.sources[role]['ref']:
            raise Stopped(tr('The installed revision does not match the update.',
                             'Der installierte Stand weicht vom Paket ab.'))
        return version['image']

    @contextlib.contextmanager
    def messages(self, emit):
        # Drain SSH continuously. Only allowlisted signals may reach the renderer.
        read, write = os.pipe()
        def listen():
            with os.fdopen(read, 'rb') as lines:
                for raw in iter(lambda: lines.readline(8192), b''):
                    line = raw.strip()
                    label = owner_canvas.image_status(line, self.stage, None)
                    if label:
                        # The renderer has validated the category and bounded the counters.
                        _, kind, vertex, _, _, elapsed, _ = line.split()
                        self.phase = 'build'
                        if kind == b'complete':
                            self.activity = None
                            self.phase = 'after-build'
                        elif kind not in (b'done', b'error', b'cached'):
                            self.activity = dict(activity=kind.decode('ascii'), vertex=int(vertex), seconds=int(elapsed))
                        emit(label)
                    elif line == b'Reusing ' + self.stage.encode('ascii') and self.stage in release.ROLES:
                        self.phase = 'after-build'
                        emit(tr('Reusing the verified local image', 'Geprüftes lokales Image wird übernommen'))
                    elif line.startswith(b'NOVA_MIGRATION '):
                        if info := owner_canvas.migration_status(line.decode('ascii', 'replace').split(), owner_receiver):
                            self.migration = info
                            self.phase = 'migration'
                    elif self.stage in ('novaverse', 'novaverse-check') and line in WEBSITE_CHECKS:
                        self.reason = 'novaverse-' + WEBSITE_CHECKS[line]
                    elif self.stage == 'novaverse' and line.startswith(b'NOVA_STEP '):
                        phase = line[10:].decode('ascii', 'replace')
                        if phase in WEBSITE_STEPS:
                            self.phase = phase
                            emit(tr(*WEBSITE_STEPS[phase]))
                        elif phase == 'container-restored' and self.rollback:
                            self.rollback = 'container-restored'
                    elif self.stage == 'novaverse' and line == b'Restoring previous NovaVerse settings and container.':
                        self.rollback = 'started'
                        emit(tr('Restoring previous NovaVerse container', 'Vorheriger NovaVerse-Container wird wiederhergestellt'))
                    elif line == b'NovaVerse login checks passed.':
                        self.phase = 'login-verified'
                        emit(tr('NovaVerse login checks passed', 'NovaVerse-Anmeldung geprüft'))
                    elif line.startswith(b'Initial owner has '):
                        self.admin = b'platform' in line.lower()
                    elif line == b'Network administration only.':
                        self.admin = False
                    elif re.fullmatch(rb'NOVA_FAIL [a-z0-9-]{1,48} -?\d{1,3} [a-z0-9-]{1,48}',line):
                        _, operation, _, category = line.decode('ascii').split()
                        if operation in owner_receiver.OPS | {'other'} and category in owner_receiver.REASONS:
                            self.reason = line.decode('ascii')
                    elif b'Unrecognized installed module' in line or b'Existing backup' in line:
                        self.reason = 'review-installed-module'
                    elif line.startswith(b'Stopping Auth for pending') or line.startswith(b'Stopping only NovaVerse'):
                        self.phase = 'activation'
                        emit(tr('Preparing migrations and activation', 'Migrationen und Aktivierung werden vorbereitet'))
        reader = threading.Thread(target=listen, daemon=True)
        reader.start()
        self.output = dict(stdout=write, stderr=subprocess.STDOUT)
        try:
            yield
        finally:
            self.output = {}
            os.close(write)
            reader.join()

    def upgrade_role(self, role):
        if role == 'network-portal':
            upgrade_portal.send(self.workspace, package=self)
        elif role == 'auth-api':
            upgrade_auth.send(self.workspace, apply=True, package=self)
        elif role == 'novaverse':
            upgrade_novaverse.send(self.workspace, apply=True, package=self)
        else:
            raise ValueError('Unknown component')
        self.completed[role] = self.check_version(role, self.read_target())

    def worker(self, command, payload):
        with self.connection(self.workspace) as ssh:
            subprocess.run([*ssh, 'sudo -n ' + command], input=payload, check=True,
                           env=owner.bootstrap.fido_env(), **self.output)

    def vpn(self):
        for check in (False, True):
            self.worker('/usr/bin/python3 -IB -', enable_vpn.payload(check))

    def dns(self):
        packet = dict(upgrade=True, zones=None, read_only=False, replace=False, token='',
                      program=self.entries['scripts/enable_dns.py'].decode().split('\ndef main(')[0],
                      worker=self.entries['scripts/owner_dns_broker.py'].decode(),
                      schema=self.entries['scripts/owner_dns_records.json'].decode())
        loader = 'import sys,json; packet=json.load(sys.stdin); exec(packet.pop("program")); remote(packet)'
        self.worker('/usr/bin/python3 -IBc ' + shlex.quote(loader), json.dumps(packet).encode())

    def verify(self):
        target = self.read_target()
        if not all(self.observed(k, target) for k in release.ROLES):
            raise Stopped(tr('An installed image changed. Check the owner before continuing.',
                             'Ein installiertes Image wurde geändert. Prüfe den Owner vor dem Fortsetzen.'))
        # check_services.sh is a diagnostic script. Explicitly require the gateway and discovery checks.
        code = b'set -euo pipefail\nreport=$(\n' + self.entries['scripts/check_services.sh'] + b'''
)
grep -q '^/gateway/v1/status HTTP 200 JSON' <<<"$report"
grep -q '^/api/v1/discovery/endpoints?page=1&per_page=10 HTTP 200 JSON' <<<"$report"
'''
        self.worker('/bin/bash -s',code)
        self.verified = True

    def plan(self, target, vpn):
        jobs = []
        for role in release.ROLES:
            if not self.observed(role, target):
                jobs.append((role, lambda role=role: self.upgrade_role(role)))
            if role == 'auth-api':
                jobs.append(('auth-menus', lambda: upgrade_auth.send(self.workspace, menus=True, package=self)))
        jobs.extend([('novaverse-check', lambda: upgrade_novaverse.send(self.workspace, package=self)),
                     ('primary', lambda: upgrade_controls.send(self.workspace, management=True, package=self))])
        if target['vpn'] or vpn:
            jobs.append(('wireguard', self.vpn))
        jobs.append(('team-vpn', lambda: self.worker('/usr/bin/python3 -IB -', enable_team_vpn.payload(self.entries))))
        if target['dns']:
            jobs.append(('dns', self.dns))
        jobs.append(('health', self.verify))
        return jobs

    def install(self, jobs, progress):
        for index, (label, action) in enumerate(jobs):
            self.stage, self.reason, self.activity = label, '', None
            self.phase, self.migration, self.rollback = 'start', None, None
            self.record('running')
            def emit(line):
                progress(line, f'{release.RELEASE}   /   {index+1} · {len(jobs)}', 100 * index // len(jobs))
            emit('◆  ' + label)
            with self.messages(emit):
                action()
            self.record('verified')
        self.record('complete')


def wizard(ui, path, workspace):
    update = None
    ui.step(1, tr('Update · Review package', 'Update · Paket prüfen'), 5)
    try:
        if path is None:
            path = select_package(ui)
        with ui.busy(tr('Verifying the complete package and client revision …',
                        'Prüfe Paket und Client-Version …')):
            digest, entries = release.read(path, resume=True)
        ui.step(2, tr('Update · Owner network', 'Update · Owner-Netz'), 5)
        with installation_lock(workspace):
            update = Update(workspace, digest, entries)
            prompt_network(ui)
            ui.step(3, tr('Update · Verify server', 'Update · Server prüfen'), 5)
            with update.connect():
                with ui.busy(tr('Checking the installed services and owner access …',
                                'Prüfe installierte Dienste und Owner-Zugang …')):
                    target = update.read_target()
                    with update.messages(lambda _: None):
                        upgrade_auth.send(workspace, package=update)
                ui.step(4, tr('Update · Maintenance', 'Update · Wartung'), 5)
                vpn = target['vpn']
                if not vpn:
                    vpn = ui.choose(tr(
                        'The personal VPN worker is absent. Enabling it changes the host firewall and opens WireGuard UDP 51821. The owner tunnel stays separate.',
                        'Der Worker für persönliche VPN-Profile fehlt. Die Aktivierung ändert die Firewall und öffnet WireGuard UDP 51821. Der Owner-Tunnel bleibt separat.'),
                        [('keep', tr('Keep current VPN settings','Bestehende VPN-Einstellungen behalten')),
                         ('enable', tr('Enable personal profiles','Persönliche Profile aktivieren'))]) == 'enable'
                jobs = update.plan(target, vpn)
                changes = [tr('Target', 'Ziel') + '   ·   ' + target['environment'].upper() + ' / ' +
                           target['deployment'].upper() + '   ·   ' + target['versions']['network-portal']['domain'],
                           release.RELEASE + '  ·  SHA-256 ' + digest[:16], '']
                for role, src in update.sources.items():
                    old = target['versions'][role]['ref'][:10]
                    new = src['ref'][:10]
                    changes.append(role + '   ' + old + ' → ' + new +
                                   (tr('   ✓ verified','   ✓ geprüft') if update.observed(role, target) else ''))
                changes.extend(['', '  ·  '.join(name for name, _ in jobs), '',
                    tr('NovaVerse reads assigned devices via a local socket. The protected CDN ZIP contains setup scripts only.',
                       'NovaVerse liest zugewiesene Geräte über einen lokalen Socket. Das geschützte CDN-ZIP enthält nur Installationsskripte.'), '',
                    tr('Pause writes and inbox jobs. Confirm a tested backup of MariaDB, owner files and keys. '
                       'The server builds the images, applies migrations and updates Primary controls. '
                       'Brief downtime is expected. A container rollback cannot undo database changes.',
                       'Pausiere Schreibzugriffe und Inbox-Jobs. Bestätige eine geprüfte Sicherung von MariaDB, Owner-Dateien und Schlüsseln. '
                       'Der Server baut Images, führt Migrationen aus und aktualisiert die Primary. '
                       'Es kann kurze Ausfälle geben. Ein Container-Rollback macht Datenbankänderungen nicht rückgängig.')])
                changes.extend(['', tr('Continue only after confirming the backup and downtime.',
                                       'Fahre erst fort, wenn Sicherung und Wartungsfenster bestätigt sind.')])
                ui.confirm('\n'.join(changes))
                ui.step(5, tr('Update · Install and verify', 'Update · Installieren und prüfen'), 5)
                with ui.busy(tr('Installing on the verified owner …','Installation auf dem geprüften Owner …'),
                             terminal=True, percent=0, subtitle=release.RELEASE) as emit:
                    if update.read_target() != target:
                        raise Stopped(tr('Server state changed since review. Open the package again.',
                                         'Der Serverstand hat sich geändert. Öffne das Paket erneut.'))
                    update.install(jobs, emit)
        summary = tr('Update verified. Resume jobs, then sign out and back in.',
                     'Update geprüft. Starte die Jobs wieder und melde dich erneut an.')
        if not update.admin:
            summary += '\n' + tr('Platform permissions are separate. See OWNER-CONTROLS-UPDATE.md.',
                                 'Plattformrechte separat prüfen. Siehe OWNER-CONTROLS-UPDATE.md.')
        ui.finish(summary + '\n\nhttps://dashboard.network.epicnova.net/network/')
        return 0
    except Cancelled:
        return 2
    except Exception as exc:
        if isinstance(exc, Stopped):
            message = str(exc)
        elif isinstance(exc, release.owner_sources.BuildInputError):
            message = str(exc)
        elif ui.stage == 1 or isinstance(exc, release.Invalid):
            message = tr('Package mismatch. Check the download and update Celestia Nova from the same release.',
                         'Paketprüfung fehlgeschlagen. Prüfe den Download und aktualisiere Celestia Nova auf denselben Stand.')
        elif ui.stage <= 3:
            message = tr('Check the private workspace, owner VPN, security key and the installed stock services.',
                         'Prüfe den privaten Arbeitsordner, das Owner-VPN, den Sicherheitsschlüssel und die installierten Standarddienste.')
        else:
            message = tr('Check server state and the backup before reopening this file. Verified images are reused.',
                         'Prüfe den Server und die Sicherung vor dem erneuten Öffnen. Geprüfte Images werden übernommen.')
        if update and ui.stage == 5:
            update.reason = update.reason or failure_code(exc)
            with contextlib.suppress(OSError):
                update.record('failed')
            message += '\n' + update.stage + '  ·  ' + update.phase + '  ·  ' + update.reason
            if update.activity:
                message += '  ·  ' + tr(*owner_canvas.BUILD_LABELS[update.activity['activity']])
            if update.migration:
                message += '\n' + '  ·  '.join(update.migration.values())
            if update.rollback == 'container-restored':
                message += '\n' + tr('Previous container restarted. Check database migrations before retrying.',
                                     'Vorheriger Container neu gestartet. Prüfe den Migrationsstand vor einem neuen Versuch.')
            elif update.rollback:
                message += '\n' + tr('Container recovery started. Check the site and migration state before retrying.',
                                     'Container-Wiederherstellung gestartet. Prüfe Website und Migrationsstand vor einem neuen Versuch.')
            if hint := build_hint(update.reason):
                message += '\n' + hint
            message += '\n' + str(update.receipt)
        ui.finish(message, error=True)
        return 1


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument('--package', type=Path)
    parser.add_argument('--workspace', type=Path, default=Path(os.environ.get(
        'INFRA_CELESTIA_WORKSPACE') or Path.home()/'.celestia-owner'))
    parser.add_argument('--canvas', action='store_true', required=True)
    parser.add_argument('--language', choices=('de','en'), default='en')
    args = parser.parse_args()
    os.umask(0o077)
    os.environ.update(CELESTIA_UI_LANGUAGE=args.language, CELESTIA_OWNER_CANVAS='1')
    ui = owner_canvas.Wizard(owner.bootstrap.canvas_tool(), Cancelled)
    return wizard(ui, args.package, args.workspace.expanduser().resolve())


if __name__ == '__main__':
    sys.exit(main())
