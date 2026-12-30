"""API requests that cover the whole server or other people's accounts: who may make them."""
import importlib.util
import json
import os
from types import SimpleNamespace
import unittest
from unittest import mock

PANEL = all(importlib.util.find_spec(name) for name in ('django', 'bcrypt', 'MySQLdb'))
if PANEL:
    import django
    from django.core.cache import cache
    from django.http import HttpResponse
    from django.test import RequestFactory

    os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'CyberCP.settings')
    django.setup()
    from api import views

TRANSFER = (  # request, its values, the key the other server reads
    ('fetchSSHkey', {}, 'pubKeyStatus'),
    ('fetchAccountsFromRemoteServer', {}, 'fetchStatus'),
    ('remoteTransfer', {'ipAddress': '192.0.2.10', 'port': '22', 'accountsToTransfer': ['example.com']},
     'transferStatus'),
    ('FetchRemoteTransferStatus', {'dir': '1234'}, 'fetchStatus'),
    ('cancelRemoteTransfer', {'dir': '1234'}, 'cancelStatus'),
)


@unittest.skipUnless(PANEL, 'needs the packages of the panel')
class Accounts(unittest.TestCase):
    def setUp(self):
        self.accounts = {name: SimpleNamespace(
            pk=pk, userName=name, owner=owner, api=1, state='ACTIVE', password=name + '-password', token='', twoFA=0,
            firstName=name.title(), lastName='Example', email=name + '@example.com',
            acl=SimpleNamespace(adminStatus=int(name in ('admin', 'second'))), websites_set=mock.Mock(),
            delete=mock.Mock()) for name, pk, owner in (
                ('admin', 1, 1), ('second', 2, 1), ('reseller', 3, 1), ('customer', 4, 3), ('stranger', 5, 1))}

        class Administrator:
            class DoesNotExist(Exception):
                pass
        self.model = Administrator

        def get(userName):
            if userName not in self.accounts:
                raise Administrator.DoesNotExist()
            return self.accounts[userName]
        Administrator.objects = SimpleNamespace(get=get)

        self.acl = mock.Mock()
        self.acl.loadedACL.side_effect = lambda pk: {'admin': int(pk in (1, 2))}
        self.acl.loadErrorJson.side_effect = lambda name, value: HttpResponse(json.dumps(
            {name: value, 'error_message': 'You are not authorized to access this resource.'}))
        self.commands = mock.Mock()
        self.commands.outputExecutioner.side_effect = lambda command: '4321' if 'pid' in command else 'answer'
        self.websites = mock.Mock()
        self.websites.objects.all.return_value = [SimpleNamespace(
            domain='example.com', phpSelection='PHP 8.3', adminEmail='owner@example.com',
            package=SimpleNamespace(packageName='Default'))]
        self.manager, self.s3 = mock.Mock(), mock.Mock()
        self.manager.return_value.submitWebsiteDeletion.return_value = HttpResponse('{"websiteDeleteStatus": 1}')
        self.manager.return_value.createWebsiteAPI.return_value = HttpResponse('{}')
        patches = mock.patch.multiple(
            views, Administrator=Administrator, ACLManager=self.acl, ProcessUtilities=self.commands,
            Websites=self.websites, WebsiteManager=self.manager, S3Backups=self.s3, mailUtilities=mock.Mock(),
            version=mock.Mock(), logging=mock.Mock())
        patches.start()
        self.addCleanup(patches.stop)
        passwords = mock.patch('plogical.hashPassword.check_password', side_effect=lambda stored, given: stored == given)
        passwords.start()
        self.addCleanup(passwords.stop)
        # The wrong passwords of one test are not counted in the next one.
        cache.clear()
        self.addCleanup(cache.clear)
        opened = mock.patch.object(views, 'open', mock.mock_open(), create=True)
        self.opened = opened.start()
        self.addCleanup(opened.stop)
        views.version.objects.get.return_value = SimpleNamespace(currentVersion='3.0', build=22)

    def request(self, name, **data):
        request = RequestFactory().post('/api/' + name, json.dumps(data), content_type='application/json')
        return json.loads(getattr(views, name)(request).content)


