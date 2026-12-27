"""A restore asked for through the panel names only this website's own data."""
import ast
import json
import os
from pathlib import Path
import shlex
import sys
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, patch

from IncBackups import mailArchive
from plogical.backupV2Repository import (
    own_dns_name,
    own_mailbox,
    restore_command,
    restore_target,
    snapshot_id,
    soa_serial,
    soa_to_keep,
)

ROOT = Path(__file__).resolve().parents[1]
SNAPSHOT = 'a3f1c9d2' * 8
DOMAIN = 'example.com'


class SnapshotIdTests(unittest.TestCase):
    def test_full_and_short_identifiers_are_accepted(self):
        for value in (SNAPSHOT, SNAPSHOT[:8], SNAPSHOT[:16]):
            self.assertEqual(value, snapshot_id(value))

    def test_anything_else_is_refused(self):
        for value in ('latest', SNAPSHOT[:7], SNAPSHOT + 'a', SNAPSHOT.upper(), SNAPSHOT + ' --delete',
                      SNAPSHOT + '\n', SNAPSHOT[:8] + ';id', '-r', '', None, 12345678, [SNAPSHOT]):
            with self.assertRaises(ValueError, msg=repr(value)):
                snapshot_id(value)


class RestoreTargetTests(unittest.TestCase):
    def test_the_sites_own_files_mail_and_databases_are_classified(self):
        for path, expected in (
                ('/home/example.com', ('files', '/home/example.com')),
                ('/home/example.com/public_html/wp-content', ('files', '/home/example.com/public_html/wp-content')),
                ('/home/example.com/public_html/My Photos', ('files', '/home/example.com/public_html/My Photos')),
                ('/home/backup/example.com/config.json', ('files', '/home/backup/example.com/config.json')),
                # Mail as it is stored now: one archive, named after the website.
                ('vmail-example.com.tar', ('mailarchive', 'vmail-example.com.tar')),
                # Mail as earlier versions stored it. It is recognised so that
                # the restore can say why it is not done.
                ('/home/vmail/example.com', ('mail', '/home/vmail/example.com')),
                ('/home/vmail/example.com/info/Maildir', ('mail', '/home/vmail/example.com/info/Maildir')),
                ('exam_wp.sql', ('database', 'exam_wp'))):
            self.assertEqual(expected, restore_target(path, DOMAIN), path)
        self.assertEqual('vmail-example.com.tar', mailArchive.archive_name(DOMAIN))

    def test_paths_outside_the_site_are_refused(self):
        for path in ('/home/other.com', '/home/example.com.evil', '/home/example.comx/public_html',
                     '/home/vmail/other.com', '/home/vmail', '/home/vmail/example.com.evil/x',
                     '/home/example.com/../other.com', '/home/example.com/public_html/..',
                     '/home/example.com//public_html', '/home/example.com/./x', '/home/example.com/',
                     'home/example.com', '/etc', '/', '/home', '/home/backup/example.com',
                     '/home/backup/other.com/config.json', '/home/backup/example.com/other.json',
                     '/home/example.com/x\n/etc', '/home/example.com/x\ty', '/home/example.com/\x00',
                     'vmail-other.com.tar', 'vmail-example.com.evil.tar', '/vmail-example.com.tar',
                     'vmail-example.com.tar/x', 'vmail-example.com.tar/../x', './vmail-example.com.tar',
                     'vmail-.tar', 'vmail-example.com.tar\n',
                     '', None, 7, ['/home/example.com']):
            with self.assertRaises(ValueError, msg=repr(path)):
                restore_target(path, DOMAIN)

    def test_mail_is_recognised_only_as_the_sites_own_mail_directory(self):
        # A directory merely named like the mail store, inside the site, is site data.
        self.assertEqual('files', restore_target('/home/example.com/home/vmail', DOMAIN)[0])
        self.assertEqual('files', restore_target('/home/example.com/x/home/vmail/example.com', DOMAIN)[0])

    def test_database_names_are_plain_identifiers(self):
        for path in ('mysql; drop.sql', '--init-command=x.sql', '-x.sql', 'a/b.sql', '../x.sql', '.sql',
                     'a b.sql', 'a.sql.sql', 'x' * 65 + '.sql', "a'b.sql", 'a`b.sql'):
            with self.assertRaises(ValueError, msg=path):
                restore_target(path, DOMAIN)

    def test_domain_that_is_not_a_domain_name_selects_nothing(self):
        for domain in ('', '..', 'a/b', 'a b', None):
            with self.assertRaises(ValueError, msg=repr(domain)):
                restore_target('/home/x', domain)


class RestoreCommandTests(unittest.TestCase):
    def test_snapshot_and_path_reach_the_command_as_single_arguments(self):
        path = '/home/example.com/public_html/My Photos; $(id) `id` "x" \'y\''
        command = restore_command("'rclone:team drive:example.com'", SNAPSHOT, path)
        arguments = shlex.split(command.replace(' 2>&1', ''))
        self.assertEqual(['rustic', '-r', 'rclone:team drive:example.com', 'restore',
                          SNAPSHOT + ':' + path, path, '--password', ''], arguments)
        # What rustic reports is kept: it is the reason given when a restore fails.
        self.assertTrue(command.endswith(' 2>&1'))
        self.assertNotIn('/dev/null', command)

    def test_unchecked_snapshot_is_not_formatted(self):
        with self.assertRaises(ValueError):
            restore_command('/home/example.com/incrementalbackups', 'latest; id', '/home/example.com')


