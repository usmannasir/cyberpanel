"""The transfer from another server is for administrators, and its key goes when it ends."""
import json
from types import SimpleNamespace
import unittest
from unittest import mock

from django.test import RequestFactory

from backup import backupManager
from backup.backupManager import BackupManager
from plogical.test_transfer_key import public_key

DATA = {'ipAddress': '192.0.2.10', 'password': 'other-server', 'dir': '1001', 'backupDir': '1001',
        'accountsToTransfer': ['example.com'], 'username': 'admin'}
STEPS = ('submitRemoteBackups', 'starRemoteTransfer', 'getRemoteTransferStatus', 'remoteBackupRestore',
         'localRestoreStatus', 'cancelRemoteBackup')


class RemoteTransferAccessTests(unittest.TestCase):
    def setUp(self):
        self.acl = {'admin': 0, 'remoteBackups': 1}
        self.root, self.remote = mock.Mock(), mock.Mock()
        self.root.outputExecutioner.return_value = '1,None'
        for item in (mock.patch.object(backupManager, 'ProcessUtilities', self.root),
                     mock.patch.object(backupManager, 'requests', self.remote),
                     mock.patch.object(backupManager.ACLManager, 'loadedACL', side_effect=lambda pk: self.acl)):
            item.start()
            self.addCleanup(item.stop)

    def answer(self, step, **changes):
        return json.loads(getattr(BackupManager(), step)(7, dict(DATA, **changes)).content)

    def commands(self):
        return [call[0][0] for call in self.root.outputExecutioner.call_args_list]

    def test_the_permission_of_a_reseller_is_not_enough(self):
        for step in STEPS:
            self.assertIn('Only an administrator', self.answer(step)['error_message'], step)
        self.assertEqual([], self.root.mock_calls + self.remote.mock_calls)

    def test_an_address_that_is_none_is_refused(self):
        self.acl = {'admin': 1}
        for step in ('submitRemoteBackups', 'starRemoteTransfer', 'getRemoteTransferStatus', 'cancelRemoteBackup'):
            for address in ('', 'a b', 'host/path', None, 5):
                self.assertIn('IP address or the hostname', self.answer(step, ipAddress=address)['error_message'])
        self.assertEqual([], self.root.mock_calls + self.remote.mock_calls)

    def test_the_key_is_checked_before_it_is_handed_on(self):
        self.remote.post.return_value = SimpleNamespace(text=json.dumps(
            {'pubKeyStatus': 1, 'pubKey': public_key() + ' root@other\n'}))
        BackupManager.allowTransferKey('192.0.2.10', 'other-server')
        self.assertIn("writeAuthKey --ipAddress 192.0.2.10 --key '%s'" % public_key(), self.commands()[0])
        self.root.reset_mock()
        self.remote.post.return_value = SimpleNamespace(text=json.dumps({'pubKeyStatus': 1, 'pubKey': 'something else'}))
        with self.assertRaises(ValueError):
            BackupManager.allowTransferKey('192.0.2.10', 'other-server')
        self.assertEqual([], self.root.mock_calls)

    def test_the_key_is_removed_when_the_other_server_reports_the_end(self):
        self.acl = {'admin': 1}
        for status, ended in (('[10:00] Currently generating local backups for: example.com', False),
                              ('Backups are successfully generated and received on: 192.0.2.10', True),
                              ('Backups were not fully generated or transferred. [5010]', True)):
            self.root.reset_mock()
            self.remote.post.return_value = SimpleNamespace(text=json.dumps({'fetchStatus': 1, 'status': status}))
            self.answer('getRemoteTransferStatus')
            self.assertEqual(ended, any('removeAuthKey --ipAddress 192.0.2.10' in item for item in self.commands()), status)

    def test_the_key_is_removed_when_the_transfer_does_not_start(self):
        self.acl = {'admin': 1}
        with mock.patch.object(BackupManager, 'allowTransferKey'), \
                mock.patch.object(BackupManager, 'removeTransferKey') as remove, \
                mock.patch.object(backupManager, 'open', mock.mock_open(read_data='192.0.2.20'), create=True), \
                mock.patch.object(backupManager, 'callback_address', return_value='192.0.2.20'):
            self.remote.post.return_value = SimpleNamespace(
                status_code=200, text=json.dumps({'transferStatus': 0, 'error_message': 'not now'}))
            self.assertEqual(0, self.answer('starRemoteTransfer')['remoteTransferStatus'])
        remove.assert_called_once_with('192.0.2.10')

    def test_every_last_message_of_a_transfer_is_known(self):
        import os
        path = os.path.join(os.path.dirname(backupManager.__file__), '..', 'plogical', 'remoteTransferUtilities.py')
        with open(path) as file:
            source = file.read()
        for end in BackupManager.transferEnds:
            self.assertIn(end, source)


class BackupPlanNumberTests(unittest.TestCase):
    def test_only_a_number_is_looked_up_and_the_answer_is_plain_text(self):
        request = RequestFactory().get('/backup/RestoreOCBackups', {'id': 'not <b>a number</b>'})
        with mock.patch.object(backupManager.ACLManager, 'loadedACL', return_value={'admin': 1}), \
                mock.patch('IncBackups.models.OneClickBackups') as plans:
            response = BackupManager().RestoreOCBackups(request, 1)
        self.assertTrue(response['Content-Type'].startswith('text/plain'))
        self.assertNotIn(b'a number</b>', response.content)
        plans.objects.get.assert_not_called()


if __name__ == '__main__':
    unittest.main()
