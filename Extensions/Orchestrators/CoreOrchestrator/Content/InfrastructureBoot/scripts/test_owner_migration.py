import contextlib
import io
import subprocess
import unittest
from unittest.mock import Mock, patch

import owner_canvas as canvas
import owner_receiver as receiver


class MigrationDiagnostics(unittest.TestCase):
    def test_before_rollback(self):
        def command(*args, **kwargs):
            return '1' if args[:2]==('docker','wait') else ''
        req=dict(attempt='fixture',sources={'auth-api':dict(domain='auth.example.test',port='8080')})
        out=io.StringIO()
        result=subprocess.CompletedProcess([],0,
            b'2026_12_29_154024_create_auth_runtime_tables .. 5ms FAIL\n',
            b'SQLSTATE[42000]: command denied for user SECRET\nNOVA_STOP 1 exception')
        with patch.object(receiver,'run',side_effect=command), contextlib.redirect_stdout(out), \
                patch.object(subprocess,'run',return_value=result) as logs, self.assertRaises(RuntimeError):
            receiver.launch('auth-api','image','192.0.2.1',req,True)
        logs.assert_called_once_with(['docker','logs','--tail','160','cn-owner-auth-api-migration'],
                                     capture_output=True,timeout=10)
        self.assertEqual(out.getvalue(),'NOVA_MIGRATION schema 2026_12_29_154024 42000\nNOVA_FAIL docker-wait 1 db-permissions\n')
        log=Mock()
        for line in out.getvalue().encode().splitlines()+[b'NOVA_MIGRATION secret - -',b'NOVA_MIGRATION schema - secret']:
            canvas.diagnostic(log,line,set(),receiver)
        log.record.assert_called_once_with('migration',phase='schema',revision='2026_12_29_154024',sqlstate='42000')
        log.failed.assert_called_once_with('docker-wait exit=1 category=db-permissions')

    def test_timestamp_default_diagnostic(self):
        output = (b'2026_11_29_110000_create_native_device_grants_table .. 4.99ms FAIL\n'
                  b"SQLSTATE[42000]: Syntax error or access violation: 1067 Invalid default value for 'ExpiresAt'")
        out = io.StringIO()
        with contextlib.redirect_stdout(out), patch.object(subprocess, 'run', return_value=
                subprocess.CompletedProcess([], 0, output, b'')):
            receiver.report_migration('test', '1')
        self.assertEqual(out.getvalue(), 'NOVA_MIGRATION schema 2026_11_29_110000 42000\n'
                                         'NOVA_FAIL docker-wait 1 db-invalid-default\n')

    def test_seed_and_timeout(self):
        out=io.StringIO()
        with contextlib.redirect_stdout(out), patch.object(subprocess,'run',side_effect=[
                subprocess.CompletedProcess([],0,b'The Provider Mesh clients could not be provisioned.',b''),
                subprocess.TimeoutExpired(['docker'],10)]):
            receiver.report_migration('test','1')
            receiver.report_migration('test','137')
        self.assertIn('NOVA_MIGRATION mesh - -',out.getvalue())
        self.assertIn('NOVA_FAIL docker-wait 1 mesh-seed',out.getvalue())
        self.assertIn('NOVA_FAIL docker-wait 137 migration-logs-unavailable',out.getvalue())
