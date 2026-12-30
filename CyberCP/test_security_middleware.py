import unittest
import json
from unittest import mock

from django.http import HttpResponse
from django.test import RequestFactory

from CyberCP.secMiddleware import secMiddleware


class SecurityMiddlewareTests(unittest.TestCase):

    def test_content_security_policy_is_emitted_as_one_complete_header(self):
        request = RequestFactory().get('/')
        request.session = {}
        response = secMiddleware(lambda unused_request: HttpResponse('ok'))(request)
        policy = response['Content-Security-Policy']

        self.assertIn("default-src 'self'", policy)
        self.assertIn("script-src 'self'", policy)
        self.assertIn('connect-src *', policy)
        self.assertIn("object-src 'none'", policy)
        self.assertIn("base-uri 'self'", policy)
        self.assertIn("frame-ancestors 'self'", policy)

    def test_login_password_allows_common_special_characters(self):
        request = RequestFactory().post(
            '/verifyLogin',
            data=json.dumps({
                'username': 'admin',
                'password': "valid$pass|with;special&chars",
            }),
            content_type='application/json',
        )
        request.session = {}

        response = secMiddleware(
            lambda unused_request: HttpResponse('login-view-reached')
        )(request)

        self.assertEqual(b'login-view-reached', response.content)

    def test_login_username_keeps_command_character_validation(self):
        request = RequestFactory().post(
            '/verifyLogin',
            data=json.dumps({
                'username': 'admin;touch /tmp/example',
                'password': 'valid-password',
            }),
            content_type='application/json',
        )
        request.session = {}

        response = secMiddleware(
            lambda unused_request: HttpResponse('login-view-reached')
        )(request)

        self.assertNotEqual(b'login-view-reached', response.content)
        self.assertIn(b'potentially dangerous characters', response.content)

    def test_database_password_allows_special_characters_on_account_endpoints(self):
        for path in (
            '/dataBases/submitDBCreation',
            '/dataBases/changePassword',
        ):
            request = RequestFactory().post(
                path,
                data=json.dumps({
                    'dbUserName': 'site_user',
                    'dbPassword': "valid $pass|with;'special&chars",
                }),
                content_type='application/json',
            )
            request.session = {'userID': 1}

            response = secMiddleware(
                lambda unused_request: HttpResponse('database-view-reached')
            )(request)

            self.assertEqual(b'database-view-reached', response.content)

    def test_database_password_exemption_does_not_cover_other_fields(self):
        request = RequestFactory().post(
            '/dataBases/submitDBCreation',
            data=json.dumps({
                'dbName': 'site;DROP_DATABASE',
                'dbPassword': 'valid$password',
            }),
            content_type='application/json',
        )
        request.session = {'userID': 1}

        response = secMiddleware(
            lambda unused_request: HttpResponse('database-view-reached')
        )(request)

        self.assertNotEqual(b'database-view-reached', response.content)

    def firewall_request(self, path, fields):
        request = RequestFactory().post(path, data=json.dumps(fields),
                                        content_type='application/json')
        request.session = {'userID': 1}
        return secMiddleware(lambda unused: HttpResponse('firewall-view-reached'))(request)

    def test_firewall_source_fields_allow_valid_ipv4_and_ipv6(self):
        for path in ('/firewall/addRule', '/firewall/deleteRule'):
            for address in ('192.0.2.44/32', '2001:db8::/64',
                            '2001:db8:1234:5678:90ab:cdef:1234:5678/128'):
                with self.subTest(path=path, address=address):
                    response = self.firewall_request(path, {'ruleIP':address})
                    self.assertEqual(response.content,b'firewall-view-reached')
                    self.assertEqual(response['X-Content-Type-Options'],'nosniff')

    def test_firewall_source_validation_rejects_metacharacters_and_invalid_types(self):
        for address in ('2001:db8::1;id','2001:db8::1|id','$(id)',
                        '2001:db8::1\\n','fe80::1%eth0','[2001:db8::1]',
                        '2001:db8::1/129','foo:bar', None, 0, ['2001:db8::1']):
            with self.subTest(address=address):
                response = self.firewall_request('/firewall/addRule',{'ruleIP':address})
                self.assertNotEqual(response.content,b'firewall-view-reached')
                self.assertIn(b'valid IPv4 or IPv6',response.content)

    def test_firewall_source_allowance_does_not_cover_other_fields_or_routes(self):
        cases = [
            ('/firewall/addRule',{'ruleName':'qa:bad','ruleIP':'2001:db8::1'}),
            ('/firewall/addRule',{'rulePort':'15433;id','ruleIP':'2001:db8::1'}),
            ('/firewall/addRule',{'ruleProtocol':'tcp;id','ruleIP':'2001:db8::1'}),
            ('/firewall/other',{'ruleIP':'2001:db8::1'}),
            ('/firewall/addRuleExtra',{'ruleIP':'2001:db8::1'}),
        ]
        for path, fields in cases:
            with self.subTest(path=path, fields=fields):
                self.assertNotEqual(self.firewall_request(path,fields).content,
                                    b'firewall-view-reached')


