"""A website restore must not depend on the licence service, unless the website ran on Apache."""
import ast
import shlex
from pathlib import Path
import tempfile
from types import ModuleType, SimpleNamespace
import os
import shutil
import unittest
from unittest.mock import MagicMock, Mock, patch
from xml.etree import ElementTree

from managePHP.phpConfig import stored_php_selection
from plogical.backupMetadata import backup_includes_mail_domain, backup_uses_apache
from plogical.siteValues import checked_backup_metadata

OLS_VHOST = 'docRoot $VH_ROOT/public_html\n'
APACHE_VHOST = OLS_VHOST + 'extprocessor proxyApacheBackendSSL {\n  type proxy\n}\n'


class BackupUsesApacheTests(unittest.TestCase):
    def test_both_the_apache_file_and_the_hand_over_are_needed(self):
        with tempfile.TemporaryDirectory() as scratch:
            vhost, apache = Path(scratch) / 'vhost.conf', Path(scratch) / 'apache.conf'
            vhost.write_text(APACHE_VHOST)
            self.assertFalse(backup_uses_apache(str(vhost), str(apache)))
            apache.write_text('<VirtualHost *:8082>')
            self.assertTrue(backup_uses_apache(str(vhost), str(apache)))
            vhost.write_text(OLS_VHOST)
            self.assertFalse(backup_uses_apache(str(vhost), str(apache)))
            vhost.write_bytes(b'# \xff\xfe\n' + APACHE_VHOST.encode())
            self.assertTrue(backup_uses_apache(str(vhost), str(apache)))


class RestoreLicenceTests(unittest.TestCase):
    def restore(self, vhost, apache, post):
        """The last status written, and the mocks, of a restore whose licence request is answered by `post`."""
        source = Path(__file__).with_name('backupUtilities.py')
        owner = next(node for node in ast.parse(source.read_text()).body
                     if isinstance(node, ast.ClassDef) and node.name == 'backupUtilities')
        method = next(node for node in owner.body
                      if isinstance(node, ast.FunctionDef) and node.name == 'startRestore')
        method.decorator_list = []
        with tempfile.TemporaryDirectory() as scratch:
            root = Path(scratch)
            extracted = root / 'fixture'
            extracted.mkdir()
            (extracted / 'meta.xml').write_text(
                '<metaFile><masterDomain>example.test</masterDomain><phpSelection>PHP 8.3</phpSelection>'
                '<externalApp>example</externalApp><VERSION>3.0</VERSION><BUILD>22</BUILD>'
                '<BackupWholeDir>1</BackupWholeDir><ChildDomains></ChildDomains></metaFile>')
            (extracted / 'vhost.conf').write_text(vhost)
            if apache:
                (extracted / 'apache.conf').write_text(apache)
            log, websites, hosts, utilities = Mock(), Mock(), Mock(), Mock(Server_root=scratch + '/lsws')
            (root / 'lsws/conf/vhosts/example.test').mkdir(parents=True)
            websites.objects.filter.return_value.first.return_value = None
            hosts.emailServicesInstalled.return_value = False
            utilities.createWebsiteFromBackup.return_value = (1, 'None')
            process = Mock(OLS=1, debugPath=scratch + '/no-debug')
            process.decideServer.return_value = 1
            apache_vhost = Mock(configBasePath=scratch + '/no-apache/')
            apache_vhost.restoreVhost.return_value = (1, 'None')
            requests = ModuleType('requests')
            requests.post = post
            namespace = dict(
                os=os, shlex=shlex, checked_backup_metadata=checked_backup_metadata,
                json=__import__('json'), ElementTree=ElementTree, tarfile=MagicMock(), safe_extract=Mock(),
                logging=SimpleNamespace(CyberCPLogFileWriter=log), Websites=websites, Administrator=Mock(),
                ACLManager=Mock(GetServerIP=Mock(return_value='192.0.2.1')), virtualHostUtilities=hosts,
                backupUtilities=utilities, sslUtilities=Mock(), ProcessUtilities=process, installUtilities=Mock(),
                backup_includes_mail_domain=backup_includes_mail_domain, backup_uses_apache=backup_uses_apache,
                backup_uses_full_directory_layout=lambda *args: True, copy=shutil.copyfile,
                stored_php_selection=stored_php_selection, ApacheVhost=apache_vhost)
            exec(compile(ast.Module(body=[method], type_ignores=[]), str(source), 'exec'), namespace)
            modules = {'requests': requests, 'ApachController.ApacheController': Mock(),
                       'ApachController.ApacheVhosts': SimpleNamespace(ApacheVhost=apache_vhost),
                       'plogical.acl': SimpleNamespace(ACLManager=namespace['ACLManager']),
                       'filemanager.filemanager': Mock()}
            with patch.dict('sys.modules', modules):
                namespace['startRestore'](str(root / 'fixture.tar.gz'), 'CLI')
            return log.statusWriter.call_args.args[1], utilities, hosts

    def test_website_without_apache_is_restored_without_asking(self):
        post = Mock(side_effect=ConnectionError('licence service unreachable'))
        for apache in ('', '<VirtualHost *:8082>'):
            with self.subTest(apache=apache):
                status, utilities, hosts = self.restore(OLS_VHOST, apache, post)
                self.assertEqual('Done', status)
                utilities.restoreWebsiteOwnership.assert_called_once_with('example.test')
                hosts.switchServer.assert_not_called()
        post.assert_not_called()

    def test_website_on_apache_asks_once_with_a_limit(self):
        for answer, switched in ((1, 1), (0, 0)):
            with self.subTest(answer=answer):
                post = Mock(return_value=Mock(json=lambda: {'status': answer}))
                status, _, hosts = self.restore(APACHE_VHOST, '<VirtualHost *:8082>', post)
                self.assertEqual('Done', status)
                self.assertEqual(switched, hosts.switchServer.call_count)
                self.assertEqual(1, post.call_count)
                self.assertEqual((10, 60), post.call_args.kwargs['timeout'])

    def test_website_on_apache_still_reports_an_unreachable_service(self):
        status, _, hosts = self.restore(APACHE_VHOST, '<VirtualHost *:8082>',
                                        Mock(side_effect=ConnectionError('licence service unreachable')))
        self.assertIn('[5009]', status)
        self.assertIn('licence service unreachable', status)
        hosts.switchServer.assert_not_called()


if __name__ == '__main__':
    unittest.main()
