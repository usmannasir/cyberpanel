"""A backup goes only to a destination the panel offers, and request words stay single words of a command."""
import io
import json
import os
from pathlib import Path
import shlex
import shutil
import stat
import tempfile
from types import SimpleNamespace
import unittest
from unittest import mock

from IncBackups import destinations
from IncBackups.IncBackupProvider import IncBackupProvider
from IncBackups.jobStatus import job_end, FAILED
from IncBackups.test_schedule_access import load_functions
from plogical.test_child_domain_conversion import load_method

CONTROL = 'IncBackups/IncBackupsControl.py'
# Words a request can carry: none of them may end a command or start another.
HOSTILE = ("x'; id; '", '$(id)', '`id`', 'a b', 'a || id', 'a\nid', '--target /etc', "'$(id)'",
           {'a': "'$(id)"}, ['a', ';id'], 7)


class StoredDestinations(unittest.TestCase):
    """Destinations as an administrator stores them: one file each, in two folders."""

    def setUp(self):
        self.home = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.home)
        self.paths = SimpleNamespace(SFTP=SimpleNamespace(value=os.path.join(self.home, 'sftp')),
                                     AWS=SimpleNamespace(value=os.path.join(self.home, 'aws')))
        patcher = mock.patch.object(destinations, 'IncBackupPath', self.paths)
        patcher.start()
        self.addCleanup(patcher.stop)

    def store(self, kind, name, content=''):
        folder = getattr(self.paths, kind).value
        os.makedirs(folder, exist_ok=True)
        with open(os.path.join(folder, name), 'w') as handle:
            handle.write(content)


class OfferedDestinationTests(StoredDestinations):
    def test_nothing_stored_leaves_local_where_the_page_has_it(self):
        self.assertEqual(['local'], destinations.offered(local=True))
        self.assertEqual([], destinations.offered())

    def test_each_stored_destination_is_offered(self):
        self.store('SFTP', '203.0.113.9', '203.0.113.9\n22')
        self.store('AWS', 'AKIAEXAMPLE', 'secret')
        self.assertEqual(['local', 'sftp:203.0.113.9', 's3:s3.amazonaws.com/AKIAEXAMPLE'],
                         destinations.offered(local=True))
        self.assertEqual(['sftp:203.0.113.9', 's3:s3.amazonaws.com/AKIAEXAMPLE'], destinations.offered())

    def test_only_an_offered_destination_is_accepted_letter_for_letter(self):
        self.store('SFTP', '203.0.113.9')
        self.store('AWS', 'AKIAEXAMPLE')
        for value in ('local', 'sftp:203.0.113.9', 's3:s3.amazonaws.com/AKIAEXAMPLE'):
            self.assertTrue(destinations.is_offered(value, local=True), value)
        self.assertFalse(destinations.is_offered('local'))
        for value in ('', 'Local', 'local ', 'local\n', 'sftp:', 'sftp:203.0.113.9||id', 'sftp:203.0.113.9\n',
                      'sftp:203.0.113.10', 'sftp:../aws/AKIAEXAMPLE', 's3:s3.amazonaws.com/',
                      's3:s3.amazonaws.com/..', 's3:other/AKIAEXAMPLE', '203.0.113.9', None, 7, ['local'],
                      {'local': 1}, b'local'):
            self.assertFalse(destinations.is_offered(value, local=True), repr(value))


