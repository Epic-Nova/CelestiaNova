"""Plan handoff tests using the real local validator, synthetic files and no SSH."""
import base64
from contextlib import redirect_stdout, redirect_stderr, nullcontext
import hashlib
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch, Mock

import owner_launcher as app
from test_owner_providers import provider_fixture

owner = app.owner


def host_key(letter=b'x'):
    raw = b'\0\0\0\x0bssh-ed25519\0\0\0 ' + letter * 32
    return 'ssh-ed25519 ' + base64.b64encode(raw).decode() + '\n'


class SetupTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.addCleanup(os.umask, os.umask(0o077))
        self.base = Path(tmp.name).resolve()
        self.root = self.base/'Private workspace'
        self.path = self.base/'Reviewed configuration.infraboot'
        self.args = [str(self.root), '--setup', str(self.path)]
        self.plan = json.loads((app.HERE.parent/'examples/ubuntu22-owner.infraboot').read_text())
        for name, src in app.enabled(self.plan).items():
            if not src['repository'] or not src['ref']:
                src['enabled'] = False
            if not src['domain']:
                src['domain'] = name + '.example.test'
        self.path.write_text(json.dumps(self.plan))
        self.operations = []
        self.probes = []
        self.answers = []
        self.output = io.StringIO()
        mocked = patch.object(owner, 'execute')
        self.fetch = mocked.start()
        self.addCleanup(mocked.stop)

    def test_profile_defaults_apply_without_rewriting_draft(self):
        node=next(row for row in self.plan['nodes'] if row['id']=='auth-api')
        node['source'].update(context='',env_file='',port='')
        self.path.write_text(json.dumps(self.plan))
        raw,plan=app.selected(self.root,self.path)
        self.assertEqual(self.path.read_bytes(),raw)
        auth=app.enabled(plan)['auth-api']
        self.assertEqual((auth['context'],auth['env_file'],auth['port']),('.', 'env/auth-api.env','8080'))
        node['configuration_depth']='advanced'
        self.path.write_text(json.dumps(self.plan))
        with self.assertRaisesRegex(app.SetupError,'auth-api.app_key_ref'):
            app.selected(self.root,self.path)

    def test_review_legacy_portfolio(self):
        owner.init(self.root)
        path=self.root/'owner.infraboot'
        for node in self.plan['nodes']:
            if node['id'] in ('portfolio-api','portfolio-web'):
                node['source'].update(enabled=True,ref='a'*40,dockerfile='Dockerfile',
                    port='8083' if node['id']=='portfolio-api' else '8084',
                    domain=node['id']+'.example.test')
        path.write_text(json.dumps(self.plan))
        raw,plan=app.selected(self.root,path)
        with patch.object(app,'ui') as ui:
            ui.choose.return_value='keep'
            app.review_portfolio(self.root,path,raw,plan)
            self.assertEqual(raw,path.read_bytes())
            ui.choose.return_value='preset'
            _,changed=app.review_portfolio(self.root,path,raw,plan)
        for name,recipe,port in [('portfolio-api','@celestia/laravel','8080'),
                                 ('portfolio-web','@celestia/astro','4321')]:
            self.assertEqual(app.enabled(changed)[name],
                dict(app.enabled(plan)[name],dockerfile=recipe,port=port))

    def workspace(self, *, keys=True):
        owner.init(self.root)
        provider_fixture(self.root)
        config = json.loads((self.root/'owner.json').read_text())
        self.images = {k: 'registry.example.test/'+k+'@sha256:'+'1'*64 for k in owner.CORE}
        config['images'] = self.images
        if keys:
            key = self.root/'id_sk'
            key.write_text('private-key-fixture')
            config['identity'] = str(key)
        (self.root/'host.pub').write_text(host_key())
        (self.root/'owner.json').write_text(json.dumps(config))
        for filename in (self.root/'env').glob('*.env'):
            content = filename.read_text().replace('APP_KEY=\n', 'APP_KEY=fake-env-secret\n')
            filename.write_text(content.replace('REDIS_PASSWORD=\n', 'REDIS_PASSWORD=fixture-only\n'))
        for leaf in owner.AUTH_FILES:
            (self.root/'secrets/auth-api'/leaf).write_text('test-only')
        (self.root/'secrets/auth-api/infra_workload_verifier').write_text('x'*43)
        (self.root/'secrets/auth-api/infra_portal_client_secret').write_text('p'*43)
        (self.root/'secrets/auth-api/infra_portal_client_id').write_text('00000000-0000-0000-0000-000000000001')
        for leaf in ('client-key.pem', 'client.pem', 'ca.pem'):
            (self.root/'secrets/gateway'/leaf).write_text('test-only')
        for target in {'gateway', *app.enabled(self.plan)} - {'auth-api'}:
            for suffix in ('.crt', '.key'):
                (self.root/'secrets/edge'/(target+suffix)).write_text('test-only')

    def fake_bootstrap(self, script, command, *args):
        self.assertEqual(script, app.BOOT)
        self.operations.append(command)
        if command == 'identity':
            target = Path(args[args.index('--directory')+1])
            target.mkdir(mode=0o700)
            (target/'id_sk').write_text('private-key-fixture')
            (target/'id_sk.pub').write_text('public')
        elif command == 'prepare':
            self.assertEqual(args[args.index('--host')+1], '192.0.2.1')
            Path(args[args.index('--output')+1]).write_text('private-tunnel-fixture')
        else:
            self.assertEqual(command, 'commit')

    def fake_probe(self, cmd, **kwargs):
        self.assertEqual(cmd[-1], app.STATUS)
        self.assertIn('PasswordAuthentication=no', cmd)
        self.assertIn('StrictHostKeyChecking=yes', cmd)
        self.assertNotIn('private-key-fixture', str(cmd))
        self.assertEqual(kwargs['data'], b'')
        self.operations.append('probe')
        response = self.probes.pop(0)
        if isinstance(response, Exception):
            raise response
        return response

    def execute(self, answers):
        self.answers = list(answers)
        real = subprocess.run

        def run(cmd, **kwargs):
            self.assertEqual(cmd[0], 'node')
            if cmd[3] == 'apply':
                self.assertEqual(cmd, ['node', app.HERE/'control.mjs', self.root, 'apply', self.path, 'owner'])
                self.operations.append('apply')
                return subprocess.CompletedProcess(cmd, 0)
            self.assertIn(cmd[3], ('create', 'owner-check'))
            return real(cmd, **kwargs)

        def ask(prompt):
            answer = self.answers.pop(0)
            return answer() if callable(answer) else answer

        with patch.object(app, 'run', side_effect=self.fake_bootstrap), \
                patch.object(owner.bootstrap, 'capture', side_effect=self.fake_probe), \
                patch.object(subprocess, 'run', side_effect=run), \
                patch('builtins.input', side_effect=ask), patch.object(sys.stdin, 'isatty', return_value=True), \
                redirect_stdout(self.output), redirect_stderr(self.output):
            code = app.cli(self.args)
        self.assertEqual(self.answers, [])
        self.assertEqual(self.probes, [])
        for private in ('private-key-fixture', 'fake-env-secret', 'private-tunnel-fixture'):
            self.assertNotIn(private, self.output.getvalue())
        return code

    def test_discovered_key_requires_consent_and_never_replaces_pin(self):
        self.workspace()
        path = self.root/'host.pub'
        path.unlink()
        view = Mock(notes=[])
        view.busy.side_effect = lambda *a: nullcontext()
        view.choose.return_value = 'fetch'
        view.field.return_value = '192.0.2.1'
        key = host_key().strip()
        with patch.object(app, 'ui', view), patch.object(app, 'identity', return_value=self.root/'id_sk'), \
                patch.object(owner.bootstrap, 'discover_host_key', return_value=key) as fetch:
            view.confirm.side_effect = app.Cancelled
            with self.assertRaises(app.Cancelled):
                app.credentials(self.root)
            self.assertFalse(path.exists())
            self.assertIn(owner.bootstrap.fingerprint(key), view.notes)
            view.confirm.side_effect = None
            self.assertEqual(app.credentials(self.root)[1:], (path, key, '192.0.2.1'))
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)
            self.assertEqual(path.read_text(), host_key())
            fetch.reset_mock()
            self.assertEqual(app.credentials(self.root)[1:], (path, key, None))
            fetch.assert_not_called()

    def test_local_files_follow_plan_and_preserve_edits(self):
        apps = app.enabled(self.plan)
        apps['auth-api'].update(domain='accounts.example.test', env_file='env/private/identity.env')
        apps['network-portal']['domain'] = 'portal.example.test'
        self.path.write_text(json.dumps(self.plan))
        with patch.object(app.sys, 'platform', 'linux'), redirect_stdout(self.output):
            args = [str(self.root), '--prepare-files', str(self.path)]
            self.assertEqual(app.cli(args), 0)
            identity = self.root/'env/private/identity.env'
            self.assertIn('https://portal.example.test/network/device/', identity.read_text())
            self.assertEqual(identity.stat().st_mode & 0o777, 0o600)
            self.assertFalse((self.root/'env/auth-api.env').exists())
            self.assertIn('GATEWAY_DEFAULT_HOST=accounts.example.test', (self.root/'env/gateway.env').read_text())
            identity.write_text('MY_SETTING=edited\n')
            self.assertEqual(app.cli(args), 0)
            self.assertEqual(identity.read_text(), 'MY_SETTING=edited\n')

    def test_local_files_refuse_symlinked_environment_folder(self):
        self.root.mkdir(mode=0o700)
        (self.root/'env').mkdir(mode=0o700)
        (self.root/'env'/'linked').symlink_to(self.base, target_is_directory=True)
        app.enabled(self.plan)['auth-api']['env_file'] = 'env/linked/identity.env'
        with self.assertRaises(ValueError):
            app.prepare_files(self.root, self.plan)
        self.assertFalse((self.base/'identity.env').exists())

    def test_prepare_files_opens_finder_only_in_desktop_session(self):
        args = [str(self.root), '--prepare-files', str(self.path)]
        for headless in (True, False):
            with self.subTest(headless=headless), patch.object(app.sys, 'platform', 'darwin'), \
                    patch.dict(os.environ), patch.object(app, 'selected', return_value=(None, self.plan)), \
                    patch.object(subprocess, 'run') as command, redirect_stdout(self.output):
                if headless:
                    os.environ['CELESTIA_DISABLE_DESKTOP_SESSION'] = '1'
                else:
                    os.environ.pop('CELESTIA_DISABLE_DESKTOP_SESSION', None)
                self.assertEqual(app.cli(args), 0)
                self.assertEqual((self.root/'owner.json').stat().st_mode & 0o777, 0o600)
                if headless:
                    command.assert_not_called()
                else:
                    command.assert_called_once_with(['/usr/bin/open', str(self.root)], check=False)

    def test_finder_metadata_is_not_a_fido_handle(self):
        handles = self.root/'keys'
        handles.mkdir(mode=0o700, parents=True)
        (handles/'.DS_Store').write_text('fixture')
        handle = handles/'operator key'
        handle.write_text('private-key-fixture')
        with patch('builtins.input', return_value='1'), redirect_stdout(self.output):
            self.assertEqual(app.identity(self.root, {}), handle)
        self.assertNotIn('.DS_Store', self.output.getvalue())

    def test_selected_file_full_import_prepare_confirm_apply(self):
        self.workspace(keys=False)
        old = {file: file.read_bytes() for file in
               (self.path, self.root/'owner.infraboot', self.root/'env/auth-api.env')}
        self.probes = [b'prepared\n', b'locked\n']
        answers = ['j', 'e', '1', 'j', 'n', '192.0.2.1', 'root', 'j', 'j', 'j', 'INSTALL']
        self.assertEqual(self.execute(answers), 0, self.output.getvalue())
        self.assertEqual(self.operations, ['identity', 'prepare', 'probe', 'commit', 'probe', 'apply'])
        self.fetch.assert_called_once_with(self.root, 'fetch', self.plan, wizard=None)
        self.assertTrue(all(path.read_bytes() == raw for path, raw in old.items()))
        config = json.loads((self.root/'owner.json').read_text())
        self.assertEqual(config['identity'], str(self.root/'keys/id_sk'))
        self.assertEqual(config['images'], self.images)
        self.assertEqual((self.root/'owner.json').stat().st_mode & 0o777, 0o600)

    def test_git_failure_keeps_public_access(self):
        self.workspace()
        self.fetch.side_effect = ValueError('private-key-fixture')
        self.assertEqual(self.execute(['j', 'j', 'n', '192.0.2.1', 'root', 'j']), 1)
        self.assertEqual(self.operations, [])
        self.assertIn('Git- oder Paketprüfung', self.output.getvalue())

    def test_missing_fields_never_create_workspace(self):
        self.plan['nodes'] = [dict(n, source=dict(n['source'], ref='')) if n['id']=='auth-api' else n
                              for n in self.plan['nodes']]
        self.path.write_text(json.dumps(self.plan))
        self.assertEqual(self.execute([]), 1)
        self.assertIn('auth-api.ref', self.output.getvalue())
        self.assertFalse(self.root.exists())

    def test_cancellation_before_workspace_changes(self):
        self.assertEqual(self.execute(['']), 2)
        self.assertFalse(self.root.exists())

    def test_external_plan_does_not_create_second_workspace_plan(self):
        original = self.path.read_bytes()
        self.assertEqual(self.execute(['j', '']), 2)
        self.assertTrue((self.root/'owner.json').exists())
        self.assertFalse((self.root/'owner.infraboot').exists())
        self.assertEqual(self.path.read_bytes(), original)

    def test_missing_env_and_wrong_host_key_are_never_sent(self):
        self.workspace()
        (self.root/'env/auth-api.env').write_text('BAD=fake-env-secret\n')
        self.assertEqual(self.execute(['j', 'j', 'n']), 1)
        self.assertIn('auth-api.env', self.output.getvalue())
        (self.root/'host.pub').write_text('wrong-key fake-env-secret')
        self.assertEqual(self.execute(['j']), 1)
        self.assertIn('host.pub', self.output.getvalue())
        self.assertEqual(self.operations, [])

    def test_missing_role_images_block_bootstrap(self):
        self.workspace()
        target = self.root/'owner.json'
        cfg = json.loads(target.read_text())
        cfg['images']['gateway'] = ''
        target.write_text(json.dumps(cfg))
        self.assertEqual(self.execute(['j', 'j', 'n']), 1)
        self.assertEqual(self.operations, [])
        self.assertIn('owner.json', self.output.getvalue())

    def test_no_commit_without_user_consent(self):
        self.workspace()
        self.probes = [b'prepared\n']
        self.assertEqual(self.execute(['j', 'j', 'v', 'j', 'n']), 2)
        self.assertEqual(self.operations, ['probe'])

    def test_existing_profile_retries_probe_but_never_installs_without_consent(self):
        self.workspace()
        (self.root/'owner.conf').write_text('private-tunnel-fixture')
        self.probes = [owner.bootstrap.Invalid('offline'), b'locked\n']
        self.assertEqual(self.execute(['j', 'j', 'j', 'j', '']), 2)
        self.assertEqual(self.operations, ['probe', 'probe'])

    def test_changed_plan_refused_even_after_install_consent(self):
        self.workspace()
        self.probes = [b'locked\n']

        def change():
            self.path.write_text(self.path.read_text()+'\n')
            return 'INSTALL'

        self.assertEqual(self.execute(['j', 'j', 'v', 'j', change]), 1)
        self.assertEqual(self.operations, ['probe'])

    def test_matching_completed_install_requires_no_redeploy(self):
        self.workspace()
        digest = hashlib.sha256(json.dumps([app.enabled(self.plan), self.images], sort_keys=True).encode()).hexdigest()
        self.probes = [('installed '+digest+'\n').encode()]
        self.assertEqual(self.execute(['j', 'j', 'v', 'j']), 0)
        self.assertEqual(self.operations, ['probe'])

    def test_different_deployment_and_unexpected_replies_stop(self):
        self.workspace()
        for result in (b'installed '+b'0'*64+b'\n', b'bad-output\n'):
            self.probes = [result]
            self.assertEqual(self.execute(['j', 'j', 'v', 'j']), 1)
        self.assertEqual(self.operations, ['probe', 'probe'])

    def test_status_command_uses_read_only_marker(self):
        subprocess.run(['/bin/sh', '-n', '-c', app.STATUS], check=True)
        self.workspace()
        state = self.base/'state'
        state.write_text(json.dumps(dict(phase='locked', config=dict(owner='celestia-admin'))))
        marker = self.base/'installed'
        images = {**self.images, 'auth-api': 'local-build'}
        marker.write_text(json.dumps(dict(sources=app.enabled(self.plan), images=images)))
        paths = {'/var/lib/celestia-bootstrap/state.json': state, '/etc/celestia-owner/installed.json': marker}
        with patch('pathlib.Path', side_effect=lambda name: paths[name]), \
                patch.dict(os.environ, SUDO_USER='celestia-admin'), \
                patch.object(subprocess, 'run') as command, redirect_stdout(self.output):
            exec(app.PROBE, {})
        command.assert_any_call(['/usr/local/sbin/celestia-bootstrap','verify'],
                                check=True, stdout=subprocess.DEVNULL)
        digest = hashlib.sha256(json.dumps([app.enabled(self.plan), self.images], sort_keys=True).encode()).hexdigest()
        self.assertEqual(self.output.getvalue(), 'installed '+digest+'\n')

    def test_diagnostics_name_fields_without_repeating_their_values(self):
        for changes, reason in [
                (dict(domain="https://test.invalid/private-value"), "Domain needs"),
                (dict(repository="https://private-value@github.com/org/site.git"), "Repository needs"),
                (dict(ref="private-value"), "Commit needs"),
                (dict(domain="epicnova.net"), "Domain already used"),
                (dict(port="443"), "Container port for this preset must be 8080"),
                (dict(env_file="env/redis.env"), "Environment file conflicts with redis")]:
            with self.subTest(patch=changes), patch.dict(app.enabled(self.plan)["everything-gorgeous-api"], changes):
                self.path.write_text(json.dumps(self.plan))
                with self.assertRaises(app.SetupError) as err:
                    app.selected(self.root, self.path)
                self.assertIn("everything-gorgeous-api / " + reason, str(err.exception))
                self.assertNotIn("private-value", str(err.exception))
                self.assertFalse(self.root.exists())
        self.fetch.assert_not_called()

    def test_cli_errors_do_not_echo_unrecognized_values(self):
        for inputs in (['--unknown', 'fake-password'], [self.root, '--setup', 'fake-password']):
            result = subprocess.run([sys.executable, '-B', app.HERE/'owner_launcher.py', *inputs], capture_output=True)
            self.assertEqual(result.returncode, 1)
            self.assertNotIn(b'fake-password', result.stderr)
            self.assertNotIn(b'Traceback', result.stderr)


if __name__ == '__main__':
    unittest.main()
