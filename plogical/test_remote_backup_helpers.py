"""Remote (SFTP) scheduled backups: retention, folder creation and uploads.

Everything here runs against stand-ins; no destination, panel or database.
"""
import posixpath
import stat
import unittest

from plogical.normalBackupUtilities import (
    backup_failure_detail,
    backup_failure_notice,
    backup_job_has_sites,
    combined_failure_reason,
    connect_backup_destination,
    domains_without_backup,
    prune_remote_backups,
    remote_backup_retention_days,
    remote_command_was_refused,
    remote_folder_exists,
    remote_retention_find_commands,
    remove_empty_remote_folder,
    run_upload_command,
    scp_upload_arguments,
    sftp_makedirs,
    ssh_transport_is_active,
    upload_backup_archive,
    website_of_archive,
)


DAY = 86400
NOW = 1800000000
CURRENT_RUN = '12.14.2026_01-00-00'


class Attributes(object):
    def __init__(self, filename, kind, mtime, size):
        self.filename = filename
        self.st_mode = {'dir': stat.S_IFDIR | 0o755, 'file': stat.S_IFREG | 0o644,
                        'link': stat.S_IFLNK | 0o777}[kind]
        self.st_mtime = mtime
        self.st_size = size


class FakeSFTP(object):
    """A small remote tree: path -> (kind, modification time, size)."""

    def __init__(self):
        self.tree = {}
        self.calls = []
        self.fail_on = set()

    def add(self, path, kind='file', age_days=0, size=5000):
        path = posixpath.normpath(path)
        parent = posixpath.dirname(path)
        if parent and parent not in ('/', '.') and parent not in self.tree:
            self.add(parent, 'dir', age_days)
        self.tree[path] = (kind, NOW - age_days * DAY, size)
        return path

    def children(self, path):
        return sorted(name for name in self.tree if posixpath.dirname(name) == path)

    def listdir_attr(self, path):
        path = posixpath.normpath(path)
        self.calls.append(('listdir_attr', path))
        if self.tree.get(path, ('missing',))[0] != 'dir':
            raise IOError('No such folder: %s' % path)
        return [Attributes(posixpath.basename(name), *self.tree[name]) for name in self.children(path)]

    def stat(self, path):
        path = posixpath.normpath(path)
        if path not in self.tree:
            raise IOError('No such file: %s' % path)
        return Attributes(posixpath.basename(path), *self.tree[path])

    def mkdir(self, path):
        path = posixpath.normpath(path)
        self.calls.append(('mkdir', path))
        parent = posixpath.dirname(path)
        if parent not in ('', '/', '.') and self.tree.get(parent, ('missing',))[0] != 'dir':
            raise IOError('No parent for %s' % path)
        self.tree[path] = ('dir', NOW, 0)

    def remove(self, path):
        self.calls.append(('remove', path))
        if path in self.fail_on:
            raise IOError('Permission denied: %s' % path)
        if self.tree.get(path, ('missing',))[0] not in ('file', 'link'):
            raise IOError('Not a file: %s' % path)
        del self.tree[path]

    def rmdir(self, path):
        self.calls.append(('rmdir', path))
        if self.tree.get(path, ('missing',))[0] != 'dir' or self.children(path):
            raise IOError('Folder not empty: %s' % path)
        del self.tree[path]


def run_folder(sftp, name, age_days, domains=('example.com', 'shop.example.com'), base='cpbackups'):
    for domain in domains:
        sftp.add('%s/%s/backup-%s-%s.tar.gz' % (base, name, domain, name), 'file', age_days)
    return '%s/%s' % (base, name)


