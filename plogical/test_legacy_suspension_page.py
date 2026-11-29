"""The page that websites suspended by CyberPanel 3.0.7 or older show survives an upgrade.

Importing upgrade.py starts database work, so the helpers are taken from its
source. Runs on Python 3.6 (AlmaLinux 8) as well.
"""
import ast
import os
from pathlib import Path
import re
import shutil
import stat
import tempfile
import types
import unittest

SOURCE = Path(__file__).with_name('upgrade.py').read_text(encoding='utf-8')
TREE = ast.parse(SOURCE)
NAMES = {'restore_legacy_suspension_page', '_copy_path', 'preserve_installation_state'}


def _wanted(node):
    if isinstance(node, ast.FunctionDef):
        return node.name in NAMES
    return isinstance(node, ast.Assign) and any(
        isinstance(target, ast.Name) and target.id in NAMES for target in node.targets)


helpers = types.ModuleType('legacy_suspension_page_under_test')
helpers.__dict__.update(os=os, re=re, shutil=shutil)
module_tree = ast.Module(body=[node for node in TREE.body if _wanted(node)])
if 'type_ignores' in ast.Module._fields:
    module_tree.type_ignores = []
exec(compile(module_tree, 'upgrade.py', 'exec'), helpers.__dict__)
restore = helpers.restore_legacy_suspension_page

# The block 3.0.7 put in front of a suspended website's vhost.conf (websiteFunctions/website.py).
LEGACY_BLOCK = '''# Website Suspension Configuration
context /{
  location                        $DOC_ROOT/
  allowBrowse                     1
}

context /cyberpanel_suspension_page.html {
  location                        /usr/local/CyberCP/websiteFunctions/suspension.html
  accessible                      1
  extraHeaders                    X-Frame-Options: DENY
  allowBrowse                     1
}
# End Website Suspension Configuration
'''
# The block of the present release (plogical/websiteSuspension.py, no legacy page).
CURRENT_BLOCK = '''# Website Suspension Configuration
context /cyberpanel_suspension_page.html {
  location /usr/local/CyberCP/websiteFunctions/suspension-default.html
  accessible 1
  allowBrowse 1
}
# End Website Suspension Configuration
'''


class LegacySuspensionPageTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.staged = self.root / 'staged'
        self.default = self.staged / 'websiteFunctions' / 'suspension-default.html'
        self.default.parent.mkdir(parents=True)
        self.default.write_text('<h1>Website suspended</h1>\n', encoding='utf-8')
        self.page = self.staged / 'websiteFunctions' / 'suspension.html'
        self.vhosts = self.root / 'vhosts'
        self.vhosts.mkdir()

    def vhost(self, name, text):
        path = self.vhosts / name / 'vhost.conf'
        path.parent.mkdir()
        path.write_text(text + 'docRoot $VH_ROOT/public_html\n', encoding='utf-8')

    def run_restore(self):
        return restore(str(self.staged), str(self.vhosts))

    def test_missing_page_named_by_a_suspended_website_is_put_back(self):
        self.vhost('active.example', '')
        self.vhost('old.example', LEGACY_BLOCK)
        self.assertTrue(self.run_restore())
        self.assertEqual(self.default.read_bytes(), self.page.read_bytes())
        self.assertEqual(0o644, stat.S_IMODE(self.page.stat().st_mode))

    def test_page_is_not_created_when_no_website_names_it(self):
        self.vhost('active.example', '')
        self.vhost('new.example', CURRENT_BLOCK)
        self.vhost('commented.example', '#  location /usr/local/CyberCP/websiteFunctions/suspension.html\n')
        self.assertFalse(self.run_restore())
        self.assertFalse(os.path.lexists(str(self.page)))

    def test_page_carried_across_is_left_as_it_is(self):
        self.vhost('old.example', LEGACY_BLOCK)
        self.page.write_text('administrator page\n', encoding='utf-8')
        os.chmod(str(self.page), 0o600)
        self.assertFalse(self.run_restore())
        self.assertEqual('administrator page\n', self.page.read_text(encoding='utf-8'))
        self.assertEqual(0o600, stat.S_IMODE(self.page.stat().st_mode))

    def test_tree_without_a_default_page_creates_nothing(self):
        self.vhost('old.example', LEGACY_BLOCK)
        self.default.unlink()
        self.assertFalse(self.run_restore())
        self.assertFalse(os.path.lexists(str(self.page)))

    def test_server_without_websites(self):
        shutil.rmtree(str(self.vhosts))
        self.assertFalse(self.run_restore())
        self.assertFalse(os.path.lexists(str(self.page)))

    def test_folders_without_a_vhost_file_and_undecodable_bytes_are_read_safely(self):
        (self.vhosts / 'empty.example').mkdir()
        binary = self.vhosts / 'binary.example' / 'vhost.conf'
        binary.parent.mkdir()
        binary.write_bytes(b'\xff\xfe' + LEGACY_BLOCK.encode('utf-8'))
        self.assertTrue(self.run_restore())

    def test_page_of_the_installation_is_carried_across_the_source_swap(self):
        current = self.root / 'CyberCP'
        installed = current / 'websiteFunctions' / 'suspension.html'
        installed.parent.mkdir(parents=True)
        installed.write_text('administrator page\n', encoding='utf-8')
        os.chmod(str(installed), 0o640)
        backup = self.root / 'backup' / 'suspension.html'
        backup.parent.mkdir()
        shutil.copy2(str(installed), str(backup))
        self.vhost('old.example', LEGACY_BLOCK)
        helpers.preserve_installation_state(str(current), str(self.staged), {str(installed): str(backup)})
        self.assertFalse(self.run_restore())
        self.assertEqual('administrator page\n', self.page.read_text(encoding='utf-8'))
        self.assertEqual(0o640, stat.S_IMODE(self.page.stat().st_mode))


