"""Wrong passwords and codes are counted, and an answer says nothing about an account before its password was right."""
import json
from types import SimpleNamespace
import unittest
from unittest import mock

import django
from django.apps import apps

if not apps.ready:
    django.setup()

from django.contrib.sessions.backends.signed_cookies import SessionStore
from django.core.cache import cache
from django.test import RequestFactory

from api.views import get_api_admin, loginAPI, verifyConn
from loginSystem import signInLimits as limits
from loginSystem.models import Administrator, SignInAttempt
from loginSystem.views import verifyLogin
from plogical import hashPassword

SECRET = 'JBSWY3DPEHPK3PXP'


class Rows:
    """The table, in memory: what the module asks of it."""

    def __init__(self):
        self.rows, self.number = [], 0

    def create(self, counted_for, moment):
        self.number += 1
        self.rows.append(SimpleNamespace(pk=self.number, counted_for=counted_for, moment=moment))
        return self.rows[-1]

    def filter(self, counted_for=None, pk__in=None, moment__lt=None, moment__gte=None):
        found = [row for row in self.rows if (counted_for is None or row.counted_for == counted_for)
                 and (pk__in is None or row.pk in pk__in) and (moment__lt is None or row.moment < moment__lt)
                 and (moment__gte is None or row.moment >= moment__gte)]
        return SimpleNamespace(count=lambda: len(found), delete=lambda: [self.rows.remove(row) for row in found])


class SignInCase(unittest.TestCase):
    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
        self.now = 1000000
        self.table = Rows()
        self.accounts = {name: SimpleNamespace(
            pk=number, userName=name, password=name + ' password', state='ACTIVE', api=1, twoFA=0, secretKey=SECRET,
            token='') for number, name in enumerate(('admin', 'second', 'third', 'fourth', 'fifth', 'sixth'), 1)}
        self.checked = []
        for item in (
                mock.patch.object(Administrator.objects, 'get', side_effect=self.get),
                mock.patch.object(SignInAttempt, 'objects', self.table),
                mock.patch.object(limits.time, 'time', side_effect=lambda: self.now),
                mock.patch.object(hashPassword, 'check_password', side_effect=self.check),
                mock.patch('loginSystem.views.forget_generated_password_notice')):
            item.start()
            self.addCleanup(item.stop)

    def get(self, userName=None, pk=None):
        for account in self.accounts.values():
            if account.userName == str(userName).lower() or account.pk == pk:
                return account
        raise Administrator.DoesNotExist()

    def check(self, stored, password):
        self.checked.append(stored)
        return stored == password

    def request(self, data, address='192.0.2.1', session=None, **headers):
        request = RequestFactory().post('/verifyLogin', json.dumps(data), content_type='application/json',
                                        REMOTE_ADDR=address, **headers)
        request.session = SessionStore() if session is None else session
        return request

    def sign_in(self, name='admin', password='wrong', address='192.0.2.1', session=None, **data):
        request = self.request(dict(data, username=name, password=password), address, session)
        answer = json.loads(verifyLogin(request).content)
        self.assertEqual(answer['loginStatus'] == 1, 'userID' in request.session)
        return answer['loginStatus'], answer['error_message']


