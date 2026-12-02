"""The upgrade stops before any change when its Django would refuse the panel's database server.

Both entry points are covered: cyberpanel_upgrade.sh (command-line upgrade) and
Upgrade.checkDatabaseServerForDjango in plogical/upgrade.py (upgrades from the
panel and automatic updates). Runs on Python 3.6 and later, without a database.
"""
import ast
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import types
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
UPGRADE_SOURCE = (ROOT / 'plogical' / 'upgrade.py').read_text(encoding='utf-8')
SHELL_SOURCE = (ROOT / 'cyberpanel_upgrade.sh').read_text(encoding='utf-8')
PARSED = ast.parse(UPGRADE_SOURCE)

# Importing upgrade.py starts database code; run only the parts under test.
gate = types.ModuleType('database_version_gate_under_test')
gate.__dict__.update(re=re, subprocess=subprocess, sys=sys)
exec(compile(ast.Module(body=[node for node in PARSED.body
                              if (isinstance(node, ast.FunctionDef) and node.name in
                                  ('release_django_database_needs', 'database_server_refusal'))
                              or (isinstance(node, ast.ClassDef) and node.name == 'DatabaseServerRefused')],
                        type_ignores=[]), 'upgrade.py', 'exec'), gate.__dict__)

# SELECT VERSION() answers, and whether the Django 5.2 of this release accepts them.
VERSIONS = (
    ('10.11.16-MariaDB-ubu2404-log', True), ('11.8.2-MariaDB-1 from Ubuntu', True),
    ('10.6.18-MariaDB-cll-lve', True), ('10.5.0-MariaDB', True), ('10.4.34-MariaDB', False),
    ('10.3.39-MariaDB-0ubuntu0.20.04.2', False), ('8.0.11', True), ('8.4.3', True),
    ('8.0.36-28', True), ('8.0.10', False), ('5.7.44-log', False),
)
NEEDS_52 = {'MariaDB': (10, 5), 'MySQL': (8, 0, 11)}


def django_pins():
    """{python_version marker: Django version} from the release's requirments.txt."""
    pins = {}
    for line in (ROOT / 'requirments.txt').read_text(encoding='utf-8').splitlines():
        match = re.match(r'Django==([^\s;]+)\s*;\s*(.+)$', line.split('#', 1)[0].strip())
        if match:
            pins[match.group(2).strip()] = match.group(1)
    return pins


class DecisionTests(unittest.TestCase):
    def test_only_servers_that_get_django_52_are_checked(self):
        for version_id, python, checked in (
                ('22.04', (3, 10), True), ('24.04', (3, 12), True), ('26.04', (3, 12), True),
                ('10.0', (3, 12), True), ('10.1', (3, 12), True),
                ('9.4', (3, 9), False), ('22.03', (3, 9), False),   # EL 9, openEuler 22.03: Django 4.2
                ('8.10', (3, 6), False), ('20.04', (3, 8), False), ('18.04', (3, 6), False),
                ('7', (3, 6), False), ('8.10', (3, 12), False)):     # requirments-old.txt systems
            with self.subTest(version_id=version_id, python=python):
                needs = gate.release_django_database_needs(version_id, python)
                self.assertEqual(NEEDS_52 if checked else None, needs)

    def test_the_rule_matches_the_release_requirements(self):
        pins = django_pins()
        self.assertEqual({'python_version >= "3.10"', 'python_version < "3.10"'}, set(pins))
        # Change release_django_database_needs (and cyberpanel_upgrade.sh) with these pins.
        self.assertTrue(pins['python_version >= "3.10"'].startswith('5.2.'))
        self.assertTrue(pins['python_version < "3.10"'].startswith('4.2.'))

    def test_the_minimums_are_those_of_django_52(self):
        try:
            import django
            from django.db.backends.mysql.features import DatabaseFeatures
        except Exception:
            self.skipTest('Django is not installed with its MySQL backend')
        if django.VERSION[:2] != (5, 2):
            self.skipTest('Django %s is not the release pin' % django.get_version())
        for mariadb, name in ((True, 'MariaDB'), (False, 'MySQL')):
            features = DatabaseFeatures(types.SimpleNamespace(mysql_is_mariadb=mariadb))
            self.assertEqual(tuple(features.minimum_database_version), NEEDS_52[name])

    def test_versions(self):
        for text, accepted in VERSIONS:
            with self.subTest(text=text):
                refusal = gate.database_server_refusal(text, NEEDS_52)
                if accepted:
                    self.assertIsNone(refusal)
                else:
                    self.assertIn('Upgrade stopped before any change', refusal)
                    self.assertIn(re.match(r'[\d.]+', text).group(0).rstrip('.'), refusal)
                    self.assertIn('MariaDB' if 'MariaDB' in text else 'MySQL', refusal)
        with self.assertRaises(ValueError):
            gate.database_server_refusal('unknown', NEEDS_52)


