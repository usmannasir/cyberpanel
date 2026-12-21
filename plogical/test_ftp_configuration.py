import ast
import os
import pathlib
import shutil
import subprocess
import sys
import tempfile
import unittest

from plogical.ftpConfiguration import (FTP_CERTIFICATE_NOTE, hostname_certificate, pure_ftpd_service_name,
                                       refresh_ftp_certificate, write_chroot_everyone)

REPOSITORY = pathlib.Path(__file__).resolve().parents[1]
OPENSSL = shutil.which('openssl')


class FTPConfigurationTests(unittest.TestCase):

    def test_all_ubuntu_variants_use_mysql_service(self):
        ubuntu_distros = (0, 3)
        self.assertEqual('pure-ftpd-mysql', pure_ftpd_service_name(0, ubuntu_distros))
        self.assertEqual('pure-ftpd-mysql', pure_ftpd_service_name(3, ubuntu_distros))
        self.assertEqual('pure-ftpd', pure_ftpd_service_name(2, ubuntu_distros))

    def test_chroot_setting_is_written(self):
        with tempfile.TemporaryDirectory() as directory:
            config_path = write_chroot_everyone(os.path.join(directory, 'conf'))
            with open(config_path) as handle:
                self.assertEqual('yes\n', handle.read())

    def test_data_hub_links_to_ftp_deletion(self):
        repository = pathlib.Path(__file__).parents[1]
        hub = (repository / 'baseTemplate' / 'templates' / 'baseTemplate' / 'hub.html').read_text()
        self.assertIn("{% url 'deleteFTPAccount' %}", hub)
        self.assertIn('admin or deleteFTPAccount', hub)