class RequestTestCase(StoredDestinations):
    """The handlers of IncBackups/views.py that pass a destination or a password on."""

    def setUp(self):
        super().setUp()
        self.store('SFTP', '203.0.113.9')
        self.store('AWS', 'AKIAEXAMPLE', 'secret')
        self.jobs = mock.Mock()
        self.root = mock.Mock()
        self.root.debugPath = os.path.join(self.home, 'no-debug')
        self.root.outputExecutioner.return_value = 'Wrong Password!'
        self.acl = mock.Mock()
        self.acl.checkOwnership.return_value = 1
        self.acl.currentContextPermission.return_value = 1
        self.acl.loadedACL.return_value = {'admin': 0}
        self.acl.loadErrorJson.side_effect = lambda flag, value: json.dumps({'status': 0, 'denied': 1, flag: value})
        self.snapshots = mock.Mock()
        self.views = load_functions('IncBackups/views.py', (
            '_get_user_acl', '_single_name', '_whole_number', 'add_destination', 'fetch_current_backups',
            'submit_backup_creation', 'restore_point'), dict(
            json=json, shlex=shlex, stat=stat, time=SimpleNamespace(sleep=lambda seconds: None), Path=Path,
            randint=lambda low, high: 4321, status_number=lambda: '4321', HttpResponse=lambda content: content, ACLManager=self.acl,
            Administrator=mock.Mock(), IncJobs=self.jobs, JobSnapshots=self.snapshots, Websites=mock.Mock(),
            IncBackupProvider=IncBackupProvider, IncBackupPath=self.paths, pu=self.root,
            vhu=SimpleNamespace(cyberPanel='/usr/local/CyberCP'), is_offered=destinations.is_offered,
            logging=SimpleNamespace(writeToFile=mock.Mock())))

    def call(self, handler, **body):
        request = SimpleNamespace(session={'userID': 7}, body=json.dumps(body).encode())
        return json.loads(self.views[handler](request))


class BackupAndRestoreRequestTests(RequestTestCase):
    NOT_OFFERED = ('sftp:203.0.113.10', 'sftp:203.0.113.9||id', 'sftp:203.0.113.9\n', 's3:s3.amazonaws.com/OTHER',
                   'x:y', '', None, ['local'], {'a': 1})

    def test_backup_starts_for_an_offered_destination(self):
        for destination in ('local', 'sftp:203.0.113.9', 's3:s3.amazonaws.com/AKIAEXAMPLE'):
            self.jobs.reset_mock()
            answer = self.call('submit_backup_creation', websiteToBeBacked='a.example',
                               backupDestinations=destination, websiteData=True)
            self.assertEqual(1, answer['status'], destination)
            function, arguments = self.jobs.call_args[0]
            self.assertEqual('createBackup', function)
            self.assertEqual(destination, arguments['backupDestinations'])
            self.jobs.return_value.start.assert_called_once_with()

    def test_backup_does_not_start_for_any_other_destination(self):
        for destination in self.NOT_OFFERED:
            answer = self.call('submit_backup_creation', websiteToBeBacked='a.example',
                               backupDestinations=destination)
            self.assertEqual((0, 0), (answer['status'], answer['metaStatus']), repr(destination))
            self.assertIn('destination', answer['error_message'])
        self.jobs.assert_not_called()

    def test_backup_of_somebody_elses_website_is_refused_first(self):
        self.acl.checkOwnership.return_value = 0
        answer = self.call('submit_backup_creation', websiteToBeBacked='b.example', backupDestinations='nowhere')
        self.assertEqual(1, answer['denied'])
        self.jobs.assert_not_called()

    def test_remote_backups_are_listed_only_from_a_remote_destination_of_the_page(self):
        self.jobs.return_value.fetchCurrentBackups.return_value = json.dumps({'status': 1, 'data': []})
        answer = self.call('fetch_current_backups', websiteToBeBacked='a.example',
                           backupDestinations='s3:s3.amazonaws.com/AKIAEXAMPLE', password='typed')
        self.assertEqual(1, answer['status'])
        self.assertEqual({'website': 'a.example', 'backupDestinations': 's3:s3.amazonaws.com/AKIAEXAMPLE',
                          'password': 'typed'}, self.jobs.call_args[0][1])
        self.jobs.reset_mock()
        # The restore page has no local destination.
        for destination in self.NOT_OFFERED + ('local',):
            answer = self.call('fetch_current_backups', websiteToBeBacked='a.example',
                               backupDestinations=destination, password='typed')
            self.assertEqual(0, answer['status'], repr(destination))
            self.assertIn('destination', answer['error_message'])
        self.jobs.assert_not_called()

    def test_remote_restore_starts_only_for_a_remote_destination_of_the_page(self):
        body = dict(websiteToBeBacked='a.example', jobid='1a2b3c4d', reconstruct='remote', password='typed',
                    path='/home/a.example')
        answer = self.call('restore_point', backupDestinations='sftp:203.0.113.9', **body)
        self.assertEqual(1, answer['status'])
        self.assertEqual('sftp:203.0.113.9', self.jobs.call_args[0][1]['backupDestinations'])
        self.jobs.reset_mock()
        for destination in self.NOT_OFFERED + ('local',):
            answer = self.call('restore_point', backupDestinations=destination, **body)
            self.assertEqual((0, 0), (answer['status'], answer['metaStatus']), repr(destination))
        self.jobs.assert_not_called()

    def test_restore_of_a_recorded_snapshot_names_no_destination(self):
        self.snapshots.objects.filter.return_value.exists.return_value = True
        answer = self.call('restore_point', websiteToBeBacked='a.example', jobid=12, reconstruct='')
        self.assertEqual(1, answer['status'])
        self.assertEqual({'website': 'a.example', 'jobid': 12, 'reconstruct': '',
                          'tempPath': str(Path('/home/cyberpanel/') / '4321')}, self.jobs.call_args[0][1])


