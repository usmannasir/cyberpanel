"""A failed or refused installation leaves the website it was started for as it was."""
import os
from pathlib import Path
import shlex
import subprocess
import sys
import tempfile
import types
from types import SimpleNamespace as NS
import unittest
from unittest import mock

from plogical import wordpressInstallerUtilities as utilities
from plogical.panelLogCleanup import remove_logged_arguments
from plogical.siteValues import install_folder, is_site_email
from plogical.test_php_restart_marker import load_methods

ROOT = Path(__file__).resolve().parents[1]
PASSWORD = 'made-up-Secret-1'
METHODS = ['DeployWordPress', 'installWordPress', 'installMautic', 'dataLossCheck', 'directoryEntries', 'removeAddedEntries']
HELPERS = [name for name in dir(utilities) if not name.startswith('__')]


class Process:
    """Runs what looks at or changes the test's own folder; every other command is answered by `answer`."""
    debugPath = '/nonexistent/cyberpanel-debug'
    centos, cent8, ubuntu, ubuntu20, OLS, ent = 1, 2, 3, 4, 5, 6

    def __init__(self, base):
        self.base, self.commands, self.answer = base, [], lambda command: 'Success: done'

    def run(self, command):
        self.commands.append(command)
        if command.split(' ', 1)[0] in ('find', 'rm', 'mkdir') and self.base in command:
            done = subprocess.run(command, shell=True, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                  universal_newlines=True)
            return done.returncode == 0, done.stdout
        return True, self.answer(command)

    def executioner(self, command, user=None, shell=None):
        return 1 if self.run(command)[0] else 0

    def outputExecutioner(self, command, user=None, shell=None, dir=None, retRequired=None):
        success, output = self.run(command)
        return ((1 if success else 0), output) if retRequired else output

    def decideDistro(self):
        return self.ubuntu

    def decideServer(self):
        return self.OLS


class InstallerCase(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix='failed-install-test-')
        self.addCleanup(temp.cleanup)
        self.base = temp.name
        self.site = os.path.join(self.base, 'shop')
        os.mkdir(self.site)
        self.status = os.path.join(self.base, 'status')
        self.process = Process(self.base)
        self.log = mock.Mock()
        self.log.statusWriter.side_effect = lambda path, text, *rest: Path(path).write_text(text + '\n')
        child = NS(path=self.site, phpSelection='PHP 8.3', master=NS(
            externalApp='siteuser', domain='example.test', package=NS(dataBases=5),
            databases_set=NS(all=lambda: NS(count=lambda: 0))))
        self.children, self.websites = mock.Mock(), mock.Mock()
        self.children.DoesNotExist = LookupError
        self.children.objects.get.return_value = child
        self.mysql = mock.Mock()
        self.random = iter(range(1000, 9999))
        php = mock.Mock()
        php.getPHPString.return_value = '83'
        self.namespace = dict(
            {name: getattr(utilities, name) for name in HELPERS},
            os=os, subprocess=subprocess, time=mock.Mock(), shlex=__import__('shlex'), logging=self.log,
            ProcessUtilities=self.process, ChildDomains=self.children, Websites=self.websites,
            Databases=mock.Mock(), mysqlUtilities=self.mysql, PHPManager=php, installUtilities=mock.Mock(),
            install_folder=install_folder, is_site_email=is_site_email,
            ApacheVhost=mock.Mock(serviceName='httpd', configBasePath=self.base + '/'), secrets=mock.Mock(), hashlib=mock.Mock(),
            randint=lambda low, high: next(self.random), status_number=lambda: str(next(self.random)), run_as_site_user=lambda command, user: self.process.run(command))
        loaded = load_methods('plogical/applicationInstaller.py', 'ApplicationInstaller',
                              METHODS + ['siteCommand'], self.namespace)
        members = dict(zip(METHODS, loaded))
        members.update(
            siteCommand=staticmethod(loaded[-1]), LOCALHOST='localhost', PORT='3306', setupComposer=mock.Mock(),
            InstallNodeJS=mock.Mock(), installWPCLI=mock.Mock(), registerWordPressSite=mock.Mock(),
            dbCreation=mock.Mock(return_value=('madeupdb', 'madeupuser', 'made-up-Secret-2')),
            foundBeforeCreation=mock.Mock(return_value=('dns',)),
            removeCreatedWebsite=mock.Mock(return_value='The website was removed again.'))
        self.namespace['ApplicationInstaller'] = self.type = type('ApplicationInstaller', (), members)
        self.manager, self.host, self.cloud = mock.Mock(), mock.Mock(), types.ModuleType('cloudAPI.models')
        self.cloud.WPDeployments = mock.Mock()
        modules = {'requests': mock.Mock(), 'cloudAPI.models': self.cloud, 'websiteFunctions.models': NS(Websites=self.websites),
                   'websiteFunctions.website': NS(WebsiteManager=self.manager),
                   'plogical.virtualHostUtilities': NS(virtualHostUtilities=self.host),
                   'plogical.upgrade': NS(Upgrade=mock.Mock()), 'plogical.phpUtilities': NS(phpUtilities=mock.Mock())}
        for patcher in (mock.patch.dict(sys.modules, modules),
                        mock.patch('os.path.isfile', side_effect=lambda path, real=os.path.isfile:
                                   True if str(path).endswith('/bin/php') else real(path))):
            patcher.start()
            self.addCleanup(patcher.stop)

    def installer(self, **arguments):
        installer = self.type()
        installer.extraArgs = dict(
            dict(admin=mock.Mock(), domainName='shop.example.test', domain='shop.example.test', home='1',
                 tempStatusPath=self.status, blogTitle='Shop', title='Shop', adminUser='boss', userName='boss',
                 username='boss', adminPassword=PASSWORD, password=PASSWORD, adminEmail='boss@example.test',
                 email='boss@example.test', WPVersion='7.0.2', appsSet='wordpress', updates='enable'), **arguments)
        return installer

    def fill(self, *names):
        for name in names:
            Path(self.site, name).write_text('kept ' + name)

    def files(self):
        return sorted(os.listdir(self.site))

    def status_text(self):
        return Path(self.status).read_text()


