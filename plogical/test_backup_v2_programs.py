"""Backup V2 installs rustic and rclone in one fixed version, and only the released file."""
import ast
import hashlib
import io
import os
from pathlib import Path
import re
import shutil
import stat
import tarfile
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, patch
import zipfile

from plogical import backupV2Programs as programs

ROOT = Path(__file__).resolve().parents[1]
RUSTIC = b'#!/bin/sh\necho "rustic 0.12.0"\n'
OLD_RUSTIC = b'#!/bin/sh\necho "rustic 0.11.4"\n'
RCLONE = b'#!/bin/sh\necho "rclone v1.76.1"\necho "- os/version: test"\n'


def tar_with(members):
    """A .tar.gz holding the given (name, bytes or None for a link) members."""
    packed = io.BytesIO()
    with tarfile.open(fileobj=packed, mode='w:gz') as pack:
        for name, content in members:
            info = tarfile.TarInfo(name)
            if content is None:
                info.type = tarfile.SYMTYPE
                info.linkname = '/bin/sh'
                pack.addfile(info)
            else:
                info.size = len(content)
                info.mode = 0o755
                pack.addfile(info, io.BytesIO(content))
    return packed.getvalue()


def zip_with(members):
    packed = io.BytesIO()
    with zipfile.ZipFile(packed, 'w') as pack:
        for name, content in members:
            pack.writestr(name, content)
    return packed.getvalue()


class TableTests(unittest.TestCase):
    """What is installed is written down in full: nothing is looked up when it is installed."""

    def test_every_program_names_one_version_and_the_released_file_of_each_processor_type(self):
        self.assertEqual(['rustic', 'rclone'], [program['name'] for program in programs.PROGRAMS])
        for program in programs.PROGRAMS:
            self.assertRegex(program['version'], r'\A[0-9]+\.[0-9]+\.[0-9]+\Z')
            self.assertEqual('/usr/bin/' + program['name'], program['path'])
            self.assertEqual({'x86_64', 'aarch64'}, set(program['archives']))
            for kind, archive in program['archives'].items():
                self.assertRegex(archive['sha256'], r'\A[0-9a-f]{64}\Z')
                self.assertGreater(archive['size'], 1000000)
                self.assertIn('v' + program['version'], archive['url'])
                self.assertNotIn('latest', archive['url'])
        sums = [archive['sha256'] for program in programs.PROGRAMS for archive in program['archives'].values()]
        self.assertEqual(len(sums), len(set(sums)))

    def test_the_files_come_from_the_projects_own_release_sites_over_https(self):
        for kind, build in (('x86_64', 'x86_64-unknown-linux-musl'), ('aarch64', 'aarch64-unknown-linux-gnu')):
            archive = programs.RUSTIC['archives'][kind]
            self.assertEqual('https://github.com/rustic-rs/rustic/releases/download/v0.12.0/rustic-v0.12.0-%s.tar.gz'
                             % build, archive['url'])
            self.assertEqual('rustic', archive['member'])
        for kind, build in (('x86_64', 'amd64'), ('aarch64', 'arm64')):
            archive = programs.RCLONE['archives'][kind]
            self.assertEqual('https://downloads.rclone.org/v1.76.1/rclone-v1.76.1-linux-%s.zip' % build, archive['url'])
            self.assertEqual('rclone-v1.76.1-linux-%s/rclone' % build, archive['member'])

    def test_the_processor_type_selects_the_file_and_an_unknown_one_selects_none(self):
        self.assertEqual('x86_64', programs.machine('x86_64'))
        self.assertEqual('x86_64', programs.machine('amd64'))
        self.assertEqual('aarch64', programs.machine('arm64'))
        self.assertIs(programs.RUSTIC['archives']['aarch64'], programs.archive_for(programs.RUSTIC, 'arm64'))
        with self.assertRaises(programs.Refused):
            programs.archive_for(programs.RUSTIC, 'riscv64')

    def test_the_version_is_read_from_the_first_line_of_the_programs_answer(self):
        self.assertEqual('0.12.0', programs.version_in('rustic', 'rustic 0.12.0\n'))
        self.assertEqual('0.9.5', programs.version_in('rustic', 'rustic 0.9.5 (abc 2025-01-01)\n'))
        self.assertEqual('1.76.1', programs.version_in('rclone', 'rclone v1.76.1\n- os/version: ubuntu 22.04\n'))
        self.assertEqual('1.75.2-DEV', programs.version_in('rclone', 'rclone v1.75.2-DEV'))
        for name, text in (('rustic', ''), ('rustic', None), ('rustic', 'rclone v1.76.1'), ('rustic', 'rusticx 1.0.0'),
                           ('rclone', 'bash: rclone: command not found'), ('rustic', 'warning\nrustic 0.12.0')):
            self.assertIsNone(programs.version_in(name, text), repr(text))


