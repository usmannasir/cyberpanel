"""Mailbox names on creation, and the saved sending limits by address."""
import importlib.util
import json
import os
import shlex
import tempfile
from types import SimpleNamespace
import unittest
from unittest import mock

from mailServer import mailboxName

PANEL = all(importlib.util.find_spec(name) for name in ('django', 'bcrypt', 'MySQLdb'))

NAMES = ('info', 'john.doe', 'first_last', 'user+shop', 'a', '1234', '_dmarc', 'a-b', 'x=y', 'x' * 64,
         'Info', 'j\u00f6rg', 'tilde~x')
OTHERS = ('', ' ', 'two words', 'a b', "o'neil", 'a"b', 'a/b', '.hidden', '-n', '+x', 'a\nb', 'a\n', 'a:b',
          'a@b', 'a,b', 'a#b', 'a*b', 'x' * 65, None, 7, True, ['info'], {'name': 'info'}, b'info')


class NameTests(unittest.TestCase):
    def test_ordinary_names_are_accepted(self):
        for name in NAMES:
            self.assertIsNone(mailboxName.mailbox_name_problem(name), repr(name))

    def test_anything_else_is_refused_with_a_reason(self):
        for name in OTHERS:
            self.assertIn('mailbox name', mailboxName.mailbox_name_problem(name), repr(name))


    def test_a_new_mailbox_gets_a_name_the_mail_server_can_use(self):
        for name in NAMES:
            problem = mailboxName.new_mailbox_name_problem(name)
            if set(name) & set('+=~'):
                self.assertIn('mailbox name', problem, repr(name))
            else:
                self.assertIsNone(problem, repr(name))
        for name in OTHERS:
            self.assertIn('mailbox name', mailboxName.new_mailbox_name_problem(name), repr(name))


class LimitTests(unittest.TestCase):
    def test_numbers_and_periods(self):
        self.assertEqual([0, 50, 50], [mailboxName.limit_count(value) for value in (0, 50, '50')])
        self.assertEqual(['5m', '24h', '30d', '10s'],
                         [mailboxName.limit_duration(value) for value in ('5m', '24h', '30d', '10s')])
        for value in (None, -1, 1.5, True, '', '5 ', '5\n', 'five', [5], {}, 10 ** 9):
            self.assertRaises(ValueError, mailboxName.limit_count, value)
        for value in (None, 5, '', '5', 'm', '5m\n', '5 m', '1h30m', ['5m'], {}):
            self.assertRaises(ValueError, mailboxName.limit_duration, value)

    def test_the_map_is_read_by_whole_address(self):
        text = ('info@example.com 10/5m\nsales.info@example.com 20/1h\n@example.com 7/30d\n'
                '# comment\nbroken\ninfo@example.com 99/1d\n')
        self.assertEqual({'info@example.com': (10, '5m'), 'sales.info@example.com': (20, '1h'),
                          '@example.com': (7, '30d')}, mailboxName.saved_limits(text))

    def test_only_the_line_of_the_address_is_replaced(self):
        lines = ['info@example.com 10/5m\n', 'sales.info@example.com 20/1h\n', '@example.com 7/30d']
        self.assertEqual(['info@example.com 1/1h\n', 'sales.info@example.com 20/1h\n', '@example.com 7/30d\n'],
                         mailboxName.with_limit(lines, 'info@example.com 1/1h\n'))
        self.assertEqual(['info@example.com 10/5m\n', 'sales.info@example.com 20/1h\n', '@example.com 2/30d\n'],
                         mailboxName.with_limit(lines, '@example.com 2/30d\n'))
        self.assertEqual(['new@example.com 1/1h\n'], mailboxName.with_limit([], 'new@example.com 1/1h\n'))


@unittest.skipUnless(PANEL, 'needs the packages of the panel')
class CreationTests(unittest.TestCase):
    """The function every way of creating a mailbox goes through."""

    def create(self, name):
        from plogical import mailUtilities as module
        users = mock.Mock()
        users.objects.filter.return_value.exists.return_value = False
        website = SimpleNamespace(package=SimpleNamespace(emailAccounts=0))
        with mock.patch.multiple(module, create=True, EUsers=users, Websites=mock.Mock(), ChildDomains=mock.Mock(),
                                 Domains=mock.Mock(), DomainLimits=mock.Mock(), EmailLimits=mock.Mock(),
                                 mailboxPassword=mock.Mock(), logging=mock.Mock()), \
                mock.patch.object(module.ProcessUtilities, 'executioner') as executioner, \
                mock.patch('plogical.storageQuota.ensure_mail_domain'), mock.patch('builtins.print'):
            module.Websites.objects.get.return_value = website
            result = module.mailUtilities.createEmailAccount('example.com', name, 'unit-test-only')
        return result, users, executioner

    def test_an_ordinary_mailbox_is_created_in_its_own_folder(self):
        for name in ('info', 'john.doe', 'user+shop'):
            result, users, executioner = self.create(name)
            self.assertEqual((1, 'None'), result)
            self.assertEqual('%s@example.com' % name, users.call_args[1]['email'])
            commands = [shlex.split(call[0][0]) for call in executioner.call_args_list]
            home = '/home/vmail/example.com/' + name
            self.assertIn(['mkdir', '-p'] + [home + '/Maildir/' + part for part in ('cur', 'new', 'tmp')], commands)
            self.assertIn(['mkdir', '-p'] + [home + '/Maildir/.Deleted Items/' + part
                                             for part in ('cur', 'new', 'tmp')], commands)
            self.assertEqual(['chown', '-R', 'vmail:vmail', home], commands[-1])

    def test_other_names_create_nothing(self):
        for name in OTHERS:
            result, users, executioner = self.create(name)
            self.assertEqual(0, result[0], repr(name))
            self.assertIn('mailbox name', result[1])
            users.assert_not_called()
            executioner.assert_not_called()


