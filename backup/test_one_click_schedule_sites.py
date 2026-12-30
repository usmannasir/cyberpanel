import json
import os
import unittest
from types import SimpleNamespace
from unittest import mock

os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'CyberCP.settings')

import django

django.setup()

from backup.backupManager import BackupManager


class NewScheduleSitesTests(unittest.TestCase):
    """A new schedule on a One-Click Backup destination covers all websites."""

    def submit(self, one_click, existing_job=None, admin=1):
        created = []
        jobs = mock.Mock(side_effect=lambda **fields: created.append(fields) or SimpleNamespace(save=mock.Mock()))
        jobs.objects.filter.return_value.first.return_value = existing_job

        with mock.patch(
            'backup.backupManager.ACLManager.loadedACL', return_value={'admin': admin}
        ), mock.patch(
            'backup.backupManager.ACLManager.currentContextPermission', return_value=1
        ), mock.patch(
            'backup.backupManager.NormalBackupDests.objects.get',
            return_value=SimpleNamespace(name='sftp_fixture')
        ), mock.patch(
            'backup.backupManager.NormalBackupJobs', jobs
        ), mock.patch(
            'backup.scheduleAccess.NormalBackupJobs', SimpleNamespace(
                objects=SimpleNamespace(filter=lambda name: [existing_job] if existing_job else []))
        ), mock.patch(
            'backup.backupManager.Administrator.objects.get', return_value=SimpleNamespace(pk=1)
        ), mock.patch.object(
            BackupManager, 'isOneClickDestination', return_value=one_click
        ) as is_one_click:
            response = BackupManager().submitBackupSchedule(1, {
                'selectedAccount': 'sftp_fixture',
                'name': 'nightly',
                'backupFrequency': 'Daily',
                'backupRetention': 7,
            })

        self.assertEqual(1, json.loads(response.content)['status'])
        return created, is_one_click

    def test_new_one_click_schedule_starts_with_all_sites(self):
        created, is_one_click = self.submit(one_click=True)
        is_one_click.assert_called_once_with('sftp_fixture')
        self.assertEqual(1, len(created))
        self.assertEqual({'frequency': 'Daily', 'retention': 7, 'allSites': 'all', 'createdBy': 1},
                         json.loads(created[0]['config']))

    def test_new_schedule_on_another_destination_is_unchanged(self):
        created, _ = self.submit(one_click=False)
        self.assertEqual({'frequency': 'Daily', 'retention': 7, 'createdBy': 1}, json.loads(created[0]['config']))

    def test_another_user_never_starts_with_the_websites_of_everybody(self):
        created, _ = self.submit(one_click=True, admin=0)
        self.assertNotIn('allSites', json.loads(created[0]['config']))

    def test_saving_an_existing_schedule_does_not_switch_it_to_all_sites(self):
        job = SimpleNamespace(config='{}', owner=None, save=mock.Mock())
        created, is_one_click = self.submit(one_click=True, existing_job=job)
        self.assertEqual([], created)
        is_one_click.assert_not_called()
        self.assertEqual({'frequency': 'Daily', 'retention': 7, 'createdBy': 1}, json.loads(job.config))
        job.save.assert_called_once_with()


if __name__ == '__main__':
    unittest.main()
