"""The cases of test_account_sessions.py: the panel's own sign-in, middleware and account pages,
with stored sessions in a database in memory.

Run by that file in a process of its own: the database is chosen before Django starts.
"""
import json
import os
import unittest
from unittest import mock

os.environ['DJANGO_SETTINGS_MODULE'] = 'CyberCP.settings'
from django.conf import settings
settings.DATABASES = {'default': {'ENGINE': 'django.db.backends.sqlite3', 'NAME': ':memory:'}}
settings.DATABASE_ROUTERS = []
import django
django.setup()

from django.contrib.sessions.backends.db import SessionStore
from django.contrib.sessions.middleware import SessionMiddleware
from django.contrib.sessions.models import Session
from django.db import connection
from django.http import HttpResponse
from django.test import RequestFactory

from api.views import changeUserPassAPI
from CyberCP import sessionSecurity
from CyberCP.secMiddleware import secMiddleware
from loginSystem.models import ACL, Administrator
from loginSystem.views import verifyLogin
from userManagment.views import controlUserState, saveModifications, submitUserDeletion

with connection.schema_editor() as editor:
    for model in (ACL, Administrator, Session):
        editor.create_model(model)


class Browser:
    """A browser that keeps the panel's session cookie."""

    def __init__(self, address='192.0.2.1'):
        self.address = address
        self.cookie = None

    def copy(self):
        other = Browser(self.address)
        other.cookie = self.cookie
        return other

    def send(self, path, view, body=None):
        factory = RequestFactory()
        request = factory.get(path) if body is None else factory.post(
            path, json.dumps(body), content_type='application/json')
        request.META['REMOTE_ADDR'] = self.address
        if self.cookie:
            request.COOKIES[settings.SESSION_COOKIE_NAME] = self.cookie
        response = SessionMiddleware(secMiddleware(view))(request)
        kept = response.cookies.get(settings.SESSION_COOKIE_NAME)
        if kept is not None:
            self.cookie = kept.value or None
        return response

    def sign_in(self, name, password):
        answer = self.send('/verifyLogin', verifyLogin, {'username': name, 'password': password})
        return json.loads(answer.content)['loginStatus']

    def signed_in(self):
        """Whether a page and an action still reach the panel."""
        page = self.send('/base/', lambda request: HttpResponse('page'))
        action = self.send('/websites/action', lambda request: HttpResponse('done'), {'value': 1})
        if (page.content, action.content) == (b'page', b'done'):
            return True
        assert page.status_code == 302 and b'done' not in action.content, (page.content, action.content)
        return False


