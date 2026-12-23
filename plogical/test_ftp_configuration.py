import ast
import io
import os
import pathlib
import shutil
import subprocess
import sys
import tempfile
import unittest
from types import SimpleNamespace
from unittest import mock

from plogical.ftpConfiguration import (FTP_CERTIFICATE_NOTE, hostname_certificate, match_password_setting,
                                       pure_ftpd_service_name, refresh_ftp_certificate, server_hostname,
                                       stores_crypt_passwords, write_chroot_everyone)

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


def make_authority(folder, name, subject):
    """Files of an authority that signs the test certificates: (certificate, key)."""
    make_certificate(folder, name, subject)
    return folder / (name + '.pem'), folder / (name + '.key')


def issue_certificate(folder, name, hostnames, authority, expired=False):
    """A key and its certificate signed by an authority: (certificate, key)."""
    validity = ['-days', '2']
    if expired:
        # OpenSSL 3.5 refuses a negative number of days; older versions do not know the dates.
        known = subprocess.run([OPENSSL, 'x509', '-help'], stdout=subprocess.PIPE, stderr=subprocess.STDOUT).stdout
        validity = (['-not_before', '20260101000000Z', '-not_after', '20260102000000Z'] if b'-not_after' in known
                    else ['-days', '-1'])
    key, request, certificate, extensions = (folder / (name + end) for end in ('.key', '.csr', '.pem', '.ext'))
    extensions.write_text('subjectAltName=' + ','.join('DNS:' + hostname for hostname in hostnames) + '\n')
    for command in (['req', '-new', '-nodes', '-newkey', 'ec', '-pkeyopt', 'ec_paramgen_curve:prime256v1',
                     '-subj', '/CN=' + hostnames[0], '-keyout', str(key), '-out', str(request)],
                    ['x509', '-req', '-in', str(request), '-CA', str(authority[0]), '-CAkey', str(authority[1]),
                     '-set_serial', '7', '-extfile', str(extensions), '-out', str(certificate)] + validity):
        subprocess.run([OPENSSL] + command, check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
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
        authority = make_authority(folder, 'intermediate', '/CN=Test Intermediate')
        staging = make_authority(folder, 'staging', '/O=(STAGING) Test/CN=(STAGING) Test Intermediate')
        cls.intermediate = authority[0].read_bytes()
        cls.host = issue_certificate(folder, 'host', ['host.example.test'], authority)
        cls.renewed = issue_certificate(folder, 'renewed', ['host.example.test'], authority)
        cls.wildcard = issue_certificate(folder, 'wildcard', ['*.example.test'], authority)
        cls.other_name = issue_certificate(folder, 'other', ['www.example.test'], authority)
        cls.expired = issue_certificate(folder, 'expired', ['host.example.test'], authority, expired=True)
        cls.staging = issue_certificate(folder, 'staged', ['host.example.test'], staging)
        # A server image of a hosting company links the panel to a self-signed certificate.
        cls.placeholder = make_certificate(folder, 'placeholder', '/CN=alma-cyberpanel.localhost')
        cls.own = make_certificate(folder, 'own', '/CN=ftp.administrator.test')
        # What AlmaLinux's pure-ftpd package makes for itself with sscg.
        cls.packaged = issue_certificate(folder, 'packaged', ['server-1'], make_authority(
            folder, 'sscg', '/C=US/O=Unspecified/OU=ca-2194862363113599609/CN=server-1'))
        cls.own_issued = issue_certificate(folder, 'own_issued', ['ftp.administrator.test'], authority)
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
        self.hostname = 'another.example.test'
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

    def image_placeholder(self, pair=None):
        """What such an image has: the panel's links lead to its self-signed certificate."""
        folder = self.root / 'etc/letsencrypt/live/alma-cyberpanel.localhost'
        folder.mkdir()
        (folder / 'fullchain.pem').write_bytes((pair or self.placeholder)[0])
        (folder / 'privkey.pem').write_bytes((pair or self.placeholder)[1])
        (self.panel / 'cert.pem').symlink_to(folder / 'fullchain.pem')
        (self.panel / 'key.pem').symlink_to(folder / 'privkey.pem')

    def certificate_for_the_name(self, pair):
        """A certificate in the folder of the server's name; the panel's links stay as they are."""
        (self.live / 'fullchain.pem').write_bytes(pair[0] + self.intermediate)
        (self.live / 'privkey.pem').write_bytes(pair[1])
        self.hostname = 'host.example.test'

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
        return refresh_ftp_certificate(log=self.messages.append, run=self.systemctl, root=str(self.root),
                                       hostname=self.hostname)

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

    # --- a self-signed certificate is not the hostname certificate ---

    def test_a_self_signed_placeholder_is_not_given_to_ftp(self):
        for layout in (self.config_file_layout, self.wrapper_layout):
            with self.subTest(layout=layout.__name__):
                config = layout()
                self.target.write_bytes(self.installer)
                if not (self.panel / 'cert.pem').is_symlink():
                    self.image_placeholder()
                self.assertEqual('no hostname certificate', self.refresh())
                self.assertEqual((config, self.installer), (self.config.read_text(), self.target.read_bytes()))
                self.assertEqual(([], []), (self.calls, self.messages))

    def test_the_certificate_of_the_servers_name_is_used_instead_of_the_placeholder(self):
        self.config_file_layout()
        self.image_placeholder()
        # Release 135 gave FTP the placeholder and marked it as the panel's copy.
        self.target.write_bytes(FTP_CERTIFICATE_NOTE + self.placeholder[1] + self.placeholder[0])
        self.config.write_text(self.config.read_text() + 'CertFile %s\n' % self.target)
        self.certificate_for_the_name(self.host)
        self.assertEqual('updated', self.refresh())
        self.assertEqual(self.copy_of(self.host), self.target.read_bytes())
        self.assertEqual(1, len(self.restarts()))
        self.assertEqual('unchanged', self.refresh())
        self.assertEqual(['Pure-FTPd uses the certificate of host.example.test.'], self.messages)

    def test_the_certificate_of_the_servers_name_is_used_without_panel_links(self):
        for pair in (self.host, self.wildcard):
            self.config_file_layout()
            (self.panel / 'cert.pem').write_bytes(self.own[0])
            (self.panel / 'key.pem').write_bytes(self.own[1])
            self.certificate_for_the_name(pair)
            self.assertEqual('updated', self.refresh())
            self.assertEqual(self.copy_of(pair), self.target.read_bytes())

    def test_only_a_valid_certificate_for_the_servers_name_is_taken(self):
        self.config_file_layout()
        self.image_placeholder()
        for name in ('expired', 'staging', 'other_name', 'own', 'packaged'):
            with self.subTest(certificate=name):
                self.certificate_for_the_name(getattr(self, name))
                self.assertEqual('no hostname certificate', self.refresh())
        self.certificate_for_the_name(self.host)
        for hostname in ('other.example.test', 'example.test', 'localhost'):
            with self.subTest(hostname=hostname):
                self.hostname = hostname
                self.assertEqual('no hostname certificate', self.refresh())
        self.assertFalse(self.target.exists())
        self.assertEqual([], self.calls)

    def test_the_certificate_the_panel_is_linked_to_comes_first(self):
        self.config_file_layout()
        self.image_placeholder(self.other_name)
        self.certificate_for_the_name(self.host)
        self.assertEqual('updated', self.refresh())
        self.assertIn(self.other_name[0].strip(), self.target.read_bytes())

    def test_nothing_changes_when_openssl_cannot_be_asked(self):
        self.config_file_layout()
        self.issue(self.host)
        self.hostname = 'host.example.test'
        with mock.patch('plogical.ftpConfiguration.subprocess.run', side_effect=FileNotFoundError):
            self.assertEqual('no hostname certificate', self.refresh())
        self.assertFalse(self.target.exists())

    def test_the_full_name_of_the_server(self):
        for name, full, expected in (
                ('Host.Example.test', None, 'host.example.test'), ('host', 'host.example.test', 'host.example.test'),
                ('host', 'localhost', None), ('host', 'localhost.localdomain', None), ('host', 'host', None),
                ('a/x.y', None, None), ('host.example.test/x', None, None), ('.host.test', None, None),
                ('', 'host.example.test', None)):
            with self.subTest(name=name, full=full), \
                    mock.patch('plogical.ftpConfiguration.socket.gethostname', return_value=name), \
                    mock.patch('plogical.ftpConfiguration.socket.getfqdn', return_value=full):
                self.assertEqual(expected, server_hostname())

    # --- what an administrator set up stays ---

    def test_an_administrators_certificate_in_the_packages_place_is_kept(self):
        config = self.config_file_layout()
        packaged = self.root / 'etc/pki/pure-ftpd/pure-ftpd.pem'
        packaged.parent.mkdir(parents=True)
        packaged.write_bytes(self.own_issued[1] + self.own_issued[0])
        self.issue(self.host)
        self.assertEqual('own certificate kept', self.refresh())
        self.assertEqual(config, self.config.read_text())
        self.assertFalse(self.target.exists())
        self.assertEqual([], self.calls)
        # The file the package makes, or a hand-made copy of the hostname certificate, is no other choice.
        for pair in (self.packaged, self.own, self.host):
            packaged.write_bytes(pair[1] + pair[0])
            self.config_file_layout()
            self.assertEqual('updated', self.refresh())
            self.assertIn('CertFile                    %s\n' % self.target, self.config.read_text())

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


class PasswordSettingTests(unittest.TestCase):
    """Pure-FTPd checks FTP passwords in the form the panel stores them, on a relocated disposable server.

    No real service is touched: systemctl is a stand-in that records what it is asked.
    """

    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = pathlib.Path(self.temporary.name).resolve()
        for folder in ('etc/pure-ftpd/db', 'usr/sbin'):
            (self.root / folder).mkdir(parents=True)
        # What the installer and "Reset FTP" copy to the server.
        self.template = (REPOSITORY / 'install/pure-ftpd-one/pureftpd-mysql.conf').read_text()
        self.config = self.root / 'etc/pure-ftpd/pureftpd-mysql.conf'
        self.service, self.running, self.restart_fails = 'pure-ftpd', True, False
        self.calls, self.messages = [], []

    # --- the disposable server ---

    def config_file_layout(self, text=None):
        """AlmaLinux: pure-ftpd.conf names /etc/pure-ftpd/pureftpd-mysql.conf."""
        self.config.write_text(self.template if text is None else text)
        self.config.chmod(0o600)

    def wrapper_layout(self):
        """Ubuntu: the Debian wrapper reads db/mysql.conf; pureftpd-mysql.conf is only the copy it was made from."""
        (self.root / 'usr/sbin/pure-ftpd-wrapper').write_text('#!/usr/bin/perl\n')
        (self.root / 'etc/pure-ftpd/pureftpd-mysql.conf').write_text(self.template)
        self.config = self.root / 'etc/pure-ftpd/db/mysql.conf'
        self.config.write_text(self.template)
        self.config.chmod(0o600)
        self.service = 'pure-ftpd-mysql'

    def systemctl(self, *arguments):
        self.calls.append(arguments)
        if arguments[0] == 'restart':
            return 1 if self.restart_fails else 0
        return 0 if arguments[-1] == self.service and self.running else 3

    def match(self, crypt_passwords=True):
        return match_password_setting(crypt_passwords, log=self.messages.append, run=self.systemctl,
                                      root=str(self.root))

    def restarts(self):
        return [call for call in self.calls if call[0] == 'restart']

    # --- what "Reset FTP" left on AlmaLinux 9 and later ---

    def test_the_file_the_panel_copies_says_md5(self):
        self.assertIn('\nMYSQLCrypt md5\n', self.template)

    def test_the_line_is_corrected_and_the_server_restarts_once(self):
        self.config_file_layout()
        self.assertEqual('corrected', self.match())
        self.assertEqual(self.template.replace('MYSQLCrypt md5', 'MYSQLCrypt crypt'), self.config.read_text())
        self.assertEqual(0o600, self.config.stat().st_mode & 0o777)
        self.assertEqual([('restart', 'pure-ftpd')], self.restarts())
        self.assertEqual(1, len(self.messages))
        self.assertIn('now says "MYSQLCrypt crypt"', self.messages[0])
        self.assertIn('Pure-FTPd was restarted', self.messages[0])
        # The next upgrade finds nothing to do and leaves the server alone.
        self.calls = []
        self.assertEqual('unchanged', self.match())
        self.assertEqual([], self.calls)
        self.assertEqual(1, len(self.messages))
        self.assertEqual(['db', 'pureftpd-mysql.conf'], sorted(os.listdir(str(self.root / 'etc/pure-ftpd'))))

    def test_wrapper_layout_corrects_the_file_the_server_reads(self):
        self.wrapper_layout()
        self.assertEqual('corrected', self.match())
        self.assertEqual(self.template.replace('MYSQLCrypt md5', 'MYSQLCrypt crypt'), self.config.read_text())
        self.assertEqual(self.template, (self.root / 'etc/pure-ftpd/pureftpd-mysql.conf').read_text())
        self.assertEqual([('restart', 'pure-ftpd-mysql')], self.restarts())

    def test_a_stopped_server_is_corrected_and_not_started(self):
        self.config_file_layout()
        self.running = False
        self.assertEqual('corrected', self.match())
        self.assertIn('\nMYSQLCrypt crypt\n', self.config.read_text())
        self.assertEqual([], self.restarts())
        self.assertIn('at its next start', self.messages[0])

    def test_a_server_that_does_not_restart_is_named(self):
        self.config_file_layout()
        self.restart_fails = True
        self.assertEqual('corrected', self.match())
        self.assertIn('\nMYSQLCrypt crypt\n', self.config.read_text())
        self.assertIn('did not restart', self.messages[0])
        self.assertIn('"systemctl restart pure-ftpd"', self.messages[0])

    # --- nothing else changes ---

    def test_a_system_that_stores_md5_digests_is_left_alone(self):
        for layout in (self.config_file_layout, self.wrapper_layout):
            with self.subTest(layout=layout.__name__):
                layout()
                self.assertEqual('unchanged', self.match(crypt_passwords=False))
                self.assertEqual(self.template, self.config.read_text())
                self.assertEqual(([], []), (self.calls, self.messages))

    def test_a_server_that_is_in_order_is_not_restarted(self):
        for setting in ('MYSQLCrypt crypt', 'MYSQLCrypt any', 'MYSQLCrypt argon2', 'MYSQLCrypt cleartext'):
            with self.subTest(setting=setting):
                text = self.template.replace('MYSQLCrypt md5', setting)
                self.config_file_layout(text)
                self.assertEqual('unchanged', self.match())
                self.assertEqual(text, self.config.read_text())
                self.assertEqual(([], []), (self.calls, self.messages))

    def test_the_rest_of_the_file_is_kept_byte_for_byte(self):
        # Other spacing and letter case, Windows line ends and a comment in another character set, as an
        # administrator may have left them; and the same words where they are not the setting.
        before = (b"# caf\xe9\r\n# MYSQLCrypt md5\r\n  mysqlcrypt\tMD5  \r\n"
                  b"MYSQLGetPW SELECT Password FROM users WHERE User='\\L' AND Note<>'MYSQLCrypt md5'\r\n")
        self.config_file_layout()
        self.config.write_bytes(before)
        self.assertEqual('corrected', self.match())
        self.assertEqual(before.replace(b'mysqlcrypt\tMD5', b'mysqlcrypt\tcrypt'), self.config.read_bytes())

    def test_a_server_without_pure_ftpd_is_left_alone(self):
        self.assertEqual('no FTP server', self.match())
        (self.root / 'usr/sbin/pure-ftpd-wrapper').write_text('#!/usr/bin/perl\n')
        self.assertEqual('no FTP server', self.match())
        self.assertEqual(([], []), (self.calls, self.messages))


class StoredPasswordFormTests(unittest.TestCase):
    """Where FTP passwords are stored as crypt hashes: one rule for storing them and for Pure-FTPd."""

    # name, /etc/os-release, /etc/redhat-release, stored as crypt hashes
    SYSTEMS = (
        ('Ubuntu 20.04', 'NAME="Ubuntu"\nVERSION_ID="20.04"\n', None, False),
        ('Ubuntu 22.04', 'NAME="Ubuntu"\nVERSION_ID="22.04"\n', None, True),
        ('Ubuntu 24.04', 'NAME="Ubuntu"\nVERSION_ID="24.04"\n', None, True),
        ('Ubuntu 26.04', 'NAME="Ubuntu"\nVERSION_ID="26.04"\n', None, True),
        ('AlmaLinux 8', 'NAME="AlmaLinux"\nVERSION_ID="8.10"\n', 'AlmaLinux release 8.10 (Cerulean Leopard)\n', False),
        ('AlmaLinux 9', 'NAME="AlmaLinux"\nVERSION_ID="9.8"\n', 'AlmaLinux release 9.8 (Olive Jaguar)\n', True),
        ('AlmaLinux 10', 'NAME="AlmaLinux"\nVERSION_ID="10.2"\n', 'AlmaLinux release 10.2 (Lavender Lion)\n', True),
        ('Rocky Linux 8', 'NAME="Rocky Linux"\nVERSION_ID="8.10"\n', 'Rocky Linux release 8.10 (Green Obsidian)\n', False),
        ('Rocky Linux 9', 'NAME="Rocky Linux"\nVERSION_ID="9.6"\n', 'Rocky Linux release 9.6 (Blue Onyx)\n', True),
        ('CloudLinux 8', 'NAME="CloudLinux"\nVERSION_ID="8.10"\n', 'CloudLinux release 8.10 (Vladimir Aksyonov)\n', False),
    )

    def test_the_rule_is_the_one_ftp_passwords_are_stored_by(self):
        source = (REPOSITORY / 'plogical/ftpUtilities.py').read_text(encoding='utf-8')
        stored = ('            if ProcessUtilities.ubuntu22Check == 1 or ProcessUtilities.alma9check:\n'
                  '                from crypt import crypt, METHOD_SHA512\n'
                  '                FTPPass = crypt(password, METHOD_SHA512)\n'
                  '            else:\n'
                  '                hash = hashlib.md5()\n')
        # Creating an FTP account, and changing its password.
        self.assertEqual(2, source.count(stored))
        for ubuntu22, alma9 in ((0, 0), (1, 0), (0, 1), (1, 1)):
            looked = []
            system = SimpleNamespace(decideDistro=lambda: looked.append(1), ubuntu22Check=ubuntu22, alma9check=alma9)
            self.assertIs(bool(ubuntu22 or alma9), stores_crypt_passwords(system))
            # The two flags are set only once the system was looked at.
            self.assertEqual([1], looked)

    def test_each_system_the_panel_tells_apart(self):
        from plogical.processUtilities import ProcessUtilities
        for name, os_release, redhat_release, crypt_hashes in self.SYSTEMS:
            files = {'/etc/os-release': os_release, '/etc/redhat-release': redhat_release}
            with self.subTest(system=name), \
                    mock.patch.multiple(ProcessUtilities, ubuntu22Check=0, alma9check=0, ubuntu24Check=0,
                                        ubuntu26Check=0), \
                    mock.patch('plogical.processUtilities.os.path.exists', lambda path: files.get(path) is not None), \
                    mock.patch('plogical.processUtilities.open', lambda path, *more: io.StringIO(files[path]),
                               create=True):
                self.assertIs(crypt_hashes, stores_crypt_passwords(ProcessUtilities))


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

    def test_ftp_reset_corrects_the_password_setting_before_the_server_starts(self):
        body = self.source('ftp/ftpManager.py', '    def ResetFTPConfigurations(self):', '\ndef main():')
        matched = body.index('match_password_setting(stores_crypt_passwords(ProcessUtilities)')
        self.assertLess(body.index('self.installPureFTPDConfigurations('), matched)
        self.assertLess(matched, body.index('self.startPureFTPD()'))
        self.assertIn('except BaseException as msg:', body[matched:body.index('refresh_ftp_certificate(')])

    def test_the_upgrade_corrects_the_password_setting_and_never_fails_because_of_it(self):
        source = (REPOSITORY / 'plogical/upgrade.py').read_text(encoding='utf-8')
        start = source.index('from plogical.ftpConfiguration import match_password_setting, stores_crypt_passwords')
        step = source[source.rindex('            try:', 0, start):source.index('\n\n', start)]
        self.assertIn('match_password_setting(stores_crypt_passwords(ProcessUtilities)', step)
        self.assertIn('except Exception as error:\n                Upgrade.warn(', step)
        # The step is part of applyLoginSystemMigrations, which runs once the release's own code is in place.
        self.assertLess(source.index('    def applyLoginSystemMigrations():'), start)
        self.assertLess(start, source.index('    def s3BackupMigrations():'))
        body = self.source('plogical/upgrade.py', '    def upgrade(branch):', 'Upgrade.upgradeVersion()')
        self.assertLess(body.index('Upgrade.downloadAndUpgrade('), body.index('Upgrade.applyLoginSystemMigrations()'))
        # A plain "sed" on this file corrects it and leaves Pure-FTPd running with the line it read before.
        self.assertNotIn("MYSQLCrypt crypt/g' /etc/pure-ftpd/pureftpd-mysql.conf", source)

    def test_the_certificate_code_parses_on_python_3_6(self):
        options = {'feature_version': (3, 6)} if sys.version_info >= (3, 8) else {}
        for source in ('plogical/ftpConfiguration.py', 'plogical/test_ftp_configuration.py'):
            ast.parse((REPOSITORY / source).read_text(encoding='utf-8'), **options)


if __name__ == '__main__':
    unittest.main()
