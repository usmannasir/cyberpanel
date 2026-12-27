"""outputWithStatus answers with the command's own exit status, as root and through the helper."""
import subprocess
from types import SimpleNamespace
import unittest

from plogical import commandStatus
from plogical.test_child_domain_conversion import load_method

MARKER = 'c' * 32


def run(command, user='examp1234', who='cyberpanel', shell=False, root_answer=(1, 'done\n'), helper_answer=None):
    """Call outputWithStatus among stand-ins; returns what it answered and what it asked for."""
    asked = SimpleNamespace(root=[], helper=[], logged=[])

    def as_root(*arguments):
        asked.root.append(arguments)
        return root_answer

    def through_helper(sent, account, status=False):
        asked.helper.append((sent, account, status))
        if shell:
            # What the real helper does: the request's command line goes to sh, and the
            # reply ends with a byte that says nothing about the exit status.
            line = commandStatus.with_status(sent, MARKER)
            reply = subprocess.run(['sh', '-c', line], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                   stderr=subprocess.STDOUT).stdout + b'\x00'
            found = commandStatus.trailer(MARKER).search(reply)
            return int(found.group(1)), reply[:found.start()].decode()
        return helper_answer

    helper = SimpleNamespace(outputExecutioner=as_root, sendCommand=through_helper)
    function = load_method('plogical/processUtilities.py', 'ProcessUtilities', 'outputWithStatus', dict(
        ProcessUtilities=helper, getpass=SimpleNamespace(getuser=lambda: who), commandStatus=commandStatus,
        logging=SimpleNamespace(writeToFile=asked.logged.append)))
    return function(command, user), asked


class OutputWithStatusTests(unittest.TestCase):
    def test_as_root_the_command_runs_as_the_account_and_its_status_decides(self):
        answer, asked = run('rustic -r x restore y z', who='root', root_answer=(1, 'restored\n'))
        self.assertEqual((1, 'restored\n'), answer)
        self.assertEqual([('rustic -r x restore y z', 'examp1234', True, None, True)], asked.root)
        self.assertEqual([], asked.helper)
        for given, expected in (((0, 'error: x\n'), (0, 'error: x\n')), ((0, None), (0, '')), (None, (0, ''))):
            self.assertEqual(expected, run('x', who='root', root_answer=given)[0])

    def test_through_the_helper_the_exit_status_is_asked_for(self):
        answer, asked = run('rustic -r x restore y z', helper_answer=(0, 'restored\n'))
        self.assertEqual((1, 'restored\n'), answer)
        self.assertEqual([('rustic -r x restore y z', 'examp1234', True)], asked.helper)
        self.assertEqual([], asked.root)

    def test_any_other_status_and_no_status_at_all_are_failures(self):
        for given, expected in (((1, 'error: x\n'), (0, 'error: x\n')), ((127, ''), (0, '')),
                                ((None, '-1Connection failed after 3 attempts: x'),
                                 (0, '-1Connection failed after 3 attempts: x')), ((None, None), (0, ''))):
            self.assertEqual(expected, run('x', helper_answer=given)[0], given)

    def test_the_helper_s_own_last_byte_is_not_what_is_reported(self):
        # The real shell: a command that fails, one that works, and their output with its error output.
        self.assertEqual((0, 'said this\nand that\n'),
                         run('echo said this; echo and that 1>&2; exit 3 2>&1', shell=True)[0])
        self.assertEqual((1, 'fine\n'), run('echo fine', shell=True)[0])
        self.assertEqual((0, ''), run('false', shell=True)[0])
        answer = run('rustic-is-not-installed-here -r x restore y z --password ""  2>&1', shell=True)[0]
        self.assertEqual(0, answer[0])
        self.assertIn('not found', answer[1])

    def test_a_command_too_long_to_report_its_status_is_not_run(self):
        answer, asked = run('rustic -r x restore ' + 'p' * 1000)
        self.assertEqual((0, None), answer)
        self.assertEqual([], asked.helper)
        self.assertEqual([], asked.root)
        self.assertEqual(1, len(asked.logged))
        # As root there is no such limit.
        answer, asked = run('rustic -r x restore ' + 'p' * 1000, who='root')
        self.assertEqual(1, len(asked.root))

    def test_an_error_of_the_helper_is_a_failure_with_its_words(self):
        def broken(*arguments, **options):
            raise OSError('socket closed')

        function = load_method('plogical/processUtilities.py', 'ProcessUtilities', 'outputWithStatus', dict(
            ProcessUtilities=SimpleNamespace(sendCommand=broken), commandStatus=commandStatus,
            getpass=SimpleNamespace(getuser=lambda: 'cyberpanel'), logging=SimpleNamespace(writeToFile=lambda text: None)))
        self.assertEqual((0, 'socket closed'), function('x', 'examp1234'))


if __name__ == '__main__':
    unittest.main()
