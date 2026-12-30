"""Cancelling a backup: only a backup of the named website, only its own processes,
and only as the website's account inside the website's folder.

The functions are taken from the source and run with stand-ins, so the test
needs neither the panel's database nor root.
"""
import ast
import json
import os
from pathlib import Path
import shlex
import signal
import subprocess
import sys
from types import SimpleNamespace
import unittest

PANEL = Path(__file__).resolve().parent.parent


def functions(path, names, namespace, inside=None):
    body = ast.parse((PANEL / path).read_text()).body
    if inside:
        body = next(node for node in body if isinstance(node, ast.ClassDef) and node.name == inside).body
    chosen = [node for node in body if isinstance(node, ast.FunctionDef) and node.name in names]
    exec(compile(ast.Module(body=chosen, type_ignores=[]), path, 'exec'), namespace)
    return namespace


class Records(object):
    def __init__(self, names):
        self.names = names

    def filter(self, fileName, website__domain='site.test'):
        found = website__domain == 'site.test' and fileName in self.names
        return SimpleNamespace(exists=lambda: found)

    def get(self, **wanted):
        return SimpleNamespace(delete=lambda: None)


class CancelTests(unittest.TestCase):

    def setUp(self):
        self.commands, self.killed, self.status = [], [], []
        website = SimpleNamespace(domain='site.test', externalApp='site1234', backups_set=Records(['backup-site.test-1']))
        self.names = functions('plogical/backupUtilities.py', ('backupProcesses', 'cancelBackupCreation'), dict(
            os=SimpleNamespace(listdir=os.listdir, stat=os.stat, path=os.path,
                               kill=lambda pid, number: self.killed.append((pid, number))),
            signal=signal, shlex=shlex, print=lambda *values: None,
            logging=SimpleNamespace(CyberCPLogFileWriter=SimpleNamespace(writeToFile=lambda message: None)),
            Websites=SimpleNamespace(objects=SimpleNamespace(get=lambda domain: {'site.test': website}[domain])),
            backupUtilities=SimpleNamespace(writeSiteStatus=lambda *values: self.status.append(values)),
            ProcessUtilities=SimpleNamespace(executioner=lambda *values: self.commands.append(values))))

    def start(self, *arguments):
        """A harmless process that shows these arguments."""
        process = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'] + list(arguments))
        self.addCleanup(process.wait)
        self.addCleanup(process.kill)
        while b'time.sleep' not in Path('/proc/%s/cmdline' % process.pid).read_bytes():
            pass
        return process.pid

    def test_a_name_without_a_backup_record_does_nothing(self):
        for name in ('backup-site.test-2', '', '-rf', 'backup-other.test-1'):
            self.assertEqual(0, self.names['cancelBackupCreation']('site.test', name))
        self.assertEqual(([], [], []), (self.commands, self.killed, self.status))

    def test_only_the_processes_of_this_backup_are_stopped(self):
        worker = '/usr/local/CyberCP/plogical/backupUtilities.py'
        mine = self.start(worker, 'startBackup', '--backupName', 'backup-site.test-1')
        self.start(worker, 'startBackup', '--backupName', 'backup-other.test-1')
        self.start('--backupName', 'backup-site.test-1')
        self.start('a program of somebody else')
        self.assertEqual(1, self.names['cancelBackupCreation']('site.test', 'backup-site.test-1'))
        self.assertEqual([(mine, signal.SIGKILL)], self.killed)

    def test_files_are_removed_and_the_status_is_written_as_the_website_account(self):
        self.names['cancelBackupCreation']('site.test', 'backup-site.test-1')
        folder = '/home/site.test/backup/backup-site.test-1'
        self.assertEqual([('rm -rf %s %s.tar.gz' % (folder, folder), 'site1234')], self.commands)
        self.assertEqual('/home/site.test/backup/status', self.status[0][0])
        self.assertIn('[5009]', self.status[0][1])
        self.assertEqual('site1234', self.status[0][2])

    def test_no_process_number_is_read_from_the_website_folder(self):
        source = (PANEL / 'plogical/backupUtilities.py').read_text()
        tree = ast.parse(source)
        for name in ('cancelBackupCreation', 'backupProcesses'):
            node = next(item for item in tree.body if isinstance(item, ast.FunctionDef) and item.name == name)
            self.assertNotIn('/pid', ast.unparse(node) if hasattr(ast, 'unparse') else '')


class PageTests(unittest.TestCase):
    """The functions behind the page."""

    def manager(self, owner=1):
        self.commands = []
        run = lambda *values: self.commands.append(values)
        return functions('backup/backupManager.py', ('cancelBackupCreation', 'deleteBackup'), dict(
            json=json, shlex=shlex, HttpResponse=lambda text: json.loads(text),
            ACLManager=SimpleNamespace(loadedACL=lambda user: {}, checkOwnership=lambda *values: owner,
                                       loadErrorJson=lambda *values: 'refused'),
            Administrator=SimpleNamespace(objects=SimpleNamespace(get=lambda pk: None)),
            Backups=SimpleNamespace(objects=SimpleNamespace(
                filter=Records(["backup 'x'"]).filter,
                get=lambda **wanted: SimpleNamespace(fileName="a'b", delete=lambda: None, website=SimpleNamespace(
                    domain='site.test', externalApp='site1234')))),
            virtualHostUtilities=SimpleNamespace(cyberPanel='/usr/local/CyberCP'),
            logging=SimpleNamespace(CyberCPLogFileWriter=SimpleNamespace(writeToFile=lambda message: None)),
            ProcessUtilities=SimpleNamespace(executioner=run, outputExecutioner=run)), inside='BackupManager')

    def test_cancel_passes_both_values_as_single_words(self):
        answer = self.manager()['cancelBackupCreation'](
            None, 1, {'backupCancellationDomain': 'site.test', 'fileName': "backup 'x'"})
        self.assertEqual(1, answer['abortStatus'])
        self.assertEqual(['/usr/local/CyberCP/bin/python', '/usr/local/CyberCP/plogical/backupUtilities.py',
                          'cancelBackupCreation', '--backupCancellationDomain', 'site.test', '--fileName',
                          "backup 'x'"], shlex.split(self.commands[0][0]))

    def test_cancel_refuses_an_unknown_backup_and_a_foreign_website(self):
        call = {'backupCancellationDomain': 'site.test', 'fileName': 'something else'}
        self.assertEqual(0, self.manager()['cancelBackupCreation'](None, 1, call)['abortStatus'])
        self.assertEqual('refused', self.manager(owner=0)['cancelBackupCreation'](None, 1, call))
        self.assertEqual([], self.commands)

    def test_a_backup_file_is_deleted_by_the_website_account(self):
        self.manager()['deleteBackup'](None, 1, {'backupID': 5})
        command, user = self.commands[0]
        self.assertEqual(['rm', '-f', "/home/site.test/backup/a'b.tar.gz"], shlex.split(command))
        self.assertEqual('site1234', user)


if __name__ == '__main__':
    unittest.main()
