"""Forwarding of a mailbox to a program: what is accepted, and what becomes of Postfix's files."""
import importlib.util
import json
import os
import shlex
import stat
import tempfile
from types import SimpleNamespace
import unittest
from unittest import mock

from plogical import pipeForwarding as pipes

PANEL = all(importlib.util.find_spec(name) for name in ('django', 'bcrypt', 'MySQLdb'))

PROGRAM = '/usr/bin/php -q /home/example.com/public_html/ticket/api/pipe.php'
MASTER = (
    '# Postfix master process configuration file.\n'
    'smtp      inet  n       -       n       -       -       smtpd\n'
    'submission inet n       -       n       -       -       smtpd\n'
    '  -o syslog_name=postfix/submission\n'
    '\n'
    '#  -o smtpd_tls_security_level=encrypt\n'
    '  -o smtpd_sasl_auth_enable=yes\n'
    'pickup    unix  n       -       n       60      1       pickup\n'
    'dovecot   unix  -       n       n       -       -       pipe\n'
    '    flags=DRhu user=vmail:vmail argv=/usr/lib/dovecot/deliver -f ${sender} -d ${recipient}\n')


def old_filter(address):
    return '%s FILTER %spipe:dummy\n' % (address, address.split('@')[0])


def old_master(address, user, program=PROGRAM):
    return '%spipe unix - n n - - pipe flags=Rq user=%s  argv=%s -f  $(sender) -- $(recipient)\n' % (
        address.split('@')[0], user, program)


class ValueTests(unittest.TestCase):
    def test_ordinary_programs_are_accepted(self):
        for program in (PROGRAM, '/home/example.com/public_html/pipe.php', '/usr/bin/php  -q  /home/x/pipe.php',
                        '/usr/local/lsws/lsphp83/bin/php -d memory_limit=256M /home/example.com/bin/mail_in.php',
                        '/home/example.com/venv-3.11/bin/python3 /home/example.com/in.py --box=info@example.com',
                        '/' + 'a' * 499):
            self.assertIsNone(pipes.program_problem(program), program)

    def test_anything_else_is_refused_with_a_reason(self):
        for program in (None, 5, [], {}, '', ' ', 'php pipe.php', 'pipe.php', ' /usr/bin/php', '/usr/bin/php ',
                        '/usr/bin/php\n', '/usr/bin/php\n/x', '/usr/bin/php\r', '/usr/bin/php\t-q', '/a "b c"', "/a 'b'",
                        '/a $b', '/a {b}', '/a (b)', '/a;b', '/a&b', '/a<b', '/a#b', '/a\\b', '/a*', '/caf\u00e9',
                        '/' + 'a' * 500, '/'):
            self.assertIn('full path', pipes.program_problem(program), repr(program))

    def test_mailboxes_and_users(self):
        for address in ('info@example.com', 'first.last+x@mail.example.co.uk'):
            self.assertIsNone(pipes.address_problem(address))
        for address in (None, '', 'info', 'two words@example.com', 'info@example.com\n', "o'neil@example.com",
                        '#x@example.com', ' info@example.com', 'info@localhost'):
            self.assertTrue(pipes.address_problem(address), repr(address))
        self.assertIsNone(pipes.user_problem('examp1234'))
        for user in (None, '', 'root', 'postfix', 'a b', 'a\n', '-x'):
            self.assertTrue(pipes.user_problem(user), repr(user))

    def test_every_mailbox_has_a_service_of_its_own(self):
        names = {pipes.service_name(address) for address in ('info@example.com', 'info@example.net', 'sales@example.com')}
        self.assertEqual(3, len(names))
        self.assertEqual(pipes.service_name('info@example.com'), pipes.service_name('Info@Example.com'))
        for name in names:
            self.assertRegex(name, r'\Acyberpanel-pipe-[0-9a-f]{20}\Z')


class FileTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.filter = os.path.join(self.temporary.name, 'script_filter')
        self.master = os.path.join(self.temporary.name, 'master.cf')
        self.put(self.master, MASTER)
        os.chmod(self.master, 0o640)
        self.answer, self.commands = ('', 0), []

    def put(self, path, text):
        with open(path, 'w') as handle:
            handle.write(text)

    def get(self, path):
        with open(path) as handle:
            return handle.read()

    def apply(self, address, program, user='examp1234'):
        def run(command):
            self.commands.append(command)
            return self.answer
        return pipes.apply(address, program, user, run, self.filter, self.master)

    def test_a_forwarding_is_added_and_removed_again(self):
        self.assertTrue(self.apply('info@example.com', PROGRAM))
        service = pipes.service_name('info@example.com')
        self.assertEqual('info@example.com FILTER %s:dummy\n' % service, self.get(self.filter))
        added = self.get(self.master)
        self.assertTrue(added.startswith(MASTER))
        self.assertEqual([service, 'unix', '-', 'n', 'n', '-', '-', 'pipe', 'flags=Rq', 'user=examp1234',
                          'argv=/usr/bin/php', '-q', '/home/example.com/public_html/ticket/api/pipe.php',
                          '-f', '$(sender)', '--', '$(recipient)'], added[len(MASTER):].split())
        self.assertEqual(1, added[len(MASTER):].count('\n'))
        self.assertEqual([['postmap', self.filter]], self.commands)
        self.assertEqual(0o640, stat.S_IMODE(os.stat(self.master).st_mode))
        self.assertEqual(0o644, stat.S_IMODE(os.stat(self.filter).st_mode))

        self.assertFalse(self.apply('info@example.com', PROGRAM))
        self.assertTrue(self.apply('info@example.com', None))
        self.assertEqual((MASTER, ''), (self.get(self.master), self.get(self.filter)))
        self.assertEqual(['master.cf', 'script_filter'], sorted(os.listdir(self.temporary.name)))

    def test_a_last_line_without_an_end_is_completed_first(self):
        self.put(self.master, MASTER.rstrip('\n'))
        self.put(self.filter, 'other@example.net FILTER something:dummy')
        self.apply('info@example.com', PROGRAM)
        self.assertTrue(self.get(self.master).startswith(MASTER))
        self.assertTrue(self.get(self.filter).startswith('other@example.net FILTER something:dummy\ninfo@example.com '))

    def test_entries_of_earlier_releases_are_removed_whole(self):
        self.put(self.filter, old_filter('info@example.com') + old_filter('info.desk@example.com'))
        self.put(self.master, MASTER + old_master('info@example.com', 'examp1234') + '    -extra word\n'
                 + old_master('info.desk@example.com', 'examp1234') + 'after unix - - n - - local\n')
        self.assertTrue(self.apply('info@example.com', None))
        self.assertEqual(old_filter('info.desk@example.com'), self.get(self.filter))
        self.assertEqual(MASTER + old_master('info.desk@example.com', 'examp1234') + 'after unix - - n - - local\n',
                         self.get(self.master))

    def test_a_service_two_websites_shared_goes_only_for_the_website_that_deletes(self):
        for filter_map in (old_filter('info@example.com') + old_filter('info@example.net'),
                           old_filter('info@example.net') + old_filter('info@example.com')):
            self.put(self.filter, filter_map)
            self.put(self.master, MASTER + old_master('info@example.com', 'examp1234')
                     + old_master('info@example.net', 'other5678', '/home/example.net/in.php'))
            self.apply('info@example.com', None)
            self.assertEqual(old_filter('info@example.net'), self.get(self.filter))
            self.assertEqual(MASTER + old_master('info@example.net', 'other5678', '/home/example.net/in.php'),
                             self.get(self.master))

    def test_a_shared_service_with_one_entry_stays_for_the_other_website(self):
        self.put(self.filter, old_filter('info@example.com') + old_filter('info@example.net'))
        self.put(self.master, MASTER + old_master('info@example.com', 'examp1234'))
        self.apply('info@example.com', None)
        self.assertEqual(old_filter('info@example.net'), self.get(self.filter))
        self.assertEqual(MASTER + old_master('info@example.com', 'examp1234'), self.get(self.master))

    def test_values_saved_by_earlier_releases_only_remove_their_own_lines(self):
        for address in ('.*@example.com', 'a/b@example.com', "o'neil@example.com", '^#@example.com', 'sm@example.com'):
            others = old_filter('info@example.com') + '# a comment FILTER x:dummy\n'
            self.put(self.filter, others + old_filter(address))
            self.put(self.master, MASTER + old_master('info@example.com', 'other5678'))
            self.apply(address, None)
            self.assertEqual(others, self.get(self.filter), address)
            self.assertEqual(MASTER + old_master('info@example.com', 'other5678'), self.get(self.master), address)

    def test_services_of_the_mail_server_are_never_removed(self):
        self.put(self.filter, 'info@example.com FILTER smtp:dummy\ninfo@example.com FILTER dovecot:dummy\n')
        self.apply('info@example.com', None)
        self.assertEqual('', self.get(self.filter))
        self.assertEqual(MASTER, self.get(self.master))

    def test_other_values_leave_the_files_alone(self):
        for address, program, user in (('info@example.com', 'two\nlines', 'examp1234'),
                                       ('info@example.com', PROGRAM, 'root'), ('two words@example.com', PROGRAM, 'x1')):
            self.assertRaises(pipes.PipeError, self.apply, address, program, user)
        self.assertEqual(MASTER, self.get(self.master))
        self.assertFalse(os.path.exists(self.filter))
        self.assertEqual([], self.commands)

    def test_the_files_are_put_back_when_postfix_refuses_the_list(self):
        self.answer = ('fatal: open database', 1)
        self.assertRaisesRegex(pipes.PipeError, 'open database', self.apply, 'info@example.com', PROGRAM)
        self.assertEqual(MASTER, self.get(self.master))
        self.assertFalse(os.path.exists(self.filter))
        self.put(self.filter, old_filter('sales@example.com'))
        self.assertRaises(pipes.PipeError, self.apply, 'info@example.com', PROGRAM)
        self.assertEqual((MASTER, old_filter('sales@example.com')), (self.get(self.master), self.get(self.filter)))

    def test_a_server_without_mail_is_left_alone(self):
        os.remove(self.master)
        self.assertRaises(pipes.PipeError, self.apply, 'info@example.com', PROGRAM)
        self.assertEqual([], os.listdir(self.temporary.name))