class RemoteRetentionTests(unittest.TestCase):
    def setUp(self):
        self.sftp = FakeSFTP()
        self.sftp.add('cpbackups', 'dir')

    def prune(self, days, base='cpbackups', **kwargs):
        kwargs.setdefault('now', NOW)
        kwargs.setdefault('current_run', CURRENT_RUN)
        return prune_remote_backups(self.sftp, base, days, **kwargs)

    def test_retention_off_or_invalid_touches_nothing(self):
        run_folder(self.sftp, '01.01.2026_01-00-00', 300)
        before = dict(self.sftp.tree)
        for value in (0, '0', None, '', 'Never', -3, '7 days', True):
            with self.subTest(value=value):
                result = self.prune(value)
                self.assertEqual([], result['removed_files'])
                self.assertEqual([], result['removed_folders'])
        self.assertEqual(before, self.sftp.tree)
        self.assertEqual([], self.sftp.calls)

    def test_retention_days_reads_the_stored_setting(self):
        self.assertEqual(7, remote_backup_retention_days('7'))
        self.assertEqual(0, remote_backup_retention_days('Never'))
        self.assertEqual(0, remote_backup_retention_days(None))

    def test_expired_runs_are_removed_and_recent_ones_kept(self):
        oldest = run_folder(self.sftp, '12.04.2026_01-00-00', 10)
        older = run_folder(self.sftp, '12.09.2026_01-00-00', 5)
        recent = run_folder(self.sftp, '12.13.2026_01-00-00', 1)

        result = self.prune(3)

        self.assertEqual(4, len(result['removed_files']))
        self.assertEqual(sorted([oldest, older]), sorted(result['removed_folders']))
        self.assertNotIn(oldest, self.sftp.tree)
        self.assertNotIn(older, self.sftp.tree)
        self.assertEqual(2, len(self.sftp.children(recent)))
        self.assertEqual('12.13.2026_01-00-00', result['kept_newest'])
        self.assertEqual([], result['errors'])

    def test_newest_set_survives_when_every_backup_is_expired(self):
        # Two weeks of failed nights: every set is past retention.
        oldest = run_folder(self.sftp, '11.10.2026_01-00-00', 34)
        newest = run_folder(self.sftp, '11.24.2026_01-00-00', 20)

        result = self.prune(7)

        self.assertNotIn(oldest, self.sftp.tree)
        self.assertEqual(2, len(self.sftp.children(newest)))
        self.assertEqual('11.24.2026_01-00-00', result['kept_newest'])
        self.assertEqual(2, len(result['removed_files']))

    def test_newest_set_is_judged_by_files_not_by_folder_names_or_empty_files(self):
        good = run_folder(self.sftp, '11.24.2026_01-00-00', 20)
        # A later night left only an empty file behind.
        self.sftp.add('cpbackups/11.30.2026_01-00-00/backup-example.com-11.30.2026_01-00-00.tar.gz',
                      'file', 14, size=0)

        result = self.prune(7)

        self.assertEqual('11.24.2026_01-00-00', result['kept_newest'])
        self.assertEqual(2, len(self.sftp.children(good)))
        self.assertNotIn('cpbackups/11.30.2026_01-00-00', self.sftp.tree)

    def test_each_website_keeps_its_newest_archive_when_a_later_run_was_partial(self):
        # An old complete set, then a night on which only one website was backed up.
        complete = run_folder(self.sftp, '11.24.2026_01-00-00', 20, domains=('a.example', 'b.example'))
        partial = run_folder(self.sftp, '12.04.2026_01-00-00', 10, domains=('a.example',))
        old_a = '%s/backup-a.example-11.24.2026_01-00-00.tar.gz' % complete
        old_b = '%s/backup-b.example-11.24.2026_01-00-00.tar.gz' % complete
        new_a = '%s/backup-a.example-12.04.2026_01-00-00.tar.gz' % partial

        result = self.prune(3)

        self.assertEqual([old_a], result['removed_files'])
        self.assertIn(old_b, self.sftp.tree)
        self.assertIn(new_a, self.sftp.tree)
        self.assertEqual(sorted([old_b, new_a]), result['kept_archives'])
        # The old folder still holds a kept archive, so it stays.
        self.assertEqual([], result['removed_folders'])
        self.assertIn(complete, self.sftp.tree)
        self.assertEqual([], result['errors'])

    def test_an_empty_archive_does_not_take_a_websites_protection(self):
        good = run_folder(self.sftp, '11.24.2026_01-00-00', 20, domains=('a.example',))
        self.sftp.add('cpbackups/12.04.2026_01-00-00/backup-a.example-12.04.2026_01-00-00.tar.gz',
                      'file', 10, size=0)
        self.sftp.add('cpbackups/12.04.2026_01-00-00/backup-b.example-12.04.2026_01-00-00.tar.gz',
                      'file', 10)

        result = self.prune(3)

        self.assertEqual(1, len(self.sftp.children(good)))
        self.assertEqual(['cpbackups/12.04.2026_01-00-00/backup-a.example-12.04.2026_01-00-00.tar.gz'],
                         result['removed_files'])

    def test_other_files_are_kept_only_in_the_newest_folder(self):
        older = run_folder(self.sftp, '11.24.2026_01-00-00', 20, domains=('a.example',))
        newest = run_folder(self.sftp, '12.04.2026_01-00-00', 10, domains=('b.example',))
        old_note = self.sftp.add('%s/notes.txt' % older, 'file', 20)
        new_note = self.sftp.add('%s/notes.txt' % newest, 'file', 10)

        result = self.prune(3)

        self.assertEqual([old_note], result['removed_files'])
        self.assertIn(new_note, self.sftp.tree)
        self.assertEqual(1, len(self.sftp.children(older)))

    def test_archive_names_give_the_website(self):
        self.assertEqual('example.com', website_of_archive('backup-example.com-12.14.2026_01-00-05.tar.gz'))
        self.assertEqual('my-site.example', website_of_archive('backup-my-site.example-12.14.2026_01-00-05.tar.gz'))
        for name in ('notes.txt', 'backup-example.com.tar.gz', 'backup-example.com-12.14.2026.tar.gz', None):
            self.assertIsNone(website_of_archive(name))

    def test_this_runs_folder_is_never_removed(self):
        current = self.sftp.add('cpbackups/%s' % CURRENT_RUN, 'dir', 2)
        run_folder(self.sftp, '12.13.2026_01-00-00', 1)

        result = self.prune(1)

        self.assertIn(current, self.sftp.tree)
        self.assertNotIn(current, result['removed_folders'])
        self.assertNotIn(('rmdir', current), self.sftp.calls)
        self.assertNotIn(('listdir_attr', current), self.sftp.calls)

    def test_files_in_this_runs_folder_are_never_removed(self):
        current = run_folder(self.sftp, CURRENT_RUN, 9)
        run_folder(self.sftp, '12.13.2026_01-00-00', 1)
        self.prune(1)
        self.assertEqual(2, len(self.sftp.children(current)))

    def test_dot_entries_are_ignored(self):
        key = self.sftp.add('cpbackups/.ssh/authorized_keys', 'file', 400)
        hidden_run = self.sftp.add('cpbackups/.12.01.2026_01-00-00/backup.tar.gz', 'file', 400)
        expired = run_folder(self.sftp, '12.01.2026_01-00-00', 13)
        marker = self.sftp.add('%s/.keep' % expired, 'file', 400)
        run_folder(self.sftp, '12.13.2026_01-00-00', 1)

        result = self.prune(3)

        for path in (key, hidden_run, marker):
            self.assertIn(path, self.sftp.tree)
        # The archives went; the folder still holds the dot file, so it stays.
        self.assertEqual(['.keep'], [posixpath.basename(name) for name in self.sftp.children(expired)])
        self.assertEqual([], result['removed_folders'])
        self.assertEqual([], result['errors'])

    def test_base_level_stray_files(self):
        # scp wrote a file named like a run when the folder was missing.
        stray = self.sftp.add('cpbackups/12.02.2026_01-00-00', 'file', 12)
        fresh_stray = self.sftp.add('cpbackups/12.13.2026_05-00-00', 'file', 1)
        notes = self.sftp.add('cpbackups/notes.txt', 'file', 400)
        other = self.sftp.add('cpbackups/customer-files/report.pdf', 'file', 400)
        run_folder(self.sftp, '12.13.2026_01-00-00', 1)

        result = self.prune(3)

        self.assertEqual([stray], result['removed_files'])
        for path in (fresh_stray, notes, other):
            self.assertIn(path, self.sftp.tree)

    def test_symbolic_links_are_neither_followed_nor_removed(self):
        outside = self.sftp.add('elsewhere/12.01.2026_01-00-00/keep.tar.gz', 'file', 400)
        link = self.sftp.add('cpbackups/12.01.2026_01-00-00', 'link', 400)
        expired = run_folder(self.sftp, '12.05.2026_01-00-00', 9)
        inner_link = self.sftp.add('%s/latest' % expired, 'link', 400)
        run_folder(self.sftp, '12.13.2026_01-00-00', 1)

        result = self.prune(3)

        for path in (outside, link, inner_link, expired):
            self.assertIn(path, self.sftp.tree)
        self.assertEqual(2, len(result['removed_files']))
        self.assertTrue(all(path.startswith('cpbackups/12.05.2026_01-00-00/') for path in result['removed_files']))

    def test_nothing_outside_the_base_is_listed_or_removed(self):
        self.sftp.add('other/12.01.2026_01-00-00/backup.tar.gz', 'file', 400)
        run_folder(self.sftp, '12.01.2026_01-00-00', 13)
        run_folder(self.sftp, '12.13.2026_01-00-00', 1)
        self.prune(3)
        for call, path in self.sftp.calls:
            self.assertTrue(path == 'cpbackups' or path.startswith('cpbackups/'), (call, path))

    def test_empty_folders_wait_a_day_before_they_go(self):
        just_created = self.sftp.add('cpbackups/12.14.2026_00-30-00', 'dir', 0)
        left_over = self.sftp.add('cpbackups/12.10.2026_01-00-00', 'dir', 4)
        run_folder(self.sftp, '12.13.2026_01-00-00', 1)

        result = self.prune(30)

        self.assertIn(just_created, self.sftp.tree)
        self.assertEqual([left_over], result['removed_folders'])

    def test_one_entry_failing_does_not_stop_the_rest(self):
        first = run_folder(self.sftp, '12.01.2026_01-00-00', 13, domains=('a.example',))
        second = run_folder(self.sftp, '12.02.2026_01-00-00', 12, domains=('b.example',))
        run_folder(self.sftp, '12.13.2026_01-00-00', 1, domains=('a.example', 'b.example'))
        stuck = '%s/backup-a.example-12.01.2026_01-00-00.tar.gz' % first
        self.sftp.fail_on.add(stuck)
        logged = []

        result = self.prune(3, log=logged.append)

        self.assertIn(stuck, self.sftp.tree)
        self.assertIn(first, self.sftp.tree)
        self.assertNotIn(second, self.sftp.tree)
        self.assertEqual(1, len(result['errors']))
        self.assertEqual(result['errors'], logged)

    def test_a_missing_base_is_reported_not_raised(self):
        result = self.prune(3, base='not-there')
        self.assertEqual(1, len(result['errors']))
        self.assertEqual([], result['removed_files'])

    def test_unusable_base_paths_are_left_alone(self):
        run_folder(self.sftp, '12.01.2026_01-00-00', 13)
        for base in ('', '/', '.', '~/cpbackups', 'cpbackups/../..', None):
            with self.subTest(base=base):
                self.sftp.calls = []
                result = self.prune(3, base=base)
                self.assertEqual([], self.sftp.calls)
                self.assertEqual([], result['removed_files'])

    def test_a_job_path_other_than_the_default_is_used(self):
        self.sftp.add('/home/backup/site-a', 'dir')
        expired = run_folder(self.sftp, '12.01.2026_01-00-00', 13, base='/home/backup/site-a')
        run_folder(self.sftp, '12.13.2026_01-00-00', 1, base='/home/backup/site-a')
        untouched = run_folder(self.sftp, '12.01.2026_01-00-00', 13)

        result = self.prune(3, base='/home/backup/site-a/')

        self.assertEqual([expired], result['removed_folders'])
        self.assertEqual(2, len(self.sftp.children(untouched)))


