import ast
import os
import pathlib
import shlex
import stat
import tempfile
import types
import unittest
from unittest import mock

from plogical.imunify_integration import (
    CLSCRIPT_OPTIONS,
    IMUNIFY_360_UI,
    IMUNIFY_AV_UI,
    build_deploy_commands,
    build_install_worker_command,
    build_imunify360_integration_conf,
    build_imunifyav_integration_conf,
    chmod_imunify_execute_files,
    detect_imunify_product,
    ensure_install_status_file,
    ensure_clscripts_executable,
    imunifyav_reinstall_refusal,
    installed_imunify_product,
    integration_conf_needs_repair,
    package_installed,
    panel_wrote_integration_conf,
    read_install_status,
    repair_integration_conf,
    run_deploy_commands,
    write_imunifyav_integration_conf,
)


class ImunifyIntegrationTests(unittest.TestCase):

    def test_install_status_handles_utf8_and_invalid_vendor_bytes_under_ascii_locale(self):
        real_open = open

        def ascii_default(path, mode='r', *args, **kwargs):
            # Reproduce Python's default text decoding in an ASCII service locale.
            if 'b' not in mode:
                kwargs.setdefault('encoding', 'ascii')
            return real_open(path, mode, *args, **kwargs)

        with tempfile.TemporaryDirectory() as directory:
            path = pathlib.Path(directory) / 'status.log'
            path.write_bytes('Installation café '.encode('utf-8') + b'\xff [200]\n')
            with mock.patch('builtins.open', side_effect=ascii_default):
                output = read_install_status(str(path))
            self.assertIn('café', output)
            self.assertIn('\ufffd', output)
            self.assertIn('[200]', output)

    def test_cagefs_prefers_cyberpanel_modules_over_system_packages(self):
        cagefs_source = (
            pathlib.Path(__file__).parents[1] / 'CLManager' / 'CageFS.py'
        ).read_text(encoding='utf-8')
        path_setup = "sys.path.insert(0, '/usr/local/CyberCP')"
        self.assertIn(path_setup, cagefs_source)
        self.assertLess(cagefs_source.index(path_setup), cagefs_source.index('django.setup()'))

    def test_detects_ui_path_independent_of_equals_spacing(self):
        for separator in ('=', '= ', ' =', ' = '):
            av_config = '[paths]\nui_path%s%s\n' % (separator, IMUNIFY_AV_UI)
            full_config = '[paths]\nui_path%s%s\n' % (separator, IMUNIFY_360_UI)
            self.assertEqual('av', detect_imunify_product(av_config))
            self.assertEqual('360', detect_imunify_product(full_config))

    def test_detection_only_uses_the_ui_path_setting(self):
        config = '[paths]\nui_path = /srv/security\n# old imunifyav path\n'
        self.assertIsNone(detect_imunify_product(config))

    def test_generated_configs_include_required_panel_integrations(self):
        for config in (
            build_imunifyav_integration_conf(),
            build_imunify360_integration_conf(),
        ):
            self.assertIn('[integration_scripts]', config)
            self.assertIn('panel_info = /usr/local/CyberCP/CLScript/panel_info.py', config)
            self.assertIn('users = /usr/local/CyberCP/CLScript/CloudLinuxUsers.py', config)
            self.assertIn('domains = /usr/local/CyberCP/CLScript/CloudLinuxDomains.py', config)
            self.assertIn('[malware]', config)
            self.assertIn('[web_server]', config)

    def test_repair_preserves_the_detected_product(self):
        with tempfile.TemporaryDirectory() as directory:
            config_path = os.path.join(directory, 'integration.conf')
            pathlib.Path(config_path).write_text(
                '[paths]\nui_path = %s\n' % IMUNIFY_AV_UI,
                encoding='utf-8',
            )

            self.assertTrue(integration_conf_needs_repair(config_path))
            self.assertEqual('av', repair_integration_conf(config_path))
            repaired = pathlib.Path(config_path).read_text(encoding='utf-8')
            self.assertEqual('av', detect_imunify_product(repaired))
            self.assertFalse(integration_conf_needs_repair(config_path))

    def test_unknown_config_is_not_rewritten(self):
        with tempfile.TemporaryDirectory() as directory:
            config_path = os.path.join(directory, 'integration.conf')
            original = '[paths]\nui_path = /srv/security\n'
            pathlib.Path(config_path).write_text(original, encoding='utf-8')

            self.assertIsNone(repair_integration_conf(config_path))
            self.assertEqual(
                original,
                pathlib.Path(config_path).read_text(encoding='utf-8'),
            )

    def test_deploy_commands_pass_the_license_key_as_one_argument(self):
        key = 'license-key; touch /tmp/should-not-run'
        commands = build_deploy_commands('360', key=key, deploy_tmp='/tmp/imunify test')
        install_args = commands[-1]

        self.assertEqual('bash', install_args[0])
        self.assertEqual('/tmp/imunify test/i360deploy.sh', install_args[1])
        self.assertEqual(key, install_args[3])
        self.assertEqual(5, len(install_args))

        worker_args = shlex.split(build_install_worker_command('360', key=key))
        self.assertEqual('/usr/local/CyberCP/CLManager/CageFS.py', worker_args[1])
        self.assertEqual(key, worker_args[-1])
        self.assertEqual(6, len(worker_args))

    def test_deploy_runner_rejects_a_failed_install(self):
        commands = build_deploy_commands('av')
        return_codes = [0, 1, 0, 1, 2]
        with tempfile.TemporaryFile(mode='w+') as status_file:
            with mock.patch(
                'plogical.imunify_integration.subprocess.call',
                side_effect=return_codes,
            ) as process_call:
                with self.assertRaisesRegex(RuntimeError, 'installation failed'):
                    run_deploy_commands(commands, status_file)
                self.assertNotIn('shell', process_call.call_args.kwargs)

    def test_status_file_and_ui_executables_receive_safe_modes(self):
        with tempfile.TemporaryDirectory() as directory:
            status_path = os.path.join(directory, 'status', 'install.log')
            self.assertIsNone(read_install_status(status_path))
            ensure_install_status_file(status_path, owner=None)
            self.assertTrue(os.path.isfile(status_path))
            self.assertEqual(0o644, stat.S_IMODE(os.stat(status_path).st_mode))
            pathlib.Path(status_path).write_text('working\n', encoding='utf-8')
            self.assertEqual('working\n', read_install_status(status_path))
            ensure_install_status_file(status_path, owner=None, reset=True)
            self.assertEqual('', read_install_status(status_path))

            execute_path = os.path.join(directory, 'ui', 'bin', 'execute.py')
            os.makedirs(os.path.dirname(execute_path))
            pathlib.Path(execute_path).write_text('#!/usr/bin/env python3\n', encoding='utf-8')
            os.chmod(execute_path, 0o640)
            chmod_imunify_execute_files(os.path.join(directory, 'ui'))
            self.assertEqual(0o755, stat.S_IMODE(os.stat(execute_path).st_mode))

            script_dir = os.path.join(directory, 'scripts')
            os.makedirs(script_dir)
            for _option, filename in CLSCRIPT_OPTIONS:
                script_path = os.path.join(script_dir, filename)
                pathlib.Path(script_path).write_text('#!/usr/bin/env python3\n', encoding='utf-8')
                os.chmod(script_path, 0o640)
            ensure_clscripts_executable(script_dir)
            self.assertEqual(
                0o751,
                stat.S_IMODE(os.stat(os.path.join(script_dir, 'panel_info.py')).st_mode),
            )


