"""Root moves or sends a scheduled backup's archive only when it is an ordinary file in real folders."""
import ast
import os
from pathlib import Path
import tempfile
from types import SimpleNamespace as NS
import unittest
from unittest import mock

from plogical.backupIntegrity import archive_is_plain_file

HERE = Path(__file__).parent


def method(path, cls_name, name, scope):
    tree = ast.parse((HERE / path).read_text())
    cls = next(n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == cls_name)
    node = next(n for n in cls.body if isinstance(n, ast.FunctionDef) and n.name == name)
    node.decorator_list = []
    exec(compile(ast.Module(body=[node], type_ignores=[]), path, 'exec'), scope)
    return scope[name]


class Folders(unittest.TestCase):
    def setUp(self):
        holder = tempfile.TemporaryDirectory()
        self.addCleanup(holder.cleanup)
        self.top = Path(os.path.realpath(holder.name))
        self.home = self.top / 'home' / 'example.com'
        self.backup = self.home / 'backup'
        self.backup.mkdir(parents=True)
        self.archive = self.backup / 'backup-example.com-01.02.2027_00-00-00.tar.gz'
        self.archive.write_bytes(b'archive')
        self.outside = self.top / 'outside'
        self.outside.mkdir()
        (self.outside / 'secret').write_text('not for a backup server')


class ArchiveTests(Folders):
    def test_an_ordinary_archive_is_taken(self):
        self.assertTrue(archive_is_plain_file(str(self.archive)))

    def test_a_link_in_place_of_the_archive_is_not_taken(self):
        self.archive.unlink()
        os.symlink(str(self.outside / 'secret'), str(self.archive))
        self.assertFalse(archive_is_plain_file(str(self.archive)))

    def test_a_second_name_of_another_file_is_not_taken(self):
        self.archive.unlink()
        os.link(str(self.outside / 'secret'), str(self.archive))
        self.assertFalse(archive_is_plain_file(str(self.archive)))

    def test_a_link_in_place_of_the_backup_folder_or_the_home_is_not_taken(self):
        (self.outside / self.archive.name).write_bytes(b'archive')
        self.archive.unlink()
        self.backup.rmdir()
        os.symlink(str(self.outside), str(self.backup))
        self.assertFalse(archive_is_plain_file(str(self.archive)))
        self.backup.unlink()
        self.home.rmdir()
        (self.outside / 'backup').mkdir()
        (self.outside / 'backup' / self.archive.name).write_bytes(b'archive')
        os.symlink(str(self.outside), str(self.home))
        self.assertFalse(archive_is_plain_file(str(self.archive)))

    def test_a_folder_a_missing_file_and_no_path_are_not_taken(self):
        self.assertFalse(archive_is_plain_file(str(self.backup)))
        self.assertFalse(archive_is_plain_file(str(self.backup / 'gone.tar.gz')))
        self.assertFalse(archive_is_plain_file(None))


class RemoteScheduleTests(Folders):
    def send(self):
        log = mock.Mock()
        schedule = NS(createLocalBackup=mock.Mock(return_value=(1, str(self.archive)[:-len('.tar.gz')])),
                      remoteBackupLogging=log, sendBackup=mock.Mock(), ERROR=1)
        create = method('backupSchedule.py', 'backupSchedule', 'createBackup',
                        {'backupSchedule': schedule, 'archive_is_plain_file': archive_is_plain_file, 'logging': mock.Mock()})
        return create('example.com', '192.0.2.10', '/tmp/log'), schedule, log

    def test_an_ordinary_archive_is_sent(self):
        result, schedule, log = self.send()
        self.assertEqual(1, result)
        schedule.sendBackup.assert_called_once_with(str(self.archive), '192.0.2.10', '/tmp/log', '22', 'root')

    def test_a_link_is_not_sent_and_the_website_counts_as_failed(self):
        self.archive.unlink()
        os.symlink(str(self.outside / 'secret'), str(self.archive))
        result, schedule, log = self.send()
        self.assertEqual(0, result)
        schedule.sendBackup.assert_not_called()
        self.assertIn('was not sent', log.call_args[0][1])
        self.assertEqual(1, log.call_args[0][2])


class LocalScheduleTests(unittest.TestCase):
    def test_the_archive_is_judged_before_it_is_moved_and_looked_at_again_after(self):
        text = (HERE / 'backupScheduleLocal.py').read_text()
        check = text.index('if not archive_is_plain_file(backupPath):')
        move = text.index("command = 'mv %s %s' % (backupPath, localBackupPath)")
        after = text.index('if os.path.islink(moved):')
        self.assertLess(check, move)
        self.assertLess(move, after)


if __name__ == '__main__':
    unittest.main()
