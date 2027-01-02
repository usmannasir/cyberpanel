"""The DKIM record is made from the public key file, also where the panel's own account may not read it."""
import ast
import os
from pathlib import Path
import shlex
import tempfile
import unittest
from unittest import mock

SOURCE = Path(__file__).parent / 'dnsUtilities.py'


def load(name, scope):
    tree = ast.parse(SOURCE.read_text())
    cls = next(n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == 'DNS')
    method = next(n for n in cls.body if isinstance(n, ast.FunctionDef) and n.name == name)
    method.decorator_list = []
    exec(compile(ast.Module(body=[method], type_ignores=[]), 'dns-dkim', 'exec'), scope)
    return scope[name]


class KeyFileTests(unittest.TestCase):
    def setUp(self):
        holder = tempfile.TemporaryDirectory()
        self.addCleanup(holder.cleanup)
        self.path = os.path.join(holder.name, "it's a key.txt")
        self.channel = mock.Mock()
        self.channel.outputExecutioner.return_value = 'default._domainkey IN TXT ( "v=DKIM1; k=rsa; p=FROMCHANNEL" )'
        self.os = mock.Mock(wraps=os)
        self.scope = {'os': self.os, 'shlex': shlex, 'ProcessUtilities': self.channel}
        self.read = load('readDKIMPublicFile', self.scope)

    def test_a_readable_file_is_read_directly(self):
        with open(self.path, 'w') as handle:
            handle.write('v=DKIM1; p=DIRECT')
        self.assertEqual('v=DKIM1; p=DIRECT', self.read(self.path))
        self.channel.outputExecutioner.assert_not_called()

    def closed(self, uid):
        self.os.geteuid.return_value = uid
        self.scope['open'] = mock.Mock(side_effect=PermissionError(13, 'Permission denied'))

    def test_a_closed_keys_folder_is_read_with_privilege_by_the_panel_account(self):
        self.closed(5003)
        self.assertIn('FROMCHANNEL', self.read(self.path))
        self.channel.outputExecutioner.assert_called_once_with('cat ' + shlex.quote(self.path))
        self.assertEqual(['cat', self.path], shlex.split(self.channel.outputExecutioner.call_args[0][0]))

    def test_root_does_not_ask_itself_again(self):
        self.closed(0)
        with self.assertRaises(PermissionError):
            self.read(self.path)
        self.channel.outputExecutioner.assert_not_called()

    def test_a_missing_file_stays_an_error(self):
        self.os.geteuid.return_value = 5003
        with self.assertRaises(FileNotFoundError):
            self.read(self.path)
        self.channel.outputExecutioner.assert_not_called()


class RecordTests(unittest.TestCase):
    def source(self):
        tree = ast.parse(SOURCE.read_text())
        cls = next(n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == 'DNS')
        method = next(n for n in cls.body if isinstance(n, ast.FunctionDef) and n.name == 'createDKIMRecords')
        return ast.get_source_segment(SOURCE.read_text(), method) if hasattr(ast, 'get_source_segment') else SOURCE.read_text()

    def test_the_record_is_made_from_that_reader_and_no_other_command(self):
        text = self.source()
        self.assertIn('DNS.readDKIMPublicFile(path)', text)
        self.assertNotIn('"cat "', text)

    def test_a_name_that_is_no_domain_name_never_becomes_a_path(self):
        text = SOURCE.read_text()
        check = text.index("if '/' in topLevelDomain or topLevelDomain.startswith('.'):")
        self.assertLess(check, text.index('output = DNS.readDKIMPublicFile(path)'))


if __name__ == '__main__':
    unittest.main()