class PackageManagers:
    """rpm and dpkg-query with the answers they give on AlmaLinux 9 and Ubuntu 22.04."""

    def __init__(self, family, installed=(), leftovers=(), broken=False):
        self.family, self.installed, self.leftovers, self.broken = family, installed, leftovers, broken

    def run(self, command, **options):
        assert options['env']['LC_ALL'] == 'C'
        name = command[-1]
        if command[0] != {'rpm': 'rpm', 'deb': 'dpkg-query'}[self.family]:
            raise FileNotFoundError(command[0])
        code, output, error = 0, '', ''
        if self.family == 'rpm':
            if self.broken:
                code, output = 1, 'package %s is not installed\n' % name
                error = 'error: cannot open Packages database in /var/lib/rpm\n'
            elif name in self.installed:
                output = name + '-8.9.3-1.el9.x86_64\n'
            else:
                code, output = 1, 'package %s is not installed\n' % name
        elif self.broken:
            code, error = 2, 'dpkg-query: error: parsing file /var/lib/dpkg/status\n'
        elif name in self.installed:
            output = 'installed'
        elif name in self.leftovers:
            output = 'config-files'
        else:
            code, error = 1, 'dpkg-query: no packages found matching %s\n' % name
        return types.SimpleNamespace(returncode=code, stdout=output.encode(), stderr=error.encode())


