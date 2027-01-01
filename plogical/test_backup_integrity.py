import io
import os
import tarfile
import tempfile
from unittest import TestCase
from unittest.mock import patch

from plogical.backupExcludes import rsync_exclude_arguments
from plogical.backupIntegrity import (
    UnsafeArchiveError,
    archive_is_ready,
    archive_is_valid,
    backup_process_is_running,
    resolve_archive_path,
    safe_extract,
)


class BackupProcessDetectionTests(TestCase):
    def test_matches_only_the_requested_domain_worker(self):
        processes = 'python startBackup /home/other.example/backup/status'
        self.assertFalse(backup_process_is_running(processes, 'wanted.example'))
        self.assertTrue(backup_process_is_running(processes, 'other.example'))

    def test_rejects_domain_text_without_a_backup_worker(self):
        self.assertFalse(backup_process_is_running(
            'tail -f /home/example.com/backup/status', 'example.com'))


class BackupArchiveReadinessTests(TestCase):

    def test_site_archive_excludes_backup_repositories(self):
        exclusions = rsync_exclude_arguments()
        self.assertIn('--exclude=incbackup', exclusions)
        self.assertIn('--exclude=incrementalbackups', exclusions)
        self.assertIn('--exclude=backup', exclusions)
    @patch('plogical.backupIntegrity.time.sleep')
    @patch('plogical.backupIntegrity.os.path.exists', return_value=True)
    @patch('plogical.backupIntegrity.os.path.getsize', side_effect=[10, 20, 20, 20])
    @patch('plogical.backupIntegrity.archive_is_valid', return_value=True)
    def test_archive_must_be_stable_across_three_checks(
            self, archive_valid, getsize, exists, sleep):
        self.assertTrue(archive_is_ready(
            '/tmp/backup.tar.gz', settle_seconds=1, max_wait_seconds=5, stable_checks=3
        ))
        self.assertEqual(getsize.call_count, 4)
        archive_valid.assert_called_once_with('/tmp/backup.tar.gz')

    @patch('plogical.backupIntegrity.time.sleep')
    @patch('plogical.backupIntegrity.os.path.exists', return_value=True)
    @patch('plogical.backupIntegrity.os.path.getsize', return_value=0)
    def test_empty_archive_is_rejected(self, getsize, exists, sleep):
        self.assertFalse(archive_is_ready(
            '/tmp/backup.tar.gz', settle_seconds=1, max_wait_seconds=2, stable_checks=3
        ))

    @patch('plogical.backupIntegrity.os.path.exists')
    def test_resolves_reported_archive_path(self, exists):
        expected = '/home/example.com/backup/backup-example.com.tar.gz'
        exists.side_effect = lambda path: path == expected

        self.assertEqual(
            resolve_archive_path(
                'example.com', '/tmp/missing-backup', 'backup-example.com'
            ),
            expected
        )

    def test_corrupt_archive_is_rejected(self):
        with tempfile.NamedTemporaryFile(suffix='.tar.gz') as archive:
            archive.write(b'not a tar archive')
            archive.flush()
            self.assertFalse(archive_is_valid(archive.name))

    def test_complete_archive_is_accepted(self):
        with tempfile.NamedTemporaryFile(suffix='.tar.gz') as archive:
            with tarfile.open(fileobj=archive, mode='w:gz') as tar:
                content = b'backup content'
                member = tarfile.TarInfo('metadata.txt')
                member.size = len(content)
                tar.addfile(member, io.BytesIO(content))
            archive.flush()
            self.assertTrue(archive_is_valid(archive.name))

    @patch('plogical.backupIntegrity.os.path.exists', return_value=False)
    def test_reported_archive_path_rejects_parent_components(self, exists):
        self.assertIsNone(
            resolve_archive_path(
                'example.com', None, '../../../../tmp/unrelated'
            )
        )
        exists.assert_not_called()

    def test_safe_extract_accepts_regular_backup_content(self):
        with tempfile.TemporaryDirectory() as test_dir:
            archive_path = os.path.join(test_dir, 'backup.tar.gz')
            destination = os.path.join(test_dir, 'restore')
            with tarfile.open(archive_path, mode='w:gz') as archive:
                content = b'backup content'
                member = tarfile.TarInfo('public_html/index.html')
                member.size = len(content)
                archive.addfile(member, io.BytesIO(content))
            with tarfile.open(archive_path, mode='r:*') as archive:
                safe_extract(archive, destination)
            with open(os.path.join(destination, 'public_html/index.html'), 'rb') as restored:
                self.assertEqual(b'backup content', restored.read())

    @patch('plogical.backupIntegrity.sys.version_info', (3, 11))
    def test_safe_extract_supports_python_before_data_filter(self):
        with tempfile.TemporaryDirectory() as test_dir:
            archive_path = os.path.join(test_dir, 'backup.tar.gz')
            destination = os.path.join(test_dir, 'restore')
            with tarfile.open(archive_path, mode='w:gz') as archive:
                content = b'legacy runtime content'
                member = tarfile.TarInfo('public_html/index.html')
                member.size = len(content)
                member.uid = 1234
                member.gid = 1234
                member.mode = 0o4755
                archive.addfile(member, io.BytesIO(content))
            with tarfile.open(archive_path, mode='r:*') as archive:
                safe_extract(archive, destination)
            restored_path = os.path.join(destination, 'public_html/index.html')
            with open(restored_path, 'rb') as restored:
                self.assertEqual(b'legacy runtime content', restored.read())
            self.assertEqual(0, os.stat(restored_path).st_mode & 0o7000)

    @patch('plogical.backupIntegrity.sys.version_info', (3, 8))
    def test_legacy_extract_ignores_archive_owner_names_and_preserves_private_modes(self):
        with tempfile.TemporaryDirectory() as test_dir:
            archive_path = os.path.join(test_dir, 'backup.tar.gz')
            destination = os.path.join(test_dir, 'restore')
            with tarfile.open(archive_path, mode='w:gz') as archive:
                directory = tarfile.TarInfo('private')
                directory.type = tarfile.DIRTYPE
                directory.uid, directory.gid = 1234, 2345
                directory.uname, directory.gname = 'archive-owner', 'archive-group'
                directory.mode = 0o2770
                archive.addfile(directory)
                member = tarfile.TarInfo('private/secret.txt')
                member.uid, member.gid = 1234, 2345
                member.uname, member.gname = 'archive-owner', 'archive-group'
                member.mode = 0o4600
                member.size = len(b'private fixture')
                archive.addfile(member, io.BytesIO(b'private fixture'))
            with tarfile.open(archive_path, mode='r:*') as archive:
                with patch('tarfile.grp.getgrnam', side_effect=AssertionError('Archive group lookup')), \
                        patch('tarfile.pwd.getpwnam', side_effect=AssertionError('Archive user lookup')):
                    safe_extract(archive, destination)
                # Sanitization must not mutate the source archive metadata.
                original = archive.getmember('private/secret.txt')
                self.assertEqual((1234, 2345, 'archive-owner', 'archive-group'),
                                 (original.uid, original.gid, original.uname, original.gname))
            for name, mode in (('private', 0o770), ('private/secret.txt', 0o600)):
                info = os.stat(os.path.join(destination, name))
                self.assertEqual((os.geteuid(), os.getegid()), (info.st_uid, info.st_gid))
                self.assertEqual(mode, info.st_mode & 0o7777)
            with open(os.path.join(destination, 'private/secret.txt'), 'rb') as restored:
                self.assertEqual(b'private fixture', restored.read())

    def test_safe_extract_rejects_parent_traversal(self):
        with tempfile.TemporaryDirectory() as test_dir:
            archive_path = os.path.join(test_dir, 'backup.tar.gz')
            destination = os.path.join(test_dir, 'restore')
            escaped_path = os.path.join(test_dir, 'escaped.txt')
            with tarfile.open(archive_path, mode='w:gz') as archive:
                content = b'escaped'
                member = tarfile.TarInfo('../escaped.txt')
                member.size = len(content)
                archive.addfile(member, io.BytesIO(content))
            with tarfile.open(archive_path, mode='r:*') as archive:
                with self.assertRaises(UnsafeArchiveError):
                    safe_extract(archive, destination)
            self.assertFalse(os.path.exists(escaped_path))

    def test_safe_extract_rejects_links_outside_destination(self):
        with tempfile.TemporaryDirectory() as test_dir:
            archive_path = os.path.join(test_dir, 'backup.tar.gz')
            destination = os.path.join(test_dir, 'restore')
            with tarfile.open(archive_path, mode='w:gz') as archive:
                member = tarfile.TarInfo('public_html/config-link')
                member.type = tarfile.SYMTYPE
                member.linkname = '../../../etc/passwd'
                archive.addfile(member)
            with tarfile.open(archive_path, mode='r:*') as archive:
                with self.assertRaises(UnsafeArchiveError):
                    safe_extract(archive, destination)

    def test_safe_extract_accepts_links_inside_destination(self):
        with tempfile.TemporaryDirectory() as test_dir:
            archive_path = os.path.join(test_dir, 'backup.tar.gz')
            destination = os.path.join(test_dir, 'restore')
            with tarfile.open(archive_path, mode='w:gz') as archive:
                content = b'backup content'
                target = tarfile.TarInfo('public_html/config.php')
                target.size = len(content)
                archive.addfile(target, io.BytesIO(content))
                link = tarfile.TarInfo('public_html/current-config.php')
                link.type = tarfile.SYMTYPE
                link.linkname = 'config.php'
                archive.addfile(link)
            with tarfile.open(archive_path, mode='r:*') as archive:
                safe_extract(archive, destination)
            with open(os.path.join(destination, 'public_html/current-config.php'), 'rb') as restored:
                self.assertEqual(b'backup content', restored.read())

    def test_safe_extract_rejects_hard_links_outside_destination(self):
        with tempfile.TemporaryDirectory() as test_dir:
            archive_path = os.path.join(test_dir, 'backup.tar.gz')
            destination = os.path.join(test_dir, 'restore')
            with tarfile.open(archive_path, mode='w:gz') as archive:
                member = tarfile.TarInfo('public_html/config-link')
                member.type = tarfile.LNKTYPE
                member.linkname = '../outside.txt'
                archive.addfile(member)
            with tarfile.open(archive_path, mode='r:*') as archive:
                with self.assertRaises(UnsafeArchiveError):
                    safe_extract(archive, destination)

    def test_safe_extract_rejects_special_files(self):
        with tempfile.TemporaryDirectory() as test_dir:
            archive_path = os.path.join(test_dir, 'backup.tar.gz')
            destination = os.path.join(test_dir, 'restore')
            with tarfile.open(archive_path, mode='w:gz') as archive:
                member = tarfile.TarInfo('public_html/named-pipe')
                member.type = tarfile.FIFOTYPE
                archive.addfile(member)
            with tarfile.open(archive_path, mode='r:*') as archive:
                with self.assertRaises(UnsafeArchiveError):
                    safe_extract(archive, destination)

    def test_safe_extract_rejects_existing_symlink_escape(self):
        with tempfile.TemporaryDirectory() as test_dir:
            archive_path = os.path.join(test_dir, 'backup.tar.gz')
            destination = os.path.join(test_dir, 'restore')
            outside = os.path.join(test_dir, 'outside')
            os.makedirs(destination)
            os.makedirs(outside)
            os.symlink(outside, os.path.join(destination, 'public_html'))
            with tarfile.open(archive_path, mode='w:gz') as archive:
                content = b'escaped'
                member = tarfile.TarInfo('public_html/index.html')
                member.size = len(content)
                archive.addfile(member, io.BytesIO(content))
            with tarfile.open(archive_path, mode='r:*') as archive:
                with self.assertRaises(UnsafeArchiveError):
                    safe_extract(archive, destination)
            self.assertFalse(os.path.exists(os.path.join(outside, 'index.html')))