class BodyTests(unittest.TestCase):
    """How much a request may bring, and what is read of it."""

    def answer(self, path, length, session=None):
        request = RequestFactory().post(path, data=b'', content_type='application/json')
        request.session = {} if session is None else session
        request.META['CONTENT_LENGTH'] = str(length)

        def read(*unused):
            raise AssertionError('the body was read')
        request._stream = type('Stream', (), {'read': read, 'readline': read})()
        return secMiddleware(lambda unused: HttpResponse('view'))(request)

    def test_a_request_without_sign_in_is_refused_unread(self):
        for length in (1, 2 ** 31):
            response = self.answer('/websites/submitWebsiteCreation', length)
            self.assertIn(b'need session', response.content)

    def test_too_much_for_an_address_that_needs_no_sign_in_is_refused_unread(self):
        for path, limit in (
                ('/', secMiddleware.SMALL_BODY), ('/verifyLogin', secMiddleware.SMALL_BODY),
                ('/webmail/api/login', secMiddleware.SMALL_BODY), ('/backup/localInitiate', secMiddleware.SMALL_BODY),
                ('/api/verifyConn', secMiddleware.LARGE_BODY), ('/cloudAPI/', secMiddleware.LARGE_BODY),
                ('/websites/site.example/webhook', secMiddleware.LARGE_BODY)):
            self.assertEqual(413, self.answer(path, limit + 1).status_code, path)
            self.assertEqual(413, self.answer(path, limit + 1, {'userID': 1}).status_code, path)

    def test_a_length_that_is_no_number_counts_as_none(self):
        self.assertEqual(302, self.answer('/base/', 'many').status_code)


class NestedValueTests(unittest.TestCase):
    """A value is checked wherever it is in the request."""

    def reached(self, path, data):
        request = RequestFactory().post(path, data=json.dumps(data), content_type='application/json')
        request.session = {'userID': 1}
        with mock.patch('CyberCP.secMiddleware.logging.writeToFile') as log:
            response = secMiddleware(lambda unused: HttpResponse('view'))(request)
        self.logged = ' '.join(str(call[0][0]) for call in log.call_args_list)
        return response.content == b'view'

    def test_values_and_names_inside_lists_and_objects(self):
        for bad in ('a;b', 'a|b', 'a$b', 'a`b', 'a\nb'):
            for value in ({'x': bad}, {bad: 'x'}, [{'x': bad}], [['x', [bad]]], {'x': {'y': ['z', bad]}}):
                for path in ('/websites/saveSomething', '/cloudAPI/', '/docker/saveContainerSettings'):
                    self.assertFalse(self.reached(path, {'value': value, 'secret': 'my password'}), (path, value))
                    self.assertIn("'value'", self.logged)
                    self.assertNotIn('my password', self.logged)

    def test_ordinary_lists_and_objects_pass(self):
        for value in ({'x': 'plain text', 'y': 5, 'z': None}, [{'x': True}, 'text'], [], {}, 7, None, False):
            self.assertTrue(self.reached('/websites/saveSomething', {'value': value}), value)

    def test_the_settings_of_a_container_are_free_text(self):
        data = {'name': 'shop', 'envList': {'0': {'name': 'URL', 'value': 'http://a.example/?b=1&c=$HOME;'}},
                'volList': {'0': {'src': '/srv/data', 'dest': '/data'}}}
        self.assertTrue(self.reached('/docker/submitContainerCreation', data))
        self.assertFalse(self.reached('/websites/submitContainerCreation', data))

    def test_a_word_in_an_address_does_not_make_it_an_api_address(self):
        data = {'value': 'a(b)'}
        self.assertTrue(self.reached('/docker/saveContainerSettings', data))
        for path in ('/websites/docker.example/save', '/websites/my-cloudAPI/save', '/email/verifyLogin'):
            self.assertFalse(self.reached(path, data), path)

    def test_an_address_with_dot_segments_is_refused(self):
        for path in ('/websites/../api/x', '/api/./x', '/x/..'):
            request = RequestFactory().post('/', data='{}', content_type='application/json')
            request.session = {'userID': 1}
            request.path = request.path_info = path
            self.assertEqual(400, secMiddleware(lambda unused: HttpResponse('view'))(request).status_code)