class NewDestinationTests(RequestTestCase):
    def commands(self):
        return [call[0][0] for call in self.root.outputExecutioner.call_args_list + self.root.executioner.call_args_list]

    def stored(self, kind):
        return sorted(os.listdir(getattr(self.paths, kind).value))

    def test_host_password_and_port_are_one_word_each(self):
        for password in ('plain', 'two words', 'quote"mark', '#hash!', '-dash'):
            self.root.reset_mock()
            answer = self.call('add_destination', type='SFTP', IPAddress='backup.example.net', password=password,
                               backupSSHPort='2222')
            self.assertEqual({'status': 0, 'error_message': 'Wrong Password!'}, answer)
            self.assertEqual(['/usr/local/CyberCP/bin/python', '/usr/local/CyberCP/plogical/backupUtilities.py',
                              'submitDestinationCreation', '--ipAddress', 'backup.example.net', '--password',
                              password, '--port', '2222', '--user', 'root'], shlex.split(self.commands()[0]))
            self.assertEqual(1, len(self.commands()))

    def test_port_may_be_left_out_or_be_a_number(self):
        for body, port in (({}, '22'), ({'backupSSHPort': 2200}, '2200'), ({'backupSSHPort': '22'}, '22')):
            self.root.reset_mock()
            self.call('add_destination', type='sftp', IPAddress='203.0.113.20', password='plain', **body)
            self.assertEqual(port, shlex.split(self.commands()[0])[8])

    def test_anything_else_runs_no_command_and_stores_nothing(self):
        good = dict(type='SFTP', IPAddress='203.0.113.20', password='plain', backupSSHPort='22')
        for key, values in (
                ('IPAddress', ('', '.', '..', '../aws/AKIAEXAMPLE', '/etc/cron.d/x', 'a/b', 'a\\b', 'a b', 'a\tb',
                               'a\nb', None, 7, ['203.0.113.20'], {'a': "'$(id)"})),
                ('password', (None, 7, ['plain'], {'a': "'$(id)"}, True)),
                ('backupSSHPort', ('', '22 -o x', '-1', '2e2', None, 22.5, True, ['22'], {'a': "'$(id)"}))):
            for value in values:
                answer = self.call('add_destination', **dict(good, **{key: value}))
                self.assertEqual(0, answer['status'], (key, value))
                self.assertIn('Invalid', answer['error_message'])
        self.assertEqual([], self.commands())
        self.assertEqual(['203.0.113.9'], self.stored('SFTP'))

    def test_access_key_is_stored_under_its_own_name_only(self):
        answer = self.call('add_destination', type='AWS', AWS_ACCESS_KEY_ID='AKIANEW', AWS_SECRET_ACCESS_KEY='s/+=')
        self.assertEqual({'status': 1}, answer)
        path = os.path.join(self.paths.AWS.value, 'AKIANEW')
        self.assertEqual('s/+=', open(path).read())
        self.assertEqual(0o600, stat.S_IMODE(os.stat(path).st_mode))
        for key in ('', '.', '..', '../sftp/203.0.113.9', '/tmp/x', 'a/b', 'a b', None, 7, ['AKIA'], {'a': 1}):
            answer = self.call('add_destination', type='AWS', AWS_ACCESS_KEY_ID=key, AWS_SECRET_ACCESS_KEY='s')
            self.assertEqual(0, answer['status'], repr(key))
        for secret in (None, 7, ['s'], {'a': 1}):
            answer = self.call('add_destination', type='AWS', AWS_ACCESS_KEY_ID='AKIAOTHER',
                               AWS_SECRET_ACCESS_KEY=secret)
            self.assertEqual(0, answer['status'], repr(secret))
        self.assertEqual(['AKIAEXAMPLE', 'AKIANEW'], self.stored('AWS'))
        self.assertEqual(['203.0.113.9'], self.stored('SFTP'))
        self.assertEqual('', open(os.path.join(self.paths.SFTP.value, '203.0.113.9')).read())

    def test_without_the_permission_nothing_is_stored(self):
        self.acl.currentContextPermission.return_value = 0
        answer = self.call('add_destination', type='AWS', AWS_ACCESS_KEY_ID='AKIANEW', AWS_SECRET_ACCESS_KEY='s')
        self.assertEqual(1, answer['denied'])
        self.assertEqual(['AKIAEXAMPLE'], self.stored('AWS'))


