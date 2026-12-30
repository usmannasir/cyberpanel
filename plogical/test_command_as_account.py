"""A command for an account is run by that account as a whole, also when root starts it."""
import getpass
import os
import shutil
import subprocess
import sys
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from plogical import processUtilities  # noqa: E402
from plogical.commandShape import command_as_account, leaves_its_account  # noqa: E402

ProcessUtilities = processUtilities.ProcessUtilities
AS_SITE = ['sudo', '-u', 'examp1234', '--']


class CommandTests(unittest.TestCase):
    def test_the_whole_line_goes_to_the_accounts_own_shell(self):
        for line in ('git -C /home/example.com/public_html add -A', 'php artisan down\nphp artisan up',
                     'cd /home/example.com && npm install; npm run build | tail -1 > build.log',
                     "echo 'export A=1' >> .bashrc"):
            self.assertEqual(AS_SITE + ['sh', '-c', line], command_as_account(line, 'examp1234', True))

    def test_without_a_shell_the_words_stay_words(self):
        self.assertEqual(AS_SITE + ['wp', 'db', 'export', '/home/a b/x.sql', '&&', 'id'],
                         command_as_account("wp db export '/home/a b/x.sql' && id", 'examp1234', False))
        self.assertEqual(AS_SITE + ['touch', '--', 'a b'],
                         command_as_account(['touch', '--', 'a b'], 'examp1234', True))

    def test_a_sudo_in_the_command_does_not_decide_who_runs_it(self):
        for line in ('sudo cat /home/example.com/backup/status', 'sudo -u examp1234 cat /home/example.com/backup/status',
                     ' sudo  cat /home/example.com/backup/status'):
            self.assertEqual(AS_SITE + ['sh', '-c', 'cat /home/example.com/backup/status'],
                             command_as_account(line, 'examp1234', True))
        for line in ('sudo -u root id', 'sudo -n id', 'true; sudo id', 'sudoku'):
            self.assertEqual(AS_SITE + ['sh', '-c', line], command_as_account(line, 'examp1234', True))
        self.assertEqual(['sudo', '-u', 'root', '--', 'sh', '-c', 'sudo -u postgres psql -l'],
                         command_as_account('sudo -u postgres psql -l', 'root', True))

    def test_a_name_that_is_no_account_is_refused(self):
        for account in (None, '', '-u', '#0', 'a\x00b', 0):
            with self.assertRaises(ValueError):
                command_as_account('id', account, True)

    def test_a_line_that_leaves_its_account_is_recognised(self):
        self.assertTrue(leaves_its_account('sudo -u examp1234 wp core version; id'))
        self.assertTrue(leaves_its_account(' sudo -u examp1234 wp core version && id'))
        for line in ('sudo -u examp1234 wp core version 2>/dev/null', "sudo -u examp1234 wp eval 'a; b'", 'id; id', None):
            self.assertFalse(leaves_its_account(line))


class RootTests(unittest.TestCase):
    """What the panel starts when it runs as root (scheduled jobs, backups, installers)."""
    LINE = 'php artisan down; php artisan up'

    def setUp(self):
        for patcher in (mock.patch.object(processUtilities.getpass, 'getuser', return_value='root'),
                        mock.patch.object(processUtilities.logging, 'writeToFile')):
            patcher.start()
            self.addCleanup(patcher.stop)

    def started(self, name, action):
        process = mock.Mock(returncode=0)
        process.communicate.return_value = ('done', None)
        with mock.patch.object(processUtilities.subprocess, name, return_value=process if name == 'Popen' else 0) as start:
            result = action()
        return start, result

    def test_output_is_read_from_a_command_the_account_runs(self):
        start, result = self.started('Popen', lambda: ProcessUtilities.outputExecutioner(self.LINE, 'examp1234'))
        self.assertEqual('done', result)
        self.assertEqual(AS_SITE + ['sh', '-c', self.LINE], start.call_args[0][0])
        self.assertNotIn('shell', start.call_args[1])
        start, result = self.started(
            'Popen', lambda: ProcessUtilities.outputExecutioner(self.LINE, 'examp1234', False, None, True))
        self.assertEqual((1, 'done'), result)
        self.assertEqual(AS_SITE + ['php', 'artisan', 'down;', 'php', 'artisan', 'up'], start.call_args[0][0])

    def test_plain_commands_are_run_by_the_account(self):
        for line in (self.LINE, 'wp db export /home/example.com/export.sql', 'sudo id', 'ls /home/example.com/sudo'):
            for shell in (True, False):
                start, _ = self.started('call', lambda: ProcessUtilities.executioner(line, 'examp1234', shell))
                self.assertEqual(AS_SITE, start.call_args[0][0][:4])
                self.assertNotIn('shell', start.call_args[1])

    def test_background_commands_are_run_by_the_account(self):
        start, _ = self.started(
            'call', lambda: ProcessUtilities('popen', {'command': self.LINE, 'user': 'examp1234'}).customPoen())
        self.assertEqual(AS_SITE + ['sh', '-c', self.LINE], start.call_args[0][0])
        start, _ = self.started('call', lambda: ProcessUtilities('popen', {'command': 'id', 'user': None}).customPoen())
        self.assertEqual(mock.call('id', shell=True), start.call_args)

    def test_a_command_written_for_an_account_stays_one_command(self):
        line = 'sudo -u examp1234 wp core version; id'
        start, result = self.started('Popen', lambda: ProcessUtilities.outputExecutioner(line))
        self.assertFalse(start.called)
        self.assertIn('refused', result)
        start, result = self.started(
            'Popen', lambda: ProcessUtilities.outputExecutioner(line, None, True, None, True))
        self.assertFalse(start.called)
        self.assertEqual(0, result[0])
        start, result = self.started('call', lambda: ProcessUtilities.normalExecutioner(line, True))
        self.assertFalse(start.called)
        self.assertEqual(0, result)

    def test_commands_without_an_account_are_unchanged(self):
        start, _ = self.started('Popen', lambda: ProcessUtilities.outputExecutioner('systemctl status lscpd | tail -1'))
        self.assertEqual('systemctl status lscpd | tail -1', start.call_args[0][0])
        self.assertTrue(start.call_args[1]['shell'])
        start, _ = self.started('call', lambda: ProcessUtilities.executioner("chown -R a:a '/home/a b'"))
        self.assertEqual(['chown', '-R', 'a:a', '/home/a b'], start.call_args[0][0])


@unittest.skipUnless(getpass.getuser() == 'root' and shutil.which('sudo'), 'needs root and sudo')
class RealAccountTests(unittest.TestCase):
    def test_every_part_of_a_line_runs_as_the_account(self):
        environment = dict(os.environ)
        for shell, line, expected in ((True, 'id -un; id -un && id -un | cat', ['nobody'] * 3), (False, 'id -un', ['nobody'])):
            result = subprocess.run(command_as_account(line, 'nobody', shell), stdout=subprocess.PIPE, cwd='/',
                                    env=environment, universal_newlines=True, timeout=30)
            self.assertEqual(expected, result.stdout.split())


if __name__ == '__main__':
    unittest.main()