class Fakes(unittest.TestCase):
    """A Python with a fake MySQLdb that answers FAKE_DB_VERSION or raises FAKE_DB_ERROR."""

    def setUp(self):
        self.root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, str(self.root))
        self.trace = self.root / 'connect.trace'
        self.fake = self.root / 'fakedb'
        self.fake.mkdir()
        (self.fake / 'MySQLdb.py').write_text(
            'import json, os\n'
            'class Cursor:\n'
            '    def execute(self, sql):\n'
            '        assert sql == "SELECT VERSION()", sql\n'
            '    def fetchone(self):\n'
            '        return (os.environ["FAKE_DB_VERSION"],)\n'
            'class Connection:\n'
            '    def cursor(self):\n'
            '        return Cursor()\n'
            '    def close(self):\n'
            '        pass\n'
            'def connect(**options):\n'
            '    with open(os.environ["FAKE_DB_TRACE"], "a") as trace:\n'
            '        trace.write(json.dumps({k: v for k, v in options.items() if k != "passwd"}, sort_keys=True) + "\\n")\n'
            '    if os.environ.get("FAKE_DB_ERROR"):\n'
            '        raise RuntimeError(os.environ["FAKE_DB_ERROR"])\n'
            '    return Connection()\n')
        self.nodb = self.root / 'nodb'
        self.nodb.mkdir()
        (self.nodb / 'MySQLdb.py').write_text('raise ImportError("no client")\n')
        self.password = self.root / 'mysqlPassword'
        self.password.write_text('local-root-password\n')

    def interpreter(self, name, path, version='3 12'):
        """A python3 that finds the fake MySQLdb in `path` and reports `version` when asked."""
        script = self.root / name
        script.write_text('#!/bin/sh\n'
                          'case "$*" in *"sys.version_info[0] * 1000"*) echo "%s"; exit 0 ;; esac\n'
                          'PYTHONPATH=%s exec %s "$@"\n'
                          % (int(version.split()[0]) * 1000 + int(version.split()[1]), path, sys.executable))
        script.chmod(0o755)
        return script

    def environment(self, **values):
        environment = dict(os.environ, FAKE_DB_TRACE=str(self.trace))
        environment.pop('FAKE_DB_ERROR', None)
        environment.update({key: str(value) for key, value in values.items()})
        return environment


