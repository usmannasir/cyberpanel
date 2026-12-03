"""An upgrade from the panel page installs the release's requirements and panel server binary."""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from plogical import panelRuntime  # noqa: E402


class Fixture(unittest.TestCase):
    def setUp(self):
        self.base = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, str(self.base))

    def write(self, name, text):
        path = self.base / name
        path.write_text(text)
        return path


class RequirementsFileTests(Fixture):
    def test_the_file_is_the_one_the_command_line_upgrade_installs(self):
        for version, name in (('22.04', 'requirments.txt'), ('24.04', 'requirments.txt'),
                              ('26.04', 'requirments.txt'), ('9.4', 'requirments.txt'),
                              ('10.0', 'requirments.txt'), ('8.10', 'requirments-old.txt'),
                              ('20.04', 'requirments-old.txt'), ('12', 'requirments-old.txt')):
            release = self.write('os-release', 'NAME="X"\nVERSION_ID="%s"\nID=x\n' % version)
            with self.subTest(version):
                self.assertEqual(name, panelRuntime.requirements_name(str(release)))


class RequirementsCheckTests(Fixture):
    """Run with this interpreter, which has pip installed and no package named below."""

    def unmet(self, text):
        return panelRuntime.unmet_requirements(str(self.write('requirements.txt', text)), sys.executable)

    def test_installed_versions_are_compared_with_the_release(self):
        try:
            import pip
        except ImportError:
            self.skipTest('pip is not installed for this interpreter')
        have = pip.__version__
        self.assertEqual([], self.unmet('# comment\n\npip==%s\nPIP>=1  # case and comment\n' % have))
        self.assertEqual(['pip==0.0.1'], self.unmet('pip==0.0.1\n'))
        self.assertEqual(['cyberpanel-surely-absent==1.0', 'cyberpanel_surely_absent2'],
                         self.unmet('cyberpanel-surely-absent==1.0\ncyberpanel_surely_absent2\npip\n'))

    def test_a_line_for_another_python_is_left_out(self):
        try:
            import packaging.markers  # noqa: F401
        except ImportError:
            self.skipTest('packaging is not installed')
        self.assertEqual([], self.unmet('cyberpanel-surely-absent==1.0; python_version < "3"\n'))

    def test_a_python_version_marker_is_read_without_packaging(self):
        # Python 3.6 (AlmaLinux 8) or a bare virtualenv may lack packaging.
        requirements = self.write('requirements.txt',
                                  'cyberpanel-surely-absent==1.0; python_version < "3.0"\n'
                                  "cyberpanel-surely-absent2==1.0 ; python_version>='3.0'\n"
                                  'cyberpanel-surely-absent3==1.0; os_name == "posix"\n')
        hidden = 'import sys\nsys.modules["packaging"] = None\n'
        result = subprocess.run([sys.executable, '-I', '-c', hidden + panelRuntime.CHECK, str(requirements)],
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE, universal_newlines=True)
        self.assertEqual(0, result.returncode, result.stderr)
        # A marker it cannot read counts as unmet, so pip runs and decides.
        self.assertEqual(["cyberpanel-surely-absent2==1.0 ; python_version>='3.0'",
                          'cyberpanel-surely-absent3==1.0; os_name == "posix"'], json.loads(result.stdout))

    def test_the_release_pins_one_django_for_this_python(self):
        django = [line for line in (ROOT / 'requirments.txt').read_text().splitlines()
                  if line.startswith('Django==')]
        self.assertEqual(2, len(django))
        for hidden in ('', 'import sys\nsys.modules["packaging"] = None\n'):
            with self.subTest(packaging=not hidden):
                requirements = self.write('requirements.txt', '\n'.join(django) + '\n')
                result = subprocess.run([sys.executable, '-I', '-c', hidden + panelRuntime.CHECK, str(requirements)],
                                        stdout=subprocess.PIPE, stderr=subprocess.PIPE, universal_newlines=True)
                self.assertEqual(0, result.returncode, result.stderr)
                # The pin for the other Python is never checked, whatever Django
                # this interpreter has.
                other = 'Django==4.2.' if sys.version_info >= (3, 10) else 'Django==5.2.'
                self.assertEqual([], [line for line in json.loads(result.stdout) if line.startswith(other)])

    def test_a_check_that_cannot_run_is_an_error_not_an_empty_list(self):
        with self.assertRaisesRegex(RuntimeError, 'could not be checked'):
            panelRuntime.unmet_requirements(str(self.base / 'missing.txt'), sys.executable)


