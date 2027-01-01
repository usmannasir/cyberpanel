"""The cloud backup settings are three whole numbers inside their ranges, whoever wrote the file."""
import json
import os
import tempfile
import unittest
from pathlib import Path

from plogical import cloudBackupSettings

ROOT = Path(__file__).resolve().parents[1]
NOT_A_NUMBER = ('10 and more words', '10;', 'ten', '', ' ', '1.5', '0x10', '1e2', '--1', '+5', '1 0', '5\n6',
                1.5, None, True, False, [10], {'value': 10}, '9999999')


class WholeNumberTests(unittest.TestCase):
    def test_numbers_inside_the_range_are_accepted_as_text_or_number(self):
        self.assertEqual(10, cloudBackupSettings.whole_number('nice', '10'))
        self.assertEqual(-5, cloudBackupSettings.whole_number('nice', -5))
        self.assertEqual(19, cloudBackupSettings.whole_number('nice', ' 19 '))
        self.assertEqual(1000, cloudBackupSettings.whole_number('cpu', '1000'))
        self.assertEqual(3600, cloudBackupSettings.whole_number('time', 3600))

    def test_anything_else_is_refused(self):
        for name in cloudBackupSettings.VALUES:
            for value in NOT_A_NUMBER:
                with self.assertRaises(ValueError, msg=(name, value)):
                    cloudBackupSettings.whole_number(name, value)

    def test_numbers_outside_the_range_are_refused(self):
        for name, value in (('nice', 20), ('nice', '-21'), ('cpu', 0), ('cpu', '1001'), ('time', 0), ('time', 3601)):
            with self.assertRaises(ValueError, msg=(name, value)):
                cloudBackupSettings.whole_number(name, value)

    def test_all_three_values_are_needed(self):
        with self.assertRaises(ValueError):
            cloudBackupSettings.checked({'nice': 10, 'cpu': 100})
        with self.assertRaises(ValueError):
            cloudBackupSettings.checked(['10', '100', '10'])


class StoredSettingsTests(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.path = os.path.join(scratch.name, 'CloudBackup.json')

    def store(self, content):
        with open(self.path, 'w') as target:
            target.write(content)

    def test_without_a_file_the_defaults_apply(self):
        self.assertEqual({'nice': 10, 'cpu': 1000, 'time': 10}, cloudBackupSettings.read(self.path))

    def test_written_settings_are_read_back_as_numbers(self):
        stored = cloudBackupSettings.write({'nice': '5', 'cpu': '80', 'time': '30'}, self.path)
        self.assertEqual({'nice': 5, 'cpu': 80, 'time': 30}, stored)
        self.assertEqual(stored, cloudBackupSettings.read(self.path))

    def test_only_the_three_values_are_stored(self):
        cloudBackupSettings.write({'nice': 5, 'cpu': 80, 'time': 30, 'controller': 'x', 'serverPassword': 'y'},
                                  self.path)
        with open(self.path) as source:
            self.assertEqual({'nice': 5, 'cpu': 80, 'time': 30}, json.loads(source.read()))

    def test_a_refused_value_changes_nothing(self):
        cloudBackupSettings.write({'nice': 5, 'cpu': 80, 'time': 30}, self.path)
        for value in NOT_A_NUMBER:
            with self.assertRaises(ValueError):
                cloudBackupSettings.write({'nice': value, 'cpu': 80, 'time': 30}, self.path)
        self.assertEqual({'nice': 5, 'cpu': 80, 'time': 30}, cloudBackupSettings.read(self.path))

    def test_a_file_with_anything_else_counts_as_not_set(self):
        for content in ('{"nice": "10 and more words", "cpu": "100", "time": "10"}',
                        '{"nice": 10, "cpu": 100}', '{"nice": 10, "cpu": 100, "time": [1]}',
                        '[10, 100, 10]', 'not json', '', '{"nice": 40, "cpu": 100, "time": 10}'):
            self.store(content)
            self.assertEqual(cloudBackupSettings.defaults(), cloudBackupSettings.read(self.path), content)

    def test_a_file_of_an_earlier_release_is_still_read(self):
        self.store('{"serverUserName": "admin", "controller": "saveCloudBackupSettings", '
                   '"nice": "15", "cpu": "70", "time": "20"}')
        self.assertEqual({'nice': 15, 'cpu': 70, 'time': 20}, cloudBackupSettings.read(self.path))


class EveryUserOfTheFileTests(unittest.TestCase):
    def test_no_reader_takes_a_value_from_the_file_unchecked(self):
        for name in ('plogical/backupUtilities.py', 'cloudAPI/cloudManager.py'):
            source = (ROOT / name).read_text(encoding='utf-8')
            self.assertNotIn("result['nice']", source, name)
            self.assertNotIn("json.loads(open(backupUtilities.CloudBackupConfigPath", source, name)
            self.assertIn('cloudBackupSettings.', source, name)
        backups = (ROOT / 'plogical/backupUtilities.py').read_text(encoding='utf-8')
        self.assertEqual(3, backups.count('self.useCloudBackupSettings()'))
        self.assertEqual(3, backups.count("'nice -n %s "))
        self.assertEqual(3, backups.count('% (int(self.nice), '))
        writer = (ROOT / 'cloudAPI/cloudManager.py').read_text(encoding='utf-8')
        self.assertNotIn('json.dumps(self.data)', writer.split('def saveCloudBackupSettings')[1].split('    def ')[0])


if __name__ == '__main__':
    unittest.main()
