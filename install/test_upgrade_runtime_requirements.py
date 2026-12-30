"""Exercise real upgrade shell helpers with fake runtimes and no network access."""
import os
from pathlib import Path
import shlex
import subprocess
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
SOURCE = (ROOT / 'cyberpanel_upgrade.sh').read_text()


class UpgradeRuntimeRequirementsTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix='upgrade-runtime-test-')
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.commands = self.root / 'commands'
        self.commands.mkdir()
        self.runtime = self.root / 'runtime/bin/python'
        self.system_runtime = self.root / 'system/python'
        self.requirements = self.root / 'requirements.txt'
        self.requirements.write_text('Django==4.2.14\ndocker==7.1.0\ncloudflare==2.20.0\n')
        self.trace = self.root / 'trace'
        self.trace.write_text('')
        self.log = self.root / 'upgrade.log'
        self.count = self.root / 'pip-count'
        self.worker_source = self.root / 'panel_worker_source.py'
        self.worker_source.write_text('')
        self.environment = dict(os.environ, PATH=str(self.commands)+':/usr/bin:/bin',
                                PYTHONHOME='/wrong-runtime', PYTHONPATH='/wrong-packages',
                                AUDIT_TRACE=str(self.trace), AUDIT_COUNT=str(self.count),
                                CyberPanel_Python=str(self.system_runtime),
                                Server_OS_Version='26', Git_Content_URL='https://invalid.example',
                                Branch_Name='v3.0.6')
        fake_python = '''#!/bin/sh
command_args=$(printf '%s' "$*" | tr '\\n' ' ')
printf '%s|%s|%s|%s\n' "$0" "$command_args" "${PYTHONHOME-unset}" "${PYTHONPATH-unset}" >> "$AUDIT_TRACE"
case "$*" in
  *'panel_worker_source.py '*)
    if [ "${FAKE_PREPARE_EXIT:-0}" != 0 ]; then exit "$FAKE_PREPARE_EXIT"; fi
    for directory; do :; done
    mkdir "$directory/wsgi-lsapi-2.1"; printf 'fixture\\n' > "$directory/wsgi-lsapi-2.1/configure.py"; exit ;;
  *'sys.version_info[0] != 3'*) exit "${FAKE_INTERPRETER_EXIT:-0}" ;;
  *'sys.version_info[0] * 1000'*) printf '%s\n' "${FAKE_PYTHON_VERSION:-3012}"; exit "${FAKE_PYTHON_VERSION_EXIT:-0}" ;;
  *'panelRuntime.py remove-duplicates'*) exit "${FAKE_DEDUPE_EXIT:-0}" ;;
  '-m pip --version') exit "${FAKE_PIP_MISSING:-0}" ;;
  '-m ensurepip --upgrade') exit "${FAKE_ENSUREPIP_EXIT:-0}" ;;
  *'--no-deps filelock<4'*) exit "${FAKE_FILELOCK_INSTALL_EXIT:-0}" ;;
  *'distribution("filelock")'*) exit "${FAKE_FILELOCK_REPAIR:-1}" ;;
  *'install --upgrade'*) exit "${FAKE_BOOTSTRAP_EXIT:-0}" ;;
  *'--ignore-installed'*|*'--force-reinstall'*)
    count=0
    if [ -f "$AUDIT_COUNT" ]; then read count < "$AUDIT_COUNT"; fi
    count=$((count + 1)); printf '%s\n' "$count" > "$AUDIT_COUNT"
    if [ "${FAKE_FAIL_FIRST_INSTALL:-0}" = 1 ] && [ "$count" = 1 ]; then exit 41; fi
    exit "${FAKE_INSTALL_EXIT:-0}" ;;
  *'get_version()'*) printf '%s\n' "${FAKE_DJANGO:-4.2.14}"; exit "${FAKE_VERSION_EXIT:-0}" ;;
  *'import '*) exit "${FAKE_IMPORT_EXIT:-0}" ;;
  *'./configure.py'*) exit "${FAKE_CONFIGURE_EXIT:-0}" ;;
esac
exit 99
'''
        self.executable(self.runtime, fake_python)
        self.executable(self.system_runtime, fake_python)
        for name in ('python3', 'pip', 'pip3'):
            self.executable(self.commands/name, '#!/bin/sh\nprintf "WRONG-PATH-COMMAND\\n" >> "$AUDIT_TRACE"\nexit 99\n')
        self.executable(self.commands/'sleep', '#!/bin/sh\nexit 0\n')
        self.executable(self.commands/'curl', '#!/bin/sh\nprintf "%s" "${FAKE_HTTP_CODE:-200}"\n')
        self.executable(self.commands/'wget', '''#!/bin/sh
printf 'wget %s\n' "$*" >> "$AUDIT_TRACE"
output=''
while [ "$#" -gt 0 ]; do
  if [ "$1" = '-O' ]; then shift; output="$1"; fi
  shift
done
if [ "${FAKE_DOWNLOAD_INVALID:-0}" = 1 ]; then printf 'invalid response\n' > "$output";
else printf 'Django==4.2.14\n' > "$output"; fi
exit "${FAKE_DOWNLOAD_EXIT:-0}"
''')
        self.executable(self.commands/'tar', '''#!/bin/sh
if [ "${FAKE_TAR_EXIT:-0}" != 0 ]; then exit "$FAKE_TAR_EXIT"; fi
mkdir wsgi-lsapi-2.1
printf 'fixture\n' > wsgi-lsapi-2.1/configure.py
''')
        self.executable(self.commands/'sha256sum', '#!/bin/sh\ncat >/dev/null\nexit "${FAKE_CHECKSUM_EXIT:-0}"\n')
        self.executable(self.commands/'make', '''#!/bin/sh
if [ "${FAKE_MAKE_EXIT:-0}" != 0 ]; then exit "$FAKE_MAKE_EXIT"; fi
if [ "${FAKE_EMPTY_BINARY:-0}" = 1 ]; then : > lswsgi;
else printf '#!/bin/sh\nexit 0\n' > lswsgi; fi
chmod 755 lswsgi
''')

    @staticmethod
    def executable(path, text):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
        path.chmod(0o755)

    def function(self, name):
        start = SOURCE.index(name+'() {')
        end = SOURCE.index('\n}\n', start)+3
        result = SOURCE[start:end].replace('/var/log/cyberpanel_upgrade_debug.log', str(self.log))
        result = result.replace('/tmp/cyberpanel-lswsgi.XXXXXX', str(self.root/'build.XXXXXX'))
        result = result.replace('/usr/local/CyberCP/install/panel_worker_source.py', str(self.worker_source))
        return result

    def run_shell(self, code, **environment):
        definitions = '\n'.join(self.function(name) for name in (
            'Run_Upgrade_Command', 'Requirements_Setuptools', 'Required_Django_Version', 'Validate_Python_Requirements',
            'Release_Requirements_Name',
            'Install_Panel_Runtime_Requirements', 'Install_CyberCP_Runtime_Python_Requirements',
            'Download_Requirement', 'Build_Panel_LSWSGI', 'Repair_Pip_Filelock_Compatibility',
            'Backup_Panel_Runtime', 'Restore_Panel_Runtime'))
        env = dict(self.environment)
        env.update({key:str(value) for key,value in environment.items()})
        return subprocess.run(['/bin/bash', '-c', definitions+'\n'+code],
                              env=env, text=True, capture_output=True, timeout=15)

    def install_panel(self, **environment):
        return self.run_shell('Install_Panel_Runtime_Requirements %s %s' %
                              (shlex.quote(str(self.runtime)), shlex.quote(str(self.requirements))), **environment)

    def install_system(self, **environment):
        return self.run_shell('Install_CyberCP_Runtime_Python_Requirements '+shlex.quote(str(self.requirements)), **environment)

    def test_logged_command_keeps_failure_status_after_successful_tee(self):
        result = self.run_shell("Run_Upgrade_Command /bin/sh -c 'exit 37'")
        self.assertEqual(37, result.returncode)

    def test_log_write_failure_cannot_become_success(self):
        self.executable(self.commands/'tee', '#!/bin/sh\ncat >/dev/null\nexit 23\n')
        self.assertNotEqual(0, self.run_shell('Run_Upgrade_Command /bin/true').returncode)

    def run_upgrade_attempts(self, **environment):
        main = self.function('Main_Upgrade')
        main = main[:main.index('echo -e "\\n[$(date', main.index('rm -rf /usr/local/CyberPanelTemp\n\nfi'))]
        main += '\n[[ "$UPGRADE_FAILED" -eq 0 ]]\n}\n'
        main = main.replace('/usr/local/CyberPanelTemp', str(self.root/'fallback'))
        main = main.replace('/usr/local/CyberPanel/bin/python', str(self.runtime))
        main = main.replace('/usr/local/requirments.txt', str(self.requirements))
        main = main.replace('/tmp/cyberpanel-upgrade-output.XXXXXX', str(self.root/'output.XXXXXX'))
        self.executable(self.runtime, "#!/bin/sh\nif [ \"$1\" = -c ]; then exit \"${FAKE_IMPORT_EXIT:-1}\"; fi\nprintf 'Upgrade Completed\\nTypeError: expected string or bytes-like object\\n'\nexit 37\n")
        self.executable(self.system_runtime, '''#!/bin/sh
mkdir -p "$3/bin"
cat > "$3/bin/python" <<'FAKEPYTHON'
#!/bin/sh
case "$*" in
  *'upgrade.py'*) printf 'fallback-run\\n'; exit "${FAKE_FALLBACK_EXIT:-0}" ;;
esac
exit 0
FAKEPYTHON
chmod 755 "$3/bin/python"
''')
        return self.run_shell(main + '''
Download_Requirement() { return 0; }
Validate_Python_Requirements() { return 0; }
UPGRADE_FAILED=0
Main_Upgrade
''', **environment)

    def test_error_output_cannot_override_failed_upgrade_exit_status(self):
        result = self.run_upgrade_attempts(FAKE_FALLBACK_EXIT=41)
        self.assertNotEqual(0, result.returncode, result.stdout)
        self.assertIn('fallback-run', result.stdout)
        self.assertNotIn('First upgrade attempt successful', result.stdout)

    def test_failure_after_primary_upgrade_began_never_reruns_the_upgrade(self):
        result = self.run_upgrade_attempts(FAKE_IMPORT_EXIT=0)
        self.assertEqual(37, result.returncode)
        self.assertNotIn('fallback-run', result.stdout)
        self.assertIn('Further service changes were stopped', result.stderr)

    def test_successful_fallback_can_recover_missing_runtime_prerequisites(self):
        result = self.run_upgrade_attempts()
        self.assertEqual(0, result.returncode, result.stdout + result.stderr)
        self.assertIn('fallback-run', result.stdout)

    def test_fallback_log_failure_cannot_claim_upgrade_success(self):
        self.executable(self.commands/'tee', '''#!/bin/sh
output=$(cat)
printf '%s\\n' "$output"
case "$output" in *fallback-run*) exit 23 ;; esac
exit 0
''')
        result = self.run_upgrade_attempts()
        self.assertNotEqual(0, result.returncode, result.stdout)
        self.assertIn('Fallback upgrade returned code: 23', result.stdout)

    def test_panel_uses_its_interpreter_and_clears_ambient_python_environment(self):
        for operating_system in ('Ubuntu', 'CentOS', 'openEuler'):
            with self.subTest(operating_system=operating_system):
                self.assertEqual(0, self.install_panel(Server_OS=operating_system).returncode)
        lines = self.trace.read_text().splitlines()
        self.assertTrue(lines)
        self.assertTrue(all(line.startswith(str(self.runtime)+'|') for line in lines))
        self.assertTrue(all(line.endswith('|unset|unset') for line in lines))
        self.assertNotIn('WRONG-PATH-COMMAND', self.trace.read_text())

    def test_primary_panel_runtime_is_isolated_from_system_packages(self):
        creation = '"$CyberPanel_Python" -m venv /usr/local/CyberCP'
        self.assertIn(creation, SOURCE)
        self.assertNotIn(
            '"$CyberPanel_Python" -m venv --system-site-packages /usr/local/CyberCP',
            SOURCE,
        )

    def test_panel_install_failure_is_nonzero_after_bounded_retry(self):
        self.assertNotEqual(0, self.install_panel(FAKE_INSTALL_EXIT=41).returncode)
        self.assertEqual('2', self.count.read_text().strip())

    def test_panel_bootstraps_pip_and_wheel_before_runtime_requirements(self):
        self.assertEqual(0, self.install_panel().returncode)
        trace = self.trace.read_text().splitlines()
        bootstrap = next(i for i, line in enumerate(trace)
                         if 'install --upgrade pip setuptools wheel packaging' in line)
        requirements = next(i for i, line in enumerate(trace) if '--force-reinstall -r' in line)
        self.assertLess(bootstrap, requirements)

    def install_panel_with_helper(self, helper=True, **environment):
        # The duplicate-copy helper of the release that was just put in place.
        path = self.root / 'CyberCP/plogical/panelRuntime.py'
        if helper == 'old':
            self.write(path, '# a release without the duplicate-copy command\n')
        elif helper:
            self.write(path, "if sys.argv[1] != 'remove-duplicates':\n")
        definitions = self.function('Install_Panel_Runtime_Requirements').replace(
            '/usr/local/CyberCP/plogical/panelRuntime.py', str(path))
        others = '\n'.join(self.function(name) for name in (
            'Run_Upgrade_Command', 'Requirements_Setuptools', 'Required_Django_Version',
            'Validate_Python_Requirements'))
        env = dict(self.environment)
        env.update({key: str(value) for key, value in environment.items()})
        return subprocess.run(['/bin/bash', '-c', others + '\n' + definitions + '\nInstall_Panel_Runtime_Requirements %s %s'
                               % (shlex.quote(str(self.runtime)), shlex.quote(str(self.requirements)))],
                              env=env, text=True, capture_output=True, timeout=15)

    @staticmethod
    def write(path, text):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)

    def test_panel_venv_gets_one_copy_of_each_package(self):
        result = self.install_panel_with_helper()
        self.assertEqual(0, result.returncode, result.stdout + result.stderr)
        trace = self.trace.read_text().splitlines()
        steps = [next(i for i, line in enumerate(trace) if text in line) for text in (
            'install --upgrade pip setuptools wheel packaging', 'panelRuntime.py remove-duplicates',
            'install --default-timeout=3600 --force-reinstall -r')]
        self.assertEqual(sorted(steps), steps)
        self.assertNotIn('--ignore-installed', self.trace.read_text())

    def test_panel_second_attempt_installs_the_old_way(self):
        result = self.install_panel_with_helper(FAKE_FAIL_FIRST_INSTALL=1)
        self.assertEqual(0, result.returncode, result.stdout + result.stderr)
        installs = [line for line in self.trace.read_text().splitlines() if ' -r ' in line]
        self.assertIn('--force-reinstall', installs[0])
        self.assertIn('--ignore-installed', installs[1])

    def test_panel_duplicate_removal_failure_is_a_warning(self):
        result = self.install_panel_with_helper(FAKE_DEDUPE_EXIT=3)
        self.assertEqual(0, result.returncode, result.stdout + result.stderr)
        self.assertIn('could not be reduced to one copy', self.log.read_text())
        self.assertIn('--force-reinstall -r', self.trace.read_text())

    def test_panel_release_without_the_helper_installs_directly(self):
        result = self.install_panel_with_helper(helper=False)
        self.assertEqual(0, result.returncode, result.stdout + result.stderr)
        self.assertNotIn('remove-duplicates', self.trace.read_text())
        self.assertIn('cannot reduce packages installed more than once', self.log.read_text())

    def test_panel_older_helper_without_the_command_is_not_called(self):
        # 3.0.21's panelRuntime.py has no command line: it would exit 0 doing nothing.
        result = self.install_panel_with_helper(helper='old')
        self.assertEqual(0, result.returncode, result.stdout + result.stderr)
        self.assertNotIn('remove-duplicates', self.trace.read_text())
        self.assertIn('cannot reduce packages installed more than once', self.log.read_text())
        self.assertIn('--force-reinstall -r', self.trace.read_text())

    def test_existing_python3_runtime_is_not_removed_or_recreated(self):
        main = self.function('Main_Upgrade')
        start = main.index('# Snapshot before cleanup;')
        end = main.index('echo -e "[$(date', main.index('No need to re-setup virtualenv'))
        block = main[start:end].replace('/usr/local/CyberCP', str(self.runtime.parent.parent))
        original = self.runtime.read_bytes()
        marker = self.runtime.parent.parent / 'lib/installed-package'
        marker.parent.mkdir()
        marker.write_bytes(b'keep existing dependencies')
        result = self.run_shell('Check_Runtime() {\nNEEDS_RECREATE=0\n' + block +
                                '\nrm -rf "$runtime_backup"\n}\nCheck_Runtime')
        self.assertEqual(0, result.returncode, result.stdout + result.stderr)
        self.assertIn('skipping recreation', result.stdout)
        self.assertEqual(original, self.runtime.read_bytes())
        self.assertEqual(b'keep existing dependencies', marker.read_bytes())

    def test_panel_recovers_only_after_verified_retry(self):
        self.assertEqual(0, self.install_panel(FAKE_FAIL_FIRST_INSTALL=1).returncode)
        self.assertEqual('2', self.count.read_text().strip())

    def test_panel_bootstrap_version_and_import_failures_are_nonzero(self):
        for scenario in ({'FAKE_BOOTSTRAP_EXIT':11}, {'FAKE_DJANGO':'3.1.3'},
                         {'FAKE_IMPORT_EXIT':7}, {'FAKE_VERSION_EXIT':8}):
            with self.subTest(scenario=scenario):
                self.assertNotEqual(0, self.install_panel(**scenario).returncode)

    def test_missing_interpreter_or_requirements_precedes_any_pip_call(self):
        self.runtime.unlink()
        self.assertNotEqual(0, self.install_panel().returncode)
        self.assertEqual('', self.trace.read_text())
        self.requirements.unlink()
        self.assertNotEqual(0, self.install_system().returncode)
        self.assertEqual('', self.trace.read_text())

    def test_system_runtime_uses_selected_python_not_activated_path(self):
        self.assertEqual(0, self.install_system().returncode)
        lines = self.trace.read_text().splitlines()
        self.assertTrue(all(line.startswith(str(self.system_runtime)+'|') for line in lines))
        self.assertTrue(any(line.endswith('|/usr|') for line in lines))
        self.assertNotIn('WRONG-PATH-COMMAND', self.trace.read_text())

    def test_externally_managed_runtime_preserves_distribution_pip(self):
        result = self.run_shell(
            'compgen() { return 0; }; Install_CyberCP_Runtime_Python_Requirements '
            + shlex.quote(str(self.requirements)))
        self.assertEqual(0, result.returncode, result.stderr)
        trace = self.trace.read_text()
        self.assertNotIn('install --upgrade pip ', trace)
        self.assertIn('install --upgrade --ignore-installed setuptools wheel packaging --break-system-packages', trace)

    def test_pip_owned_filelock_conflict_is_downgraded_without_ignore_installed(self):
        result = self.install_system(FAKE_FILELOCK_REPAIR=0)
        self.assertEqual(0, result.returncode, result.stdout + result.stderr)
        commands = [line for line in self.trace.read_text().splitlines()
                    if '--no-deps filelock<4' in line]
        self.assertEqual(1, len(commands))
        self.assertNotIn('--ignore-installed', commands[0])

    def test_failed_filelock_repair_stops_before_bulk_requirement_install(self):
        result = self.install_system(FAKE_FILELOCK_REPAIR=0, FAKE_FILELOCK_INSTALL_EXIT=31)
        self.assertNotEqual(0, result.returncode)
        self.assertFalse(self.count.exists())

    def test_compatible_or_distribution_owned_filelock_is_not_uninstalled(self):
        result = self.install_system(FAKE_FILELOCK_REPAIR=1)
        self.assertEqual(0, result.returncode, result.stdout + result.stderr)
        self.assertNotIn('--no-deps filelock<4', self.trace.read_text())

    def test_system_install_and_validation_failures_are_nonzero(self):
        for scenario in ({'FAKE_INSTALL_EXIT':29}, {'FAKE_IMPORT_EXIT':7},
                         {'FAKE_DJANGO':'3.1.3'}, {'FAKE_VERSION_EXIT':8}, {'FAKE_PIP_MISSING':1},
                         {'FAKE_PIP_MISSING':1,'FAKE_ENSUREPIP_EXIT':8},
                         {'FAKE_BOOTSTRAP_EXIT':9}):
            with self.subTest(scenario=scenario):
                self.assertNotEqual(0, self.install_system(**scenario).returncode)

    def validate(self, text, **environment):
        self.requirements.write_text(text)
        return self.run_shell('Validate_Python_Requirements %s %s' %
                              (shlex.quote(str(self.runtime)), shlex.quote(str(self.requirements))), **environment)

    def test_validation_expects_the_django_pinned_for_the_runtime_python(self):
        pins = ('Django==5.2.20; python_version >= "3.10"\n'
                "Django==4.2.30 ; python_version<'3.10'  # Python 3.9\n")
        for python, django, status in (('3012', '5.2.20', 0), ('3010', '5.2.20', 0), ('3009', '4.2.30', 0),
                                       ('3012', '4.2.30', 1), ('3009', '5.2.20', 1), ('3009', '4.2.14', 1)):
            with self.subTest(python=python, django=django):
                result = self.validate(pins, FAKE_PYTHON_VERSION=python, FAKE_DJANGO=django)
                self.assertEqual(status, result.returncode, result.stdout + result.stderr)

    def test_the_release_requirements_pin_one_django_per_python(self):
        release = (ROOT / 'requirments.txt').read_text()
        for python, django in (('3010', '5.2.20'), ('3012', '5.2.20'), ('3009', '4.2.30')):
            with self.subTest(python=python):
                result = self.validate(release, FAKE_PYTHON_VERSION=python, FAKE_DJANGO=django)
                self.assertEqual(0, result.returncode, result.stdout + result.stderr)

    def test_pins_without_a_marker_never_ask_the_interpreter_its_version(self):
        self.assertEqual(0, self.validate('Django==4.2.14\n', FAKE_PYTHON_VERSION_EXIT=5).returncode)
        self.assertNotIn('version_info[0] * 1000', self.trace.read_text())

    def test_an_unreadable_marker_or_python_version_fails_validation(self):
        for text, environment in (('Django==5.2.20; sys_platform == "linux"\n', {}),
                                  ('Django==5.2.20; python_version >= "3.10"\n', {'FAKE_PYTHON_VERSION_EXIT': 5}),
                                  ('Django==5.2.20; python_version >= "3.10"\n', {'FAKE_PYTHON_VERSION': 'x'}),
                                  ('Django==5.2.20; python_version >= "3.10"\n', {'FAKE_PYTHON_VERSION': '3009'})):
            with self.subTest(text=text, environment=environment):
                self.assertNotEqual(0, self.validate(text, FAKE_DJANGO='5.2.20', **environment).returncode)

    def test_system_pep_retry_preserves_final_status(self):
        self.assertEqual(0, self.install_system(FAKE_FAIL_FIRST_INSTALL=1).returncode)
        self.assertEqual('2', self.count.read_text().strip())
        self.assertIn('--break-system-packages -r', self.trace.read_text())

    def test_download_validates_exit_and_payload_and_preserves_existing_file(self):
        original=self.requirements.read_text()
        for scenario in ({'FAKE_DOWNLOAD_EXIT':18}, {'FAKE_DOWNLOAD_INVALID':1}):
            with self.subTest(scenario=scenario):
                result=self.run_shell('Download_Requirement '+shlex.quote(str(self.requirements)), **scenario)
                self.assertNotEqual(0,result.returncode)
                self.assertEqual(original,self.requirements.read_text())
                self.assertEqual([],list(self.root.glob('requirements.txt.download.*')))

    def test_download_uses_requested_branch_and_os_requirements(self):
        for version,name in (('26','requirments.txt'),('24','requirments.txt'),
                             ('9','requirments.txt'),('8','requirments-old.txt')):
            with self.subTest(version=version):
                self.trace.write_text('')
                result=self.run_shell('Download_Requirement '+shlex.quote(str(self.requirements)), Server_OS_Version=version)
                self.assertEqual(0,result.returncode)
                self.assertIn('https://invalid.example/v3.0.6/'+name,self.trace.read_text())
                self.assertEqual('Django==4.2.14\n',self.requirements.read_text())

    def test_failed_wsgi_stages_preserve_existing_binary(self):
        destination=self.root/'lswsgi'
        destination.write_bytes(b'existing binary')
        destination.chmod(0o755)
        build=({'FAKE_CONFIGURE_EXIT':10},{'FAKE_MAKE_EXIT':11},{'FAKE_EMPTY_BINARY':1})
        shipped=[(True,scenario) for scenario in ({'FAKE_PREPARE_EXIT':8},)+build]
        older=[(False,scenario) for scenario in ({'FAKE_DOWNLOAD_EXIT':8},{'FAKE_CHECKSUM_EXIT':1},{'FAKE_TAR_EXIT':9})+build]
        for present,scenario in shipped+older:
            with self.subTest(present=present,scenario=scenario):
                if not present and self.worker_source.exists():
                    self.worker_source.unlink()
                result=self.run_shell('Build_Panel_LSWSGI %s %s' %
                    (shlex.quote(str(self.runtime)),shlex.quote(str(destination))),**scenario)
                self.assertNotEqual(0,result.returncode)
                self.assertEqual(b'existing binary',destination.read_bytes())
                self.assertEqual([],list(self.root.glob('lswsgi.upgrade.*')))
                self.assertEqual([],list(self.root.glob('build.*')))

    def test_successful_wsgi_build_installs_verified_nonempty_executable(self):
        destination=self.root/'lswsgi'
        destination.write_bytes(b'existing binary')
        result=self.run_shell('Build_Panel_LSWSGI %s %s' %
                             (shlex.quote(str(self.runtime)),shlex.quote(str(destination))))
        self.assertEqual(0,result.returncode,result.stderr)
        self.assertTrue(destination.read_bytes().startswith(b'#!/bin/sh'))
        self.assertTrue(os.access(str(destination),os.X_OK))
        self.assertEqual([],list(self.root.glob('build.*')))
        self.assertNotIn('wget ',self.trace.read_text())

    def test_a_release_without_the_worker_source_still_builds_from_the_download(self):
        self.worker_source.unlink()
        destination=self.root/'lswsgi'
        result=self.run_shell('Build_Panel_LSWSGI %s %s' %
                             (shlex.quote(str(self.runtime)),shlex.quote(str(destination))))
        self.assertEqual(0,result.returncode,result.stderr)
        self.assertTrue(destination.read_bytes().startswith(b'#!/bin/sh'))
        self.assertIn('wget -q -O wsgi-lsapi-2.1.tgz https://www.litespeedtech.com/',self.trace.read_text())

    def test_rebuild_restores_complete_runtime_after_each_failed_stage(self):
        main = self.function('Main_Upgrade')
        tail = main[main.index('# Snapshot before cleanup;'):]
        panel = self.runtime.parent.parent
        tail = tail.replace('/usr/local/CyberCP', str(panel))
        tail = tail.replace('/usr/local/requirments.txt', str(self.requirements))
        creator = self.commands/'create-venv'
        self.executable(creator, '''#!/bin/sh
mkdir -p "$3/bin" "$3/lib"
: > "$3/bin/activate"
cp "$FAKE_INTERPRETER" "$3/bin/python"
printf 'new dependency' > "$3/lib/dependency"
exit "${FAIL_VENV:-0}"
''')
        self.executable(self.commands/'virtualenv', '#!/bin/sh\nexit 1\n')
        code = '''
Download_Requirement() { return "${FAIL_DOWNLOAD:-0}"; }
Install_Panel_Runtime_Requirements() { return "${FAIL_INSTALL:-0}"; }
Build_Panel_LSWSGI() {
  printf '#!/bin/sh\\nexit 0\\n' > "$2"
  chmod 755 "$2"
  return "${FAIL_BUILD:-0}"
}
Validate_Python_Requirements() { return "${FAIL_VALIDATE:-0}"; }
Main_Upgrade() {
NEEDS_RECREATE=1
''' + tail + '\nUPGRADE_FAILED=0\nMain_Upgrade\n'
        for stage in ('VENV', 'DOWNLOAD', 'INSTALL', 'BUILD', 'VALIDATE', 'SUCCESS'):
            with self.subTest(stage=stage):
                (panel/'lib').mkdir(exist_ok=True)
                (panel/'lib/dependency').write_bytes(b'old dependency')
                (panel/'pyvenv.cfg').write_bytes(b'old configuration')
                (panel/'lib64').unlink(missing_ok=True)
                (panel/'lib64').symlink_to('lib', target_is_directory=True)
                binary = panel/'bin/lswsgi'
                self.executable(binary, '#!/bin/sh\n# original binary\n')
                result = self.run_shell(code, CyberPanel_Python=creator,
                    FAKE_INTERPRETER=self.system_runtime, **{'FAIL_'+stage: 1})
                self.assertEqual(stage == 'SUCCESS', result.returncode == 0, result.stderr)
                if stage != 'SUCCESS':
                    self.assertIn(b'original binary', binary.read_bytes())
                    self.assertEqual(b'old dependency', (panel/'lib/dependency').read_bytes())
                    self.assertEqual(b'old configuration', (panel/'pyvenv.cfg').read_bytes())
                    self.assertEqual('lib', os.readlink(panel/'lib64'))
                else:
                    self.assertNotIn(b'original binary', binary.read_bytes())
                    self.assertEqual(b'new dependency', (panel/'lib/dependency').read_bytes())
                self.assertEqual([], list(panel.glob('.runtime-backup.*')))

    def test_snapshot_failure_aborts_before_existing_runtime_is_deleted(self):
        main = self.function('Main_Upgrade')
        block = main[main.index('# Snapshot before cleanup;'):main.index('# Preserve an existing Python 3 environment.')]
        block = block.replace('/usr/local/CyberCP', str(self.runtime.parent.parent))
        original = self.runtime.read_bytes()
        result = self.run_shell('Backup_Panel_Runtime() { return 1; }\nMain_Upgrade() {\n'
                                + block + '\nreturn 99\n}\nMain_Upgrade')
        self.assertEqual(1, result.returncode)
        self.assertEqual(original, self.runtime.read_bytes())
        self.assertEqual([], list(self.runtime.parent.parent.glob('.runtime-backup.*')))

    def test_main_runtime_failures_survive_later_successful_repair_steps(self):
        main=self.function('Main_Upgrade')
        start=main.index('echo -e "[$(date',main.index('rm -f /usr/local/requirments.txt'))
        tail=main[start:]
        tail=tail.replace('/usr/local/CyberCP/bin/python',str(self.runtime)).replace('/usr/local/CyberCP/bin/lswsgi',str(self.root/'lswsgi')).replace('/usr/local/requirments.txt',str(self.requirements))
        self.executable(self.root/'lswsgi','#!/bin/sh\nexit 0\n')
        for stage in ('DOWNLOAD','INSTALL','BUILD','VALIDATE'):
            with self.subTest(stage=stage):
                code='''
Download_Requirement() { return "${FAIL_DOWNLOAD:-0}"; }
Install_Panel_Runtime_Requirements() { return "${FAIL_INSTALL:-0}"; }
Build_Panel_LSWSGI() { return "${FAIL_BUILD:-0}"; }
Validate_Python_Requirements() { return "${FAIL_VALIDATE:-0}"; }
Restore_Panel_Runtime() { :; }
Main_Upgrade() {
local runtime_failed=0 runtime_backup=''
'''+tail+'\nUPGRADE_FAILED=0\nMain_Upgrade\n'
                result=self.run_shell(code,**{'FAIL_'+stage:1})
                self.assertNotEqual(0,result.returncode)
                self.assertNotIn('All components successfully installed',result.stdout)

    def test_failure_banner_cannot_claim_success_even_when_panel_answers(self):
        banner=self.function('Post_Install_Display_Final_Info')
        bind=self.root/'bind.conf';bind.write_text('8090\n')
        banner=banner.replace('/usr/local/lscp/conf/bind.conf',str(bind)).replace('/root/cyberpanel_upgrade_tmp',str(self.root/'unused-upgrade-temp'))
        for failed,http in ((1,200),(0,500)):
            with self.subTest(failed=failed,http=http):
                result=self.run_shell(banner+'\nUPGRADE_FAILED=%s\nPost_Install_Display_Final_Info\n'%failed,FAKE_HTTP_CODE=http)
                self.assertNotEqual(0,result.returncode)
                self.assertNotIn('CyberPanel Upgraded',result.stdout)
                self.assertNotIn('runtime was restored',result.stdout)

    def test_main_callers_preserve_failed_upgrade_or_system_restart(self):
        banner=self.function('Post_Install_Display_Final_Info')
        bind=self.root/'bind.conf';bind.write_text('8090\n')
        banner=banner.replace('/usr/local/lscp/conf/bind.conf',str(bind)).replace('/root/cyberpanel_upgrade_tmp',str(self.root/'unused-upgrade-temp'))
        tail=SOURCE[SOURCE.rindex('\nif ! Main_Upgrade; then'):]
        for main,system,csf in ((1,0,0),(0,1,0),(0,0,1),(0,0,0)):
            with self.subTest(main=main,system=system,csf=csf):
                code=banner+'''
Main_Upgrade() { return "$FAKE_MAIN_EXIT"; }
Post_Upgrade_System_Tweak() { return "$FAKE_SYSTEM_EXIT"; }
Restart_Web_Terminal() { :; }
Verify_Upgrade_Services() { return 0; }
Verify_CSF_Preservation() { return "$FAKE_CSF_EXIT"; }
UPGRADE_FAILED=0
'''+tail
                result=self.run_shell(code,FAKE_MAIN_EXIT=main,FAKE_SYSTEM_EXIT=system,FAKE_CSF_EXIT=csf)
                self.assertEqual(bool(main or system or csf),result.returncode != 0)
                self.assertEqual(not bool(main or system or csf),'CyberPanel Upgraded' in result.stdout)

    def test_system_callers_reject_stale_requirements_and_preserve_failures(self):
        post=self.function('Post_Upgrade_System_Tweak')
        cache_start=post.index('mkdir -p /etc/cyberpanel\nlocal runtime_requirements_ready=0')
        cache_end=post.index('rm -f /usr/local/requirments.txt',cache_start)+len('rm -f /usr/local/requirments.txt')
        calls_start=post.index('if [[ "$Server_OS_Version" = "9" ]] || [[ "$Server_OS_Version" = "10" ]] || [[ "$Server_OS_Version" = "18" ]]')
        calls_end=post.index('# Keep private data from retired',calls_start)
        selected=post[cache_start:cache_end]+'\n'+post[calls_start:calls_end]
        cache_directory=self.root/'configuration'
        cache_directory.mkdir()
        cached=cache_directory/'cyberpanel-requirments-runtime.txt'
        python_environment=self.root/'pythonenv.conf'
        python_environment.write_text('PYTHONHOME=/usr\n')
        selected=selected.replace('/etc/cyberpanel',str(cache_directory)).replace('/usr/local/requirments.txt',str(self.requirements)).replace('/usr/local/lscp/conf/pythonenv.conf',str(python_environment))
        for scenario in ({'missing_current':True}, {'FAKE_SYSTEM_EXIT':12},
                         {'FAKE_ENVIRONMENT_EXIT':13},
                         {'Server_OS_Version':'26','FAKE_VALIDATE_EXIT':1,'FAKE_SYSTEM_EXIT':14}, {}):
            with self.subTest(scenario=scenario):
                cached.write_text('Django==3.1.3\n')
                self.trace.write_text('')
                if scenario.get('missing_current'):
                    self.requirements.unlink(missing_ok=True)
                else:
                    self.requirements.write_text('Django==4.2.14\n')
                code='''
Configure_LSCPD_Python_Environment() { return "${FAKE_ENVIRONMENT_EXIT:-0}"; }
Install_CyberCP_Runtime_Python_Requirements() {
  printf 'system-helper-called\n' >> "$AUDIT_TRACE"
  return "${FAKE_SYSTEM_EXIT:-0}"
}
Validate_Python_Requirements() { return "${FAKE_VALIDATE_EXIT:-0}"; }
Check_System_Runtime() {
'''+selected+'\n[[ "$UPGRADE_FAILED" -eq 0 ]]\n}\nUPGRADE_FAILED=0\nCheck_System_Runtime\n'
                overrides=dict(scenario)
                overrides.pop('missing_current',None)
                overrides.setdefault('Server_OS_Version','24')
                result=self.run_shell(code,**overrides)
                self.assertEqual(bool(scenario),result.returncode != 0)
                if scenario.get('missing_current'):
                    self.assertNotIn('system-helper-called',self.trace.read_text())
                    self.assertEqual('Django==3.1.3\n',cached.read_text())
                else:
                    self.assertEqual('Django==4.2.14\n',cached.read_text())

    # requirments-old.txt (AlmaLinux 8, Ubuntu 20) pins Google client libraries
    # that import pkg_resources, which setuptools 81 removed. On a Python 3.9+
    # panel the bootstrap before the requirements installed setuptools 82 and the
    # panel then answered 500 (germany, 9 Dec 2026). The bootstrap takes the
    # file's own setuptools requirement.
    def setuptools_spec(self, path):
        result = self.run_shell('Requirements_Setuptools ' + shlex.quote(str(path)))
        self.assertEqual(0, result.returncode, result.stderr)
        return result.stdout.strip()

    def test_setuptools_requirement_is_read_from_the_requirements_file(self):
        for text, expected in (
                ('Django==3.1.3\nsetuptools<81\n', 'setuptools<81'),
                ('Django==3.1.3\nsetuptools<81   # pkg_resources\n', 'setuptools<81'),
                ('Django==3.1.3\n  setuptools >=40, <81\n', 'setuptools >=40, <81'),
                ('Django==4.2.14\n', 'setuptools'),
                ('Django==4.2.14\n# setuptools<81\n', 'setuptools'),
                ('Django==4.2.14\nsetuptools\n', 'setuptools'),
                ('Django==4.2.14\nsetuptools-scm==8.0\n', 'setuptools'),
                ('Django==4.2.14\nsetuptools<81; python_version < "3.12"\n', 'setuptools')):
            with self.subTest(text=text):
                self.requirements.write_text(text)
                self.assertEqual(expected, self.setuptools_spec(self.requirements))
        self.assertEqual('setuptools', self.setuptools_spec(self.root / 'missing.txt'))

    def test_release_requirement_files_state_their_setuptools(self):
        self.assertEqual('setuptools<81', self.setuptools_spec(ROOT / 'requirments-old.txt'))
        self.assertEqual('setuptools', self.setuptools_spec(ROOT / 'requirments.txt'))

    def test_panel_bootstrap_keeps_the_requirements_setuptools(self):
        self.requirements.write_text('Django==3.1.3\ngoogle-api-python-client==1.12.5\nsetuptools<81\n')
        result = self.install_panel_with_helper(FAKE_DJANGO='3.1.3')
        self.assertEqual(0, result.returncode, result.stdout + result.stderr)
        trace = self.trace.read_text().splitlines()
        bootstrap = [line for line in trace if 'install --upgrade' in line]
        self.assertEqual(1, len(bootstrap), trace)
        self.assertIn('|-m pip install --upgrade pip setuptools<81 wheel packaging|', bootstrap[0])

    def test_system_runtime_bootstrap_keeps_the_requirements_setuptools(self):
        self.requirements.write_text('Django==3.1.3\nsetuptools<81\n')
        result = self.run_shell(
            'compgen() { return 1; }; Install_CyberCP_Runtime_Python_Requirements '
            + shlex.quote(str(self.requirements)), FAKE_DJANGO='3.1.3')
        self.assertEqual(0, result.returncode, result.stdout + result.stderr)
        self.assertIn('|-m pip install --upgrade pip setuptools<81 wheel packaging|', self.trace.read_text())
        self.trace.write_text('')
        result = self.run_shell(
            'compgen() { return 0; }; Install_CyberCP_Runtime_Python_Requirements '
            + shlex.quote(str(self.requirements)), FAKE_DJANGO='3.1.3')
        self.assertEqual(0, result.returncode, result.stdout + result.stderr)
        self.assertIn('install --upgrade --ignore-installed setuptools<81 wheel packaging --break-system-packages',
                      self.trace.read_text())

    def test_upgrade_environment_bootstrap_reads_the_requirements_first(self):
        download = SOURCE.index('\nDownload_Requirement || exit 1\n')
        bootstrap = SOURCE.index('/usr/local/CyberPanel/bin/python -m pip install --upgrade pip '
                                 '"$(Requirements_Setuptools /usr/local/requirments.txt)" wheel packaging')
        self.assertLess(download, bootstrap)
        self.assertNotIn('pip install --upgrade pip setuptools wheel packaging', SOURCE)


if __name__ == '__main__':
    unittest.main()
