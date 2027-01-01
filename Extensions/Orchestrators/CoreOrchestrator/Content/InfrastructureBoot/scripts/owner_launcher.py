"""Interactive Terminal launcher for macOS. Password prompts belong to OpenSSH."""
import argparse
import ssl
import base64
import contextlib
import secrets
import owner_canvas
import owner_onboarding
import owner_images
from owner_diagnostics import Diagnostics, InstallDiagnostics, PIN_RESULT, classify
import hashlib
import json
import os
from owner_language import tr
from pathlib import Path
import re
import shlex
import stat
import subprocess
import sys
import tempfile

import owner

HERE=Path(__file__).resolve().parent
BOOT=HERE/'mac-bootstrap/bootstrap.py'


def run(script,*args):
    subprocess.run([sys.executable,'-B',script,*args],check=True)


def main(workspace):
    os.umask(0o077)
    owner.init(workspace)
    plan=workspace/'owner.infraboot'
    profile=workspace/'owner.conf'
    while True:
        print(f"""
  ✦  Celestia Nova    /    Ubuntu 22.04 LTS
  {workspace}

  1   Sites und Git bearbeiten       5   WireGuard einrichten
  2   Git-Abruf prüfen               6   SSH über VPN absichern
  3   Konfiguration prüfen           7   Server installieren
  4   YubiKey einlesen               8   SSH als Eigentümer
  0   Beenden
""")
        try:
            op=input("  Auswahl › ").strip()
            if op in ('0','q'):
                return
            if op=='1':
                run(HERE/'owner_menu.py',workspace,plan)
            elif op=='2':
                run(HERE/'owner.py','fetch',workspace)
            elif op=='3':
                run(HERE/'owner.py','check',workspace)
            elif op=='4':
                handles=workspace/'keys'
                if not handles.exists() and input('SSH-Identitäten vom YubiKey einlesen? [j/N] ').strip().lower()=='j':
                    run(BOOT,'identity','--directory',handles)
                if handles.is_dir():
                    print('Verfügbare Dateien:', *sorted(str(p) for p in handles.iterdir()
                                                        if p.name != '.DS_Store' and not p.name.endswith('.pub')),sep='\n')
                path=Path(input('Pfad zum gewählten FIDO-Schlüsselhandle › ').strip()).expanduser()
                owner.bootstrap.check_identity(path)
                save_identity(workspace,path.absolute())
            elif op in ('5','6','8'):
                config=json.loads(owner.private(workspace,'owner.json'))
                pin=Path(config['host_key']).expanduser()
                print('Öffentlicher Server-Schlüssel aus der Provider-Konsole:',workspace/pin)
                opts=['--identity',config['identity'],'--host-key',workspace/pin]
                if op=='5':
                    host=field('Öffentliche Server-IPv4')
                    user=input('Erster SSH-Benutzer [root] › ').strip() or 'root'
                    print('Nur auf einem frischen Host starten. Provider-Konsole offen halten.')
                    if input('Firewall und VPN vorbereiten? [j/N] ').lower()=='j':
                        run(BOOT,'prepare',*opts,'--host',host,'--bootstrap-user',user,'--output',profile)
                        print('In WireGuard importieren und Verbindung einschalten:',profile)
                elif op=='6':
                    print('WireGuard aktivieren, YubiKey bereithalten und Provider-Konsole offen halten.')
                    if input('Öffentliches SSH, Passwort und Root-Login nach VPN-Test deaktivieren? [j/N] ').lower()=='j':
                        run(BOOT,'commit',*opts)
                else:
                    run(BOOT,'ssh',*opts)
            elif op=='7':
                run(HERE/'owner.py','check',workspace)
                if field('Erstinstallation starten? Eingabe INSTALL')=='INSTALL':
                    subprocess.run(['node',HERE/'control.mjs',workspace,'apply',plan,'owner'],check=True)
        except (ValueError,OSError,KeyError,SetupError,owner.bootstrap.Invalid,subprocess.CalledProcessError):
            print('Schritt abgebrochen. Prüfe die letzte Meldung und MAC-SETUP.md.')
        except (KeyboardInterrupt,EOFError):
            break


# The native Plan view gives this process the terminal. Passwords and FIDO PINs
# are read directly from the controlling terminal by OpenSSH.
class Cancelled(Exception):
    pass


class SetupError(Exception):
    pass


def require(condition, message):
    if not condition:
        raise SetupError(message)


ui = None


def note(*parts):
    if ui:
        ui.notes.append(' '.join(map(str, parts)))
    else:
        print(*parts)


def field(label, default=''):
    if not ui:
        return input(label+' › ').strip() or default
    text = '\n'.join(ui.notes)
    ui.notes.clear()
    return ui.field(label, default, text)


def busy(label):
    return ui.busy(label) if ui else contextlib.nullcontext()


def confirm(question):
    if ui:
        return ui.confirm(question)
    if input(question + ' [j/N] ').strip().lower() not in ('j', 'ja', 'y', 'yes'):
        raise Cancelled


def save_identity(workspace, path, host_key=None, *, original=None):
    """Update only the accepted choices while retaining the operator's image pins."""
    previous = owner.private(workspace, 'owner.json')
    require(original is None or original == previous, tr('owner.json changed. Restart setup.', 'owner.json wurde geändert. Starte die Einrichtung erneut.'))
    config = json.loads(previous)
    config['identity'] = str(path)
    if host_key is not None:
        config['host_key'] = str(host_key)
    save_settings(workspace, config, previous)


def save_settings(workspace, config, previous):
    with tempfile.NamedTemporaryFile(mode='w', dir=workspace, delete=False) as out:
        try:
            os.fchmod(out.fileno(), 0o600)
            json.dump(config, out, indent=2)
            out.write('\n')
            out.flush()
            os.fsync(out.fileno())
            require(owner.private(workspace, 'owner.json') == previous, tr('owner.json changed.', 'owner.json wurde geändert.'))
            os.replace(out.name, workspace/'owner.json')
        finally:
            Path(out.name).unlink(missing_ok=True)


def read_plan(path):
    require(path.is_absolute() and path.suffix == '.infraboot' and str(path).isprintable(),
            tr('Select an absolute path to an .infraboot file.', 'Wähle eine .infraboot-Datei mit absolutem Pfad.'))
    try:
        return owner.bootstrap.read_file(path, limit=256*1024)
    except (OSError, owner.bootstrap.Invalid):
        raise SetupError(tr('Select a private regular plan file up to 256 KiB.', 'Plan nicht lesbar. Wähle eine reguläre, geschützte Datei bis 256 KiB.')) from None


