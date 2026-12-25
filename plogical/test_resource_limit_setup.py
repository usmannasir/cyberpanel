"""The web server must start a site's processes inside its account's slice, or the limits do nothing."""
import ast
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
from types import SimpleNamespace as NS
import unittest
from unittest import mock


HERE = Path(__file__).parent

FRESH = '''serverName
CGIRLimit{
    maxCGIInstances                         20
    procSoftLimit                           400
    procHardLimit                           450
}

accessControl{
    allow                                   ALL
}
'''


def manager_class(scope):
    """The real class body, without the module's Django imports."""
    tree = ast.parse((HERE / 'resourceLimits.py').read_text())
    node = next(n for n in ast.walk(tree) if isinstance(n, ast.ClassDef) and n.name == 'ResourceLimitsManager')
    exec(compile(ast.Module(body=[node], type_ignores=[]), 'resource-limits', 'exec'), scope)
    return scope['ResourceLimitsManager']


class Fixture(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir)
        self.conf = os.path.join(self.dir, 'httpd_config.conf')
        self.xml = os.path.join(self.dir, 'httpd_config.xml')
        self.marker = os.path.join(self.dir, 'lscntr.txt')
        self.tool = os.path.join(self.dir, 'tool')
        Path(self.tool).write_text('')
        self.logger = mock.Mock()
        self.server_writes_marker = True
        self.restart_code = 0
        self.commands = []

        def run(command, **kwargs):
            self.commands.append(command)
            if command == ['systemctl', 'restart', 'lsws']:
                if self.server_writes_marker and self.restart_code == 0:
                    Path(self.marker).write_text('{}')
                return NS(returncode=self.restart_code, stdout='', stderr='refused')
            return NS(returncode=0, stdout='', stderr='')

        scope = {'os': os, 're': re, 'pwd': NS(),
                 'subprocess': NS(run=run, PIPE=subprocess.PIPE, SubprocessError=subprocess.SubprocessError,
                                  TimeoutExpired=subprocess.TimeoutExpired),
                 'time': NS(sleep=mock.Mock()),
                 'logging': NS(writeToFile=self.logger)}
        cls = manager_class(scope)
        cls.OLS_CONF_PATH = self.conf
        cls.LSWS_CONF_PATH = self.xml
        cls.LSCNTR_PATH = self.marker
        cls.LSCGCTL_PATH = self.tool
        cls.LSSETUP_PATH = self.tool + '-setup'

        cls.OLS_BINARY_PATH = self.tool + '-openlitespeed'
        cls.SYSTEMD_CONTROL_PATH = os.path.join(self.dir, 'control')
        cls.MOUNTS_PATH = os.path.join(self.dir, 'mounts')
        Path(cls.LSSETUP_PATH).write_text('')
        Path(cls.OLS_BINARY_PATH).write_text('')
        scope['pwd'].getpwnam = lambda name: NS(pw_uid=5379)
        self.scope = scope
        self.manager = cls()
        self.manager._check_rhel8_cgroups_v2 = lambda: True
        self.sleep = scope['time'].sleep

    def write(self, text):
        Path(self.conf).write_text(text)

    def setting(self, name):
        return self.manager._ols_setting(Path(self.conf).read_text(), name)

    def restarts(self):
        return [c for c in self.commands if c == ['systemctl', 'restart', 'lsws']]

    def setups(self):
        return [c for c in self.commands if c[0].endswith('-setup')]


