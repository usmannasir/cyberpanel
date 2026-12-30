"""Names, folders and addresses of a website are checked before a privileged step uses them."""
import ast
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock
from xml.etree import ElementTree

from plogical import siteValues
from plogical.siteValues import (checked_backup_metadata, child_folder, in_the_folder, is_site_email, site_name,
                                 usable_email)

ROOT = Path(__file__).resolve().parents[1]


class ValueTests(unittest.TestCase):
    def test_names_of_websites_are_accepted(self):
        for name in ('example.com', 'EXAMPLE.com', 'a-b.example.co.uk', 'my_site.example.com', 'xn--mnchen-3ya.de',
                     'münchen.de', '123.example.com', 'localhost'):
            self.assertEqual(name, site_name(name))

    def test_what_is_no_name_is_refused(self):
        for name in (None, 7, '', ' example.com', 'example.com ', 'two words.com', "it's.com", '-example.com',
                     '.example.com', 'example.com/', 'a/b', '..', 'a..b', 'example.com\n', 'x' * 254):
            with self.assertRaises(ValueError, msg=repr(name)):
                site_name(name)

    def test_addresses(self):
        for value in ('me@example.com', 'first.last+tag@mail.example.co.uk', '_x@example.com', 'a-b@ex-ample.com'):
            self.assertTrue(is_site_email(value), value)
            self.assertEqual(value, usable_email(value, 'site.example'))
        for value in (None, 7, '', 'nobody', 'two words@example.com', "o'x@example.com", '-x@example.com',
                      'me@example', 'me@example.com\n', 'me@example.com other', 'a@b@example.com', 'x' * 65 + '@example.com'):
            self.assertFalse(is_site_email(value), repr(value))
            self.assertEqual('admin@site.example', usable_email(value, 'site.example'))

    def test_folders_of_child_domains(self):
        for path in ('/home/example.com/shop', '/home/example.com/public_html/shop/', '/home/example.com/my shop',
                     '/home/example.com/public_html/shop.example.com', '/home/example.com/public_html'):
            self.assertEqual(path, child_folder(path, 'example.com'))
        for path in (None, '', '/home/example.com', '/home/example.com/', '/home/example.com/.', '/home/example.com//',
                     '/home/example.com.other/x', '/home/other.com/x', '/etc', 'shop', '/home/example.com/../other.com/x',
                     "/home/example.com/it's", '/home/example.com/two\nlines', '/home/example.com/"shop"'):
            with self.assertRaises(ValueError, msg=repr(path)):
                child_folder(path, 'example.com')


class MetadataTests(unittest.TestCase):
    def metadata(self, main='example.com', child='shop.example.com', path='/home/example.com/shop', alias='www.other.com'):
        root = ElementTree.Element('metaFile')
        ElementTree.SubElement(root, 'masterDomain').text = main
        entry = ElementTree.SubElement(ElementTree.SubElement(root, 'ChildDomains'), 'domain')
        ElementTree.SubElement(entry, 'domain').text = child
        ElementTree.SubElement(entry, 'path').text = path
        ElementTree.SubElement(ElementTree.SubElement(root, 'Aliases'), 'alias').text = alias
        return root

    def test_an_ordinary_backup_passes(self):
        self.assertEqual('example.com', checked_backup_metadata(self.metadata()))
        self.assertEqual('example.com', checked_backup_metadata(self.metadata(), 'Example.com'))
        self.assertEqual('example.com', checked_backup_metadata(
            ElementTree.fromstring('<metaFile><masterDomain>example.com</masterDomain></metaFile>')))

    def test_every_name_and_folder_is_checked(self):
        for values in (dict(main=None), dict(main='two words'), dict(child='two words'), dict(child=None),
                       dict(path='/home/other.com/shop'), dict(path=None), dict(path='/etc/shop'), dict(alias='two words'),
                       dict(alias=None)):
            with self.subTest(values=values), self.assertRaises(ValueError):
                checked_backup_metadata(self.metadata(**values))

    def test_metadata_of_another_website_is_refused(self):
        with self.assertRaisesRegex(ValueError, 'another website'):
            checked_backup_metadata(self.metadata(), 'other.com')


