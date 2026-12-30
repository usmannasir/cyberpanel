"""Resetting the permissions of the panel never opens its private files to every account."""
import os
from pathlib import Path
import shlex
import stat
import subprocess
import tempfile
import unittest
from unittest import mock

from plogical import panelFilePermissions

ROOT = Path(__file__).resolve().parents[1]


class PanelFilePermissionTests(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.panel = Path(scratch.name)
        patcher = mock.patch.object(panelFilePermissions, 'PANEL', scratch.name)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.private = [name for name, _, _ in panelFilePermissions.PRIVATE_FILES]
        for name in self.private + ['CyberCP/urls.py', 'bin/python', 'configservercsf/keep']:
            path = self.panel / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text('x')
            path.chmod(0o600)

    def mode(self, name):
        return stat.S_IMODE(os.stat(str(self.panel / name)).st_mode)

    def run_modes(self, commands):
        """The chmod commands for real; changing owners needs root and is checked as text."""
        for command in commands:
            if 'chmod' in command:
                subprocess.check_call(shlex.split(command))
                for name in self.private:
                    self.assertEqual(0, self.mode(name) & 0o007, (command, name))

    def test_private_files_are_never_readable_by_every_account(self):
        self.run_modes(panelFilePermissions.source_commands())
        for name, _, mode in panelFilePermissions.PRIVATE_FILES:
            self.assertEqual(int(mode, 8), self.mode(name), name)
        self.assertEqual(0o644, self.mode('CyberCP/urls.py'))
        self.assertEqual(0o755, self.mode('bin/python'))
        self.assertEqual(0o755, self.mode('CyberCP'))

    def test_owners(self):
        commands = panelFilePermissions.source_commands()
        for name, owner, _ in panelFilePermissions.PRIVATE_FILES:
            self.assertIn('chown %s %s/%s' % (owner, self.panel, name), commands)
        everything = [command for command in commands if 'chown -h root:root' in command]
        self.assertEqual(1, len(everything))
        for name in self.private:
            self.assertIn('-not -path %s/%s' % (self.panel, name), everything[0])

    def test_a_folder_can_be_left_out(self):
        self.run_modes(panelFilePermissions.source_commands('-path %s/configservercsf -prune -o' % self.panel))
        self.assertEqual(0o600, self.mode('configservercsf/keep'))
        self.assertEqual(0o644, self.mode('CyberCP/urls.py'))

    def test_a_file_that_does_not_exist_gets_no_command(self):
        (self.panel / 'secret_key').unlink()
        self.assertFalse([command for command in panelFilePermissions.private_file_commands() if 'secret_key' in command])

    def test_every_routine_uses_the_shared_list(self):
        for name in ('plogical/acl.py', 'plogical/mailUtilities.py', 'mailServer/mailserverManager.py',
                     'plogical/upgrade.py'):
            source = (ROOT / name).read_text()
            self.assertIn('panelFilePermissions.source_commands(', source, name)
            self.assertNotIn('find /usr/local/CyberCP -type f -exec chmod', source, name)
        script = (ROOT / 'upgrade.sh').read_text()
        for name in self.private:
            self.assertIn('-not -path /usr/local/CyberCP/%s' % name, script)
        self.assertNotIn('chown -R root:root /usr/local/CyberCP\n', script)


if __name__ == '__main__':
    unittest.main()
