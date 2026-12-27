"""A DNS zone belongs to the account stored with it, whatever website has its name."""
import importlib.util
import os
from pathlib import Path
import subprocess
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]


@unittest.skipUnless(all(importlib.util.find_spec(name) for name in ('django', 'CloudFlare', 'tldextract')),
                     'needs the packages of the panel')
class ZoneOwnershipTests(unittest.TestCase):
    def test_zone_ownership_cases(self):
        env = dict(os.environ, PYTHONDONTWRITEBYTECODE='1',
                   PYTHONPATH=os.pathsep.join([str(ROOT), os.environ.get('PYTHONPATH', '')]))
        result = subprocess.run([sys.executable, '-W', 'ignore', '-m', 'unittest', 'dns.zone_ownership_cases'],
                                cwd=str(ROOT), env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                universal_newlines=True, timeout=300)
        self.assertEqual(0, result.returncode, result.stdout)
        self.assertRegex(result.stdout, r'Ran [1-9][0-9]* tests')


if __name__ == '__main__':
    unittest.main()