class CommandWordTests(unittest.TestCase):
    """What IncJobs writes into a command line from a request or from a stored destination."""

    def setUp(self):
        self.root = mock.Mock()
        self.root.outputExecutioner.return_value = 'restoring <Snapshot 1a2b3c4d>'
        self.root.debugPath = '/nonexistent/debug'
        self.status = mock.Mock()
        self.namespace = dict(shlex=shlex, os=os, ProcessUtilities=self.root,
                              logging=SimpleNamespace(statusWriter=self.status, writeToFile=mock.Mock()))

    def method(self, name, **extra):
        return load_method(CONTROL, 'IncJobs', name, dict(self.namespace, **extra))

    def job(self, **attributes):
        values = dict(website='a.example', externalApp='auser', statusPath='/dev/null', restoreTarget='/',
                      reconstruct='remote', backupDestinations='s3:s3.amazonaws.com/AKIAEXAMPLE',
                      passwordFile='typed', getAWSData=lambda: ('AKIAEXAMPLE', 'secret'))
        values.update(attributes)
        return SimpleNamespace(**values)

    def words(self):
        command, user = self.root.outputExecutioner.call_args[0]
        self.assertEqual('auser', user)
        return shlex.split(command)

    def test_stored_key_and_secret_are_one_word_each(self):
        for key, secret in (('AKIAEXAMPLE', 'abc/+=XYZ'), ('AKIAEXAMPLE', 'two words'), ('odd name', 'a;id'),
                            ('AKIA', "x' id '"), ('AKIA', 'line\nid'), ('AKIA', 'a $(id) `id`')):
            read = self.method('getAWSData', open=lambda path, mode, secret=secret: io.StringIO(secret))
            job = self.job(backupDestinations='s3:s3.amazonaws.com/%s' % key)
            quoted_key, quoted_secret = read(job)
            self.assertEqual(['K=%s' % key, 'S=%s' % secret, 'restic'],
                             shlex.split('K=%s S=%s restic' % (quoted_key, quoted_secret)))
        # An ordinary key and secret are written as they are.
        read = self.method('getAWSData', open=lambda path, mode: io.StringIO('abc/+=XYZ'))
        self.assertEqual(('AKIAEXAMPLE', 'abc/+=XYZ'), read(self.job()))

    def test_remote_restore_keeps_the_typed_password_and_snapshot_as_single_words(self):
        restore = self.method('awsFunction')
        for word in HOSTILE:
            self.root.reset_mock()
            self.assertEqual(1, restore(self.job(passwordFile=word), 'restore', '', word))
            self.assertEqual(['export', 'RESTIC_PASSWORD=%s' % (word,), 'AWS_ACCESS_KEY_ID=AKIAEXAMPLE',
                              'AWS_SECRET_ACCESS_KEY=secret', '&&', 'restic', '-r', 's3:s3.amazonaws.com/a.example',
                              'restore', str(word), '--target', '/'], self.words(), repr(word))

    def test_ordinary_remote_restore_command_is_unchanged(self):
        self.method('awsFunction')(self.job(), 'restore', '', '1a2b3c4d')
        self.assertEqual('export RESTIC_PASSWORD=typed AWS_ACCESS_KEY_ID=AKIAEXAMPLE AWS_SECRET_ACCESS_KEY=secret  '
                         '&& restic -r s3:s3.amazonaws.com/a.example restore 1a2b3c4d --target /',
                         self.root.outputExecutioner.call_args[0][0])

    def test_remote_listing_keeps_password_and_destination_as_single_words(self):
        listing = self.method('getRemoteBackups')
        for word in HOSTILE:
            self.root.reset_mock()
            listing(self.job(passwordFile=word))
            self.assertEqual(['export', 'RESTIC_PASSWORD=%s' % (word,), 'AWS_ACCESS_KEY_ID=AKIAEXAMPLE',
                              'AWS_SECRET_ACCESS_KEY=secret', '&&', 'restic', '-r', 's3:s3.amazonaws.com/a.example',
                              'snapshots'], self.words(), repr(word))
            if isinstance(word, str):
                self.root.reset_mock()
                listing(self.job(passwordFile=word, backupDestinations='sftp:' + word))
                self.assertEqual(['export', 'RESTIC_PASSWORD=' + word, 'PATH=${PATH}:/usr/bin', '&&', 'restic', '-r',
                                  'sftp:%s:/home/backup/a.example' % word, 'snapshots'], self.words(), repr(word))

    def test_new_sftp_repository_is_one_word(self):
        initiate = self.method('initiateRepo')
        site = SimpleNamespace(domain='a.example')
        for name in ('203.0.113.9', 'backup.example.net') + tuple(word for word in HOSTILE if isinstance(word, str)):
            self.root.reset_mock()
            self.assertEqual(1, initiate(self.job(website=site, backupDestinations='sftp:' + name,
                                                  passwordFile='/home/a.example/a.example')))
            self.assertEqual(['export', 'PATH=${PATH}:/usr/bin', '&&', 'restic', 'init', '--repo',
                              'sftp:%s:/home/backup/a.example' % name, '--password-file',
                              '/home/a.example/a.example'], self.words(), repr(name))
        initiate(self.job(website=site, backupDestinations='sftp:203.0.113.9',
                          passwordFile='/home/a.example/a.example'))
        self.assertEqual('export PATH=${PATH}:/usr/bin && restic init --repo sftp:203.0.113.9:/home/backup/a.example '
                         '--password-file /home/a.example/a.example', self.root.outputExecutioner.call_args[0][0])

    def backup(self, destination, offered):
        create = self.method('createBackup', is_offered=mock.Mock(return_value=offered), Websites=mock.Mock())
        job = SimpleNamespace(extraArgs=dict(tempPath='/home/cyberpanel/4321', website='a.example',
                                             backupDestinations=destination, websiteData=True, websiteEmails=False,
                                             websiteDatabases=True))
        return create(job), self.namespace

    def test_backup_runs_nothing_for_a_destination_that_is_not_offered(self):
        # As a schedule stored before this check could hold it.
        for destination in ('sftp:203.0.113.9||id\n', 'sftp:gone.example.net', 's3:s3.amazonaws.com/DELETED', '', None):
            self.root.reset_mock()
            self.status.reset_mock()
            result, _ = self.backup(destination, offered=False)
            self.assertEqual(0, result)
            self.assertEqual([], self.root.method_calls, repr(destination))
            path, message, append = self.status.call_args[0]
            self.assertEqual('/home/cyberpanel/4321', path)
            # The scheduler waits for this mark: without it, it would wait for ever.
            self.assertEqual(FAILED, job_end(message))

    def test_backup_goes_on_for_an_offered_destination(self):
        self.root.outputExecutioner.return_value = 'restic: command not found'
        self.backup('local', offered=True)
        self.assertEqual('restic', self.root.outputExecutioner.call_args_list[0][0][0])


if __name__ == '__main__':
    unittest.main()