@unittest.skipUnless(PANEL, 'needs the packages of the panel')
class SavingTests(unittest.TestCase):
    def test_the_worker_changes_the_line_of_the_address_only(self):
        from plogical import mailUtilities as module
        with tempfile.TemporaryDirectory() as folder:
            target, entry = os.path.join(folder, 'badusers.map'), os.path.join(folder, 'entry')
            with open(target, 'w') as handle:
                handle.write('info@example.com 10/5m\nsales.info@example.com 20/1h\n')
            with open(entry, 'w') as handle:
                handle.write('info@example.com 3/1d\n')
            with mock.patch.object(mailboxName, 'LIMITS_MAP', target), mock.patch('builtins.print') as printed, \
                    mock.patch.object(module.ProcessUtilities, 'executioner') as executioner:
                module.mailUtilities.SaveEmailLimitsNew(entry)
            printed.assert_called_once_with('1,None')
            executioner.assert_called_once_with('systemctl restart rspamd')
            with open(target) as handle:
                self.assertEqual('info@example.com 3/1d\nsales.info@example.com 20/1h\n', handle.read())

    def form(self, method, data):
        from mailServer import mailserverManager as manager
        opened = mock.mock_open()
        request = SimpleNamespace(session={'userID': 7}, body=json.dumps(data).encode())
        with mock.patch.multiple(manager, create=True, ACLManager=mock.Mock(), Administrator=mock.Mock(),
                                 EUsers=mock.Mock(), mailUtilities=mock.Mock()), \
                mock.patch.object(manager.ProcessUtilities, 'outputExecutioner', return_value='1,None'), \
                mock.patch.object(manager.ProcessUtilities, 'executioner'), \
                mock.patch.object(manager, 'open', opened, create=True):
            manager.ACLManager.checkOwnership.return_value = 1
            manager.mailUtilities.createEmailAccount.return_value = (1, 'None')
            call = getattr(manager.MailServerManager, method)
            answer = json.loads(getattr(call, '__wrapped__', call)(manager.MailServerManager(request)).content)
            return answer, opened().write, manager.mailUtilities.createEmailAccount

    def test_the_limits_page_saves_one_line(self):
        data = {'source': 'info@example.com', 'numberofEmails': 50, 'duration': '1h'}
        answer, write, unused = self.form('SaveEmailLimitsNew', data)
        self.assertEqual(1, answer['status'])
        write.assert_called_once_with('info@example.com 50/1h\n')
        for change in ({'numberofEmails': 'many'}, {'numberofEmails': None}, {'duration': '1h\nx'}, {'duration': None},
                       {'source': 'two words@example.com'}, {'source': 'info@example.com\n'}):
            answer, write, unused = self.form('SaveEmailLimitsNew', dict(data, **change))
            self.assertEqual(0, answer['status'], change)
            write.assert_not_called()

    def test_the_creation_page_refuses_a_name_the_mail_server_can_not_use(self):
        for name in ('user+shop', 'x=y', 'tilde~x', 'two words'):
            answer, write, create = self.form('submitEmailCreation', {
                'domain': 'example.com', 'username': name, 'passwordByPass': 'unit-test-only'})
            self.assertEqual(0, answer['createEmailStatus'], name)
            self.assertIn('mailbox name', answer['error_message'])
            create.assert_not_called()

    def test_creation_with_and_without_a_limit(self):
        data = {'domain': 'example.com', 'username': 'Info', 'passwordByPass': 'unit-test-only'}
        for extra, written in (({}, None), ({'EmailLimits': -1}, None), ({'EmailLimits': None}, None),
                               ({'EmailLimits': 25}, '@example.com 25/30d\n'),
                               ({'EmailLimits': '25'}, '@example.com 25/30d\n')):
            answer, write, create = self.form('submitEmailCreation', dict(data, **extra))
            self.assertEqual(1, answer['createEmailStatus'], extra)
            create.assert_called_once_with('example.com', 'info', 'unit-test-only')
            if written:
                write.assert_called_once_with(written)
            else:
                write.assert_not_called()
        for value in ('many', 1.5, '5\n', [5], {}, True, -2):
            answer, write, create = self.form('submitEmailCreation', dict(data, EmailLimits=value))
            self.assertEqual(0, answer['createEmailStatus'], repr(value))
            create.assert_not_called()


if __name__ == '__main__':
    unittest.main()
