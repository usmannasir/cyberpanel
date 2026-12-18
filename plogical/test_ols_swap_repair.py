import grp
import os
import pwd
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from plogical import olsSwapRepair


class Account:
    def __init__(self, uid, gid):
        self.pw_uid, self.pw_gid = uid, gid


class Group:
    def __init__(self, gid):
        self.gr_gid = gid


class SwapRepairTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = os.path.join(self.tmp.name, 'lsws')
        self.runtime = os.path.join(self.tmp.name, 'lshttpd')
        os.makedirs(os.path.join(self.root, 'bin'))
        os.makedirs(os.path.join(self.root, 'conf'))
        os.makedirs(os.path.join(self.runtime, 'swap', 's2', 'a'))
        os.makedirs(os.path.join(self.runtime, 'swap', 'd'))
        open(os.path.join(self.runtime, 'swap', 's2', 'a', 'f'), 'w').close()
        os.symlink('/etc/passwd', os.path.join(self.runtime, 'swap', 's2', 'link'))
        self.core(b'\x7fELF plain core')
        self.config('user nobody\ngroup nobody\nworkerUser lswrkr\nswappingDir %s/swap\n' % self.runtime)
        self.calls = []
        self.me = os.getuid()
        self.runtime_owner = self.me
        patches = [
            mock.patch.object(pwd, 'getpwnam', lambda name: Account(4242, 4343)),
            mock.patch.object(grp, 'getgrnam', lambda name: Group(4444)),
            mock.patch.object(os, 'chown', self.chown),
            mock.patch.object(os, 'fstat', self.fstat),
        ]
        for patch in patches:
            patch.start()
            self.addCleanup(patch.stop)

    def core(self, content):
        with open(os.path.join(self.root, 'bin', 'openlitespeed'), 'wb') as handle:
            handle.write(content)

    def config(self, content):
        with open(os.path.join(self.root, 'conf', 'httpd_config.conf'), 'w') as handle:
            handle.write(content)

    def chown(self, path, uid, gid, dir_fd=None, follow_symlinks=True):
        name = 'swap' if isinstance(path, int) else os.path.basename(path)
        self.calls.append((name, uid, gid, isinstance(path, int) or not follow_symlinks))

    def fstat(self, handle, _real=os.fstat):
        found = _real(handle)
        if os.path.samestat(found, os.stat(self.runtime)):
            values = list(found)
            values[4] = self.runtime_owner
            return os.stat_result(values)
        return found

    def test_wrong_owner_is_corrected_without_following_links(self):
        changed = olsSwapRepair.repair(self.root, self.runtime)
        names = sorted(call[0] for call in self.calls)
        self.assertEqual(names, ['a', 'd', 'f', 'link', 's2', 'swap'])
        self.assertEqual(changed, 6)
        self.assertTrue(all(call[1:] == (4242, 4444, True) for call in self.calls))

    def test_right_owner_is_left_alone(self):
        with mock.patch.object(pwd, 'getpwnam', lambda name: Account(self.me, 1)):
            self.runtime_owner = 0
            self.assertEqual(olsSwapRepair.repair(self.root, self.runtime), 0)
        self.assertEqual(self.calls, [])

    def test_core_that_supports_worker_user_is_left_alone(self):
        self.core(b'x' * ((1 << 20) - 4) + b'workerUser' + b'y' * 50)
        self.assertEqual(olsSwapRepair.repair(self.root, self.runtime), 0)
        self.assertEqual(self.calls, [])

    def test_swap_directory_outside_the_runtime_directory_is_left_alone(self):
        self.config('user nobody\nswappingDir /var/somewhere/swap\n')
        self.assertEqual(olsSwapRepair.repair(self.root, self.runtime), 0)
        self.assertEqual(self.calls, [])

    def test_runtime_directory_not_owned_by_root_is_left_alone(self):
        self.runtime_owner = 1000 if self.me != 1000 else 1001
        self.assertEqual(olsSwapRepair.repair(self.root, self.runtime), 0)
        self.assertEqual(self.calls, [])

    def test_swap_directory_that_is_a_link_is_left_alone(self):
        target = os.path.join(self.tmp.name, 'elsewhere')
        os.rename(os.path.join(self.runtime, 'swap'), target)
        os.symlink(target, os.path.join(self.runtime, 'swap'))
        self.assertEqual(olsSwapRepair.repair(self.root, self.runtime), 0)
        self.assertEqual(self.calls, [])

    def test_runtime_directory_of_the_server_user_is_handled(self):
        self.runtime_owner = 4242
        self.assertEqual(olsSwapRepair.repair(self.root, self.runtime), 6)

    def test_default_swap_directory_and_group(self):
        self.config('user nobody\n')
        olsSwapRepair.repair(self.root, self.runtime)
        self.assertIn(('swap', 4242, 4343, True), self.calls)

    def test_missing_server_is_ignored(self):
        self.assertEqual(olsSwapRepair.repair(os.path.join(self.tmp.name, 'none'), self.runtime), 0)


if __name__ == '__main__':
    unittest.main()