class OlsConfigTextTests(Fixture):
    def test_reads_absent_settings_as_none(self):
        self.assertIsNone(self.manager._ols_setting(FRESH, 'cgroups'))
        self.assertIsNone(self.manager._ols_setting(FRESH, 'namespace'))

    def test_fresh_config_gets_cgroups_on_and_namespaces_allowed_but_off(self):
        new = self.manager._ols_config_with_limits_on(FRESH)
        self.assertEqual(2, self.manager._ols_setting(new, 'cgroups'))
        self.assertEqual(1, self.manager._ols_setting(new, 'namespace'))
        # lssetup looks for exactly these line starts, in this order.
        self.assertIn('\n  cgroups                 2\n}\nnamespace 1\n', new)
        self.assertEqual(FRESH.replace('    procHardLimit                           450\n}\n',
                                       '    procHardLimit                           450\n'
                                       '  cgroups                 2\n}\nnamespace 1\n'), new)

    def test_value_the_panel_used_to_write_is_corrected(self):
        old = FRESH.replace('}\n\naccess', '  cgroups                 1\n}\nnamespace 0\naccess', 1)
        new = self.manager._ols_config_with_limits_on(old)
        self.assertEqual(2, self.manager._ols_setting(new, 'cgroups'))
        self.assertEqual(1, self.manager._ols_setting(new, 'namespace'))
        self.assertEqual(1, new.count('cgroups'))
        self.assertEqual(1, new.count('namespace'))

    def test_out_of_range_value_from_the_old_retry_is_corrected(self):
        old = FRESH.replace('}\n\naccess', '  cgroups 10\n}\n    \nnamespace 0\naccess', 1)
        new = self.manager._ols_config_with_limits_on(old)
        self.assertEqual(2, self.manager._ols_setting(new, 'cgroups'))
        self.assertEqual(1, self.manager._ols_setting(new, 'namespace'))

    def test_isolation_chosen_by_the_administrator_is_kept(self):
        old = FRESH.replace('}\n\naccess', '  cgroups                 1\n}\nnamespace 2\naccess', 1)
        new = self.manager._ols_config_with_limits_on(old)
        self.assertEqual(2, self.manager._ols_setting(new, 'namespace'))

    def test_isolation_is_never_switched_on(self):
        for old in (FRESH, FRESH.replace('}\n\naccess', '}\nnamespace 0\naccess', 1),
                    FRESH.replace('}\n\naccess', '}\nnamespace 1\naccess', 1)):
            self.assertEqual(1, self.manager._ols_setting(self.manager._ols_config_with_limits_on(old), 'namespace'))

    def test_a_site_level_setting_is_not_mistaken_for_the_server_setting(self):
        old = FRESH + 'virtualhost a {\n  cgroups 1\n}\n'
        self.assertIsNone(self.manager._ols_setting(old, 'cgroups'))
        new = self.manager._ols_config_with_limits_on(old)
        self.assertTrue(new.endswith('virtualhost a {\n  cgroups 1\n}\n'))

    def test_config_without_the_section_is_refused(self):
        self.assertIsNone(self.manager._ols_config_with_limits_on('serverName\n'))


class OlsSetupTests(Fixture):
    def test_fresh_server_is_set_up_with_one_restart(self):
        self.write(FRESH)
        self.assertTrue(self.manager._setup_ols_containers())
        self.assertEqual(2, self.setting('cgroups'))
        self.assertEqual(1, self.setting('namespace'))
        self.assertEqual(1, len(self.restarts()))
        self.assertEqual([[self.tool + '-setup', '-u', '-c', '2', '-n', '1', '-m', '1', '-s', '/usr/local/lsws']],
                         self.setups())
        # Setup runs before the restart, and the original file is kept, readable by root only.
        self.assertLess(self.commands.index(self.setups()[0]), self.commands.index(self.restarts()[0]))
        self.assertEqual(FRESH, Path(self.conf + '.backup').read_text())
        self.assertEqual(0o600, os.stat(self.conf + '.backup').st_mode & 0o777)
        # Running PHP is ended last, so that it starts again inside its account's slice.
        self.assertEqual(['pkill', '-x', 'lsphp'], self.commands[-1])

    def test_server_already_set_up_is_left_alone(self):
        self.write(self.manager._ols_config_with_limits_on(FRESH))
        Path(self.marker).write_text('{}')
        before = Path(self.conf).read_text()
        self.assertTrue(self.manager._setup_ols_containers())
        self.assertEqual([], self.commands)
        self.assertEqual(before, Path(self.conf).read_text())
        self.assertFalse(os.path.exists(self.conf + '.backup'))


    def test_right_settings_without_the_marker_only_restart(self):
        self.write(self.manager._ols_config_with_limits_on(FRESH))
        before = Path(self.conf).read_text()
        self.assertTrue(self.manager._setup_ols_containers())
        self.assertEqual(before, Path(self.conf).read_text())
        self.assertEqual(1, len(self.restarts()))

    def test_marker_never_written_is_a_failure(self):
        self.write(FRESH)
        self.server_writes_marker = False
        self.assertFalse(self.manager._setup_ols_containers())
        self.assertEqual(30, self.sleep.call_count)
        self.assertNotIn(['pkill', '-x', 'lsphp'], self.commands)

    def test_failed_restart_is_a_failure(self):
        self.write(FRESH)
        self.restart_code = 1
        self.assertFalse(self.manager._setup_ols_containers())

    def test_missing_config_is_a_failure(self):
        self.assertFalse(self.manager._setup_ols_containers())
        self.assertEqual([], self.commands)

    def test_config_without_the_section_is_not_touched(self):
        self.write('serverName\n')
        self.assertFalse(self.manager._setup_ols_containers())
        self.assertEqual('serverName\n', Path(self.conf).read_text())
        self.assertEqual([], self.commands)


