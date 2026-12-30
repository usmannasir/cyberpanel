"""The upgrade writes the hand-over to Apache only into a plain file of the website itself."""
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from ApachController import proxyHtaccess

OLD = 'REWRITERULE ^(.*)$ HTTP://apachebackend/$1 [P]'


class RepairTests(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.home = Path(scratch.name) / 'example.com'
        self.root = self.home / 'public_html'
        self.root.mkdir(parents=True)
        self.file = self.root / '.htaccess'
        self.other = Path(scratch.name) / 'other.txt'
        self.other.write_text(OLD)
        self.owner = mock.patch('os.fchown').start()
        self.addCleanup(mock.patch.stopall)

    def repair(self):
        return proxyHtaccess.repair(str(self.home), 5005, 5005)

    def test_an_old_file_is_replaced_and_keeps_its_owner_and_mode(self):
        self.file.write_text(OLD + '\n' * 5000)
        self.file.chmod(0o640)
        self.assertEqual('fixed', self.repair())
        self.assertEqual(proxyHtaccess.CONTENT, self.file.read_text())
        self.assertEqual(0o640, self.file.stat().st_mode & 0o777)
        self.owner.assert_not_called()
        self.assertIsNone(self.repair())

    def test_a_missing_file_is_created_for_the_website(self):
        self.assertEqual('created', self.repair())
        self.assertEqual(proxyHtaccess.CONTENT, self.file.read_text())
        self.assertEqual(0o644, self.file.stat().st_mode & 0o777)
        self.owner.assert_called_once_with(mock.ANY, 5005, 5005)

    def test_rules_of_the_customer_stay(self):
        for content in ('', 'RewriteEngine On\nRewriteRule ^a$ /b [L]\n', proxyHtaccess.CONTENT):
            self.file.write_text(content)
            self.assertIsNone(self.repair())
            self.assertEqual(content, self.file.read_text())

    def test_a_link_in_place_of_the_file_is_left_alone(self):
        for target in (self.other, self.other.with_name('not there')):
            self.file.symlink_to(target)
            with self.assertRaises(OSError):
                self.repair()
            self.assertTrue(self.file.is_symlink())
            self.file.unlink()
        self.assertEqual(OLD, self.other.read_text())
        self.assertFalse(self.other.with_name('not there').exists())
        self.owner.assert_not_called()

    def test_a_second_name_of_another_file_is_left_alone(self):
        os.link(str(self.other), str(self.file))
        with self.assertRaises(OSError):
            self.repair()
        self.assertEqual(OLD, self.other.read_text())

    def test_a_link_in_place_of_the_folder_is_left_alone(self):
        elsewhere = self.home.with_name('elsewhere')
        self.root.rmdir()
        elsewhere.mkdir()
        self.root.symlink_to(elsewhere)
        with self.assertRaises(OSError):
            self.repair()
        self.assertEqual([], os.listdir(str(elsewhere)))

    def test_the_upgrade_uses_it_and_changes_no_owner_by_name(self):
        source = (Path(__file__).resolve().parents[1] / 'plogical/upgrade.py').read_text()
        body = source[source.index('# Fix 3: Create/Update .htaccess files ONLY'):]
        body = body[:body.index('missing .htaccess files.')]
        self.assertIn('proxyHtaccess.repair(', body)
        self.assertNotIn('public_html/.htaccess', body)
        self.assertNotIn('chown', body)


if __name__ == '__main__':
    unittest.main()
