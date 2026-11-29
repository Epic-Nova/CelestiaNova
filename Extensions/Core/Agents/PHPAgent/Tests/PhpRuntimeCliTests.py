"""Run the PHPAgent CLI against isolated stand-ins for apt, sudo and PHP."""

import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile


FIXTURE = r'''#!/usr/bin/python3
import json
import os
from pathlib import Path
import sys

tool = Path(sys.argv[0]).name
args = sys.argv[1:]
state = Path(os.environ["PHP_FIXTURE_PACKAGE"])
if tool == "sudo":
    assert args[:2] == ["-n", "apt-get"]
    apt = str(Path(sys.argv[0]).with_name("apt-get"))
    os.execv(apt, [apt, *args[2:]])
elif tool == "dpkg-query":
    assert args == ["-W", "-f=${db:Status-Status}", "--", "php-cli"]
    if state.exists():
        print("installed", end="")
    else:
        sys.exit(1)
elif tool == "apt-get":
    assert len(args) == 3 and args[1:] == ["-y", "php-cli"]
    if args[0] == "install":
        state.write_text("installed")
    elif args[0] == "remove":
        state.unlink()
    else:
        sys.exit(1)
elif tool == "php":
    if not state.exists():
        sys.exit(127)
    if args == ["-v"]:
        print("PHP 8.4.1 (CLI fixture)")
    else:
        assert args[:3] == ["-f", os.environ["PHP_FIXTURE_SCRIPT"], "--"]
        print(json.dumps(args[3:]))
else:
    sys.exit(1)
'''


def main():
    package = Path(sys.argv[1]).resolve(strict=True)
    with tempfile.TemporaryDirectory(prefix='php-runtime-agent-') as directory:
        root = Path(directory)
        installation = root / 'celestia'
        shutil.copytree(package, installation)
        bin_path = root / 'fixture-bin'
        bin_path.mkdir()
        for name in ('php', 'dpkg-query', 'apt-get', 'sudo'):
            item = bin_path / name
            item.write_text(FIXTURE)
            item.chmod(0o700)
        state = root / 'installed'
        script_path = root / 'sample application.php'
        script_path.write_text('<?php echo "fixture";')
        environment = {key: value for key, value in os.environ.items() if not key.startswith(('CELESTIA_', 'KEYFORGE_'))}
        environment.update(PATH=str(bin_path) + ':/usr/bin:/bin', CELESTIA_RUNTIME_ROOT=str(root / 'runtime'),
                           PHP_FIXTURE_PACKAGE=str(state), PHP_FIXTURE_SCRIPT=str(script_path))
        binary = installation / 'bin' / 'CelestiaNova'

        def run(*args, success=True):
            result = subprocess.run([binary, '--load-extension', 'phpagent', '--run-once', *args], cwd=installation,
                                    env=environment, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=12)
            assert (result.returncode == 0) == success, result.stdout + result.stderr
            return result.stdout

        assert 'unavailable' in run('--php-version', success=False)
        assert 'PHP is ready.' in run('--php-install')
        assert state.read_text() == 'installed'
        assert 'already available' in run('--php-install')
        assert 'PHP 8.4.1' in run('--php-version')
        if len(sys.argv) > 2:
            probe = subprocess.run(
                [sys.executable, sys.argv[2], installation, 'Extensions', 'AegisCore',
                 '[Core/Agents/PHPAgent]', 'Invoke Extension', 'Check PHP Version',
                 'assert=PHP 8.4.1', 'assert-not=ACTION_FAILED'],
                env=environment, capture_output=True, text=True, timeout=20,
            )
            assert probe.returncode == 0, probe.stdout + probe.stderr
        arguments = ['two words', 'quoted "value"', '']
        assert json.dumps(arguments) in run('--php-script', str(script_path), '--php-script-arguments', json.dumps(arguments))
        assert 'Select an existing local PHP script file.' in run('--php-script', str(root / 'missing.php'), success=False)
        assert 'Managed PHP package removed.' in run('--php-uninstall')
        assert not state.exists()
        assert 'No managed PHP package' in run('--php-uninstall', success=False)


if __name__ == '__main__':
    main()