class InstallRequirementsTests(Fixture):
    def setUp(self):
        super().setUp()
        self.write('requirments.txt', 'Django==4.2.14\n')
        self.calls = []

    def install(self, answers, returncode=0, duplicates=([],), loaded='4.2.14', failing=None, wheels=True):
        def run(command, **options):
            self.calls.append(command)
            failed = failing is not None and failing in command
            if command[3] == 'wheel' and wheels and not failed:
                # What pip wheel leaves in the directory: one wheel per requirement line.
                for line in command[command.index('--wheel-dir') + 2:]:
                    name, version = line.split(';')[0].split('==')
                    Path(command[command.index('--wheel-dir') + 1],
                         '%s-%s-py3-none-any.whl' % (name.strip(), version.strip())).write_text('wheel')
            return subprocess.CompletedProcess(command, 1 if failed else returncode)
        with mock.patch.object(panelRuntime, 'unmet_requirements', side_effect=answers), \
                mock.patch.object(panelRuntime, 'duplicate_copies', side_effect=list(duplicates)), \
                mock.patch.object(panelRuntime, 'loaded_django', return_value={'pin': '4.2.14', 'loaded': loaded}):
            return panelRuntime.install_requirements(root=str(self.base), python='/py', name='requirments.txt',
                                                     log=lambda text: None, run=run)

    def test_the_panel_must_import_the_pinned_django_even_when_nothing_is_missing(self):
        # The page upgrade on 2 Dec 2026: the metadata said current, the files were another Django.
        with self.assertRaisesRegex(RuntimeError, "loads Django 4.2.14; this release requires Django 4.2.99"):
            with mock.patch.object(panelRuntime, 'unmet_requirements', return_value=[]), \
                    mock.patch.object(panelRuntime, 'loaded_django', return_value={'pin': '4.2.99', 'loaded': '4.2.14'}):
                panelRuntime.install_requirements(root=str(self.base), python='/py', name='requirments.txt',
                                                  log=lambda text: None, run=lambda *a, **k: self.fail('pip ran'))
        with self.assertRaisesRegex(RuntimeError, 'loads Django 4.2.13'):
            self.install([['Django==4.2.14'], []], loaded='4.2.13')

    def test_several_copies_are_replaced_before_pip_installs_the_rest(self):
        found = [{'line': 'Django==4.2.14', 'name': 'django', 'copies': 2}]
        result = self.install([['Django==4.2.14'], []], duplicates=([], found, [])[1:])
        self.assertEqual(['django'], result['replaced'])
        verbs = [command[3] for command in self.calls]
        self.assertEqual(['wheel', 'uninstall', 'uninstall', 'install', 'install'], verbs)
        download, _, _, from_download, everything = self.calls
        self.assertIn('--no-deps', download)
        self.assertEqual(['--no-index', '--find-links', download[download.index('--wheel-dir') + 1]],
                         from_download[4:7])
        self.assertEqual(['-r', str(self.base / 'requirments.txt')], everything[-2:])

    def test_the_log_line_names_the_replaced_copies_and_the_loaded_django(self):
        found = [{'line': 'Django==4.2.14', 'name': 'django', 'copies': 2}]
        result = self.install([['Django==4.2.14'], []], duplicates=(found, []))
        self.assertEqual("Python requirements of this release (requirments.txt): installed; one copy left of: "
                         "django; the panel's Python loads Django 4.2.14, the version this release pins",
                         panelRuntime.requirements_summary(result))
        self.assertEqual('Python requirements of this release (requirments.txt): current',
                         panelRuntime.requirements_summary({'state': 'current', 'file': 'requirments.txt',
                                                            'django': {'pin': None, 'loaded': None}}))

    def test_a_missing_wheel_removes_nothing(self):
        # pip wheel reported success but left no wheel: nothing may be uninstalled.
        found = [{'line': 'Django==4.2.14', 'name': 'django', 'copies': 2}]
        with self.assertRaisesRegex(RuntimeError, 'no wheel was prepared for: Django==4.2.14'):
            self.install([['Django==4.2.14']], duplicates=(found,), wheels=False)
        self.assertEqual(['wheel'], [command[3] for command in self.calls])

    def test_wheels_are_matched_by_project_and_version(self):
        (self.base / 'wheels').mkdir()
        for name in ('Django-5.2.20-py3-none-any.whl', 'cloudflare-2.20.0-py2.py3-none-any.whl',
                     'typing_extensions-4.12.2-py3-none-any.whl', 'Django-5.2.20.tar.gz'):
            self.write('wheels/' + name, 'x')
        self.write('wheels/mysqlclient-2.2.7-cp312-cp312-linux_x86_64.whl', 'x')
        self.write('wheels/filelock-3.16.1-py3-none-any.whl', 'x')
        self.assertEqual(['Django==4.2.14', 'docker==7.1.0', 'psutil'], panelRuntime.missing_wheels(
            str(self.base / 'wheels'), ['Django==5.2.20; python_version >= "3.10"', 'cloudflare==2.20.0',
                                        'typing-extensions==4.12.2', 'Django==4.2.14', 'docker==7.1.0',
                                        'mysqlclient', 'filelock<4', 'psutil']))

    def test_a_failed_download_or_build_removes_nothing(self):
        found = [{'line': 'Django==4.2.14', 'name': 'django', 'copies': 2}]
        with self.assertRaisesRegex(RuntimeError, 'while preparing wheels of Django==4.2.14'):
            self.install([['Django==4.2.14']], duplicates=(found,), failing='wheel')
        self.assertEqual(['wheel'], [command[3] for command in self.calls])

    def test_copies_left_after_the_replacement_end_the_upgrade(self):
        found = [{'line': 'Django==4.2.14', 'name': 'django', 'copies': 2}]
        with self.assertRaisesRegex(RuntimeError, 'more than one copy is still installed of: django'):
            self.install([['Django==4.2.14']], duplicates=(found, found))

    def test_nothing_is_installed_when_the_panel_already_has_everything(self):
        self.assertEqual({'state': 'current', 'file': 'requirments.txt',
                          'django': {'pin': '4.2.14', 'loaded': '4.2.14'}}, self.install([[]]))
        self.assertEqual([], self.calls)

    def test_what_is_missing_is_installed_with_pip(self):
        result = self.install([['Django==4.2.14'], []])
        self.assertEqual('installed', result['state'])
        self.assertEqual(['Django==4.2.14'], result['installed'])
        self.assertEqual([], result['unconfirmed'])
        self.assertEqual(['/py', '-m', 'pip', 'install'], self.calls[0][:4])
        self.assertEqual(str(self.base / 'requirments.txt'), self.calls[0][-1])

    def test_a_pip_failure_ends_the_upgrade(self):
        with self.assertRaisesRegex(RuntimeError, 'pip ended with status 1 while installing Django==4.2.14'):
            self.install([['Django==4.2.14']], returncode=1)

    def test_pip_decides_when_the_check_still_disagrees(self):
        self.assertEqual(['Django==4.2.14'], self.install([['Django==4.2.14'], ['Django==4.2.14']])['unconfirmed'])

    def test_a_release_without_its_requirements_file_is_an_error(self):
        with self.assertRaisesRegex(RuntimeError, 'the release has no requirments-old.txt'):
            panelRuntime.install_requirements(root=str(self.base), name='requirments-old.txt')