class EnterpriseTests(Fixture):
    XML = '<httpServerConfig><security><CGIRLimit>\n<cgroups>%s</cgroups></CGIRLimit>\n' \
          '<namespace>2</namespace></security></httpServerConfig>\n'

    def test_ready_when_cgroups_are_on_and_the_marker_exists(self):
        Path(self.xml).write_text(self.XML % 2)
        Path(self.marker).write_text('')
        self.assertTrue(self.manager._lsws_containers_ready())

    def test_not_ready_when_cgroups_are_only_allowed(self):
        Path(self.xml).write_text(self.XML % 1)
        Path(self.marker).write_text('')
        self.assertFalse(self.manager._lsws_containers_ready())

    def test_not_ready_without_the_marker(self):
        Path(self.xml).write_text(self.XML % 2)
        self.assertFalse(self.manager._lsws_containers_ready())



class EnsureTests(Fixture):
    def setUp(self):
        super().setUp()
        real = os.path.exists
        patcher = mock.patch.object(os.path, 'exists',
                                    lambda path: True if path == '/sys/fs/cgroup/cgroup.controllers' else real(path))
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_openlitespeed_is_set_up_once(self):
        self.write(FRESH)
        self.assertTrue(self.manager._ensure_cgroups_enabled())
        self.assertTrue(self.manager._ensure_cgroups_enabled())
        self.assertEqual(1, len(self.restarts()))

    def test_enterprise_that_is_ready_passes(self):
        os.remove(self.manager.OLS_BINARY_PATH)
        Path(self.xml).write_text(EnterpriseTests.XML % 2)
        Path(self.marker).write_text('')
        self.assertTrue(self.manager._ensure_cgroups_enabled())
        self.assertEqual([], self.commands)

    def test_enterprise_config_is_only_read(self):
        os.remove(self.manager.OLS_BINARY_PATH)
        Path(self.xml).write_text(EnterpriseTests.XML % 1)
        # A stale OpenLiteSpeed file beside it, as on converted servers, must not be used or edited.
        self.write(FRESH)
        self.assertFalse(self.manager._ensure_cgroups_enabled())
        self.assertEqual([], self.commands)
        self.assertEqual(EnterpriseTests.XML % 1, Path(self.xml).read_text())
        self.assertEqual(FRESH, Path(self.conf).read_text())
    def test_missing_tools_are_a_failure(self):
        self.write(FRESH)
        os.remove(self.tool)
        self.assertFalse(self.manager._ensure_cgroups_enabled())
        self.assertEqual([], self.commands)


DROPIN = ('# This is a drop-in unit file extension, created via "systemctl set-property"\n'
          '# or an equivalent operation. Do not edit.\n[Slice]\n')


