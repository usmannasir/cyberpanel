"""Backup V2: the settings file of a backup, and what a restore takes from one.

The work folder of a website's backups belongs to the website's account
between backups, and the settings file is stored in the website's own
repository. So the panel writes nothing there with privilege, puts nothing
into the file that an account signs in to the panel with, and a restore takes
from the file only what belongs to the website.
"""
import ast
import json
import os
from pathlib import Path
import shlex
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, patch

from plogical.backupV2Repository import (
    BACKED_UP_OWNER_FIELDS,
    mailbox_name,
    own_dns_name,
    own_mailbox,
    restore_command,
    restore_target,
    snapshot_id,
)

ROOT = Path(__file__).resolve().parents[1]
ENGINE = 'plogical/Backupsv2.py'
DOMAIN = 'example.com'
USER = 'examp1234'
FOLDER = '/home/backup/example.com'
SETTINGS = FOLDER + '/config.json'
SNAPSHOT = 'a3f1c9d2' * 8


def engine_methods():
    tree = ast.parse((ROOT / ENGINE).read_text())
    cls = next(node for node in tree.body if isinstance(node, ast.ClassDef) and node.name == 'CPBackupsV2')
    return {node.name: node for node in cls.body if isinstance(node, ast.FunctionDef)}


def load(names, namespace):
    """Run the named methods of the backup engine as plain functions among stand-ins."""
    methods = engine_methods()
    for name in names:
        method = methods[name]
        method.decorator_list = []
        module = ast.parse('')
        module.body = [method]
        exec(compile(module, ENGINE, 'exec'), namespace)
    return namespace


def method_text(name):
    """The source lines of one method of the backup engine."""
    method = engine_methods()[name]
    last = max(getattr(node, 'lineno', method.lineno) for node in ast.walk(method))
    return '\n'.join((ROOT / ENGINE).read_text().split('\n')[method.lineno - 1:last])


class OwnerRecordTests(unittest.TestCase):
    def test_a_backup_says_who_owns_the_website_and_nothing_they_sign_in_with(self):
        self.assertEqual(('userName', 'firstName', 'lastName', 'email', 'type', 'owner', 'state'),
                         BACKED_UP_OWNER_FIELDS)
        for field in ('password', 'token', 'secretKey', 'api', 'twoFA', 'config', 'securityLevel'):
            self.assertNotIn(field, BACKED_UP_OWNER_FIELDS)

    def test_the_backup_routine_records_exactly_those_fields(self):
        routine = engine_methods()['InitiateBackup']
        calls = [node for node in ast.walk(routine) if isinstance(node, ast.Call)
                 and getattr(node.func, 'id', None) == 'model_to_dict'
                 and isinstance(node.args[0], ast.Attribute) and node.args[0].attr == 'admin']
        self.assertEqual(1, len(calls))
        fields = [keyword.value for keyword in calls[0].keywords if keyword.arg == 'fields']
        self.assertEqual(1, len(fields))
        # fields=list(BACKED_UP_OWNER_FIELDS)
        self.assertIsInstance(fields[0], ast.Call)
        self.assertEqual('list', fields[0].func.id)
        self.assertEqual(['BACKED_UP_OWNER_FIELDS'], [argument.id for argument in fields[0].args])


