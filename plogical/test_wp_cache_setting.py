import os
import unittest

from plogical.wpCacheSetting import lscache_active, lscache_command, lscache_status_command

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PHP = '/usr/local/lsws/lsphp83/bin/php'


class LscacheSwitchTests(unittest.TestCase):
    def test_on_installs_when_missing_and_activates(self):
        command = lscache_command('user1', PHP, '/home/a.com/public_html', 1)
        self.assertIn('/usr/bin/wp plugin install litespeed-cache --activate ', command)
        self.assertNotIn('--force', command)

    def test_off_only_deactivates(self):
        for value in (0, None, False):
            self.assertIn('/usr/bin/wp plugin deactivate litespeed-cache ',
                          lscache_command('user1', PHP, '/home/a.com/public_html', value))

    def test_commands_run_as_the_site_user_with_quoted_values(self):
        for command in (lscache_command('user1', PHP, '/home/a.com/public html', 1),
                        lscache_status_command('user1', PHP, '/home/a.com/public html')):
            self.assertTrue(command.startswith('sudo -u user1 %s ' % PHP))
            self.assertTrue(command.endswith("--path='/home/a.com/public html'"))

    def test_state_is_read_from_the_plugin_status(self):
        self.assertTrue(lscache_active('Plugin litespeed-cache details:\n    Name: LiteSpeed Cache\n    Status: Active\n'))
        self.assertFalse(lscache_active('Plugin litespeed-cache details:\n    Status: Inactive\n'))
        self.assertFalse(lscache_active("Error: The 'litespeed-cache' plugin could not be found."))
        self.assertFalse(lscache_active(None))


class CyberEdgeIsGoneTests(unittest.TestCase):
    def test_no_page_script_or_panel_code_offers_cyberedge(self):
        found = []
        for folder in ('baseTemplate', 'plogical', 'websiteFunctions'):
            for base, _, names in os.walk(os.path.join(ROOT, folder)):
                for name in names:
                    if name.startswith('test_') or not name.endswith(('.py', '.html', '.js', '.css')):
                        continue
                    path = os.path.join(base, name)
                    with open(path, encoding='utf-8', errors='replace') as handle:
                        if 'cyberedge' in handle.read().lower():
                            found.append(os.path.relpath(path, ROOT))
        self.assertEqual([], found)


if __name__ == '__main__':
    unittest.main()
