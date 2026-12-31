"""Non-secret dialog models for the native Plan installer."""
import contextlib
import os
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
                return 'USB-Status unbekannt'
            count = sum(path.read_text().strip().lower() == '1050' for path in usb.glob('*/idVendor'))
        if count == 1:
            return 'YubiKey verbunden · USB'
        return f'{count} YubiKeys · nur einen einstecken' if count else 'Kein YubiKey über USB erkannt'
    except (OSError, ValueError, KeyError, AttributeError, TypeError, subprocess.SubprocessError):
        return 'USB-Abfrage fehlgeschlagen · SSH-Auswahl weiterhin möglich'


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
              '  Berühre den YubiKey, wenn er blinkt.\n'
              '  Die FIDO2-PIN nur im maskierten Dialog eingeben.\n'
              '  Eine SSH-Passphrase schützt die lokale Datei.\n\n'
              '  Warte auf OpenSSH · maximal 120 Sekunden',
              file=sys.stderr, flush=True)
        yield
    finally:
        termios.tcsetattr(fd, termios.TCSAFLUSH, saved)
        print('\033[H\033[J', end='', file=sys.stderr, flush=True)


def key_error(stderr):
    # Never echo external text (user names, paths, terminal escapes).
    error = stderr.lower()
    if b'pin blocked' in error or b'pin_blocked' in error:
        return 'FIDO2-PIN gesperrt. Keine weiteren Versuche. Status im Yubico Authenticator prüfen.'
    if b'incorrect pin' in error or b'invalid pin' in error or b'pin_invalid' in error:
        return 'FIDO2-PIN abgelehnt. PIN nicht raten. PIV und OpenPGP haben eigene PINs.'
    if b'no resident' in error or b'no credentials' in error:
        return 'Kein residenter SSH-Schlüssel gefunden. Vorhandenen lokalen Handle wählen oder neuen SSH-Schlüssel anlegen.'
    if b'device not found' in error or b'failure -4' in error:
        return ('OpenSSH meldet „device not found“ (−4). USB und FIDO2 sind getrennte Prüfungen. '
                'Nur einen Key direkt anschließen und FIDO2 im Yubico Authenticator prüfen. '
                'Für den Import muss schon ein residenter SSH-Schlüssel existieren.')
    if b'not supported' in error or b'unknown key type' in error or b'provider not found' in error:
        return 'OpenSSH oder Gerät unterstützt diese FIDO2-Funktion nicht. OpenSSH mit FIDO-Unterstützung prüfen.'
    return 'OpenSSH abgebrochen oder fehlgeschlagen. Prüfe FIDO2 und Berührung. Vor erneutem Anlegen vorhandene Schlüssel prüfen.'


class Wizard:
    def __init__(self, binary, cancelled):
        self.binary = binary
        self.cancelled = cancelled
        self.stage = 1
        self.total = 7
        self.title = 'Plan prüfen'
        self.notes = []

    def step(self, stage, title, total=7):
        self.stage, self.title, self.total = stage, title, total

    def model(self, text):
        stages = ['Plan', 'YubiKey', 'Host', 'Server', 'VPN', 'SSH', 'Install'] if self.total == 7 else []
        return dict(kind='form', title=self.title, stages=stages, stage=self.stage,
                    subtitle=f'Celestia Nova   /   Schritt {self.stage} von {self.total}',
                    percent=100 * (self.stage - 1) // self.total, notice=text,
                    stats='Strg + ↑↓  Details lesen     Esc  Zurück')

    def show(self, text, items, **extra):
        model = self.model(text)
        model.update(items=items, **extra)
        result = subprocess.run([self.binary, '--form'], input=json.dumps(model).encode(),
                                stdout=subprocess.PIPE, check=True)
        return json.loads(result.stdout)

    def choose(self, text, choices):
        items = [dict(id=key, label=label) for key, label in choices]
        reply = self.show(text, items + [dict(id='cancel', label='Abbrechen')])
        if reply['id'] not in dict(choices):
            raise self.cancelled
        return reply['id']

    def field(self, label, value='', text=''):
        reply = self.show(text, [dict(id='value', label=label, type='input', value=value, submit=True),
                                 dict(id='next', label='Weiter'), dict(id='cancel', label='Zurück')])
        if reply['id'] not in ('next', 'value'):
            raise self.cancelled
        return reply['values']['value'].strip()

    def confirm(self, question):
        text = '\n'.join([question, '', *self.notes])
        self.notes.clear()
        reply = self.show(text, [dict(id='cancel', label='Abbrechen'), dict(id='confirm', label='Bestätigen')])
        if reply['id'] != 'confirm':
            raise self.cancelled

    def finish(self, text, error=False):
        self.show(text, [dict(id='back', label='Zurück zum Plan')], severity=3 if error else 1,
                  percent=100 * (self.stage-1) // self.total if error else 100)

    @contextlib.contextmanager
    def busy(self, text, **progress):
        model = self.model(text)
        model.update(kind="message", **progress, stats='Der Vorgang läuft auch bei geschlossener Anzeige weiter.')
        with subprocess.Popen([self.binary, '--busy'], stdin=subprocess.PIPE, stdout=subprocess.PIPE) as view:
            try:
                view.stdin.write(json.dumps(model).encode() + b'\n')
                view.stdin.flush()
                yield
            finally:
                view.stdin.close()
                view.wait()


def installation(wizard, stream):
    """Only take over the terminal after SSH has authenticated and received the plan."""
    phases = ['Ubuntu', 'Images', 'Datenbanken', 'Dienste', 'Prüfung']
    fixed = {b'Ubuntu packages and private bridges': (1, 'Ubuntu-Pakete und private Netze'),
             b'Provisioning databases': (3, 'Datenbanken einrichten'),
             b'Checking provider placement': (5, 'Provider und Dienste prüfen')}
    actions = {b'Pulling': (2, 'Image laden'), b'Building': (2, 'Image bauen'), b'Starting': (4, 'Dienst starten')}
    with contextlib.ExitStack() as active:
        for raw in stream:
            line = raw.rstrip(b'\r\n')
            if line in fixed:
                stage, label = fixed[line]
            else:
                match = re.fullmatch(rb'(Pulling|Building|Starting) ([a-z0-9-]{1,80})', line)
                if not match:
                    continue
                stage, action = actions[match[1]]
                label = action + '   /   ' + match[2].decode('ascii')
            try:
                active.close()
                active.enter_context(wizard.busy(label, stages=phases, stage=stage,
                                                 percent=(stage-1)*100//len(phases),
                                                 subtitle='Installation   /   Phase ' + str(stage) + ' von 5'))
            except (OSError, subprocess.SubprocessError):
                # An unavailable display must not interrupt a remote installation.
                print(label, file=sys.stderr)