class PanelServerTests(Fixture):
    def setUp(self):
        super().setUp()
        self.write('lscpd.0.4.0', 'new binary')
        self.server = self.base / 'bin' / 'lscpd'
        self.server.parent.mkdir()
        self.server.write_text('old binary')
        self.events = []

    def copy(self, source, destination):
        self.events.append(('install', Path(source).name, Path(destination).name))
        shutil.copyfile(source, destination)

    def switch(self, ready=None):
        return panelRuntime.install_panel_server(
            'lscpd.0.4.0', self.copy, root=str(self.base), server=str(self.server),
            restart=lambda: self.events.append(('restart', self.server.read_text())),
            ready=ready or (lambda: self.events.append(('ready', self.server.read_text()))))

    def test_a_server_on_the_releases_binary_is_left_alone(self):
        self.server.write_text('new binary')
        self.assertEqual({'state': 'current', 'binary': 'lscpd.0.4.0'}, self.switch())
        self.assertEqual([], self.events)

    def test_another_binary_is_replaced_and_the_panel_restarted_on_it(self):
        result = self.switch()
        self.assertEqual('replaced', result['state'])
        self.assertEqual('new binary', self.server.read_text())
        self.assertEqual([('install', 'lscpd', '.lscpd.previous'), ('install', 'lscpd.0.4.0', 'lscpd'),
                          ('restart', 'new binary'), ('ready', 'new binary')], self.events)
        self.assertEqual(['lscpd'], os.listdir(str(self.server.parent)))

    def test_a_panel_that_does_not_answer_gets_the_previous_binary_back(self):
        answers = iter([RuntimeError('no login page'), None])

        def ready():
            answer = next(answers)
            if answer:
                raise answer
        with self.assertRaisesRegex(RuntimeError, r'did not start on lscpd.0.4.0 \(no login page\); '
                                                  'the previous binary was put back'):
            self.switch(ready)
        self.assertEqual('old binary', self.server.read_text())
        self.assertEqual(['lscpd'], os.listdir(str(self.server.parent)))
        self.assertEqual(('restart', 'old binary'), self.events[-1])

    def test_a_panel_that_starts_on_neither_binary_is_reported(self):
        def ready():
            raise RuntimeError('down')
        with self.assertRaisesRegex(RuntimeError, 'nor on the previous binary'):
            self.switch(ready)
        self.assertEqual('old binary', self.server.read_text())


