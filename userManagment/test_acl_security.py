import json
from types import SimpleNamespace
from unittest import mock

from django.test import RequestFactory, SimpleTestCase

from plogical.acl import ACLManager
from userManagment import views
from userManagment.views import submitUserCreation


class UserACLAssignmentSecurityTests(SimpleTestCase):
    @mock.patch('validators.email', return_value=True)
    @mock.patch('userManagment.views.ACLManager.CheckRegEx', return_value=1)
    @mock.patch('userManagment.views.ACLManager.websitesLimitCheck', return_value=1)
    @mock.patch('userManagment.views.ACLManager.loadedACL')
    @mock.patch('userManagment.views.ACL.objects.get')
    @mock.patch('userManagment.views.Administrator')
    def test_non_admin_cannot_create_user_with_custom_admin_acl(
            self, administrator, get_acl, loaded_acl, unused_limit_check,
            unused_regex_check, unused_email_check):
        loaded_acl.return_value = {
            'admin': 0,
            'changeUserACL': 1,
            'createNewUser': 1,
        }
        get_acl.return_value = SimpleNamespace(
            name='custom-admin',
            adminStatus=0,
            config='{"adminStatus": 1}',
        )
        administrator.objects.get.return_value = SimpleNamespace(pk=9)
        request = RequestFactory().post(
            '/users/submitUserCreation',
            data=json.dumps({
                'firstName': 'Site Owner',
                'lastName': 'Account User',
                'email': 'owner@example.com',
                'userName': 'site-owner',
                'password': 'owner-password',
                'websitesLimit': 1,
                'selectedACL': 'custom-admin',
                'securityLevel': 'HIGH',
            }),
            content_type='application/json',
        )
        request.session = {'userID': 9}

        response = submitUserCreation(request)
        body = json.loads(response.content.decode())

        self.assertEqual(body['createStatus'], 0)
        self.assertIn('authorized', body['error_message'])
        self.assertEqual(administrator.call_count, 0)


class RoleOfAnotherAccountTests(SimpleTestCase):
    """A reseller hands out only rights they have, and never acts on an administrator."""

    def setUp(self):
        self.reseller = SimpleNamespace(pk=9, userName='reseller', owner=1, acl=self.role('reseller'), state='ACTIVE')
        self.child = SimpleNamespace(pk=12, userName='child', owner=9, acl=self.role('user'), save=mock.Mock(),
                                     delete=mock.Mock(), state='ACTIVE')
        self.rights = {'admin': 0, 'changeUserACL': 1, 'createWebsite': 1, 'deleteUser': 1}
        self.roles = {'user': self.role('user', createEmail=1), 'less': self.role('less', createWebsite=1),
                      'more': self.role('more', createWebsite=1, remoteBackups=1),
                      'custom-admin': self.role('custom-admin', adminStatus=1)}
        accounts = {9: self.reseller, 'reseller': self.reseller, 'child': self.child}
        for item in (mock.patch.object(views.ACLManager, 'loadedACL', side_effect=lambda pk: self.rights),
                     mock.patch.object(views.ACL.objects, 'get', side_effect=lambda name: self.roles[name]),
                     mock.patch.object(views.Administrator.objects, 'get',
                                       side_effect=lambda pk=None, userName=None: accounts[pk or userName]),
                     mock.patch.object(views, 'phpmyadminAccess')):
            item.start()
            self.addCleanup(item.stop)

    @staticmethod
    def role(name, adminStatus=0, **rights):
        return SimpleNamespace(name=name, adminStatus=adminStatus,
                               config=json.dumps(dict(rights, adminStatus=adminStatus, aiScannerAccess=0)))

    def post(self, view, **data):
        request = RequestFactory().post('/users/', data=json.dumps(data), content_type='application/json')
        request.session = {'userID': 9}
        return json.loads(view(request).content.decode())

    def test_a_role_with_no_more_rights_is_assigned(self):
        for name in ('less', 'user'):
            self.assertEqual(1, self.post(views.changeACLFunc, selectedUser='child', selectedACL=name)['status'], name)
            self.assertIs(self.roles[name], self.child.acl)

    def test_a_role_with_a_right_the_reseller_lacks_is_refused(self):
        for name in ('more', 'custom-admin'):
            self.assertEqual(0, self.post(views.changeACLFunc, selectedUser='child', selectedACL=name)['status'], name)
        self.child.save.assert_not_called()

    def test_the_own_role_is_not_changed(self):
        self.reseller.save = mock.Mock()
        self.assertEqual(0, self.post(views.changeACLFunc, selectedUser='reseller', selectedACL='less')['status'])
        self.reseller.save.assert_not_called()

    def test_an_administrator_assigns_any_role(self):
        for role in self.roles.values():
            self.assertTrue(ACLManager.mayAssignACL({'admin': 1}, role))

    def test_an_account_that_became_an_administrator_is_out_of_reach(self):
        self.child.acl = self.roles['custom-admin']
        self.post(views.changeACLFunc, selectedUser='child', selectedACL='less')
        self.post(views.controlUserState, accountUsername='child', state='SUSPEND')
        self.post(views.submitUserDeletion, accountUsername='child')
        self.post(views.saveModifications, accountUsername='child', firstName='A', lastName='B',
                  email='a@example.com', passwordByPass='new-password')
        self.child.save.assert_not_called()
        self.child.delete.assert_not_called()