class MailboxTests(unittest.TestCase):
    def test_only_mailboxes_of_the_sites_own_domain_are_restored(self):
        self.assertTrue(own_mailbox('info@example.com', DOMAIN))
        self.assertTrue(own_mailbox('Info@EXAMPLE.com', DOMAIN))
        for email in ('ceo@victim.com', 'info@example.com.evil', 'info@sub.example.com', 'info@',
                      '@example.com', 'info', 'a@b@example.com', 'in fo@example.com', '', None, 7):
            self.assertFalse(own_mailbox(email, DOMAIN), repr(email))


class SoaRecordTests(unittest.TestCase):
    SOA = 'ns1.example.com hostmaster.example.com %s 10800 3600 604800 3600'

    def test_the_serial_is_the_third_word(self):
        self.assertEqual(2026122705, soa_serial(self.SOA % 2026122705))
        for content in ('', 'ns1.example.com hostmaster.example.com', self.SOA % 'x', self.SOA % '-4', None):
            self.assertEqual(-1, soa_serial(content), repr(content))

    def test_the_record_with_the_highest_serial_stays_and_of_equal_ones_the_oldest(self):
        self.assertEqual(7, soa_to_keep([(7, self.SOA % 9)]))
        self.assertEqual(31, soa_to_keep([(7, self.SOA % 5), (31, self.SOA % 9), (44, self.SOA % 8)]))
        self.assertEqual(31, soa_to_keep([(44, self.SOA % 9), (31, self.SOA % 9), (7, self.SOA % 5)]))
        # A record whose text has no serial never wins over one that has.
        self.assertEqual(44, soa_to_keep([(7, 'broken'), (44, self.SOA % 0)]))
        self.assertEqual(7, soa_to_keep([(7, 'broken'), (44, 'also broken')]))


class FailedRunTests(unittest.TestCase):
    """A run that failed removes the snapshots it made itself, and none when it made none."""

    def failed(self, made):
        tree = ast.parse((ROOT / 'plogical/Backupsv2.py').read_text())
        cls = next(node for node in tree.body if isinstance(node, ast.ClassDef) and node.name == 'CPBackupsV2')
        update = next(node for node in cls.body if isinstance(node, ast.FunctionDef) and node.name == 'UpdateStatus')
        commands = []
        helper = SimpleNamespace(executioner=lambda command, *rest, **more: commands.append(command) or 1,
                                 outputExecutioner=lambda command, *rest, **more: commands.append(command) or '',
                                 debugPath='/nonexistent/qa-debug')
        shared = {'ProcessUtilities': helper, 'logging': MagicMock(), 'os': os, 'time': time,
                  'CPBackupsV2': SimpleNamespace(FAILED='failed', COMPLETED='completed', RUNNING='running')}
        exec(compile(ast.Module(body=[update], type_ignores=[]), 'Backupsv2.py', 'exec'), shared)
        with tempfile.TemporaryDirectory() as folder:
            job = SimpleNamespace(website=MagicMock(), FinalPathRuctic=folder + '/work', snapshots=made,
                                  StatusFile=folder + '/status', repo='/home/example.com/incrementalbackups')
            shared['UpdateStatus'](job, 'It failed', 'failed')
            written = Path(folder, 'status').read_text()
        return [command for command in commands if ' forget ' in command], written

    def test_a_failed_run_that_made_no_snapshot_removes_none(self):
        # A restore makes no snapshot. The command would name none, and is not run.
        forgets, written = self.failed([])
        self.assertEqual([], forgets)
        self.assertTrue(written.rstrip('\n').endswith('It failed[404]'), written)

    def test_a_failed_backup_removes_the_snapshots_it_made(self):
        forgets, written = self.failed([SNAPSHOT, SNAPSHOT[:8]])
        self.assertEqual(1, len(forgets))
        self.assertEqual(['rustic', '-r', '/home/example.com/incrementalbackups', 'forget', SNAPSHOT, SNAPSHOT[:8],
                          '--password', ''], shlex.split(forgets[0]))
        self.assertTrue(written.rstrip('\n').endswith('It failed[404]'), written)


