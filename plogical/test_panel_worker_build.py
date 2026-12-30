"""An upgrade started from the panel rebuilds the web worker without risking the installed one."""
import hashlib
import io
import os
import stat
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from plogical import panelWorkerBuild  # noqa: E402

# Stands in for install/panel_worker_source.py, which has its own tests.
PREPARE = '''import os, sys
if os.environ.get('FAIL_PREPARE'):
    sys.exit('the worker source archive is not the one this release ships')
source = os.path.join(sys.argv[1], 'wsgi-lsapi-2.1')
os.mkdir(source)
open(os.path.join(source, 'main.c'), 'w').write('prepared source')
open(os.path.join(source, 'configure.py'), 'w').write('print("Done.")')
'''
# Stands in for make: records what it was given and writes the "worker".
MAKE = '''#!/bin/sh
cp main.c "$RECEIPT.main"
env > "$RECEIPT.env"
[ -z "$FAIL_BUILD" ] || { echo 'compiler stopped'; exit 2; }
printf '#!/bin/sh\\necho "%s"\\nexit 1\\n' "${WORKER_SAYS-lswsgi version 2.1.0}" > lswsgi
chmod 755 lswsgi
'''


class RebuildTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        base = Path(self.directory.name)
        self.bin = base / 'bin'
        self.bin.mkdir()
        self.worker = self.bin / 'lswsgi'
        self.worker.write_text('installed worker\n')
        self.worker.chmod(0o755)
        tools = base / 'tools'
        tools.mkdir()
        (tools / 'make').write_text(MAKE)
        (tools / 'make').chmod(0o755)
        self.prepare = tools / 'panel_worker_source.py'
        self.prepare.write_text(PREPARE)
        self.receipt = base / 'receipt'
        environment = {'PATH': '%s:%s' % (tools, os.environ['PATH']), 'RECEIPT': str(self.receipt),
                       'PYTHONHOME': '/usr', 'PYTHONPATH': '/nowhere'}
        patcher = mock.patch.dict(os.environ, environment)
        patcher.start()
        self.addCleanup(patcher.stop)

    def rebuild(self):
        return panelWorkerBuild.rebuild(python=sys.executable, worker=str(self.worker), prepare=str(self.prepare))

    def assert_untouched(self):
        self.assertEqual('installed worker\n', self.worker.read_text())
        self.assertEqual(['lswsgi'], os.listdir(str(self.bin)))

    def test_worker_is_replaced_by_a_build_of_the_edited_source(self):
        if os.geteuid() == 0:
            os.chown(str(self.worker), 12345, 12346)
        result = self.rebuild()
        self.assertIn('lswsgi version 2.1.0', self.worker.read_text())
        self.assertEqual(['lswsgi'], os.listdir(str(self.bin)))
        info = self.worker.stat()
        self.assertEqual(0o755, stat.S_IMODE(info.st_mode))
        if os.geteuid() == 0:
            self.assertEqual((12345, 12346), (info.st_uid, info.st_gid))
        self.assertEqual({'state': 'rebuilt', 'sha256': hashlib.sha256(self.worker.read_bytes()).hexdigest()}, result)
        self.assertEqual('prepared source', Path(str(self.receipt) + '.main').read_text())
        build_environment = Path(str(self.receipt) + '.env').read_text()
        self.assertNotIn('PYTHONHOME=', build_environment)
        self.assertNotIn('PYTHONPATH=', build_environment)

    def test_a_first_worker_is_installed_where_none_exists(self):
        self.worker.unlink()
        self.rebuild()
        self.assertEqual(0o755, stat.S_IMODE(self.worker.stat().st_mode))

    def test_failed_build_keeps_the_installed_worker(self):
        with mock.patch.dict(os.environ, {'FAIL_BUILD': '1'}):
            with self.assertRaisesRegex(RuntimeError, 'make ended with status 2: compiler stopped'):
                self.rebuild()
        self.assert_untouched()

    def test_unexpected_source_is_not_built(self):
        with mock.patch.dict(os.environ, {'FAIL_PREPARE': '1'}):
            with self.assertRaisesRegex(RuntimeError, 'not the one this release ships'):
                self.rebuild()
        self.assertFalse(Path(str(self.receipt) + '.main').exists())
        self.assert_untouched()

    def test_a_build_that_does_not_start_is_not_installed(self):
        with mock.patch.dict(os.environ, {'WORKER_SAYS': 'error while loading shared libraries'}):
            with self.assertRaisesRegex(RuntimeError, 'did not start'):
                self.rebuild()
        self.assert_untouched()


class DownloadTests(unittest.TestCase):
    """The signed release file is read with this function (plogical/releaseManifest.py)."""
    URL = 'https://cyberpanel.net/file'

    class Response(io.BytesIO):
        def __init__(self, data, url):
            super().__init__(data)
            self.url = url

        def geturl(self):
            return self.url

    def fetch(self, data, url):
        with mock.patch.object(panelWorkerBuild, 'urlopen', return_value=self.Response(data, url)) as opened:
            try:
                return panelWorkerBuild.download(self.URL, limit=8)
            finally:
                self.assertEqual(self.URL, opened.call_args[0][0].full_url)

    def test_file_is_taken_over_https_within_the_size_limit(self):
        self.assertEqual(b'12345678', self.fetch(b'12345678', self.URL))
        with self.assertRaisesRegex(RuntimeError, 'larger than expected'):
            self.fetch(b'123456789', self.URL)
        with self.assertRaisesRegex(RuntimeError, 'not served over HTTPS'):
            self.fetch(b'1234', 'http://cyberpanel.net/file')


class UpgraderTests(unittest.TestCase):
    def test_panel_started_upgrade_rebuilds_the_worker_and_survives_a_failure(self):
        upgrader = (ROOT / 'plogical' / 'upgrade.py').read_text()
        call = 'rebuild_panel_worker()'
        self.assertEqual(1, upgrader.count(call))
        position = upgrader.index(call)
        # The new source, which carries the build helper, is installed first.
        self.assertLess(upgrader.index('Upgrade.downloadAndUpgrade('), position)
        self.assertLess(position, upgrader.index('Upgrade.stdOut("Upgrade Completed.")'))
        block = upgrader[upgrader.rindex('\n        if Upgrade.SoftUpgrade:\n', 0, position):
                         upgrader.index('\n        if Upgrade.SoftUpgrade == 0:\n', position)]
        self.assertIn('            try:\n                from plogical.panelWorkerBuild import rebuild as rebuild_panel_worker\n', block)
        self.assertIn('            except Exception as error:\n                Upgrade.warn(\'The panel web worker was not rebuilt', block)
        self.assertNotIn('raise', block)

    def test_helper_runs_on_the_oldest_supported_python(self):
        import ast
        options = {'feature_version': (3, 6)} if sys.version_info >= (3, 8) else {}
        ast.parse((ROOT / 'plogical' / 'panelWorkerBuild.py').read_text(), **options)


if __name__ == '__main__':
    unittest.main()