class InstallTests(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.mkdtemp(prefix='cp-test-programs-')
        self.addCleanup(shutil.rmtree, self.folder, True)
        self.bin = os.path.join(self.folder, 'bin')
        os.mkdir(self.bin)
        self.fetched = []
        self.served = {}

    def program(self, name='rustic', content=RUSTIC, version=None, packed=None, member=None, claimed=None):
        """A program whose released archive holds `content`; `claimed` is what the table says its sum is."""
        if packed is None:
            if name == 'rclone':
                member = member or 'rclone-v1.76.1-linux-amd64/rclone'
                packed = zip_with([(member.rsplit('/', 1)[0] + '/README.txt', b'read me'), (member, content)])
            else:
                member = member or 'rustic'
                packed = tar_with([('config/full.toml', b'# example'), (member, content)])
        url = 'https://releases.example/%s%s' % (name, '.zip' if name == 'rclone' else '.tar.gz')
        self.served[url] = packed
        return {'name': name, 'version': version or ('1.76.1' if name == 'rclone' else '0.12.0'),
                'path': os.path.join(self.bin, name),
                'archives': {'x86_64': {'url': url, 'size': len(packed),
                                        'sha256': claimed or hashlib.sha256(packed).hexdigest(),
                                        'member': member or name}}}

    def fetch(self, url, size, path):
        self.fetched.append(url)
        with open(path, 'xb') as target:
            target.write(self.served[url])

    def install(self, program, **options):
        return programs.install(program, fetch=options.pop('fetch', self.fetch), kind='x86_64', **options)

    def put(self, program, content):
        with open(program['path'], 'wb') as target:
            target.write(content)
        os.chmod(program['path'], 0o755)

    def read(self, program):
        with open(program['path'], 'rb') as source:
            return source.read()

    def left_in_bin(self):
        return sorted(os.listdir(self.bin))

    def test_a_missing_program_is_installed_from_the_released_file(self):
        for name, content in (('rustic', RUSTIC), ('rclone', RCLONE)):
            program = self.program(name, content)
            state, words = self.install(program)
            self.assertEqual((programs.INSTALLED, '%s %s was installed' % (name, program['version'])), (state, words))
            self.assertEqual(content, self.read(program))
            self.assertEqual(0o755, stat.S_IMODE(os.stat(program['path']).st_mode))
            # The program starts and names the fixed version.
            self.assertEqual(program['version'], programs.started_version(program['path'], name))
        # Only the two programs lie in the folder: nothing else of the archives, no file of the installation.
        self.assertEqual(['rclone', 'rustic'], self.left_in_bin())
        self.assertEqual(2, len(self.fetched))

    def test_an_installed_program_is_left_as_it_is_whatever_its_version(self):
        for content, said in ((RUSTIC, 'rustic 0.12.0 is installed'),
                              (OLD_RUSTIC, 'rustic 0.11.4 is installed and was left as it is; Backup V2 installs 0.12.0'),
                              (b'#!/bin/sh\necho "rustic 0.13.0"\n',
                               'rustic 0.13.0 is installed and was left as it is; Backup V2 installs 0.12.0')):
            program = self.program()
            self.put(program, content)
            self.assertEqual((programs.KEPT, said), self.install(program))
            self.assertEqual(content, self.read(program))
        # Nothing was downloaded for any of them.
        self.assertEqual([], self.fetched)

    def test_a_kept_program_whose_file_is_not_roots_is_given_to_root_and_not_changed(self):
        for content, start in ((RUSTIC, 'rustic 0.12.0 is installed'),
                               (OLD_RUSTIC, 'rustic 0.11.4 is installed and was left as it is; Backup V2 installs 0.12.0')):
            program = self.program()
            self.put(program, content)
            given = []
            state, words = self.install(program, give=lambda path: given.append(path) or True)
            self.assertEqual((programs.KEPT, start + '. Its file was given to root; the program is unchanged'),
                             (state, words))
            self.assertEqual([program['path']], given)
            self.assertEqual(content, self.read(program))

            def refused(path):
                raise OSError('Read-only file system')

            state, words = self.install(program, give=refused)
            self.assertEqual((programs.KEPT, start + '. Its file could not be given to root: Read-only file system'),
                             (state, words))
        self.assertEqual([], self.fetched)

    def test_another_version_is_replaced_only_when_that_is_asked_for(self):
        program = self.program()
        self.put(program, OLD_RUSTIC)
        self.assertEqual((programs.INSTALLED, 'rustic 0.12.0 was installed in place of 0.11.4'),
                         self.install(program, replace=True))
        self.assertEqual(RUSTIC, self.read(program))
        # The fixed version is not downloaded again, asked for or not.
        self.assertEqual((programs.KEPT, 'rustic 0.12.0 is installed'), self.install(program, replace=True))
        self.assertEqual(1, len(self.fetched))

    def test_a_program_that_does_not_start_is_installed_again(self):
        program = self.program()
        self.put(program, b'not a program')
        self.assertEqual(programs.INSTALLED, self.install(program)[0])
        self.assertEqual(RUSTIC, self.read(program))

    def assertNothingChanged(self, program, before, state, words, reason):
        self.assertEqual(programs.FAILED, state)
        self.assertIn(reason, words)
        self.assertEqual(before, self.read(program))
        self.assertEqual(['rustic'], self.left_in_bin())
        self.assertTrue(words.endswith('The installed rustic 0.11.4 was left as it is'), words)

    def test_a_download_that_fails_leaves_the_installed_program_as_it_is(self):
        program = self.program()
        self.put(program, OLD_RUSTIC)

        def no_network(url, size, path):
            raise OSError('Name or service not known')

        state, words = self.install(program, replace=True, fetch=no_network)
        self.assertNothingChanged(program, OLD_RUSTIC, state, words,
                                  'it could not be downloaded from releases.example: Name or service not known')

        def cut_off(url, size, path):
            with open(path, 'xb') as target:
                target.write(self.served[url][:1000])
            raise programs.Refused('the download has 1000 bytes, the released file has %d' % size)

        state, words = self.install(program, replace=True, fetch=cut_off)
        self.assertNothingChanged(program, OLD_RUSTIC, state, words, 'the download has 1000 bytes')

    def test_a_file_that_is_not_the_released_one_is_refused(self):
        # The same name, the same size, one byte different: the sum decides.
        released = tar_with([('rustic', RUSTIC)])
        program = self.program(packed=released)
        other = bytearray(released)
        other[-1] ^= 1
        self.served[program['archives']['x86_64']['url']] = bytes(other)
        self.put(program, OLD_RUSTIC)
        state, words = self.install(program, replace=True)
        self.assertNothingChanged(program, OLD_RUSTIC, state, words, 'the downloaded file is not the released one')
        self.assertIn(hashlib.sha256(bytes(other)).hexdigest(), words)
        self.assertIn(hashlib.sha256(released).hexdigest(), words)

        # Without an installed program nothing is put in place either.
        os.remove(program['path'])
        state, words = self.install(program)
        self.assertEqual(programs.FAILED, state)
        self.assertEqual([], self.left_in_bin())
        self.assertNotIn('left as it is', words)

    def test_a_released_file_whose_program_is_not_the_fixed_version_is_not_put_in_place(self):
        for content, reason in ((OLD_RUSTIC, 'the downloaded program is version 0.11.4'),
                                (b'\x7fELF for another processor', 'the downloaded program does not start on this server')):
            program = self.program(content=content)
            state, words = self.install(program)
            self.assertEqual(programs.FAILED, state)
            self.assertIn(reason, words)
            self.assertEqual([], self.left_in_bin())

    def test_only_the_program_file_is_taken_out_of_the_archive(self):
        # An archive without the program, and one where its name is a link.
        for packed, reason in ((tar_with([('docs/readme', b'x')]), 'the archive does not hold rustic'),
                               (tar_with([('rustic', None)]), 'rustic in the archive is not a program file'),
                               (b'not an archive at all', 'rustic 0.12.0 was not installed')):
            program = self.program(packed=packed)
            state, words = self.install(program)
            self.assertEqual(programs.FAILED, state, words)
            self.assertIn(reason, words)
            self.assertEqual([], self.left_in_bin())
        program = self.program('rclone', RCLONE, packed=zip_with([('other/rclone', RCLONE)]),
                               member='rclone-v1.76.1-linux-amd64/rclone')
        state, words = self.install(program)
        self.assertEqual(programs.FAILED, state)
        self.assertIn('the archive does not hold rclone-v1.76.1-linux-amd64/rclone', words)

    def test_a_server_with_another_processor_type_gets_no_file(self):
        program = self.program()
        state, words = programs.install(program, fetch=self.fetch, kind='riscv64')
        self.assertEqual(programs.FAILED, state)
        self.assertIn('no rustic for this type of processor (riscv64)', words)
        self.assertEqual([], self.fetched)

    def test_no_working_files_of_an_installation_stay_behind(self):
        made = []
        real = tempfile.mkdtemp

        def note(*arguments, **options):
            made.append(real(*arguments, **options))
            return made[-1]

        with patch.object(programs.tempfile, 'mkdtemp', note):
            self.install(self.program())
            self.install(self.program('rclone', RCLONE, claimed='0' * 64))
        self.assertEqual(2, len(made))
        for folder in made:
            self.assertFalse(os.path.exists(folder), folder)


class OwnerTests(unittest.TestCase):
    """An installed program is a file of root. Earlier versions left rustic to the owner its archive names."""

    def setUp(self):
        self.folder = tempfile.mkdtemp(prefix='cp-test-programs-')
        self.addCleanup(shutil.rmtree, self.folder, True)
        self.path = os.path.join(self.folder, 'rustic')
        with open(self.path, 'wb') as target:
            target.write(RUSTIC)
        os.chmod(self.path, 0o755)

    @staticmethod
    def state(owner, mode):
        return SimpleNamespace(st_uid=owner, st_gid=owner, st_mode=stat.S_IFREG | mode)

    def test_a_file_of_root_that_only_root_may_write_is_roots(self):
        for owner, mode, expected in ((0, 0o755, True), (0, 0o700, True), (1001, 0o755, False), (0, 0o775, False),
                                      (0, 0o757, False)):
            with patch.object(programs.os, 'stat', lambda path, o=owner, m=mode: self.state(o, m)):
                self.assertEqual(expected, programs.owner_is_root(self.path), (owner, oct(mode)))
        self.assertFalse(programs.owner_is_root(os.path.join(self.folder, 'missing')))
        # A link is the administrator's own arrangement and is not judged.
        link = os.path.join(self.folder, 'link')
        os.symlink(self.path, link)
        with patch.object(programs.os, 'stat', lambda path: self.state(1001, 0o755)):
            self.assertTrue(programs.owner_is_root(link))

    def test_only_root_gives_a_file_to_root_and_only_one_that_is_not_roots(self):
        changes = []
        with patch.object(programs.os, 'chown', lambda *call: changes.append(('chown',) + call)), \
                patch.object(programs.os, 'chmod', lambda *call: changes.append(('chmod',) + call)):
            with patch.object(programs.os, 'geteuid', lambda: 1001), \
                    patch.object(programs.os, 'stat', lambda path: self.state(1001, 0o775)):
                self.assertFalse(programs.give_to_root(self.path))
            with patch.object(programs.os, 'geteuid', lambda: 0), \
                    patch.object(programs.os, 'stat', lambda path: self.state(0, 0o755)):
                self.assertFalse(programs.give_to_root(self.path))
            self.assertEqual([], changes)
            with patch.object(programs.os, 'geteuid', lambda: 0), \
                    patch.object(programs.os, 'stat', lambda path: self.state(1001, 0o775)):
                self.assertTrue(programs.give_to_root(self.path))
        self.assertEqual([('chown', self.path, 0, 0), ('chmod', self.path, 0o755)], changes)
        with open(self.path, 'rb') as source:
            self.assertEqual(RUSTIC, source.read())

    def test_programs_are_in_place_only_as_files_of_root(self):
        other = os.path.join(self.folder, 'rclone')
        shutil.copy(self.path, other)
        table = ({'name': 'rustic', 'path': self.path}, {'name': 'rclone', 'path': other})
        with patch.object(programs, 'PROGRAMS', table):
            with patch.object(programs, 'owner_is_root', lambda path: True):
                self.assertTrue(programs.present())
            with patch.object(programs, 'owner_is_root', lambda path: path != self.path):
                self.assertFalse(programs.present())
            os.remove(other)
            with patch.object(programs, 'owner_is_root', lambda path: True):
                self.assertFalse(programs.present())


class DownloadTests(unittest.TestCase):
    def test_a_download_is_cut_off_one_byte_above_the_released_size(self):
        target = io.BytesIO()
        self.assertEqual(10, programs._copy(iter([b'12345', b'67890']), target, 10, 1e12))
        self.assertEqual(b'1234567890', target.getvalue())
        target = io.BytesIO()
        with self.assertRaises(programs.Refused):
            programs._copy(iter([b'12345', b'67890', b'x' * 100000]), target, 10, 1e12)
        self.assertEqual(b'1234567890', target.getvalue())
        with self.assertRaises(OSError):
            programs._copy(iter([b'12345']), io.BytesIO(), 10, 0)

    def test_a_download_of_another_size_is_refused(self):
        folder = tempfile.mkdtemp(prefix='cp-test-programs-')
        self.addCleanup(shutil.rmtree, folder, True)
        answer = MagicMock()
        answer.iter_content.return_value = iter([b'12345'])
        requests = SimpleNamespace(get=MagicMock(return_value=answer))
        with patch.dict('sys.modules', {'requests': requests}):
            with self.assertRaises(programs.Refused):
                programs.download('https://releases.example/x.tar.gz', 10, os.path.join(folder, 'short'))
            answer.iter_content.return_value = iter([b'12345', b'67890'])
            programs.download('https://releases.example/x.tar.gz', 10, os.path.join(folder, 'whole'))
        with open(os.path.join(folder, 'whole'), 'rb') as source:
            self.assertEqual(b'1234567890', source.read())
        # The address is asked as it is written, with a time limit, and the answer is closed.
        requests.get.assert_called_with('https://releases.example/x.tar.gz', stream=True, timeout=(30, 120))
        answer.raise_for_status.assert_called_with()
        answer.close.assert_called_with()


class OutcomeTests(unittest.TestCase):
    def test_every_program_kept_or_installed_is_success(self):
        self.assertEqual((1, None), programs.read_outcome(
            '[backup-v2-programs] kept rustic 0.11.4 is installed and was left as it is; Backup V2 installs 0.12.0\n'
            '[backup-v2-programs] installed rclone 1.76.1 was installed\n'))

    def test_a_failure_is_passed_on_with_its_reason(self):
        self.assertEqual((0, 'rclone 1.76.1 was not installed: it could not be downloaded from downloads.rclone.org: x'),
                         programs.read_outcome(
                             '[backup-v2-programs] kept rustic 0.12.0 is installed\n'
                             '[backup-v2-programs] failed rclone 1.76.1 was not installed: it could not be downloaded '
                             'from downloads.rclone.org: x\n'))

    def test_an_installer_that_did_not_finish_is_a_failure(self):
        for said in ('', None, 'Traceback (most recent call last):\n  File "x"\n',
                     '[backup-v2-programs] kept rustic 0.12.0 is installed\n', 'sudo: a password is required\n'):
            state, reason = programs.read_outcome(said)
            self.assertEqual(0, state, said)
            self.assertIn('did not report a result', reason)
            self.assertNotIn('\n', reason)

    def test_the_command_is_the_installer_alone(self):
        self.assertEqual('/usr/local/CyberCP/bin/python -I /usr/local/CyberCP/plogical/backupV2Programs.py install',
                         programs.install_command())

    def test_installing_needs_the_root_account_and_the_request_names_nothing(self):
        printed = []
        with patch.object(programs.os, 'geteuid', lambda: 1001), patch('builtins.print', lambda *words: printed.append(words[0])):
            self.assertEqual(1, programs.main(['install']))
            self.assertEqual(2, programs.main(['install', '--replace', 'x']))
            self.assertEqual(2, programs.main(['remove']))
            self.assertEqual(2, programs.main(['status', '--replace']))
        self.assertEqual((0, 'rustic was not looked at: installing needs the root account; '
                             'rclone was not looked at: installing needs the root account'),
                         programs.read_outcome('\n'.join(printed)))


class PanelTests(unittest.TestCase):
    """What the backup job does: nothing when the programs are there, else the installer and its answer."""

    def setUp(self):
        self.source = (ROOT / 'plogical/Backupsv2.py').read_text()
        tree = ast.parse(self.source)
        cls = next(node for node in tree.body if isinstance(node, ast.ClassDef) and node.name == 'CPBackupsV2')
        method = next(node for node in cls.body if isinstance(node, ast.FunctionDef) and node.name == 'InstallRustic')
        self.root = MagicMock()
        namespace = dict(ProcessUtilities=self.root, print=lambda *words: None)
        exec(compile(ast.Module(body=[method], type_ignores=[]), 'Backupsv2.py', 'exec'), namespace)
        self.install = namespace['InstallRustic']

    def test_programs_that_are_in_place_are_not_touched(self):
        with patch.object(programs, 'present', lambda: True):
            self.assertEqual((1, None), self.install(None))
        self.assertEqual([], self.root.method_calls)

    def test_a_missing_program_is_installed_by_the_installer_and_its_answer_decides(self):
        with patch.object(programs, 'present', lambda: False):
            self.root.outputExecutioner.return_value = ('[backup-v2-programs] installed rustic 0.12.0 was installed\n'
                                                        '[backup-v2-programs] installed rclone 1.76.1 was installed\n')
            self.assertEqual((1, None), self.install(None))
            # The installer alone, with privilege (no account is named), and nothing of the request in it.
            self.root.outputExecutioner.assert_called_once_with(programs.install_command())
            self.root.outputExecutioner.return_value = '[backup-v2-programs] failed rustic 0.12.0 was not installed: x\n'
            self.assertEqual((0, 'rustic 0.12.0 was not installed: x'), self.install(None))
            self.root.outputExecutioner.side_effect = OSError('helper not reachable')
            self.assertEqual((0, 'helper not reachable'), self.install(None))

    def test_the_job_no_longer_installs_whatever_is_newest(self):
        for gone in ('rclone.org/install.sh', 'releases/latest', '| sudo bash', 'wget -P /home/rustic'):
            self.assertNotIn(gone, self.source)
        self.assertEqual([], re.findall(r'curl[^\n]*\|\s*(?:sudo\s+)?(?:ba)?sh', self.source))


if __name__ == '__main__':
    unittest.main()
