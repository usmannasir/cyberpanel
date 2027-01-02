"""The Remove button of the One-Click Backups page: what is removed, and every case in which nothing is."""
import json
import os
import unittest
from types import SimpleNamespace
from unittest import mock

os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'CyberCP.settings')

import django

django.setup()

from backup import oneClickRemoval as rule
from backup.backupManager import BackupManager

SFTP = json.dumps({'type': 'SFTP', 'ip': '192.0.2.9', 'username': 'sftp_fixture', 'port': '22', 'path': 'cpbackups'})
LOCAL = json.dumps({'type': 'local', 'path': '/home/backup'})


class Missing(Exception):
    pass


class Together(object):
    def __enter__(self):
        return self

    def __exit__(self, *error):
        return False


class RemoveTests(unittest.TestCase):
    def remove(self, state=rule.ENDED, body=None, method='POST', permission=1, found=True, destinations=None):
        self.plan = SimpleNamespace(subscription='sub_fixture', sftpUser='sftp_fixture', delete=mock.Mock())
        self.destinations = destinations if destinations is not None else [
            SimpleNamespace(config=SFTP, delete=mock.Mock()), SimpleNamespace(config=LOCAL, delete=mock.Mock())]
        self.plans = mock.Mock(DoesNotExist=Missing)
        self.plans.objects.get.side_effect = None if found else Missing()
        self.plans.objects.get.return_value = self.plan
        self.admin = SimpleNamespace(pk=7, userName='fixture-user')
        request = SimpleNamespace(method=method, session={'userID': 7},
                                  body=json.dumps({'id': 12} if body is None else body))
        with mock.patch('backup.backupManager.ACLManager.loadedACL', return_value={'admin': 0}), \
                mock.patch('backup.backupManager.ACLManager.currentContextPermission', return_value=permission) as self.allowed, \
                mock.patch('backup.backupManager.ACLManager.fetchIP', return_value='192.0.2.7'), \
                mock.patch('backup.backupManager.Administrator.objects.get', return_value=self.admin), \
                mock.patch('IncBackups.models.OneClickBackups', self.plans), \
                mock.patch('backup.backupManager.NormalBackupDests.objects.filter', return_value=self.destinations) as self.filter, \
                mock.patch('django.db.transaction.atomic', return_value=Together()), \
                mock.patch('backup.backupManager.logging.CyberCPLogFileWriter.writeToFile') as self.log, \
                mock.patch('backup.oneClickRemoval.ask_plan_state', return_value=state) as self.ask:
            return json.loads(BackupManager().removeOneClickBackup(request, 7).content)

    def untouched(self):
        self.plan.delete.assert_not_called()
        for destination in self.destinations:
            destination.delete.assert_not_called()

    def test_an_ended_plan_loses_its_destination_and_its_row_and_nothing_else(self):
        result = self.remove()
        self.assertEqual({'status': 1, 'error_message': 'None'}, result)
        self.plans.objects.get.assert_called_once_with(pk=12, owner=self.admin)
        self.ask.assert_called_once_with('sub_fixture', 'sftp_fixture', '192.0.2.7')
        self.filter.assert_called_once_with(name='sftp_fixture')
        self.destinations[0].delete.assert_called_once_with()
        self.destinations[1].delete.assert_not_called()       # a local folder of the same name stays
        self.plan.delete.assert_called_once_with()
        self.assertIn('fixture-user', self.log.call_args[0][0])
        self.assertIn('sftp_fixture', self.log.call_args[0][0])

    def test_a_plan_without_a_destination_loses_its_row(self):
        self.assertEqual(1, self.remove(destinations=[])['status'])
        self.plan.delete.assert_called_once_with()

    def test_an_active_plan_is_refused(self):
        result = self.remove(state=rule.ACTIVE)
        self.assertEqual({'status': 0, 'error_message': rule.STILL_ACTIVE}, result)
        self.untouched()

    def test_a_plan_billing_could_not_be_asked_about_is_refused(self):
        result = self.remove(state=rule.UNKNOWN)
        self.assertEqual({'status': 0, 'error_message': rule.NOT_CHECKED}, result)
        self.untouched()

    def test_the_plan_of_another_panel_user_is_not_found(self):
        result = self.remove(found=False)
        self.assertEqual({'status': 0, 'error_message': 'Backup plan not found.'}, result)
        self.ask.assert_not_called()
        self.untouched()

    def test_without_the_right_to_manage_destinations_billing_is_not_even_asked(self):
        result = self.remove(permission=0)
        self.assertEqual(0, result['status'])
        self.assertEqual('addDeleteDestinations', self.allowed.call_args[0][1])
        self.plans.objects.get.assert_not_called()
        self.ask.assert_not_called()
        self.untouched()

    def test_only_a_post_with_a_plain_number_is_accepted(self):
        self.assertEqual(0, self.remove(method='GET')['status'])
        self.plans.objects.get.assert_not_called()
        for body in ({}, {'id': ''}, {'id': '1 OR 1=1'}, {'id': '-1'}, {'id': None}, {'id': True}, {'id': [12]},
                     {'id': {'pk': 12}}, {'id': 1.5}, [12], 'text'):
            result = self.remove(body=body)
            self.assertEqual({'status': 0, 'error_message': 'Invalid request.'}, result, repr(body))
            self.plans.objects.get.assert_not_called()
            self.ask.assert_not_called()
        self.assertEqual(1, self.remove(body={'id': '12'})['status'])
        self.plans.objects.get.assert_called_once_with(pk=12, owner=self.admin)

    def test_a_failure_while_removing_is_reported_as_a_failure(self):
        broken = SimpleNamespace(config=SFTP, delete=mock.Mock(side_effect=RuntimeError('database away')))
        result = self.remove(destinations=[broken])
        self.assertEqual(0, result['status'])
        self.assertNotIn('database away', result['error_message'])
        self.plan.delete.assert_not_called()


if __name__ == '__main__':
    unittest.main()