def _entry(name, kind='file', target='', content=b'content of the file'):
    return name, kind, target, content


def _write_archive(path, entries):
    kinds = {'dir': tarfile.DIRTYPE, 'link': tarfile.SYMTYPE, 'hard': tarfile.LNKTYPE}
    with tarfile.open(path, mode='w:gz') as archive:
        for name, kind, target, content in entries:
            member = tarfile.TarInfo(name)
            member.mtime = 1700000000
            if kind == 'file':
                member.size = len(content)
                member.mode = 0o644
                archive.addfile(member, io.BytesIO(content))
                continue
            member.type = kinds[kind]
            member.mode = 0o755
            member.linkname = target
            archive.addfile(member)


class ArchiveLinkTests(TestCase):
    """Links that an archive brings along itself. Runs as this Python version really extracts."""

    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.room = os.path.join(self.folder.name, 'room')
        self.destination = os.path.join(self.room, 'inner', 'restore')
        os.makedirs(os.path.join(self.room, 'inner'))
        self.archive_path = os.path.join(self.folder.name, 'backup.tar.gz')

    def restore(self, entries):
        _write_archive(self.archive_path, entries)
        with tarfile.open(self.archive_path, mode='r:*') as archive:
            safe_extract(archive, self.destination)

    def outside(self):
        """Every name outside the restore directory, links included."""
        found = []
        for base, folders, files in os.walk(self.room):
            if base == self.destination:
                folders[:] = []
                continue
            found.extend(os.path.relpath(os.path.join(base, name), self.room) for name in folders + files)
        return sorted(found)

    def links_inside(self):
        found = []
        for base, folders, files in os.walk(self.destination):
            found.extend(name for name in folders + files if os.path.islink(os.path.join(base, name)))
        return sorted(found)

    def assertRefused(self, entries):
        for order in (list(entries), list(reversed(entries))):
            with self.assertRaises(UnsafeArchiveError):
                self.restore(order)
            self.assertEqual(['inner', 'inner/restore'], self.outside())
            self.assertEqual([], self.links_inside())

    # --- refused

    def test_entry_below_a_link_of_the_archive_is_refused(self):
        self.assertRefused([
            _entry('site', 'dir'),
            _entry('site/real', 'dir'),
            _entry('site/current', 'link', 'real'),
            _entry('site/current/index.html'),
        ])

    def test_links_that_only_together_lead_outside_are_refused(self):
        # Each link alone stays inside as long as the other one is not there yet.
        self.assertRefused([
            _entry('site', 'dir'),
            _entry('site/up', 'link', '..'),
            _entry('way', 'link', 'site/up/..'),
        ])

    def test_longer_chain_of_links_is_refused(self):
        self.assertRefused([
            _entry('a', 'dir'),
            _entry('a/b', 'dir'),
            _entry('a/b/one', 'link', '..'),
            _entry('a/two', 'link', 'b/one/..'),
            _entry('three', 'link', 'a/two/..'),
        ])

    def test_file_below_links_that_lead_outside_is_refused_and_not_written(self):
        self.assertRefused([
            _entry('site', 'dir'),
            _entry('site/up', 'link', '..'),
            _entry('way', 'link', 'site/up/..'),
            _entry('way/written.txt'),
        ])

    def test_link_named_twice_is_refused(self):
        self.assertRefused([
            _entry('site', 'dir'),
            _entry('site/name', 'link', 'first'),
            _entry('site/name', 'link', 'second'),
        ])

    def test_link_and_folder_of_the_same_name_are_refused(self):
        self.assertRefused([
            _entry('site', 'dir'),
            _entry('site/name', 'link', '.'),
            _entry('site/name', 'dir'),
        ])

    def test_hard_link_to_a_file_the_archive_does_not_hold_is_refused(self):
        os.makedirs(self.destination)
        with open(os.path.join(self.destination, 'already-there.txt'), 'w') as handle:
            handle.write('not from the archive')
        with self.assertRaises(UnsafeArchiveError):
            self.restore([_entry('copy.txt', 'hard', 'already-there.txt')])
        self.assertFalse(os.path.exists(os.path.join(self.destination, 'copy.txt')))

    def test_hard_link_through_a_link_of_the_archive_is_refused(self):
        self.assertRefused([
            _entry('site', 'dir'),
            _entry('site/up', 'link', '..'),
            _entry('copy.txt', 'hard', 'site/up/anything.txt'),
        ])

    def test_second_name_of_a_link_that_leads_outside_is_refused(self):
        self.assertRefused([
            _entry('site', 'dir'),
            _entry('site/up', 'link', '..'),
            _entry('way', 'link', 'site/up/..'),
            _entry('again', 'hard', 'way'),
        ])

    def test_absolute_link_is_refused(self):
        self.assertRefused([_entry('site', 'dir'), _entry('site/name', 'link', '/etc')])

    # --- ordinary backups

    def test_links_of_an_ordinary_website_are_restored(self):
        self.restore([
            _entry('public_html', 'dir'),
            _entry('public_html/current', 'link', 'releases/v2'),
            _entry('public_html/releases', 'dir'),
            _entry('public_html/releases/v2', 'dir'),
            _entry('public_html/releases/v2/index.php', content=b'second release'),
            _entry('public_html/releases/v2/shared', 'link', '../../shared'),
            _entry('public_html/shared', 'dir'),
            _entry('public_html/shared/settings.php', content=b'settings'),
            _entry('public_html/index.php', 'link', 'current/index.php'),
            _entry('public_html/missing', 'link', 'not-there-yet'),
            _entry('public_html/top', 'link', '..'),
        ])
        site = os.path.join(self.destination, 'public_html')
        self.assertEqual('releases/v2', os.readlink(os.path.join(site, 'current')))
        self.assertEqual('../../shared', os.readlink(os.path.join(site, 'releases/v2/shared')))
        self.assertEqual('not-there-yet', os.readlink(os.path.join(site, 'missing')))
        self.assertEqual('..', os.readlink(os.path.join(site, 'top')))
        with open(os.path.join(site, 'index.php'), 'rb') as handle:
            self.assertEqual(b'second release', handle.read())
        with open(os.path.join(site, 'current/shared/settings.php'), 'rb') as handle:
            self.assertEqual(b'settings', handle.read())
        self.assertEqual(['inner', 'inner/restore'], self.outside())

    def test_hard_links_of_an_ordinary_website_are_restored(self):
        self.restore([
            _entry('public_html', 'dir'),
            _entry('public_html/copy.txt', 'hard', 'public_html/first.txt'),
            _entry('public_html/first.txt', content=b'one file, two names'),
            _entry('public_html/link', 'link', 'first.txt'),
            _entry('public_html/link-again', 'hard', 'public_html/link'),
        ])
        site = os.path.join(self.destination, 'public_html')
        for name in ('first.txt', 'copy.txt', 'link', 'link-again'):
            with open(os.path.join(site, name), 'rb') as handle:
                self.assertEqual(b'one file, two names', handle.read())
        self.assertEqual(os.stat(os.path.join(site, 'first.txt')).st_ino,
                         os.stat(os.path.join(site, 'copy.txt')).st_ino)
        self.assertTrue(os.path.islink(os.path.join(site, 'link-again')))

    def test_restore_over_an_earlier_restore_works(self):
        entries = [
            _entry('public_html', 'dir'),
            _entry('public_html/index.php', content=b'page'),
            _entry('public_html/current', 'link', 'index.php'),
        ]
        self.restore(entries)
        self.restore(entries)
        with open(os.path.join(self.destination, 'public_html/current'), 'rb') as handle:
            self.assertEqual(b'page', handle.read())

    def test_folders_keep_the_time_of_the_archive(self):
        self.restore([
            _entry('public_html', 'dir'),
            _entry('public_html/index.php'),
            _entry('public_html/current', 'link', 'index.php'),
        ])
        self.assertEqual(1700000000, int(os.stat(os.path.join(self.destination, 'public_html')).st_mtime))

    def test_archive_made_by_tar_of_a_real_folder_is_restored(self):
        source = os.path.join(self.folder.name, 'source')
        os.makedirs(os.path.join(source, 'public_html/app/cache'))
        with open(os.path.join(source, 'public_html/app/run.php'), 'w') as handle:
            handle.write('run')
        os.symlink('app/run.php', os.path.join(source, 'public_html/run.php'))
        os.symlink('app', os.path.join(source, 'public_html/application'))
        os.link(os.path.join(source, 'public_html/app/run.php'), os.path.join(source, 'public_html/app/run2.php'))
        with tarfile.open(self.archive_path, mode='w:gz') as archive:
            archive.add(source, arcname='.')
        with tarfile.open(self.archive_path, mode='r:*') as archive:
            safe_extract(archive, self.destination)
        site = os.path.join(self.destination, 'public_html')
        self.assertEqual('app', os.readlink(os.path.join(site, 'application')))
        for name in ('run.php', 'application/run.php', 'app/run2.php'):
            with open(os.path.join(site, name)) as handle:
                self.assertEqual('run', handle.read())
        self.assertTrue(os.path.isdir(os.path.join(site, 'app/cache')))


class ArchiveLinkTestsOlderPythonPath(ArchiveLinkTests):
    """The same archives through the path that Python versions before 3.12 take."""

    def setUp(self):
        super().setUp()
        version = patch('plogical.backupIntegrity.sys.version_info', (3, 8))
        version.start()
        self.addCleanup(version.stop)
