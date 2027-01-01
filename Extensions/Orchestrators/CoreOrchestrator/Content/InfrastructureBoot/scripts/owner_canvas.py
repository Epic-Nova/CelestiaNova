"""Non-secret dialog models for the native Plan installer."""
import contextlib
import os
from owner_language import tr
import json
from pathlib import Path
import plistlib
import re
import subprocess
import sys
import termios


def _mac_inventory():
    # Limit the registry query to USB devices. Some macOS releases include
    # non-plist values in the full IOUSB tree, even when -a was requested.
    query = ['/usr/sbin/ioreg', '-r', '-c', 'IOUSBHostDevice', '-d', '1', '-l']
    errors = (OSError, ValueError, TypeError, plistlib.InvalidFileException, subprocess.SubprocessError)
    def read(args):
        return subprocess.check_output(args, stderr=subprocess.DEVNULL, timeout=3)

    try:
        nodes = plistlib.loads(read([*query, '-a']))
        if isinstance(nodes, dict):
            nodes = [nodes]
        if isinstance(nodes, list) and nodes and all(isinstance(n, dict) for n in nodes):
            devices = [n for n in nodes if 'idVendor' in n or 'USB Product Name' in n]
            if devices:
                return sum(str(n.get('idVendor')).lower() in ('4184', '0x1050') or
                           'yubikey' in str(n.get('USB Product Name', '')).lower() for n in devices)
    except errors:
        pass
    try:
        raw = read([*query, '-w', '0'])
        vendors = re.findall(rb'"idVendor"\s*=\s*(0x[0-9a-f]+|[0-9]+)', raw, re.I)
        if vendors:
            return sum(value.lower() in (b'4184', b'0x1050') for value in vendors)
    except errors:
        pass
    # Independent USB inventory for systems where IORegistry returns no usable data.
    raw = read(['/usr/sbin/system_profiler', 'SPUSBDataType', '-json', '-detailLevel', 'full'])
    pending = list(json.loads(raw)['SPUSBDataType'])
    count = 0
    while pending:
        item = pending.pop()
        pending.extend(item.get('_items', []))
        if str(item.get('vendor_id', '')).lower().startswith('0x1050') or 'yubikey' in str(item.get('_name', '')).lower():
            count += 1
    return count


def device_status():
    """Detect USB presence independently of the resident SSH credential list."""
    try:
        if sys.platform == 'darwin':
            count = _mac_inventory()
        else:
            usb = Path('/sys/bus/usb/devices')
            if not usb.is_dir():
                return tr('USB status unavailable', 'USB-Status unbekannt')
            count = sum(path.read_text().strip().lower() == '1050' for path in usb.glob('*/idVendor'))
        if count == 1:
            return tr('YubiKey connected · USB', 'YubiKey verbunden · USB')
        return tr(f'{count} YubiKeys · connect only one', f'{count} YubiKeys · nur einen einstecken') if count else tr('No USB YubiKey detected', 'Kein YubiKey über USB erkannt')
    except (OSError, ValueError, KeyError, AttributeError, TypeError, subprocess.SubprocessError):
        return tr('USB check unavailable · You can still select an SSH handle', 'USB-Abfrage fehlgeschlagen · SSH-Auswahl weiterhin möglich')


@contextlib.contextmanager
def touch_panel(operation):
    # AskPass owns input and the alternate screen. Keep the underlying terminal
    # on this step when it closes, without a second event loop reading the PIN.
    if not sys.stderr.isatty():
        yield
        return
    fd = sys.stderr.fileno()
    saved = termios.tcgetattr(fd)
    quiet = saved.copy()
    quiet[3] &= ~(termios.ECHO | termios.ECHONL)
    termios.tcsetattr(fd, termios.TCSAFLUSH, quiet)
    try:
        rows = min(200, os.get_terminal_size(fd).lines)
        print('\n' * rows + '\033[H\033[1;96m  ✦  CELESTIA NOVA   /   YubiKey\033[0m\n'
              '\033[35m  ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━\033[0m\n'
              f'  {operation}\n\n'
              + tr('  Touch the YubiKey when it flashes.\n'
                   '  Enter the FIDO2 PIN only in the masked dialog.\n'
                   '  A separate SSH passphrase protects the local file.\n\n'
                   '  Waiting for OpenSSH · up to 120 seconds',
              '  Berühre den YubiKey, wenn er blinkt.\n'
              '  Die FIDO2-PIN nur im maskierten Dialog eingeben.\n'
              '  Eine SSH-Passphrase schützt die lokale Datei.\n\n'
              '  Warte auf OpenSSH · maximal 120 Sekunden'),
              file=sys.stderr, flush=True)
        yield
    finally:
        termios.tcsetattr(fd, termios.TCSAFLUSH, saved)
        print('\033[H\033[J', end='', file=sys.stderr, flush=True)