class FailedStartTests(unittest.TestCase):
    """A backup that stops at its first checks ends as failed and says why."""

    def start(self, used, free, programs):
        """Run the start of a backup: megabytes the website uses, megabytes free, what installing the programs gave."""
        tree = ast.parse((ROOT / 'plogical/Backupsv2.py').read_text())
        cls = next(node for node in tree.body if isinstance(node, ast.ClassDef) and node.name == 'CPBackupsV2')
        methods = {node.name: node for node in cls.body if isinstance(node, ast.FunctionDef)}
        commands = []
        sizes = [used, free]
        helper = SimpleNamespace(executioner=lambda command, *rest, **more: commands.append(command) or 1,
                                 outputExecutioner=lambda command, *rest, **more: sizes.pop(0),
                                 debugPath='/nonexistent/qa-debug')
        shared = {'ProcessUtilities': helper, 'logging': MagicMock(), 'os': os, 'time': time}
        for name in ('StatusText', 'UpdateStatus', 'InitiateBackup'):
            methods[name].decorator_list = []
            exec(compile(ast.Module(body=[methods[name]], type_ignores=[]), 'Backupsv2.py', 'exec'), shared)
        shared['CPBackupsV2'] = SimpleNamespace(FAILED='failed', COMPLETED='completed', RUNNING='running',
                                                StatusText=shared['StatusText'], FetchCurrentTimeStamp=lambda: '0')
        website = SimpleNamespace(domain=DOMAIN, externalApp='examp1234', BackupLock=0, save=lambda: None)
        modules = {
            'websiteFunctions.models': SimpleNamespace(
                Websites=SimpleNamespace(objects=SimpleNamespace(get=lambda **conditions: website)),
                Backupsv2=MagicMock()),
            'django.forms.models': SimpleNamespace(model_to_dict=MagicMock()),
            'plogical.mysqlUtilities': SimpleNamespace(mysqlUtilities=MagicMock()),
        }
        with tempfile.TemporaryDirectory() as folder:
            job = SimpleNamespace(data={'domain': DOMAIN, 'BasePath': folder + '/backup'}, snapshots=[],
                                  StatusFile=folder + '/status', repo='/home/example.com/incrementalbackups',
                                  InstallRustic=lambda: programs)
            job.UpdateStatus = lambda message, state: shared['UpdateStatus'](job, message, state)
            with patch.dict(sys.modules, modules):
                ended = shared['InitiateBackup'](job)
            written = Path(folder, 'status').read_text().rstrip('\n').split('\n')
            work = '%s/backup/%s' % (folder, DOMAIN)
        return ended, written, commands, work

    def test_a_backup_whose_programs_could_not_be_installed_ends_as_failed_with_the_reason(self):
        ended, written, commands, work = self.start('10\n', '5000\n', (
            0, 'rustic 0.12.0 was not installed: it could not be downloaded from github.com: [x], y'))
        self.assertEqual(0, ended)
        self.assertTrue(written[-1].endswith(
            ':FAILED] Failed to install Rustic, error: rustic 0.12.0 was not installed: it could not be downloaded '
            'from github.com: (x); y[404]'), written)
        # As after any failure, the dumps in the website's own working directory are cleared.
        self.assertIn('rm -f %s/*.sql' % work, commands)
        self.assertEqual([], [command for command in commands if 'rustic' in command])

    def test_a_backup_without_enough_free_disk_space_ends_as_failed(self):
        ended, written, commands, work = self.start('6000\n', '5000\n', (1, None))
        self.assertEqual(0, ended)
        self.assertEqual(1, len(written))
        self.assertTrue(written[0].endswith(
            ':FAILED] Not enough disk space on the server to backup this website.[404]'), written)


