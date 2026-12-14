"""Run the scheduler's remote (SFTP) backup job against stand-ins.

startNormalBackups is taken from IncScheduler.py as it is and run with a fake
destination, fake websites and fake job records: no panel, database or network.
"""
import ast
import json
import os
from pathlib import Path
import sys
import tempfile
import time
from types import ModuleType, SimpleNamespace
import unittest
from unittest import mock

from plogical import normalBackupUtilities
from plogical.test_remote_backup_helpers import DAY, FakeSFTP, run_folder


SOURCE = Path(__file__).with_name('IncScheduler.py')
METHODS = ('startNormalBackups', 'notifyOneClickBackupFailure', 'sendBackupFailureEmail')
HELPERS = (
    'backup_failure_detail', 'backup_failure_notice', 'backup_job_has_sites',
    'combined_failure_reason', 'remove_empty_remote_folder',
    'connect_backup_destination', 'domains_without_backup', 'move_local_backup_archive',
    'normalize_backup_retention_days', 'prepare_local_backup_run', 'prune_expired_local_backup_runs',
    'prune_remote_backups', 'remote_backup_retention_days', 'remote_command_was_refused',
    'remote_folder_exists', 'remote_retention_find_commands', 'run_upload_command',
    'scp_upload_arguments', 'sftp_makedirs', 'ssh_transport_is_active', 'upload_backup_archive',
)


class Destination(FakeSFTP):
    """The remote account: a file tree plus what was asked of it."""

    def __init__(self):
        FakeSFTP.__init__(self)
        self.events = []
        self.put_error = None
        self.sessions = 0

    def now(self):
        return time.time()

    def add_now(self, path, kind='file', size=4096):
        self.tree[path] = (kind, self.now(), size)

    def put(self, local, remote):
        self.events.append(('put', remote))
        if self.put_error:
            raise self.put_error
        self.add_now(remote, 'file', os.path.getsize(local))

    def close(self):
        pass

    def mkdir(self, path):
        FakeSFTP.mkdir(self, path)
        self.events.append(('sftp-mkdir', path))

    def remove(self, path):
        FakeSFTP.remove(self, path)
        self.events.append(('remove', path))


class Transport(object):
    def __init__(self):
        self.active = True
        self.keepalive = None

    def is_active(self):
        return self.active

    def set_keepalive(self, seconds):
        self.keepalive = seconds


class Client(object):
    def __init__(self, destination, options):
        self.destination = destination
        self.options = options
        self.connections = 0
        self.transport = None
        self.closed = False

    def set_missing_host_key_policy(self, policy):
        pass

    def connect(self, host, **kwargs):
        if self.options.get('connect_error'):
            raise self.options['connect_error']
        self.connections += 1
        self.transport = Transport()

    def get_transport(self):
        return self.transport

    def exec_command(self, command, timeout=None):
        self.destination.events.append(('exec', command))
        if self.options.get('commands_refused'):
            raise RuntimeError('Channel closed.')
        status, errors = 0, self.options.get('mkdir_stderr', b'')
        if command.startswith('mkdir -p '):
            path = command[len('mkdir -p '):]
            parent = os.path.dirname(path)
            if parent and parent not in self.destination.tree:
                self.destination.add_now(parent, 'dir', 0)
            self.destination.add_now(path, 'dir', 0)
        stdout = SimpleNamespace(channel=SimpleNamespace(recv_exit_status=lambda: status),
                                 read=lambda: b'')
        stderr = SimpleNamespace(read=lambda: errors)
        return None, stdout, stderr

    def open_sftp(self):
        if not self.transport or not self.transport.active:
            raise RuntimeError('SSH session not active')
        self.destination.sessions += 1
        return self.destination

    def close(self):
        self.closed = True


class Rows(object):
    """Stands in for the NormalBackupJobLogs model."""

    def __init__(self):
        self.saved = []
        self.objects = SimpleNamespace(filter=lambda **kw: SimpleNamespace(delete=lambda: None))

    def __call__(self, owner=None, status=None, message=None):
        return SimpleNamespace(save=lambda: self.saved.append((owner.name, status, message)))

    def errors(self):
        return [message for _, status, message in self.saved if status == 1]

    def messages(self):
        return [message for _, _, message in self.saved]