def key_error(stderr):
    # Never echo external text (user names, paths, terminal escapes).
    error = stderr.lower()
    if b'pin blocked' in error or b'pin_blocked' in error:
        return tr('FIDO2 PIN blocked. Stop and check Yubico Authenticator.', 'FIDO2-PIN gesperrt. Keine weiteren Versuche. Status im Yubico Authenticator prüfen.')
    if b'incorrect pin' in error or b'invalid pin' in error or b'pin_invalid' in error:
        return tr('FIDO2 PIN rejected. Do not guess. PIV and OpenPGP use separate PINs.', 'FIDO2-PIN abgelehnt. PIN nicht raten. PIV und OpenPGP haben eigene PINs.')
    if b'no resident' in error or b'no credentials' in error:
        return tr('No resident SSH key found. Choose an existing local handle or create a new SSH key.', 'Kein residenter SSH-Schlüssel gefunden. Vorhandenen lokalen Handle wählen oder neuen SSH-Schlüssel anlegen.')
    if b'device not found' in error or b'failure -4' in error:
        return (tr('OpenSSH reported device not found (−4). USB and FIDO2 are separate checks. Connect one key directly and check FIDO2 in Yubico Authenticator. Import requires an existing resident SSH key.', 'OpenSSH meldet „device not found“ (−4). USB und FIDO2 sind getrennte Prüfungen. '
                'Nur einen Key direkt anschließen und FIDO2 im Yubico Authenticator prüfen. '
                'Für den Import muss schon ein residenter SSH-Schlüssel existieren.'))
    if b'not supported' in error or b'unknown key type' in error or b'provider not found' in error:
        return tr('OpenSSH or the device lacks this feature. Check FIDO2 support.', 'OpenSSH oder Gerät unterstützt diese FIDO2-Funktion nicht. OpenSSH mit FIDO-Unterstützung prüfen.')
    return tr('OpenSSH cancelled or failed. Check FIDO2 and touch the key when it flashes. Check existing keys before creating another one.', 'OpenSSH abgebrochen oder fehlgeschlagen. Prüfe FIDO2 und Berührung. Vor erneutem Anlegen vorhandene Schlüssel prüfen.')


