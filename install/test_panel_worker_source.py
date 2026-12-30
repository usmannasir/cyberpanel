"""The panel's web worker is built from the source the panel ships, with the panel's changes."""
import ast
import hashlib
import io
import os
import shutil
import subprocess
import sys
import tarfile
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'install'))
import lswsgi_idle_lock  # noqa: E402
import panel_worker_source  # noqa: E402

SCRIPT = ROOT / 'install' / 'panel_worker_source.py'


def archive(entries):
    """entries: name -> text, or name -> a prepared TarInfo."""
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode='w:gz') as output:
        for name, value in entries.items():
            if isinstance(value, tarfile.TarInfo):
                output.addfile(value)
                continue
            data = value.encode()
            info = tarfile.TarInfo(name)
            info.size = len(data)
            output.addfile(info, io.BytesIO(data))
    return buffer.getvalue()


def special(name, kind, target=''):
    info = tarfile.TarInfo(name)
    info.type = kind
    info.linkname = target
    return info


class ShippedSourceTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.directory = directory.name
        with tarfile.open(panel_worker_source.ARCHIVE) as source:
            self.original = {name: source.extractfile('wsgi-lsapi-2.1/' + name).read().decode()
                             for name in ('main.c', 'lsapilib.c')}

    def prepared(self):
        source = Path(panel_worker_source.prepare(self.directory))
        self.assertEqual(Path(self.directory, 'wsgi-lsapi-2.1'), source)
        return {name: (source / name).read_text(encoding='utf-8') for name in self.original}

    def test_the_archive_is_the_vendors_own(self):
        self.assertEqual(panel_worker_source.SHA256,
                         hashlib.sha256(Path(panel_worker_source.ARCHIVE).read_bytes()).hexdigest())

    def test_every_request_is_read_to_its_end_before_it_ends(self):
        library = self.prepared()['lsapilib.c']
        start = library.index('int LSAPI_Finish_r( LSAPI_Request * pReq )\n{\n')
        finish = library[start:library.index('\n}\n', start)]
        self.assertEqual(1, finish.count('lsapi_take_req_body( pReq )'))
        # The body is taken before the response is ended: after that the web
        # server may already send the next request.
        self.assertLess(finish.index('lsapi_take_req_body( pReq )'), finish.index('finish_close'))
        self.assertLess(finish.index('LSAPI_Flush_r( pReq );\n            if ( !reusable )'),
                        finish.index('lsapi_close_connection( pReq );'))
        self.assertLess(library.index('static int lsapi_take_req_body'), start)

    def test_nothing_else_of_the_library_changes(self):
        library, original = self.prepared()['lsapilib.c'], self.original['lsapilib.c']
        start = original.index(panel_worker_source.FINISH)
        end = original.index('\n}\n', start)
        self.assertTrue(library.startswith(original[:start]))
        self.assertTrue(library.endswith(original[end:]))

    def test_the_program_ends_requests_with_the_lock_released_and_names_itself(self):
        main = self.prepared()['main.c']
        self.assertIn('    while ( wsgi_wait_for_request( app != NULL ) >= 0 )\n', main)
        self.assertIn('        wsgi_end_request( app != NULL );\n', main)
        self.assertNotIn('LSAPI_Finish();', main)
        helper = main[main.index('static void wsgi_end_request'):main.index('int main (')]
        self.assertLess(helper.index('PyEval_SaveThread()'), helper.index('LSAPI_Finish_r(&g_req)'))
        self.assertLess(helper.index('LSAPI_Finish_r(&g_req)'), helper.index('PyEval_RestoreThread(waiting)'))
        self.assertIn('"2.1.0-cyberpanel1"', main)

    def test_a_source_that_is_not_as_expected_is_refused(self):
        library, main = self.original['lsapilib.c'], self.original['main.c']
        for text in ('', library.replace(panel_worker_source.FINISH, 'int other( void )\n{\n'),
                     library + panel_worker_source.FINISH,
                     library.replace('pReq->m_totalLen += LSAPI_PACKET_HEADER_LEN;\n', '')):
            with self.assertRaises(ValueError):
                panel_worker_source.library_with_whole_requests(text)
        for text in ('', main.replace('LSAPI_Finish();', 'LSAPI_Finish ();'), main.replace('"2.1.0"', '"2.2.0"'),
                     main.replace(lswsgi_idle_lock.WAIT, ''), main.replace(lswsgi_idle_lock.MAIN, '')):
            with self.assertRaises(ValueError):
                panel_worker_source.main_with_whole_requests(text)

    def test_an_altered_archive_is_not_opened(self):
        altered = Path(self.directory, 'altered.tgz')
        data = bytearray(Path(panel_worker_source.ARCHIVE).read_bytes())
        data[-1] ^= 1
        altered.write_bytes(bytes(data))
        with self.assertRaisesRegex(ValueError, 'not the one this release ships'):
            panel_worker_source.prepare(self.directory, str(altered))
        self.assertEqual(['altered.tgz'], os.listdir(self.directory))


