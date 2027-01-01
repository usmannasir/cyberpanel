"""Saving verification settings: only for a website the account manages. A job is deleted by its owner only."""
import json
import os
import tempfile
import unittest
from unittest import mock

try:
    os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'CyberCP.settings')
    import django
    django.setup()
    from emailMarketing import emailMarketingManager as pages
    from emailMarketing import verifySettings
    from emailMarketing.emailMarketingManager import EmailMarketingManager
    MISSING = None
except Exception as reason:  # this set-up has no panel packages
    MISSING = 'needs the packages of the panel: %s' % reason

SETTINGS = {'domain': 'example.com', 'rotation': 'IPv4', 'delay': 'Enable', 'delayAfter': '10',
            'delayTime': '5', 'ipv4': '192.0.2.1', 'ipv6': ''}


class Request(object):
    def __init__(self, body):
        self.session = {'userID': 7}
        self.body = body if isinstance(body, bytes) else json.dumps(body).encode()


@unittest.skipIf(MISSING, MISSING)
class Case(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.home = scratch.name
        self.account = mock.Mock(userName='member')
        self.owner = mock.Mock(return_value=1)
        self.enabled = mock.Mock(return_value=1)
        self.acl = {'admin': 0}
        for target, name, value in (
                (verifySettings, 'HOME', self.home), (verifySettings, 'FOLDER', self.home + '/configureVerify'),
                (pages.Administrator, 'objects', mock.Mock(**{'get.return_value': self.account})),
                (pages.emACL, 'checkIfEMEnabled', self.enabled),
                (pages.ACLManager, 'loadedACL', mock.Mock(side_effect=lambda user: self.acl)),
                (pages.ACLManager, 'checkOwnership', self.owner)):
            patcher = mock.patch.object(target, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def everything(self):
        return sorted(os.path.relpath(os.path.join(folder, name), self.home)
                      for folder, _, names in os.walk(self.home) for name in names)


class SaveSettingsTests(Case):
    def save(self, body):
        return json.loads(EmailMarketingManager(Request(body)).saveConfigureVerify().content)

    def test_saved_for_a_website_the_account_manages(self):
        self.assertEqual({'status': 1}, self.save(dict(SETTINGS, somethingElse='x')))
        self.assertEqual('example.com', self.owner.call_args[0][0])
        self.assertIs(self.account, self.owner.call_args[0][1])
        self.assertEqual(['configureVerify/example.com'], self.everything())
        self.assertEqual(SETTINGS, verifySettings.load('example.com'))

    def test_refused_for_a_website_of_another_account(self):
        self.owner.return_value = 0
        self.assertEqual(0, self.save(SETTINGS)['status'])
        self.assertEqual([], self.everything())

    def test_refused_for_a_name_that_is_no_website_of_the_panel(self):
        self.owner.side_effect = LookupError('Websites matching query does not exist.')
        self.assertEqual(0, self.save(SETTINGS)['status'])
        self.assertEqual([], self.everything())

    def test_refused_for_anything_that_is_not_a_website_name(self):
        for name in ('../outside', '../../outside.json', 'a/b', '/etc/outside', '', '..', 'x/../y', None, 5,
                     ['example.com']):
            answer = self.save(dict(SETTINGS, domain=name))
            self.assertEqual(0, answer['status'], repr(name))
        self.assertEqual(0, self.save({'rotation': 'IPv4'})['status'])
        self.assertEqual(0, self.save(['example.com'])['status'])
        self.owner.assert_not_called()
        self.assertEqual([], os.listdir(self.home))

    def test_refused_when_e_mail_marketing_is_switched_off_for_the_account(self):
        self.enabled.return_value = 0
        self.assertEqual(0, self.save(SETTINGS)['status'])
        self.assertEqual([], self.everything())

    def test_the_administrator_saves_for_any_website(self):
        self.acl = {'admin': 1}
        self.assertEqual({'status': 1}, self.save(SETTINGS))
        self.assertEqual({'admin': 1}, self.owner.call_args[0][2])


class DeleteJobTests(Case):
    def delete(self, job):
        with mock.patch.object(pages.EmailJobs, 'objects', mock.Mock(**{'get.return_value': job})) as jobs:
            answer = json.loads(EmailMarketingManager(Request({'id': 3})).deleteJob().content)
        self.assertEqual({'id': 3}, jobs.get.call_args[1])
        return answer

    def test_the_owner_of_the_template_deletes_the_job(self):
        job = mock.Mock()
        job.owner.owner = self.account
        self.assertEqual({'status': 1}, self.delete(job))
        job.delete.assert_called_once_with()

    def test_another_account_does_not(self):
        job = mock.Mock()
        job.owner.owner = mock.Mock(userName='someone-else')
        self.assertEqual(0, self.delete(job)['status'])
        job.delete.assert_not_called()

    def test_the_administrator_deletes_any_job(self):
        self.acl = {'admin': 1}
        job = mock.Mock()
        job.owner.owner = mock.Mock(userName='someone-else')
        self.assertEqual({'status': 1}, self.delete(job))
        job.delete.assert_called_once_with()


if __name__ == '__main__':
    unittest.main()