class SettingsFileTests(unittest.TestCase):
    """The settings file reaches the work folder through the website's own account."""

    def setUp(self):
        holder = tempfile.TemporaryDirectory()
        self.addCleanup(holder.cleanup)
        self.temporary = Path(holder.name)
        shared = patch('plogical.fileSystemSecurity.SHARED_TEMP_DIRECTORY', holder.name)
        shared.start()
        self.addCleanup(shared.stop)
        modules = patch.dict(sys.modules, {'plogical.acl': SimpleNamespace(
            ACLManager=SimpleNamespace(CreateSecureDir=lambda: None))})
        modules.start()
        self.addCleanup(modules.stop)
        self.calls = []
        self.copied = []
        self.fail_copy = False

    def output(self, command, user=None, shell=None, *arguments, **options):
        self.calls.append((command, user, shell))
        words = shlex.split(command.replace(' 2>/dev/null', ''))
        if words[0] == 'install':
            if self.fail_copy:
                raise OSError('the copy could not be made')
            self.copied.append((Path(words[-2]).read_text(), oct(os.stat(words[-2]).st_mode & 0o777)))
        if words[0] == 'rustic' and 'backup' in words:
            return (1, json.dumps({'id': SNAPSHOT, 'summary': {'files_new': 1, 'total_duration': 0.1}}) + '\n')
        return ''

    def execute(self, command, user=None, *arguments, **options):
        self.calls.append((command, user, None))
        words = shlex.split(command)
        if words[0] == 'rm':
            os.remove(words[-1])
        return 1

    def engine(self, names):
        commands = SimpleNamespace(outputExecutioner=self.output, executioner=self.execute,
                                   debugPath='/does-not-exist')
        namespace = load(names, dict(ProcessUtilities=commands, shlex=shlex, json=json, os=os,
                                     logging=MagicMock(), CPBackupsV2=SimpleNamespace(FAILED=3)))
        instance = SimpleNamespace(website=SimpleNamespace(domain=DOMAIN, externalApp=USER),
                                   FinalPathRuctic=FOLDER, repo='/home/example.com/incrementalbackups',
                                   snapshots=[], statuses=[])
        instance.UpdateStatus = lambda message, state: instance.statuses.append((message, state))
        return namespace, instance

    def privileged(self):
        return [command for command, user, shell in self.calls if user is None]

    def test_the_file_is_written_by_the_websites_account_from_a_private_file(self):
        namespace, instance = self.engine(['WriteConfig'])
        namespace['WriteConfig'](instance, '{"MainWebsite": {"domain": "example.com"}}')

        # What reaches the work folder is the content, from a file nobody else could read.
        self.assertEqual([('{"MainWebsite": {"domain": "example.com"}}', '0o600')], self.copied)
        named = [(shlex.split(command), user, shell) for command, user, shell in self.calls if SETTINGS in command]
        self.assertEqual(['rm', 'install'], [words[0] for words, user, shell in named])
        for words, user, shell in named:
            # Given to the website's account in a way that holds from the panel and from the scheduled job.
            self.assertEqual((USER, True), (user, shell), words)
            self.assertEqual(SETTINGS, words[-1])
        self.assertEqual(['install', '-m', '600'], named[1][0][:3])
        self.assertTrue(named[1][0][3].startswith(str(self.temporary)))
        # The private file is gone afterwards.
        self.assertEqual([], list(self.temporary.iterdir()))

    def test_nothing_in_the_work_folder_is_touched_with_privilege(self):
        namespace, instance = self.engine(['WriteConfig'])
        namespace['WriteConfig'](instance, '{}')
        privileged = [shlex.split(command) for command in self.privileged()]
        self.assertEqual(['chown', 'chown', 'rm'], [words[0] for words in privileged])
        # The folder itself goes to the website's account; the other two name the panel's private file.
        self.assertEqual(['chown', '%s:%s' % (USER, USER), FOLDER], privileged[0])
        for words in privileged[1:]:
            self.assertTrue(words[-1].startswith(str(self.temporary)), words)
        for command in self.privileged():
            self.assertNotIn('config.json', command)

    def test_the_private_file_is_removed_when_the_copy_fails(self):
        namespace, instance = self.engine(['WriteConfig'])
        self.fail_copy = True
        with self.assertRaises(OSError):
            namespace['WriteConfig'](instance, '{}')
        self.assertEqual([], list(self.temporary.iterdir()))

    def test_the_file_is_stored_by_the_websites_account_and_never_given_away(self):
        namespace, instance = self.engine(['BackupConfig'])
        self.assertEqual(1, namespace['BackupConfig'](instance))
        self.assertEqual([SNAPSHOT], instance.snapshots)
        stored = [(command, user) for command, user, shell in self.calls if SETTINGS in command]
        self.assertEqual(1, len(stored))
        self.assertEqual(USER, stored[0][1])
        self.assertEqual(['rustic', '-r', '/home/example.com/incrementalbackups', 'backup', SETTINGS,
                          '--json', '--password', ''], shlex.split(stored[0][0].replace(' 2>/dev/null', '')))
        # With privilege only the folder itself is handed over.
        self.assertEqual(['chown %s:%s %s' % (USER, USER, FOLDER)], self.privileged())

    def test_the_backup_routine_writes_the_file_through_that_step_only(self):
        routine = method_text('InitiateBackup')
        self.assertEqual(1, routine.count('self.WriteConfig(json.dumps(Config))'))
        self.assertNotIn("config.json', 'w')", routine)
        for text in (routine, method_text('BackupConfig')):
            for line in text.split('\n'):
                if 'config.json' in line and not line.lstrip().startswith('#'):
                    self.assertNotIn('chown', line)
                    self.assertNotIn('chmod', line)
                    self.assertNotIn('open(', line)

    def test_the_repository_is_created_by_the_websites_account_in_every_run(self):
        namespace, instance = self.engine(['BackupConfig'])
        for repository in ('/home/example.com/incrementalbackups', "'rclone:offsite:example.com'"):
            self.calls = []
            instance.repo = repository
            self.assertEqual(1, namespace['BackupConfig'](instance))
            created = [call for call in self.calls if call[0].startswith('rustic init ')]
            # One command, to the website's account, through the call that switches to that
            # account in the panel and in the scheduled job alike.
            self.assertEqual([('rustic init -r %s --password ""' % repository, USER, True)], created)
        # Every step of a backup creates the repository that way.
        for name in ('BackupConfig', 'BackupDataBasesRustic', 'BackupRustic', 'BackupEmailsRustic'):
            lines = [line.strip() for line in method_text(name).split('\n')]
            at = [number for number, line in enumerate(lines) if 'rustic init' in line and not line.startswith('#')]
            self.assertEqual(1, len(at), name)
            self.assertEqual('command = f\'rustic init -r {self.repo} --password ""\'', lines[at[0]], name)
            self.assertEqual('ProcessUtilities.outputExecutioner(command, self.website.externalApp, True)',
                             lines[at[0] + 1], name)


