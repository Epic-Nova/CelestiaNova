"""Non-root container entrypoint. Resolve KeyForge references only at runtime."""
import json
import os
from pathlib import Path
import signal
import stat
import subprocess
import sys
import tempfile
import time

NOVA = '/opt/celestianova/bin/CelestiaNova'
CREDENTIALS = Path('/run/credentials')


def value(ref):
    if not ref.startswith('keyforge://'):
        if not ref.startswith('/opt/contentforge/') or not Path(ref).is_file():
            raise ValueError
        return ref
    # Match the Linux KeyForge credential layout. Mount only the files for this service.
    name = ref.removeprefix('keyforge://').replace('/', '-')
    path = CREDENTIALS/('keyforge_' + name)
    info = path.lstat()
    if (name.startswith('pki-') or path.resolve(strict=True) != path or not stat.S_ISREG(info.st_mode)
            or info.st_uid != os.geteuid() or info.st_mode & 0o077 or info.st_size > 65536):
        raise ValueError
    secret = path.read_text().rstrip('\r\n')
    if not secret or any(c in secret for c in '\0\n\r'):
        raise ValueError
    return secret


def run(settings):
    extension = settings['extension']
    binary, args = settings['binary'], settings['args']
    env = dict(os.environ)
    env.update({k:value(v) for k,v in settings['env'].items()})
    command = [NOVA, '--service-mode', '--load-extension', extension]
    with tempfile.TemporaryDirectory(dir='/tmp') as tmp:
        env.update(CELESTIA_RUNTIME_ROOT=tmp, CELESTIA_LOG_DIRECTORY=tmp + '/logs',
                   HOME=tmp, CREDENTIALS_DIRECTORY=str(CREDENTIALS),
                   CELESTIA_SERVICE_NAME=settings['name'])
        status = Path(tmp)/'status.json'
        command.extend(['--status-file', str(status)])
        if binary == 'Built-in':
            os.execve(NOVA, command + args, env)
        env.update(CELESTIA_SERVICE_BINARY=binary, CELESTIA_SERVICE_ARGUMENTS=json.dumps(args))
        children = []
        stopping = False

        def stop(*_):
            nonlocal stopping
            stopping = True

        signal.signal(signal.SIGTERM, stop)
        signal.signal(signal.SIGINT, stop)
        try:
            nova = subprocess.Popen(command, env=env)
            children.append(nova)
            until = time.monotonic() + 90
            while not status.exists():
                if stopping or nova.poll() is not None or time.monotonic() > until:
                    return 1
                time.sleep(0.1)
            managed = json.loads(status.read_bytes())['managed']
            if not managed['running'] or managed['requested'] != [extension]:
                return 1
            children.append(subprocess.Popen([binary, *args], env=env, cwd=str(Path(binary).parent)))
            while not stopping:
                for child in children:
                    if child.poll() is not None:
                        return child.returncode
                time.sleep(0.2)
            return 0
        finally:
            for child in reversed(children):
                child.terminate()
            for child in children:
                try:
                    child.wait(timeout=4)
                except subprocess.TimeoutExpired:
                    child.kill()
                    child.wait()


def main():
    settings = json.loads(Path('/opt/service/service.json').read_bytes())
    if sys.argv[1:] == ['--check']:
        with tempfile.TemporaryDirectory(dir='/tmp') as tmp:
            return subprocess.call([NOVA, '--describe-parameters', settings['extension'], '--json'],
                                   env=dict(os.environ, CELESTIA_LOG_DIRECTORY=tmp),
                                   stdout=subprocess.DEVNULL)
    if len(sys.argv) != 1:
        return 2
    return run(settings)


if __name__ == '__main__':
    try:
        raise SystemExit(main())
    except Exception:
        raise SystemExit('Service runtime unavailable. Check mounted credentials and package files.') from None
