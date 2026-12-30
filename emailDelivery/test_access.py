"""Email Delivery is for administrators only, whichever address is asked for."""
import json
from types import SimpleNamespace
import unittest
from unittest import mock

from django.test import RequestFactory

from emailDelivery import urls, views


class EmailDeliveryAccessTests(unittest.TestCase):
    def setUp(self):
        self.manager = mock.Mock()
        self.acl = {'admin': 0}
        for item in (mock.patch.object(views, 'EmailDeliveryManager', return_value=self.manager),
                     mock.patch('emailDelivery.access.ACLManager.loadedACL', side_effect=lambda pk: self.acl)):
            item.start()
            self.addCleanup(item.stop)
        self.routes = [route for route in urls.urlpatterns if route.name != 'emailDeliveryHome']

    def call(self, route, session):
        request = RequestFactory().post('/emailDelivery/', data='{}', content_type='application/json')
        request.session = session
        return route.callback(request)

    def test_every_route_but_the_page_is_covered(self):
        self.assertEqual(19, len(self.routes))

    def test_another_user_reaches_none_of_them(self):
        for route in self.routes:
            response = self.call(route, {'userID': 7})
            self.assertEqual((403, False), (response.status_code, json.loads(response.content)['success']), route.name)
        self.assertEqual([], self.manager.mock_calls)

    def test_a_visitor_reaches_none_of_them(self):
        for route in self.routes:
            self.assertEqual(401, self.call(route, {}).status_code, route.name)
        self.assertEqual([], self.manager.mock_calls)

    def test_an_administrator_reaches_all_of_them(self):
        self.acl = {'admin': 1}
        for route in self.routes:
            self.manager.reset_mock()
            self.call(route, {'userID': 1})
            self.assertEqual(1, len(self.manager.mock_calls), route.name)

    def test_the_page_asks_for_an_administrator_itself(self):
        from emailDelivery import emailDeliveryManager
        with mock.patch.object(emailDeliveryManager, 'httpProc') as page, \
                mock.patch.object(emailDeliveryManager, 'Administrator'), \
                mock.patch.object(emailDeliveryManager, 'CyberMailAccount'):
            emailDeliveryManager.EmailDeliveryManager().home(SimpleNamespace(), 7)
        self.assertEqual({'admin'}, {call[0][3] for call in page.call_args_list})


if __name__ == '__main__':
    unittest.main()
