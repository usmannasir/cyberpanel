"""An old-format backup is restored only into a document root that is a real folder."""
import os
from pathlib import Path
import unittest

from plogical.backupIntegrity import UnsafeArchiveError, require_real_directory
from plogical.test_backup_archive_plain_file import Folders

HERE = Path(__file__).parent


class RestoreFolderTests(Folders):
    def test_a_real_folder_and_a_folder_that_does_not_exist_yet_are_accepted(self):
        (self.home / 'public_html').mkdir()
        require_real_directory(str(self.home / 'public_html'))
        require_real_directory(str(self.home / 'new_folder'))

    def test_a_link_or_a_file_in_place_of_the_folder_is_refused(self):
        target = self.home / 'public_html'
        os.symlink(str(self.outside), str(target))
        with self.assertRaises(UnsafeArchiveError):
            require_real_directory(str(target))
        target.unlink()
        os.symlink(str(self.top / 'nowhere'), str(target))
        with self.assertRaises(UnsafeArchiveError):
            require_real_directory(str(target))
        target.unlink()
        target.write_text('a file')
        with self.assertRaises(UnsafeArchiveError):
            require_real_directory(str(target))
        self.assertEqual(['secret'], os.listdir(str(self.outside)))

    def test_a_link_in_place_of_the_home_is_refused(self):
        self.archive.unlink()
        self.backup.rmdir()
        self.home.rmdir()
        (self.outside / 'public_html').mkdir()
        os.symlink(str(self.outside), str(self.home))
        with self.assertRaises(UnsafeArchiveError):
            require_real_directory(str(self.home / 'public_html'))

    def test_an_old_format_restore_asks_before_it_extracts(self):
        text = (HERE / 'backupUtilities.py').read_text()
        ask = text.index('require_real_directory(websiteHome)')
        self.assertLess(ask, text.index('safe_extract(tar, websiteHome)'))
        self.assertLess(text.index('if not twoPointO:', ask - 80), ask)



if __name__ == '__main__':
    unittest.main()