def make_certificate(folder, name, subject, key_type=('ec', '-pkeyopt', 'ec_paramgen_curve:prime256v1')):
    """A key and its self-signed certificate from the openssl program: (certificate, key)."""
    key, certificate = folder / (name + '.key'), folder / (name + '.pem')
    subprocess.run([OPENSSL, 'req', '-x509', '-nodes', '-days', '2', '-newkey'] + list(key_type) +
                   ['-subj', subject, '-keyout', str(key), '-out', str(certificate)],
                   check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    return certificate.read_bytes(), key.read_bytes()


@unittest.skipUnless(OPENSSL, 'the openssl program makes the test certificates')
class HostnameCertificateForFTPTests(unittest.TestCase):
    """Pure-FTPd is given the server's hostname certificate, on a relocated disposable server.

    No real service is touched: systemctl is a stand-in that records what it is asked.
    """

    @classmethod
    def setUpClass(cls):
        cls.material = tempfile.TemporaryDirectory()
        folder = pathlib.Path(cls.material.name)
        cls.host = make_certificate(folder, 'host', '/CN=host.example.test')
        cls.renewed = make_certificate(folder, 'renewed', '/CN=host.example.test')
        cls.intermediate = make_certificate(folder, 'intermediate', '/CN=Test Intermediate')[0]
        cls.own = make_certificate(folder, 'own', '/CN=ftp.administrator.test')
        # What the installer and "Reset FTP" write: key and certificate in one file.
        installer = make_certificate(folder, 'installer', '/C=US/ST=Denial/L=Springfield/O=Dis/CN=www.example.com',
                                     ('rsa:2048',))
        cls.installer = installer[1] + installer[0]

    @classmethod
    def tearDownClass(cls):
        cls.material.cleanup()

    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = pathlib.Path(self.temporary.name).resolve()
        for folder in ('usr/local/lscp/conf', 'etc/letsencrypt/live/host.example.test', 'etc/ssl/private',
                       'etc/pure-ftpd', 'usr/sbin'):
            (self.root / folder).mkdir(parents=True)
        self.panel = self.root / 'usr/local/lscp/conf'
        self.live = self.root / 'etc/letsencrypt/live/host.example.test'
        self.target = self.root / 'etc/ssl/private/pure-ftpd.pem'
        self.config = self.root / 'etc/pure-ftpd/pure-ftpd.conf'
        self.service, self.running, self.refuses_panel_copy = 'pure-ftpd', True, False
        self.calls, self.messages = [], []

    # --- the disposable server ---

    def config_file_layout(self):
        """AlmaLinux: the server is started with the panel's pure-ftpd.conf."""
        shutil.copy(str(REPOSITORY / 'install/pure-ftpd-one/pure-ftpd.conf'), str(self.config))
        self.config.chmod(0o600)
        return self.config.read_text()

    def wrapper_layout(self):
        """Ubuntu: the Debian wrapper starts the server and pure-ftpd.conf is not read."""
        (self.root / 'usr/sbin/pure-ftpd-wrapper').write_text('#!/usr/bin/perl\n')
        self.service = 'pure-ftpd-mysql'
        return self.config_file_layout()

    def issue(self, pair):
        """What issuing or renewing the hostname certificate leaves on the server."""
        (self.live / 'fullchain.pem').write_bytes(pair[0] + self.intermediate)
        (self.live / 'privkey.pem').write_bytes(pair[1])
        for link, name in (('cert.pem', 'fullchain.pem'), ('key.pem', 'privkey.pem')):
            if not (self.panel / link).is_symlink():
                (self.panel / link).symlink_to(self.live / name)

    def copy_of(self, pair):
        return FTP_CERTIFICATE_NOTE + pair[1].strip() + b'\n' + (pair[0] + self.intermediate).strip() + b'\n'

    def systemctl(self, *arguments):
        self.calls.append(arguments)
        if arguments[0] == 'restart':
            self.running = not (self.refuses_panel_copy and self.target.exists()
                                and self.target.read_bytes().startswith(b'# Written by CyberPanel'))
            return 0 if self.running else 1
        return 0 if arguments[-1] == self.service and self.running else 3

    def refresh(self):
        return refresh_ftp_certificate(log=self.messages.append, run=self.systemctl, root=str(self.root))

    def restarts(self):
        return [call for call in self.calls if call[0] == 'restart']

    # --- nothing to do ---

    def test_nothing_changes_without_a_hostname_certificate(self):
        config = self.config_file_layout()
        self.target.write_bytes(self.installer)
        # The installer's self-signed panel certificate: plain files, not links.
        (self.panel / 'cert.pem').write_bytes(self.own[0])
        (self.panel / 'key.pem').write_bytes(self.own[1])
        self.assertIsNone(hostname_certificate(str(self.root)))
        self.assertEqual('no hostname certificate', self.refresh())
        # Links to somewhere else are not a hostname certificate either.
        for name in ('cert.pem', 'key.pem'):
            (self.root / 'etc/ssl/private' / name).write_bytes(self.own[name == 'key.pem'])
            (self.panel / name).unlink()
            (self.panel / name).symlink_to(self.root / 'etc/ssl/private' / name)
        self.assertEqual('no hostname certificate', self.refresh())
        self.assertEqual((config, self.installer), (self.config.read_text(), self.target.read_bytes()))
        self.assertEqual(([], []), (self.calls, self.messages))

    def test_a_server_without_pure_ftpd_is_left_alone(self):
        self.issue(self.host)
        self.assertEqual('no FTP server', self.refresh())
        self.assertEqual([], os.listdir(str(self.root / 'etc/ssl/private')))
        self.assertEqual([], self.calls)

    # --- the two layouts ---

    def test_config_file_layout_gets_the_certificate_and_a_certfile_line(self):
        config = self.config_file_layout()
        self.target.write_bytes(self.installer)
        self.issue(self.host)
        self.assertEqual('updated', self.refresh())
        self.assertEqual(self.copy_of(self.host), self.target.read_bytes())
        self.assertEqual(0o600, self.target.stat().st_mode & 0o777)
        lines = self.config.read_text().splitlines(True)
        setting = 'CertFile                    %s\n' % self.target
        self.assertEqual(setting, lines[lines.index('TLS                         1\n') + 1])
        self.assertEqual(config, ''.join(line for line in lines if line != setting))
        self.assertEqual(0o600, self.config.stat().st_mode & 0o777)
        self.assertEqual([('restart', 'pure-ftpd')], self.restarts())
        self.assertEqual(['Pure-FTPd uses the certificate of host.example.test.'], self.messages)
        # The weekly run finds nothing to do and leaves the server alone.
        self.assertEqual('unchanged', self.refresh())
        self.assertEqual(1, len(self.restarts()))
        self.assertEqual(1, len(self.messages))
        self.assertEqual(['pure-ftpd.pem'], os.listdir(str(self.root / 'etc/ssl/private')))
        self.assertEqual(['pure-ftpd.conf'], os.listdir(str(self.root / 'etc/pure-ftpd')))

    def test_wrapper_layout_replaces_the_installer_certificate_and_no_setting(self):
        config = self.wrapper_layout()
        self.target.write_bytes(self.installer)
        self.issue(self.host)
        self.assertEqual('updated', self.refresh())
        self.assertEqual(self.copy_of(self.host), self.target.read_bytes())
        self.assertEqual(config, self.config.read_text())
        self.assertEqual([('restart', 'pure-ftpd-mysql')], self.restarts())

    def test_a_renewed_certificate_is_copied_and_the_server_restarts_once(self):
        for layout in (self.config_file_layout, self.wrapper_layout):
            with self.subTest(layout=layout.__name__):
                layout()
                self.issue(self.host)
                self.refresh()
                self.calls = []
                self.issue(self.renewed)
                self.assertEqual('updated', self.refresh())
                self.assertEqual(self.copy_of(self.renewed), self.target.read_bytes())
                self.assertEqual('unchanged', self.refresh())
                self.assertEqual(1, len(self.restarts()))

    def test_a_missing_certificate_file_is_created(self):
        self.config_file_layout()
        shutil.rmtree(str(self.root / 'etc/ssl/private'))
        self.issue(self.host)
        self.assertEqual('updated', self.refresh())
        self.assertEqual(self.copy_of(self.host), self.target.read_bytes())
        self.assertEqual(0o700, (self.root / 'etc/ssl/private').stat().st_mode & 0o777)

    def test_the_rest_of_the_configuration_is_kept_byte_for_byte(self):
        # A comment in another character set, and Windows line ends, as an administrator may have left them.
        self.config_file_layout()
        config = b'# caf\xe9\r\n' + self.config.read_bytes()
        self.config.write_bytes(config)
        self.issue(self.host)
        self.assertEqual('updated', self.refresh())
        setting = ('CertFile                    %s\n' % self.target).encode()
        self.assertEqual(1, self.config.read_bytes().count(setting))
        self.assertEqual(config, self.config.read_bytes().replace(setting, b''))

    def test_a_stopped_server_is_not_started(self):
        self.config_file_layout()
        self.running = False
        self.issue(self.host)
        self.assertEqual('updated', self.refresh())
        self.assertEqual(self.copy_of(self.host), self.target.read_bytes())
        self.assertEqual([], self.restarts())
        self.assertIn('from its next start', self.messages[0])

    # --- what an administrator set up stays ---

    def test_an_administrators_certificate_in_the_file_is_kept(self):
        for layout in (self.config_file_layout, self.wrapper_layout):
            with self.subTest(layout=layout.__name__):
                config = layout()
                self.target.write_bytes(self.own[1] + self.own[0])
                self.issue(self.host)
                self.assertEqual('own certificate kept', self.refresh())
                self.assertEqual(self.own[1] + self.own[0], self.target.read_bytes())
                self.assertEqual(config, self.config.read_text())
                self.assertEqual([], self.calls)

    def test_an_administrators_setting_is_kept(self):
        for setting in ('CertFile /etc/pki/own/ftp.pem', 'certfile "/etc/pki/own/ftp.pem"',
                        'CertFileAndKey "/etc/pki/own/ftp.crt" "/etc/pki/own/ftp.key"'):
            with self.subTest(setting=setting):
                config = self.config_file_layout() + setting + '\n'
                self.config.write_text(config)
                self.target.write_bytes(self.installer)
                self.issue(self.host)
                self.assertEqual('own certificate kept', self.refresh())
                self.assertEqual((config, self.installer), (self.config.read_text(), self.target.read_bytes()))
                self.assertEqual([], self.calls)

    def test_a_commented_setting_and_a_setting_for_the_panel_file_are_not_another_choice(self):
        config = self.config_file_layout()
        self.issue(self.host)
        self.config.write_text(config + '# CertFile                     /etc/ssl/private/pure-ftpd.pem\n')
        self.assertEqual('updated', self.refresh())
        self.assertEqual(1, self.config.read_text().count('\nCertFile '))
        # The line an administrator wrote for this same file, with a hand-made copy of the certificate.
        self.config.write_text(config + 'CertFile %s\n' % self.target)
        self.target.write_bytes(self.host[1] + self.host[0] + self.intermediate)
        self.assertEqual('updated', self.refresh())
        self.assertEqual(config + 'CertFile %s\n' % self.target, self.config.read_text())
        self.assertEqual(self.copy_of(self.host), self.target.read_bytes())

    # --- nothing unusable reaches the server ---

    def test_a_certificate_that_does_not_match_its_key_is_not_installed(self):
        config = self.config_file_layout()
        self.target.write_bytes(self.installer)
        self.issue((self.host[0], self.own[1]))
        self.assertEqual('hostname certificate not usable', self.refresh())
        self.assertEqual((config, self.installer), (self.config.read_text(), self.target.read_bytes()))
        self.assertEqual(['pure-ftpd.pem'], os.listdir(str(self.root / 'etc/ssl/private')))
        self.assertEqual([], self.calls)
        self.assertIn('was not given to Pure-FTPd', self.messages[0])

    def test_the_previous_state_returns_when_the_server_does_not_start(self):
        for before in (self.installer, None):
            with self.subTest(file_before=before is not None):
                config = self.config_file_layout()
                if before is None:
                    self.target.unlink()
                else:
                    self.target.write_bytes(before)
                self.calls, self.running, self.refuses_panel_copy = [], True, True
                self.issue(self.host)
                self.assertEqual('previous certificate put back', self.refresh())
                self.assertEqual(before, self.target.read_bytes() if self.target.exists() else None)
                self.assertEqual(config, self.config.read_text())
                self.assertEqual(0o600, self.config.stat().st_mode & 0o777)
                self.assertEqual(2, len(self.restarts()))
                self.assertTrue(self.running)
                self.assertIn('previous certificate was put back', self.messages[-1])


class CallerTests(unittest.TestCase):
    """Where the panel gives Pure-FTPd the certificate: issue, weekly renewal, FTP reset, upgrade."""

    def source(self, name, start, end):
        text = (REPOSITORY / name).read_text(encoding='utf-8')
        return text[text.index(start):text.index(end, text.index(start))]

    def test_issuing_the_hostname_certificate_refreshes_ftp_before_the_panel_restarts(self):
        body = self.source('plogical/virtualHostUtilities.py', '    def issueSSLForHostName(', '    def issueSSLForMailServer(')
        linked = body.index("command = 'ln -s %s %s' % (pathToStoreSSLPrivKey, destPrivKey)")
        refreshed = body.index('refresh_ftp_certificate(')
        self.assertLess(body.index('if retValues[0] != 1:'), linked)
        self.assertLess(linked, refreshed)
        self.assertLess(refreshed, body.index("command = 'systemctl restart lscpd'"))
        self.assertIn('except BaseException as msg:', body[refreshed:body.index('if skipLSCPDRestart:')])

    def test_ftp_reset_puts_the_hostname_certificate_back_before_the_server_starts(self):
        body = self.source('ftp/ftpManager.py', '    def ResetFTPConfigurations(self):', '\ndef main():')
        refreshed = body.index('refresh_ftp_certificate(')
        self.assertLess(body.index('self.installPureFTPDConfigurations('), refreshed)
        self.assertLess(refreshed, body.index('self.startPureFTPD()'))

    def test_the_upgrade_refreshes_ftp_and_never_fails_because_of_it(self):
        source = (REPOSITORY / 'plogical/upgrade.py').read_text(encoding='utf-8')
        start = source.index('from plogical.ftpConfiguration import refresh_ftp_certificate')
        step = source[source.rindex('        try:', 0, start):source.index('\n\n', start)]
        self.assertIn('refresh_ftp_certificate(', step)
        self.assertIn('except Exception as error:\n            Upgrade.warn(', step)
        self.assertLess(source.index('Upgrade.fixPermissions()\n'), start)

    def test_the_certificate_code_parses_on_python_3_6(self):
        options = {'feature_version': (3, 6)} if sys.version_info >= (3, 8) else {}
        for source in ('plogical/ftpConfiguration.py', 'plogical/test_ftp_configuration.py'):
            ast.parse((REPOSITORY / source).read_text(encoding='utf-8'), **options)


if __name__ == '__main__':
    unittest.main()
