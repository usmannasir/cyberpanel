"""An ended One-Click Backup plan can be removed from the server; when billing does not plainly say "ended", nothing is."""
import json
from pathlib import Path
import unittest
from unittest import mock

from backup import oneClickRemoval as rule

HERE = Path(__file__).parent


def answer(state=None, status=1, **info):
    if state is not None:
        info['state'] = state
    return {'status': status, 'data': {'total_storage': '100 GB', 'account_info': info}}


class StateTests(unittest.TestCase):
    def test_suspended_and_inactive_mean_ended_and_active_means_active(self):
        self.assertEqual(rule.ENDED, rule.plan_state(answer('suspended')))
        self.assertEqual(rule.ENDED, rule.plan_state(answer('inactive')))
        self.assertEqual(rule.ACTIVE, rule.plan_state(answer('active')))

    def test_an_answer_without_the_state_is_not_known(self):
        # The answer of a platform that does not send the state yet.
        self.assertEqual(rule.UNKNOWN, rule.plan_state(answer()))
        self.assertEqual(rule.UNKNOWN, rule.plan_state({'status': 1, 'data': {'total_storage': '1 GB'}}))
        self.assertEqual(rule.UNKNOWN, rule.plan_state({'status': 1}))

    def test_every_other_answer_is_not_known(self):
        for value in (answer('inactive', status=0), {'status': 0, 'error_message': 'SFTP account not found'},
                      answer('inactive', status=True), answer('inactive', status='1'), answer('ended'),
                      answer('Inactive'), answer(''), answer(0), answer(['inactive']), None, 'inactive', [], 1,
                      {'status': 1, 'data': None}, {'status': 1, 'data': {'account_info': 'inactive'}}):
            self.assertEqual(rule.UNKNOWN, rule.plan_state(value), repr(value))


class AskTests(unittest.TestCase):
    def ask(self, response=None, error=None):
        post = mock.Mock(return_value=response, side_effect=error)
        return rule.ask_plan_state('sub_fixture', 'sftp_fixture', '192.0.2.7', post=post), post

    def test_the_call_names_the_plan_and_the_server_and_has_a_time_limit(self):
        state, post = self.ask(mock.Mock(status_code=200, json=lambda: answer('inactive')))
        self.assertEqual(rule.ENDED, state)
        (url,), options = post.call_args
        self.assertEqual('https://platform.cyberpersons.com/Billing/GetBackupStats', url)
        self.assertEqual({'sub': 'sub_fixture', 'sftpUser': 'sftp_fixture', 'serverIP': '192.0.2.7'},
                         json.loads(options['data']))
        self.assertEqual(30, options['timeout'])

    def test_no_answer_an_error_page_and_an_unreadable_answer_are_not_known(self):
        self.assertEqual(rule.UNKNOWN, self.ask(error=OSError('no route'))[0])
        self.assertEqual(rule.UNKNOWN, self.ask(mock.Mock(status_code=500, json=lambda: answer('inactive')))[0])
        self.assertEqual(rule.UNKNOWN, self.ask(mock.Mock(status_code=200, json=mock.Mock(side_effect=ValueError('no JSON'))))[0])
        self.assertEqual(rule.UNKNOWN, self.ask(mock.Mock(status_code=200, json=lambda: answer()))[0])
        self.assertEqual(rule.ACTIVE, self.ask(mock.Mock(status_code=200, json=lambda: answer('active')))[0])


class DestinationTests(unittest.TestCase):
    def test_only_the_plan_s_own_destination_is_meant(self):
        own = json.dumps({'type': 'SFTP', 'ip': '192.0.2.9', 'username': 'sftp_fixture', 'port': '22', 'path': 'cpbackups'})
        self.assertTrue(rule.is_plan_destination(own, 'sftp_fixture'))
        self.assertTrue(rule.is_plan_destination(json.dumps({'type': 'SFTP'}), 'sftp_fixture'))
        self.assertFalse(rule.is_plan_destination(json.dumps({'type': 'local', 'path': '/home/backup'}), 'sftp_fixture'))
        self.assertFalse(rule.is_plan_destination(json.dumps({'type': 'SFTP', 'username': 'someone'}), 'sftp_fixture'))
        for broken in ('', 'not JSON', '[]', None):
            self.assertFalse(rule.is_plan_destination(broken, 'sftp_fixture'))


class PageTests(unittest.TestCase):
    def test_the_route_the_button_and_the_script_belong_together(self):
        self.assertIn("re_path(r'^removeOneClickBackup$', views.removeOneClickBackup, name='removeOneClickBackup')",
                      (HERE / 'urls.py').read_text())
        page = (HERE / 'templates/backup/oneClickBackups.html').read_text()
        self.assertIn("""ng-click="RemovePlan('{{ plan.id }}')\"""", page)
        script = (HERE / 'static/backup/backup.js').read_text()
        self.assertIn('$scope.RemovePlan = function (id) {', script)
        self.assertIn("$http.post('/backup/removeOneClickBackup', {id: id}, config)", script)
        start = script.index('$scope.RemovePlan = function (id) {')
        self.assertLess(script.index('if (!confirm(', start), script.index('$http.post(', start))

    def test_the_view_sends_a_visitor_without_a_session_to_the_sign_in_page(self):
        text = (HERE / 'views.py').read_text()
        start = text.index('def removeOneClickBackup(request):')
        body = text[start:text.index('def ReconfigureSubscription(request):')]
        self.assertIn("userID = request.session['userID']", body)
        self.assertIn('return bm.removeOneClickBackup(request, userID)', body)
        self.assertIn('except KeyError:\n        return redirect(loadLoginPage)', body)


if __name__ == '__main__':
    unittest.main()
