"""Private, bounded YubiKey support log. Never serialize process output or arguments."""
from datetime import datetime, timezone
import os
import re
import stat
import time

HEADER = b'Celestia Nova YubiKey diagnostics v1\n'
PIN_RESULT = {0: 'submitted', 2: 'cancelled', 10: 'invalid-output-pipe', 11: 'core-limit',
              12: 'tty-unavailable', 13: 'invalid-input', 14: 'write-failed', 15: 'canvas-failed'}
# Match only known messages. Even a single raw error line can include a
# filename, user ID, public key, serial number or escape sequence.
SIGNALS = {
    'provider-error': (b'provider "internal" returned failure',),
    'device-not-found': (b'device not found', b'failure -4'),
    'no-resident-keys': (b'no resident', b'no credentials', b'no_credentials'),
    'pin-invalid': (b'incorrect pin', b'invalid pin', b'pin_invalid', b'pin invalid'),
    'pin-required': (b'pin required', b'pin_required'),
    'pin-blocked': (b'pin blocked', b'pin_blocked', b'pin_auth_blocked', b'pin auth blocked'),
    'touch-requested': (b'confirm user presence', b'touch your authenticator'),
    'unsupported': (b'not supported', b'unsupported', b'unknown key type'),
    'helper-unavailable': (b'ssh_askpass: exec', b'could not exec', b'no such file or directory'),
    'permission-denied': (b'permission denied', b'operation not permitted'),
    'provider-unavailable': (b'provider not found', b'not an openssh fido library'),
    'resident-load-failed': (b'unable to load resident',),
    'key-save-failed': (b'failed to save', b'saving key', b'already exists'),
    'communication-error': (b'communication error', b'broken pipe'),
    'timeout': (b'timeout', b'timed out'),
}
for marker in ('invalid-output', 'core-limit', 'unsupported-pin-prompt', 'missing-input-pipe',
               'no-answer', 'delivered', 'write-failed', 'passphrase-requested', 'unknown-prompt'):
    SIGNALS['askpass-' + marker] = (b'nova-askpass:' + marker.encode(),)


def classify(stderr):
    data = (stderr or b'').lower()
    tags = [name for name, patterns in SIGNALS.items() if any(pattern in data for pattern in patterns)]
    provider = re.search(rb'provider "internal" returned failure (-?[0-9]{1,3})\b', data)
    if provider:
        tags.append('provider-code=' + provider[1].decode('ascii'))
    return ','.join(tags) or ('unclassified' if data else 'no-output')


class Diagnostics:
    header = HEADER
    filename = 'yubikey.log'

    def __init__(self, workspace):
        self.path = workspace / self.filename
        self.start = time.monotonic()
        self.available = True
        self.record('wizard-open', os_name=os.uname().sysname, arch=os.uname().machine,
                    release=os.uname().release, tty=int(os.isatty(2)))

    def record(self, event, **fields):
        """Call with fixed identifiers and numeric metadata only. Failures never stop setup."""
        if not self.available:
            return
        try:
            now = datetime.now(timezone.utc).isoformat(timespec='seconds')
            elapsed = int((time.monotonic() - self.start) * 1000)
            details = ' '.join(f'{key}={value}' for key, value in fields.items())
            line = f'{now} +{elapsed}ms {event} {details}\n'.encode('ascii')
            with os.fdopen(os.open(self.path, os.O_APPEND | os.O_CREAT | os.O_RDWR |
                                   os.O_NOFOLLOW | os.O_NONBLOCK, 0o600), 'a+b', buffering=0) as log:
                info = os.fstat(log.fileno())
                if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or
                        info.st_nlink != 1 or info.st_mode & 0o077):
                    self.available = False
                    return
                if info.st_size and os.pread(log.fileno(), len(self.header), 0) != self.header:
                    self.available = False
                    return
                if info.st_size + len(line) > 65536:
                    log.truncate(0)
                    log.write(self.header)
                elif not info.st_size:
                    log.write(self.header)
                log.write(line)
        except (OSError, ValueError):
            self.available = False


class InstallDiagnostics(Diagnostics):
    filename = 'install.log'
    header = b'Celestia Nova installation diagnostics v1\n'
    last = 'local-preflight'
    failure = ''

    def stage(self, name):
        self.last = name
        self.record('stage', name=name)

    def failed(self, reason):
        if not self.failure:
            self.failure = reason
            self.record('failure', stage=self.last, reason=reason)