class TransferTests(Accounts):
    def test_the_transfer_page_of_another_server_keeps_working(self):
        for account in ('admin', 'second'):
            for name, data, key in TRANSFER:
                answer = self.request(name, username=account, password=account + '-password', **data)
                self.assertEqual(1, answer[key], (account, name, answer))
        self.assertEqual('answer', self.request('fetchSSHkey', username='admin', password='admin-password')['pubKey'])
        self.assertEqual('example.com', json.loads(self.request(
            'fetchAccountsFromRemoteServer', username='admin', password='admin-password')['data'])[0]['website'])
        self.assertEqual(2, self.commands.popenExecutioner.call_count)
        self.assertEqual(2, self.commands.executioner.call_args_list.count(mock.call('kill -KILL 4321')))

    def test_an_account_that_is_no_administrator_is_refused_with_a_correct_password(self):
        for account in ('reseller', 'customer'):
            for name, data, key in TRANSFER:
                answer = self.request(name, username=account, password=account + '-password', **data)
                self.assertEqual(0, answer[key], (account, name))
                self.assertIn('Only an administrator account', answer['error_message'])
                self.assertFalse({'pubKey', 'data', 'dir'} & set(answer))
        self.commands.assert_not_called()
        self.assertEqual([], self.commands.mock_calls)
        self.websites.objects.all.assert_not_called()
        self.opened.assert_not_called()

    def test_a_wrong_password_keeps_the_message_the_page_explains(self):
        for name, data, key in TRANSFER:
            answer = self.request(name, username='admin', password='other', **data)
            self.assertEqual((0, 'Could not authorize access to API.'), (answer[key], answer['error_message']))

    def test_an_account_without_readable_permissions_is_refused(self):
        self.acl.loadedACL.side_effect = KeyError('acl')
        self.assertEqual(0, self.request('fetchSSHkey', username='admin', password='admin-password')['pubKeyStatus'])
        self.assertEqual([], self.commands.mock_calls)

    def test_the_version_is_still_answered_to_every_api_account(self):
        answer = self.request('cyberPanelVersion', username='reseller', password='reseller-password')
        self.assertEqual((1, '3.0', 22), (answer['getVersion'], answer['currentVersion'], answer['build']))


class OtherAccountTests(Accounts):
    def test_account_details_are_for_administrators_the_account_and_its_reseller(self):
        def details(account, wanted):
            return self.request('getUserInfo', adminUser=account, adminPass=account + '-password', username=wanted)
        for account, wanted in (('admin', 'customer'), ('second', 'admin'), ('reseller', 'reseller'),
                                ('reseller', 'customer'), ('customer', 'customer')):
            self.assertEqual((1, wanted + '@example.com'),
                             (details(account, wanted)['status'], details(account, wanted)['email']))
        for account, wanted in (('customer', 'reseller'), ('customer', 'stranger'), ('reseller', 'stranger'),
                                ('reseller', 'admin')):
            self.assertEqual({'status': 0, 'error_message': 'User does not exists.'}, details(account, wanted))
        self.assertEqual(details('admin', 'nobody-here'), details('customer', 'stranger'))

    def deletion(self, account, permission=1, owned=1):
        self.acl.currentContextPermission.return_value = permission
        self.acl.checkOwnership.return_value = owned
        owner = self.accounts['customer']
        owner.delete.reset_mock()
        self.manager.reset_mock()
        self.websites.objects.get.return_value = SimpleNamespace(domain='example.com', admin=owner)
        self.accounts[account].websites_set.all.return_value.count.return_value = 0
        return self.request('deleteWebsite', adminUser=account, adminPass=account + '-password',
                            domainName='example.com'), owner

    def test_website_deletion_changes_nothing_without_permission_and_ownership(self):
        for permission, owned in ((0, 1), (1, 0), (0, 0)):
            answer, owner = self.deletion('stranger', permission, owned)
            self.assertEqual(0, answer['websiteDeleteStatus'])
            owner.delete.assert_not_called()
            self.manager.return_value.submitWebsiteDeletion.assert_not_called()
        self.acl.checkOwnership.assert_called_with('example.com', self.accounts['stranger'], {'admin': 0})

    def test_website_deletion_by_an_authorized_account_removes_the_website_and_no_panel_account(self):
        # An administrator without websites of their own must not cost the owner their account.
        self.accounts['admin'].websites_set.all.return_value.count.return_value = 0
        answer, owner = self.deletion('admin')
        self.assertEqual(1, answer['websiteDeleteStatus'])
        owner.delete.assert_not_called()
        self.manager.return_value.submitWebsiteDeletion.assert_called_once()

    def test_only_an_administrator_starts_the_backup_plans_of_every_account(self):
        with mock.patch.object(views.os.path, 'exists', return_value=True):
            answer = self.request('runAWSBackups', adminUser='reseller', adminPass='reseller-password', randomFile='/x')
            self.assertEqual(0, answer['status'])
            self.s3.assert_not_called()
            answer = self.request('runAWSBackups', adminUser='admin', adminPass='admin-password', randomFile='/x')
            self.assertEqual(1, answer['status'])
            self.s3.return_value.start.assert_called_once_with()


if __name__ == '__main__':
    unittest.main()
