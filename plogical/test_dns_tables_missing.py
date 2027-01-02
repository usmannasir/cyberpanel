"""A program in which the DNS tables could not be loaded says so, and a website deletion fails with the reason."""
import ast
import os
from pathlib import Path
import shutil
import tempfile
from types import SimpleNamespace as NS
import unittest
from unittest import mock

HERE = Path(__file__).parent
SOURCE = (HERE / 'dnsUtilities.py').read_text()


def method(path, cls_name, name, scope):
    tree = ast.parse((HERE / path).read_text())
    cls = next(n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == cls_name)
    node = next(n for n in cls.body if isinstance(n, ast.FunctionDef) and n.name == name)
    node.decorator_list = []
    exec(compile(ast.Module(body=[node], type_ignores=[]), path, 'exec'), scope)
    return scope[name]


class MissingTablesTests(unittest.TestCase):
    def test_deleting_a_zone_without_the_tables_fails_with_the_reason_and_no_name_error(self):
        log = mock.Mock()
        scope = {'logging': NS(CyberCPLogFileWriter=NS(writeToFile=log)),
                 'DNS_TABLES_ERROR': "ModuleNotFoundError: No module named 'dns.models'"}
        delete = method('dnsUtilities.py', 'DNS', 'deleteDNSZone', scope)
        self.assertEqual(0, delete('fixture.test'))
        text = log.call_args[0][0]
        self.assertIn('fixture.test', text)
        self.assertIn("No module named 'dns.models'", text)
        self.assertNotIn('is not defined', text)

    def test_the_loading_error_is_kept_and_logged_when_the_program_starts(self):
        tree = ast.parse(SOURCE)
        attempt = next(n for n in tree.body if isinstance(n, ast.Try)
                       and any(isinstance(s, ast.ImportFrom) and s.module == 'dns.models' for s in n.body))
        log = mock.Mock()
        scope = {'logging': NS(CyberCPLogFileWriter=NS(writeToFile=log)), '__builtins__': dict(__builtins__) if isinstance(__builtins__, dict) else dict(vars(__builtins__))}
        scope['__builtins__']['__import__'] = mock.Mock(side_effect=ImportError("No module named 'dns.models'"))
        exec(compile(ast.Module(body=[attempt], type_ignores=[]), 'dns-load', 'exec'), scope)
        self.assertNotIn('Domains', scope)
        self.assertEqual("ImportError: No module named 'dns.models'", scope['DNS_TABLES_ERROR'])
        self.assertIn("No module named 'dns.models'", log.call_args[0][0])

    def test_a_log_that_cannot_be_written_does_not_stop_the_program(self):
        tree = ast.parse(SOURCE)
        attempt = next(n for n in tree.body if isinstance(n, ast.Try)
                       and any(isinstance(s, ast.ImportFrom) and s.module == 'dns.models' for s in n.body))
        scope = {'logging': NS(CyberCPLogFileWriter=NS(writeToFile=mock.Mock(side_effect=OSError('no log folder')))),
                 '__builtins__': dict(__builtins__) if isinstance(__builtins__, dict) else dict(vars(__builtins__))}
        scope['__builtins__']['__import__'] = mock.Mock(side_effect=ImportError('away'))
        exec(compile(ast.Module(body=[attempt], type_ignores=[]), 'dns-load', 'exec'), scope)
        self.assertEqual('ImportError: away', scope['DNS_TABLES_ERROR'])


class CertificateToolFolderTests(unittest.TestCase):
    def test_the_upgrade_makes_the_folder_of_the_certificate_tool_when_it_is_missing(self):
        holder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, holder)
        source = os.path.join(holder, 'dns_cyberpanel.sh')
        open(source, 'w').write('#!/bin/sh\n')
        target = os.path.join(holder, 'root', '.acme.sh', 'dns_cyberpanel.sh')
        real_copy = shutil.copy
        fake_os = mock.Mock(wraps=os)
        fake_os.path = mock.Mock(wraps=os.path)
        fake_os.path.exists.side_effect = lambda path: os.path.exists(target)
        fake_os.path.dirname.side_effect = lambda path: os.path.dirname(target)
        fake_os.makedirs.side_effect = lambda path, mode=0o777, exist_ok=False: os.makedirs(path, mode=mode, exist_ok=exist_ok)
        fake_os.remove.side_effect = lambda path: os.remove(target)
        fake_shutil = NS(copy=lambda a, b: real_copy(source, target))
        upgrade = NS(executioner=mock.Mock())
        install = method('upgrade.py', 'Upgrade', 'installDNS_CyberPanelACMEFile',
                         {'os': fake_os, 'shutil': fake_shutil, 'Upgrade': upgrade})
        install()
        self.assertTrue(os.path.isfile(target))
        self.assertEqual(0o700, os.stat(os.path.dirname(target)).st_mode & 0o777)
        install()                                   # and again, with the folder and the file there
        self.assertTrue(os.path.isfile(target))


if __name__ == '__main__':
    unittest.main()