class FailureTextTests(unittest.TestCase):
    def setUp(self):
        tree = ast.parse((ROOT / 'plogical/Backupsv2.py').read_text())
        cls = next(node for node in tree.body if isinstance(node, ast.ClassDef) and node.name == 'CPBackupsV2')
        shared = {}
        for node in cls.body:
            if isinstance(node, ast.FunctionDef) and node.name in ('StatusText', 'FailureText'):
                node.decorator_list = []
                exec(compile(ast.Module(body=[node], type_ignores=[]), 'Backupsv2.py', 'exec'), shared)
        shared['CPBackupsV2'] = SimpleNamespace(StatusText=shared['StatusText'])
        self.text = shared['FailureText']

    # What rustic 0.11.4 and 0.12.0 print when the storage folder is not there, and when an SFTP storage refuses
    # the connection: the reason stands under "Message:", then come advice and a note on backtraces.
    NO_STORAGE = (
        '[INFO] using no config file, none of these exist: /home/example.com/.config/rustic/rustic.toml, '
        '/etc/rustic/rustic.toml, ./rustic.toml\n'
        'error: `rustic_core` experienced an error related to `the configuration`.\n\n'
        'Message:\n'
        'No repository config file found for `local:/home/example.com/incrementalbackups`. Please check the '
        'repository.\n\n\n'
        'Some additional details ...\n\n'
        'Backtrace:\n'
        'disabled backtrace (set \'RUST_BACKTRACE="1"\' environment variable to enable)\n\n')
    NOT_IN_SNAPSHOT = (
        '[INFO] reading index...: 6 done in 5.68ms\n'
        'error: `rustic_core` experienced an error related to `internal operations`.\n\n'
        'Message:\n'
        'Node `old-folder` not found in tree.\n\n'
        'We believe this is a bug, please report it by opening an issue at:\n'
        'https://github.com/rustic-rs/rustic_core/issues/new\n\n'
        'If you can, please attach an anonymized debug log to the issue.\n\n'
        'Thank you for helping us improve rustic!\n\n\n'
        'Some additional details ...\n\n'
        'Backtrace:\n'
        'disabled backtrace (set \'RUST_BACKTRACE="1"\' environment variable to enable)\n\n')
    STORAGE_REFUSES = (
        '[INFO] rclone output: 2026/12/27 09:58:56 NOTICE: offsite: No host key validation is being performed.\n\n'
        '[INFO] rclone output: 2026/12/27 09:59:07 CRITICAL: Failed to create file system for '
        '"offsite:example.com": NewFs: couldn\'t connect SSH: dial tcp 192.0.2.7:22: connect: connection refused\n\n'
        'error: `rustic_core` experienced an error related to `running an external command`.\n\n'
        'Message:\n'
        'Could not load the backend `rclone Backend` at `offsite:example.com`. Please check the given backend and '
        'try again.\n'
        'rclone exited before it could start the REST server: `exit status: 1`. Please check the exit status for '
        'more information.\n\n\n'
        'Some additional details ...\n\n'
        'Backtrace:\n'
        'disabled backtrace (set \'RUST_BACKTRACE="1"\' environment variable to enable)\n\n')

    def test_the_reason_rustic_gives_is_the_reason_and_not_its_closing_note(self):
        self.assertEqual('Step failed. The backup program said: No repository config file found for '
                         '`local:/home/example.com/incrementalbackups`. Please check the repository.',
                         self.text('Step failed', self.NO_STORAGE))
        self.assertEqual('Step failed. The backup program said: Node `old-folder` not found in tree.',
                         self.text('Step failed', self.NOT_IN_SNAPSHOT))
        for said in (self.NO_STORAGE, self.NOT_IN_SNAPSHOT, self.STORAGE_REFUSES):
            text = self.text('Step failed', said.replace('\n', '\r\n'))
            for note in ('Backtrace', 'additional details', 'We believe', 'INFO'):
                self.assertNotIn(note, text)

    def test_what_rclone_reported_for_the_storage_comes_with_the_reason(self):
        self.assertEqual(
            'Step failed. The backup program said: Could not load the backend `rclone Backend` at '
            '`offsite:example.com`. Please check the given backend and try again. | rclone exited before it could '
            'start the REST server: `exit status: 1`. Please check the exit status for more information. | '
            'CRITICAL: Failed to create file system for "offsite:example.com": NewFs: couldn\'t connect SSH: '
            'dial tcp 192.0.2.7:22: connect: connection refused',
            self.text('Step failed', self.STORAGE_REFUSES))

    def test_a_reason_of_many_lines_is_cut_to_its_first_three(self):
        said = 'error: x\n\nMessage:\n' + '\n'.join('reason %d' % number for number in range(1, 9)) + '\n\nBacktrace:\nnone\n'
        self.assertEqual('Step failed. The backup program said: reason 1 | reason 2 | reason 3',
                         self.text('Step failed', said))
        # "Message:" with nothing under it: the last lines are given, as for any other output.
        self.assertEqual('Step failed. The backup program said: error: x | Message:',
                         self.text('Step failed', 'error: x\n\nMessage:\n\n'))

    def test_of_any_other_output_the_end_is_the_reason(self):
        said = '\n'.join('line %d' % number for number in range(1, 9)) + '\n\n'
        self.assertEqual('Step failed. The backup program said: line 6 | line 7 | line 8', self.text('Step failed', said))

    def test_no_output_and_a_command_that_was_not_run_are_said_as_such(self):
        self.assertEqual('Step failed: the backup program ended with an error and gave no reason.',
                         self.text('Step failed', ' \n\n'))
        self.assertIn('too long', self.text('Step failed', None))

    def test_the_reason_is_one_bounded_line_without_the_marks_of_a_status_line(self):
        text = self.text('Step failed', 'a[200], b[404]\x00\x1b\r\n' + 'y' * 4000)
        self.assertLess(len(text), 700)
        for sign in '[],\x00\x1b\r\n':
            self.assertNotIn(sign, text)