class ExistingFilesTests(InstallerCase):
    LIVE = ('index.html', 'about.html', 'style.css', 'logo.png', 'shop.php')

    def test_a_refused_installation_leaves_a_live_site_alone(self):
        for method in ('installWordPress', 'installMautic'):
            for arguments in ({}, {'home': '0', 'path': 'inner'}):
                with self.subTest(method=method, **arguments):
                    site = self.site
                    self.fill(*self.LIVE)
                    if arguments:
                        self.site = os.path.join(site, 'inner')
                        os.makedirs(self.site, exist_ok=True)
                        self.fill(*self.LIVE)
                    getattr(self.installer(**arguments), method)()
                    self.assertIn('Directory is not empty. [404]', self.status_text())
                    self.assertEqual(sorted(self.LIVE), [name for name in self.files() if name != 'inner'])
                    self.assertEqual('kept index.html', Path(self.site, 'index.html').read_text())
                    self.mysql.deleteDatabase.assert_called_with('madeupdb', 'madeupuser')
                    self.site = site

    def test_an_early_failure_is_still_reported(self):
        self.type.InstallNodeJS = mock.Mock(side_effect=ValueError('no network'))
        self.installer().installMautic()
        self.assertEqual('no network [404]', self.status_text())

    def test_neighbours_whose_name_starts_the_same_are_left_alone(self):
        neighbour = os.path.join(self.base, 'shop2')
        os.mkdir(neighbour)
        Path(neighbour, 'index.php').write_text('a neighbour')
        for method in ('installWordPress', 'installMautic'):
            getattr(self.installer(), method)()
            self.assertEqual('a neighbour', Path(neighbour, 'index.php').read_text())

    def fail_after_unpacking(self, marker):
        def answer(command):
            if marker in command:
                self.fill('wp-login.php', 'app.php')
                return 'no space left'
            return ''
        self.process.answer = answer

    def test_a_failed_installation_takes_back_only_what_it_added(self):
        for method, marker in (('installWordPress', 'wordpress.org'), ('installMautic', 'unzip ')):
            with self.subTest(method=method):
                self.fill('index.html', 'ads.txt')
                self.fail_after_unpacking(marker)
                getattr(self.installer(home='0', path='.'), method)()
                self.assertIn('[404]', self.status_text())
                self.assertEqual(['ads.txt', 'index.html'], self.files())

    def test_the_page_of_a_new_website_goes_once_the_installation_is_done(self):
        self.fill('index.html')
        self.process.answer = lambda command: 'Success: done. Install complete'
        for method in ('installWordPress', 'installMautic'):
            with self.subTest(method=method):
                self.fill('index.html')
                getattr(self.installer(home='0', path='.'), method)()
                self.assertEqual('Successfully Installed. [200]', self.status_text())
                self.assertEqual([], self.files())

    def test_every_value_of_the_mautic_form_stays_one_word(self):
        self.process.answer = lambda command: 'Install complete'
        self.installer(username="Ann O'Neil", password='two words "and" $signs').installMautic()
        command, = [item for item in self.process.commands if 'mautic:install' in item]
        words = shlex.split(command)
        self.assertEqual(['bin/console', 'mautic:install', 'http://shop.example.test'], words[3:6])
        self.assertIn("--admin_username=Ann O'Neil", words)
        self.assertIn('--admin_password=two words "and" $signs', words)
        self.assertEqual('--force', words[-1])
        archive, = [shlex.split(item)[2] for item in self.process.commands if item.startswith('wget ')]
        self.assertEqual(self.site, os.path.dirname(archive))

    def test_an_address_or_a_folder_that_is_none_starts_nothing(self):
        for arguments in ({'email': 'no address'}, {'home': '0', 'path': '../other'}, {'home': '0', 'path': 'a b'},
                          {'home': '0', 'path': '/etc'}, {'home': '0', 'path': ''}):
            self.installer(**arguments).installMautic()
            self.assertIn('[404]', self.status_text(), arguments)
        self.assertEqual([], self.process.commands)
        self.type.dbCreation.assert_not_called()

    def test_the_index_page_is_not_counted_where_it_is_replaced(self):
        self.assertTrue(utilities.build_directory_probe('/a', ('index.html',)).startswith(
            'find /a -mindepth 1 -maxdepth 1 ! -name index.html -printf x'))
        self.assertEqual('find /a -mindepth 1 -maxdepth 1 -printf x | head -c 4', utilities.build_directory_probe('/a'))


