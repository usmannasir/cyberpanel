"""The domain alias form: what of a request reaches the worker's command line."""
import json
import shlex
from types import SimpleNamespace
import unittest
from unittest import mock

from plogical.test_child_domain_conversion import load_method


class AliasCreationTests(unittest.TestCase):
    def setUp(self):
        self.acl, self.executor = mock.Mock(), mock.Mock()
        self.acl.checkOwnership.return_value = 1
        self.acl.loadErrorJson.side_effect = lambda name, value: {name: value, 'error_message': 'Not authorized'}
        self.executor.outputExecutioner.return_value = '1,None'
        self.admin = SimpleNamespace(email='owner@example.com', userName='owner')
        self.environment = dict(
            ACLManager=self.acl, ProcessUtilities=self.executor, json=json, shlex=shlex, HttpResponse=json.loads,
            Administrator=SimpleNamespace(objects=SimpleNamespace(get=lambda pk: self.admin)),
            validators=SimpleNamespace(domain=lambda value: '.' in value),
            virtualHostUtilities=SimpleNamespace(cyberPanel='/usr/local/CyberCP'),
            logging=mock.Mock())
        self.create = load_method('websiteFunctions/website.py', 'WebsiteManager', 'submitAliasCreation',
                                  self.environment)

    def submit(self, **changes):
        data = {'masterDomain': 'example.com', 'aliasDomain': 'example.net', 'ssl': 0}
        data.update(changes)
        return self.create(SimpleNamespace(), 7, data)

    def command(self):
        self.executor.outputExecutioner.assert_called_once()
        return self.executor.outputExecutioner.call_args[0][0]

    def test_the_form_and_its_switch_work_as_before(self):
        for sent, expected in ((1, '1'), (0, '0'), ('1', '1'), ('0', '0'), (True, '1'), (False, '0')):
            self.executor.outputExecutioner.reset_mock()
            self.assertEqual(1, self.submit(ssl=sent)['createAliasStatus'], sent)
            self.assertEqual([
                '/usr/local/CyberCP/bin/python', '/usr/local/CyberCP/plogical/virtualHostUtilities.py',
                'createAlias', '--masterDomain', 'example.com', '--aliasDomain', 'example.net', '--ssl', expected,
                '--sslPath', '/home/example.com/public_html', '--administratorEmail', 'owner@example.com',
                '--websiteOwner', 'owner'], shlex.split(self.command()))

    def test_any_other_value_of_the_switch_is_refused(self):
        for value in (2, -1, 1.5, None, '', 'yes', '1 ', '1\n', [1], [], {}, {'on': 1}, [[1]]):
            response = self.submit(ssl=value)
            self.assertEqual(0, response['createAliasStatus'], repr(value))
            self.assertEqual('Invalid SSL option.', response['error_message'])
        self.executor.outputExecutioner.assert_not_called()

    def test_an_alias_that_is_no_name_is_refused(self):
        for value in (None, 5, ['example.net'], {'name': 'example.net'}, 'no-dot'):
            self.assertEqual(0, self.submit(aliasDomain=value)['createAliasStatus'], repr(value))
        self.executor.outputExecutioner.assert_not_called()

    def test_every_value_is_one_word_of_the_command(self):
        self.admin = SimpleNamespace(email='two words@example.com', userName='site owner')
        self.submit(masterDomain='exa mple.com')
        words = shlex.split(self.command())
        for name, value in (('--masterDomain', 'exa mple.com'), ('--sslPath', '/home/exa mple.com/public_html'),
                            ('--administratorEmail', 'two words@example.com'), ('--websiteOwner', 'site owner')):
            self.assertEqual(value, words[words.index(name) + 1])

    def test_another_users_website_is_refused(self):
        self.acl.checkOwnership.return_value = 0
        self.assertEqual({'createAliasStatus': 0, 'error_message': 'Not authorized'}, self.submit())
        self.executor.outputExecutioner.assert_not_called()


class RepositorySetupTests(unittest.TestCase):
    def test_the_names_of_the_account_stay_one_value(self):
        executor, acl = mock.Mock(), mock.Mock()
        acl.checkOwnership.return_value = 1
        executor.outputExecutioner.return_value = 'Initialized empty Git repository in /home/example.com'
        website = SimpleNamespace(externalApp='examp1234')
        setup = load_method('websiteFunctions/website.py', 'WebsiteManager', 'initRepo', dict(
            ACLManager=acl, ProcessUtilities=executor, json=json, shlex=shlex, HttpResponse=json.loads,
            Administrator=mock.Mock(), Websites=SimpleNamespace(objects=SimpleNamespace(get=lambda domain: website))))
        manager = SimpleNamespace(folderCheck=lambda: 1, masterDomain='example.com', adminEmail='a b@example.com',
                                  firstName='Ada "Countess"', lastName='Lovelace')
        self.assertEqual(1, setup(manager, 7, {'domain': 'example.com', 'folder': '/home/example.com/my site'})['status'])
        commands = [shlex.split(call[0][0]) for call in executor.executioner.call_args_list]
        git = ['git', '-C', '/home/example.com/my site', 'config', '--local']
        self.assertEqual([git + ['user.email', 'a b@example.com'],
                          git + ['user.name', 'Ada "Countess" Lovelace']], commands)
        self.assertTrue(all(call[0][1] == 'examp1234' for call in executor.executioner.call_args_list))

    def test_a_commit_message_stays_one_value(self):
        executor, acl = mock.Mock(), mock.Mock()
        acl.checkOwnership.return_value = 1
        acl.FetchExternalApp.return_value = 'examp1234'
        executor.outputExecutioner.return_value = 'nothing to commit'
        commit = load_method('websiteFunctions/website.py', 'WebsiteManager', 'commitChanges', dict(
            ACLManager=acl, ProcessUtilities=executor, json=json, shlex=shlex, HttpResponse=json.loads,
            Administrator=mock.Mock(), GitLogs=mock.Mock()))
        manager = SimpleNamespace(folderCheck=lambda: 1, commands='NONE', masterWebsite=None)
        commit(manager, 7, {'domain': 'example.com', 'folder': '/home/example.com/public_html',
                            'commitMessage': "Price is 5 dollars, it's final"})
        words = [shlex.split(call[0][0]) for call in executor.outputExecutioner.call_args_list
                 if ' commit ' in call[0][0]]
        self.assertEqual([['git', '-C', '/home/example.com/public_html', 'commit', '-m',
                           "Price is 5 dollars, it's final"]], words)
        self.assertTrue(all(call[0][1] == 'examp1234' for call in executor.outputExecutioner.call_args_list))


if __name__ == '__main__':
    unittest.main()
