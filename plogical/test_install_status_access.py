"""Asking how an installation is going needs the same right as starting it: its last step runs from there."""
import json
from types import SimpleNamespace
import unittest
from unittest import mock

from django.test import RequestFactory

from emailPremium import views as emailPremium
from firewall import firewallManager
from mailServer import mailserverManager, views as mailServer
from plogical.acl import ACLManager


class InstallStatusAccessTests(unittest.TestCase):
    def setUp(self):
        self.root = mock.Mock()
        self.root.outputExecutioner.return_value = 'still running'
        self.acl = {'admin': 0}
        for module in (emailPremium, firewallManager, mailserverManager):
            for item in (mock.patch.object(module, 'ProcessUtilities', self.root),
                         mock.patch.object(module.ACLManager, 'loadedACL', side_effect=lambda pk: self.acl)):
                item.start()
                self.addCleanup(item.stop)
        output = mock.patch.object(mailserverManager.subprocess, 'check_output', return_value=b'still running')
        self.output = output.start()
        self.addCleanup(output.stop)
        self.request = RequestFactory().post('/', data='{}', content_type='application/json')
        self.request.session = {'userID': 7}

    def ask(self):
        return [json.loads(answer.content) for answer in (
            emailPremium.installStatusSpamAssassin(self.request),
            firewallManager.FirewallManager().installStatusModSec(7),
            mailServer.installStatusOpenDKIM(self.request))]

    def test_another_user_learns_and_starts_nothing(self):
        for answer in self.ask():
            self.assertIn('not authorized', answer['error_message'])
        self.assertEqual([], self.root.mock_calls)
        self.output.assert_not_called()

    def test_a_permission_nobody_knows_is_not_granted(self):
        for acl, name, granted in (({'admin': 0}, 'noSuchName', 0), ({'admin': 0, 'createEmail': 0}, 'createEmail', 0),
                                   ({'admin': 0, 'createEmail': 1}, 'createEmail', 1), ({'admin': 1}, 'createEmail', 1)):
            self.assertEqual(granted, ACLManager.currentContextPermission(acl, name))

    def test_docker_is_installed_for_an_administrator_only(self):
        from dockerManager import container
        with mock.patch.object(container, 'ProcessUtilities', self.root), \
                mock.patch.object(container.ACLManager, 'loadError', return_value='refused'):
            self.assertEqual('refused', container.ContainerManager(7).submitInstallDocker())
        self.assertEqual([], self.root.mock_calls)

    def test_an_administrator_sees_the_progress(self):
        self.acl = {'admin': 1}
        for answer in self.ask():
            self.assertEqual('still running', answer['requestStatus'])


if __name__ == '__main__':
    unittest.main()
