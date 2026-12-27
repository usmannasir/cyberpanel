"""A panel sign-in ends when its account gets a new password, is suspended or is deleted."""
import importlib.util
import os
from pathlib import Path
import subprocess
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]


@unittest.skipUnless(all(importlib.util.find_spec(name) for name in ('django', 'bcrypt', 'tldextract')),
                     'needs the packages of the panel')
class AccountSessionTests(unittest.TestCase):
    def test_account_session_cases(self):
        env = dict(os.environ, PYTHONDONTWRITEBYTECODE='1',
                   PYTHONPATH=os.pathsep.join([str(ROOT), os.environ.get('PYTHONPATH', '')]))
        result = subprocess.run([sys.executable, '-W', 'ignore', '-m', 'unittest', 'CyberCP.account_session_cases'],
                                cwd=str(ROOT), env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                universal_newlines=True, timeout=300)
        self.assertEqual(0, result.returncode, result.stdout)
        self.assertRegex(result.stdout, r'Ran [1-9][0-9]* tests')


if __name__ == '__main__':
    unittest.main()
