"""The panel's Python packages belong to root after an install and after an upgrade.

Root's scheduled jobs and the web terminal load them, so no other account may
be able to change them.
"""
import os
import re
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPTS = ('cyberpanel.sh', 'cyberpanel_upgrade.sh', 'fix_cyberpanel_install.sh')
OWNER_LINE = 'chown -hR root:root /usr/local/CyberCP/lib /usr/local/CyberCP/lib64'
MODE_LINE = 'chmod -R go-w /usr/local/CyberCP/lib'
PACKAGES = re.compile(r'/usr/local/CyberCP/(lib|lib64|bin)\b')


def read(name):
    with open(os.path.join(ROOT, name), encoding='utf-8') as handle:
        return handle.read()


def commands(text):
    return [line.strip() for line in text.splitlines() if line.strip() and not line.strip().startswith('#')]


class PythonPackagesOwnerTests(unittest.TestCase):

    def test_every_script_hands_the_packages_to_root(self):
        for name in SCRIPTS:
            lines = commands(read(name))
            self.assertEqual(1, len([line for line in lines if line.startswith(OWNER_LINE)]), name)
            self.assertEqual(1, len([line for line in lines if line.startswith(MODE_LINE)]), name)

    def test_no_script_gives_the_packages_to_another_account(self):
        for name in SCRIPTS:
            for line in commands(read(name)):
                if 'chown' in line and PACKAGES.search(line):
                    self.assertIn('root:root', line, '%s: %s' % (name, line))
                if 'chmod' in line and PACKAGES.search(line):
                    self.assertIsNone(re.search(r'chmod\s+(-R\s+)?(777|775|o\+w|g\+w|a\+w|ugo\+w)', line),
                                      '%s: %s' % (name, line))

    def test_nothing_is_installed_into_the_packages_after_the_owner_is_set(self):
        for name in ('cyberpanel_upgrade.sh', 'fix_cyberpanel_install.sh'):
            text = read(name)
            after = text[text.index(OWNER_LINE):]
            self.assertIsNone(re.search(r'pip3? install|Install_Panel_Runtime_Requirements /usr/local/CyberCP|'
                                        r'-m venv|virtualenv +[-/]', after), name)

    def test_the_upgrade_sets_the_owner_after_the_packages_are_installed(self):
        text = read('cyberpanel_upgrade.sh')
        self.assertLess(text.index('Install_Panel_Runtime_Requirements /usr/local/CyberCP/bin/python'),
                        text.index(OWNER_LINE))

    def test_the_panel_never_hands_a_folder_of_the_packages_to_its_own_account(self):
        found = []
        for base, folders, files in os.walk(ROOT):
            folders[:] = [folder for folder in folders if folder not in ('.git', 'node_modules', '__pycache__')]
            for name in files:
                if not name.endswith('.py') or name.startswith('test_'):
                    continue
                path = os.path.join(base, name)
                with open(path, encoding='utf-8', errors='replace') as handle:
                    for number, line in enumerate(handle, 1):
                        if 'chown' in line and 'cyberpanel' in line and PACKAGES.search(line):
                            found.append('%s:%d' % (os.path.relpath(path, ROOT), number))
        self.assertEqual([], found)

    def test_the_panel_upgrade_sets_root_as_owner_of_the_whole_panel_folder(self):
        from plogical import panelFilePermissions
        commands_run = panelFilePermissions.source_commands()
        owner = [command for command in commands_run if 'chown -h root:root' in command]
        self.assertEqual(1, len(owner))
        self.assertTrue(owner[0].startswith('find /usr/local/CyberCP '))
        self.assertNotIn('/usr/local/CyberCP/lib', owner[0])


if __name__ == '__main__':
    unittest.main()
