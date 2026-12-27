import ast
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch


source = Path(__file__).with_name('virtualHostUtilities.py').read_text()
cls = next(n for n in ast.parse(source).body if isinstance(n, ast.ClassDef)
           and n.name == 'virtualHostUtilities')


def function(name, namespace):
    node = next(n for n in cls.body if isinstance(n, ast.FunctionDef) and n.name == name)
    node.decorator_list = []
    module = ast.fix_missing_locations(ast.Module(body=[node], type_ignores=[]))
    exec(compile(module, '<actual mail TLS helper>', 'exec'), namespace)
    return namespace[name]


class MailTLSAvailabilityTests(unittest.TestCase):
    def test_real_validator_controls_availability(self):
        ssl, logger = Mock(), Mock()
        validate = function('hasUsableMailTLS', {'sslUtilities':ssl, 'logging':logger})
        self.assertTrue(validate('fixture.example'))
        # The name is the imported module; the check is a method of its class.
        ssl.sslUtilities.validateACMECertificate.assert_called_with(
            '/etc/letsencrypt/live/fixture.example/fullchain.pem',
            '/etc/letsencrypt/live/fixture.example/privkey.pem')
        for failure in (FileNotFoundError(), ValueError('invalid certificate')):
            ssl.sslUtilities.validateACMECertificate.side_effect = failure
            self.assertFalse(validate('fixture.example'))

    def test_missing_root_tls_stops_before_config_changes_or_service_calls(self):
        host, process, logger = Mock(), Mock(), Mock()
        host.emailServicesInstalled.return_value = True
        host.hasUsableMailTLS.return_value = False
        setup = function('setupAutoDiscover', {
            'virtualHostUtilities':host, 'ProcessUtilities':process, 'logging':logger})
        with patch('builtins.open', side_effect=AssertionError('no config writes allowed')):
            setup(True, '/unused', 'fixture.example', SimpleNamespace(userName='admin'))
        host.createDomain.assert_not_called()
        process.executioner.assert_not_called()

    def test_child_sni_block_is_guarded_independently(self):
        node = next(n for n in cls.body if isinstance(n, ast.FunctionDef)
                    and n.name == 'setupAutoDiscover')
        branch = next(n for n in node.body if isinstance(n, ast.If)
                      and isinstance(n.test, ast.Name) and n.test.id == 'mailDomain')
        guarded = [n for n in branch.body if isinstance(n, ast.If)
                   and any(isinstance(part, ast.Call) and getattr(part.func, 'attr', '') == 'hasUsableMailTLS'
                           and [getattr(argument, 'id', '') for argument in part.args] == ['childDomain']
                           for part in ast.walk(n.test))]
        self.assertEqual(1, len(guarded))
        # ast.get_source_segment() does not exist in Python 3.6.
        self.assertIn('getDovecotSNIBlock', ast.dump(guarded[0]))
        self.assertIn('postmap', ast.dump(guarded[0]))


HERE = Path(__file__).resolve().parent
ssl_source = (HERE / 'sslUtilities.py').read_text()
ssl_tree = ast.parse(ssl_source)
ssl_class = next(n for n in ssl_tree.body if isinstance(n, ast.ClassDef) and n.name == 'sslUtilities')


def names(body):
    found = set()
    for node in body:
        if isinstance(node, (ast.FunctionDef, ast.ClassDef)):
            found.add(node.name)
        elif isinstance(node, ast.Assign):
            found.update(target.id for target in node.targets if isinstance(target, ast.Name))
        elif isinstance(node, (ast.Import, ast.ImportFrom)):
            found.update((alias.asname or alias.name).split('.')[0] for alias in node.names)
    return found


