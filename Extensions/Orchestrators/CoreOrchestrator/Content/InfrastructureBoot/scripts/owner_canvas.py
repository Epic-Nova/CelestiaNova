"""Non-secret dialog models for the native Plan installer."""
import contextlib
import json
from pathlib import Path
import plistlib
import subprocess
import sys


def device_status():
    """USB inventory only. Never display device identifiers or infer SSH enrollment."""
    try:
        if sys.platform == 'darwin':
            raw = subprocess.check_output(['/usr/sbin/ioreg', '-a', '-p', 'IOUSB', '-l'],
                                          stderr=subprocess.DEVNULL, timeout=4)
            pending = list(plistlib.loads(raw))
            products = []
            while pending:
                node = pending.pop()
                pending.extend(node.get('IORegistryEntryChildren', []))
                products.append(str(node.get('USB Product Name') or node.get('IORegistryEntryName', '')))
        else:
            usb = Path('/sys/bus/usb/devices')
            if not usb.is_dir():
                return 'USB-Status unbekannt'
            products = [path.read_text() for path in usb.glob('*/product')]
        count = sum('yubikey' in name.lower() for name in products)
        if count == 1:
            return 'YubiKey verbunden · USB'
        return f'{count} YubiKeys · nur einen einstecken' if count else 'Kein YubiKey über USB erkannt'
    except (OSError, ValueError, AttributeError, TypeError, plistlib.InvalidFileException, subprocess.SubprocessError):
        return 'USB-Status unbekannt'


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
    import re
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