class WriteLimitTests(Fixture):
    def mounts(self, *types):
        Path(self.manager.MOUNTS_PATH).write_text(
            'proc /proc proc rw 0 0\n' + ''.join('/dev/md%d /m%d %s rw 0 0\n' % (i, i, t) for i, t in enumerate(types)))

    def kernel(self, release):
        self.scope['os'] = NS(uname=lambda: NS(release=release), path=os.path)

    def dropin(self, name, body, uid=5379):
        folder = os.path.join(self.manager.SYSTEMD_CONTROL_PATH, 'user-%d.slice.d' % uid)
        os.makedirs(folder, exist_ok=True)
        Path(folder, name).write_text(DROPIN + body)

    def test_old_kernel_with_ext4_must_not_use_write_limits(self):
        self.mounts('xfs', 'ext4')
        self.kernel('4.18.0-553.170.1.el8_10.x86_64')
        self.assertTrue(self.manager._write_limit_stalls_server())

    def test_old_kernel_without_ext4_keeps_write_limits(self):
        self.mounts('xfs')
        self.kernel('4.18.0-553.16.1.el8_10.x86_64')
        self.assertFalse(self.manager._write_limit_stalls_server())

    def test_newer_kernels_keep_write_limits(self):
        self.mounts('ext4')
        for release in ('5.14.0-611.5.1.el9_7.x86_64', '5.15.0-173-generic', '6.8.0-106-generic', '10.0.1'):
            self.kernel(release)
            self.assertFalse(self.manager._write_limit_stalls_server(), release)

    def test_unreadable_kernel_or_mounts_keep_write_limits(self):
        self.kernel('custom')
        self.assertFalse(self.manager._write_limit_stalls_server())
        self.kernel('4.18.0')
        self.assertFalse(self.manager._write_limit_stalls_server())

    def test_lifts_every_device_and_both_kinds(self):
        self.dropin('50-IOWriteBandwidthMax.conf',
                    'IOWriteBandwidthMax=\nIOWriteBandwidthMax=/dev/nvme0n1 52428800\n'
                    'IOWriteBandwidthMax=/dev/nvme1n1 52428800\n')
        self.dropin('50-IOWriteIOPSMax.conf', 'IOWriteIOPSMax=/dev/nvme0n1 500\n')
        self.dropin('50-IOReadBandwidthMax.conf', 'IOReadBandwidthMax=/dev/nvme0n1 52428800\n')
        self.assertTrue(self.manager._lift_write_limits('fixtureuser'))
        self.assertEqual([['systemctl', 'set-property', 'user-5379.slice',
                           'IOWriteBandwidthMax=/dev/nvme0n1 infinity',
                           'IOWriteBandwidthMax=/dev/nvme1n1 infinity',
                           'IOWriteIOPSMax=/dev/nvme0n1 infinity']], self.commands)

    def test_nothing_to_lift_runs_nothing(self):
        self.dropin('50-IOWriteBandwidthMax.conf', 'IOWriteBandwidthMax=\nIOWriteBandwidthMax=/dev/sda infinity\n')
        self.dropin('50-IOReadBandwidthMax.conf', 'IOReadBandwidthMax=/dev/sda 52428800\n')
        self.assertTrue(self.manager._lift_write_limits('fixtureuser'))
        self.assertEqual([], self.commands)

    def test_account_without_limits_runs_nothing(self):
        self.assertTrue(self.manager._lift_write_limits('fixtureuser'))
        self.assertEqual([], self.commands)

    def test_refusal_is_reported(self):
        self.dropin('50-IOWriteBandwidthMax.conf', 'IOWriteBandwidthMax=/dev/sda 100\n')
        self.scope['subprocess'].run = lambda command, **kwargs: NS(returncode=1, stdout='', stderr='refused')
        self.assertFalse(self.manager._lift_write_limits('fixtureuser'))

    def test_missing_user_is_reported(self):
        def missing(name):
            raise KeyError(name)
        self.scope['pwd'].getpwnam = missing
        self.assertFalse(self.manager._lift_write_limits('fixtureuser'))


class SetUserLimitsWriteTests(unittest.TestCase):
    def call(self, stalls, lifted=True):
        tree = ast.parse((HERE / 'resourceLimits.py').read_text())
        node = next(n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef) and n.name == 'set_user_limits')
        scope = {'subprocess': NS(run=mock.Mock(return_value=NS(returncode=0, stdout='', stderr='')),
                                  PIPE=subprocess.PIPE, TimeoutExpired=subprocess.TimeoutExpired),
                 'logging': NS(writeToFile=mock.Mock())}
        exec(compile(ast.Module(body=[node], type_ignores=[]), 'set-user-limits', 'exec'), scope)
        self.lift = mock.Mock(return_value=lifted)
        manager = NS(LSCGCTL_PATH='/fixture/lscgctl', SWAP_LIMIT='0', _set_swap_limit=lambda user, value: True,
                     _ensure_cgroups_enabled=lambda: True, _write_limit_stalls_server=lambda: stalls,
                     _lift_write_limits=self.lift)
        package = NS(enforceDiskLimits=1, cpuCores=2, memoryLimitMB=2048, procHardLimit=500, ioLimitMBPS=50)
        return scope['set_user_limits'](manager, 'fixtureuser', package)

    def test_write_limit_is_lifted_where_it_stalls_the_server(self):
        self.assertTrue(self.call(stalls=True))
        self.lift.assert_called_once_with('fixtureuser')

    def test_write_limit_is_kept_elsewhere(self):
        self.assertTrue(self.call(stalls=False))
        self.lift.assert_not_called()

    def test_failed_lift_is_reported(self):
        self.assertFalse(self.call(stalls=True, lifted=False))


class UpgradeWriteLimitTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir)
        self.base = os.path.join(self.dir, 'control')
        os.makedirs(self.base)
        self.mounts = os.path.join(self.dir, 'mounts')
        Path(self.mounts).write_text('/dev/md2 / ext4 rw 0 0\n')
        tree = ast.parse((HERE / 'upgrade.py').read_text())
        node = next(n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef) and n.name == 'liftAccountWriteLimits')
        node.decorator_list = []
        self.codes = {}
        self.run = mock.Mock(side_effect=lambda command, **kwargs: NS(
            returncode=self.codes.get(command[2], 0), stdout='', stderr='refused'))
        self.warn = mock.Mock()
        scope = {'os': os, 're': re,
                 'subprocess': NS(run=self.run, PIPE=subprocess.PIPE, SubprocessError=subprocess.SubprocessError),
                 'Upgrade': NS(warn=self.warn), 'print': mock.Mock()}
        exec(compile(ast.Module(body=[node], type_ignores=[]), 'upgrade', 'exec'), scope)
        self.function = scope['liftAccountWriteLimits']

    def account(self, uid, **files):
        folder = os.path.join(self.base, 'user-%d.slice.d' % uid)
        os.makedirs(folder)
        for name, body in files.items():
            Path(folder, '50-%s.conf' % name).write_text(DROPIN + body)

    def lift(self, release='4.18.0-553.170.1.el8_10.x86_64'):
        return self.function(base=self.base, mounts=self.mounts, release=release)

    def test_only_accounts_with_a_write_limit_are_changed(self):
        self.account(5001, IOWriteBandwidthMax='IOWriteBandwidthMax=/dev/nvme0n1 52428800\n',
                     IOWriteIOPSMax='IOWriteIOPSMax=/dev/nvme0n1 500\n',
                     IOReadBandwidthMax='IOReadBandwidthMax=/dev/nvme0n1 52428800\n')
        self.account(5002, IOWriteBandwidthMax='IOWriteBandwidthMax=\n', MemoryMax='MemoryMax=1073741824\n')
        self.account(5003, IOReadBandwidthMax='IOReadBandwidthMax=/dev/nvme0n1 52428800\n')
        os.makedirs(os.path.join(self.base, 'lshttpd.service.d'))
        self.assertEqual(1, self.lift())
        self.assertEqual([['systemctl', 'set-property', 'user-5001.slice',
                           'IOWriteBandwidthMax=/dev/nvme0n1 infinity', 'IOWriteIOPSMax=/dev/nvme0n1 infinity']],
                         [call.args[0] for call in self.run.call_args_list])

    def test_newer_kernel_is_left_alone(self):
        self.account(5001, IOWriteBandwidthMax='IOWriteBandwidthMax=/dev/vda 52428800\n')
        for release in ('5.14.0-611.5.1.el9_7.x86_64', '5.15.0-173-generic', '6.8.0-106-generic'):
            self.assertEqual(0, self.lift(release))
        self.run.assert_not_called()

    def test_old_kernel_without_ext4_is_left_alone(self):
        Path(self.mounts).write_text('/dev/vda4 / xfs rw 0 0\n')
        self.account(5001, IOWriteBandwidthMax='IOWriteBandwidthMax=/dev/vda 52428800\n')
        self.assertEqual(0, self.lift())
        self.run.assert_not_called()

    def test_refusal_is_warned_and_the_rest_continue(self):
        self.account(5001, IOWriteBandwidthMax='IOWriteBandwidthMax=/dev/sda 100\n')
        self.account(5002, IOWriteBandwidthMax='IOWriteBandwidthMax=/dev/sda 100\n')
        self.codes['user-5001.slice'] = 1
        self.assertEqual(1, self.lift())
        self.assertEqual(1, self.warn.call_count)

    def test_no_systemd_folder(self):
        self.assertEqual(0, self.function(base=os.path.join(self.dir, 'missing'), mounts=self.mounts,
                                          release='4.18.0'))


if __name__ == '__main__':
    unittest.main()
