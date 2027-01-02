"""Postfix and Dovecot get a certificate that was renewed outside the weekly job (by acme.sh on its own days)."""
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from plogical.test_renew_service_lifecycle import ROOT, load_definition

COMMANDS = ['postmap -F hash:/etc/postfix/vmail_ssl.map', 'systemctl restart postfix', 'doveadm reload']


class MailCertificateTests(unittest.TestCase):
    def setUp(self):
        holder = tempfile.TemporaryDirectory()
        self.addCleanup(holder.cleanup)
        self.folder = Path(holder.name)
        self.execute = Mock()
        self.log = Mock()
        websites, children = Mock(), Mock()
        websites.objects.filter.return_value = []
        children.objects.all.return_value = []
        namespace = dict(os=os, logging=self.log, time=Mock(), Websites=websites, ChildDomains=children,
                         ProcessUtilities=Mock(normalExecutioner=self.execute), refresh_ftp_certificate=Mock(),
                         virtualHostUtilities=Mock(), OpenSSL=Mock(), datetime=Mock())
        self.renew = load_definition(ROOT / 'plogical/renew.py', 'Renew', namespace)()
        self.renew.MAIL_CERTIFICATE_MAP = str(self.folder / 'vmail_ssl.map')

    def files(self, compiled_age, certificate_age, lines=None):
        """Ages in seconds before now; None leaves the file out."""
        now = 2000000000
        key, cert = self.folder / 'privkey.pem', self.folder / 'fullchain.pem'
        key.write_text('key')
        os.utime(str(key), (now - 9000, now - 9000))
        if certificate_age is None:
            if cert.exists():
                cert.unlink()
        else:
            cert.write_text('certificate')
            os.utime(str(cert), (now - certificate_age, now - certificate_age))
        Path(self.renew.MAIL_CERTIFICATE_MAP).write_text(
            lines if lines is not None else 'mail.example.test %s %s\n' % (key, cert))
        table = Path(self.renew.MAIL_CERTIFICATE_MAP + '.db')
        if compiled_age is None:
            if table.exists():
                table.unlink()
        else:
            table.write_text('table')
            os.utime(str(table), (now - compiled_age, now - compiled_age))

    def commands(self):
        return [call[0][0] for call in self.execute.call_args_list]

    def test_a_certificate_renewed_by_another_tool_reaches_the_mail_services(self):
        self.files(compiled_age=5000, certificate_age=100)
        self.renew.SSLObtainer()
        self.assertEqual(COMMANDS, self.commands())
        self.assertIn('fullchain.pem', self.log.writeToFile.call_args_list[-2][0][0])

    def test_nothing_newer_than_the_table_restarts_nothing(self):
        self.files(compiled_age=100, certificate_age=5000)
        self.renew.SSLObtainer()
        self.assertEqual([], self.commands())

    def test_a_server_without_mail_certificates_restarts_nothing(self):
        self.renew.SSLObtainer()                                   # no map at all
        self.files(compiled_age=None, certificate_age=100)         # a map that was never compiled
        self.renew.SSLObtainer()
        self.files(compiled_age=5000, certificate_age=None)        # the map names a file that is gone
        self.renew.SSLObtainer()
        self.files(compiled_age=5000, certificate_age=100, lines='# a note\n\nmail.example.test\nname relative/path.pem\n')
        self.renew.SSLObtainer()
        self.assertEqual([], self.commands())

    def test_a_renewal_by_this_job_restarts_the_services_once(self):
        self.files(compiled_age=5000, certificate_age=100)
        self.renew.Websites = None
        with patch.object(self.renew, '_mail_certificates_changed', return_value=True) as changed:
            with patch.object(self.renew, '_check_and_renew_ssl', return_value=True):
                self.renew.SSLObtainer()
        self.assertEqual(COMMANDS, self.commands())

    def test_the_panel_service_is_never_restarted_here(self):
        self.files(compiled_age=5000, certificate_age=100)
        self.renew.SSLObtainer()
        self.assertFalse(any('lscpd' in command for command in self.commands()))


if __name__ == '__main__':
    unittest.main()
