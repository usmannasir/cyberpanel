"""The verification settings of a website are kept in one file named after the website, and nowhere else."""
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from emailMarketing import verifySettings

ROOT = Path(__file__).resolve().parents[1]
NOT_A_WEBSITE_NAME = ('../outside', '../../outside.json', 'a/b', '/etc/outside', '', '.', '..', 'x/../y',
                      'example.com/', '.hidden', 'a b', 'a\nb', 'a\x00b', None, 5, ['example.com'],
                      {'name': 'example.com'}, 'x' * 300)
SETTINGS = {'domain': 'example.com', 'rotation': 'IPv4', 'delay': 'Enable', 'delayAfter': '10',
            'delayTime': '5', 'ipv4': '192.0.2.1,192.0.2.2', 'ipv6': None}


class Case(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.home = scratch.name
        for name, value in (('HOME', self.home), ('FOLDER', self.home + '/configureVerify')):
            patcher = mock.patch.object(verifySettings, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def everything(self):
        return sorted(os.path.relpath(os.path.join(folder, name), self.home)
                      for folder, _, names in os.walk(self.home) for name in names)


class SettingsFileTests(Case):
    def test_settings_are_saved_and_loaded_for_a_website(self):
        verifySettings.save('example.com', SETTINGS)
        self.assertEqual(['configureVerify/example.com'], self.everything())
        expected = dict((name, value) for name, value in SETTINGS.items() if value is not None)
        self.assertEqual(expected, verifySettings.load('example.com'))
        self.assertIsNone(verifySettings.load('other.example.com'))

    def test_only_the_known_fields_are_stored(self):
        more = dict(SETTINGS, nice='10', anything={'else': 1})
        verifySettings.save('example.com', more)
        self.assertEqual(sorted(name for name, value in SETTINGS.items() if value is not None),
                         sorted(verifySettings.load('example.com')))

    def test_the_stored_name_is_the_checked_one(self):
        verifySettings.save('example.com', dict(SETTINGS, domain='other.example.com'))
        self.assertEqual('example.com', verifySettings.load('example.com')['domain'])

    def test_no_path_is_made_from_anything_but_a_website_name(self):
        for name in NOT_A_WEBSITE_NAME:
            with self.assertRaises(ValueError, msg=repr(name)):
                verifySettings.settings_path(name)
            with self.assertRaises(ValueError, msg=repr(name)):
                verifySettings.save(name, SETTINGS)
            self.assertIsNone(verifySettings.load(name))
        self.assertEqual([], self.everything())
        self.assertEqual([], os.listdir(self.home))

    def test_a_value_that_is_not_plain_is_refused(self):
        for value in (['192.0.2.1'], {'a': 1}, True, 'x' * 5000):
            with self.assertRaises(ValueError, msg=repr(value)[:40]):
                verifySettings.save('example.com', dict(SETTINGS, ipv4=value))
        self.assertEqual([], self.everything())

    def test_a_file_written_by_an_earlier_release_is_still_read(self):
        os.mkdir(verifySettings.FOLDER)
        with open(os.path.join(verifySettings.FOLDER, 'example.com'), 'w') as target:
            target.write(json.dumps(SETTINGS))
        self.assertEqual('Enable', verifySettings.load('example.com')['delay'])

    def test_a_file_that_is_not_settings_counts_as_none(self):
        os.mkdir(verifySettings.FOLDER)
        for content in ('not json', '[1, 2]', ''):
            with open(os.path.join(verifySettings.FOLDER, 'example.com'), 'w') as target:
                target.write(content)
            self.assertIsNone(verifySettings.load('example.com'))

    def test_the_settings_file_is_never_written_through_a_link(self):
        os.mkdir(verifySettings.FOLDER)
        outside = os.path.join(self.home, 'outside')
        with open(outside, 'w') as target:
            target.write('kept')
        os.symlink(outside, os.path.join(verifySettings.FOLDER, 'example.com'))
        with self.assertRaises(OSError):
            verifySettings.save('example.com', SETTINGS)
        with open(outside) as source:
            self.assertEqual('kept', source.read())


class ProgressFileTests(Case):
    def test_the_progress_file_of_a_run(self):
        self.assertEqual(self.home + '/example.com/My-List_1',
                         verifySettings.status_path('example.com', 'My-List_1'))

    def test_no_progress_path_from_other_names(self):
        for name in ('', '.', '..', '../x', 'a/b', '/x', 'a\x00b', None, 5):
            with self.assertRaises(ValueError, msg=repr(name)):
                verifySettings.status_path('example.com', name)
        for name in NOT_A_WEBSITE_NAME:
            with self.assertRaises(ValueError, msg=repr(name)):
                verifySettings.status_path(name, 'list')


class EveryUserOfTheFileTests(unittest.TestCase):
    def test_the_page_and_the_run_make_no_path_of_their_own(self):
        for name in ('emailMarketing/emailMarketingManager.py', 'emailMarketing/emailMarketing.py'):
            source = (ROOT / name).read_text(encoding='utf-8')
            self.assertNotIn('configureVerifyPath', source, name)
            self.assertNotIn("'/home/cyberpanel/' + domain", source, name)
            self.assertIn('verifySettings.', source, name)


if __name__ == '__main__':
    unittest.main()