class AccountSessionTests(unittest.TestCase):
    def setUp(self):
        for model in (Session, Administrator, ACL):
            model.objects.all()._raw_delete('default')
        chief = ACL.objects.create(name='admin', adminStatus=1, config=json.dumps({'adminStatus': 1}))
        user = ACL.objects.create(name='user', adminStatus=0, config=json.dumps({'adminStatus': 0}))
        self.chief = self.account('chief', chief, 0)
        self.reseller = self.account('reseller', user, self.chief.pk)
        self.first = self.account('first', user, self.reseller.pk)
        self.other = self.account('other', user, self.chief.pk)
        for patch in (mock.patch('plogical.hashPassword.check_password',
                                 side_effect=lambda stored, given: stored == 'stored-' + given),
                      mock.patch('plogical.hashPassword.hash_password', side_effect=lambda given: 'stored-' + given),
                      mock.patch('userManagment.views.phpmyadminAccess'),
                      mock.patch('userManagment.userManager.UserManager'),
                      mock.patch('CyberCP.secMiddleware.logging'),
                      mock.patch.object(Administrator, 'delete', lambda row: Administrator.objects.filter(
                          pk=row.pk)._raw_delete('default'))):
            patch.start()
            self.addCleanup(patch.stop)

    @staticmethod
    def account(name, acl, owner):
        row = Administrator(userName=name, password='stored-old', email=name + '@panel.test', type=1, owner=owner,
                            acl=acl, api=1)
        super(Administrator, row).save()
        return row

    def browser(self, name, password='old'):
        browser = Browser()
        self.assertEqual(1, browser.sign_in(name, password))
        self.assertTrue(browser.signed_in())
        return browser

    @staticmethod
    def modify(browser, name, password=''):
        return json.loads(browser.send('/users/saveModifications', saveModifications, {
            'accountUsername': name, 'firstName': 'F', 'lastName': 'L', 'email': name + '@panel.test',
            'passwordByPass': password}).content)

    def test_password_change_keeps_the_session_it_was_made_in_and_ends_the_others(self):
        here, elsewhere, stranger = self.browser('first'), self.browser('first'), self.browser('other')
        before = here.copy()
        self.assertEqual(1, self.modify(here, 'first', 'new')['saveStatus'])
        self.assertTrue(here.signed_in())
        self.assertTrue(stranger.signed_in())
        self.assertFalse(elsewhere.signed_in())
        # The session goes on under a new key: the former one opens nothing.
        self.assertNotEqual(before.cookie, here.cookie)
        self.assertFalse(before.signed_in())
        self.assertEqual(1, Browser().sign_in('first', 'new'))

    def test_password_changed_by_the_administrator_ends_every_session_of_that_account(self):
        chief, one, two = self.browser('chief'), self.browser('first'), self.browser('first')
        self.assertEqual(1, self.modify(chief, 'first', 'new')['saveStatus'])
        self.assertEqual([True, False, False], [who.signed_in() for who in (chief, one, two)])

    def test_other_changes_of_an_account_end_nothing(self):
        chief, one = self.browser('chief'), self.browser('first')
        cookie = one.cookie
        self.assertEqual(1, self.modify(chief, 'first')['saveStatus'])
        self.assertEqual(1, self.modify(one, 'first')['saveStatus'])
        self.assertEqual((True, cookie), (one.signed_in(), one.cookie))

    def test_password_changed_through_the_api_or_on_the_server(self):
        one = self.browser('first')
        Browser().send('/api/changeUserPassAPI', changeUserPassAPI, {
            'adminUser': 'chief', 'adminPass': 'old', 'websiteOwner': 'first', 'ownerPassword': 'new'})
        self.assertFalse(one.signed_in())
        two = self.browser('first', 'new')
        Administrator.objects.filter(pk=self.first.pk).update(password='stored-newer')
        self.assertFalse(two.signed_in())
        self.assertEqual(1, two.sign_in('first', 'newer'))
        self.assertTrue(two.signed_in())

    def test_suspension_ends_sessions_and_is_checked_on_every_request(self):
        chief, one, other = self.browser('chief'), self.browser('first'), self.browser('other')
        self.assertEqual(1, json.loads(chief.send('/users/controlUserState', controlUserState, {
            'accountUsername': 'first', 'state': 'SUSPEND'}).content)['status'])
        self.assertEqual([True, False, True], [who.signed_in() for who in (chief, one, other)])
        self.assertEqual(0, one.sign_in('first', 'old'))
        # Suspended in the database alone: the check of each request finds it.
        Administrator.objects.filter(pk=self.other.pk).update(state='SUSPENDED')
        refused = other.copy().send('/websites/action', lambda request: HttpResponse('done'), {'value': 1})
        self.assertEqual((sessionSecurity.SUSPENDED, True), tuple(
            json.loads(refused.content)[key] for key in ('error_message', 'sessionExpired')))
        self.assertFalse(other.signed_in())
        chief.send('/users/controlUserState', controlUserState, {'accountUsername': 'first', 'state': 'ACTIVE'})
        self.assertEqual(1, one.sign_in('first', 'old'))
        self.assertTrue(one.signed_in())

    def test_own_account_is_not_suspended(self):
        chief = self.browser('chief')
        answer = json.loads(chief.send('/users/controlUserState', controlUserState, {
            'accountUsername': 'chief', 'state': 'SUSPEND'}).content)
        self.assertEqual(0, answer['status'])
        self.assertEqual('ACTIVE', Administrator.objects.get(pk=self.chief.pk).state)
        self.assertTrue(chief.signed_in())

    def test_deleted_account_and_its_users_are_signed_out(self):
        chief, reseller, first, other = (self.browser(name) for name in ('chief', 'reseller', 'first', 'other'))
        self.assertEqual(1, json.loads(chief.send('/users/submitUserDeletion', submitUserDeletion, {
            'accountUsername': 'reseller'}).content)['deleteStatus'])
        self.assertEqual([True, False, False, True], [who.signed_in() for who in (chief, reseller, first, other)])
        Administrator.objects.filter(pk=self.other.pk)._raw_delete('default')
        self.assertFalse(other.signed_in())

    def test_session_from_before_the_update_goes_on_and_ends_with_a_password_change(self):
        one, two = self.browser('first'), self.browser('first')
        for browser in (one, two):
            stored = SessionStore(browser.cookie)
            stored.pop(sessionSecurity.ACCOUNT_STAMP, None)
            stored.save()
        self.assertTrue(one.signed_in())
        self.assertEqual(sessionSecurity.account_stamp(self.first),
                         SessionStore(one.cookie)[sessionSecurity.ACCOUNT_STAMP])
        # The second one was not used in between.
        self.modify(self.browser('chief'), 'first', 'new')
        self.assertEqual([False, False], [one.signed_in(), two.signed_in()])

    def test_ended_session_does_not_stand_in_the_way_of_a_sign_in_or_the_api(self):
        one = self.browser('first')
        Administrator.objects.filter(pk=self.first.pk).update(password='stored-new')
        api = one.copy()
        self.assertEqual(b'open', api.send('/api/verifyConn', lambda request: HttpResponse('open'), {'a': 1}).content)
        self.assertEqual(b'login page', one.copy().send('/', lambda request: HttpResponse(
            'login page' if 'userID' not in request.session else 'panel')).content)
        self.assertEqual(0, one.copy().sign_in('first', 'old'))
        self.assertEqual(1, one.sign_in('first', 'new'))

    def test_another_account_signs_in_after_a_sign_out_in_the_same_browser(self):
        from loginSystem.views import logout
        one = self.browser('first')
        with mock.patch('loginSystem.views.render', return_value=HttpResponse('bye')):
            one.send('/logout', logout)
        self.assertEqual(1, one.sign_in('other', 'old'))
        self.assertTrue(one.signed_in())

    def test_session_through_the_controller_keeps_its_own_stamp(self):
        session = {'userID': self.first.pk, 'ms_managed': {'stamp': 'x'}}
        sessionSecurity.remember_account(session, self.first)
        self.assertNotIn(sessionSecurity.ACCOUNT_STAMP, session)
        self.assertIsNone(sessionSecurity.login_ended(session, self.first))

    def test_stamp_changes_with_the_password_and_the_account_only(self):
        stamp = sessionSecurity.account_stamp
        self.assertEqual(stamp(self.first), stamp(Administrator.objects.get(pk=self.first.pk)))
        self.assertNotEqual(stamp(self.first), stamp(self.other))
        self.assertNotIn('stored-old', stamp(self.first))

    def test_command_line_callers_have_no_session(self):
        one = self.browser('first')
        sessionSecurity.password_changed({'userID': 1}, self.first)
        self.assertEqual(0, Session.objects.count())
        self.assertFalse(one.signed_in())


if __name__ == '__main__':
    unittest.main()