class ArchiveTests(unittest.TestCase):
    def test_only_plain_files_inside_the_source_directory_are_written(self):
        refused = {
            'parent': {'wsgi-lsapi-2.1/../escaped': 'x'},
            'absolute': {'/tmp/cyberpanel-worker-test-escaped': 'x'},
            'other directory': {'elsewhere/main.c': 'x'},
            'symbolic link': {'wsgi-lsapi-2.1/link': special('wsgi-lsapi-2.1/link', tarfile.SYMTYPE, '/etc')},
            'hard link': {'wsgi-lsapi-2.1/link': special('wsgi-lsapi-2.1/link', tarfile.LNKTYPE, 'wsgi-lsapi-2.1/main.c')},
            'device': {'wsgi-lsapi-2.1/device': special('wsgi-lsapi-2.1/device', tarfile.CHRTYPE)},
        }
        for label, entries in refused.items():
            with self.subTest(label), tempfile.TemporaryDirectory() as outer:
                target = Path(outer, 'build')
                target.mkdir()
                with self.assertRaisesRegex(ValueError, 'unexpected (path|entry) in the worker source'):
                    panel_worker_source.unpack(archive(entries), str(target))
                self.assertEqual(['build'], os.listdir(outer))
                self.assertEqual([], [str(path) for path in target.rglob('*') if not path.is_dir()])
        self.assertFalse(os.path.exists('/tmp/cyberpanel-worker-test-escaped'))

    def test_source_larger_than_expected_is_refused(self):
        with tempfile.TemporaryDirectory() as target:
            with self.assertRaisesRegex(ValueError, 'larger than expected'):
                panel_worker_source.unpack(archive({'wsgi-lsapi-2.1/main.c': 'x' * 11}), target, limit=10)


class CommandTests(unittest.TestCase):
    def run_command(self, script, *arguments):
        return subprocess.run([sys.executable, '-I', str(script)] + list(arguments), stdout=subprocess.PIPE,
                              stderr=subprocess.STDOUT, universal_newlines=True, timeout=60)

    def test_command_prepares_the_source_or_ends_with_an_error(self):
        with tempfile.TemporaryDirectory() as directory:
            result = self.run_command(SCRIPT, directory)
            self.assertEqual((0, ''), (result.returncode, result.stdout))
            self.assertIn('wsgi_end_request', Path(directory, 'wsgi-lsapi-2.1', 'main.c').read_text(encoding='utf-8'))
            self.assertEqual(1, self.run_command(SCRIPT).returncode)

    def test_command_builds_nothing_from_an_altered_or_missing_archive(self):
        with tempfile.TemporaryDirectory() as directory:
            tools, target = Path(directory, 'install'), Path(directory, 'build')
            tools.mkdir()
            target.mkdir()
            for name in ('panel_worker_source.py', 'lswsgi_idle_lock.py'):
                shutil.copy(str(ROOT / 'install' / name), str(tools))
            for content in (None, b'altered'):
                if content is not None:
                    (tools / 'wsgi-lsapi-2.1.tgz').write_bytes(content)
                result = self.run_command(tools / 'panel_worker_source.py', str(target))
                self.assertEqual(1, result.returncode)
                self.assertIn('was not prepared', result.stdout)
                self.assertEqual([], os.listdir(str(target)))


class BuildSiteTests(unittest.TestCase):
    def order(self, text, *parts):
        position = -1
        for part in parts:
            self.assertEqual(1, text.count(part), part)
            self.assertLess(position, text.index(part), part)
            position = text.index(part)

    def test_every_build_starts_from_the_shipped_source(self):
        installer = (ROOT / 'install' / 'install.py').read_text()
        self.order(installer, 'os.chdir(panel_worker_source.prepare(os.getcwd()))',
                   'command = "/usr/local/CyberPanel/bin/python ./configure.py"', 'command = "cp lswsgi /usr/local/CyberCP/bin/"')
        repair = (ROOT / 'fix_cyberpanel_install.sh').read_text()
        self.order(repair, '/usr/local/CyberCP/install/panel_worker_source.py "$WORKER_BUILD"',
                   'cd "$WORKER_BUILD/wsgi-lsapi-2.1" || exit 1', '/usr/local/CyberCP/bin/python ./configure.py',
                   'cp lswsgi /usr/local/CyberCP/bin/')
        for text in (installer, repair, (ROOT / 'plogical' / 'panelWorkerBuild.py').read_text()):
            self.assertNotIn('litespeedtech.com/packages/lsapi', text)

    def test_the_upgrader_downloads_only_for_releases_without_the_source(self):
        upgrader = (ROOT / 'cyberpanel_upgrade.sh').read_text()
        start = upgrader.index('Build_Panel_LSWSGI() {')
        build = upgrader[start:upgrader.index('\n}\n', start)]
        shipped, older = build.index('panel_worker_source.py "$build_directory" || exit 1'), build.index('\n    else\n')
        self.assertLess(build.index('if [[ -f /usr/local/CyberCP/install/panel_worker_source.py ]]; then'), shipped)
        self.assertLess(shipped, older)
        self.assertNotIn('wget', build[:older])
        self.assertLess(build.index(panel_worker_source.SHA256), build.index('tar xf wsgi-lsapi-2.1.tgz'))

    def test_helper_runs_on_the_oldest_supported_python(self):
        options = {'feature_version': (3, 6)} if sys.version_info >= (3, 8) else {}
        ast.parse(SCRIPT.read_text(), **options)


if __name__ == '__main__':
    unittest.main()