class UpgradeWiringTests(unittest.TestCase):
    @staticmethod
    def method(name):
        upgrade = next(node for node in TREE.body if isinstance(node, ast.ClassDef) and node.name == 'Upgrade')
        return next(node for node in upgrade.body if isinstance(node, ast.FunctionDef) and node.name == name)

    def test_backup_of_critical_files_includes_the_page(self):
        body = self.method('backupCriticalFiles')
        assigned = next(node.value for node in ast.walk(body) if isinstance(node, ast.Assign) and any(
            isinstance(target, ast.Name) and target.id == 'custom_configs' for target in node.targets))
        expression = ast.Expression(body=assigned)
        paths = eval(compile(expression, 'upgrade.py', 'eval'), dict(helpers.__dict__))
        self.assertIn('/usr/local/CyberCP/websiteFunctions/suspension.html', paths)

    def source(self, name):
        node = self.method(name)
        lines = SOURCE.splitlines(True)
        end = max(getattr(child, 'lineno', node.lineno) for child in ast.walk(node))
        return ''.join(lines[node.lineno - 1:end])

    def test_shared_step_reads_the_websites_of_the_server(self):
        self.assertIn("restore_legacy_suspension_page(root, '/usr/local/lsws/conf/vhosts')",
                      self.source('restoreLegacySuspensionPage'))

    def test_page_is_restored_before_the_bundle_step_restarts_openlitespeed(self):
        body = self.source('upgrade')
        restored = body.index("Upgrade.restoreLegacySuspensionPage('/usr/local/CyberCP')")
        self.assertLess(restored, body.index('Upgrade.installCustomOLSBinaries('))
        self.assertLess(body.index("has_ols = os.path.exists('/usr/local/lsws/bin/openlitespeed')"), restored)

    def test_staged_tree_is_checked_after_private_state_and_before_activation(self):
        body = self.source('downloadAndUpgrade')
        preserved = body.index('preserve_installation_state(installation, staged, backed_up_files)')
        restored = body.index('Upgrade.restoreLegacySuspensionPage(staged)')
        activated = body.index('activate_source(installation, staged)')
        self.assertLess(preserved, restored)
        self.assertLess(restored, activated)


if __name__ == '__main__':
    unittest.main()
