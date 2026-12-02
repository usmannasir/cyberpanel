import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from plogical import olsNativeValidation as native


class DiagnosticLedgerTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.runtime = self.root / 'runtime'
        self.runtime.mkdir()
        self.binary = self.root / 'core'
        for operation in (patch.object(native, 'RUNTIME', self.runtime),
                          patch.object(native, 'checked_mount'), patch.object(native, 'overlay')):
            operation.start()
            self.addCleanup(operation.stop)

    def probe(self, script):
        self.binary.write_text('#!/bin/sh\n' + script + '\n')
        self.binary.chmod(0o755)
        with patch.dict(os.environ, CP_TEST_LEDGER=str(self.runtime / 'testconf')):
            return native.private_test(self.binary, self.root, 'different-namespace')

    def test_native_consumption_preserves_original_status_and_output(self):
        code, message = self.probe('cat "$CP_TEST_LEDGER"; rm "$CP_TEST_LEDGER"; exit 1')
        self.assertEqual((code, message), (0, ''))
        code, message = self.probe('echo "[ERROR] broken" >>"$CP_TEST_LEDGER"; cat "$CP_TEST_LEDGER"; rm "$CP_TEST_LEDGER"; exit 2')
        self.assertEqual((code, message), (2, '[ERROR] broken\n'))

    def test_false_zero_and_unread_or_replaced_ledger_are_refused(self):
        for command in ('exit 0', 'rm "$CP_TEST_LEDGER"; exit 0',
                        'cat "$CP_TEST_LEDGER" >/dev/null; rm "$CP_TEST_LEDGER"; exit 0'):
            with self.subTest(command=command), self.assertRaisesRegex(RuntimeError, 'fresh diagnostic'):
                self.probe(command)
            ledger = self.runtime / 'testconf'
            if ledger.exists():
                ledger.unlink()

    def test_host_ledger_file_and_symlink_are_preserved(self):
        ledger = self.runtime / 'testconf'
        ledger.write_text('another test')
        with self.assertRaisesRegex(RuntimeError, 'existing OLS diagnostic'):
            native.check_runtime()
        self.assertEqual(ledger.read_text(), 'another test')
        ledger.unlink()
        ledger.symlink_to(self.root / 'unknown')
        with self.assertRaisesRegex(RuntimeError, 'existing OLS diagnostic'):
            native.check_runtime()
        self.assertTrue(ledger.is_symlink())
        ledger.unlink()
        self.runtime.rmdir()
        self.runtime.symlink_to(self.root)
        with self.assertRaisesRegex(RuntimeError, 'linked'):
            native.check_runtime()


class TestTimeoutTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        (self.root / 'bin').mkdir()
        (self.root / 'conf').mkdir()
        self.binary = self.root / 'bin' / 'openlitespeed'
        environment = patch.dict(os.environ)
        environment.start()
        self.addCleanup(environment.stop)
        os.environ.pop('CYBERPANEL_OLS_TEST_TIMEOUT', None)

    def configure(self, hosts):
        blocks = ''.join('virtualhost site%d.example {\n  vhRoot /home/site%d.example\n}\n' % (n, n)
                         for n in range(hosts))
        (self.root / 'conf' / 'httpd_config.conf').write_text('serverName x\n' + blocks)

    def test_base_limit_without_readable_configuration(self):
        self.assertEqual(native.config_test_timeout(self.binary), native.BASE_TIMEOUT)

    def test_limit_scales_with_virtual_hosts_and_is_capped(self):
        self.configure(10)
        self.assertEqual(native.config_test_timeout(self.binary), 123)
        self.configure(299)  # the server whose 42-45 s test hit the old 30 s limit
        self.assertEqual(native.config_test_timeout(self.binary), 209)
        self.configure(40000)
        self.assertEqual(native.config_test_timeout(self.binary), native.MAX_TIMEOUT)

    def test_override_is_bounded_and_invalid_values_are_ignored(self):
        self.configure(299)
        for value, expected in (('600', 600), ('5', 30), ('99999', 3600), ('abc', 209), ('', 209)):
            with self.subTest(value=value):
                os.environ['CYBERPANEL_OLS_TEST_TIMEOUT'] = value
                self.assertEqual(native.config_test_timeout(self.binary), expected)

    def test_native_runs_receive_the_scaled_limits(self):
        self.configure(299)
        calls = []

        def fake_run(command, **options):
            calls.append((command, options.get('timeout')))
            return native.subprocess.CompletedProcess(command, 0, '', '')

        with patch.object(native.subprocess, 'run', fake_run), \
                patch.object(native, 'custom_core', return_value=False):
            native.validate(self.binary)
        self.assertEqual(calls[-1][1], 209)
        with patch.object(native.subprocess, 'run', fake_run), \
                patch.object(native, 'custom_core', return_value=True), \
                patch.object(native, 'check_runtime'), \
                patch.object(native.json, 'loads', return_value=(0, '')):
            native.validate(self.binary)
        self.assertEqual(calls[-1][0][0], 'unshare')
        self.assertEqual(calls[-1][1], 209 + native.OUTER_MARGIN)