class RestoreRoutineTests(unittest.TestCase):
    """The restore routine itself: what it runs for a hostile request and for a config file."""

    def setUp(self):
        tree = ast.parse((ROOT / 'plogical/Backupsv2.py').read_text())
        cls = next(node for node in tree.body if isinstance(node, ast.ClassDef) and node.name == 'CPBackupsV2')
        self.methods = {node.name: node for node in cls.body if isinstance(node, ast.FunctionDef)}
        self.root = MagicMock()
        self.root.debugPath = '/does-not-exist'
        self.mysql = MagicMock()
        self.databases = MagicMock()
        self.mail = MagicMock()
        self.website = SimpleNamespace(domain=DOMAIN, externalApp='examp1234', BackupLock=0, save=lambda: None)
        websites = SimpleNamespace(objects=SimpleNamespace(get=lambda **kwargs: self.website))
        # The SOA records of the website's zone, as (id, content); a test fills it.
        self.soa = []
        self.dns = MagicMock()
        test = self

        class Records(object):
            """Stands in for the table of DNS records: the SOA records of the one zone."""
            class objects(object):
                @staticmethod
                def filter(**conditions):
                    assert conditions.get('type') == 'SOA' and 'domainOwner' in conditions, conditions
                    rows = [SimpleNamespace(id=pk, content=content,
                                            delete=lambda pk=pk: test.soa.remove(
                                                next(row for row in test.soa if row[0] == pk)))
                            for pk, content in test.soa]
                    return SimpleNamespace(order_by=lambda field: sorted(rows, key=lambda row: row.id))

        self.modules = {
            'websiteFunctions.models': SimpleNamespace(Websites=websites),
            'plogical.mysqlUtilities': SimpleNamespace(mysqlUtilities=self.mysql),
            'databases.models': SimpleNamespace(Databases=self.databases, DatabasesUsers=MagicMock()),
            'dns.models': SimpleNamespace(Domains=MagicMock(), Records=Records),
            'plogical.dnsUtilities': SimpleNamespace(DNS=self.dns),
            'plogical.mailUtilities': SimpleNamespace(mailUtilities=self.mail),
        }
        self.statuses = []
        # A restore started from a page: the result of a command is its real exit status.
        self.root.outputWithStatus.return_value = (1, 'restored')

    def helpers(self):
        """The class's small helpers as they are written, among themselves."""
        shared = dict(soa_to_keep=soa_to_keep)
        for name in ('StatusText', 'FailureText', 'KeepOneSOA'):
            method = self.methods[name]
            method.decorator_list = []
            exec(compile(ast.Module(body=[method], type_ignores=[]), 'Backupsv2.py', 'exec'), shared)
        status = type('CPBackupsV2', (), {'FAILED': 0, 'RUNNING': 3, 'COMPLETED': 1,
                                          'FetchCurrentTimeStamp': staticmethod(lambda: '0'),
                                          'StatusText': staticmethod(shared['StatusText']),
                                          'FailureText': staticmethod(shared['FailureText']),
                                          'KeepOneSOA': staticmethod(shared['KeepOneSOA'])})
        shared['CPBackupsV2'] = status
        return status

    def routine(self, name, data, config=None):
        status = self.helpers()
        namespace = dict(os=SimpleNamespace(path=SimpleNamespace(exists=lambda path: True)), json=json,
                         time=MagicMock(), logging=MagicMock(), ProcessUtilities=self.root,
                         mysqlUtilities=SimpleNamespace(mysqlUtilities=self.mysql,
                                                        restoreDatabaseBackup=self.mysql.restoreDatabaseBackup),
                         CPBackupsV2=status, shlex=shlex, snapshot_id=snapshot_id,
                         restore_target=restore_target, restore_command=restore_command,
                         own_mailbox=own_mailbox, own_dns_name=own_dns_name)
        exec(compile(ast.Module(body=[self.methods[name]], type_ignores=[]), 'Backupsv2.py', 'exec'), namespace)
        instance = SimpleNamespace(
            data=dict(domain=DOMAIN, BasePath='/home/backup', **data), website=self.website,
            repo='/home/example.com/incrementalbackups',
            UpdateStatus=lambda message, state: self.statuses.append((message, state)))
        instance.RestoreConfig = config or (lambda: (1, None))
        with patch.dict(sys.modules, self.modules):
            return namespace[name](instance)

    def calls(self):
        return (self.root.outputExecutioner.call_args_list + self.root.outputWithStatus.call_args_list
                + self.root.executioner.call_args_list)

    def commands(self):
        return [call[0][0] for call in self.calls()]

    def test_hostile_snapshot_or_path_stops_before_any_command(self):
        for data in (dict(snapshotid=SNAPSHOT + ' --delete', path='/home/example.com'),
                     dict(snapshotid=SNAPSHOT, path='/home/vmail/other.com'),
                     dict(snapshotid=SNAPSHOT, path='/home/vmail/example.com/../other.com'),
                     dict(snapshotid=SNAPSHOT, path='/home/example.com/x\n/home/vmail'),
                     dict(snapshotid=SNAPSHOT, path='/home/vmail; id'),
                     dict(snapshotid=SNAPSHOT, path='mysql; x.sql'),
                     dict(snapshotid='latest', path='exam_wp.sql')):
            self.root.reset_mock()
            self.assertEqual(0, self.routine('InitiateRestore', data), data)
            self.assertEqual([], self.commands(), data)
            self.mysql.restoreDatabaseBackup.assert_not_called()

    def test_site_files_are_restored_as_the_sites_own_user(self):
        self.root.outputExecutioner.side_effect = ['10\n', '5000\n']
        self.assertEqual(1, self.routine('InitiateRestore', dict(snapshotid=SNAPSHOT,
                                                                path='/home/example.com/public_html')))
        # The files restore is the one command asked for its real exit status.
        self.assertEqual((restore_command('/home/example.com/incrementalbackups', SNAPSHOT,
                                          '/home/example.com/public_html'), 'examp1234'),
                         self.root.outputWithStatus.call_args[0])
        self.assertEqual({}, self.root.outputWithStatus.call_args[1])
        self.assertEqual(('Completed', 1), self.statuses[-1])

    def test_a_files_restore_whose_program_failed_is_reported_as_failed_with_what_it_said(self):
        said = ('[INFO] using no config file\n'
                '\x1b[31merror\x1b[0m: failed to open the repository [rclone:offsite:example.com], x\n'
                'caused by: connection refused\n\n')
        for answer in ((0, said), (0, ''), (0, 'x' * 5000)):
            self.root.reset_mock()
            self.statuses = []
            self.root.outputExecutioner.side_effect = ['10\n', '5000\n']
            self.root.outputWithStatus.return_value = answer
            self.assertEqual(0, self.routine('InitiateRestore', dict(snapshotid=SNAPSHOT,
                                                                    path='/home/example.com/public_html')))
            message, state = self.statuses[-1]
            self.assertEqual(0, state)
            self.assertNotIn(('Completed', 1), self.statuses)
            self.assertTrue(message.startswith('Failed to restore the selected path'), message)
            # Nothing a program printed can pass for the marks or the percentage of a status line.
            for sign in '[],\x1b\n':
                self.assertNotIn(sign, message)
            self.assertLess(len(message), 800)
        self.root.outputWithStatus.return_value = (0, said)
        self.root.outputExecutioner.side_effect = ['10\n', '5000\n']
        self.statuses = []
        self.routine('InitiateRestore', dict(snapshotid=SNAPSHOT, path='/home/example.com/public_html'))
        self.assertEqual('Failed to restore the selected path. The backup program said: (INFO) using no config file '
                         '| ?(31merror?(0m: failed to open the repository (rclone:offsite:example.com); x '
                         '| caused by: connection refused', self.statuses[-1][0])

    def test_a_files_restore_too_long_to_learn_its_result_is_not_run_and_not_called_completed(self):
        self.root.outputExecutioner.side_effect = ['10\n', '5000\n']
        self.root.outputWithStatus.return_value = (0, None)
        self.assertEqual(0, self.routine('InitiateRestore', dict(snapshotid=SNAPSHOT,
                                                                path='/home/example.com/' + 'd' * 200)))
        message, state = self.statuses[-1]
        self.assertEqual(0, state)
        self.assertIn('too long', message)
        self.assertTrue(message.endswith('Restore a folder above it.'), message)

    def restores(self):
        """The commands that restore something, apart from the questions about disk space and the working folder."""
        return [command for command in self.commands()
                if 'rustic' in command or 'rclone' in command or mailArchive.PROGRAM in command]

    def test_mail_archive_is_restored_by_the_helper_under_the_two_accounts(self):
        self.root.outputExecutioner.side_effect = [
            '10\n', '5000\n',
            '[mail-archive] restored 4 mail files written, 32 index files of Dovecot left as they are on the server\n']
        self.assertEqual(1, self.routine('InitiateRestore', dict(snapshotid=SNAPSHOT, path='vmail-example.com.tar')))

        call = self.root.outputExecutioner.call_args_list[-1]
        # The helper is started with privilege, to start the two ends and for nothing else.
        self.assertEqual(1, len(call[0]))
        self.assertEqual({}, call[1])
        command = call[0][0]
        self.assertEqual(mailArchive.helper_command('restore', DOMAIN, 'examp1234',
                                                    '/home/example.com/incrementalbackups', program='rustic',
                                                    snapshot=SNAPSHOT), command)
        self.assertEqual([command], self.restores())
        words = shlex.split(command)
        self.assertEqual([mailArchive.PYTHON, mailArchive.PROGRAM, 'restore'], words[:3])
        options = dict(zip(words[3::2], words[4::2]))
        # rustic reads the repository as the website's account, with that
        # account's own storage settings; the mail account writes the mail.
        self.assertEqual({'--domain': DOMAIN, '--account': 'examp1234', '--program': 'rustic',
                          '--repository': '/home/example.com/incrementalbackups', '--snapshot': SNAPSHOT}, options)
        self.assertEqual('vmail', mailArchive.MAIL_ACCOUNT)
        self.assertNotIn('RCLONE_CONFIG', command)
        # What is unpacked is named by the website, not by the request.
        self.assertNotIn('vmail-example.com.tar', command)

        self.assertEqual(('Mail restored: 4 mail files written; 32 index files of Dovecot left as they are on the '
                          'server..,90', 3), self.statuses[-2])
        self.assertEqual(('Completed', 1), self.statuses[-1])

    def test_mail_archive_that_is_not_restored_fails_the_restore(self):
        for said in ('[mail-archive] failed No mail archive could be read from snapshot [200], x. '
                     'Nothing was written.\n', 'Traceback (most recent call last):\n', '', None):
            self.root.reset_mock()
            self.statuses = []
            self.root.outputExecutioner.side_effect = ['10\n', '5000\n', said]
            self.assertEqual(0, self.routine('InitiateRestore',
                                             dict(snapshotid=SNAPSHOT, path='vmail-example.com.tar')), said)
            message, state = self.statuses[-1]
            self.assertEqual(0, state)
            self.assertNotEqual('Completed', message)
            # Nothing a program printed can pass for the marks or the percentage of a status line.
            self.assertNotIn('[', message)
            self.assertNotIn(',', message)

    def test_mail_stored_as_a_folder_tree_is_refused_and_nothing_is_run_for_it(self):
        # Such a tree could only be written back by rustic running with
        # privilege on storage settings the website's account controls.
        for path in ('/home/vmail/example.com', '/home/vmail/example.com/info',
                     '/home/vmail/example.com/info/Maildir/cur'):
            self.root.reset_mock()
            self.statuses = []
            self.root.outputExecutioner.side_effect = ['10\n', '5000\n', (1, 'restored')]
            self.assertEqual(0, self.routine('InitiateRestore', dict(snapshotid=SNAPSHOT, path=path)), path)
            # Only the two questions about disk space were asked; nothing was restored, as any account.
            self.assertEqual(2, self.root.outputExecutioner.call_count, path)
            self.assertEqual(0, self.root.outputWithStatus.call_count, path)
            self.assertEqual([], self.restores(), path)
            message, state = self.statuses[-1]
            self.assertEqual(0, state)
            self.assertIn('does not restore mail in that form', message)
            self.assertIn('Take a new backup', message)

    def test_nothing_but_the_sites_own_mail_archive_reaches_the_privileged_helper(self):
        # Another website's archive, or a path made to look like this one's, selects nothing at all.
        for path in ('vmail-other.com.tar', 'vmail-example.com.evil.tar', '/vmail-example.com.tar',
                     'vmail-example.com.tar/../vmail-other.com.tar', '/home/vmail/other.com',
                     '/home/vmail/example.com/../other.com', '/home/vmail'):
            self.root.reset_mock()
            self.assertEqual(0, self.routine('InitiateRestore', dict(snapshotid=SNAPSHOT, path=path)), path)
            self.assertEqual([], self.commands(), path)

        # A directory merely named like the mail store, inside the site, is site
        # data: it is restored by rustic as the website's own account.
        self.root.reset_mock()
        self.root.outputExecutioner.side_effect = ['10\n', '5000\n']
        self.assertEqual(1, self.routine('InitiateRestore', dict(snapshotid=SNAPSHOT,
                                                                path='/home/example.com/home/vmail')))
        command, user = self.root.outputWithStatus.call_args[0]
        self.assertEqual('examp1234', user)
        self.assertEqual(restore_command('/home/example.com/incrementalbackups', SNAPSHOT,
                                         '/home/example.com/home/vmail'), command)

    def test_no_restore_runs_rustic_with_privilege(self):
        # Every command that names rustic is given to the website's account,
        # whatever is restored; the routine sets no storage settings for it.
        for path, answer in (('/home/example.com/public_html', (1, 'restored')),
                             ('vmail-example.com.tar', '[mail-archive] restored 1 mail files written\n'),
                             ('/home/vmail/example.com/info', (1, 'restored'))):
            self.root.reset_mock()
            self.root.outputExecutioner.side_effect = ['10\n', '5000\n', answer]
            self.routine('InitiateRestore', dict(snapshotid=SNAPSHOT, path=path))
            for call in self.calls():
                command = call[0][0]
                self.assertNotIn('RCLONE_CONFIG', command, path)
                if command.startswith('rustic ') or ' rustic -r ' in command:
                    self.assertEqual('examp1234', call[0][1], path)

    def test_database_is_restored_only_when_it_belongs_to_the_website(self):
        self.root.outputExecutioner.side_effect = ['10\n', '5000\n']
        self.databases.objects.filter.return_value.exists.return_value = False
        self.assertEqual(0, self.routine('InitiateRestore', dict(snapshotid=SNAPSHOT, path='other_db.sql')))
        self.mysql.restoreDatabaseBackup.assert_not_called()
        self.databases.objects.filter.assert_called_with(dbName='other_db', website=self.website)

        self.root.outputExecutioner.side_effect = ['10\n', '5000\n']
        self.databases.objects.filter.return_value.exists.return_value = True
        self.mysql.restoreDatabaseBackup.return_value = 1
        self.assertEqual(1, self.routine('InitiateRestore', dict(snapshotid=SNAPSHOT, path='exam_wp.sql')))
        arguments = self.mysql.restoreDatabaseBackup.call_args[0]
        self.assertEqual(('exam_wp', 'examp1234', SNAPSHOT), (arguments[0], arguments[7], arguments[8]))
        self.assertEqual(('Completed', 1), self.statuses[-1])

    def test_a_database_that_was_not_loaded_fails_the_restore_with_a_reason(self):
        self.root.outputExecutioner.side_effect = ['10\n', '5000\n']
        self.databases.objects.filter.return_value.exists.return_value = True
        self.mysql.restoreDatabaseBackup.return_value = 0
        self.assertEqual(0, self.routine('InitiateRestore', dict(snapshotid=SNAPSHOT, path='exam_wp.sql')))
        message, state = self.statuses[-1]
        self.assertEqual(0, state)
        self.assertTrue(message.startswith('Failed to restore the database: '), message)
        self.assertIn('main log', message)
        self.assertNotIn(('Completed', 1), self.statuses)

    def test_a_restore_stops_with_the_reason_when_the_settings_were_not_restored(self):
        # A restore restores the settings first; what that step reports ends the restore.
        self.root.outputExecutioner.side_effect = ['10\n', '5000\n']
        reason = 'The settings file of this snapshot could not be read from the backup storage. x'
        self.assertEqual(0, self.routine('InitiateRestore', dict(snapshotid=SNAPSHOT, path='/home/example.com'),
                                         config=lambda: (0, reason)))
        message, state = self.statuses[-1]
        self.assertEqual(0, state)
        self.assertIn(reason, message)
        # The files were not touched after that.
        self.assertEqual(0, self.root.outputWithStatus.call_count)
        self.assertNotIn(('Completed', 1), self.statuses)

    def config(self, **parts):
        content = {'DNSRecords': [], 'databases': [], 'EmailAddresses': []}
        content.update(parts)
        return json.dumps(content) + '\n'

    def test_config_is_read_as_the_site_user_and_foreign_mailboxes_are_left_alone(self):
        self.root.outputExecutioner.side_effect = [self.config(EmailAddresses=[
            {'email': 'info@example.com', 'password': 'hash-1'},
            {'email': 'ceo@victim.com', 'password': 'hash-2'}])]
        self.mail.createEmailAccount.return_value = (0, 'exists')
        self.mail.changeEmailPassword.return_value = (1, 'None')
        self.assertEqual((1, None), self.routine('RestoreConfig', dict(snapshotid=SNAPSHOT, path='x')))
        restore = self.root.outputWithStatus.call_args
        read, = self.root.outputExecutioner.call_args_list
        self.assertEqual('examp1234', restore[0][1])
        self.assertIn(' %s:/home/backup/example.com/config.json ' % SNAPSHOT, restore[0][0])
        # What rustic reports about the settings file is kept as the reason of a failure.
        self.assertTrue(restore[0][0].endswith(' 2>&1'), restore[0][0])
        self.assertEqual(('cat /home/example.com/config.json', 'examp1234'), read[0][:2])
        self.mail.createEmailAccount.assert_called_once_with(DOMAIN, 'info', 'hash-1')
        self.mail.changeEmailPassword.assert_called_once_with('info@example.com', 'hash-1', 1)

    def test_settings_that_could_not_be_restored_change_nothing(self):
        # A settings file an earlier restore left in the website's home would be
        # readable; it is not this snapshot's and is not looked at.
        for answer, expected in (((0, 'error: repository could not be opened\n'), 'repository could not be opened'),
                                 ((0, ''), 'gave no reason'), ((0, None), 'too long')):
            self.root.reset_mock()
            self.mail.reset_mock()
            self.mysql.reset_mock()
            self.dns.reset_mock()
            self.root.outputWithStatus.return_value = answer
            self.root.outputExecutioner.side_effect = [self.config(
                DNSRecords=[{'name': 'www.example.com', 'type': 'A', 'content': '192.0.2.9', 'ttl': 3600}],
                EmailAddresses=[{'email': 'info@example.com', 'password': 'old-hash'}],
                databases=[{'exam_wp': [{'user': 'exam_wp', 'host': 'localhost', 'password': 'old-hash'}]}])]
            state, reason = self.routine('RestoreConfig', dict(snapshotid=SNAPSHOT, path='x'))
            self.assertEqual(0, state)
            self.assertTrue(reason.startswith('The settings file of this snapshot could not be read from the '
                                              'backup storage'), reason)
            self.assertIn(expected, reason)
            self.assertEqual(0, self.root.outputExecutioner.call_count)
            self.assertEqual([], self.dns.method_calls)
            self.assertEqual([], self.mail.method_calls)
            self.assertEqual([], self.mysql.method_calls)

    def test_a_settings_file_that_cannot_be_read_stops_the_restore(self):
        for content in ('', 'cat: /home/example.com/config.json: No such file or directory\n', '{"DNSRecords": ['):
            self.root.reset_mock()
            self.root.outputExecutioner.side_effect = [content]
            self.assertEqual((0, 'The settings file of this snapshot is not a readable settings file.'),
                             self.routine('RestoreConfig', dict(snapshotid=SNAPSHOT, path='x')))
            self.assertEqual([], self.dns.method_calls)

    SOA = 'ns1.example.com hostmaster.example.com %d 10800 3600 604800 3600'

    def dns_records(self):
        return [{'name': 'example.com', 'type': 'SOA', 'content': self.SOA % 2026120101, 'ttl': 3600},
                {'name': 'www.example.com', 'type': 'A', 'content': '192.0.2.9', 'ttl': 3600},
                {'name': 'example.com', 'type': 'SOA', 'content': self.SOA % 2026120102, 'ttl': 3600},
                {'name': 'www.other.com', 'type': 'A', 'content': '192.0.2.9', 'ttl': 3600}]

    def restore_dns(self):
        self.dns.reset_mock()
        self.root.outputExecutioner.side_effect = [self.config(DNSRecords=self.dns_records())]
        self.assertEqual((1, None), self.routine('RestoreConfig', dict(snapshotid=SNAPSHOT, path='x')))
        return [(call[0][1], call[0][2], call[0][3]) for call in self.dns.createDNSRecord.call_args_list]

    def test_a_restore_leaves_the_zones_own_soa_record_and_adds_none(self):
        self.soa = [(7, self.SOA % 2026122705)]
        for restore in range(3):
            self.assertEqual([('www.example.com', 'A', '192.0.2.9')], self.restore_dns())
            self.assertEqual([(7, self.SOA % 2026122705)], self.soa)
            # Nothing was removed, so the serial is not raised for it.
            self.dns.incrementSOASerial.assert_not_called()

    def test_a_zone_without_an_soa_record_takes_one_from_the_backup(self):
        self.soa = []
        self.assertEqual([('example.com', 'SOA', self.SOA % 2026120101), ('www.example.com', 'A', '192.0.2.9')],
                         self.restore_dns())

    def test_soa_records_added_by_earlier_restores_are_removed_by_the_next_restore(self):
        # The zone's own record has the highest serial: every change of the zone raised all of them alike.
        self.soa = [(7, self.SOA % 2026122705), (31, self.SOA % 2026120104), (44, self.SOA % 2026120103)]
        self.assertEqual([('www.example.com', 'A', '192.0.2.9')], self.restore_dns())
        self.assertEqual([(7, self.SOA % 2026122705)], self.soa)
        self.dns.incrementSOASerial.assert_called_once()

        # Whichever has the highest serial stays; of equal ones the oldest.
        self.soa = [(7, self.SOA % 5), (31, self.SOA % 9), (44, self.SOA % 9), (50, 'not an SOA text')]
        self.restore_dns()
        self.assertEqual([(31, self.SOA % 9)], self.soa)

    def test_a_dns_fault_is_noted_and_does_not_stop_the_restore(self):
        self.modules['dns.models'].Domains.objects.get.side_effect = LookupError('Domains matching query does not exist.')
        try:
            self.assertEqual([], self.restore_dns())
        finally:
            self.modules['dns.models'].Domains.objects.get.side_effect = None
        self.assertIn('restoring dns config', self.statuses[-1][0])

    def test_config_restore_refuses_an_unchecked_snapshot(self):
        result = self.routine('RestoreConfig', dict(snapshotid=SNAPSHOT + ';id', path='x'))
        self.assertEqual(0, result[0])
        self.assertEqual([], self.commands())


if __name__ == '__main__':
    unittest.main()
