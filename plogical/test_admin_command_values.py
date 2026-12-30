"""What an administrator sends to the cloud API, a cluster or a server page stays one value of one command."""
import json
from pathlib import Path
import re
import shlex
import subprocess
from types import SimpleNamespace
import unittest
from unittest import mock

import django
from django.apps import apps

if not apps.ready:
    django.setup()

from cloudAPI import cloudManager
from highAvailability import haManager
from serverStatus import views as server

ROOT = Path(__file__).resolve().parents[1]
ODD = "two words' \"and\" signs"


class CloudTests(unittest.TestCase):
    def words(self, method, *arguments, **data):
        with mock.patch.object(cloudManager, 'ProcessUtilities') as run, mock.patch.object(cloudManager, 'open', mock.mock_open(), create=True):
            manager = cloudManager.CloudManager(data, SimpleNamespace(pk=1))
            self.answer = json.loads(getattr(manager, method)(*arguments).content)
        calls = run.popenExecutioner.call_args_list + run.executioner.call_args_list
        return shlex.split(calls[-1][0][0]) if calls else None

    def value(self, words, name):
        return words[words.index('--' + name) + 1]

    def test_values_stay_one_word(self):
        request = SimpleNamespace(session={})
        self.assertEqual(ODD, self.value(self.words('forceRunAWSBackup', request, planName=ODD), 'planName'))
        for method in ('DetachCluster', 'SetupCluster', 'DebugCluster'):
            self.assertEqual(ODD, self.value(self.words(method, type=ODD), 'type'), method)
        words = self.words('SubmitCloudBackupRestore', domain='a.example', backupFile=ODD, sourceDomain='b.example')
        self.assertEqual((ODD, 'b.example'), (self.value(words, 'backupFile'), self.value(words, 'sourceDomain')))

    def test_only_a_backup_of_a_website_is_deleted(self):
        words = self.words('deleteCloudBackup', domainName='a.example', backupFile='backup-a.example-12.30.2026_10-00-00.tar.gz')
        self.assertEqual(['rm', '-f', '/home/cyberpanel/backups/a.example/backup-a.example-12.30.2026_10-00-00.tar.gz'], words)
        for domain, name in (('a.example', '../b.example/x'), ('..', 'x'), ('a.example', 'x y'), ('a.example', '')):
            self.assertIsNone(self.words('deleteCloudBackup', domainName=domain, backupFile=name), (domain, name))
            self.assertEqual(0, self.answer['status'])


class ClusterTests(unittest.TestCase):
    def test_only_one_docker_command_is_run(self):
        self.assertEqual(['docker', 'swarm', 'leave', '--force'], haManager.docker_command('sudo docker swarm leave --force'))
        self.assertEqual(['docker', 'node', 'rm', 'a;b'], haManager.docker_command('docker node rm "a;b"'))
        for line in ('rm -rf /x', 'sudo reboot', '', 'sudo'):
            with self.assertRaises(ValueError):
                haManager.docker_command(line)

    def test_no_line_of_a_request_reaches_a_shell(self):
        self.assertNotIn('shell=True', (ROOT / 'highAvailability' / 'haManager.py').read_text())


class ProcessTests(unittest.TestCase):
    def test_a_process_is_a_number(self):
        for pid, line in (('4321', 'sudo kill 4321'), (4321, 'sudo kill 4321'), ('43 21', None), ('1', None), ('-1', None), ('x', None)):
            request = SimpleNamespace(session={'userID': 1}, body=json.dumps({'pid': pid}))
            with mock.patch.object(server, 'ProcessUtilities') as run, mock.patch.object(server, 'httpProc'), \
                    mock.patch.object(server.ACLManager, 'loadedACL', return_value={'admin': 1}):
                server.killProcess(request)
            self.assertEqual([mock.call(line)] if line else [], run.executioner.call_args_list, pid)


class ShippedFilesTests(unittest.TestCase):
    def test_no_private_key_is_shipped(self):
        marker = re.compile(rb'^-----BEGIN (?:[A-Z]+ )*PRIVATE KEY-----\s*$', re.M)
        found = [str(path.relative_to(ROOT)) for path in ROOT.rglob('*')
                 if path.is_file() and not path.is_symlink() and '.git' not in path.parts and '__pycache__' not in path.parts
                 and path.stat().st_size < 1000000 and marker.search(path.read_bytes())]
        self.assertEqual([], found)

    def test_nothing_of_the_installer_is_fetched_and_run_over_plain_http(self):
        for name in ('install/install.py', 'install/installCyberPanel.py', 'serverStatus/serverStatusUtil.py'):
            source = (ROOT / name).read_text()
            self.assertEqual([], re.findall(r'(?:wget|curl|rpm|pip install)[^\n]*http://(?!localhost|127)[^\s"\']+', source), name)

    def test_the_mirror_rewrites_fit_the_installer(self):
        """cyberpanel.sh replaces commands of install.py by text: each one must still be found."""
        script, installer = (ROOT / 'cyberpanel.sh').read_text(), (ROOT / 'install' / 'install.py').read_text()
        rules = re.findall(r"sed -i '(s\|(?:rpm|wget)[^'|]*rpms\.litespeedtech[^']*\|g)' install\.py", script)
        self.assertEqual(6, len(rules))
        for rule in rules:
            for text in (installer, installer.replace('https://rpms.litespeedtech.com', 'http://rpms.litespeedtech.com')):
                changed = subprocess.run(['sed', rule], input=text, stdout=subprocess.PIPE, universal_newlines=True, check=True).stdout
                self.assertNotEqual(text, changed, rule)


if __name__ == '__main__':
    unittest.main()