class RemoteBackupJobTests(unittest.TestCase):
    def setUp(self):
        self.scratch = tempfile.TemporaryDirectory()
        self.addCleanup(self.scratch.cleanup)
        self.destination = Destination()
        self.destination.add_now('cpbackups', 'dir', 0)
        self.options = {}
        self.clients = []
        self.rows = Rows()
        self.logs = []
        self.emails = []
        self.archives = []
        self.scp_runs = []
        self.scp_result = (0, '')
        self.local_failures = {}
        self.one_click_users = {'ocuser'}
        self.key_error = None
        self.posts = []
        self.post_error = None
        self.post_attempts = 0

    # ---- stand-ins -------------------------------------------------------

    def job(self, name='nightly', sites=('a.example', 'b.example'), retention=0, all_sites=False,
            username='ocuser', path='cpbackups'):
        config = {'frequency': 'Daily', 'retention': retention}
        if all_sites:
            config['allSites'] = 'all'
        selected = [SimpleNamespace(domain=SimpleNamespace(domain=domain)) for domain in sites]
        job = SimpleNamespace(
            name=name,
            config=json.dumps(config),
            owner=SimpleNamespace(config=json.dumps({
                'type': 'SFTP', 'ip': '192.0.2.10', 'username': username, 'port': '22', 'path': path})),
            normalbackupsites_set=SimpleNamespace(
                count=lambda: len(selected),
                all=lambda: SimpleNamespace(order_by=lambda field: selected)),
        )
        job.save = lambda: None
        return job

    def create_local_backup(self, domain, log_path):
        if domain in self.local_failures:
            self.schedule.lastError = self.local_failures[domain]
            return 0, '/home/%s/backup/backup-%s' % (domain, domain)
        base = os.path.join(self.scratch.name, 'backup-%s-%s' % (domain, time.strftime('%m.%d.%Y_%H-%M-%S')))
        with open(base + '.tar.gz', 'wb') as archive:
            archive.write(b'x' * 4096)
        self.archives.append(base + '.tar.gz')
        return 1, base

    def run_scp(self, arguments):
        self.scp_runs.append(arguments)
        self.destination.events.append(('scp', arguments[-1]))
        status, errors = self.scp_result
        if status == 0:
            remote = arguments[-1].split(':', 1)[1] + os.path.basename(arguments[-2])
            self.destination.add_now(remote, 'file', os.path.getsize(arguments[-2]))
        return status, errors

    def make_client(self):
        client = Client(self.destination, self.options)
        self.clients.append(client)
        return client

    def load_key(self, path):
        if self.key_error:
            raise self.key_error
        return 'key'

    def run_jobs(self, jobs, websites=()):
        self.schedule = SimpleNamespace(INFO=0, ERROR=1, lastError='',
                                        createLocalBackup=self.create_local_backup)
        site_rows = [SimpleNamespace(domain=domain) for domain in websites]

        def one_click_get(sftpUser=None):
            if sftpUser not in self.one_click_users:
                raise LookupError(sftpUser)
            return SimpleNamespace(subscription='sub_fixture', sftpUser=sftpUser)

        def post(url, headers=None, data=None, timeout=None):
            self.post_attempts += 1
            if self.post_error:
                raise self.post_error
            self.posts.append((url, json.loads(data)))
            return SimpleNamespace(status_code=200, json=lambda: {'status': 1})

        namespace = {
            'json': json, 'time': time, 'os': os, 'socket': SimpleNamespace(gethostname=lambda: 'panel.test'),
            'multi': SimpleNamespace(Thread=object),
            'paramiko': SimpleNamespace(
                SSHClient=self.make_client, AutoAddPolicy=lambda: None,
                RSAKey=SimpleNamespace(from_private_key_file=self.load_key)),
            'NormalBackupJobs': SimpleNamespace(objects=SimpleNamespace(all=lambda: jobs)),
            'NormalBackupJobLogs': self.rows,
            'Websites': SimpleNamespace(objects=SimpleNamespace(
                get=lambda domain=None: SimpleNamespace(domain=domain),
                all=lambda: SimpleNamespace(order_by=lambda field: site_rows))),
            'logging': SimpleNamespace(writeToFile=self.logs.append, SendEmail=mock.Mock()),
            'requests': SimpleNamespace(post=post),
            'print': lambda *args, **kwargs: None,
        }
        for helper in HELPERS:
            namespace[helper] = getattr(normalBackupUtilities, helper)
        namespace['run_upload_command'] = self.run_scp

        module = ast.parse(SOURCE.read_text(encoding='utf-8'))
        cls = next(node for node in module.body
                   if isinstance(node, ast.ClassDef) and node.name == 'IncScheduler')
        cls.body = [node for node in cls.body
                    if isinstance(node, ast.Assign)
                    or (isinstance(node, ast.FunctionDef) and node.name in METHODS)]
        exec(compile(ast.Module(body=[cls], type_ignores=[]), str(SOURCE), 'exec'), namespace)
        scheduler = namespace['IncScheduler']
        scheduler.sendBackupFailureEmail = staticmethod(
            lambda domain, when, detail='': self.emails.append((domain, detail)))

        def stub(name, **attributes):
            module = ModuleType(name)
            for key, value in attributes.items():
                setattr(module, key, value)
            return module

        modules = {
            'plogical.processUtilities': stub('plogical.processUtilities', ProcessUtilities=SimpleNamespace()),
            'plogical.backupSchedule': stub('plogical.backupSchedule', backupSchedule=self.schedule),
            'plogical.acl': stub('plogical.acl', ACLManager=SimpleNamespace(fetchIP=lambda: '192.0.2.1')),
            'IncBackups.models': stub('IncBackups.models', OneClickBackups=SimpleNamespace(objects=SimpleNamespace(
                get=one_click_get,
                filter=lambda sftpUser=None: SimpleNamespace(exists=lambda: sftpUser in self.one_click_users)))),
        }
        with mock.patch.dict(sys.modules, modules):
            scheduler.startNormalBackups('Daily')
        return scheduler

    def commands(self):
        return [detail for kind, detail in self.destination.events if kind == 'exec']

    def run_folders(self):
        return [name for name in self.destination.children('cpbackups')
                if self.destination.tree[name][0] == 'dir']

    # ---- a job with nothing selected (C) and jobs after a failed one (F) ----

    def test_job_without_websites_reports_an_error_and_makes_no_connection(self):
        self.run_jobs([self.job(sites=())])

        self.assertEqual([], self.clients)
        self.assertEqual([], self.destination.events)
        self.assertEqual(1, len(self.rows.errors()))
        self.assertTrue(self.rows.errors()[0].startswith('No websites are selected for this backup job'))
        self.assertEqual(1, len(self.emails))
        self.assertEqual(1, len(self.posts))
        url, payload = self.posts[0]
        self.assertEqual('https://platform.cyberpersons.com/Billing/BackupFailedNotify', url)
        self.assertEqual('failed', payload['status'])
        self.assertEqual('sub_fixture', payload['sub'])
        self.assertIn('No websites are selected', payload['message'])

    def test_job_for_all_sites_runs_without_a_selection(self):
        self.run_jobs([self.job(sites=(), all_sites=True)], websites=('a.example',))
        self.assertEqual([], self.rows.errors())
        self.assertEqual(1, len(self.scp_runs))

    def test_job_without_websites_does_not_stop_the_next_job(self):
        self.run_jobs([self.job('empty', sites=()), self.job('nightly', sites=('a.example',))])
        self.assertEqual(1, len(self.rows.errors()))
        self.assertTrue(any(message.startswith('Backup completed for a.example') for message in self.rows.messages()))

    def test_unreadable_key_fails_each_job_and_the_loop_goes_on(self):
        self.key_error = IOError('No such file: /root/.ssh/cyberpanel')
        self.run_jobs([self.job('first'), self.job('second')])
        self.assertEqual(['first', 'second'], [owner for owner, status, _ in self.rows.saved if status == 1])
        self.assertTrue(all('could not be loaded' in message for message in self.rows.errors()))
        self.assertEqual(0, sum(client.connections for client in self.clients))

    # ---- the normal run (A, B, D, G) ----

    def test_successful_run_uploads_each_archive_once_and_cleans_up(self):
        self.run_jobs([self.job()])

        self.assertEqual([], self.rows.errors())
        self.assertEqual(2, len(self.scp_runs))
        self.assertFalse(any(kind == 'put' for kind, _ in self.destination.events))
        self.assertEqual(2, len(self.archives))
        self.assertFalse(any(os.path.exists(path) for path in self.archives))
        self.assertEqual([], self.posts)
        self.assertEqual([], self.emails)
        self.assertTrue(self.clients[0].closed)
        self.assertEqual(30, self.clients[0].transport.keepalive)
        self.assertEqual(1, len(self.run_folders()))
        self.assertEqual(2, len(self.destination.children(self.run_folders()[0])))
        # No retention configured: nothing is removed and no find runs.
        self.assertFalse(any(kind == 'remove' for kind, _ in self.destination.events))
        self.assertTrue(all(command.startswith('mkdir -p cpbackups/') for command in self.commands()))

    def test_retention_runs_before_the_folder_is_made_and_keeps_it(self):
        old = self.destination
        expired = run_folder(old, '01.01.2020_01-00-00', 0)
        recent = run_folder(old, '01.09.2020_01-00-00', 0)
        for name in list(old.tree):
            if name.startswith(expired):
                old.tree[name] = (old.tree[name][0], time.time() - 40 * DAY, 4096)
            elif name.startswith(recent):
                old.tree[name] = (old.tree[name][0], time.time() - 20 * DAY, 4096)

        self.run_jobs([self.job(retention=7)])

        kinds = [kind for kind, _ in old.events]
        self.assertLess(kinds.index('remove'), kinds.index('exec'))
        self.assertNotIn(expired, old.tree)
        # Every older set is past retention: the newest of them stays.
        self.assertEqual(2, len(old.children(recent)))
        self.assertEqual(2, len(self.run_folders()))
        self.assertFalse(any('find ' in command for command in self.commands()))
        self.assertEqual([], self.rows.errors())

    def test_banner_on_stderr_with_exit_status_zero_is_not_an_error(self):
        self.options['mkdir_stderr'] = b'Authorized use only.\n'
        self.run_jobs([self.job(sites=('a.example',))])
        self.assertEqual([], self.rows.errors())
        self.assertEqual(1, len(self.scp_runs))
        self.assertTrue(any('printed: Authorized use only.' in line for line in self.logs))

    def test_sftp_only_destination_gets_its_folder_and_uploads_over_sftp(self):
        self.options['commands_refused'] = True
        self.run_jobs([self.job(sites=('a.example',))])
        self.assertEqual([], self.rows.errors())
        self.assertEqual([], self.scp_runs)
        self.assertEqual(1, len([1 for kind, _ in self.destination.events if kind == 'put']))
        self.assertEqual(1, len(self.run_folders()))
        self.assertEqual([], self.posts)

    def test_folder_that_cannot_be_created_fails_the_job_only(self):
        self.options['commands_refused'] = True
        self.destination.mkdir = mock.Mock(side_effect=IOError('Permission denied'))
        self.run_jobs([self.job('first', sites=('a.example',))])
        self.assertEqual(1, len(self.rows.errors()))
        self.assertIn('could not be created on the destination', self.rows.errors()[0])
        self.assertEqual([], self.archives)
        self.assertTrue(self.clients[0].closed)

    # ---- uploads that fail (D, G) ----

    def test_scp_failure_falls_back_to_sftp_without_a_second_scp(self):
        self.scp_result = (1, 'scp: Connection closed')
        self.run_jobs([self.job(sites=('a.example',))])
        self.assertEqual([], self.rows.errors())
        self.assertEqual(1, len(self.scp_runs))
        self.assertEqual(1, len([1 for kind, _ in self.destination.events if kind == 'put']))
        self.assertTrue(any('scp exited with status 1: scp: Connection closed' in line for line in self.logs))
        self.assertFalse(os.path.exists(self.archives[0]))
        self.assertEqual([], self.posts)

    def test_failed_upload_removes_the_archive_and_notifies_once(self):
        self.scp_result = (1, 'scp: write: Disk quota exceeded')
        self.destination.put_error = IOError('Failure')
        self.run_jobs([self.job()])

        self.assertEqual(2, len(self.rows.errors()))
        self.assertTrue(all(message.startswith('Backup transfer failed for ') for message in self.rows.errors()))
        self.assertIn('Disk quota exceeded', self.rows.errors()[0])
        self.assertEqual(2, len(self.archives))
        self.assertFalse(any(os.path.exists(path) for path in self.archives))
        self.assertEqual(['a.example', 'b.example'], [domain for domain, _ in self.emails])
        # One notice for the run, naming both websites.
        self.assertEqual(1, len(self.posts))
        self.assertEqual('Backup Failed for 2 websites on 192.0.2.1', self.posts[0][1]['subject'])
        self.assertIn('- a.example\n- b.example', self.posts[0][1]['message'])
        # The notice gives each website's reason, and the standard text is not used.
        self.assertIn('a.example: Remote transfer failed: scp exited with status 1: scp: write: '
                      'Disk quota exceeded; SFTP upload failed: Failure', self.posts[0][1]['message'])
        self.assertIn('b.example: Remote transfer failed: ', self.posts[0][1]['message'])
        self.assertNotIn('was not found on the remote server', self.posts[0][1]['message'])
        self.assertTrue(self.clients[0].closed)
        # Nothing was uploaded: the run's empty folder is gone again.
        self.assertEqual([], self.run_folders())

    def test_dropped_connection_is_reopened_for_the_sftp_upload(self):
        self.scp_result = (255, 'Connection timed out')

        def drop_then_fail(arguments):
            self.clients[0].transport.active = False
            return self.scp_result
        self.run_scp = drop_then_fail

        self.run_jobs([self.job(sites=('a.example',))])

        self.assertEqual(2, self.clients[0].connections)
        self.assertEqual([], self.rows.errors())
        self.assertEqual(1, len([1 for kind, _ in self.destination.events if kind == 'put']))

    def test_failed_local_backup_reports_its_reason_and_notifies(self):
        self.local_failures['b.example'] = 'Not enough free disk space to create this backup. [2065][5009]'
        self.run_jobs([self.job()])

        self.assertEqual(1, len(self.rows.errors()))
        self.assertTrue(self.rows.errors()[0].startswith('Backup failed for b.example on '))
        self.assertIn('Not enough free disk space', self.rows.errors()[0])
        self.assertEqual([('b.example', 'Not enough free disk space to create this backup. [2065][5009]')],
                         self.emails)
        self.assertEqual(1, len(self.posts))
        self.assertEqual('Backup Failed for b.example on 192.0.2.1', self.posts[0][1]['subject'])
        self.assertIn('b.example: Not enough free disk space to create this backup. [2065][5009]',
                      self.posts[0][1]['message'])
        # One website was uploaded, so the run's folder stays.
        self.assertEqual(1, len(self.run_folders()))

    def test_run_without_any_upload_removes_its_empty_folder(self):
        self.local_failures['a.example'] = 'failed'
        earlier = run_folder(self.destination, '12.01.2026_01-00-00', 0)
        self.run_jobs([self.job(sites=('a.example',))])
        self.assertEqual([earlier], self.run_folders())
        self.assertEqual(2, len(self.destination.children(earlier)))
        self.assertFalse(any(kind == 'remove' for kind, _ in self.destination.events))

    def test_folder_with_a_file_left_in_it_is_not_removed(self):
        # The upload failed and its part-written file could not be removed.
        self.scp_result = (1, 'scp: Connection closed')
        real_run_scp = self.run_scp

        def partial_upload(arguments):
            remote = arguments[-1].split(':', 1)[1] + os.path.basename(arguments[-2])
            self.destination.add_now(remote, 'file', 10)
            self.destination.fail_on.add(remote)
            return real_run_scp(arguments)
        self.run_scp = partial_upload
        self.destination.put_error = IOError('Failure')

        self.run_jobs([self.job(sites=('a.example',))])

        self.assertEqual(1, len(self.run_folders()))
        self.assertEqual(1, len(self.destination.children(self.run_folders()[0])))
        self.assertEqual(1, len(self.posts))

    def test_other_destinations_are_not_reported_to_the_platform(self):
        self.scp_result = (1, 'refused')
        self.destination.put_error = IOError('Failure')
        self.destination.add_now('/home/backup', 'dir', 0)
        self.run_jobs([self.job(username='root', path='/home/backup', sites=('a.example',)),
                       self.job('empty', username='root', sites=())])
        self.assertEqual(2, len(self.rows.errors()))
        self.assertEqual([], self.posts)

    def test_notice_failure_does_not_stop_the_scheduler(self):
        self.post_error = RuntimeError('network unreachable')
        self.local_failures['a.example'] = 'failed'
        self.run_jobs([self.job('first', sites=('a.example',)), self.job('second', sites=('b.example',))])
        self.assertEqual(1, self.post_attempts)
        self.assertEqual([], self.posts)
        self.assertTrue(any(message.startswith('Backup completed for b.example') for message in self.rows.messages()))
        self.assertTrue(any('network unreachable' in line for line in self.logs))

if __name__ == '__main__':
    unittest.main()