AV_PACKAGES = ('imunify-antivirus', 'imunify-ui-generic', 'imunify-core')
FULL_PACKAGES = AV_PACKAGES + ('imunify360-firewall', 'imunify360-firewall-generic')


class InstalledImunifyTests(unittest.TestCase):

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.conf = os.path.join(directory.name, 'integration.conf')

    def server(self, *arguments, **options):
        patcher = mock.patch('plogical.imunify_integration.subprocess.run',
                             side_effect=PackageManagers(*arguments, **options).run)
        patcher.start()
        self.addCleanup(patcher.stop)

    def write(self, text):
        pathlib.Path(self.conf).write_text(text, encoding='utf-8')

    def test_the_packages_tell_the_products_apart(self):
        for family in ('rpm', 'deb'):
            for packages, product in ((FULL_PACKAGES, '360'), (AV_PACKAGES, 'av'), ((), None)):
                with self.subTest(family=family, product=product):
                    self.server(family, packages)
                    self.assertEqual(product, installed_imunify_product())

    def test_removed_and_half_installed_debian_packages(self):
        self.server('deb', AV_PACKAGES, leftovers=('imunify360-firewall',))
        self.assertEqual('av', installed_imunify_product())
        with mock.patch('plogical.imunify_integration._query_package_manager',
                        side_effect=lambda command: None if command[0] == 'rpm' else (0, 'half-configured')):
            self.assertTrue(package_installed('imunify360-firewall'))

    def test_a_package_manager_without_a_clear_answer_is_unknown(self):
        for family in ('rpm', 'deb'):
            with self.subTest(family=family):
                self.server(family, AV_PACKAGES, broken=True)
                self.assertEqual('unknown', installed_imunify_product())
        with mock.patch('plogical.imunify_integration.subprocess.run', side_effect=FileNotFoundError):
            self.assertEqual('unknown', installed_imunify_product())

    def test_imunifyav_is_never_installed_over_imunify360(self):
        # ui_path stays at the ImunifyAV folder when Imunify360 is installed over ImunifyAV.
        for body in (build_imunifyav_integration_conf(), build_imunify360_integration_conf(),
                     '[paths]\nui_path = /srv/security\n'):
            self.write(body)
            for family in ('rpm', 'deb'):
                self.server(family, FULL_PACKAGES)
                self.assertIn('Imunify360 is installed', imunifyav_reinstall_refusal(self.conf))
                self.server(family, AV_PACKAGES, broken=True)
                self.assertIn('did not say', imunifyav_reinstall_refusal(self.conf))

    def test_an_imunifyav_server_is_reinstalled_as_before(self):
        self.write(build_imunifyav_integration_conf())
        for packages in (AV_PACKAGES, ()):
            self.server('rpm', packages)
            self.assertIsNone(imunifyav_reinstall_refusal(self.conf))
        self.write('[paths]\nui_path = /srv/security\n')
        self.server('rpm', AV_PACKAGES)
        self.assertIn('left as it is', imunifyav_reinstall_refusal(self.conf))
        os.unlink(self.conf)
        self.assertIn('left as it is', imunifyav_reinstall_refusal(self.conf))


