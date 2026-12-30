"""The rebuild of a website from its metadata acts on that website alone, with the rights of its owner."""
import ast
import json
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock
from xml.etree import ElementTree

from managePHP.phpConfig import stored_php_selection
from plogical import siteValues
from plogical.backupV2Repository import own_mailbox
from plogical.fileSystemSecurity import read_text_file_under
from plogical.siteValues import checked_backup_metadata, site_home

ROOT = Path(__file__).resolve().parents[1]


class RebuildTests(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.scratch = Path(scratch.name)
        self.home = self.scratch / 'example.com'
        self.home.mkdir()
        self.meta = self.home / 'meta.xml'
        patcher = mock.patch.object(siteValues, 'HOME', scratch.name)
        patcher.start()
        self.addCleanup(patcher.stop)
        tree = ast.parse((ROOT / 'plogical/restoreMeta.py').read_text())
        method = next(node for node in ast.walk(tree) if isinstance(node, ast.FunctionDef) and node.name == 'startRestore')
        method.decorator_list = []
        self.hosts, self.mail, self.acl, self.log = mock.Mock(), mock.Mock(), mock.Mock(), mock.Mock()
        self.hosts.createDomain.return_value = (1, 'None')
        self.mail.createEmailAccount.return_value = (1, 'None')
        self.acl.checkSiteName.return_value = 1
        self.acl.siteNameError.return_value = 'The DNS zone belongs to another account'
        self.owner = SimpleNamespace(pk=12, userName='john')
        site = SimpleNamespace(domain='example.com', admin=self.owner)
        namespace = dict(
            os=os, ElementTree=ElementTree, logging=self.log, virtualHostUtilities=self.hosts, mailUtilities=self.mail,
            Websites=SimpleNamespace(objects=SimpleNamespace(get=lambda domain: {'example.com': site}[domain])),
            stored_php_selection=stored_php_selection, ACLManager=self.acl, own_mailbox=own_mailbox,
            read_text_file_under=read_text_file_under, checked_backup_metadata=checked_backup_metadata,
            site_home=site_home)
        exec(compile(ast.Module(body=[method], type_ignores=[]), 'restoreMeta.py', 'exec'), namespace)
        self.start = namespace['startRestore']

    def write(self, main='example.com', child='shop.example.com', path=None, alias='example.net', mailbox='info@example.com'):
        path = str(self.home / 'shop') if path is None else path
        self.meta.write_text(
            '<metaFile><masterDomain>%s</masterDomain><ChildDomains><domain><domain>%s</domain><path>%s</path>'
            '<phpSelection>PHP 8.3</phpSelection></domain></ChildDomains><Aliases><alias>%s</alias></Aliases>'
            '<emails><emailAccount><email>%s</email><password>stored</password></emailAccount></emails></metaFile>'
            % (main, child, path, alias, mailbox))

    def run_it(self, website='example.com', meta=None):
        return self.start(str(meta or self.meta), str(self.scratch / 'status'), website)

    def test_an_ordinary_website_is_rebuilt_for_its_owner(self):
        self.write()
        self.assertEqual(1, self.run_it())
        arguments = self.hosts.createDomain.call_args[0]
        self.assertEqual(('example.com', 'shop.example.com', 'PHP 8.3', str(self.home / 'shop')), arguments[:4])
        self.assertEqual('john', arguments[7])
        self.hosts.createAlias.assert_called_once_with('example.com', 'example.net', 0, '', '', 'john')
        self.mail.createEmailAccount.assert_called_once_with('example.com', 'info', 'stored')
        self.acl.loadedACL.assert_called_once_with(12)
        self.assertEqual(['shop.example.com', 'example.net'], [call[0][0] for call in self.acl.checkSiteName.call_args_list])

    def nothing_was_made(self):
        self.hosts.createDomain.assert_not_called()
        self.hosts.createAlias.assert_not_called()
        self.mail.createEmailAccount.assert_not_called()
        self.mail.changeEmailPassword.assert_not_called()

    def test_metadata_of_another_website_changes_nothing(self):
        self.write(main='other.com')
        self.assertEqual(0, self.run_it())
        self.nothing_was_made()

    def test_a_folder_or_name_that_is_not_the_websites_changes_nothing(self):
        for values in (dict(path='/etc/shop'), dict(path=str(self.scratch / 'other.com/shop')), dict(child='two words'),
                       dict(alias='two words')):
            with self.subTest(values=values):
                self.write(**values)
                self.assertEqual(0, self.run_it())
                self.nothing_was_made()

    def test_a_name_the_owner_may_not_add_changes_nothing(self):
        self.write()
        self.acl.checkSiteName.side_effect = lambda name, *args, **kwargs: 0 if name == 'example.net' else 1
        self.assertEqual(0, self.run_it())
        self.nothing_was_made()

    def test_a_mailbox_of_another_domain_is_left_out(self):
        self.write(mailbox='info@other.com')
        self.assertEqual(1, self.run_it())
        self.mail.createEmailAccount.assert_not_called()
        self.mail.changeEmailPassword.assert_not_called()

    def test_metadata_that_is_not_a_file_of_the_website_is_not_read(self):
        self.write()
        elsewhere = self.scratch / 'elsewhere.xml'
        self.meta.rename(elsewhere)
        self.assertEqual(0, self.run_it(meta=elsewhere))
        self.meta.symlink_to(elsewhere)
        self.assertEqual(0, self.run_it())
        self.nothing_was_made()

    def test_an_unknown_website_changes_nothing(self):
        self.write()
        for website in ('other.com', None):
            self.assertEqual(0, self.run_it(website=website))
        self.nothing_was_made()

    def test_the_job_names_its_website(self):
        source = (ROOT / 'IncBackups/IncBackupsControl.py').read_text()
        self.assertIn('--website %s" % (', source)
        self.assertIn('shlex.quote(str(self.website))', source)


if __name__ == '__main__':
    unittest.main()