class RetentionCommandFallbackTests(unittest.TestCase):
    def test_no_commands_when_retention_is_off(self):
        for value in (0, 'Never', None, -1):
            self.assertEqual([], remote_retention_find_commands('cpbackups', value, CURRENT_RUN))

    def test_commands_stay_in_the_base_and_spare_this_runs_folder(self):
        files, folders = remote_retention_find_commands('/home/back ups/site', 7, CURRENT_RUN)
        self.assertTrue(files.startswith("find '/home/back ups/site' -mindepth 2 -maxdepth 2 -type f "))
        self.assertIn(' -mtime +7 ', files)
        self.assertTrue(files.endswith('-exec rm -f {} \\;'))
        self.assertTrue(folders.startswith("find '/home/back ups/site' -mindepth 1 -maxdepth 1 -type d -empty "))
        self.assertIn(' ! -name %s ' % CURRENT_RUN, folders)
        self.assertTrue(folders.endswith(' -delete'))

    def test_unusable_base_gives_no_commands(self):
        for base in ('', '/', '~/x', '../x'):
            self.assertEqual([], remote_retention_find_commands(base, 7, CURRENT_RUN))


class RemoteFolderTests(unittest.TestCase):
    def test_exit_status_zero_with_stderr_text_is_not_a_refusal(self):
        self.assertFalse(remote_command_was_refused(0, 'Welcome to the storage server\n'))
        self.assertFalse(remote_command_was_refused(0, ''))

    def test_refused_and_failed_commands_are_recognised(self):
        self.assertTrue(remote_command_was_refused(1, ''))
        self.assertTrue(remote_command_was_refused(0, 'This service allows sftp connections only: not allowed.'))
        self.assertTrue(remote_command_was_refused(-1, 'Channel closed.'))

    def test_absolute_path_is_created_as_absolute(self):
        sftp = FakeSFTP()
        sftp.add('/home', 'dir')
        sftp_makedirs(sftp, '/home/backup/%s' % CURRENT_RUN)
        self.assertTrue(remote_folder_exists(sftp, '/home/backup/%s' % CURRENT_RUN))
        self.assertEqual([('mkdir', '/home/backup'), ('mkdir', '/home/backup/%s' % CURRENT_RUN)], sftp.calls)

    def test_relative_path_is_created_from_the_start_folder(self):
        sftp = FakeSFTP()
        sftp_makedirs(sftp, 'cpbackups/%s' % CURRENT_RUN)
        self.assertTrue(remote_folder_exists(sftp, 'cpbackups/%s' % CURRENT_RUN))
        self.assertNotIn('/cpbackups', sftp.tree)

    def test_a_file_with_the_folders_name_is_not_a_folder(self):
        sftp = FakeSFTP()
        sftp.add('cpbackups/%s' % CURRENT_RUN, 'file')
        self.assertFalse(remote_folder_exists(sftp, 'cpbackups/%s' % CURRENT_RUN))
        self.assertFalse(remote_folder_exists(sftp, 'cpbackups/missing'))


