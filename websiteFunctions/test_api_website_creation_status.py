"""Unit tests for async tempStatusPath polling in WebsiteManager.createWebsiteAPI."""
import json
import os
import tempfile
from types import SimpleNamespace
import unittest
from unittest import mock

from websiteFunctions.test_wordpress_entitlements import Response, load_wordpress_manager


class CreateWebsiteAPIStatusTests(unittest.TestCase):
    def setUp(self):
        self.manager_cls, self.ns, self.services = load_wordpress_manager()
        self.ns['hashPassword'] = mock.Mock()
        self.ns['hashPassword'].check_password.return_value = True
        self.ns['hashPassword'].hash_password.return_value = 'hashed-password'
        self.ns['ACL'] = mock.Mock()
        self.ns['ACL'].objects.get.return_value = SimpleNamespace(name='user', adminStatus=0)
        self.ns['generate_api_token'] = mock.Mock(return_value='tok-123')

        self.services['Administrator'].objects.get.return_value = SimpleNamespace(
            pk=1, password='stored-hash', acl=SimpleNamespace(adminStatus=1)
        )
        self.services['ACLManager'].loadedACL.return_value = {'admin': 1}
        self.services['ACLManager'].currentContextPermission.return_value = 1
        self.services['ACLManager'].websitesLimitCheck.return_value = 1

    def payload(self):
        return {
            'adminUser': 'admin',
            'adminPass': 'secret',
            'ownerEmail': 'owner@example.com',
            'websiteOwner': 'siteowner',
            'ownerPassword': 'owner-password',
            'packageName': 'Default',
            'domainName': 'example.com',
        }

    def test_returns_failure_when_temp_status_has_404(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            status_path = os.path.join(tmpdir, '1234')
            with open(status_path, 'w') as fh:
                fh.write('Virtual Host Directory already exists. [404]\n')

            self.ns['os'] = os
            self.ns['open'] = open

            manager = self.manager_cls()
            manager.submitWebsiteCreation = mock.Mock(return_value=Response(json.dumps({
                'status': 1,
                'createWebSiteStatus': 1,
                'error_message': 'None',
                'tempStatusPath': status_path,
                'LinuxUser': 'examp1234',
            })))

            response = manager.createWebsiteAPI(self.payload())
            body = json.loads(response.content.decode('utf-8'))

            self.assertEqual(body['status'], 0)
            self.assertEqual(body['createWebSiteStatus'], 0)
            self.assertEqual(body['error_message'], 'Virtual Host Directory already exists. [404]')
            self.services['time'].sleep.assert_not_called()

    def test_polls_until_200_and_returns_original_success_response(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            status_path = os.path.join(tmpdir, '2345')
            with open(status_path, 'w') as fh:
                fh.write('Creating DNS records..,10\n')

            self.ns['os'] = os
            self.ns['open'] = open

            states = [
                'Setting up SSL..,70\n',
                'Website successfully created. [200]\n',
            ]

            def advance_status(_seconds):
                with open(status_path, 'w') as fh:
                    fh.write(states.pop(0))

            self.services['time'].sleep.side_effect = advance_status

            expected = {
                'status': 1,
                'createWebSiteStatus': 1,
                'error_message': 'None',
                'tempStatusPath': status_path,
                'LinuxUser': 'examp2345',
            }
            manager = self.manager_cls()
            manager.submitWebsiteCreation = mock.Mock(return_value=Response(json.dumps(expected)))

            response = manager.createWebsiteAPI(self.payload())
            body = json.loads(response.content.decode('utf-8'))

            self.assertEqual(body, expected)
            self.assertEqual(self.services['time'].sleep.call_count, 2)

    def test_polls_until_404_after_progress_updates(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            status_path = os.path.join(tmpdir, '3456')
            with open(status_path, 'w') as fh:
                fh.write('Creating configurations..,50\n')

            self.ns['os'] = os
            self.ns['open'] = open

            def fail_after_progress(_seconds):
                with open(status_path, 'w') as fh:
                    fh.write('SSL issuance failed. [404]\n')

            self.services['time'].sleep.side_effect = fail_after_progress

            manager = self.manager_cls()
            manager.submitWebsiteCreation = mock.Mock(return_value=Response(json.dumps({
                'status': 1,
                'createWebSiteStatus': 1,
                'error_message': 'None',
                'tempStatusPath': status_path,
                'LinuxUser': 'examp3456',
            })))

            response = manager.createWebsiteAPI(self.payload())
            body = json.loads(response.content.decode('utf-8'))

            self.assertEqual(body['status'], 0)
            self.assertEqual(body['createWebSiteStatus'], 0)
            self.assertEqual(body['error_message'], 'SSL issuance failed. [404]')
            self.assertEqual(self.services['time'].sleep.call_count, 1)

    def test_returns_failure_on_timeout_without_terminal_status(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            status_path = os.path.join(tmpdir, '4567')
            with open(status_path, 'w') as fh:
                fh.write('Setting up SSL..,70\n')

            self.ns['os'] = os
            self.ns['open'] = open

            manager = self.manager_cls()
            initial = Response(json.dumps({
                'status': 1,
                'createWebSiteStatus': 1,
                'error_message': 'None',
                'tempStatusPath': status_path,
            }))

            response = manager._finalize_api_website_creation(initial, max_attempts=3, poll_interval=1)
            body = json.loads(response.content.decode('utf-8'))

            self.assertEqual(body['status'], 0)
            self.assertEqual(body['createWebSiteStatus'], 0)
            self.assertIn('timed out', body['error_message'])
            self.assertIn('Setting up SSL..,70', body['error_message'])
            self.assertEqual(self.services['time'].sleep.call_count, 2)

    def test_falls_back_to_process_utilities_on_permission_error(self):
        self.services['os'].path.exists.return_value = True
        self.services['open'].side_effect = PermissionError('denied')
        self.services['ProcessUtilities'].outputExecutioner.return_value = (
            1,
            'This website already exists. [404]\n',
        )

        manager = self.manager_cls()
        initial = Response(json.dumps({
            'status': 1,
            'createWebSiteStatus': 1,
            'error_message': 'None',
            'tempStatusPath': '/home/cyberpanel/5678',
        }))

        response = manager._finalize_api_website_creation(initial, max_attempts=3, poll_interval=1)
        body = json.loads(response.content.decode('utf-8'))

        self.assertEqual(body['status'], 0)
        self.assertEqual(body['createWebSiteStatus'], 0)
        self.assertEqual(body['error_message'], 'This website already exists. [404]')
        self.services['ProcessUtilities'].outputExecutioner.assert_called_once_with(
            'cat /home/cyberpanel/5678',
            retRequired=True,
        )

    def test_passthrough_when_status_path_missing_or_early_error(self):
        manager = self.manager_cls()
        for payload in ({}, {'status': 0, 'createWebSiteStatus': 0, 'error_message': 'Invalid domain.'}):
            initial = Response(json.dumps(payload))
            result = manager._finalize_api_website_creation(initial)
            self.assertIs(result, initial)
        self.services['time'].sleep.assert_not_called()