class DeployTests(InstallerCase):
    def setUp(self):
        super().setUp()
        self.outcome = 'no space left [404]'
        self.type.installWordPress = lambda installer: Path(installer.extraArgs['tempStatusPath']).write_text(self.outcome)
        self.creation = 'Website successfully created. [200]'
        self.host.createVirtualHost.side_effect = lambda *arguments: Path(arguments[10]).write_text(self.creation)
        real = open
        # The job's own status files live in /home/cyberpanel: here in the test's folder.
        self.paths = {}
        translate = lambda path: (self.base + '/' + os.path.basename(path)
                                  if str(path).startswith('/home/cyberpanel/') else path)
        self.namespace['open'] = lambda path, *rest: real(translate(path), *rest)
        self.type.installWordPress = lambda installer: Path(
            translate(installer.extraArgs['tempStatusPath'])).write_text(self.outcome)
        self.host.createVirtualHost.side_effect = lambda *arguments: Path(
            translate(arguments[10])).write_text(self.creation)
        self.namespace['requested_wordpress_version'] = self.version = mock.Mock(return_value='7.0.2')

    def deploy(self, **arguments):
        installer = self.installer(**arguments)
        installer.DeployWordPress()
        return installer

    def assert_nothing_removed(self):
        self.type.removeCreatedWebsite.assert_not_called()
        self.manager.assert_not_called()
        self.assertFalse([command for command in self.process.commands if 'delete' in command])

    def test_a_website_that_was_there_before_survives_a_failure(self):
        self.deploy(createSite=0)
        self.assertEqual('Failed to install WordPress. Error: no space left. [404].\n', self.status_text())
        self.assert_nothing_removed()

    def test_a_website_created_by_this_job_is_taken_back(self):
        self.deploy(createSite=1)
        self.type.removeCreatedWebsite.assert_called_once_with('shop.example.test', ('dns',))
        self.assertIn('no space left. The website was removed again. [404]', self.status_text())
        self.manager.assert_not_called()

    def test_a_refused_or_unfinished_creation_removes_nothing(self):
        for self.creation in ('This website already exists. [404]', 'Running some checks..,0', ''):
            with self.subTest(creation=self.creation):
                self.deploy(createSite=1)
                self.assertIn('Failed to create application.', self.status_text())
                self.assertIn('[404]', self.status_text())
                self.assert_nothing_removed()

    def test_an_error_after_the_installation_neither_removes_nor_reports_a_failure(self):
        self.outcome = 'Successfully Installed. [200]'
        self.namespace['open'] = lambda path, *rest, real=self.namespace['open']: (
            real(path, *rest) if '/cron/' not in path else (_ for _ in ()).throw(FileNotFoundError(path)))
        for created in (0, 1):
            with self.subTest(createSite=created):
                self.deploy(createSite=created)
                self.assertEqual('Completed [200].\n', self.status_text())
                self.assert_nothing_removed()

    def test_the_release_is_settled_before_anything_is_created(self):
        installer = self.deploy(createSite=1, WPVersion='', version='latest')
        self.assertEqual('latest', self.version.call_args[0][0])
        self.assertEqual('7.0.2', installer.extraArgs['WPVersion'])
        self.host.createVirtualHost.reset_mock()
        self.type.removeCreatedWebsite.reset_mock()
        self.version.side_effect = ValueError('no release')
        self.deploy(createSite=1, WPVersion='', version='latest')
        self.assertIn('no release. [404]', self.status_text())
        self.host.createVirtualHost.assert_not_called()
        self.assert_nothing_removed()

    def test_named_and_newest_releases(self):
        answer = mock.Mock()
        answer.json.return_value = {'offers': [{'current': '7.0.2'}]}
        fetch = mock.Mock(return_value=answer)
        self.assertEqual('6.9.1', utilities.requested_wordpress_version(' 6.9.1 ', fetch))
        fetch.assert_not_called()
        for asked in ('latest', '', None, '7;id'):
            self.assertEqual('7.0.2', utilities.requested_wordpress_version(asked, fetch))


