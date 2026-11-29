"""Verify the native executor with a loopback catalog and an isolated Docker command recorder."""

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread


def main():
    executable = Path(sys.argv[1]).resolve(strict=True)
    assets = executable.parent.parent / 'Extensions/Orchestrators/CoreOrchestrator/Content/InfrastructureBoot'
    dependencies = {
        'auth-api': ['mariadb', 'redis', 'keyforge'],
        'celestia': ['auth-api'],
        'gateway': ['auth-api'],
        'keyforge': [],
        'mariadb': [],
        'rabbitmq': [],
        'redis': [],
        'registry': [],
    }
    offerings = [
        {'id': name, 'label': name, 'description': 'Local executor fixture.', 'ring': 0,
         'availability': 'local', 'requires': requires}
        for name, requires in dependencies.items()
    ]
    document = {
        'schema_version': 2,
        'data': {
            'rings': [{'index': 0, 'label': 'Local'}],
            'offerings': offerings,
            'minimum_groups': [
                {'id': name, 'label': name, 'options': [name]} for name in dependencies if name != 'redis'
            ],
        },
    }

    class Catalog(BaseHTTPRequestHandler):
        def do_GET(self):
            if self.path != '/infrastructure/v1/catalog':
                self.send_error(404)
                return
            contents = json.dumps(document).encode()
            self.send_response(200)
            self.send_header('Content-Type', 'application/json')
            self.send_header('Content-Length', str(len(contents)))
            self.end_headers()
            self.wfile.write(contents)

        def log_message(self, *_args):
            pass

    with tempfile.TemporaryDirectory(prefix='celestia-infrastructure-test-') as directory:
        workspace = Path(directory)
        runtime = workspace / '.runtime'
        runtime.mkdir()
        for name in ('compose.env', 'auth.env', 'auth-profile.pem', 'keyforge-root.key', 'keyforge-authority.token',
                     'keyforge-admin.token', 'auth-jwk.json', 'auth-jwks.json', 'workload-verifier.token', 'cdn-verifier.token',
                     'portal-nova-id/client-id', 'portal-nova-id/client-secret', 'portal-nova-id/session-key'):
            path = runtime / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text('isolated probe value\n')
        for role in ('gateway', 'primary', 'keyforge'):
            path = runtime / f'celestia-{role}-shipping/bin/CelestiaNova'
            path.parent.mkdir(parents=True)
            path.touch()
        recorder = workspace / 'docker'
        recorder.write_text(
            '#!/usr/bin/env python3\n'
            'import json, os, sys\n'
            'from pathlib import Path\n'
            'argv = sys.argv[1:]\n'
            'if argv[:2] == ["context", "inspect"]:\n'
            '    print("unix:///var/run/docker.sock")\n'
            'elif argv[2] == "ps" and os.environ.get("CEL_TEST_OTHER_WORKSPACE"):\n'
            '    print("/other/workspace\\tkeyforge")\n'
            'elif argv[2] == "compose":\n'
            '    Path(os.environ["CEL_TEST_DOCKER_JOURNAL"]).write_text(json.dumps(argv))\n'
        )
        recorder.chmod(0o700)
        journal = workspace / 'docker.json'
        environment = {key: value for key, value in os.environ.items() if not key.startswith(('INFRA_', 'CELESTIA_'))}
        environment['PATH'] = str(workspace) + os.pathsep + environment['PATH']
        environment['CEL_TEST_DOCKER_JOURNAL'] = str(journal)
        environment['CELESTIA_LOG_DIRECTORY'] = str(workspace / 'logs')
        environment['CELESTIA_RUNTIME_ROOT'] = str(workspace / 'native-runtime')

        def run(*args):
            return subprocess.run([str(executable), '--load-extension', 'coreorchestrator', '--run-once',
                                   '--status-file', str(workspace / 'status.json'), *args],
                                  env=environment, cwd=workspace, text=True, capture_output=True, timeout=45)

        describe = run('--describe-infrastructure-offering', 'auth-api')
        assert describe.returncode == 0, (describe.stdout, describe.stderr)
        marker = 'CELESTIA_INFRASTRUCTURE_PARAMETERS '
        matches = [line.removeprefix(marker) for line in describe.stdout.splitlines() if line.startswith(marker)]
        assert len(matches) == 1, (describe.stdout, describe.stderr)
        detail = json.loads(matches[0])
        assert detail['extension_id'] == 'novaauthenticationproviderservice'
        assert any(field['key'] == 'APP_URL' and field['default'] == 'http://auth-api:8080' for field in detail['optional'])
        assert not journal.exists()

        with ThreadingHTTPServer(('127.0.0.1', 0), Catalog) as server:
            thread = Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                origin = f'http://127.0.0.1:{server.server_port}'
                pin = json.loads(subprocess.check_output(
                    ['node', str(assets / 'scripts/infrastructure-catalog.mjs'), origin], text=True, env=environment, timeout=15,
                ))
                plan = {
                    'version': 2,
                    'catalog': {key: pin[key] for key in ('base_url', 'fingerprint')},
                    'nodes': [{'id': name, 'install': 'container', 'target': 'local'} for name in dependencies],
                    'edges': [{'from': name, 'to': dep} for name, requires in dependencies.items() for dep in requires],
                }
                plan_file = workspace / 'stack.infraboot'
                plan_file.write_text(json.dumps(plan))
                common = (str(plan_file), '--infrastructure-workspace', str(workspace), '--infrastructure-catalog-base')
                valid = run('--validate-infrastructure-plan', *common, origin)
                assert valid.returncode == 0 and not journal.exists(), (valid.stdout, valid.stderr)
                wrong_origin = run('--apply-infrastructure-plan', *common, 'http://127.0.0.1:1')
                assert wrong_origin.returncode != 0 and not journal.exists(), (wrong_origin.stdout, wrong_origin.stderr)
                plan['catalog']['fingerprint'] = '0' * 64
                plan_file.write_text(json.dumps(plan))
                stale = run('--apply-infrastructure-plan', *common, origin)
                assert stale.returncode != 0 and not journal.exists(), (stale.stdout, stale.stderr)
                plan['catalog']['fingerprint'] = pin['fingerprint']
                plan_file.write_text(json.dumps(plan))
                environment['DOCKER_HOST'] = 'ssh://example.invalid'
                remote = run('--apply-infrastructure-plan', *common, origin)
                assert remote.returncode != 0 and not journal.exists(), (remote.stdout, remote.stderr)
                environment.pop('DOCKER_HOST')
                environment['CEL_TEST_OTHER_WORKSPACE'] = '1'
                other = run('--apply-infrastructure-plan', *common, origin)
                assert other.returncode != 0 and not journal.exists(), (other.stdout, other.stderr)
                environment.pop('CEL_TEST_OTHER_WORKSPACE')
                applied = run('--apply-infrastructure-plan', *common, origin)
                assert applied.returncode == 0, (applied.stdout, applied.stderr)
                argv = json.loads(journal.read_text())
                assert argv[:3] == ['--host', 'unix:///var/run/docker.sock', 'compose']
                assert argv[argv.index('--project-directory') + 1] == str(workspace)
                assert argv[argv.index('-f') + 1] == str(assets / 'compose.yaml')
                assert set(argv[argv.index('180') + 1:]) == {
                    'auth-api', 'celestia-primary', 'gateway', 'gateway-runtime', 'keyforge',
                    'mariadb', 'rabbitmq', 'redis', 'registry',
                }, argv
                assert 'up' in argv and '--wait' in argv
            finally:
                server.shutdown()
                thread.join()
    print('Native infrastructure describe, validation, fail-closed catalog pinning, and Compose handoff passed.')


if __name__ == '__main__':
    main()
