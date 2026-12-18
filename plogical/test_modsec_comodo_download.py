import os
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


class ComodoDownloadTest(unittest.TestCase):
    def test_failed_download_keeps_the_rules_already_installed(self):
        source = open(os.path.join(os.path.dirname(os.path.abspath(__file__)), 'modSec.py')).read()
        start = source.index('    def setupComodoRules():')
        body = source[start:source.index('    @staticmethod', start)]
        download = body.index('subprocess.call')
        removal = body.index('shutil.rmtree(pathTOOWASPFolder)')
        self.assertLess(download, removal)
        self.assertIn("result != 0", body[download:removal])
        self.assertIn("tarfile.is_tarfile('comodo.tar.gz')", body[download:removal])


if __name__ == '__main__':
    unittest.main()