class UploadTests(unittest.TestCase):
    def upload(self, scp, sftp_error=None, scp_allowed=True):
        calls = []
        logged = []

        def run_scp():
            calls.append('scp')
            if isinstance(scp, Exception):
                raise scp
            return scp

        def put_over_sftp():
            calls.append('sftp')
            if sftp_error:
                raise sftp_error

        result = upload_backup_archive(run_scp, put_over_sftp, scp_allowed, logged.append)
        return result, calls, logged

    def test_scp_success_uploads_once(self):
        result, calls, logged = self.upload((0, ''))
        self.assertEqual((True, 'scp', ''), result)
        self.assertEqual(['scp'], calls)
        self.assertEqual([], logged)

    def test_scp_failure_falls_back_to_sftp_and_is_logged(self):
        result, calls, logged = self.upload((1, 'scp: write: Disk quota exceeded'))
        self.assertEqual(['scp', 'sftp'], calls)
        self.assertTrue(result[0])
        self.assertEqual('sftp', result[1])
        self.assertIn('status 1', logged[0])
        self.assertIn('Disk quota exceeded', logged[0])

    def test_both_failing_reports_both_reasons(self):
        result, calls, _ = self.upload((255, 'Connection reset'), sftp_error=IOError('Failure'))
        self.assertEqual(['scp', 'sftp'], calls)
        self.assertFalse(result[0])
        self.assertIn('status 255', result[2])
        self.assertIn('Connection reset', result[2])
        self.assertIn('SFTP upload failed: Failure', result[2])

    def test_sftp_only_destination_skips_scp(self):
        result, calls, _ = self.upload((0, ''), scp_allowed=False)
        self.assertEqual(['sftp'], calls)
        self.assertEqual((True, 'sftp', ''), result)

    def test_scp_that_cannot_start_falls_back(self):
        result, calls, _ = self.upload(OSError('scp not found'))
        self.assertEqual(['scp', 'sftp'], calls)
        self.assertTrue(result[0])

    def test_scp_arguments_are_a_list_and_name_the_folder(self):
        destination = {'ip': '192.0.2.10', 'port': '2222', 'username': 'backup user'}
        arguments = scp_upload_arguments('/home/example.com/backup/my site.tar.gz', destination,
                                         'cpbackups/%s' % CURRENT_RUN)
        self.assertEqual('scp', arguments[0])
        self.assertEqual(['-P', '2222'], arguments[arguments.index('-P'):arguments.index('-P') + 2])
        self.assertEqual(['-i', '/root/.ssh/cyberpanel'], arguments[arguments.index('-i'):arguments.index('-i') + 2])
        self.assertEqual('/home/example.com/backup/my site.tar.gz', arguments[-2])
        self.assertEqual('backup user@192.0.2.10:cpbackups/%s/' % CURRENT_RUN, arguments[-1])
        self.assertIn('BatchMode=yes', arguments)

    def test_real_exit_status_and_stderr_are_returned(self):
        self.assertEqual((3, 'no space left'),
                         run_upload_command(['sh', '-c', 'echo no space left >&2; exit 3']))
        self.assertEqual((0, ''), run_upload_command(['true']))

    def test_missing_program_is_a_failure_not_an_exception(self):
        status, errors = run_upload_command(['/nonexistent/scp-binary'])
        self.assertEqual(127, status)
        self.assertTrue(errors)