class AdministratorIntegrationFileTests(unittest.TestCase):

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.conf = pathlib.Path(directory.name) / 'integration.conf'

    def test_files_of_every_release_are_the_panels(self):
        web = '[web_server]\nserver_type = litespeed\ngraceful_restart_script = /usr/local/lsws/bin/lswsctrl restart\n'
        for body in (build_imunifyav_integration_conf(), build_imunify360_integration_conf(), '', web,
                     '[paths]\nui_path =/usr/local/CyberCP/public/imunify\n' + web,
                     '[paths]\nui_path = /usr/local/CyberCP/public/imunifyav\nui_path_owner = lscpd:lscpd\n'):
            self.assertTrue(panel_wrote_integration_conf(body), body)

    def test_an_administrators_file_is_never_written_again(self):
        panel = build_imunifyav_integration_conf()
        for body in (
                panel.replace('CloudLinuxUsers.py', 'our_users.py'),
                panel.replace('/usr/local/CyberCP/CLScript/CloudLinuxDomains.py', '/opt/scripts/domains.sh'),
                panel + '\n# our own scripts, do not change\n',
                panel + '\n[integration_scripts]\nadmins = /opt/scripts/admins.sh\n',
                '[paths]\nui_path = %s\nui_path_owner = web:web\n' % IMUNIFY_AV_UI,
                '[paths]\nui_path = %s\nsomething without a value\n' % IMUNIFY_AV_UI,
                '[paths]\nui_path = /srv/security\n'):
            with self.subTest(body=body):
                self.conf.write_text(body, encoding='utf-8')
                self.assertFalse(panel_wrote_integration_conf(body))
                self.assertIsNone(repair_integration_conf(str(self.conf)))
                self.assertFalse(write_imunifyav_integration_conf(str(self.conf)))
                self.assertEqual(body, self.conf.read_text(encoding='utf-8'))

    def test_a_file_in_another_character_set_is_kept(self):
        body = b'[paths]\nui_path = /usr/local/CyberCP/public/imunifyav\n# caf\xe9\n'
        self.conf.write_bytes(body)
        self.assertIsNone(repair_integration_conf(str(self.conf)))
        self.assertFalse(write_imunifyav_integration_conf(str(self.conf)))
        self.assertEqual(body, self.conf.read_bytes())

    def test_a_missing_or_panel_file_is_written(self):
        self.assertTrue(write_imunifyav_integration_conf(str(self.conf)))
        self.assertEqual(build_imunifyav_integration_conf(), self.conf.read_text(encoding='utf-8'))
        self.conf.write_text(build_imunify360_integration_conf(), encoding='utf-8')
        self.assertTrue(write_imunifyav_integration_conf(str(self.conf)))
        self.assertEqual('av', detect_imunify_product(self.conf.read_text(encoding='utf-8')))