class WaitTests(unittest.TestCase):
    def test_the_panel_is_asked_until_it_answers_or_the_time_is_up(self):
        now = [0]
        answers = iter([OSError('refused'), OSError('refused'), {'http_status': 200}])

        def probe():
            answer = next(answers)
            if isinstance(answer, Exception):
                raise answer
            return answer
        sleep = lambda seconds: now.__setitem__(0, now[0] + seconds)  # noqa: E731
        self.assertEqual({'http_status': 200}, panelRuntime.wait_for_panel(probe, 90, lambda: now[0], sleep))

        def down():
            raise OSError('refused')
        with self.assertRaisesRegex(RuntimeError, 'the panel did not answer: refused'):
            panelRuntime.wait_for_panel(down, 5, lambda: now[0], sleep)


class StaleCopiesTests(Fixture):
    """Real interpreter, fake Django distributions: the metadata pip leaves with --ignore-installed."""

    def setUp(self):
        super().setUp()
        venv = self.base / 'venv'
        subprocess.run([sys.executable, '-m', 'venv', '--without-pip', '--system-site-packages', str(venv)],
                       check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self.python = str(venv / 'bin' / 'python')
        self.site = Path(subprocess.run([self.python, '-I', '-c', 'import site; print(site.getsitepackages()[0])'],
                                        stdout=subprocess.PIPE, universal_newlines=True, check=True).stdout.strip())
        if sys.version_info < (3, 8):
            # Python 3.6 reads metadata through pkg_resources from the system's setuptools.
            try:
                import pkg_resources  # noqa: F401
            except ImportError:
                self.skipTest('neither importlib.metadata nor pkg_resources')
        self.requirements = str(self.write('requirments.txt', 'Django==5.2.20\n'))

    def files(self, version, extra=()):
        parts = version.split('.')
        package = self.site / 'django'
        package.mkdir(exist_ok=True)
        (package / '__init__.py').write_text(
            'VERSION = (%s, %s, %s, "final", 0)\n'
            'def get_version():\n    return ".".join(str(part) for part in VERSION[:3])\n' % tuple(parts))
        for name in extra:
            (package / name).write_text('# only in Django %s\n' % version)
        return ['django/__init__.py'] + ['django/' + name for name in extra]

    def copy(self, version, files):
        info = self.site / ('%s-%s.dist-info' % ('Django' if version.startswith('4') else 'django', version))
        info.mkdir()
        (info / 'METADATA').write_text('Metadata-Version: 2.1\nName: Django\nVersion: %s\n' % version)
        (info / 'INSTALLER').write_text('pip\n')
        (info / 'RECORD').write_text(''.join('%s,,\n' % path for path in
                                             files + [info.name + '/METADATA', info.name + '/RECORD']))
        return info

    def test_one_directory_reached_through_two_paths_is_one_copy(self):
        # RHEL-family virtualenvs link lib64 to lib and put both on sys.path (AlmaLinux 9).
        link = self.base / 'site-link'
        link.symlink_to(str(self.site), target_is_directory=True)
        (self.site / 'zz-twice.pth').write_text(str(link) + '\n')
        self.copy('5.2.20', self.files('5.2.20'))
        self.assertEqual([], panelRuntime.unmet_requirements(self.requirements, self.python))
        self.assertEqual([], panelRuntime.duplicate_copies(self.requirements, self.python))
        self.copy('4.2.14', ['django/__init__.py'])
        self.assertEqual([{'line': 'Django==5.2.20', 'name': 'django', 'copies': 2}],
                         panelRuntime.duplicate_copies(self.requirements, self.python))

    def test_the_python_3_6_path_counts_the_same(self):
        # Python 3.6 (AlmaLinux 8) has no importlib.metadata; copies() then reads
        # pkg_resources once per sys.path entry. Here importlib.metadata is blocked.
        link = self.base / 'site-link'
        link.symlink_to(str(self.site), target_is_directory=True)
        (self.site / 'zz-twice.pth').write_text(str(link) + '\n')
        script = "import sys\nsys.modules['importlib.metadata'] = None\n" + panelRuntime.DUPLICATES

        def duplicates():
            result = subprocess.run([self.python, '-I', '-W', 'ignore', '-c', script, self.requirements],
                                    stdout=subprocess.PIPE, stderr=subprocess.PIPE, universal_newlines=True)
            if "No module named 'pkg_resources'" in result.stderr:
                self.skipTest('pkg_resources is not installed')
            self.assertEqual(0, result.returncode, result.stderr)
            return json.loads(result.stdout)

        self.copy('5.2.20', self.files('5.2.20'))
        self.assertEqual([], duplicates())
        self.copy('4.2.14', ['django/__init__.py'])
        self.assertEqual([{'line': 'Django==5.2.20', 'name': 'django', 'copies': 2}], duplicates())

    def test_the_count_ignores_order_and_other_directories(self):
        namespace = {}
        exec(compile(panelRuntime.COMMON, 'COMMON', 'exec'), namespace)
        several = namespace['several']
        self.assertEqual(2, several([('4.2.14', '/a'), ('5.2.20', '/a')]))
        self.assertEqual(2, several([('5.2.20', '/a'), ('4.2.14', '/a')]))
        self.assertEqual(1, several([('5.2.20', '/a'), ('4.2.14', '/b')]))

    def test_two_copies_count_as_unmet_whichever_holds_the_files(self):
        for holder, stale in (('4.2.14', '5.2.20'), ('5.2.20', '4.2.14')):
            with self.subTest(files=holder, stale_metadata=stale):
                for leftover in list(self.site.glob('*jango*')):
                    shutil.rmtree(str(leftover))
                files = self.files(holder, extra=('baseconv.py',) if holder.startswith('4') else ())
                self.copy(holder, files)
                self.copy(stale, ['django/__init__.py'])
                self.assertEqual(['Django==5.2.20'], panelRuntime.unmet_requirements(self.requirements, self.python))
                self.assertEqual([{'line': 'Django==5.2.20', 'name': 'django', 'copies': 2}],
                                 panelRuntime.duplicate_copies(self.requirements, self.python))
                self.assertEqual({'pin': '5.2.20', 'loaded': holder},
                                 panelRuntime.loaded_django(self.requirements, self.python))
                if holder == '5.2.20':
                    panelRuntime.require_pinned_django(self.requirements, self.python)
                else:
                    with self.assertRaisesRegex(RuntimeError, 'loads Django 4.2.14'):
                        panelRuntime.require_pinned_django(self.requirements, self.python)

    def test_one_copy_is_judged_by_its_version(self):
        self.copy('5.2.20', self.files('5.2.20'))
        self.assertEqual([], panelRuntime.unmet_requirements(self.requirements, self.python))
        self.assertEqual([], panelRuntime.duplicate_copies(self.requirements, self.python))

    def test_the_replacement_leaves_one_copy_and_none_of_the_old_modules(self):
        # The state left on a QA server by a command-line upgrade and rollback.
        self.copy('4.2.14', self.files('4.2.14', extra=('baseconv.py', 'datetime_safe.py')))
        self.copy('5.2.20', ['django/__init__.py'])
        calls = []

        def pip(command, **options):
            # What pip does with these arguments, on the fake distributions.
            calls.append(command[3])
            if command[3] == 'wheel':
                Path(command[command.index('--wheel-dir') + 1], 'Django-5.2.20-py3-none-any.whl').write_text('wheel')
            elif command[3] == 'uninstall':
                info = sorted(self.site.glob('*jango-*.dist-info'))[0]
                for line in (info / 'RECORD').read_text().splitlines():
                    path = self.site / line.split(',')[0]
                    if path.exists():
                        path.unlink()
                shutil.rmtree(str(info), ignore_errors=True)
            elif command[3] == 'install':
                self.assertIn('--no-index', command)
                self.copy('5.2.20', self.files('5.2.20'))
            return subprocess.CompletedProcess(command, 0)

        self.assertEqual(['django'], panelRuntime.remove_duplicate_copies(
            self.requirements, self.python, log=lambda text: None, run=pip))
        self.assertEqual(['wheel', 'uninstall', 'uninstall', 'install'], calls)
        self.assertEqual(['django-5.2.20.dist-info'], [path.name for path in self.site.glob('*jango-*.dist-info')])
        self.assertFalse((self.site / 'django' / 'baseconv.py').exists())
        self.assertFalse((self.site / 'django' / 'datetime_safe.py').exists())
        self.assertEqual({'pin': '5.2.20', 'loaded': '5.2.20'},
                         panelRuntime.loaded_django(self.requirements, self.python))
        self.assertEqual([], panelRuntime.unmet_requirements(self.requirements, self.python))


if __name__ == '__main__':
    unittest.main()