class Rows(list):
    """The saved forwardings, as far as the code asks for them."""
    def filter(self, **wanted):
        return Rows(row for row in self if all(getattr(row, name) == value for name, value in wanted.items()))

    def order_by(self, name):
        return self

    def first(self):
        return self[0] if self else None

    def count(self):
        return len(self)


class SavedTests(unittest.TestCase):
    def apply_saved(self, rows, address='info@example.com'):
        site = SimpleNamespace(domain='example.com', externalApp='examp1234')
        modules = {'mailServer.models': SimpleNamespace(Pipeprograms=SimpleNamespace(objects=rows)),
                   'websiteFunctions.models': SimpleNamespace(Websites=SimpleNamespace(objects=Rows([site])))}
        with mock.patch.dict('sys.modules', modules), mock.patch.object(pipes, 'apply', return_value=True) as apply:
            return pipes.apply_saved(address), apply

    def test_the_first_usable_program_is_written_and_none_removes(self):
        row = lambda program, source='info@example.com': SimpleNamespace(source=source, destination=program)
        result, apply = self.apply_saved(Rows([row('/x', 'sales@example.com'), row('no path'), row(PROGRAM), row('/b')]))
        apply.assert_called_once_with('info@example.com', PROGRAM, 'examp1234')
        self.assertEqual(PROGRAM, result['program'])
        for rows in ([], [row('no path')]):
            result, apply = self.apply_saved(Rows(rows))
            apply.assert_called_once_with('info@example.com', None, 'examp1234')
            self.assertIsNone(result['program'])
        self.assertIn('full path', result['left_out'])

    def test_the_result_line_is_found_in_the_output(self):
        line = pipes.RESULT_MARK + json.dumps({'status': 1, 'program': None})
        self.assertEqual(1, pipes.parse_result('warning: x\n' + line + '\x00')['status'])
        for output in (None, '', 'Traceback', pipes.RESULT_MARK + 'x'):
            self.assertEqual(0, pipes.parse_result(output)['status'])


