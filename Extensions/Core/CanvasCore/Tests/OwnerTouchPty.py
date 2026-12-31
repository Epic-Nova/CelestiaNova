"""Exercise the installed wizard with a fake keygen. No hardware or network access."""
import fcntl
import os
from pathlib import Path
import pty
import select
import struct
import subprocess
import sys
import tempfile
import termios
import time


def check(prefix):
    scripts = prefix / 'Extensions/Orchestrators/CoreOrchestrator/Content/InfrastructureBoot/scripts'
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp).resolve()
        fake = root / 'ssh-keygen'
        fake.write_text("""#!/bin/sh
touch_marker=./called
: > "$touch_marker"
echo "hidden diagnostic" >&2
extra=$("$SSH_ASKPASS" "Password:") && exit 1
answer=$("$SSH_ASKPASS" "Enter PIN for authenticator: ") || exit 1
[ "$answer" = 563928 ] || exit 1
extra=$("$SSH_ASKPASS" "Enter PIN for authenticator: ") && exit 1
echo 'Provider "internal" returned failure -4' >&2
exit 1
""")
        fake.chmod(0o700)
        child = """
import fcntl, os, sys, termios
from pathlib import Path
fcntl.ioctl(0, termios.TIOCSCTTY, 0)
sys.path.insert(0,sys.argv[1])
import owner_launcher as app
app.owner_canvas.device_status = lambda: 'YubiKey connected'
app.owner.bootstrap.read_slot_9a = lambda: (b'cert', ':'.join(f'{i:02X}' for i in range(32)))
def reject(slot, *, trace):
    trace('usage')
    raise app.owner.bootstrap.Invalid('Cannot sign with this certificate.')
app.owner.bootstrap.piv_certificate = reject
app.ui = app.owner_canvas.Wizard(app.owner.bootstrap.canvas_tool(), app.Cancelled)
try:
    app.choose_identity(Path(sys.argv[2]), {})
except app.Cancelled:
    sys.exit(0)
sys.exit(1)
"""
        master, slave = pty.openpty()
        fcntl.ioctl(slave, termios.TIOCSWINSZ, struct.pack('HHHH', 32, 132, 0, 0))
        env = dict(os.environ, PATH=str(root), TERM='xterm-256color', CELESTIA_UI_LANGUAGE='en', CELESTIA_OWNER_CANVAS='1')
        original = termios.tcgetattr(slave)
        proc = subprocess.Popen([sys.executable, '-I', '-B', '-c', child, scripts, root],
                                stdin=slave, stdout=slave, stderr=slave, start_new_session=True, env=env)
        output = bytearray()

        def wait_for(*labels):
            end = time.monotonic() + 15
            while not all(label.encode() in output for label in labels):
                assert proc.poll() is None and time.monotonic() < end, labels
                if select.select([master], [], [], .1)[0]:
                    output.extend(os.read(master, 16384))

        try:
            wait_for('Import', 'YubiKey')
            os.write(master, b'\r')
            wait_for('SHA-256', '00:01:02:03:04:05:06:07', '18:19:1A:1B:1C:1D:1E:1F')
            os.write(master, b'\x1b[B\r')
            wait_for('Cannot sign', 'Back to YubiKey')
            assert b'PIV smart card PIN' not in output.split(b'SHA-256')[-1]
            output.clear()
            os.write(master, b'\r')
            wait_for('Import', 'YubiKey')
            os.write(master, b'\x1b[B\r')
            wait_for('Smartcard', 'FIDO2 PIN')
            assert not list(root.rglob('called'))
            os.write(master, b'\x1b')
            wait_for('cancelled')
            assert not list(root.rglob('called'))
            output.clear()
            os.write(master, b'\x1b[B\r')
            wait_for('Smartcard', 'FIDO2 PIN')
            os.write(master, b'563928\r')
            wait_for('Waiting for OpenSSH', 'device', '−4')
            assert len(list(root.rglob('called'))) == 1
            report = root / 'yubikey.log'
            assert report.stat().st_mode & 0o777 == 0o600
            log = report.read_text()
            for item in ('pin-dialog exit=2 result=cancelled', 'pin-dialog exit=0 result=submitted',
                         'ssh-keygen-finished exit=1', 'provider-code=-4', 'askpass-delivered', 'askpass-no-answer'):
                assert item in log, item
            for forbidden in ('563928', 'hidden diagnostic', str(root), 'session-'):
                assert forbidden not in log
            assert b'563928' not in output and b'hidden diagnostic' not in output
            os.write(master, b'\x1b')
            assert proc.wait(timeout=10) == 0
            assert termios.tcgetattr(slave) == original
        finally:
            if proc.poll() is None:
                proc.kill()
            proc.wait()
            os.close(slave)
            os.close(master)


if __name__ == '__main__':
    check(Path(sys.argv[1]).resolve())