class PageTests(SignInCase):
    def test_ten_wrong_passwords_then_a_wait_also_for_the_right_one(self):
        for _ in range(10):
            self.assertEqual((0, 'login failed.'), self.sign_in())
        self.assertEqual((0, limits.TOO_MANY), self.sign_in(password='admin password'))
        self.assertEqual(10, len(self.checked))
        # The owner, at another address, is not kept out.
        self.assertEqual(1, self.sign_in(password='admin password', address='198.51.100.9')[0])
        # A refused attempt does not make the wait longer.
        self.now += limits.WINDOW + 1
        self.assertEqual(1, self.sign_in(password='admin password')[0])

    def test_another_spelling_of_the_name_is_the_same_account(self):
        for number in range(10):
            self.sign_in(name=('admin', 'ADMIN', 'Admin')[number % 3])
        self.assertEqual((0, limits.TOO_MANY), self.sign_in(name='aDmin'))

    def test_the_right_password_starts_the_count_again(self):
        for _ in range(3):
            for _ in range(9):
                self.sign_in()
            self.assertEqual(1, self.sign_in(password='admin password')[0])
        self.assertEqual(27, len(self.table.rows))  # only those counted for the address

    def test_one_address_has_its_own_limit(self):
        for name in ('admin', 'second', 'third', 'fourth', 'nobody'):
            for _ in range(10):
                self.assertEqual((0, 'login failed.'), self.sign_in(name=name))
        self.assertEqual((0, limits.TOO_MANY), self.sign_in(name='sixth', password='sixth password'))
        self.assertEqual(1, self.sign_in(name='sixth', password='sixth password', address='198.51.100.9')[0])

    def test_visitors_through_a_web_server_on_this_server_do_not_block_each_other(self):
        for name in ('admin', 'second', 'third', 'fourth', 'fifth'):
            for _ in range(15):
                self.assertEqual((0, 'login failed.'), self.sign_in(name=name, address='127.0.0.1'))
        self.assertEqual(1, self.sign_in(password='admin password', address='127.0.0.1')[0])

    def test_an_unknown_name_gets_the_same_answer_and_the_same_work(self):
        self.assertEqual(self.sign_in(), self.sign_in(name='nobody'))
        self.assertEqual(['admin password', limits.NOBODY], self.checked)
        self.assertTrue(limits.NOBODY.startswith('$2b$12$'))

    def test_the_state_of_an_account_is_told_only_after_the_right_password(self):
        self.accounts['admin'].state = 'SUSPENDED'
        self.accounts['second'].twoFA = 1
        self.assertEqual((0, 'login failed.'), self.sign_in())
        self.assertEqual((0, 'login failed.'), self.sign_in(name='second'))
        self.assertEqual((0, 'Account currently suspended.'), self.sign_in(password='admin password'))
        self.assertEqual(2, self.sign_in(name='second', password='second password')[0])

    def test_wrong_codes_are_counted_for_the_account_at_every_address(self):
        self.accounts['admin'].twoFA = 1
        session = SessionStore()
        self.assertEqual(2, self.sign_in(password='admin password', session=session)[0])
        with mock.patch('pyotp.TOTP') as codes:
            codes.return_value.verify.side_effect = lambda code, valid_window: code == '123456'
            for number in range(10):
                self.assertEqual((0, 'Invalid verification code.'), self.sign_in(
                    password='admin password', session=session, twofa='000000', address='192.0.2.%d' % number))
            self.assertEqual((0, limits.TOO_MANY), self.sign_in(
                password='admin password', session=session, twofa='123456', address='192.0.2.99'))
            self.now += limits.WINDOW + 1
            self.assertEqual(1, self.sign_in(password='admin password', session=session, twofa='123456')[0])

    def test_a_missing_table_counts_in_memory(self):
        with mock.patch.object(self.table, 'filter', side_effect=RuntimeError('no such table')), \
                mock.patch.object(self.table, 'create', side_effect=RuntimeError('no such table')):
            for _ in range(10):
                self.assertEqual((0, 'login failed.'), self.sign_in())
            self.assertEqual((0, limits.TOO_MANY), self.sign_in(password='admin password'))
            self.assertEqual(1, self.sign_in(password='admin password', address='198.51.100.9')[0])

    def test_reading_the_address_is_no_attempt(self):
        request = RequestFactory().get('/verifyLogin')
        request.session = SessionStore()
        self.assertEqual(0, json.loads(verifyLogin(request).content)['loginStatus'])
        self.assertEqual([], self.table.rows)


class APITests(SignInCase):
    def conn(self, name='admin', password='wrong'):
        return verifyConn(self.request({'adminUser': name, 'adminPass': password}))

    def test_every_way_in_shares_one_count(self):
        for _ in range(4):
            self.assertEqual(401, self.conn().status_code)
            self.assertIsNone(get_api_admin(self.request({}), {'adminUser': 'admin', 'adminPass': 'wrong'})[0])
        for _ in range(2):
            self.assertEqual((0, 'login failed.'), self.sign_in())
        self.assertEqual(429, self.conn(password='admin password').status_code)
        self.assertEqual(429, get_api_admin(
            self.request({}), {'adminUser': 'admin', 'adminPass': 'admin password'})[1].status_code)
        request = RequestFactory().post('/api/loginAPI', {'username': 'admin', 'password': 'admin password'},
                                        REMOTE_ADDR='192.0.2.1')
        request.session = SessionStore()
        self.assertEqual(429, loginAPI(request).status_code)
        self.assertNotIn('userID', request.session)

    def test_no_answer_tells_which_names_exist(self):
        self.accounts['second'].api = 0
        self.accounts['third'].state = 'SUSPENDED'
        answers = {(self.conn(name).status_code, self.conn(name).content) for name in ('admin', 'nobody', 'second', 'third')}
        self.assertEqual(1, len(answers))
        self.assertEqual(401, self.conn('second', 'second password').status_code)
        self.assertEqual(401, self.conn('third', 'third password').status_code)

    def test_the_right_password_is_accepted_however_often(self):
        for _ in range(30):
            admin, error = get_api_admin(self.request({}), {'adminUser': 'admin', 'adminPass': 'admin password'})
            self.assertIs(self.accounts['admin'], admin)
        self.assertEqual([], self.table.rows)

    def test_the_access_key_needs_no_password_check(self):
        with mock.patch('api.views.api_token_matches', return_value=True):
            admin, error = get_api_admin(self.request({}, HTTP_AUTHORIZATION='key'), {'adminUser': 'admin'})
        self.assertIs(self.accounts['admin'], admin)
        self.assertEqual([], self.checked)


class TableTests(unittest.TestCase):
    def test_the_upgrade_makes_the_table_of_the_model(self):
        with open('plogical/upgrade.py') as file:
            source = file.read()
        made = source.split('CREATE TABLE `loginSystem_signinattempt`', 1)[1].split('except', 1)[0]
        self.assertEqual('loginSystem_signinattempt', SignInAttempt._meta.db_table)
        for field in SignInAttempt._meta.fields:
            self.assertIn('`%s` ' % field.column, made)


if __name__ == '__main__':
    unittest.main()