class Wizard:
    def __init__(self, binary, cancelled):
        self.binary = binary
        self.cancelled = cancelled
        self.stage = 1
        self.total = 7
        self.title = tr('Check plan', 'Plan prüfen')
        self.notes = []

    def step(self, stage, title, total=7):
        self.stage, self.title, self.total = stage, title, total

    def model(self, text):
        stages = ['Plan', 'YubiKey', 'Host', 'Server', 'VPN', 'SSH', 'Install'] if self.total == 7 else []
        return dict(kind='form', title=self.title, stages=stages, stage=self.stage,
                    subtitle=tr(f'Celestia Nova   /   Step {self.stage} of {self.total}', f'Celestia Nova   /   Schritt {self.stage} von {self.total}'),
                    percent=100 * (self.stage - 1) // self.total, notice=text,
                    stats=tr('Ctrl + ↑↓  Scroll details     Esc  Back', 'Strg + ↑↓  Details lesen     Esc  Zurück'))

    def show(self, text, items, **extra):
        model = self.model(text)
        model.update(items=items, **extra)
        result = subprocess.run([self.binary, '--form'], input=json.dumps(model).encode(),
                                stdout=subprocess.PIPE, check=True)
        return json.loads(result.stdout)

    def choose(self, text, choices):
        items = [dict(id=key, label=label) for key, label in choices]
        reply = self.show(text, items + [dict(id='cancel', label=tr('Cancel', 'Abbrechen'))])
        if reply['id'] not in dict(choices):
            raise self.cancelled
        return reply['id']

    def field(self, label, value='', text=''):
        reply = self.show(text, [dict(id='value', label=label, type='input', value=value, submit=True),
                                 dict(id='next', label=tr('Next', 'Weiter')), dict(id='cancel', label=tr('Back', 'Zurück'))])
        if reply['id'] not in ('next', 'value'):
            raise self.cancelled
        return reply['values']['value'].strip()

    def confirm(self, question):
        text = '\n'.join([question, '', *self.notes])
        self.notes.clear()
        reply = self.show(text, [dict(id='cancel', label=tr('Cancel', 'Abbrechen')), dict(id='confirm', label=tr('Confirm', 'Bestätigen'))])
        if reply['id'] != 'confirm':
            raise self.cancelled

    def finish(self, text, error=False):
        self.show(text, [dict(id='back', label=tr('Back to Plan', 'Zurück zum Plan'))], severity=3 if error else 1,
                  percent=100 * (self.stage-1) // self.total if error else 100)

    @contextlib.contextmanager
    def busy(self, text, **progress):
        model = self.model(text)
        model.update(kind="message", **progress, stats=tr('Closing the status panel does not stop the operation.', 'Der Vorgang läuft auch bei geschlossener Anzeige weiter.'))
        with subprocess.Popen([self.binary, '--busy'], stdin=subprocess.PIPE, stdout=subprocess.PIPE) as view:
            try:
                view.stdin.write(json.dumps(model).encode() + b'\n')
                view.stdin.flush()
                history = [text]
                def update(label, subtitle, percent):
                    history.append(label)
                    del history[:-40]
                    frame = dict(notice='\n'.join(history), subtitle=subtitle, percent=percent)
                    try:
                        view.stdin.write(json.dumps(frame).encode()+b'\n')
                        view.stdin.flush()
                    except (BrokenPipeError, OSError):
                        pass  # Esc hides progress without interrupting the job.
                yield update
            finally:
                with contextlib.suppress(BrokenPipeError):
                    view.stdin.close()
                view.wait()


BUILD_LABELS = {
    'starting': ('Starting BuildKit','BuildKit starten'),
    'context': ('Loading build context','Build-Kontext laden'),
    'base': ('Loading base image','Basisimage laden'),
    'packages': ('Installing packages','Pakete installieren'),
    'npm': ('Installing Node dependencies','Node-Abhängigkeiten installieren'),
    'foundation': ('Building Nova Web Foundation','Nova Web Foundation bauen'),
    'astro': ('Building the Astro site','Astro-Website bauen'),
    'fetch': ('Fetching Rust dependencies','Rust-Abhängigkeiten laden'),
    'native': ('Building Celestia','Celestia bauen'),
    'configure': ('Configuring CMake','CMake konfigurieren'),
    'cpp': ('Compiling C/C++','C/C++ kompilieren'),
    'rust': ('Compiling Rust','Rust kompilieren'),
    'link': ('Linking','Linken'),
    'workdir': ('Setting working directory','Arbeitsordner festlegen'),
    'run': ('Running build command','Build-Befehl ausführen'),
    'copy': ('Copying files','Dateien kopieren'),
    'cached': ('Using cached layer','Layer aus Cache'),
    'export': ('Exporting image','Image exportieren'),
    'done': ('Step finished','Schritt abgeschlossen'),
    'complete': ('Image built','Image fertig'),
    'error': ('Build error','Build-Fehler'),
}


def image_status(line, image, log):
    match=re.fullmatch(rb'NOVA_BUILD ([a-z]{1,12}) (\d{1,5}) (\d{1,6}) (\d{1,6}) (\d{1,6}) (\d{1,6})',line)
    if not match or not image:
        return
    kind=match[1].decode('ascii')
    vertex,current,total,elapsed,quiet=map(int,match.groups()[1:])
    if kind not in BUILD_LABELS or current>total or quiet>elapsed:
        return
    if log and (kind in ('complete','error') or quiet>=60):
        log.record('image',name=image,activity=kind,step=vertex,elapsed=elapsed,quiet=quiet)
    parts=[image, f'{elapsed//60:02}:{elapsed%60:02}']
    if vertex:
        parts.append(f'#{vertex}')
    parts.append(tr(*BUILD_LABELS[kind]))
    if total:
        parts.append(f'{current}/{total}')
    if quiet>=10:
        parts.append(tr(f'No output for {quiet}s',f'Seit {quiet}s keine Ausgabe'))
    return '  ·  '.join(parts)


def installation(wizard, stream, log=None):
    """Only take over the terminal after SSH has authenticated and received the plan."""
    import owner_receiver as receiver
    stages = {'host-check', 'receive', 'settings', 'docker-start', 'dashboard', 'publish'}
    stages.update({'ssh-connect','postgres-repo','ubuntu-install','buildx','image-check'})
    stages.update('source-'+name for name in receiver.ORDER)
    stages.update('bridge-'+name for name in receiver.BRIDGES)
    phases = ['Ubuntu', 'Images', tr('Databases', 'Datenbanken'), tr('Services', 'Dienste'), tr('Verify', 'Prüfung')]
    fixed = {b'Ubuntu packages and private bridges': (1, tr('Ubuntu packages and private networks', 'Ubuntu-Pakete und private Netze')),
             b'Initializing KeyForge and private Fleet roles': (2, tr('Initialize KeyForge and Fleet', 'KeyForge und Fleet einrichten')),
             b'Provisioning databases': (3, tr('Provision databases', 'Datenbanken einrichten')),
             b'Checking provider placement': (5, tr('Check providers and services', 'Provider und Dienste prüfen'))}
    actions = {b'Reusing': (2, tr('Resume · verified image','Fortsetzen · geprüftes Image')), b'Pulling': (2, tr('Pull image', 'Image laden')), b'Building': (2, tr('Build image', 'Image bauen')), b'Starting': (4, tr('Start service', 'Dienst starten'))}
    with contextlib.ExitStack() as active:
        update = None
        hidden = False
        image = None
        for raw in stream:
            line = raw.rstrip(b'\r\n')
            if line.startswith(b'NOVA_BUILD '):
                label = image_status(line, image, log)
                if not label:
                    continue
                stage = 2
            elif line.startswith(b'NOVA_'):
                if log:
                    diagnostic(log,line,stages,receiver)
                continue
            elif line in fixed:
                image = None
                if log:
                    log.stage(line.decode('ascii').lower().replace(' ','-'))
                stage, label = fixed[line]
            else:
                match = re.fullmatch(rb'(Pulling|Building|Starting|Reusing) ([a-z0-9-]{1,80})', line)
                if not match:
                    continue
                if log and match[2].decode('ascii') in (*receiver.ORDER,'owner'):
                    log.stage('-'.join(x.decode('ascii') for x in match.groups()))
                name = match[2].decode('ascii')
                image = name if match[1]==b'Building' and name in (*receiver.ORDER,'owner') else None
                stage, action = actions[match[1]]
                label = action + '   /   ' + match[2].decode('ascii')
            if hidden:
                continue
            subtitle = f"SSH   /   {stage} · {phases[stage-1]}"
            percent = (stage-1)*100//len(phases)
            try:
                if update is None:
                    update = active.enter_context(wizard.busy(label, terminal=True,
                        percent=percent, subtitle=subtitle))
                else:
                    update(label, subtitle, percent)
            except (OSError, subprocess.SubprocessError):
                hidden = True


def migration_status(fields, receiver):
    if (len(fields)==4 and fields[0]=='NOVA_MIGRATION' and fields[1] in receiver.MIGRATION_PHASES
          and re.fullmatch(r'-|[0-9]{4}_[0-9]{2}_[0-9]{2}_[0-9]{6}',fields[2])
          and re.fullmatch(r'-|[A-Z0-9]{5}',fields[3])):
        return dict(phase=fields[1],revision=fields[2],sqlstate=fields[3])


def diagnostic(log, line, stages, receiver):
    # The remote stream is untrusted. Only record known codes and bounded numbers.
    fields = line.decode('ascii',errors='replace').split()
    if len(fields)==2 and fields[0]=='NOVA_STAGE' and fields[1] in stages:
        log.stage(fields[1])
    elif migration := migration_status(fields, receiver):
        log.record('migration',**migration)
    elif (len(fields)==4 and fields[0]=='NOVA_FAIL' and fields[1] in receiver.OPS | {'other'}
          and re.fullmatch(r'-?[0-9]{1,3}',fields[2]) and fields[3] in receiver.REASONS):
        log.failed(f'{fields[1]} exit={fields[2]} category={fields[3]}')
    elif (len(fields)==3 and fields[0]=='NOVA_STOP' and re.fullmatch(r'[0-9]{1,5}',fields[1])
          and fields[2] in receiver.REASONS):
        log.record('receiver-stop',line=fields[1],category=fields[2])
        log.failed(f'{fields[2]} at owner_receiver.py:{fields[1]}')
