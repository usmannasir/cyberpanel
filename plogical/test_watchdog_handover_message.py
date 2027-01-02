"""When the upgrade cannot hand over a running watchdog, its message says what to do."""
import ast
from pathlib import Path
import unittest

SOURCE = (Path(__file__).parent / 'olsWatchdog.py').read_text()
SCRIPT = (Path(__file__).resolve().parents[1] / 'CPScripts' / 'watchdog.sh').read_text()


def constant(name):
    tree = ast.parse(SOURCE)
    node = next(n for n in tree.body if isinstance(n, ast.Assign) and n.targets[0].id == name)
    return ast.literal_eval(node.value)


class MessageTests(unittest.TestCase):
    def test_the_message_gives_the_three_steps_in_order(self):
        text = constant('NO_HANDOVER')
        steps = [text.index(word) for word in ('watchdog kill', 'run the upgrade again', 'nohup watchdog lsws > /dev/null 2>&1 &')]
        self.assertEqual(sorted(steps), steps)
        self.assertIn('Nothing was changed', text)
        self.assertNotIn('PID-safe', text)

    def test_the_commands_it_names_are_the_watchdog_script_s_own(self):
        self.assertIn('[[ $1 == "kill" ]]', SCRIPT)
        self.assertIn('"LiteSpeed" "lsws"', SCRIPT)

    def test_the_stop_before_the_hand_over_uses_this_message(self):
        self.assertEqual(1, SOURCE.count('raise RuntimeError(NO_HANDOVER)'))
        self.assertNotIn('lacks PID-safe', SOURCE)


if __name__ == '__main__':
    unittest.main()