class CommandLineTests(Fakes):
    def shell(self, server_os_version, runtime, panel=None, upgrade_venv=None, **environment):
        definitions = ''
        for name in ('Release_Requirements_Name', 'Check_Database_For_Django'):
            start = SHELL_SOURCE.index(name + '() {')
            definitions += SHELL_SOURCE[start:SHELL_SOURCE.index('\n}\n', start) + 3]
        definitions = (definitions.replace('/usr/local/CyberCP/bin/python', str(panel or self.root / 'absent-panel'))
                       .replace('/usr/local/CyberPanel/bin/python', str(upgrade_venv or self.root / 'absent-venv'))
                       .replace('/etc/cyberpanel/mysqlPassword', str(self.password)))
        self.assertNotIn('/usr/local/Cyber', definitions)
        code = definitions + '\nServer_OS_Version=%s\nCyberPanel_Python=%s\nCheck_Database_For_Django\n' % (
            server_os_version, runtime)
        return subprocess.run(['/bin/bash', '-c', code], env=self.environment(**environment),
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE, universal_newlines=True, timeout=60)

    def test_systems_that_keep_their_django_are_not_checked(self):
        for server_os_version, version in (('8', '3 6'), ('20', '3 8'), ('9', '3 9'), ('22', '3 9')):
            with self.subTest(server_os_version=server_os_version):
                runtime = self.interpreter('runtime', self.fake, version)
                result = self.shell(server_os_version, runtime, panel=runtime, FAKE_DB_VERSION='10.3.0-MariaDB')
                self.assertEqual(0, result.returncode, result.stderr)
                self.assertFalse(self.trace.exists())

    def test_versions_match_the_python_rule(self):
        runtime = self.interpreter('runtime', self.fake)
        for text, accepted in VERSIONS:
            with self.subTest(text=text):
                result = self.shell('24', runtime, panel=runtime, FAKE_DB_VERSION=text)
                self.assertEqual(0 if accepted else 1, result.returncode, result.stdout + result.stderr)
                self.assertEqual(accepted, gate.database_server_refusal(text, NEEDS_52) is None)
                if not accepted:
                    self.assertIn('Upgrade stopped before any change', result.stderr)
                    self.assertIn('keeps its current CyberPanel version', result.stderr)

    def test_unreadable_version_stops_the_upgrade(self):
        runtime = self.interpreter('runtime', self.fake)
        result = self.shell('22', runtime, panel=runtime, FAKE_DB_ERROR="(2002, \"Can't connect\")")
        self.assertEqual(1, result.returncode)
        self.assertIn('could not be read', result.stderr)
        self.assertIn("Can't connect", result.stderr)
        result = self.shell('22', runtime, panel=runtime, FAKE_DB_VERSION='garbage')
        self.assertEqual(1, result.returncode)
        self.assertIn('could not be read', result.stderr)

    def test_the_next_interpreter_is_tried_without_mysqldb_and_none_left_stops(self):
        runtime = self.interpreter('runtime', self.fake)
        without = self.interpreter('without', self.nodb)
        result = self.shell('26', runtime, panel=without, upgrade_venv=runtime, FAKE_DB_VERSION='11.8.2-MariaDB')
        self.assertEqual(0, result.returncode, result.stderr)
        self.assertIn('accepted', result.stdout)
        result = self.shell('26', without, panel=without, upgrade_venv=without, FAKE_DB_VERSION='11.8.2-MariaDB')
        self.assertEqual(1, result.returncode)
        self.assertIn('no Python with the MySQL client module', result.stderr)

    def test_remote_mysql_uses_the_administrative_connection(self):
        self.password.write_text(json.dumps({'mysqlhost': 'db.example.test', 'mysqlport': '3307',
                                             'mysqluser': 'admin', 'mysqlpassword': 'secret'}))
        runtime = self.interpreter('runtime', self.fake)
        result = self.shell('10', runtime, panel=runtime, FAKE_DB_VERSION='8.0.40')
        self.assertEqual(0, result.returncode, result.stderr)
        options = json.loads(self.trace.read_text().splitlines()[-1])
        self.assertEqual(('db.example.test', 3307, 'admin'), (options['host'], options['port'], options['user']))
        self.assertNotIn('secret', self.trace.read_text())

    def test_an_interpreter_that_cannot_say_its_version_stops(self):
        silent = self.root / 'silent'
        silent.write_text('#!/bin/sh\nexit 1\n')
        silent.chmod(0o755)
        result = self.shell('22', silent)
        self.assertEqual(1, result.returncode)
        self.assertIn('did not report its version', result.stderr)

    def test_the_check_runs_before_any_change(self):
        main = SHELL_SOURCE[SHELL_SOURCE.index('\nCheck_Root\n'):]
        order = [name for name in ('Check_OS', 'Check_Database_For_Django || exit 69', 'Check_Provider',
                                   'Check_Argument "$@"', 'Pre_Upgrade_Setup_Repository',
                                   'Pre_Upgrade_Required_Components', 'if ! Main_Upgrade')]
        positions = [main.index('\n' + name) for name in order]
        self.assertEqual(sorted(positions), positions)


