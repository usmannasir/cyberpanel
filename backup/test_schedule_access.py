"""A backup schedule belongs to the administrators, or to whoever owns every website in it."""
import json
from types import SimpleNamespace
import unittest
from unittest import mock

import django
from django.apps import apps

if not apps.ready:
    django.setup()

from backup import backupManager, scheduleAccess
from backup.backupManager import BackupManager

MINE, OTHER = 'mine.example', 'other.example'


def schedule(name, *sites, **config):
    return SimpleNamespace(
        name=name, config=json.dumps(dict({'frequency': 'Daily', 'retention': 7}, **config)), save=mock.Mock(),
        delete=mock.Mock(), normalbackupsites_set=SimpleNamespace(all=lambda: [
            SimpleNamespace(domain=SimpleNamespace(domain=site)) for site in sites]))


class ScheduleAccessTests(unittest.TestCase):
    def setUp(self):
        self.acl = {'admin': 0, 'scheduleBackups': 1}
        self.user = SimpleNamespace(pk=7)
        self.jobs = [schedule('own', MINE), schedule('mixed', MINE, OTHER), schedule('foreign', OTHER),
                     schedule('everything', MINE, allSites='all'), schedule('empty'),
                     schedule('new', createdBy=7), schedule('new of another', createdBy=8)]
        self.sites = mock.Mock()
        stored = SimpleNamespace(objects=SimpleNamespace(
            filter=lambda name: SimpleList(job for job in self.jobs if job.name == name)))
        destination = SimpleNamespace(name='store', normalbackupjobs_set=SimpleNamespace(all=lambda: self.jobs))
        self.root = mock.Mock()
        for item in (
                mock.patch.object(backupManager.ACLManager, 'loadedACL', side_effect=lambda pk: self.acl),
                mock.patch.object(backupManager.ACLManager, 'checkOwnership', side_effect=self.owns),
                mock.patch.object(backupManager.Administrator.objects, 'get', return_value=self.user),
                mock.patch.object(backupManager.NormalBackupDests.objects, 'get', return_value=destination),
                mock.patch.object(backupManager, 'NormalBackupJobs', stored),
                mock.patch.object(scheduleAccess, 'NormalBackupJobs', stored),
                mock.patch.object(backupManager, 'NormalBackupSites', self.sites),
                mock.patch.object(backupManager, 'Websites', mock.Mock()),
                mock.patch.object(backupManager, 'ProcessUtilities', self.root)):
            item.start()
            self.addCleanup(item.stop)

    def owns(self, domain, admin, acl):
        return 1 if acl['admin'] == 1 or domain == MINE else 0

    def call(self, method, **data):
        request = SimpleNamespace(session={'userID': 7}, body=json.dumps(data))
        return json.loads(getattr(BackupManager(), method)(request=request).content)

    def test_who_manages_what(self):
        allowed = [job.name for job in self.jobs if scheduleAccess.may_manage(job, self.user, self.acl)]
        self.assertEqual(['own', 'new'], allowed)
        self.assertTrue(all(scheduleAccess.may_manage(job, self.user, {'admin': 1}) for job in self.jobs))

    def test_the_list_shows_only_what_the_user_manages(self):
        self.assertEqual(['own', 'new'], self.call('fetchNormalJobs', selectedAccount='store')['jobs'])
        self.acl = {'admin': 1}
        self.assertEqual(len(self.jobs), len(self.call('fetchNormalJobs', selectedAccount='store')['jobs']))

    def test_a_schedule_of_somebody_else_is_neither_shown_nor_changed(self):
        for name in ('mixed', 'foreign', 'everything', 'empty', 'new of another', 'missing'):
            for method, data in (
                    ('fetchgNormalSites', {'selectedAccount': name, 'recordsToShow': 10, 'page': 1}),
                    ('fetchNormalLogs', {'selectedJob': name, 'recordsToShow': 10, 'page': 1}),
                    ('addSiteNormal', {'selectedJob': name, 'type': 'website', 'selectedWebsite': MINE}),
                    ('deleteSiteNormal', {'selectedJob': name, 'website': MINE}),
                    ('changeAccountFrequencyNormal', {'selectedJob': name, 'backupFrequency': 'Never'}),
                    ('deleteAccountNormal', {'selectedJob': name})):
                self.assertEqual(0, self.call(method, **data)['status'], (method, name))
        for job in self.jobs:
            job.save.assert_not_called()
            job.delete.assert_not_called()
        self.assertEqual([], self.sites.mock_calls)

    def test_only_own_websites_are_added_and_never_all(self):
        self.assertEqual(1, self.call('addSiteNormal', selectedJob='own', type='website', selectedWebsite=MINE)['status'])
        self.sites.reset_mock()
        self.assertEqual(0, self.call('addSiteNormal', selectedJob='own', type='website', selectedWebsite=OTHER)['status'])
        self.assertEqual(0, self.call('addSiteNormal', selectedJob='own', type='all')['status'])
        self.assertEqual([], self.sites.mock_calls)
        self.jobs[0].save.assert_not_called()

    def test_the_own_schedule_is_changed_and_deleted(self):
        self.assertEqual(1, self.call('changeAccountFrequencyNormal', selectedJob='own', backupFrequency='Weekly')['status'])
        self.assertEqual('Weekly', json.loads(self.jobs[0].config)['frequency'])
        self.assertEqual(1, self.call('deleteAccountNormal', selectedJob='own')['status'])
        self.jobs[0].delete.assert_called_once_with()

    def test_saving_under_the_name_of_somebody_elses_schedule_is_refused(self):
        answer = json.loads(BackupManager().submitBackupSchedule(7, {
            'selectedAccount': 'store', 'name': 'foreign', 'backupFrequency': 'Daily', 'backupRetention': 1}).content)
        self.assertEqual(0, answer['status'])
        self.assertIn('another name', answer['error_message'])
        self.jobs[2].save.assert_not_called()

    def test_the_entries_of_the_server_are_the_administrators(self):
        for method, data in (('getCurrentBackupSchedules', {}), ('scheduleDelete', {'destLoc': 'Home', 'frequency': 'Daily'})):
            self.assertIn('not authorized', json.loads(getattr(BackupManager(), method)(7, data).content)['error_message'])
        self.assertEqual([], self.root.mock_calls)


class SimpleList(list):
    """What the panel asks of a query: to go through it, and its first entry."""

    def first(self):
        return self[0] if self else None


if __name__ == '__main__':
    unittest.main()
