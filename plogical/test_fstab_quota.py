"""The real fstab helper on real files in a temporary folder; nothing is mounted."""
import os
from pathlib import Path
import re
import sys
import tempfile
import unittest

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from fstabQuota import RootQuota, with_root_quota

EXT4 = ('# <file system> <mount> <type> <options> <dump> <pass>\n'
        'UUID=11-22 /               ext4    errors=remount-ro 0       1\n'
        '/dev/sdb1\t/backup\text4\tdefaults,nofail\t0\t2\n'
        '/swapfile none swap sw 0 0\n')


class TextTests(unittest.TestCase):
    def test_only_the_root_line_gets_the_options(self):
        after = with_root_quota(EXT4)
        self.assertEqual(EXT4.replace('errors=remount-ro', 'errors=remount-ro,usrquota,grpquota'), after)

    def test_a_second_run_changes_nothing(self):
        once = with_root_quota(EXT4)
        self.assertEqual(once, with_root_quota(once))

    def test_options_without_defaults_keep_the_root_line(self):
        # The earlier code left this line out of the file.
        for options in ('rw,usrquota,grpquota', 'rw,relatime', 'ro', 'rw,usrjquota=aquota.user,grpjquota=aquota.group,jqfmt=vfsv0'):
            with self.subTest(options=options):
                after = with_root_quota('/dev/vda1 / ext4 %s 0 1\n' % options)
                self.assertEqual(1, len(re.findall(r'^/dev/vda1 / ext4 ', after, re.M)))
                self.assertIn(options, after)
                self.assertEqual(1, len(re.findall('usrj?quota', after)))

    def test_each_file_system_gets_its_own_options(self):
        self.assertIn('defaults,uquota 0 0', with_root_quota('/dev/vda1 / xfs defaults 0 0\n'))
        mixed = with_root_quota('/dev/vda1 / ext4 defaults 0 1\n/dev/vdb1 /data xfs defaults 0 0\n')
        self.assertEqual('/dev/vda1 / ext4 defaults,usrquota,grpquota 0 1\n/dev/vdb1 /data xfs defaults 0 0\n', mixed)
        for present in ('uquota', 'usrquota', 'quota'):
            line = '/dev/vda1 / xfs defaults,%s 0 0\n' % present
            self.assertEqual(line, with_root_quota(line))

    def test_comments_short_lines_and_a_missing_last_newline_stay(self):
        for text in ('# /dev/vda1 / ext4 defaults 0 1\n', '/dev/vda1 / ext4\n', '', '\n\n'):
            self.assertEqual(text, with_root_quota(text))
        self.assertEqual('/dev/vda1 / ext4 defaults,usrquota,grpquota', with_root_quota('/dev/vda1 / ext4 defaults'))


class FileTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        self.path = self.folder / 'fstab'
        self.path.write_text(EXT4)
        self.path.chmod(0o644)

    def quota(self):
        return RootQuota(str(self.path))

    def test_taking_back_ignores_an_old_backup_file(self):
        # The reported fault: a years-old copy came back over newer mounts.
        old = self.folder / 'fstab.bak'
        old.write_text('/dev/old / ext4 defaults 0 1\n/dev/removed /gone ext4 defaults 0 2\n')
        quota = self.quota()
        self.assertTrue(quota.add())
        self.assertIn('usrquota,grpquota', self.path.read_text())
        self.assertTrue(quota.take_back())
        self.assertEqual(EXT4, self.path.read_text())
        self.assertIn('/dev/removed', old.read_text())

    def test_nothing_was_added_so_nothing_is_taken_back(self):
        self.path.write_text(with_root_quota(EXT4))
        quota = self.quota()
        before = self.path.stat().st_ino
        self.assertFalse(quota.add())
        self.assertTrue(quota.take_back())
        self.assertEqual(with_root_quota(EXT4), self.path.read_text())
        self.assertEqual(before, self.path.stat().st_ino)

    def test_a_change_by_somebody_else_meanwhile_stays(self):
        quota = self.quota()
        quota.add()
        changed = self.path.read_text() + '/dev/new /new ext4 defaults 0 2\n'
        self.path.write_text(changed)
        self.assertFalse(quota.take_back())
        self.assertEqual(changed, self.path.read_text())

    def test_mode_and_every_byte_stay_and_no_other_file_is_left(self):
        content = '# Größe, диск, \u0688\u0633\u06a9 \n'.encode() + b'# \xff\xfe\r\n' + EXT4.encode()
        self.path.write_bytes(content)
        self.path.chmod(0o600)
        quota = self.quota()
        quota.add()
        self.assertEqual(content.replace(b'remount-ro', b'remount-ro,usrquota,grpquota'), self.path.read_bytes())
        self.assertEqual(0o600, self.path.stat().st_mode & 0o777)
        quota.take_back()
        self.assertEqual(content, self.path.read_bytes())
        self.assertEqual(['fstab'], os.listdir(str(self.folder)))

    def test_a_link_stays_a_link(self):
        real = self.folder / 'real'
        self.path.rename(real)
        self.path.symlink_to(real)
        self.quota().add()
        self.assertTrue(self.path.is_symlink())
        self.assertIn('usrquota', real.read_text())


class CallerTests(unittest.TestCase):
    """The upgrade and the installer use the helper and nothing else for this."""
    def test_no_old_copy_is_put_back_any_more(self):
        for name in ('plogical/upgrade.py', 'install/install.py'):
            with self.subTest(name=name):
                source = (HERE.parent / name).read_text(encoding='utf-8')
                self.assertNotIn("fstab_path + '.bak'", source)
                self.assertNotIn('os.remove(fstab_path)', source)
                body = source[source.index('def installQuota('):source.index('def restore_fstab(')]
                added = body.index('edit_fstab(')
                self.assertGreater(body.index('restore_fstab()'), added)


if __name__ == '__main__':
    unittest.main()