class PanelUpgradeTests(Fakes):
    def setUp(self):
        super().setUp()
        method = next(node for node in next(node for node in PARSED.body
                                            if isinstance(node, ast.ClassDef) and node.name == 'Upgrade').body
                      if isinstance(node, ast.FunctionDef) and node.name == 'checkDatabaseServerForDjango')
        method.decorator_list = []
        namespace = dict(gate.__dict__)
        exec(compile(ast.Module(body=[method], type_ignores=[]), 'upgrade.py', 'exec'), namespace)
        self.messages = []
        self.connection_answer = None
        self.upgrade = types.SimpleNamespace(stdOut=lambda message, do_exit=0: self.messages.append(message),
                                             setupConnection=lambda db=None: self.connection_answer())
        namespace['Upgrade'] = self.upgrade
        self.check = namespace['checkDatabaseServerForDjango']
        self.release = self.root / 'os-release'

    def answer(self, version=None, error=None):
        trace = []

        class Cursor:
            def execute(self, sql):
                trace.append(sql)
                if error:
                    raise RuntimeError(error)

            def fetchone(self):
                return (version,)

        class Connection:
            def close(self):
                trace.append('closed')
        self.connection_answer = lambda: (Connection(), Cursor())
        return trace

    def run_check(self, version_id, python_version):
        self.release.write_text('NAME="X"\nVERSION_ID="%s"\n' % version_id)
        python = self.interpreter('panel', self.fake, python_version)
        # The real panel interpreter is asked with -I; this fake answers any version question.
        python.write_text('#!/bin/sh\necho "%s"\n' % python_version)
        return self.check(os_release=str(self.release), python=str(python))

    def test_servers_that_keep_their_django_never_connect(self):
        self.connection_answer = lambda: self.fail('connected')
        for version_id, python_version in (('9.4', '3 9'), ('8.10', '3 6'), ('20.04', '3 8')):
            self.assertIsNone(self.run_check(version_id, python_version))

    def test_versions_match_the_command_line_rule(self):
        for text, accepted in VERSIONS:
            with self.subTest(text=text):
                trace = self.answer(text)
                if accepted:
                    self.assertEqual(text, self.run_check('22.04', '3 10'))
                else:
                    with self.assertRaises(gate.DatabaseServerRefused) as caught:
                        self.run_check('24.04', '3 12')
                    self.assertIn('Upgrade stopped before any change', str(caught.exception))
                self.assertEqual(['SELECT VERSION()', 'closed'], trace)

    def test_unreadable_version_stops_the_upgrade(self):
        self.connection_answer = lambda: (0, 0)
        with self.assertRaisesRegex(gate.DatabaseServerRefused, 'could not be read .no connection'):
            self.run_check('10.0', '3 12')
        self.answer(error='(1045, "Access denied")')
        with self.assertRaisesRegex(gate.DatabaseServerRefused, 'could not be read .*Access denied'):
            self.run_check('26.04', '3 12')
        self.answer('garbage')
        with self.assertRaisesRegex(gate.DatabaseServerRefused, 'could not be read'):
            self.run_check('26.04', '3 12')

    def test_it_is_the_first_step_of_a_panel_upgrade(self):
        upgrade = next(node for node in next(node for node in PARSED.body
                                             if isinstance(node, ast.ClassDef) and node.name == 'Upgrade').body
                       if isinstance(node, ast.FunctionDef) and node.name == 'upgrade')
        calls = sorted((node.lineno, getattr(node.func, 'attr', None) or getattr(node.func, 'id', None))
                       for node in ast.walk(upgrade) if isinstance(node, ast.Call))
        names = [name for _, name in calls]
        first = names.index('checkDatabaseServerForDjango')
        for later in ('restoreLegacySuspensionPage', 'installCustomOLSBinaries', 'downloadAndUpgrade',
                      'install_requirements'):
            self.assertLess(first, names.index(later), later)
        # Only for upgrades from the panel; the command line checked before its own changes.
        guarded = next(node for node in upgrade.body if isinstance(node, ast.If)
                       and 'checkDatabaseServerForDjango' in ast.dump(node))
        self.assertIn('SoftUpgrade', ast.dump(guarded.test))

    def test_a_refusal_ends_the_upgrader_with_its_message(self):
        main = next(node for node in PARSED.body if isinstance(node, ast.FunctionDef) and node.name == 'main')
        handler = next(node for node in ast.walk(main) if isinstance(node, ast.ExceptHandler)
                       and getattr(node.type, 'id', None) == 'DatabaseServerRefused')
        self.assertIn('69', ast.dump(handler))


if __name__ == '__main__':
    unittest.main()