class FolderCommandTests(unittest.TestCase):
    """The command itself is run, on folders of this test alone."""

    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.home = Path(scratch.name) / 'example.com'
        self.other = Path(scratch.name) / 'other.com'
        for folder in (self.home / 'public_html', self.other):
            folder.mkdir(parents=True)
        (self.other / 'keep.txt').write_text('of another website')
        patcher = mock.patch.object(siteValues, 'HOME', scratch.name)
        patcher.start()
        self.addCleanup(patcher.stop)

    def remove(self, path, missing=0):
        return subprocess.run(in_the_folder(str(path), 'example.com', 'rm -rf -- "$entry"', missing=missing), shell=True,
                              stdout=subprocess.PIPE, stderr=subprocess.STDOUT, universal_newlines=True)

    def test_a_folder_of_the_website_is_removed(self):
        for name in ('shop', "it's a shop", 'public_html/shop', '-shop'):
            folder = self.home / name
            folder.mkdir()
            (folder / 'index.html').write_text('x')
            self.assertEqual(0, self.remove(str(folder) + '/').returncode, name)
            self.assertFalse(folder.exists(), name)
        self.assertTrue((self.home / 'public_html').is_dir())

    def test_a_folder_that_is_gone_is_the_callers_decision(self):
        self.assertEqual(0, self.remove(self.home / 'gone/shop').returncode)
        self.assertEqual(3, self.remove(self.home / 'gone/shop', missing=3).returncode)

    def test_a_link_is_removed_and_not_what_it_leads_to(self):
        link = self.home / 'shop'
        link.symlink_to(self.other)
        self.assertEqual(0, self.remove(link).returncode)
        self.assertFalse(os.path.lexists(str(link)))
        self.assertTrue((self.other / 'keep.txt').exists())

    def test_a_folder_that_lies_elsewhere_is_left_alone(self):
        (self.home / 'sub').symlink_to(self.other)
        result = self.remove(self.home / 'sub/keep.txt')
        self.assertNotEqual(0, result.returncode)
        self.assertIn('leads out of the home', result.stdout)
        self.assertTrue((self.other / 'keep.txt').exists())

    def test_the_home_itself_and_other_homes_are_refused(self):
        for path in (self.home, str(self.home) + '/', self.other / 'keep.txt', self.home / '../other.com'):
            with self.assertRaises(ValueError):
                in_the_folder(str(path), 'example.com', 'true')


class CommandTests(unittest.TestCase):
    """No value of a website goes into a command of these files as it is."""

    def test_the_certificate_pages_quote_every_value(self):
        source = (ROOT / 'manageSSL/views.py').read_text()
        lines = [line for line in source.splitlines() if 'execPath = execPath +' in line and '--virtualHostName' in line]
        self.assertGreaterEqual(len(lines), 4)
        for line in lines:
            for value in ('virtualHost', 'adminEmail', 'path'):
                self.assertNotRegex(line, r'\+ %s\b' % value)

    def test_the_lookup_and_the_renewal_use_no_shell_for_a_name(self):
        tree = ast.parse((ROOT / 'plogical/sslUtilities.py').read_text())
        lookup = next(node for node in ast.walk(tree) if isinstance(node, ast.FunctionDef) and node.name == 'checkDNSRecords')
        method = ast.Module(body=[lookup], type_ignores=[])
        lookup.decorator_list = []
        run = mock.Mock(return_value=SimpleNamespace(stdout='192.0.2.1\n', stderr='', returncode=0))
        namespace = dict(subprocess=SimpleNamespace(run=run, PIPE=-1), logging=mock.MagicMock())
        exec(compile(method, 'sslUtilities.py', 'exec'), namespace)
        self.assertTrue(namespace['checkDNSRecords']('www.example.com'))
        self.assertEqual(['dig', '+short', 'www.example.com', 'A', '@8.8.8.8'], run.call_args_list[0][0][0])
        self.assertFalse(run.call_args_list[0][1].get('shell'))


if __name__ == '__main__':
    unittest.main()
