"""Simulate OpenSSH's private askpass pipe and controlling terminal, without hardware."""
import fcntl
import os
import pty
import select
import struct
import subprocess
import sys
import termios
import time


def check(binary):
    child = """
import os, fcntl, sys, termios, subprocess
fcntl.ioctl(0, termios.TIOCSCTTY, 0)
def ask(prompt):
    return subprocess.run([sys.argv[1], prompt], stdin=subprocess.DEVNULL,
                          # The wizard can inherit a terminal on stderr without /dev/tty.
                          start_new_session=(prompt == "--piv-pin"),
                          stdout=subprocess.PIPE, timeout=20)
unknown = ask("Password:")
assert unknown.returncode and not unknown.stdout
pin = ask("Enter PIN for authenticator: ")
assert pin.returncode == 0 and pin.stdout == b'563928\\n'
piv = ask("--piv-pin")
assert piv.returncode == 0 and piv.stdout == b'786512\\n'
"""
    master, slave = pty.openpty()
    fcntl.ioctl(slave, termios.TIOCSWINSZ, struct.pack('HHHH', 28, 110, 0, 0))
    proc = subprocess.Popen([sys.executable, '-I', '-c', child, binary], stdin=slave, stdout=slave,
                            stderr=slave, start_new_session=True, env={**os.environ, 'TERM':'xterm-256color'})
    display = bytearray()

    def until(marker):
        deadline = time.monotonic() + 15
        while marker not in display:
            assert time.monotonic() < deadline and proc.poll() is None, 'AskPass failed to render'
            if select.select([master], [], [], .2)[0]:
                display.extend(os.read(master, 16384))

    try:
        until(b'OpenPGP')
        assert b'FIDO2 PIN' in display and b'PIV' in display
        os.write(master, b'563928')
        until('•'.encode())
        os.write(master, b'\r')
        until(b'PIV smart card PIN')
        os.write(master, b'786512\r')
        assert proc.wait(timeout=10) == 0
        while select.select([master], [], [], 0)[0]:
            display.extend(os.read(master, 16384))
        assert b'563928' not in display and b'786512' not in display
    finally:
        if proc.poll() is None:
            proc.kill()
        proc.wait()
        os.close(master)
        os.close(slave)


if __name__ == '__main__':
    check(sys.argv[1])