class RealModuleTests(unittest.TestCase):
    """The mail address and certificate of new websites were missing since October
    2026: the check was called on the module instead of its class, and the error
    of that looked like a website without a certificate."""

    def test_every_name_used_from_the_certificate_module_exists(self):
        self.assertIn('from plogical import sslUtilities\n', source)
        module, methods = names(ssl_tree.body), names(ssl_class.body)
        used = 0
        for node in ast.walk(ast.parse(source)):
            if not isinstance(node, ast.Attribute):
                continue
            if isinstance(node.value, ast.Name) and node.value.id == 'sslUtilities':
                used += 1
                self.assertIn(node.attr, module, 'line %s' % node.lineno)
            elif (isinstance(node.value, ast.Attribute) and node.value.attr == 'sslUtilities'
                    and isinstance(node.value.value, ast.Name) and node.value.value.id == 'sslUtilities'):
                self.assertIn(node.attr, methods, 'line %s' % node.lineno)
        self.assertGreater(used, 3)

    def test_real_certificates_through_the_real_check(self):
        try:
            import OpenSSL  # noqa: F401
        except ImportError:
            self.skipTest('pyOpenSSL is not installed here')
        if not shutil.which('openssl'):
            self.skipTest('openssl is not installed here')
        scope = {'re': re}
        wanted = [n for n in ssl_class.body if getattr(n, 'name', '') in ('validateACMECertificate', 'isStagingCertificate')]
        self.assertEqual(2, len(wanted))
        real = ast.ClassDef(name='sslUtilities', bases=[], keywords=[], body=wanted, decorator_list=[])
        exec(compile(ast.fix_missing_locations(ast.Module(body=[real], type_ignores=[])), 'sslUtilities', 'exec'), scope)
        with tempfile.TemporaryDirectory() as folder:
            def openssl(*arguments):
                subprocess.run(('openssl',) + arguments, cwd=folder, check=True,
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            for name in ('ca', 'site', 'other'):
                openssl('genrsa', '-out', name + '.key', '2048')
            openssl('req', '-x509', '-new', '-key', 'ca.key', '-subj', '/CN=Fixture CA', '-days', '9', '-out', 'ca.pem')
            openssl('req', '-x509', '-new', '-key', 'site.key', '-subj', '/CN=site.example', '-days', '9', '-out', 'self.pem')
            openssl('req', '-new', '-key', 'site.key', '-subj', '/CN=site.example', '-out', 'site.csr')
            openssl('x509', '-req', '-in', 'site.csr', '-CA', 'ca.pem', '-CAkey', 'ca.key', '-set_serial', '7',
                    '-days', '9', '-out', 'site.pem')
            pairs = {'good.example': ('site.pem', 'site.key'), 'self.example': ('self.pem', 'site.key'),
                     'mixed.example': ('site.pem', 'other.key')}

            def redirected(path, *arguments, **options):
                domain, kind = path.split('/')[-2:]
                if path.startswith('/etc/letsencrypt/live/') and domain in pairs:
                    return open(os.path.join(folder, pairs[domain][kind == 'privkey.pem']), *arguments, **options)
                raise FileNotFoundError(path)
            scope['open'] = redirected
            logger = Mock()
            usable = function('hasUsableMailTLS', {
                'sslUtilities': SimpleNamespace(sslUtilities=scope['sslUtilities']), 'logging': logger})
            self.assertTrue(usable('good.example'))
            logger.CyberCPLogFileWriter.writeToFile.assert_not_called()
            for domain in ('self.example', 'mixed.example', 'absent.example'):
                self.assertFalse(usable(domain), domain)


class FixMailSSLAnswerTests(unittest.TestCase):
    """The button said "applied successfully" also when nothing could be set up."""

    def setUp(self):
        manager = ast.parse((HERE.parent / 'mailServer/mailserverManager.py').read_text())
        body = next(n for n in manager.body if isinstance(n, ast.ClassDef) and n.name == 'MailServerManager').body
        wanted = [n for n in body if getattr(n, 'name', '') in ('mailCertificateConfigured', 'fixMailSSL')]
        self.assertEqual(2, len(wanted))
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.map = Path(self.temporary.name) / 'vmail_ssl.map'
        self.process = Mock()
        paths = {'/etc/postfix/vmail_ssl.map': str(self.map)}
        site = SimpleNamespace(admin=SimpleNamespace(userName='owner'))
        import json
        import shlex
        scope = {
            'json': json, 'shlex': shlex, 'ProcessUtilities': self.process, 'virtualHostUtilities': SimpleNamespace(cyberPanel='/panel'),
            'ACLManager': Mock(checkOwnership=Mock(return_value=1)), 'Administrator': Mock(), 'HttpResponse': json.loads,
            'Websites': SimpleNamespace(objects=SimpleNamespace(get=lambda domain: site)),
            'os': SimpleNamespace(path=SimpleNamespace(exists=lambda path: os.path.exists(paths.get(path, path)))),
            'open': lambda path, *a, **k: open(paths.get(path, path), *a, **k)}
        cls = ast.ClassDef(name='Manager', bases=[], keywords=[], body=wanted, decorator_list=[])
        exec(compile(ast.fix_missing_locations(ast.Module(body=[cls], type_ignores=[])), 'manager', 'exec'), scope)
        self.manager = scope['Manager']()
        self.manager.request = SimpleNamespace(session={'userID': 1})

    def answer(self):
        return self.manager.fixMailSSL({'websiteName': 'site.example'})

    def test_without_an_entry_the_answer_says_what_is_needed(self):
        for text in (None, '', 'mysite.example /k /c\nmail.site.example /k /c\n'):
            with self.subTest(text=text):
                if text is not None:
                    self.map.write_text(text)
                answer = self.answer()
                self.assertEqual(0, answer['status'])
                self.assertIn('site.example needs a valid SSL certificate', answer['error_message'])

    def test_with_an_entry_the_answer_is_success(self):
        def configured(command):
            self.map.write_text('mail.site.example /k /c\nsite.example /k /c\n')
        self.process.executioner.side_effect = configured
        self.assertEqual({'status': 1, 'error_message': 'None'}, self.answer())


if __name__ == '__main__':
    unittest.main()