def selected(workspace, path, *, draft=False):
    raw = read_plan(path)
    try:
        summary = owner.owner_sources.check_draft(workspace, path, summary=True)
    except owner.owner_sources.BuildInputError as exc:
        raise SetupError(str(exc)) from None
    require(raw == read_plan(path), tr('Plan changed during validation. Reopen the draft.', 'Plan während der Prüfung geändert. Öffne den Entwurf erneut.'))
    plan = json.loads(raw)
    for node in plan['nodes']:
        if node['id'] in summary['defaults']:
            node['source'].update(summary['defaults'][node['id']])
    missing = summary['pending']
    require(draft or not missing, tr('Complete the missing fields in Edit services or disable unused applications. Missing fields · ', 'Im Plan fehlen Angaben. Ergänze sie in „Edit services“ oder deaktiviere ungenutzte '
            'Anwendungen. Offene Felder · ') + ', '.join(missing))
    return raw, plan


def enabled(plan):
    return {node['id']: node['source'] for node in plan['nodes'] if node.get('source', {}).get('enabled')}


def choose_identity(workspace, settings):
    ui.step(2, tr('YubiKey · SSH access', 'YubiKey · SSH-Zugang'))
    diag = Diagnostics(workspace)
    folder = workspace/'keys'
    try:
        owner.bootstrap.secure_directory(folder)
    except (OSError, owner.bootstrap.Invalid) as exc:
        diag.record('key-directory-failed', errno=getattr(exc, 'errno', None))
        raise
    status = ''
    recent = None
    while True:
        candidates = []
        if settings.get('identity'):
            candidates.append(Path(settings['identity']).expanduser())
        for entry in sorted(folder.iterdir()):
            if entry.name.startswith('.') or entry.is_symlink():
                continue
            if entry.name.startswith('session-') and entry.is_dir():
                owner.bootstrap.secure_directory(entry)
                candidates.extend(sorted(entry.iterdir()))
            elif entry.is_file():
                candidates.append(entry)
        files = []
        for candidate in candidates:
            if candidate.suffix == '.pub' or not candidate.is_absolute() or candidate in files:
                continue
            try:
                files.append(owner.bootstrap.check_identity(candidate))
            except (OSError, owner.bootstrap.Invalid):
                continue
        if recent:
            files.sort(key=lambda f: f.parent != recent)
        choices = [(str(i), 'SSH · ' + str(file.relative_to(folder) if file.is_relative_to(folder) else file))
                   for i, file in enumerate(files, 1)]
        session = owner.bootstrap.active_session(folder)
        if session:
            choices.insert(0, ('resume9a', tr('Reuse authorized YubiKey · PIV 9a', 'Freigegebenen YubiKey verwenden · PIV 9a')))
            choices.append(('lock9a', tr('Lock PIV session now', 'PIV-Sitzung jetzt sperren')))
        else:
            choices.append(('save9a', tr('Remember PIV 9a for 10 minutes', 'PIV 9a für 10 Minuten merken')))
        choices.append(('piv9a', tr('Use existing PIV 9a certificate', 'PIV-Zertifikat aus 9a verwenden')))
        choices.extend([('read',tr('Import resident SSH keys', 'Residenten Schlüssel einlesen')), ('path',tr('Choose a local handle', 'Handle auf dem Mac wählen')),
                        ('new',tr('Create a new SSH key', 'Neuen SSH-Schlüssel anlegen')), ('refresh',tr('Refresh USB status', 'USB erneut prüfen'))])
        with busy(tr('Checking USB devices …', 'USB-Geräte prüfen …')) if sys.platform == 'darwin' else contextlib.nullcontext():
            device = owner_canvas.device_status()
        usb = ('connected' if device.startswith('YubiKey ') else 'multiple' if device[:1].isdigit()
               else 'absent' if device.startswith(('No USB', 'Kein YubiKey')) else 'unavailable')
        diag.record('selection', usb=usb, local_handles=len(files))
        hint = (tr('Log in workspace · yubikey.log', 'Log im Arbeitsordner · yubikey.log') if diag.available
                else tr('Cannot write private yubikey.log', 'Privates yubikey.log nicht beschreibbar'))
        key = ui.choose(device + '\n' + hint + '\n\n' + (status or tr('Connect one key. For slot 9a use the PIV smart card PIN. Resident SSH keys use the separate FIDO2 PIN.', 'Nur einen Key anschließen. Für 9a die PIV-Smartcard-PIN verwenden. '
            'Residente SSH-Schlüssel verwenden die separate FIDO2-PIN.')), choices)
        os.environ.pop(owner.bootstrap.SESSION_ENV, None)
        if key == 'lock9a':
            owner.bootstrap.lock_session(session)
            status = tr('PIV session locked.', 'PIV-Sitzung gesperrt.')
            continue
        if key in ('piv9a', 'resume9a', 'save9a'):
            def trace(stage):
                nonlocal step
                step = stage
                diag.record('piv9a-step', step=stage)

            trace('read')
            try:
                with busy(tr('Reading PIV slot 9a …', 'PIV-Slot 9a lesen …')):
                    slot = owner.bootstrap.read_slot_9a()
                trace('preview')
                fingerprint = slot[1]
                if key == 'resume9a':
                    pub, _, _ = owner.bootstrap.piv_certificate(slot, trace=trace)
                    selected = owner.bootstrap.check_identity(owner.bootstrap.piv_path(folder, pub))
                    os.environ[owner.bootstrap.SESSION_ENV] = session.name
                    with owner.bootstrap.piv_agent(selected, test=True, approved=fingerprint, trace=trace):
                        pass
                    diag.record('piv9a-signature-verified')
                    return selected
                rows = '\n'.join(fingerprint[i:i+23] for i in range(0, 96, 24))
                ui.confirm('PIV 9a · SHA-256\n' + rows + '\n\n' +
                           tr('Compare with your certificate. Continue to check SSH compatibility without a PIN.',
                              'Mit deinem Zertifikat vergleichen. Weiter zur SSH-Prüfung ohne PIN.'))
                pub, _, expiry = owner.bootstrap.piv_certificate(slot, trace=trace)
                trace('provider')
                owner.bootstrap.piv_provider()
                trace('consent')
                ui.confirm(tr('Use this PIV 9a key for SSH?', 'Diesen PIV-9a-Schlüssel für SSH verwenden?') +
                           f'\n{pub.split()[0]}  ·  UTC {expiry}\n\n' +
                           tr('Next: PIV smart card PIN. Touch if requested. Only the public key is saved. The card controls PIN and touch. SSH does not check certificate expiry.',
                              'Weiter zur PIV-Smartcard-PIN. Bei Bedarf berühren. Nur der öffentliche Schlüssel wird gespeichert. Die Karte regelt PIN und Berührung. SSH prüft keinen Zertifikatsablauf.'))
                if key == 'save9a':
                    ui.confirm(tr('Keep a private SSH agent unlocked for 10 minutes, including after closing setup? '
                                  'Processes under your Mac account may request card signatures during this time. '
                                  'Your PIN is never saved. Lock early from the YubiKey menu.',
                                  'Privaten SSH-Agent für 10 Minuten freigeben, auch nach dem Schließen des Setups? '
                                  'Programme deines Mac-Kontos können in dieser Zeit Signaturen anfordern. '
                                  'Die PIN wird nie gespeichert. Vorzeitig im YubiKey-Menü sperren.'))
                trace('save-public')
                selected = owner.bootstrap.remember_piv(folder, pub)
                with owner.bootstrap.piv_agent(selected, test=True, approved=fingerprint, trace=trace,
                                               remember=key=='save9a'):
                    pass
                diag.record('piv9a-signature-verified')
                return selected
            except Cancelled:
                diag.record('piv9a-cancelled', step=step)
                continue
            except (owner.bootstrap.Invalid, ValueError, OSError, subprocess.SubprocessError) as exc:
                fields = dict(step=step, error=type(exc).__name__, errno=getattr(exc, 'errno', None))
                if isinstance(exc, owner.bootstrap.PivReadError):
                    fields.update(reason=exc.reason, exit=exc.exit_code)
                diag.record('piv9a-failed', **fields)
                message = str(exc) if isinstance(exc, owner.bootstrap.Invalid) else tr(
                    'Check the card and Homebrew tools. See yubikey.log.',
                    'Karte und Homebrew-Tools prüfen. Details in yubikey.log.')
                status = f'PIV 9a · {step}\n{message}'
                ui.show(status, [dict(id='back', label=tr('Back to YubiKey', 'Zurück zum YubiKey'))],
                        severity=3, title=f'PIV 9a · {step}')
            continue
        if key == 'refresh':
            status = ''
            continue
        if key == 'path':
            try:
                path = Path(ui.field(tr('Absolute path', 'Absoluter Pfad'), '', tr('Choose a local OpenSSH handle (0600). Do not select a .pub file.', 'Lokale OpenSSH-Handle-Datei (0600), keine .pub-Datei.'))).expanduser()
                if path.is_absolute() and path.suffix != '.pub':
                    return owner.bootstrap.check_identity(path)
            except Cancelled:
                continue
            except (OSError, owner.bootstrap.Invalid):
                pass
            status = tr('Cannot read handle. Check the absolute path and permissions.', 'Handle nicht lesbar. Absoluten Pfad und Dateirechte prüfen.')
            continue
        if key.isdecimal():
            return owner.bootstrap.check_identity(files[int(key)-1])
        step = 'prepare'
        diag.record('import' if key == 'read' else 'create')
        target = folder/('session-' + secrets.token_hex(8))
        try:
            if key == 'new':
                ui.confirm(tr('Create a new resident SSH key on the YubiKey? This needs a free slot and Ed25519-SK support. Existing keys will be preserved.', 'Neuen residenten SSH-Schlüssel auf dem YubiKey erzeugen? '
                           'Benötigt einen freien Speicherplatz und Ed25519-SK. Vorhandene Zugänge bleiben erhalten.'))
            with contextlib.ExitStack() as stack:
                step = 'resolve-tools'
                env = owner.bootstrap.fido_env()
                keygen = owner.bootstrap.tool('ssh-keygen')
                origin = ('system' if keygen == '/usr/bin/ssh-keygen' else 'homebrew'
                          if keygen.startswith(('/opt/homebrew/', '/usr/local/opt/openssh/')) else 'other')
                diag.record(step, keygen=origin, askpass=int(env.get('SSH_ASKPASS_REQUIRE') == 'force'))
                source = subprocess.DEVNULL
                if key == 'read':
                    # The launcher never reads the answer. Wait for the UI before
                    # starting the device timeout. Cancellation must not query FIDO.
                    step = 'pin-dialog'
                    diag.record('pin-dialog-opening')
                    pin = stack.enter_context(subprocess.Popen(
                        [ui.binary, '--import-pin'], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE))
                    rc = pin.wait()
                    diag.record(step, exit=rc, result=PIN_RESULT.get(rc, 'helper-failed'))
                    if rc not in (0, 2, 13):
                        status = tr('PIN dialog failed. See yubikey.log.', 'PIN-Dialog fehlgeschlagen. Siehe yubikey.log.') + f' ({rc})'
                        continue
                    if rc != 0:
                        status = tr('PIN entry cancelled or invalid. Import did not start.',
                                    'PIN-Eingabe abgebrochen oder ungültig. Import nicht gestartet.')
                        continue
                    source = pin.stdout
                    env['CELESTIA_RESIDENT_IMPORT'] = '1'
                step = 'session-directory'
                owner.bootstrap.secure_directory(target, new=True)
                args = ['-K'] if key == 'read' else [
                    '-t', 'ed25519-sk', '-O', 'resident', '-O', 'verify-required',
                    '-O', 'application=ssh:celestia-'+secrets.token_hex(8), '-f', str(target/'id_ed25519_sk')]
                step = 'ssh-keygen'
                diag.record('ssh-keygen-start', timeout_seconds=120)
                with owner_canvas.touch_panel(tr('Import resident SSH keys', 'Residenten SSH-Schlüssel einlesen')
                                              if key == 'read' else tr('Create a new SSH key', 'Neuen SSH-Schlüssel anlegen')):
                    result = subprocess.run([keygen, '-vv', *args],
                                            cwd=target, env=env, timeout=120, stdin=source,
                                            stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
            diag.record('ssh-keygen-finished', exit=result.returncode, signals=classify(result.stderr))
            if result.returncode:
                status = owner_canvas.key_error(result.stderr) + f' (ssh-keygen {result.returncode})'
                continue
            recent = target
            step = 'check-handles'
            count = sum(f.is_file() and f.suffix != '.pub' for f in target.iterdir())
            diag.record(step, saved=count)
            if count:
                status = tr('Done. New handles appear first. Select the correct SSH handle.', 'Vorgang abgeschlossen. Neue Handles stehen oben. Wähle den passenden SSH-Handle.')
            else:
                status = tr('No resident SSH keys imported. For a smart card certificate choose PIV 9a.', 'Keine residenten SSH-Schlüssel importiert. Für ein Smartcard-Zertifikat PIV 9a wählen.')
        except Cancelled:
            continue
        except subprocess.TimeoutExpired as exc:
            diag.record('timeout', step=step, signals=classify(exc.stderr))
            status = (tr('OpenSSH timed out after 120 seconds. Check existing keys before creating another one. Touch the key when it flashes.', 'OpenSSH nach 120 Sekunden beendet. Prüfe vorhandene Schlüssel, bevor du einen neuen anlegst. '
                      'Bei blinkendem Key die Kontaktfläche berühren.'))
        except (OSError, owner.bootstrap.Invalid) as exc:
            diag.record('failed', step=step, errno=getattr(exc, 'errno', None))
            status = tr('Cannot start OpenSSH. Check ssh-keygen, NovaOwnerCanvas and key directory permissions.', 'OpenSSH konnte nicht starten. Prüfe ssh-keygen, NovaOwnerCanvas und die Rechte im Schlüsselordner.')


def identity(workspace, settings):
    if ui:
        return choose_identity(workspace, settings)
    current = settings.get('identity')
    if current:
        path = Path(current).expanduser()
        require(path.is_absolute(), 'Trage in owner.json den absoluten Pfad zum FIDO-Handle ein.')
        try:
            return owner.bootstrap.check_identity(path)
        except (OSError, owner.bootstrap.Invalid):
            raise SetupError('FIDO-Handle nicht lesbar. Prüfe identity in owner.json oder leere das Feld für einen neuen Import.') from None
    handles = workspace/'keys'
    print('Stecke den YubiKey ein. Die PIN gehört ausschließlich in die OpenSSH-Abfrage.')
    if not os.path.lexists(handles):
        choice = input('Residenten Schlüssel einlesen [e], vorhandenen Handle wählen [w], abbrechen [Enter] › ').strip()
        if choice.lower() == 'e':
            run(BOOT, 'identity', '--directory', handles)
        elif choice.lower() != 'w':
            raise Cancelled
    available = []
    if handles.exists():
        owner.bootstrap.secure_directory(handles)
        for file in sorted(handles.iterdir()):
            if file.name != '.DS_Store' and file.suffix != '.pub' and file.name.isprintable() and not file.is_symlink() and file.is_file():
                available.append(file)
                print(f'  {len(available)}   {file.name}')
    answer = input('Nummer oder absoluter Pfad zum FIDO-Handle [Enter beendet] › ').strip()
    if not answer:
        raise Cancelled
    if answer.isdecimal() and 1 <= int(answer) <= len(available):
        return owner.bootstrap.check_identity(available[int(answer)-1])
    path = Path(answer).expanduser()
    require(path.is_absolute(), 'Wähle einen absoluten Pfad zum FIDO-Handle.')
    return owner.bootstrap.check_identity(path)


def credentials(workspace):
    original = owner.private(workspace, 'owner.json')
    settings = json.loads(original)
    require(isinstance(settings, dict) and isinstance(settings.get('identity'), str)
            and isinstance(settings.get('host_key'), str) and isinstance(settings.get('images'), dict),
            tr('Check identity, host_key and images in owner.json.', 'Prüfe identity, host_key und images in owner.json.'))
    handle = identity(workspace, settings)
    if ui: ui.step(3, tr('Server identity', 'Serveridentität'))
    host_key = workspace/Path(settings.get('host_key') or 'host.pub').expanduser()
    address = None
    if ui and not os.path.lexists(host_key) and host_key == workspace/'host.pub':
        choice = ui.choose(tr('Fetch the server’s public SSH key without logging in, or use a file on this Mac.',
                              'Öffentlichen SSH-Schlüssel ohne Anmeldung abrufen oder eine Datei auf diesem Mac wählen.'), [
            ('fetch', tr('Fetch from server', 'Vom Server abrufen')),
            ('file', tr('Choose public key file', 'Öffentliche Schlüsseldatei wählen'))])
        if choice == 'fetch':
            address = field(tr('Public server IPv4', 'Öffentliche Server-IPv4'))
            try:
                with busy(tr('Reading the SSH host key …', 'SSH-Hostschlüssel abrufen …')):
                    pinned = owner.bootstrap.discover_host_key(address)
            except ValueError:
                raise SetupError(tr('Enter a public IPv4 address.', 'Öffentliche IPv4-Adresse eingeben.')) from None
    if address is None:
        if not host_key.exists():
            note(tr('Get /etc/ssh/ssh_host_ed25519_key.pub from the provider console.', 'Besorge /etc/ssh/ssh_host_ed25519_key.pub über die unabhängige Provider-Konsole.'))
            note(tr('Save only the public key line in', 'Speichere nur die öffentliche Zeile in'), host_key)
            answer = field(tr('Path to public host key', 'Pfad zum öffentlichen Hostschlüssel'), str(host_key)) if ui else input('Anderer absoluter Dateipfad oder [Enter] für diese Datei › ').strip()
            if answer:
                host_key = Path(answer).expanduser()
                require(host_key.is_absolute(), tr('The pinned host key needs an absolute path.', 'Die Pin-Datei braucht einen absoluten Pfad.'))
        try:
            pinned = owner.bootstrap.pin(host_key)
        except (OSError, owner.bootstrap.Invalid):
            raise SetupError(tr('Missing or invalid public host key. Check host.pub against the provider console.', 'Öffentlicher Hostschlüssel fehlt oder ist ungültig. Prüfe host.pub und die Provider-Konsole.')) from None
    note('Ed25519', address or str(host_key))
    note(owner.bootstrap.fingerprint(pinned))
    note(tr('Run in the independent provider console. Confirm only an exact match.',
            'In der Provider-Konsole ausführen. Nur bei exakter Übereinstimmung bestätigen.'))
    note('ssh-keygen -lf /etc/ssh/ssh_host_ed25519_key.pub -E sha256')
    confirm(tr('Does the fingerprint match the provider console?', 'Stimmt der Fingerabdruck mit der Provider-Konsole überein?'))
    if address:
        owner.bootstrap.write_new(host_key, (pinned+'\n').encode())
    if settings.get('identity') != str(handle) or host_key != workspace/Path(settings.get('host_key') or '').expanduser():
        save_identity(workspace, handle, host_key, original=original)
    return handle, host_key, pinned, address


# Prepared accounts may only call the fixed commit/confirm helpers. Check that
# permission without invoking either. Locked accounts can inspect the persistent
# marker over the pinned tunnel. Only a digest of non-secret settings comes back.
PROBE = """import hashlib,json,os,pathlib,subprocess
state=json.loads(pathlib.Path('/var/lib/celestia-bootstrap/state.json').read_bytes())
if state['phase']!='locked' or state['config']['owner']!=os.environ.get('SUDO_USER'):
    raise SystemExit(1)
def active(unit):
    subprocess.run(['systemctl','is-active','--quiet',unit],check=True)
active('wg-quick@wg-celestia.service')
active('celestia-bootstrap-firewall.service')
subprocess.run(['/usr/local/sbin/celestia-bootstrap','verify'],check=True,stdout=subprocess.DEVNULL)
marker=pathlib.Path('/etc/celestia-owner/installed.json')
if marker.exists():
    active('celestia-portal.service')
    saved=json.loads(marker.read_bytes())
    sources=saved['sources']
    images={k:v for k,v in saved['images'].items() if k not in sources}
    status = 'deferred' if saved.get('initial_account') and saved.get('owner_email_hash') is None else 'installed'
    print(status,hashlib.sha256(json.dumps([sources,saved.get('server_build',images)],sort_keys=True).encode()).hexdigest())
    ca=marker.parent/'trust/keyforge.crt'
    if ca.exists():
        import base64
        der=subprocess.check_output(['openssl','x509','-in',ca,'-outform','DER'])
        print('keyforge-ca',base64.b64encode(der).decode('ascii'))
else:
    print('locked')
"""
STATUS = ('if sudo -n -l /usr/bin/python3 >/dev/null 2>&1; then '
          'sudo -n /usr/bin/python3 -I -c ' + shlex.quote(PROBE) +
          '; elif sudo -n -l /usr/local/sbin/celestia-bootstrap commit >/dev/null 2>&1; '
          'then echo prepared; else exit 1; fi')


def save_root(workspace, encoded):
    der=base64.b64decode(encoded,validate=True)
    require(0<len(der)<=16384,'Invalid certificate size')
    parsed=subprocess.run(['openssl','x509','-inform','DER','-outform','DER'],input=der,capture_output=True,timeout=10)
    require(parsed.returncode==0 and parsed.stdout==der,'Invalid public certificate')
    pem=ssl.DER_cert_to_PEM_cert(der)
    ctx=ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    ctx.load_verify_locations(cadata=pem)
    require(der in ctx.get_ca_certs(binary_form=True),'Expected a public CA certificate')
    fingerprint=hashlib.sha256(der).hexdigest()
    path=workspace/('keyforge-root-'+fingerprint[:16]+'.crt')
    if not os.path.lexists(path):
        with os.fdopen(os.open(path,os.O_CREAT|os.O_EXCL|os.O_WRONLY,0o600),'w') as stream:
            stream.write(pem)
    require(owner.private(workspace,path.name)==pem.encode(),'Local root certificate differs')
    note(tr('Public KeyForge root · verify before trusting in Keychain Access',
            'Öffentliche KeyForge-CA · vor dem Vertrauen in der Schlüsselbundverwaltung prüfen'),
         str(path),'SHA-256',fingerprint)
    return path


def probe(handle, host_key, workspace=None):
    while True:
        try:
            with owner.bootstrap.owner_connection(handle, host_key) as ssh:
                reply = owner.bootstrap.capture([*ssh, STATUS], data=b'', timeout=60, failure=tr('VPN check failed.', 'VPN-Prüfung fehlgeschlagen.'))
        except (owner.bootstrap.Invalid, subprocess.TimeoutExpired):
            note(tr('No verified response. Check the VPN, YubiKey and server console. No reinstall will run.', 'Keine bestätigte Rückmeldung. Prüfe VPN, YubiKey und Serverkonsole. Es wird nichts neu installiert.'))
            confirm(tr('Retry connection check?', 'Verbindung erneut prüfen?'))
            continue
        exported=re.fullmatch(rb'((?:deferred|installed) [0-9a-f]{64}\n)keyforge-ca ([A-Za-z0-9+/=]{1,22000})\n',reply)
        if exported and workspace:
            save_root(workspace,exported[2])
            reply=exported[1]
        require(re.fullmatch(rb'(?:prepared|locked|(?:deferred|installed) [0-9a-f]{64})\n', reply),
                tr('Unexpected server response. Check the provider console.', 'Unerwartete Antwort des Servers. Prüfe die Provider-Konsole.'))
        return reply.decode().strip()


def preflight(workspace, plan, handle, host_key, review_tls=False):
    # Reuse the deployment validator and discard the private payload immediately.
    try:
        identity_path, pin_path, settings = owner.collect(workspace, plan)
    except FileNotFoundError as exc:
        missing = Path(exc.filename).relative_to(workspace)
        if missing.parts[:1] == ('providers',) or missing.parts[:2] == ('secrets', 'providers'):
            raise SetupError(tr(f'Missing {missing}. Check provider approval in scripts/OWNER-PROVIDERS.md.', f'Es fehlt {missing}. Prüfe die Provider-Freigabe in scripts/OWNER-PROVIDERS.md.')) from None
        raise SetupError(tr(f'Missing {missing} in the private workspace. See MAC-SETUP.md.', f'Im privaten Arbeitsordner fehlt {missing}. Ergänze die Datei laut MAC-SETUP.md.')) from None
    except ValueError as exc:
        # Only pass on the explicit, value-free checks from owner.collect.
        issue = str(exc) if type(exc) is ValueError else ''
        if 'provider' in issue.lower() or 'TOTP' in issue:
            raise SetupError(tr('Check provider packages, internal certificates and separate credentials in scripts/OWNER-PROVIDERS.md.', 'Prüfe Provider-Pakete, interne Zertifikate und getrennte Zugangsdaten '
                             'laut scripts/OWNER-PROVIDERS.md.')) from None
        if issue.startswith('Provide the ten trusted'):
            images = json.loads(owner.private(workspace, 'owner.json'))['images']
            missing = [k for k in owner.CORE if not owner.DIGEST.fullmatch(str(images.get(k, '')))]
            raise SetupError(tr('Add approved image digests with @sha256 under images in owner.json. Check these roles · ', 'Trage unter images in owner.json freigegebene Image-Digests mit @sha256 ein. '
                             'Prüfe diese Rollen · ') + ', '.join(missing or owner.CORE)) from None
        if issue.startswith('Missing credentials under secrets/: '):
            raise SetupError(tr('Add the following files under secrets/ ', 'Ergänze unter secrets/ die Dateien ') + issue.split(': ', 1)[1]) from None
        if issue.startswith(('Incomplete or invalid environment for ', 'Required environment missing for ')):
            service = issue.split()[-1]
            filename = enabled(plan).get(service, {}).get('env_file', 'env/'+service+'.env')
            raise SetupError(tr(f'Fill in missing values in {filename}. See MAC-SETUP.md.', f'Ergänze leere oder fehlende Werte in {filename}. Hinweise stehen in MAC-SETUP.md.')) from None
        if issue.startswith('KeyForge APP_KEY'):
            raise SetupError(tr('KeyForge APP_KEY references require a shared native owner image or a server build.',
                                'KeyForge für APP_KEY benötigt ein gemeinsames natives Owner-Image oder einen Server-Build.')) from None
        if issue.startswith('Match hostnames'):
            raise SetupError(tr('Match the local .env domains and ports to the plan.', 'Gleiche Domains und Ports in den lokalen .env-Dateien mit dem Plan ab.')) from None
        raise SetupError(tr('Check owner.json, env/ and secrets/ against MAC-SETUP.md. Private files require mode 0600.', 'Prüfe owner.json, env/ und secrets/ laut MAC-SETUP.md. Private Dateien benötigen Modus 0600.')) from None
    require(identity_path == handle and pin_path == host_key, tr('The SSH selection in owner.json changed.', 'Die SSH-Auswahl in owner.json hat sich geändert.'))
    if review_tls and settings.get('internal_tls'):
        confirm(tr('Generate missing HTTPS certificates on the server with KeyForge? All containers will trust this CA. Visitors need its public root. Supply public certificates for public websites.',
                   'Fehlende HTTPS-Zertifikate auf dem Server mit KeyForge ausstellen? Alle Container vertrauen dieser CA. Besucher benötigen ihr öffentliches Stammzertifikat. Für öffentliche Websites öffentliche Zertifikate hinterlegen.')
                +'\n\n'+'\n'.join(sorted(settings['internal_tls'].values())))
    return hashlib.sha256(json.dumps(settings, sort_keys=True).encode()).digest()


def prepare_files(workspace, plan):
    if workspace.exists():
        info = workspace.stat()
        require(info.st_uid == os.getuid() and not info.st_mode & 0o077, tr('Use your own private directory (0700).', 'Nutze einen eigenen privaten Ordner (0700).'))
    owner.init(workspace, create_plan=False, draft=plan)


def pin_git(workspace, path):
    # Use the same private, conflict-checked save path as the desktop editor.
    import owner_menu
    sources = owner.owner_sources
    try:
        plan = owner_menu.Plan(workspace, path)
        defaults = enabled(json.loads((HERE.parent/'examples/ubuntu22-owner.infraboot').read_bytes()))
        groups = {}
        for name, app in plan.apps.items():
            if not app['enabled'] or app['ref']:
                continue
            # Only propose the preset for untouched Git fields in an older owner draft.
            if (name in ('portfolio-api','portfolio-web') and app['context']=='.' and
                    app['dockerfile']=='Dockerfile' and not app['port']):
                preset=defaults[name]
                if not app['repository']:
                    app.update(repository=preset['repository'],context=preset['context'])
                repo, _, folder = sources.location(app)
                if (repo,folder)==(preset['repository'],preset['context']):
                    app.update(dockerfile=preset['dockerfile'],port=preset['port'])
            if not app['repository']:
                continue
            repo, branch, folder = sources.location(app)
            groups.setdefault((repo,branch),[]).append((name,folder))
        if not groups:
            note(tr('No pending Git revisions for configured sources.', 'Keine offenen Git-Commits mit konfigurierter Quelle.'))
            return
        note(tr('Git sources · Existing commits will be preserved.', 'Git-Quellen · bestehende Commits bleiben unverändert.'))
        for (repo,branch), entries in groups.items():
            note(repo, '·', branch or 'HEAD')
            for name,folder in entries:
                note('  ', name, '·', folder, '·', plan.apps[name]['dockerfile'], '·', plan.apps[name]['port'])
        confirm(tr('Resolve these revisions using local Git access?', 'Diese Revisionen über den lokalen Git-Zugang auflösen?'))
        if ui: ui.step(2, tr('Git · Revisions', 'Git · Revisionen'), 2)
        for (repo,branch), entries in groups.items():
            commit = branch if branch and sources.SHA.fullmatch(branch) else sources.head(repo,branch)
            note(repo, '·', branch or 'HEAD', '→', commit)
            for name,folder in entries:
                plan.apps[name].update(repository=repo, ref=commit, context=folder)
        confirm(tr('Save reviewed sources and commits in the private draft?', 'Geprüfte Quellen und Commits im privaten Entwurf speichern?'))
        plan.check(save=True)
    except owner_menu.Invalid as exc:
        raise SetupError(str(exc)) from None
    except (ValueError, subprocess.SubprocessError):
        raise SetupError(tr('Cannot resolve Git revision. Check the directory, branch and GitHub access.', 'Git-Revision nicht auflösbar. Prüfe Ordner, Branch und deinen GitHub-Zugang.')) from None


def check_sources(workspace, plan):
    # Before disabling any existing access, prove that all pinned repositories
    # and build files are available. Deployment fetches the same commits again.
    note(tr('Check Git access, commit IDs, build files and SQL templates.', 'Prüfe Git-Zugriff, Commit-IDs, Build-Dateien und SQL-Vorlagen.'))
    try:
        owner.owner_databases.install_payload()
        owner.execute(workspace, 'fetch', plan, wizard=ui)
    except owner.owner_sources.BuildInputError as exc:
        raise SetupError(tr(f'Check the build context or template. {exc}', f'Prüfe den Build-Kontext oder die Vorlage. {exc}')) from None
    except (OSError, RuntimeError, ValueError, subprocess.SubprocessError):
        raise SetupError(tr('Git or package check failed. Check repository access, commits and build files.', 'Git- oder Paketprüfung fehlgeschlagen. Prüfe Repository-Zugriff, Commits und Build-Dateien.')) from None


def review_portfolio(workspace, path, raw, plan):
    # Older pinned plans used Dockerfile and host ports for these two subtrees.
    defaults = enabled(json.loads((HERE.parent/'examples/ubuntu22-owner.infraboot').read_bytes()))
    changes = {}
    for name in ('portfolio-api', 'portfolio-web'):
        app = enabled(plan).get(name)
        preset = defaults[name]
        if (app and app['dockerfile']=='Dockerfile' and app['context']==preset['context']
                and app['repository']==preset['repository']):
            changes[name] = dict(dockerfile=preset['dockerfile'], port=preset['port'])
    if not changes or path != workspace/"owner.infraboot":
        return raw, plan
    details = [f"{name}   /   {item['dockerfile']}   ·   {item['port']}" for name,item in changes.items()]
    choice = ui.choose(tr('Use built-in templates for Portfolio? Existing Git commits and domains stay pinned.',
                          'Portfolio-Vorlagen verwenden? Git-Commits und Domains bleiben erhalten.')
                       +'\n\n'+'\n'.join(details), [
        ('preset', tr('Save templates and container ports','Vorlagen und Container-Ports speichern')),
        ('keep', tr('Keep repository Dockerfiles','Dockerfiles aus Repository behalten'))])
    if choice!='preset':
        return raw, plan
    import owner_menu
    try:
        draft = owner_menu.Plan(workspace,path)
        require(draft.original==raw, tr('Plan changed. Reopen setup.', 'Plan geändert. Setup neu öffnen.'))
        for name,fields in changes.items():
            draft.apps[name].update(fields)
        draft.check(save=True)
        return selected(workspace,path)
    except owner_menu.Invalid as exc:
        raise SetupError(str(exc)) from None


def setup(workspace, path):
    with busy(tr('Checking plan and Git sources …', 'Prüfe Plan und Git-Quellen …')):
        raw, plan = selected(workspace, path)
    require(sys.stdin.isatty(), tr('Start setup in your local terminal.', 'Starte das Setup im lokalen Terminal.'))
    if ui:
        raw, plan = review_portfolio(workspace,path,raw,plan)
    note(tr('Selected plan ·', 'Ausgewählter Plan ·'), path)
    note(tr('Active applications ·', 'Aktive Anwendungen ·'), ', '.join(enabled(plan)))
    note(tr('Workspace ·', 'Arbeitsordner ·'), workspace)
    note(tr('Never enter passwords in the plan or these fields.', 'Passwörter niemals in den Plan oder in diese Eingabefelder schreiben.'))
    confirm(tr('Create missing local templates and check access?', 'Fehlende lokale Vorlagen ergänzen und den Zugang prüfen?'))
    require(read_plan(path) == raw, tr('File changed. Review the plan again.', 'Die Datei wurde geändert. Prüfe den Plan erneut.'))
    prepare_files(workspace, plan)
    vpn_only = ui and not owner_images.review(ui, workspace, save_settings)
    if not vpn_only and 'server_build' in json.loads(owner.private(workspace,'owner.json')):
        with busy(tr('Preparing provider packages and credentials …','Provider-Pakete und Zugangsdaten vorbereiten …')):
            owner.owner_build.prepare(workspace,plan,owner.private)
    handle, host_key, pinned, address = credentials(workspace)

    def verify():
        require(read_plan(path) == raw and owner.bootstrap.pin(host_key) == pinned,
                tr('Plan or host key changed. Restart setup.', 'Plan oder Hostschlüssel geändert. Bitte neu starten.'))

    if ui: ui.step(4, tr('WireGuard · Server access', 'WireGuard · Serverzugang'))
    profile = workspace/'owner.conf'
    def reserve_account():
        nonlocal raw, plan
        import owner_menu
        try:
            previous = raw
            raw, plan = owner_onboarding.email_draft(ui, workspace, path, raw, plan)
            if raw != previous:
                reviewed, plan = selected(workspace, path)
                require(reviewed == raw, tr('Plan changed. Reopen setup.', 'Plan geändert. Setup neu öffnen.'))
        except owner_menu.Invalid as exc:
            raise SetupError(str(exc)) from None
    resumed = os.path.lexists(profile)
    if ui and not resumed and not vpn_only:
        reserve_account()
    opts = ['--identity', handle, '--host-key', host_key]
    prepared_here = False
    if not os.path.lexists(profile):
        mode = ui.choose(tr('Only prepare a fresh Ubuntu 22.04 server.', 'Nur auf einem leeren Ubuntu-22.04-Server vorbereiten.'), [
            ('v', tr('Check existing VPN', 'Vorhandenes VPN prüfen')), ('n', tr('Prepare new server', 'Neuen Server vorbereiten'))]) if ui else input('Neuen Server vorbereiten [n], vorhandenen VPN-Zugang prüfen [v], abbrechen [Enter] › ').strip().lower()
        if mode not in ('n', 'v'):
            raise Cancelled
        if mode == 'n':
            if not ui:
                preflight(workspace, plan, handle, host_key)
            ip = address or field(tr('Public server IPv4', 'Öffentliche Server-IPv4'))
            user = field(tr('Initial SSH account [root]', 'Erstes SSH-Konto [root]'), 'root')
            require(re.fullmatch(r'[0-9.]{7,15}', ip) and re.fullmatch(r'[a-z_][a-z0-9_-]{0,31}', user),
                    tr('Enter an IPv4 address and a valid SSH username.', 'Erwartet werden eine IPv4 und ein gültiger SSH-Benutzername.'))
            if ui:
                owner.bootstrap.endpoint(ip, None, 51820)
                ui.confirm(tr('Review DNS before installing. Keep the current nameservers.',
                              'DNS vor Installation prüfen. Bisherige Nameserver beibehalten.') +
                           '\n\n' + '\n\n'.join(owner_onboarding.dns_steps(enabled(plan), ip)))
                if not vpn_only:
                    preflight(workspace, plan, handle, host_key)
                else:
                    note(tr('VPN only. Public SSH stays enabled. No applications will be installed.',
                            'Nur VPN. Öffentliches SSH bleibt aktiv. Keine Anwendungen werden installiert.'))
            note(tr('Use a fresh Ubuntu 22.04 VM. Keep the provider console open.', 'Nur auf einer leeren Ubuntu-22.04-VM starten. Provider-Konsole offen halten.'))
            note('SSH', user+'@'+ip)
            note(tr('Enter the initial password only in the Server password dialog.' if ui else 'Enter the password only at the OpenSSH prompt.',
                    'Startpasswort nur im Dialog Serverpasswort eingeben.' if ui else 'Das erste Passwort fragt ausschließlich OpenSSH ab.'))
            confirm(tr('Prepare WireGuard and the server firewall?', 'WireGuard und Firewall auf dem Server vorbereiten?'))
            verify()
            if not vpn_only:
                check_sources(workspace, plan)
            verify()
            run(BOOT, 'prepare', *opts, '--expected-fingerprint', owner.bootstrap.fingerprint(pinned), '--host', ip, '--bootstrap-user', user, '--output', profile)
            prepared_here = True
    if os.path.lexists(profile):
        info = profile.lstat()
        require(stat.S_ISREG(info.st_mode) and not info.st_mode & 0o077 and info.st_nlink == 1
                and info.st_uid == os.getuid(), tr('Check the private WireGuard profile (0600).', 'Privates WireGuard-Profil prüfen (0600).'))
        note(tr('Import in WireGuard with ⌘⇧G if needed and activate the tunnel ·', 'In WireGuard über ⌘⇧G importieren, falls nötig, und Tunnel aktivieren ·'), profile)
    else:
        require(not prepared_here, tr('WireGuard profile missing after preparation.', 'Das WireGuard-Profil fehlt nach der Vorbereitung.'))
        note(tr('Activate the existing WireGuard tunnel to 10.77.240.1.', 'Vorhandenen WireGuard-Tunnel zu 10.77.240.1 aktivieren.'))
    if ui: ui.step(5, tr('VPN · Connection test', 'VPN · Verbindungstest'))
    confirm(tr('Is the VPN active and the YubiKey ready for verification?', 'VPN aktiv und YubiKey bereit für die Serverprüfung?'))
    verify()
    state = probe(handle, host_key, workspace)
    if vpn_only:
        note(tr('VPN verified. No applications installed or SSH policy changed in this step. Resume setup with a server build or approved images.',
                'VPN geprüft. In diesem Schritt keine Installation oder SSH-Änderung. Mit Server-Build oder freigegebenen Images fortsetzen.'))
        return
    if state.startswith(('installed ', 'deferred ')):
        local = json.loads(owner.private(workspace,'owner.json'))
        images = local.get('server_build',local['images'])
        expected = hashlib.sha256(json.dumps([enabled(plan), images], sort_keys=True).encode()).hexdigest()
        require(state.split()[1] == expected, tr('The server has different sources or images. Use the update workflow. Reinstallation is blocked.', 'Der Server ist mit anderen Quellen oder Images installiert. '
                'Nutze den Update-Weg. Eine Neuinstallation ist gesperrt.'))
        if ui:
            if resumed and state.startswith('deferred ') and not plan.get('owner_email'):
                reserve_account()
            verify()
            owner_onboarding.registration(ui, owner.bootstrap, handle, host_key, plan, installed=True)
        note(tr('Sources and role images are already installed. No reinstall was performed.', 'Quellen und Rollenimages sind bereits installiert. Keine Neuinstallation ausgeführt.'))
        return
    if ui and resumed:
        reserve_account()
    reviewed = preflight(workspace, plan, handle, host_key, review_tls=True)
    if ui: ui.step(6, tr('Secure SSH', 'SSH absichern'))
    if state == 'prepared':
        note(tr('Confirm the second connection with your YubiKey within 120 seconds. If confirmation fails, the server restores previous SSH access.', 'Bestätige die zweite Verbindung mit dem YubiKey innerhalb von 120 Sekunden. '
              'Bei ausbleibender Bestätigung stellt der Server den bisherigen SSH-Zugang wieder her.'))
        confirm(tr('Disable public SSH, password and root login and allow only the VPN owner?', 'Öffentliches SSH, Passwort und Root-Login abschalten und nur den VPN-Eigentümer zulassen?'))
        verify()
        if not prepared_here:
            check_sources(workspace, plan)
            verify()
        run(BOOT, 'commit', *opts)
        verify()
        state = probe(handle, host_key, workspace)
    require(state == 'locked', tr('SSH hardening is unconfirmed. Verify the server before continuing.', 'Keine bestätigte SSH-Absicherung. Prüfe den Server, bevor du fortfährst.'))
    continuing = resumed and (workspace/'install.log').is_file()
    if ui:
        ui.step(7, tr('Continue installation','Installation fortsetzen') if continuing else tr('Install server','Server installieren'))
    note(tr('SSH over WireGuard verified. The server will build the pinned Git commits.', 'SSH über WireGuard bestätigt. Die Installation baut die im Plan festgelegten Git-Commits auf dem Server.'))
    question = (tr('Continue and verify saved images? Type INSTALL','Fortsetzen und gespeicherte Images prüfen? Eingabe INSTALL')
                if continuing else tr('Start initial installation? Type INSTALL','Erstinstallation starten? Eingabe INSTALL'))
    if field(question) != 'INSTALL':
        raise Cancelled
    verify()
    require(preflight(workspace, plan, handle, host_key) == reviewed, tr('Configuration changed. Review again.', 'Konfiguration geändert. Bitte erneut prüfen.'))
    command = ['node', HERE/'control.mjs', workspace, 'apply', path, 'owner']
    if not ui:
        subprocess.run(command, check=True)
        return
    log = InstallDiagnostics(workspace)
    log.stage('local-preflight')
    log.record('receiver',sha256=hashlib.sha256(Path(owner.owner_receiver.__file__).read_bytes()).hexdigest()[:16])
    with subprocess.Popen(command, stdout=subprocess.PIPE) as deploy:
        owner_canvas.installation(ui, deploy.stdout, log)
        code = deploy.wait()
    log.record('deploy-exit',code=code)
    if code:
        detail = log.failure or tr('No server error received. Check Git and SSH.', 'Kein Serverfehler empfangen. Git und SSH prüfen.')
        message = tr('Installation failed','Installation fehlgeschlagen') + f' · {log.last}\n{detail}'
        if log.available:
            message += '\n\n' + str(log.path)
            if sys.platform=='darwin' and os.environ.get('CELESTIA_DISABLE_DESKTOP_SESSION')!='1':
                reply = ui.show(message, [dict(id='logs',label=tr('Show install.log in Finder','install.log im Finder zeigen')),
                                          dict(id='back',label=tr('Back to Plan','Zurück zum Plan'))], severity=3)
                if reply.get('id')=='logs':
                    subprocess.run(['/usr/bin/open','-R',str(log.path)],check=False)
                raise Cancelled
        raise SetupError(message)
    verify()
    installed=probe(handle, host_key, workspace)
    require(installed.startswith(('installed ','deferred ')),tr('Verify installation on the server.', 'Installation auf dem Server prüfen.'))
    if not plan.get('owner_email') and installed.startswith('deferred '):
        reserve_account()
        verify()
    owner_onboarding.registration(ui, owner.bootstrap, handle, host_key, plan)
    note(tr('Installation complete. Verify your services over the VPN.', 'Serverinstallation abgeschlossen. Prüfe jetzt die Dienste über das VPN.'))


class Parser(argparse.ArgumentParser):
    def error(self, message):
        self.exit(1, 'Aufruf · owner_launcher.py ARBEITSORDNER [--setup | --prepare-files | --pin-git] /absoluter/plan.infraboot\n')


def cli(argv=None):
    global ui
    ui = None
    parser = Parser(description=__doc__, allow_abbrev=False)
    parser.add_argument('workspace', type=Path)
    parser.add_argument('--language', choices=('en','de'), default='en')
    parser.add_argument('--canvas', action='store_true')
    actions = parser.add_mutually_exclusive_group()
    actions.add_argument('--setup', type=Path, help='Im Terminal den ausgewählten Owner-Plan einrichten.')
    actions.add_argument('--prepare-files', type=Path, help='Nur lokale Vorlagen für den Plan anlegen.')
    actions.add_argument('--pin-git', type=Path, help='Offene Git-Revisionen im privaten Entwurf gemeinsam festlegen.')
    args = parser.parse_args(argv)
    os.umask(0o077)
    try:
        if args.canvas:
            os.environ['CELESTIA_UI_LANGUAGE'] = args.language
            ui = owner_canvas.Wizard(owner.bootstrap.canvas_tool(), Cancelled)
            os.environ['CELESTIA_OWNER_CANVAS'] = '1'
        workspace = args.workspace.expanduser()
        if args.setup is None and args.prepare_files is None and args.pin_git is None:
            main(workspace.resolve())
        else:
            require(workspace.is_absolute() and not workspace.is_symlink() and str(workspace).isprintable(),
                    tr('Select a private workspace with an absolute path and no symbolic links.', 'Wähle einen absoluten privaten Arbeitsordner ohne symbolischen Link.'))
            workspace = workspace.resolve()
            if args.pin_git is not None:
                if ui: ui.step(1, tr('Git · Check sources', 'Git · Quellen prüfen'), 2)
                pin_git(workspace, args.pin_git)
            elif args.prepare_files is not None:
                if ui: ui.step(1, tr('Local templates', 'Lokale Vorlagen'), 1)
                with busy(tr('Checking the draft and preparing files …', 'Prüfe Entwurf und ergänze Dateien …')):
                    _, plan = selected(workspace, args.prepare_files, draft=True)
                    prepare_files(workspace, plan)
                note(tr('Local templates are in', 'Lokale Vorlagen liegen in'), workspace)
                if sys.platform == 'darwin' and os.environ.get('CELESTIA_DISABLE_DESKTOP_SESSION') != '1':
                    subprocess.run(['/usr/bin/open', str(workspace)], check=False)
            else:
                setup(workspace, args.setup)
            if ui and ui.notes: ui.finish('\n'.join(ui.notes))
        return 0
    except (Cancelled, KeyboardInterrupt, EOFError):
        if ui: return 2
        print('Einrichtung abgebrochen. Bereits bestätigte Schritte bleiben erhalten.')
        return 2
    except (SetupError, owner.bootstrap.Invalid) as exc:
        if ui: ui.finish(str(exc), error=True)
        else: print(exc, file=sys.stderr)
    except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError):
        if ui:
            ui.finish(tr('Step failed. Check permissions, OpenSSH and MAC-SETUP.md.', 'Schritt fehlgeschlagen. Prüfe Dateirechte, OpenSSH und MAC-SETUP.md.'), error=True)
            return 1
        print('Einrichtung fehlgeschlagen. Prüfe Dateirechte, Node.js, die letzte Meldung und MAC-SETUP.md.', file=sys.stderr)
    return 1


if __name__ == '__main__':
    sys.exit(cli())