class UpgradeKeepsImunify360Tests(unittest.TestCase):
    """The two places of the upgrade that run the ImunifyAV installer, on stand-in servers."""

    def setUp(self):
        source = (pathlib.Path(__file__).parent / 'upgrade.py').read_text(encoding='utf-8')
        tree = ast.parse(source)
        upgrade = next(node for node in tree.body if isinstance(node, ast.ClassDef) and node.name == 'Upgrade')
        methods = {node.name: node for node in upgrade.body if isinstance(node, ast.FunctionDef)}
        whole = next(node for node in methods['upgrade'].body if isinstance(node, ast.If)
                     and 'integrationConfig' in ast.dump(node))
        # The block that handles integration.conf, as a function of its own.
        after = ast.parse('def after(integrationConfig):\n    pass').body[0]
        after.body = [whole]
        self.commands, self.messages, self.existing, self.product = [], [], set(), '360'
        self.modes = []
        fake_os = types.SimpleNamespace(path=types.SimpleNamespace(exists=lambda path: path in self.existing))
        namespace = {'os': fake_os, 'subprocess': types.SimpleNamespace(
                         getstatusoutput=lambda command: (0, '')), 'preserving_csf': lambda: False,
                     'open': lambda *a, **k: open(str(self.conf))}
        body = [after] + [methods[name] for name in ('restoreImunify360', 'reinstallImunifyAV')]
        for node in body:
            node.decorator_list = []
        tree.body = body
        exec(compile(tree, 'upgrade.py', 'exec'), namespace)
        namespace['Upgrade'] = types.SimpleNamespace(
            CentOSPath='/etc/redhat-release', stdOut=lambda message, *a: self.messages.append(message),
            executioner=lambda command, *a: self.commands.append(command) or True,
            reinstallImunifyAV=namespace['reinstallImunifyAV'])
        self.namespace = namespace
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.conf = pathlib.Path(directory.name) / 'integration.conf'
        original = imunifyav_reinstall_refusal
        for name, replacement in (
                ('installed_imunify_product', lambda: self.product),
                ('ensure_clscripts_executable', lambda: None),
                ('chmod_imunify_execute_files', self.modes.append),
                ('integration_conf_needs_repair', lambda path: False),
                ('imunifyav_reinstall_refusal', lambda: original(str(self.conf)))):
            patcher = mock.patch('plogical.imunify_integration.' + name, side_effect=replacement)
            patcher.start()
            self.addCleanup(patcher.stop)

    def upgrade(self, body, folders):
        self.conf.write_text(body, encoding='utf-8')
        self.commands[:] = []
        self.existing = {'/etc/redhat-release', '/etc/sysconfig/imunify360/integration.conf', '/opt/imunify360'}
        self.existing.update(folders)
        self.namespace['restoreImunify360']()
        self.namespace['after']('/etc/sysconfig/imunify360/integration.conf')
        self.assertEqual([], [message for message in self.messages if 'rror' in message])
        return ([command for command in self.commands if 'submitinstallImunifyAV' in command],
                [command for command in self.commands if 'imunify360-firewall' in command])

    def test_imunify360_with_the_imunifyav_folder_is_kept(self):
        self.assertEqual(([], []), self.upgrade(build_imunifyav_integration_conf(), {IMUNIFY_AV_UI}))
        self.assertIn(IMUNIFY_AV_UI, self.modes)

    def test_imunify360_with_both_folders_is_kept(self):
        for body in (build_imunifyav_integration_conf(), build_imunify360_integration_conf()):
            av, full = self.upgrade(body, {IMUNIFY_AV_UI, IMUNIFY_360_UI})
            self.assertEqual([], av)
            self.assertTrue(full)

    def test_nothing_is_installed_when_the_packages_are_unknown(self):
        self.product = 'unknown'
        self.assertEqual(([], []), self.upgrade(build_imunifyav_integration_conf(), {IMUNIFY_AV_UI, IMUNIFY_360_UI}))

    def test_an_imunifyav_server_is_reconfigured_and_never_gets_imunify360(self):
        self.product = 'av'
        av, full = self.upgrade(build_imunifyav_integration_conf(), {IMUNIFY_AV_UI, IMUNIFY_360_UI})
        self.assertEqual(2, len(av))
        self.assertEqual([], full)

    def test_a_folder_of_the_administrators_choice_is_left_alone(self):
        self.product = 'av'
        self.assertEqual(([], []), self.upgrade('[paths]\nui_path = /srv/security\n', {IMUNIFY_AV_UI}))


class ImunifyAVWorkerTests(unittest.TestCase):

    def test_the_worker_looks_at_the_packages_before_it_changes_anything(self):
        source = (pathlib.Path(__file__).parents[1] / 'CLManager' / 'CageFS.py').read_text(encoding='utf-8')
        body = source[source.index('    def submitinstallImunifyAV('):]
        checked = body.index('installed_imunify_product()')
        for step in ('/etc/sysconfig/imunify360/generic', 'write_imunifyav_integration_conf()',
                     "build_deploy_commands('av')"):
            self.assertLess(checked, body.index(step))
        self.assertIn("if installed == '360':", body)
        self.assertIn("if installed == 'unknown':", body)


if __name__ == '__main__':
    unittest.main()