class RestoredSettingsTests(unittest.TestCase):
    """A restore reads the settings file out of the customer's own backup."""

    def test_a_mailbox_name_is_letters_digits_and_a_few_signs(self):
        for name in ('info', 'first.last', 'sales_team', 'no-reply', 'user+tag', 'a', 'x' * 64, 'Info', 'm\u00fcller',
                     'billing=2026', 'who?', 'a!b#c%d*e^f~g'):
            self.assertTrue(mailbox_name(name), name)
        for name in ('', '.', '..', '.hidden', 'a/b', '../x', 'a\\b', 'in fo', 'a\tb', 'a\nb', "o'brien", 'a"b',
                     'a;b', 'a|b', 'a&b', 'a$b', 'a`b', 'a(b)', 'a<b', 'a>b', 'a{b}', 'a[b]', 'a:b', 'a,b', 'a@b',
                     'x' * 65, None, 7, ['info'], {'a': 1}):
            self.assertFalse(mailbox_name(name), repr(name))

    def test_only_plain_mailboxes_of_the_websites_own_domain_are_restored(self):
        for email in ('info@example.com', 'Info@EXAMPLE.com', 'first.last+tag@example.com'):
            self.assertTrue(own_mailbox(email, DOMAIN), email)
        for email in ('ceo@victim.com', 'info@example.com.evil', 'info@sub.example.com', 'info@', '@example.com',
                      'info', 'a@b@example.com', 'in fo@example.com', '../x@example.com', 'a/b@example.com',
                      '..@example.com', '.x@example.com', "o'brien@example.com", 'a;b@example.com', '', None, 7):
            self.assertFalse(own_mailbox(email, DOMAIN), repr(email))

    def test_a_dns_record_lies_in_the_websites_own_zone(self):
        for name in ('example.com', 'www.example.com', 'EXAMPLE.com', 'mail.Example.COM', 'example.com.',
                     '_dmarc.example.com', '*.example.com', 'a.b.c.example.com'):
            self.assertTrue(own_dns_name(name, DOMAIN), name)
        for name in ('victim.com', 'www.victim.com', 'example.com.evil', 'notexample.com', 'com', '', '.',
                     'example.org', 'sub.example.org', None, 7, ['example.com'], {'name': 'example.com'}):
            self.assertFalse(own_dns_name(name, DOMAIN), repr(name))
        for domain in ('', '.', None, 7):
            self.assertFalse(own_dns_name('example.com', domain), repr(domain))

    def restore(self, config):
        commands = MagicMock()
        commands.debugPath = '/does-not-exist'
        # The backup program restored the settings file; then the file is read.
        commands.outputWithStatus.return_value = (1, 'restored')
        commands.outputExecutioner.side_effect = [json.dumps(config) + '\n']
        self.mail, self.dns, self.zone = MagicMock(), MagicMock(), object()
        self.mail.createEmailAccount.return_value = (1, 'None')
        domains = MagicMock()
        domains.objects.get.return_value = self.zone
        modules = {
            'dns.models': SimpleNamespace(Domains=domains),
            'plogical.dnsUtilities': SimpleNamespace(DNS=self.dns),
            'plogical.mailUtilities': SimpleNamespace(mailUtilities=self.mail),
            'databases.models': SimpleNamespace(Databases=MagicMock(), DatabasesUsers=MagicMock()),
        }
        namespace = load(['RestoreConfig'], dict(
            os=SimpleNamespace(path=SimpleNamespace(exists=lambda path: False)), json=json, logging=MagicMock(),
            ProcessUtilities=commands, snapshot_id=snapshot_id,
            # The website's zone has no SOA record of its own in these tests.
            CPBackupsV2=SimpleNamespace(RUNNING=1, KeepOneSOA=lambda zone: False),
            own_mailbox=own_mailbox, own_dns_name=own_dns_name, mysqlUtilities=MagicMock(),
            databaseAccounts=MagicMock(), restore_target=restore_target, restore_command=restore_command))
        instance = SimpleNamespace(data=dict(snapshotid=SNAPSHOT), repo='/home/example.com/incrementalbackups',
                                   website=SimpleNamespace(domain=DOMAIN, externalApp=USER),
                                   UpdateStatus=lambda message, state: None)
        with patch.dict(sys.modules, modules):
            return namespace['RestoreConfig'](instance)

    def test_restore_takes_only_the_websites_own_records_and_mailboxes_from_the_file(self):
        config = {'databases': [], 'DNSRecords': [
            {'name': 'example.com', 'type': 'A', 'content': '192.0.2.10', 'ttl': 3600},
            {'name': 'www.example.com', 'type': 'CNAME', 'content': 'example.com', 'ttl': 3600},
            {'name': 'victim.com', 'type': 'A', 'content': '192.0.2.66', 'ttl': 60},
            {'name': 'shop.victim.com', 'type': 'TXT', 'content': 'v=spf1 -all', 'ttl': 60},
        ], 'EmailAddresses': [
            {'email': 'info@example.com', 'password': 'hash-1'},
            {'email': 'ceo@victim.com', 'password': 'hash-2'},
            {'email': '../other@example.com', 'password': 'hash-3'},
            {'email': 'two words@example.com', 'password': 'hash-4'},
        ]}
        self.assertEqual((1, None), self.restore(config))
        self.assertEqual([(self.zone, 'example.com', 'A', '192.0.2.10', 0, 3600),
                          (self.zone, 'www.example.com', 'CNAME', 'example.com', 0, 3600)],
                         [call[0] for call in self.dns.createDNSRecord.call_args_list])
        self.mail.createEmailAccount.assert_called_once_with(DOMAIN, 'info', 'hash-1')

    def test_a_settings_file_of_an_earlier_version_restores_as_before(self):
        # Written before this change: it also carries the owner's record, which a restore never reads.
        config = {'MainWebsite': {'domain': DOMAIN}, 'admin': {'userName': 'alice', 'password': 'stored-before'},
                  'acl': {'name': 'user'}, 'databases': [],
                  'DNSRecords': [{'name': 'mail.example.com', 'type': 'A', 'content': '192.0.2.11', 'ttl': 300}],
                  'EmailAddresses': [{'email': 'sales_team@example.com', 'password': 'hash-5'}]}
        self.assertEqual((1, None), self.restore(config))
        self.dns.createDNSRecord.assert_called_once_with(self.zone, 'mail.example.com', 'A', '192.0.2.11', 0, 300)
        self.mail.createEmailAccount.assert_called_once_with(DOMAIN, 'sales_team', 'hash-5')


if __name__ == '__main__':
    unittest.main()
