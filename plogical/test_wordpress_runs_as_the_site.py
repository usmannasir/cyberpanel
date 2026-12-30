"""WordPress commands that the panel starts by itself run as the website's user, never as root."""
import json
import shlex
import sys
from types import SimpleNamespace
import unittest
from unittest import mock

import django
from django.apps import apps

if not apps.ready:
    django.setup()

from cloudAPI import cloudManager
from plogical import IncScheduler as scheduler
from plogical.wordpressInstallerUtilities import site_wordpress_command


class WordPressRunsAsTheSiteTests(unittest.TestCase):
    def setUp(self):
        self.commands = mock.Mock()
        self.commands.outputExecutioner.return_value = '7.0.2'
        website = SimpleNamespace(domain='shop.example', externalApp='shop1234')
        self.websites = mock.Mock()
        self.websites.objects.get.return_value = website

    def updates(self, **config):
        deployment = SimpleNamespace(config=json.dumps(dict({'domainName': 'shop.example'}, **config)))
        models = SimpleNamespace(WPDeployments=SimpleNamespace(objects=SimpleNamespace(all=lambda: [deployment])))
        with mock.patch.object(scheduler, 'ProcessUtilities', self.commands), \
                mock.patch.object(scheduler, 'Websites', self.websites), \
                mock.patch.dict(sys.modules, {'cloudAPI.models': models}):
            scheduler.IncScheduler.WPUpdates()
        return [(shlex.split(call[0][0]), call[0][1]) for call in self.commands.executioner.call_args_list]

    def test_scheduled_updates(self):
        path = '--path=/home/shop.example/public_html'
        self.assertEqual([
            (['wp', 'core', 'update', '--minor', path], 'shop1234'),
            (['wp', 'plugin', 'update', '--all', '--minor', path], 'shop1234'),
            (['wp', 'theme', 'update', '--all', '--minor', path], 'shop1234')],
            self.updates(updates='Minor and Security Updates', pluginUpdates='Enabled', themeUpdates='Enabled'))

    def test_a_website_that_is_gone_runs_nothing(self):
        self.websites.objects.get.side_effect = LookupError('gone')
        self.assertEqual([], self.updates(updates='All (minor and major)', pluginUpdates='Enabled',
                                          themeUpdates='Enabled'))

    def test_looking_for_wordpress(self):
        with mock.patch.object(cloudManager, 'ProcessUtilities', self.commands), \
                mock.patch.object(cloudManager, 'Websites', self.websites):
            manager = cloudManager.CloudManager({'domainName': 'shop.example'})
            self.assertEqual(1, json.loads(manager.WPScan().content)['status'])
        self.assertEqual('shop1234', self.commands.outputExecutioner.call_args[0][1])

    def test_no_routine_gives_wordpress_to_root(self):
        self.assertNotIn('allow-root', site_wordpress_command('shop.example', 'core', 'version'))
        for module in ('plogical/IncScheduler.py', 'plogical/backupUtilities.py', 'cloudAPI/cloudManager.py'):
            with open(module) as file:
                lines = [line for line in file if 'allow-root' in line and '--path' in line and not line.strip().startswith('#')]
            self.assertEqual([], lines, module)


if __name__ == '__main__':
    unittest.main()
