"""Saving the cloud backup settings refuses anything but whole numbers, and a backup uses nothing else."""
import json
import os
import tempfile
import unittest
from unittest import mock

try:
    os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'CyberCP.settings')
    import django
    django.setup()
    from cloudAPI.cloudManager import CloudManager
    from plogical import backupUtilities as backup_module
    from plogical.backupUtilities import backupUtilities
    MISSING = None
except Exception as reason:  # this set-up has no panel packages
    MISSING = 'needs the packages of the panel: %s' % reason


@unittest.skipIf(MISSING, MISSING)
class Case(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.folder = scratch.name
        self.path = os.path.join(scratch.name, 'CloudBackup.json')
        patcher = mock.patch.object(backupUtilities, 'CloudBackupConfigPath', self.path)
        patcher.start()
        self.addCleanup(patcher.stop)

    def stored(self):
        with open(self.path) as source:
            return json.loads(source.read())


class SettingsPageTests(Case):
    def save(self, **values):
        data = {'serverUserName': 'admin', 'controller': 'saveCloudBackupSettings'}
        data.update(values)
        return json.loads(CloudManager(data).saveCloudBackupSettings().content)

    def test_whole_numbers_are_saved_and_shown_again(self):
        self.assertEqual(1, self.save(nice='5', cpu='80', time='30')['status'])
        self.assertEqual({'nice': 5, 'cpu': 80, 'time': 30}, self.stored())
        shown = json.loads(CloudManager({}).fetchCloudBackupSettings().content)
        self.assertEqual({'status': 1, 'nice': 5, 'cpu': 80, 'time': 30}, shown)

    def test_without_saved_settings_the_defaults_are_shown(self):
        shown = json.loads(CloudManager({}).fetchCloudBackupSettings().content)
        self.assertEqual({'status': 1, 'nice': 10, 'cpu': 1000, 'time': 10}, shown)

    def test_anything_else_is_refused_and_changes_nothing(self):
        self.save(nice='5', cpu='80', time='30')
        for values in ({'nice': '5 and more words', 'cpu': '80', 'time': '30'},
                       {'nice': '5', 'cpu': 'eighty', 'time': '30'},
                       {'nice': '5', 'cpu': '80', 'time': '30 seconds'},
                       {'nice': '5', 'cpu': '80'},
                       {'nice': '99', 'cpu': '80', 'time': '30'},
                       {'nice': ['5'], 'cpu': '80', 'time': '30'}):
            answer = self.save(**values)
            self.assertEqual(0, answer['status'], values)
            self.assertIn('whole number', answer['error_message'])
            self.assertEqual({'nice': 5, 'cpu': 80, 'time': 30}, self.stored())


class BackupTests(Case):
    def backup(self):
        return backupUtilities({'domain': 'example.com', 'tempStatusPath': os.path.join(self.folder, 'status')})

    def test_a_backup_takes_saved_numbers(self):
        with open(self.path, 'w') as target:
            target.write('{"nice": "5", "cpu": "80", "time": "30"}')
        job = self.backup()
        job.useCloudBackupSettings()
        self.assertEqual((5, 80, 30), (job.nice, job.cpu, job.time))

    def test_a_backup_takes_the_defaults_when_the_file_holds_anything_else(self):
        with open(self.path, 'w') as target:
            target.write('{"nice": "5 and more words", "cpu": "80", "time": "30"}')
        job = self.backup()
        job.useCloudBackupSettings()
        self.assertEqual((10, 1000, 10), (job.nice, job.cpu, job.time))

    def run_data_step(self, nice):
        job = self.backup()
        job.nice, job.cpu, job.time = nice, 1000, 10
        job.BackupPath = os.path.join(self.folder, 'backup-example.com')
        os.makedirs(job.BackupPath)
        job.website = mock.Mock()
        job.website.childdomains_set.all.return_value = []
        with mock.patch.object(backup_module.ProcessUtilities, 'executioner') as run, \
                mock.patch.object(job, 'CheckIfSleepNeeded'):
            result = job.BackupData()
        return result, [call[0][0] for call in run.call_args_list]

    def test_the_copy_command_of_a_backup(self):
        result, commands = self.run_data_step(7)
        self.assertEqual((1, None), result)
        self.assertIn('nice -n 7 cp -Rp /home/example.com %s/backup-example.com/data' % self.folder, commands)

    def test_the_copy_command_is_not_run_with_anything_but_a_number(self):
        result, commands = self.run_data_step('7 and more words')
        self.assertEqual(0, result[0])
        self.assertFalse([command for command in commands if command.startswith('nice')])


if __name__ == '__main__':
    unittest.main()
