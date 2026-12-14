"""A backup refused for lack of disk space must say so where it is looked for.

submitBackupCreation writes the reason to the site's backup status file, and
createLocalBackup reports a failure status even when no backup worker runs.
"""
import ast
import json
import os
from pathlib import Path
import shlex
import subprocess
import sys
import tempfile
import time
from types import ModuleType, SimpleNamespace
import unittest
from unittest import mock

from plogical.backupIntegrity import backup_process_is_running


BACKUP_UTILITIES = Path(__file__).with_name('backupUtilities.py')
BACKUP_SCHEDULE = Path(__file__).with_name('backupSchedule.py')


class LowDiskStatusTests(unittest.TestCase):
    def setUp(self):
        self.scratch = tempfile.TemporaryDirectory()
        self.addCleanup(self.scratch.cleanup)
        self.commands = []
        self.logs = []
        self.prepare = mock.Mock(return_value=(0, 'stopped by the test'))

    def execute(self, command, user=None, shell=False):
        self.commands.append((command, user, shell))
        return 1

    def submit(self, free_mb, site_mb, backup_path='/home/example.test/backup/', executioner=None):
        website = SimpleNamespace(config=json.dumps({'DiskUsage': site_mb}), externalApp='siteuser')
        namespace = dict(
            os=os, shlex=shlex,
            Websites=SimpleNamespace(objects=SimpleNamespace(get=lambda domain=None: website)),
            ProcessUtilities=SimpleNamespace(executioner=executioner or self.execute,
                                             outputExecutioner=mock.Mock(return_value='')),
            logging=SimpleNamespace(CyberCPLogFileWriter=SimpleNamespace(
                writeToFile=self.logs.append, statusWriter=mock.Mock())),
            backupUtilities=SimpleNamespace(prepareBackupMeta=self.prepare,
                                            cleanupBackupMeta=lambda path: None),
            generate_pass=lambda length: 'fixture',
            virtualHostUtilities=SimpleNamespace(cyberPanel='/usr/local/CyberCP'),
            open=mock.mock_open(),
        )
        source = ast.parse(BACKUP_UTILITIES.read_text(encoding='utf-8'))
        function = next(node for node in source.body
                        if isinstance(node, ast.FunctionDef) and node.name == 'submitBackupCreation')
        exec(compile(ast.Module(body=[function], type_ignores=[]), str(BACKUP_UTILITIES), 'exec'), namespace)

        scheduler = ModuleType('plogical.IncScheduler')
        scheduler.IncScheduler = object()
        information = ModuleType('plogical.getSystemInformation')
        information.SystemInformation = SimpleNamespace(
            GetRemainingDiskUsageInMBs=lambda: (50000.0, float(free_mb), 99.0))
        with mock.patch.dict(sys.modules, {'plogical.IncScheduler': scheduler,
                                           'plogical.getSystemInformation': information}):
            return namespace['submitBackupCreation'](
                os.path.join(backup_path, 'backup-example.test-12.14.2026_01-00-00'),
                'backup-example.test-12.14.2026_01-00-00', backup_path, 'example.test')

    def test_low_disk_writes_the_reason_to_the_status_file_as_the_site_user(self):
        result = self.submit(free_mb=100.7, site_mb=5000)

        self.assertEqual(0, result)
        self.prepare.assert_not_called()
        self.assertEqual(2, len(self.commands))
        self.assertEqual(('mkdir -p /home/example.test/backup/', 'siteuser', False), self.commands[0])

        command, user, shell = self.commands[1]
        self.assertEqual('siteuser', user)
        self.assertTrue(shell)
        self.assertNotIn('%s', command)
        words = shlex.split(command)
        self.assertEqual(['echo', '>', '/home/example.test/backup/status'], [words[0]] + words[2:])
        self.assertEqual('Not enough free disk space to create this backup: 100 MB free, '
                         'the website uses 5000 MB. [2065][5009]', words[1])
        self.assertTrue(any('Not enough free disk space' in line for line in self.logs))

    def test_the_command_really_leaves_the_reason_in_the_file(self):
        folder = os.path.join(self.scratch.name, 'site with space', 'backup')

        def run_for_real(command, user=None, shell=False):
            if shell:
                return 1 if subprocess.call(command, shell=True) == 0 else 0
            return 1 if subprocess.call(shlex.split(command)) == 0 else 0

        self.assertEqual(0, self.submit(free_mb=10, site_mb=20, backup_path=folder, executioner=run_for_real))
        with open(os.path.join(folder, 'status')) as status:
            self.assertEqual('Not enough free disk space to create this backup: 10 MB free, '
                             'the website uses 20 MB. [2065][5009]\n', status.read())

    def test_enough_disk_space_goes_on_to_the_backup(self):
        self.submit(free_mb=9000, site_mb=5000)
        self.prepare.assert_called_once()
        self.assertFalse(any('[2065]' in command for command, _, _ in self.commands))


