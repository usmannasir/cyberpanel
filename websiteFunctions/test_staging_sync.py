import fcntl
import os
import shlex
import tempfile
import unittest
from unittest import mock
from websiteFunctions.stagingSync import StagingSync


class SyncTests(unittest.TestCase):
    def setUp(self):
        patcher = mock.patch("websiteFunctions.stagingSync.os.geteuid", return_value=0)
        patcher.start()
        self.addCleanup(patcher.stop)
        holder = tempfile.TemporaryDirectory()
        self.addCleanup(holder.cleanup)
        self.locks = holder.name

    def setup_worker(self, fail=None, source_url='http://stage.example', status_of=None,
                     foreign_files=False, stored='8180:1:20', output='OK', **changes):
        """fail(args): the command fails. status_of(args): its exit status, judged
        against the statuses the worker accepts, as outputExecutioner does.
        self.privileged and self.by_site list who ran what."""
        commands, status = [], []
        self.privileged, self.by_site, self.repairs = [], [], []

        def answer(args, accepted):
            commands.append(args)
            if fail and fail(args):
                return 0, 'sensitive failure detail'
            if status_of and status_of(args) not in accepted:
                return 0, 'sensitive failure detail'
            if args[0] == 'readlink':
                return 1, args[-1]
            if args[0] == 'stat':
                return 1, stored
            if args[0] == 'find' and '-user' in args:
                return 1, args[1] + '/upgraded.php' if foreign_files else ''
            if 'option' in args and 'get' in args:
                return 1, source_url if '--path=/stage' in args else 'https://live.example'
            return 1, output

        def runner(command, **kwargs):
            args = shlex.split(command)
            self.privileged.append(args)
            return answer(args, kwargs.get('okStatuses', (0,)))

        def site(command, withErrors=True):
            self.by_site.append(command)
            accepted = (0,)
            if command.endswith(' || [ $? -eq 24 ]'):
                command, accepted = command[:-len(' || [ $? -eq 24 ]')], (0, 24)
            if command.startswith('umask 077 && '):
                command = command[len('umask 077 && '):]
            return answer(shlex.split(command), accepted)

        options = {'site': site, 'user': 'live1234', 'repair': lambda: self.repairs.append(len(commands)),
                   'work_root': '/work'}
        options.update(changes)
        return (StagingSync(runner, status.append, '/private-backup', lock_root=self.locks, **options),
                commands, status)

    def lock_is_free(self):
        for name in os.listdir(self.locks):
            descriptor = os.open(os.path.join(self.locks, name), os.O_RDWR)
            try:
                fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                return False
            finally:
                os.close(descriptor)
        return True

    def test_backup_precedes_import_and_preserves_https(self):
        worker, commands, status = self.setup_worker()
        worker.run('/stage', '/live', '/php', database=True, copy_all=True)
        imported = next(i for i, args in enumerate(commands) if 'import' in args)
        backup_checked = next(i for i, args in enumerate(commands)
                              if args[0] == 'stat' and args[-1].endswith('/production.sql'))
        self.assertLess(backup_checked, imported)
        updates = [args for args in commands if 'update' in args]
        self.assertEqual(['https://live.example'] * 2, [args[-1] for args in updates])
        self.assertTrue(any('--delete' in args for args in commands))
        self.assertTrue(status[-1].endswith('[200]'))
        exports = [arg for args in commands if 'export' in args for arg in args if arg.endswith('.sql')]
        self.assertEqual(2, len(exports))
        self.assertTrue(all(arg.startswith('/work/staging-sync-') for arg in exports))

    def test_backup_failure_never_mutates_production(self):
        for failure in (lambda a: a[:2] == ['tar', '-czpf'],
                        lambda a: a[:2] == ['tar', '-tzf'],
                        lambda a: 'export' in a,
                        lambda a: a[0] == 'mv',
                        lambda a: a[0] == 'stat'):
            worker, commands, status = self.setup_worker(failure)
            with self.assertRaises(RuntimeError):
                worker.run('/stage', '/live', '/php', database=True, copy_all=True)
            self.assertFalse(any('import' in a or a[0] == 'rsync' for a in commands))
            self.assertFalse(any('[200]' in line for line in status))
            self.assertTrue(self.lock_is_free())

    def test_content_only_never_imports_or_rewrites_database(self):
        worker, commands, _ = self.setup_worker()
        worker.run('/stage', '/live', '/php', copy_changed=True)
        self.assertFalse(any('import' in a or 'search-replace' in a for a in commands))
        rsync = next(a for a in commands if a[0] == 'rsync')
        self.assertNotIn('--delete', rsync)
        self.assertEqual(['/stage/wp-content/', '/live/wp-content/'], rsync[-2:])

    def test_database_only_never_copies_files(self):
        worker, commands, _ = self.setup_worker()
        worker.run('/stage', '/live', '/php', database=True)
        self.assertFalse(any(a[0] == 'rsync' for a in commands))

    def test_invalid_options_or_same_path_fail_before_commands(self):
        for options in ({}, {'copy_all': True, 'copy_changed': True}):
            worker, commands, _ = self.setup_worker()
            with self.assertRaises(ValueError):
                worker.run('/stage', '/live', '/php', **options)
            self.assertEqual([], commands)
        worker, commands, _ = self.setup_worker()
        with self.assertRaises(ValueError):
            worker.run('/live', '/live', '/php', database=True)
        self.assertTrue(all(args[0] == 'readlink' for args in commands))

    def test_site_files_and_wordpress_are_only_touched_as_the_websites_user(self):
        worker, commands, status = self.setup_worker()
        worker.run('/stage', '/live', '/php', database=True, copy_all=True)
        self.assertTrue(status[-1].endswith('[200]'))
        for args in self.privileged:
            self.assertIn(args[0], ('install', 'mkdir', 'tar', 'stat', 'chmod', 'chown', 'find', 'mv', 'rm'))
            if args[0] == 'tar':
                continue  # the recovery archive is written to the private backup folder
            for path in args[1:]:
                self.assertFalse(path.startswith(('/live', '/stage')), args)
        self.assertTrue(any(command.startswith('umask 077 && /php ') for command in self.by_site))
        self.assertFalse(any('--allow-root' in command for command in self.by_site))
        self.assertTrue(any(command.startswith('rsync ') for command in self.by_site))
        # The commands a site's user runs name no place of the recovery backup.
        self.assertFalse(any('/private-backup' in command for command in self.by_site))

    def test_a_website_without_its_own_user_is_not_synced(self):
        for changes in ({'site': None}, {'user': None}, {'user': ''}, {'user': 'root'}, {'user': '-x'},
                        {'user': 'two words'}):
            worker, commands, _ = self.setup_worker(**changes)
            with self.assertRaisesRegex(ValueError, 'no system user'):
                worker.run('/stage', '/live', '/php', database=True, copy_all=True)
            self.assertEqual([], commands)

    def test_databases_pass_through_a_folder_of_the_run_that_is_removed(self):
        for failure in (None, lambda a: 'import' in a, lambda a: 'export' in a, lambda a: a[0] == 'rsync'):
            worker, commands, _ = self.setup_worker(failure)
            try:
                worker.run('/stage', '/live', '/php', database=True, copy_all=True)
            except RuntimeError:
                self.assertIsNotNone(failure)
            made = [args[-1] for args in self.privileged if args[0] == 'mkdir' and args[-1].startswith('/work/')]
            self.assertEqual(1, len(made))
            self.assertIn(['mkdir', '-m', '700', made[0]], self.privileged)
            self.assertIn(['chown', 'live1234:', made[0]], self.privileged)
            self.assertEqual(['rm', '-rf', '--', made[0]], commands[-1])

    def test_the_dump_is_taken_from_the_user_before_it_is_checked_and_stored(self):
        worker, _, _ = self.setup_worker()
        worker.run('/stage', '/live', '/php', database=True)
        steps = [args[0] for args in self.privileged]
        moved = steps.index('mv')
        name = self.privileged[moved][-2]
        self.assertEqual(['chown', 'root:root', os.path.dirname(name)], self.privileged[moved - 2])
        self.assertEqual(['stat', '-c', '%f:%h:%s', name], self.privileged[moved - 1])
        stored = self.privileged[moved][-1]
        self.assertEqual('/private-backup', os.path.dirname(os.path.dirname(stored)))
        self.assertIn(['chmod', '600', stored], self.privileged)

    def test_an_incomplete_recovery_copy_stops_the_sync(self):
        for stored in ('8180:1:0', '41c0:2:4096', 'a1ff:1:12', '8180:2:20', 'unknown'):
            worker, commands, status = self.setup_worker(stored=stored)
            with self.assertRaisesRegex(RuntimeError, 'incomplete'):
                worker.run('/stage', '/live', '/php', database=True, copy_all=True)
            self.assertFalse(any('import' in a or a[0] == 'rsync' for a in commands))
            self.assertFalse(any('[200]' in line for line in status))

    def test_a_used_up_quota_is_named_when_the_database_does_not_fit(self):
        worker, commands, status = self.setup_worker()
        ordinary = worker.site

        def site(command, withErrors=True):
            if ' db export ' in command:
                return 0, 'mariadb-dump: Got errno 122 on write'
            return ordinary(command, withErrors)

        worker.site = site
        with self.assertRaisesRegex(RuntimeError, 'the disk quota of this website is used up'):
            worker.run('/stage', '/live', '/php', copy_changed=True)
        self.assertFalse(any(args[0] == 'rsync' for args in commands))

    def test_permissions_are_repaired_only_when_files_belong_to_someone_else(self):
        worker, _, _ = self.setup_worker()
        worker.run('/stage', '/live', '/php', copy_all=True)
        self.assertEqual([], self.repairs)
        worker, commands, _ = self.setup_worker(foreign_files=True)
        worker.run('/stage', '/live', '/php', copy_all=True)
        self.assertEqual(1, len(self.repairs))
        self.assertLess(self.repairs[0], next(i for i, a in enumerate(commands) if a[0] == 'rsync') + 1)

    def test_an_import_the_database_refused_in_part_is_a_failure(self):
        worker, commands, status = self.setup_worker(
            output='ERROR 1064 (42000) at line 1 in file: staging.sql\nSuccess: Imported')
        with self.assertRaisesRegex(RuntimeError, 'Recovery backup'):
            worker.run('/stage', '/live', '/php', database=True, copy_all=True)
        self.assertFalse(any('search-replace' in a or a[0] == 'rsync' for a in commands))
        self.assertFalse(any('ERROR' in line for line in status))

    def test_invalid_staging_url_fails_before_import(self):
        worker, commands, _ = self.setup_worker(source_url='invalid')
        with self.assertRaises(ValueError):
            worker.run('/stage', '/live', '/php', database=True)
        self.assertFalse(any('import' in a for a in commands))

    def test_failed_import_never_reports_success_or_copies_files(self):
        worker, commands, status = self.setup_worker(lambda a: 'import' in a)
        with self.assertRaisesRegex(RuntimeError, 'Recovery backup'):
            worker.run('/stage', '/live', '/php', database=True, copy_all=True)
        self.assertFalse(any(a[0] == 'rsync' for a in commands))
        self.assertFalse(any('[200]' in line for line in status))

    def test_busy_lock_never_mutates_site_or_removes_other_lock(self):
        first, _, _ = self.setup_worker()
        held = first.lock('/live')
        self.addCleanup(os.close, held)
        worker, commands, _ = self.setup_worker()
        with self.assertRaisesRegex(RuntimeError, 'still running'):
            worker.run('/stage', '/live', '/php', database=True)
        self.assertFalse(any(a[0] in ('tar', 'rsync') or 'import' in a for a in commands))
        self.assertFalse(self.lock_is_free())
        # Another website is not blocked.
        self.setup_worker()[0].run('/stage', '/other', '/php', database=True)

    def test_lock_of_a_worker_that_died_does_not_block_the_next_deployment(self):
        worker, _, _ = self.setup_worker()
        os.close(worker.lock('/live'))  # the descriptor ends with its process
        worker, commands, status = self.setup_worker()
        worker.run('/stage', '/live', '/php', database=True)
        self.assertTrue(status[-1].endswith('[200]'))
        self.assertTrue(self.lock_is_free())

    def test_live_site_archive_and_vanished_cache_files_are_normal(self):
        # tar 1: a file changed while it was read; rsync 24: a source file vanished.
        normal = lambda a: {'tar': 1 if '-czpf' in a else 0, 'rsync': 24}.get(a[0], 0)
        worker, commands, status = self.setup_worker(status_of=normal)
        worker.run('/stage', '/live', '/php', database=True, copy_all=True)
        self.assertTrue(status[-1].endswith('[200]'))
        for failing in ({'tar': 2}, {'rsync': 23}, {'rsync': 11}):
            worker, commands, status = self.setup_worker(
                status_of=lambda a, codes=failing: codes.get(a[0], 0) if '-tzf' not in a else 0)
            with self.assertRaises(RuntimeError):
                worker.run('/stage', '/live', '/php', database=True, copy_all=True)
            self.assertFalse(any('[200]' in line for line in status))
        # Every other command still needs exit status 0.
        worker, commands, _ = self.setup_worker(status_of=lambda a: 1 if 'import' in a else 0)
        with self.assertRaises(RuntimeError):
            worker.run('/stage', '/live', '/php', database=True)

    def test_wp_config_in_the_folder_above_the_wordpress_root_is_accepted(self):
        above = lambda a: a[:2] == ['test', '-f'] and a[2] in ('/live/wp-config.php', '/stage/wp-config.php')
        worker, commands, status = self.setup_worker(fail=above)
        worker.run('/stage', '/live', '/php', database=True)
        self.assertTrue(status[-1].endswith('[200]'))
        self.assertIn(['test', '-f', '/wp-config.php'], commands)
        worker, commands, _ = self.setup_worker(fail=lambda a: a[:2] == ['test', '-f'])
        with self.assertRaisesRegex(ValueError, 'wp-config.php was not found in /stage'):
            worker.run('/stage', '/live', '/php', database=True)
        self.assertFalse(any(a[0] == 'tar' for a in commands))

    def test_missing_wp_content_is_named(self):
        worker, commands, _ = self.setup_worker(fail=lambda a: a[:2] == ['test', '-d'])
        with self.assertRaisesRegex(ValueError, 'wp-content was not found in /stage'):
            worker.run('/stage', '/live', '/php', copy_all=True)
        self.assertFalse(any(a[0] in ('tar', 'rsync') for a in commands))

    def test_a_failure_names_the_program_not_sudo(self):
        worker, _, _ = self.setup_worker(fail=lambda a: 'tar' in a)
        with mock.patch('websiteFunctions.stagingSync.os.geteuid', return_value=1000):
            with self.assertRaisesRegex(RuntimeError, r'\(tar\)'):
                worker.command('tar', '-czpf', '/private/a.tar.gz')

    def test_nonroot_transport_quotes_arguments_and_keeps_sudo_for_export(self):
        from plogical.processUtilities import ProcessUtilities
        with mock.patch('websiteFunctions.stagingSync.os.geteuid', return_value=1000), \
             mock.patch('plogical.processUtilities.getpass.getuser', return_value='cyberpanel'), \
             mock.patch.object(ProcessUtilities, 'sendCommand', return_value='done\x00') as transport:
            worker = StagingSync(ProcessUtilities.outputExecutioner, lambda message: None)
            self.assertEqual('done', worker.command('/php', 'db', 'export', '/private/a b.sql'))
            self.assertEqual(['sudo', '/php', 'db', 'export', '/private/a b.sql'],
                             shlex.split(transport.call_args[0][0]))
            transport.return_value = 'failure\x01'
            with self.assertRaises(RuntimeError):
                worker.command('tar', '-czpf', '/private/a b.tar.gz')

    def test_overlapping_content_or_different_database_prefixes_fail_closed(self):
        worker, commands, _ = self.setup_worker()
        with self.assertRaises(ValueError):
            worker.run('/live/wp-content/stage', '/live', '/php', copy_all=True)
        self.assertFalse(any(a[0] == 'rsync' for a in commands))
        worker, commands, _ = self.setup_worker()
        original = worker.site
        def different_prefix(command, withErrors=True):
            args = shlex.split(command)
            if args[-3:] == ['config', 'get', 'table_prefix']:
                commands.append(args)
                return 1, 'stage_' if '--path=/stage' in args else 'live_'
            return original(command, withErrors)
        worker.site = different_prefix
        with self.assertRaisesRegex(ValueError, 'table prefixes'):
            worker.run('/stage', '/live', '/php', database=True)
        self.assertFalse(any('import' in a for a in commands))

    def test_ambiguous_url_topology_fails_before_import(self):
        worker, commands, _ = self.setup_worker()
        original = worker.site
        def different_layout(command, withErrors=True):
            args = shlex.split(command)
            if '--path=/live' in args and args[-3:] == ['option', 'get', 'siteurl']:
                commands.append(args)
                return 1, 'https://live.example/wordpress'
            return original(command, withErrors)
        worker.site = different_layout
        with self.assertRaisesRegex(ValueError, 'URL layouts'):
            worker.run('/stage', '/live', '/php', database=True)
        self.assertFalse(any('import' in a for a in commands))


if __name__ == '__main__':
    unittest.main()
