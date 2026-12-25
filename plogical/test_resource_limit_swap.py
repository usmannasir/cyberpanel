"""An account with a memory limit also gets a swap limit, at creation and at upgrade."""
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


def function(path, name):
    node = next(n for n in ast.walk(ast.parse(path.read_text()))
                if isinstance(n, ast.FunctionDef) and n.name == name)
    node.decorator_list = []
    return node


def load(path, name, scope):
    exec(compile(ast.Module(body=[function(path, name)], type_ignores=[]), name, 'exec'), scope)
    return scope[name]


class SwapLimitCommandTests(unittest.TestCase):
    def call(self, result=None, error=None, user_exists=True):
        self.run = mock.Mock(return_value=result, side_effect=error)
        self.logger = mock.Mock()
        lookup = mock.Mock(return_value=NS(pw_uid=5379)) if user_exists else mock.Mock(side_effect=KeyError('x'))
        scope = {'pwd': NS(getpwnam=lookup),
                 'subprocess': NS(run=self.run, PIPE=subprocess.PIPE, TimeoutExpired=subprocess.TimeoutExpired),
                 'logging': NS(writeToFile=self.logger)}
        return load(HERE / 'resourceLimits.py', '_set_swap_limit', scope)(NS(), 'fixtureuser', '0')

    def test_sets_the_limit_on_the_users_slice(self):
        self.assertTrue(self.call(NS(returncode=0, stdout='', stderr='')))
        self.assertEqual(['systemctl', 'set-property', 'user-5379.slice', 'MemorySwapMax=0'],
                         self.run.call_args[0][0])

    def test_failure_is_reported(self):
        self.assertFalse(self.call(NS(returncode=1, stdout='', stderr='failed')))

    def test_timeout_is_reported(self):
        self.assertFalse(self.call(error=subprocess.TimeoutExpired('systemctl', 10)))

    def test_missing_user_runs_nothing(self):
        self.assertFalse(self.call(user_exists=False))
        self.run.assert_not_called()


class SetUserLimitsSwapTests(unittest.TestCase):
    def call(self, lscgctl=0, swap=True, enforce=1):
        self.run = mock.Mock(return_value=NS(returncode=lscgctl, stdout='', stderr='failed'))
        self.swap = mock.Mock(return_value=swap)
        scope = {'subprocess': NS(run=self.run, PIPE=subprocess.PIPE, TimeoutExpired=subprocess.TimeoutExpired),
                 'logging': NS(writeToFile=mock.Mock())}
        manager = NS(LSCGCTL_PATH='/fixture/lscgctl', SWAP_LIMIT='0', _set_swap_limit=self.swap,
                     _ensure_cgroups_enabled=lambda: True, _write_limit_stalls_server=lambda: False)
        package = NS(enforceDiskLimits=enforce, cpuCores=2, memoryLimitMB=2048, procHardLimit=500, ioLimitMBPS=50)
        return load(HERE / 'resourceLimits.py', 'set_user_limits', scope)(manager, 'fixtureuser', package)

    def test_swap_limit_follows_the_other_limits(self):
        self.assertTrue(self.call())
        self.assertEqual(['/fixture/lscgctl', 'set', 'fixtureuser', '--cpu', '200', '--mem', '2048M',
                          '--io', str(50 * 1024 * 1024), '--tasks', '500'], self.run.call_args[0][0])
        self.swap.assert_called_once_with('fixtureuser', '0')

    def test_swap_limit_failure_is_reported(self):
        self.assertFalse(self.call(swap=False))

    def test_no_swap_limit_when_the_other_limits_failed(self):
        self.assertFalse(self.call(lscgctl=1))
        self.swap.assert_not_called()

    def test_package_without_enforced_limits_is_left_alone(self):
        self.assertTrue(self.call(enforce=0))
        self.run.assert_not_called()
        self.swap.assert_not_called()


class UpgradeSwapLimitTests(unittest.TestCase):
    def setUp(self):
        self.base = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.base)

    def slice(self, uid, **files):
        folder = os.path.join(self.base, 'user-%s.slice.d' % uid)
        os.makedirs(folder)
        for name, value in files.items():
            with open(os.path.join(folder, '50-%s.conf' % name), 'w') as handle:
                handle.write('# created via "systemctl set-property"\n[Slice]\n%s=%s\n' % (name, value))

    def call(self, returncode=0, error=None):
        self.run = mock.Mock(return_value=NS(returncode=returncode, stdout='', stderr='refused'), side_effect=error)
        self.warn = mock.Mock()
        scope = {'os': os, 're': re,
                 'subprocess': NS(run=self.run, PIPE=subprocess.PIPE, SubprocessError=subprocess.SubprocessError),
                 'Upgrade': NS(warn=self.warn), 'print': mock.Mock()}
        return load(HERE / 'upgrade.py', 'applyAccountSwapLimits', scope)(self.base)

    def units(self):
        return [call[0][0] for call in self.run.call_args_list]

    def test_only_accounts_with_a_memory_limit_and_no_swap_limit(self):
        self.slice(5001, MemoryMax='2147483648')
        self.slice(5002, MemoryMax='infinity')
        self.slice(5003, MemoryMax='1073741824', MemorySwapMax='268435456')
        self.slice(5004, CPUQuota='200%')
        os.makedirs(os.path.join(self.base, 'session-12.scope.d'))
        self.assertEqual(1, self.call())
        self.assertEqual([['systemctl', 'set-property', 'user-5001.slice', 'MemorySwapMax=0']], self.units())
        self.warn.assert_not_called()

    def test_refusal_is_warned_and_the_rest_continue(self):
        self.slice(5001, MemoryMax='2147483648')
        self.slice(5002, MemoryMax='2147483648')
        self.assertEqual(0, self.call(returncode=1))
        self.assertEqual(2, len(self.units()))
        self.assertEqual(2, self.warn.call_count)

    def test_missing_systemctl_is_warned(self):
        self.slice(5001, MemoryMax='2147483648')
        self.assertEqual(0, self.call(error=OSError('no systemctl')))
        self.assertEqual(1, self.warn.call_count)

    def test_no_systemd_folder(self):
        self.base = os.path.join(self.base, 'absent')
        self.assertEqual(0, self.call())
        self.run.assert_not_called()


if __name__ == '__main__':
    unittest.main()