def load_backup_schedule(namespace):
    module = ast.parse(BACKUP_SCHEDULE.read_text(encoding='utf-8'))
    cls = next(node for node in module.body
               if isinstance(node, ast.ClassDef) and node.name == 'backupSchedule')
    exec(compile(ast.Module(body=[cls], type_ignores=[]), str(BACKUP_SCHEDULE), 'exec'), namespace)
    return namespace['backupSchedule']


class FailureStatusWithoutWorkerTests(unittest.TestCase):
    STATUS = 'Not enough free disk space to create this backup: 10 MB free, the website uses 20 MB. [2065][5009]\n'

    def run_backup(self, status_text, replace_logging=True):
        commands = []
        status_path = '/home/example.test/backup/status'
        processes = SimpleNamespace(
            fetchCurrentPort=lambda: '8090',
            outputExecutioner=lambda command: '',
            normalExecutioner=commands.append,
            debugPath='/nonexistent/debug',
        )

        def fake_open(path, mode='r'):
            if path == status_path:
                return mock.mock_open(read_data=status_text)()
            if path == os.devnull:
                return open(path, mode)
            raise FileNotFoundError(path)

        deleted = []
        namespace = {
            'datetime': SimpleNamespace(now=lambda: None),
            'json': json,
            'time': SimpleNamespace(sleep=lambda seconds: None, strftime=time.strftime),
            'os': SimpleNamespace(path=SimpleNamespace(exists=lambda path: path == status_path,
                                                       join=lambda *parts: '/'.join(parts)),
                                  remove=lambda path: None),
            'requests': SimpleNamespace(post=lambda *a, **k: SimpleNamespace(
                text=json.dumps({'tempStorage': '/home/example.test/backup/tmp'}))),
            'create_backup_request': lambda domain: '123',
            'ProcessUtilities': processes,
            'logging': SimpleNamespace(CyberCPLogFileWriter=SimpleNamespace(writeToFile=lambda m: None)),
            'open': fake_open,
            'print': lambda *args: None,
            'backup_process_is_running': backup_process_is_running,
            'Backups': SimpleNamespace(objects=SimpleNamespace(filter=lambda **kw: deleted)),
        }
        backup_schedule = load_backup_schedule(namespace)
        logged = []
        if replace_logging:
            backup_schedule.remoteBackupLogging = staticmethod(
                lambda path, message, status=0: logged.append((message, status)))
        result = backup_schedule.createLocalBackup('example.test', os.devnull)
        return result, commands, logged, backup_schedule

    def test_failure_status_is_reported_at_once_and_cleared(self):
        result, commands, logged, _ = self.run_backup(self.STATUS)
        self.assertEqual(0, result[0])
        errors = [message for message, status in logged if status == 1]
        self.assertEqual(1, len(errors))
        self.assertIn('Not enough free disk space', errors[0])
        self.assertIn('sudo rm -f /home/example.test/backup/status', commands)
        self.assertIn('rm -rf /home/example.test/backup/tmp', commands)

    def test_the_reason_is_kept_for_the_job_log(self):
        _, _, _, backup_schedule = self.run_backup(self.STATUS, replace_logging=False)
        self.assertIn('Not enough free disk space', backup_schedule.lastError)
        self.assertIn('example.test', backup_schedule.lastError)

    def test_each_backup_starts_without_an_old_reason(self):
        namespace = {'datetime': SimpleNamespace(now=lambda: None)}
        backup_schedule = load_backup_schedule(namespace)
        backup_schedule.lastError = 'an earlier failure'
        # Fails at once (nothing is stubbed) but must have cleared the old reason first.
        backup_schedule.remoteBackupLogging = staticmethod(lambda *args: None)
        namespace['logging'] = SimpleNamespace(CyberCPLogFileWriter=SimpleNamespace(writeToFile=lambda m: None))
        result = backup_schedule.createLocalBackup('example.test', os.devnull)
        self.assertEqual(0, result[0])
        self.assertEqual('', backup_schedule.lastError)


if __name__ == '__main__':
    unittest.main()