@unittest.skipUnless(PANEL, 'needs the packages of the panel')
class PageTests(unittest.TestCase):
    """The three requests of the Email Forwarding page."""

    def setUp(self):
        from mailServer import mailserverManager as manager
        self.manager = manager
        self.rows, self.commands, self.owned = Rows(), [], 1
        self.helper = None

        class Pipeprograms(SimpleNamespace):
            objects = self.rows
            save = lambda row: self.rows.append(row)
            delete = lambda row: self.rows.remove(row)
        self.model = Pipeprograms
        owner = SimpleNamespace(domainOwner=SimpleNamespace(domain='example.com'))
        users = SimpleNamespace(objects=SimpleNamespace(
            get=lambda email: SimpleNamespace(email=email.lower(), emailOwner=owner)))
        site = SimpleNamespace(domain='example.com', externalApp='examp1234')
        acl = mock.Mock()
        acl.checkOwnership.side_effect = lambda *unused: self.owned
        acl.loadErrorJson.side_effect = lambda *unused: SimpleNamespace(content='{"status": 0, "error_message": "denied"}')
        patches = mock.patch.multiple(manager, ACLManager=acl, Administrator=mock.Mock(), EUsers=users,
                                      Pipeprograms=Pipeprograms, Forwardings=mock.Mock(),
                                      Websites=SimpleNamespace(objects=SimpleNamespace(get=lambda domain: site)))
        patches.start()
        self.addCleanup(patches.stop)
        manager.Forwardings.objects.filter.return_value.count.return_value = 0
        for name in ('executioner', 'outputExecutioner'):
            patch = mock.patch.object(manager.ProcessUtilities, name, side_effect=self.command)
            patch.start()
            self.addCleanup(patch.stop)

    def command(self, command, *unused):
        self.commands.append(command)
        if 'pipeForwarding' in command:
            first = self.rows.first()
            return pipes.RESULT_MARK + json.dumps(self.helper or {
                'status': 1, 'program': first.destination if first else None})
        return 1

    def request(self, method, **data):
        data = dict({'source': 'info@example.com', 'destination': PROGRAM, 'forwardingOption': 'Pipe to program'}, **data)
        request = SimpleNamespace(session={'userID': 7}, body=json.dumps(data).encode())
        return json.loads(getattr(self.manager.MailServerManager(request), method)().content)

    def test_creation_and_deletion_send_only_the_mailbox_to_the_helper(self):
        self.assertEqual(1, self.request('submitEmailForwardingCreation')['createStatus'])
        self.assertEqual([('info@example.com', PROGRAM)], [(row.source, row.destination) for row in self.rows])
        self.assertEqual(pipes.HELPER.split() + ['info@example.com'], shlex.split(self.commands[0]))
        self.assertTrue(self.commands[1].startswith("sed -i 's|^smtpd_recipient_restrictions =.*|"))
        self.assertEqual('postfix reload', self.commands[2])
        self.assertEqual(3, len(self.commands))

        del self.commands[:]
        self.assertEqual(1, self.request('submitForwardDeletion')['deleteForwardingStatus'])
        self.assertEqual([], self.rows)
        self.assertEqual([pipes.HELPER + ' info@example.com', 'postfix reload'], self.commands)

    def test_other_values_are_refused_before_anything_is_saved(self):
        for change in ({'destination': 'pipe.php'}, {'destination': '/usr/bin/php\n/x'}, {'destination': None},
                       {'destination': "/usr/bin/php '/x'"}, {'source': "o'neil@example.com"}):
            answer = self.request('submitEmailForwardingCreation', **change)
            self.assertEqual(0, answer['createStatus'], change)
            self.assertNotIn('Errno', answer['error_message'])
        self.assertEqual(([], []), (self.rows, self.commands))

    def test_a_second_program_for_the_same_mailbox_is_refused(self):
        self.request('submitEmailForwardingCreation')
        answer = self.request('submitEmailForwardingCreation', destination='/usr/bin/other')
        self.assertIn('Delete that forwarding first', answer['error_message'])
        self.assertEqual(1, len(self.rows))

    def test_a_refusal_of_the_mail_server_leaves_nothing_saved(self):
        self.helper = {'status': 0, 'error_message': 'The mail server is not installed.'}
        answer = self.request('submitEmailForwardingCreation')
        self.assertEqual((0, 'The mail server is not installed.'), (answer['createStatus'], answer['error_message']))
        self.assertEqual([], self.rows)
        self.assertNotIn('postfix reload', self.commands)

    def test_a_deletion_the_mail_server_did_not_take_stays_in_the_list(self):
        self.model(source='info@example.com', destination=PROGRAM).save()
        self.helper = {'status': 0, 'error_message': 'No space left on device'}
        answer = self.request('submitForwardDeletion')
        self.assertEqual((0, 'No space left on device'), (answer['deleteForwardingStatus'], answer['error_message']))
        self.assertEqual([PROGRAM], [row.destination for row in self.rows])

    def test_stored_values_never_become_part_of_another_command(self):
        for source, program in (("o'neil@example.com", 'x y'), ('two words@example.com', "it's a value")):
            del self.commands[:]
            self.model(source=source, destination=program).save()
            self.assertEqual(1, self.request('submitForwardDeletion', source=source,
                                             destination=program)['deleteForwardingStatus'])
            self.assertEqual(pipes.HELPER.split() + [source], shlex.split(self.commands[0]))
            self.assertEqual(['postfix reload'], self.commands[1:])

    def test_another_user_sees_and_changes_nothing(self):
        self.model(source='info@example.com', destination=PROGRAM).save()
        self.owned = 0
        for method in ('submitEmailForwardingCreation', 'submitForwardDeletion', 'fetchCurrentForwardings'):
            answer = self.request(method, emailAddress='info@example.com')
            self.assertEqual('denied', answer['error_message'], method)
        self.assertEqual((1, []), (len(self.rows), self.commands))
        self.owned = 1
        answer = self.request('fetchCurrentForwardings', emailAddress='info@example.com')
        self.assertEqual([PROGRAM], [row['destination'] for row in json.loads(answer['data'])])


if __name__ == '__main__':
    unittest.main()