class ConnectionTests(unittest.TestCase):
    class Transport(object):
        def __init__(self, active=True):
            self.active = active
            self.keepalive = None

        def is_active(self):
            return self.active

        def set_keepalive(self, seconds):
            self.keepalive = seconds

    class Client(object):
        def __init__(self, transport=None):
            self.transport = transport
            self.connected = []

        def get_transport(self):
            return self.transport

        def connect(self, host, **kwargs):
            self.connected.append((host, kwargs))
            self.transport = ConnectionTests.Transport()

    def test_connecting_sets_a_keepalive(self):
        client = self.Client()
        connect_backup_destination(client, {'ip': '192.0.2.10', 'port': '2222', 'username': 'u'}, 'key')
        self.assertEqual([('192.0.2.10', {'port': 2222, 'username': 'u', 'pkey': 'key'})], client.connected)
        self.assertEqual(30, client.transport.keepalive)

    def test_transport_state(self):
        self.assertFalse(ssh_transport_is_active(self.Client()))
        self.assertFalse(ssh_transport_is_active(self.Client(self.Transport(active=False))))
        self.assertTrue(ssh_transport_is_active(self.Client(self.Transport())))
        self.assertFalse(ssh_transport_is_active(object()))


class JobOutcomeTests(unittest.TestCase):
    def test_a_job_needs_all_sites_or_a_selection(self):
        self.assertTrue(backup_job_has_sites({'allSites': 'all'}, 0))
        self.assertTrue(backup_job_has_sites({'frequency': 'Daily'}, 2))
        self.assertFalse(backup_job_has_sites({'frequency': 'Daily'}, 0))
        self.assertFalse(backup_job_has_sites({'allSites': 'Selected Only'}, 0))
        self.assertFalse(backup_job_has_sites({}, None))

    def test_only_a_domains_own_archive_counts(self):
        files = {
            'backup-example.com-12.14.2026_01-00-05.tar.gz': 52000,
            'backup-shop.example.com-12.14.2026_01-03-00.tar.gz': 300,
            'backup-other.test-12.14.2026_01-05-00.tar.gz': None,
            'notes.txt': 9000,
        }
        self.assertEqual(
            ['shop.example.com', 'sub.example.com', 'missing.test'],
            domains_without_backup(
                ['example.com', 'shop.example.com', 'sub.example.com', 'other.test', 'missing.test'], files))

    def test_failure_detail_prefers_the_logged_reason_and_skips_paths(self):
        self.assertEqual('Not enough free disk space', backup_failure_detail(' Not enough free disk space ', '/home/a/backup/x'))
        self.assertEqual('Backup process killed.', backup_failure_detail('', 'Backup process killed.'))
        self.assertEqual('', backup_failure_detail('', '/home/example.com/backup/backup-x'))
        self.assertEqual('', backup_failure_detail(None, None))

    def test_one_notice_names_every_failed_website(self):
        subject, message = backup_failure_notice(['a.example'], '192.0.2.1')
        self.assertEqual('Backup Failed for a.example on 192.0.2.1', subject)
        self.assertIn('Failed to create backup for a.example on 192.0.2.1.', message)
        self.assertIn('was not found on the remote server', message)

        subject, message = backup_failure_notice(['a.example', 'b.example'], '192.0.2.1')
        self.assertEqual('Backup Failed for 2 websites on 192.0.2.1', subject)
        self.assertIn('- a.example\n- b.example', message)

        subject, message = backup_failure_notice([], '192.0.2.1', 'No websites are selected.')
        self.assertEqual('Backup Failed on 192.0.2.1', subject)
        self.assertIn('No websites are selected.', message)
        self.assertNotIn('was not found on the remote server', message)

    def test_notice_reason_names_each_website_and_stays_short(self):
        reasons = {'a.example': 'Not enough free disk space to create this backup. [2065][5009]',
                   'c.example': 'Remote transfer failed:\n ' + 'x' * 2000}
        text = combined_failure_reason(['a.example', 'b.example', 'c.example'], reasons)
        lines = text.split('\n')
        self.assertEqual('a.example: Not enough free disk space to create this backup. [2065][5009]', lines[0])
        self.assertEqual('b.example: the backup file was not found on the remote server after the '
                         'backup job completed.', lines[1])
        self.assertTrue(lines[2].startswith('c.example: Remote transfer failed: xxx'))
        self.assertLessEqual(len(lines[2]), 320)
        many = ['site%d.example' % number for number in range(100)]
        self.assertLessEqual(len(combined_failure_reason(many, {'site0.example': 'failed'})), 1210)

    def test_no_known_reason_leaves_the_notice_its_standard_text(self):
        self.assertEqual('', combined_failure_reason(['a.example'], {}))
        self.assertEqual('', combined_failure_reason(['a.example'], {'a.example': ' '}))
        self.assertEqual('', combined_failure_reason([], {'a.example': 'failed'}))

    def test_only_an_empty_folder_is_removed(self):
        sftp = FakeSFTP()
        empty = sftp.add('cpbackups/%s' % CURRENT_RUN, 'dir')
        used = run_folder(sftp, '12.13.2026_01-00-00', 1)
        self.assertTrue(remove_empty_remote_folder(sftp, empty))
        self.assertFalse(remove_empty_remote_folder(sftp, used))
        self.assertFalse(remove_empty_remote_folder(sftp, 'cpbackups/missing'))
        self.assertNotIn(empty, sftp.tree)
        self.assertEqual(2, len(sftp.children(used)))


if __name__ == '__main__':
    unittest.main()
