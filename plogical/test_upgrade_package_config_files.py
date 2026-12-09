"""Package commands of an upgrade keep configuration files the administrator changed.

Our shared-eu server, 9 Dec 2026 (Ubuntu 24.04): the terminal upgrade's
`apt install ... libmariadb-dev` pulled a waiting MariaDB update; dpkg asked about
/etc/mysql/mariadb.conf.d/50-server.cnf (every CyberPanel install changes it), the
question failed without a terminal ("end of file on stdin at conffile prompt") and
MariaDB, already stopped by the package, stayed stopped with mariadb-server left
unconfigured. Both entry points are covered: cyberpanel_upgrade.sh and the Python
upgrader's main() (upgrades from the panel page and automatic updates). The terminal
upgrade also configures database packages an earlier run left that way, before its
checks need the database; no other package.

Runs on Python 3.6 and later; nothing outside a temporary directory is changed.
"""
import ast
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import types
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
SHELL_SOURCE = (ROOT / 'cyberpanel_upgrade.sh').read_text(encoding='utf-8')
UPGRADE_SOURCE = (ROOT / 'plogical' / 'upgrade.py').read_text(encoding='utf-8')
CONFIG = '/etc/cyberpanel/upgrade-apt.conf'
EXPECTED = ('// Read only by the CyberPanel upgrade (APT_CONFIG): keep changed configuration files.\n'
            'Dpkg::Options { "--force-confdef"; "--force-confold"; };\n')

# Importing upgrade.py starts database code; run only the function under test.
upgrader = types.ModuleType('package_config_under_test')
upgrader.__dict__.update(os=os, shutil=shutil, sys=sys)
exec(compile(ast.Module(body=[node for node in ast.parse(UPGRADE_SOURCE).body
                              if isinstance(node, ast.FunctionDef)
                              and node.name == 'keep_changed_package_config_files'],
                        type_ignores=[]), 'upgrade.py', 'exec'), upgrader.__dict__)


def shell_function(name):
    start = SHELL_SOURCE.index(name + '() {')
    return SHELL_SOURCE[start:SHELL_SOURCE.index('\n}\n', start) + 3]


class ShellEntryTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.bin = self.root / 'bin'
        self.bin.mkdir()
        self.config = self.root / 'upgrade-apt.conf'
        self.trace = self.root / 'dpkg-trace'
        self.stub('apt-get', 'exit 0\n')
        # dpkg-query prints the package states; dpkg records its arguments and whether stdin is a terminal.
        self.stub('dpkg-query', 'printf "%b" "$STATES"\n')
        self.stub('dpkg', 'printf "%s|tty=%s\\n" "$*" "$( [ -t 0 ] && echo yes || echo no )" >> "$TRACE"\n'
                          'exit "${CONFIGURE_EXIT:-0}"\n')

    def stub(self, name, body):
        path = self.bin / name
        path.write_text('#!/bin/sh\n' + body)
        path.chmod(0o755)

    def run_shell(self, after='', **env):
        function = shell_function('Keep_Changed_Package_Config_Files').replace(CONFIG, str(self.config))
        environment = {key: value for key, value in os.environ.items() if key != 'APT_CONFIG'}
        environment.update(PATH=str(self.bin) + ':/usr/bin:/bin', TRACE=str(self.trace),
                           STATES='ii  libc6\\nii  mariadb-server\\n')
        environment.update(env)
        return subprocess.run(['/bin/bash', '-c', function + '\nKeep_Changed_Package_Config_Files\n'
                               'echo "APT_CONFIG=${APT_CONFIG:-}"\n' + after],
                              env=environment, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                              universal_newlines=True, timeout=10)

    def test_every_later_package_command_keeps_changed_files(self):
        result = self.run_shell()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.config.read_text(encoding='utf-8'), EXPECTED)
        self.assertIn('APT_CONFIG=%s\n' % self.config, result.stdout)
        self.assertFalse(self.trace.exists())  # nothing pending: dpkg is not run

    def test_database_packages_an_earlier_run_left_unconfigured_are_configured_without_questions(self):
        # As dpkg left shared-eu, plus the other states a package can wait in.
        states = ('ii  libc6\\niU  mariadb-server\\niF  mariadb-client\\niW  libmariadb3\\n'
                  'it  mysql-common\\nii  mariadb-server-core\\n')
        result = self.run_shell(STATES=states)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('mariadb-server mariadb-client libmariadb3 mysql-common', result.stdout)
        self.assertEqual(self.trace.read_text(), '--force-confdef --force-confold --configure mariadb-server '
                                                 'mariadb-client libmariadb3 mysql-common|tty=no\n')

    def test_other_unfinished_packages_are_left_to_the_upgrades_package_steps(self):
        # OpenLiteSpeed's package scripts would restart it before the upgrade's own checks and package hold.
        result = self.run_shell(STATES='iU  openlitespeed\\niF  php8.3-cli\\nii  mariadb-server\\n')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(self.trace.exists())

    def test_a_failure_to_configure_is_reported_and_the_upgrade_goes_on(self):
        result = self.run_shell(after='echo continued', STATES='iU  mariadb-server\\n', CONFIGURE_EXIT='1')
        self.assertEqual(result.returncode, 0)
        self.assertIn('dpkg could not configure them', result.stderr)
        self.assertIn('continued', result.stdout)

    def test_an_administrators_own_apt_config_is_left_alone(self):
        result = self.run_shell(APT_CONFIG='/etc/apt/own.conf')
        self.assertIn('APT_CONFIG=/etc/apt/own.conf\n', result.stdout)
        self.assertFalse(self.config.exists())

    def test_nothing_happens_where_there_is_no_apt(self):
        (self.bin / 'apt-get').unlink()
        bare = dict(PATH=str(self.bin))  # no /usr/bin: a host with apt must not leak in
        result = subprocess.run(['/bin/bash', '-c', shell_function('Keep_Changed_Package_Config_Files')
                                 .replace(CONFIG, str(self.config)) + '\nKeep_Changed_Package_Config_Files\n'
                                 'echo "APT_CONFIG=${APT_CONFIG:-}"'],
                                env=bare, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                universal_newlines=True, timeout=10)
        self.assertEqual(result.stdout, 'APT_CONFIG=\n')
        self.assertFalse(self.config.exists())

    def test_it_runs_before_the_service_snapshot_and_every_package_step(self):
        calls = SHELL_SOURCE[SHELL_SOURCE.index('\nCheck_Root\n'):]
        order = [calls.index(name) for name in ('Keep_Changed_Package_Config_Files', 'Check_Upgrade_Services',
                                                'Check_Database_For_Django', 'Pre_Upgrade_Setup_Repository',
                                                'Main_Upgrade')]
        self.assertEqual(order, sorted(order))


class PythonEntryTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.config = str(Path(temporary.name) / 'upgrade-apt.conf')
        environment = patch.dict(os.environ)
        environment.start()
        self.addCleanup(environment.stop)
        os.environ.pop('APT_CONFIG', None)

    def test_the_page_and_automatic_updates_keep_changed_files_too(self):
        with patch.object(upgrader.shutil, 'which', side_effect=lambda name: '/usr/bin/' + name):
            upgrader.keep_changed_package_config_files(self.config)
        self.assertEqual(Path(self.config).read_text(encoding='utf-8'), EXPECTED)
        self.assertEqual(os.environ['APT_CONFIG'], self.config)

    def test_a_setting_from_the_terminal_upgrade_or_the_administrator_is_kept(self):
        os.environ['APT_CONFIG'] = '/etc/apt/own.conf'
        with patch.object(upgrader.shutil, 'which', side_effect=lambda name: '/usr/bin/' + name):
            upgrader.keep_changed_package_config_files(self.config)
        self.assertEqual(os.environ['APT_CONFIG'], '/etc/apt/own.conf')
        self.assertFalse(os.path.exists(self.config))

    def test_nothing_happens_where_there_is_no_apt(self):
        with patch.object(upgrader.shutil, 'which', return_value=None):
            upgrader.keep_changed_package_config_files(self.config)
        self.assertNotIn('APT_CONFIG', os.environ)
        self.assertFalse(os.path.exists(self.config))

    def test_main_sets_it_up_before_the_upgrade_starts(self):
        source = UPGRADE_SOURCE[UPGRADE_SOURCE.index('\ndef main():'):]
        self.assertLess(source.index('keep_changed_package_config_files()'), source.index('Upgrade.upgrade('))


@unittest.skipUnless(shutil.which('apt-config'), 'needs apt (Debian or Ubuntu)')
class RealAptTests(unittest.TestCase):
    def test_apt_reads_the_options_from_the_file(self):
        with tempfile.TemporaryDirectory() as directory:
            config = Path(directory) / 'upgrade-apt.conf'
            config.write_text(EXPECTED, encoding='utf-8')
            dump = subprocess.run(['apt-config', 'dump'], env=dict(os.environ, APT_CONFIG=str(config)),
                                  stdout=subprocess.PIPE, universal_newlines=True, timeout=30).stdout
        options = [line for line in dump.splitlines() if line.lower().startswith('dpkg::options::')]
        self.assertIn('"--force-confdef";', ' '.join(options))
        self.assertIn('"--force-confold";', ' '.join(options))


if __name__ == '__main__':
    unittest.main()