class LogTests(InstallerCase):
    def test_no_password_reaches_the_log(self):
        self.fill('index.html')
        self.installer().installWordPress()
        self.deploy = self.installer(createSite=0)
        self.type.installWordPress = mock.Mock(side_effect=ValueError('stopped'))
        self.deploy.DeployWordPress()
        logged = ' '.join(str(call[0]) for call in self.log.writeToFile.call_args_list)
        self.assertIn("domainName='shop.example.test'", logged)
        self.assertIn('DeployWordPress started: ', logged)
        self.assertNotIn('Secret', logged)
        source = (ROOT / 'plogical' / 'applicationInstaller.py').read_text()
        self.assertNotIn('{self.extraArgs}', source)

    def test_an_upgrade_blanks_the_old_arguments_and_keeps_the_rest(self):
        log, other = Path(self.base, 'log'), Path(self.base, 'other')
        kept = b'[12.01.2026_10-00-00] first \xff\x00 line\n[12.01.2026_10-00-02] installWordPress - domain: a.test\n'
        secret = b"{'adminPassword': 'made-up-Secret-1'}"
        log.write_bytes(b'[x] installWordPress started with extraArgs: ' + secret + b'\n' + kept
                        + b'[x] DeployWordPress started with args: ' + secret)
        log.chmod(0o640)
        other.write_bytes(b'DeployWordPress started with args: ' + secret + b'\r\n')
        before = log.stat()
        with log.open('ab') as panel:  # the panel has the log open while the upgrade cleans it
            self.assertEqual(3, remove_logged_arguments((str(log), str(log) + '-missing', str(other))))
            panel.write(b'\nwritten later\n')
        stars = b'*' * len(secret)
        self.assertEqual(b'[x] installWordPress started with extraArgs: ' + stars + b'\n' + kept
                         + b'[x] DeployWordPress started with args: ' + stars + b'\nwritten later\n', log.read_bytes())
        self.assertEqual(b'DeployWordPress started with args: ' + stars + b'\r\n', other.read_bytes())
        self.assertEqual((before.st_ino, before.st_mode), (log.stat().st_ino, log.stat().st_mode))
        self.assertEqual(0, remove_logged_arguments((str(log), str(other))))

    def test_an_upgrade_blanks_what_an_old_sign_in_page_wrote(self):
        log = Path(self.base, 'log')
        log.write_bytes(b"Login attempt - Username: ann\nRaw password: 'made-up-Secret-1'\n"
                        b"Raw request body: b'{\"password\": \"made-up-Secret-1\"'\nPassword check result: True\n")
        size = log.stat().st_size
        self.assertEqual(2, remove_logged_arguments((str(log),)))
        self.assertNotIn(b'Secret', log.read_bytes())
        self.assertIn(b'Password check result: True\n', log.read_bytes())
        self.assertEqual(size, log.stat().st_size)

    def test_a_link_is_not_followed_and_the_other_log_is_still_cleaned(self):
        target, log, link = Path(self.base, 'target'), Path(self.base, 'log'), Path(self.base, 'link')
        line = b'DeployWordPress started with args: made-up-Secret-1\n'
        target.write_bytes(line)
        log.write_bytes(line)
        link.symlink_to(target)
        with self.assertRaises(RuntimeError):
            remove_logged_arguments((str(link), str(log)))
        self.assertEqual(line, target.read_bytes())
        self.assertNotIn(b'Secret', log.read_bytes())

    def test_both_upgrades_run_it_and_can_not_fail_on_it(self):
        upgrader = (ROOT / 'plogical' / 'upgrade.py').read_text()
        cloud = (ROOT / 'plogical' / 'CyberPanelUpgrade.py').read_text()
        for source in (upgrader, cloud):
            self.assertEqual(1, source.count('        Upgrade.removeLoggedPasswords()\n'))
        method = upgrader.split('    def removeLoggedPasswords():', 1)[1].split('    @staticmethod', 1)[0]
        self.assertIn('except Exception as error:\n            Upgrade.warn(', method)


if __name__ == '__main__':
    unittest.main()
