"""Backup V2 requests: who may send them, which website they reach, and what the restore page is given.

The Backup V2 pages ask for the "Create Backup" permission and list the
user's own websites. What the pages send is held to the same: a role without
that permission is refused, somebody else's website is refused, and the
website is used under the name it is stored with. The list of snapshots comes
out of the website account's own repository, so the restore page gets plain
values only.
"""
import ast
import json
from pathlib import Path
from types import SimpleNamespace
import unittest
import warnings

from plogical.backupV2Repository import listed_snapshots, repository_names

ROOT = Path(__file__).resolve().parents[1]
SOURCE = 'IncBackups/views.py'
SCRIPT = 'IncBackups/static/IncBackups/IncBackups.js'
PAGE = 'IncBackups/templates/IncBackups/RestoreV2Backup.html'
DENIED = 'You are not authorized to access this resource.'
SNAPSHOT = 'a3f1c9d2' * 8
OTHER_SNAPSHOT = '0b5e7a44' * 8

# Who is who. Rita is a reseller: Carl is her user. Nora's role has no "Create Backup".
ADMIN, ALICE, BOB, RITA, CARL, NORA = 1, 2, 3, 4, 5, 6
OWNERS = {ADMIN: 1, ALICE: 1, BOB: 1, RITA: 1, CARL: RITA, NORA: 1}
WEBSITES = {'a.example': ALICE, 'b.example': BOB, 'c.example': CARL, 'n.example': NORA, 'admin.example': ADMIN}
ACCOUNTS = {'a.example': 'aexam1001', 'b.example': 'bexam1002', 'c.example': 'cexam1003',
            'n.example': 'nexam1004', 'admin.example': 'admin1005'}

# handler -> (what an ordinary request holds besides the website, the key the website goes under)
REQUESTS = {
    'CreateV2BackupButton': (dict(Selectedrepo='local', websiteData=True, websiteDatabases=True,
                                  websiteEmails=False), 'Selectedwebsite'),
    'RestorePathV2': (dict(snapshotid=SNAPSHOT, path='/home/a.example', selectedrepo='local'), 'selwebsite'),
    'DeleteSnapshotV2Final': (dict(snapshotid=SNAPSHOT, selectedrepo='local'), 'selwebsite'),
    'selectwebsiteRetorev2': (dict(), 'Selectedwebsite'),
    'ConfigureSftpV2Backup': (dict(sfptpasswd='not-a-real-password', hostName='backup.example.net',
                                   UserName='backup', Repo_Name='offsite', sshPort='22'), 'Selectedwebsite'),
    'selectwebsiteCreatev2': (dict(), 'Selectedwebsite'),
    'selectreporestorev2': (dict(Selectedrepo='local'), 'Selectedwebsite'),
    'DeleteScheduleV2': (dict(repo='local', frequency='1 Day', websiteData=True, websiteDatabases=True,
                              websiteEmails=False), 'Selectedwebsite'),
    'CreateScheduleV2': (dict(repo='local', frequency='1 Day', retention='7', websiteData=True,
                              websiteDatabases=True, websiteEmails=False), 'Selectedwebsite'),
    'DeleteV2BackupButton': (dict(Selectedrepo='offsite'), 'Selectedwebsite'),
}


_TREES = {}


def tree_of(relative_path):
    """The parsed source of a file, read once.

    Other lines of these files write shell patterns in ordinary strings; the
    notes Python prints about those while parsing say nothing about what is
    tested here.
    """
    if relative_path not in _TREES:
        with warnings.catch_warnings():
            warnings.simplefilter('ignore')
            _TREES[relative_path] = ast.parse((ROOT / relative_path).read_text())
    return _TREES[relative_path]


def load_functions(relative_path, names, namespace):
    """Run the named top-level functions of a source file among stand-ins."""
    tree = tree_of(relative_path)
    wanted = [node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name in names]
    assert set(names) == {node.name for node in wanted}, sorted(set(names) - {node.name for node in wanted})
    module = ast.parse('')
    module.body = wanted
    exec(compile(module, relative_path, 'exec'), namespace)
    return namespace


def load_method(relative_path, class_name, method_name, namespace):
    tree = tree_of(relative_path)
    cls = next(node for node in tree.body if isinstance(node, ast.ClassDef) and node.name == class_name)
    method = next(node for node in cls.body if isinstance(node, ast.FunctionDef) and node.name == method_name)
    method.decorator_list = []
    module = ast.parse('')
    module.body = [method]
    exec(compile(module, relative_path, 'exec'), namespace)
    return namespace[method_name]


class Engine:
    """Stands in for the backup engine: records what the handlers ask of it."""

    def __init__(self, websites):
        self.made, self.calls, self.websites = [], [], websites
        self.snapshots = [[{'hostname': 'server'}, [{'id': SNAPSHOT, 'time': '2026-12-27T05:01:02.123456789+00:00',
                                                      'paths': ['/home/a.example', 'a_wp.sql'], 'hostname': 'server',
                                                      'summary': {'files_new': 3}}]]]
        engine = self

        class CPBackupsV2:
            SFTP = 1

            def __init__(self, data):
                engine.made.append(data)
                self.website = engine.websites.objects.get(domain=data['domain'])

            def start(self):
                engine.calls.append(('start',))

            def DeleteSnapshots(self, selection):
                engine.calls.append(('DeleteSnapshots', selection))

            def FetchSnapShots(self):
                engine.calls.append(('FetchSnapShots',))
                return 1, engine.snapshots

            def SetupRcloneBackend(self, kind, config):
                engine.calls.append(('SetupRcloneBackend', kind, config['Repo_Name']))
                return 1, None

            @staticmethod
            def FetchCurrentSchedules(website):
                engine.calls.append(('FetchCurrentSchedules', website))
                return 1, []

            @staticmethod
            def DeleteSchedule(website, *values):
                engine.calls.append(('DeleteSchedule', website) + values)
                return 1, {}

            @staticmethod
            def CreateScheduleV2(website, *values):
                engine.calls.append(('CreateScheduleV2', website) + values)
                return 1, {}

            @staticmethod
            def DeleteRepoScheduleV2(website, repo, account):
                engine.calls.append(('DeleteRepoScheduleV2', website, repo, account))
                return 1, 'Done'

        self.CPBackupsV2 = CPBackupsV2


class AccessTestCase(unittest.TestCase):
    def setUp(self):
        admins = {pk: SimpleNamespace(pk=pk, owner=owner) for pk, owner in OWNERS.items()}

        def rows(found):
            def get(**conditions):
                try:
                    return found(**conditions)
                except (KeyError, TypeError, AttributeError):
                    raise LookupError('matching query does not exist.')
            return SimpleNamespace(objects=SimpleNamespace(get=get))

        def website(domain):
            # The database compares names without regard to letter case; the row holds the stored spelling.
            stored = next(name for name in WEBSITES if name == domain.lower())
            return SimpleNamespace(domain=stored, externalApp=ACCOUNTS[stored], admin=admins[WEBSITES[stored]])

        def no_child(domain):
            raise KeyError(domain)

        def found_website(domain):
            try:
                return website(domain)
            except StopIteration:
                raise KeyError(domain)

        self.websites = rows(found_website)
        response = lambda content: content
        acl = SimpleNamespace(
            checkOwnership=load_method('plogical/acl.py', 'ACLManager', 'checkOwnership',
                                       dict(Websites=self.websites, ChildDomains=rows(no_child))),
            loadError=load_method('plogical/acl.py', 'ACLManager', 'loadError', dict(HttpResponse=response)),
            loadErrorJson=load_method('plogical/acl.py', 'ACLManager', 'loadErrorJson',
                                      dict(json=json, HttpResponse=response)),
            loadedACL=lambda pk: {'admin': 1} if pk == ADMIN else {'admin': 0, 'createBackup': int(pk != NORA)})

        self.acl, self.administrators = acl, rows(lambda pk: admins[pk])
        self.engine = Engine(self.websites)
        self.commands = []

        def run(command, user=None, *arguments, **options):
            self.commands.append((command, user))
            return '[offsite]\ntype = sftp\n'

        self.views = load_functions(SOURCE, tuple(REQUESTS), dict(
            json=json, HttpResponse=response, ACLManager=acl, Administrator=rows(lambda pk: admins[pk]),
            Websites=self.websites, CPBackupsV2=self.engine.CPBackupsV2,
            pu=SimpleNamespace(outputExecutioner=run), repository_names=repository_names,
            listed_snapshots=listed_snapshots, time=SimpleNamespace(sleep=lambda seconds: None),
            os=SimpleNamespace(path=SimpleNamespace(exists=lambda path: False)), logging=SimpleNamespace(
                writeToFile=lambda message: None),
            # The paid-feature check has its own tests; here it lets every request through.
            premium_entitlement_required=lambda *names, **options: (lambda handler: handler)))

    def call(self, handler, user, website, **changes):
        body, key = REQUESTS[handler]
        body = dict(body, **changes)
        body[key] = website
        answer = self.views[handler](SimpleNamespace(session={'userID': user}, body=json.dumps(body).encode()))
        return json.loads(answer) if answer != DENIED else answer

    def assertNothingDone(self, context):
        self.assertEqual([], self.engine.made, context)
        self.assertEqual([], self.engine.calls, context)
        self.assertEqual([], self.commands, context)

    def reset(self):
        del self.engine.made[:], self.engine.calls[:], self.commands[:]


class PermissionTests(AccessTestCase):
    def test_a_role_without_create_backup_is_refused_everything_even_on_its_own_website(self):
        for handler in REQUESTS:
            answer = self.call(handler, NORA, 'n.example')
            self.assertEqual(0, answer['status'], handler)
            self.assertEqual(DENIED, answer['error_message'], handler)
            self.assertEqual(DENIED, answer['errorMessage'], handler)
            self.assertNothingDone(handler)

    def test_somebody_elses_website_is_refused(self):
        for handler in REQUESTS:
            for user, website in ((BOB, 'a.example'), (ALICE, 'b.example'), (ALICE, 'c.example'),
                                  (CARL, 'a.example'), (RITA, 'a.example'), (ALICE, 'admin.example')):
                self.assertEqual(DENIED, self.call(handler, user, website), (handler, user, website))
                self.assertNothingDone((handler, user, website))

    def test_a_name_that_is_no_website_reaches_nothing(self):
        for handler in REQUESTS:
            for website in ('nobody.example', '', 'a.example/../b.example', ['a.example'], {'a': 1}, None, 7):
                answer = self.call(handler, ALICE, website)
                self.assertEqual(0, answer['status'], (handler, website))
                self.assertEqual([], self.engine.calls, (handler, website))
                self.assertEqual([], self.commands, (handler, website))

    def test_the_owner_the_owners_reseller_and_the_administrator_work_as_before(self):
        for user, website in ((ALICE, 'a.example'), (ADMIN, 'a.example'), (RITA, 'c.example'), (CARL, 'c.example'),
                              (ADMIN, 'admin.example')):
            for handler in REQUESTS:
                self.reset()
                answer = self.call(handler, user, website)
                self.assertEqual(1, answer['status'], (handler, user, website))
                self.assertTrue(self.engine.made or self.engine.calls or self.commands, (handler, user, website))

    def test_an_ordinary_backup_request_reaches_the_engine_unchanged(self):
        self.assertEqual({'status': 1, 'installStatus': 1, 'error_message': 'None'},
                         self.call('CreateV2BackupButton', ALICE, 'a.example'))
        self.assertEqual([{'function': 'InitiateBackup', 'website': 'a.example', 'domain': 'a.example',
                           'BasePath': '/home/backup', 'BackendName': 'local', 'BackupData': True,
                           'BackupEmails': False, 'BackupDatabase': True}], self.engine.made)
        self.assertEqual([('start',)], self.engine.calls)

    def test_an_ordinary_restore_request_reaches_the_engine_unchanged(self):
        self.assertEqual(1, self.call('RestorePathV2', ALICE, 'a.example')['status'])
        self.assertEqual([{'function': 'InitiateRestore', 'website': 'a.example', 'domain': 'a.example',
                           'BasePath': '/home/backup', 'BackendName': 'local', 'path': '/home/a.example',
                           'snapshotid': SNAPSHOT}], self.engine.made)
        self.assertEqual([('start',)], self.engine.calls)


class StatusRequestTests(AccessTestCase):
    """The pages also ask how far a backup or a restore is."""

    def status(self, user, website):
        self.asked = []
        read = load_method('backup/backupManager.py', 'BackupManager', 'CreateV2BackupStatus', dict(
            json=json, HttpResponse=lambda content: content, Administrator=self.administrators,
            ACLManager=SimpleNamespace(
                # The log itself has its own tests; here it is reported as not readable.
                CheckStatusFilleLoc=lambda path, domain: self.asked.append((path, domain)), **vars(self.acl))))
        answer = read(None, user, {'domain': website})
        return json.loads(answer) if answer != DENIED else answer

    def test_a_role_without_create_backup_is_not_told(self):
        answer = self.status(NORA, 'n.example')
        self.assertEqual((0, 1, DENIED), (answer['status'], answer['abort'], answer['error_message']))
        self.assertEqual([], self.asked)

    def test_somebody_elses_website_is_refused(self):
        for user, website in ((BOB, 'a.example'), (ALICE, 'c.example'), (RITA, 'a.example')):
            self.assertEqual(DENIED, self.status(user, website), (user, website))
            self.assertEqual([], self.asked)

    def test_the_owner_the_owners_reseller_and_the_administrator_are_answered(self):
        for user, website in ((ALICE, 'a.example'), (ADMIN, 'a.example'), (RITA, 'c.example'), (CARL, 'c.example')):
            answer = self.status(user, website)
            self.assertEqual('Invalid status file.', answer['currentStatus'], (user, website))
            self.assertEqual([('/home/cyberpanel/%s_rustic_backup_log' % website, website)], self.asked)


class StoredNameTests(AccessTestCase):
    """The name in a request finds the website; files are found by the name it is stored under."""

    def test_schedules_and_storage_settings_are_found_by_the_stored_name(self):
        for handler, expected in (
                ('CreateScheduleV2', ('CreateScheduleV2', 'a.example', 'local', '1 Day', True, True, False, '7')),
                ('DeleteScheduleV2', ('DeleteSchedule', 'a.example', 'local', '1 Day', True, True, False)),
                ('DeleteV2BackupButton', ('DeleteRepoScheduleV2', 'a.example', 'offsite', 'aexam1001')),
                ('selectwebsiteCreatev2', ('FetchCurrentSchedules', 'a.example'))):
            for written in ('a.example', 'A.Example', 'A.EXAMPLE'):
                self.reset()
                self.assertEqual(1, self.call(handler, ALICE, written)['status'], (handler, written))
                self.assertEqual([expected], self.engine.calls, (handler, written))

    def test_the_storage_settings_are_read_as_the_websites_own_account(self):
        for handler in ('selectwebsiteRetorev2', 'selectwebsiteCreatev2'):
            self.reset()
            answer = self.call(handler, ALICE, 'A.Example')
            self.assertEqual(['local', 'offsite'], answer['data'], handler)
            self.assertEqual([('cat /home/a.example/.config/rclone/rclone.conf', 'aexam1001')], self.commands)

    def test_the_engine_makes_its_paths_from_the_stored_name(self):
        engine = (ROOT / 'plogical/Backupsv2.py').read_text()
        self.assertIn("self.repo = rustic_repository(reponame, self.website.domain)", engine)
        self.assertNotIn("rustic_repository(reponame, self.data['domain'])", engine)


class SnapshotListTests(AccessTestCase):
    def test_the_restore_page_gets_identifier_time_and_restorable_paths_only(self):
        answer = self.call('selectreporestorev2', ALICE, 'a.example')
        self.assertEqual({'status': 1, 'fetchStatus': 1, 'error_message': 'None', 'data': [[{}, [
            {'id': SNAPSHOT, 'time': '2026-12-27T05:01:02.123456789+00:00',
             'paths': ['/home/a.example', 'a_wp.sql']}]]]}, answer)

    def test_what_a_repository_says_is_reduced_to_plain_values(self):
        groups = [
            [{'hostname': 'server', 'label': 'x'}, [
                {'id': SNAPSHOT, 'time': '2026-12-27T05:01:02Z', 'label': 'kept out', 'tags': ['kept', 'out'],
                 'paths': ['/home/backup/a.example/config.json', '/home/a.example', 'a_wp.sql',
                           'vmail-a.example.tar', '/home/vmail/a.example', '/home/a.example/public_html/My Photos',
                           '/home/a.example/public_html/caf\u00e9',
                           # not this website's, or not a path at all
                           '/home/b.example', '/etc', 'b_wp.sql/..', 'vmail-b.example.tar', '', None, 7, ['x'],
                           # characters that mean something in a page
                           '/home/a.example/a<b', '/home/a.example/a>b', '/home/a.example/a&b',
                           '/home/a.example/it"s', "/home/a.example/o'brien", '/home/a.example/{x}',
                           '/home/a.example/$x', '/home/a.example/a`b', '/home/a.example/a\\b']},
                {'id': OTHER_SNAPSHOT, 'time': 'yesterday <b>', 'paths': 'not a list'},
                {'id': 'latest', 'time': '2026-12-27T05:01:02Z', 'paths': ['/home/a.example']},
                {'id': SNAPSHOT.upper(), 'paths': ['/home/a.example']},
                {'time': '2026-12-27T05:01:02Z'}, 'text', None, 7]],
            'text', None, 7, [], [{'only': 'a key'}], [{}, 'not a list'],
        ]
        self.assertEqual([[{}, [
            {'id': SNAPSHOT, 'time': '2026-12-27T05:01:02Z',
             'paths': ['/home/backup/a.example/config.json', '/home/a.example', 'a_wp.sql', 'vmail-a.example.tar',
                       '/home/vmail/a.example', '/home/a.example/public_html/My Photos',
                       '/home/a.example/public_html/caf\u00e9']},
            {'id': OTHER_SNAPSHOT, 'time': '', 'paths': []}]]], listed_snapshots(groups, 'a.example'))

    def test_the_list_of_a_current_rustic_version_is_read_too(self):
        # Current rustic versions name the two parts of a group; older ones gave a pair.
        groups = [
            {'group_key': {'hostname': 'server', 'label': '', 'paths': ['/home/a.example']},
             'snapshots': [{'id': SNAPSHOT, 'time': '2026-12-27T06:34:05.123456789+00:00', 'tree': 'kept out',
                            'paths': ['/home/a.example', 'a_wp.sql', '/etc', '/home/a.example/a<b']}]},
            {'group_key': {}, 'snapshots': [{'id': OTHER_SNAPSHOT, 'time': '2026-12-27T07:00:00Z',
                                             'paths': ['vmail-a.example.tar']}]},
            {'group_key': {}}, {'snapshots': 'text'}, {'snapshots': None}, {'snapshots': [None, 'text', 7]},
        ]
        self.assertEqual([[{}, [
            {'id': SNAPSHOT, 'time': '2026-12-27T06:34:05.123456789+00:00',
             'paths': ['/home/a.example', 'a_wp.sql']},
            {'id': OTHER_SNAPSHOT, 'time': '2026-12-27T07:00:00Z', 'paths': ['vmail-a.example.tar']}]]],
            listed_snapshots(groups, 'a.example'))

    def test_an_answer_that_is_no_list_of_snapshots_lists_nothing(self):
        for answer in (None, '', 'text', 7, {}, {'id': SNAPSHOT}, [], [[]], [[{}, []]], [{}], [{'snapshots': []}],
                       {'snapshots': [{'id': SNAPSHOT}]}):
            self.assertEqual([], listed_snapshots(answer, 'a.example'), repr(answer))

    def test_every_listed_value_is_made_of_plain_characters(self):
        groups = [[{}, [{'id': SNAPSHOT, 'time': '2026-12-27 05:01:02', 'paths': [
            '/home/a.example/' + chr(code) for code in range(32, 127)]}]]]
        listed = listed_snapshots(groups, 'a.example')[0][1][0]
        for value in [listed['id'], listed['time']] + listed['paths']:
            for char in '<>&"\'`{}$\\':
                self.assertNotIn(char, value)
        # Ordinary names stay listed.
        for name in ('a', 'Z', '0', '_', '-', '.x', '+', '@', ' x'):
            self.assertIn('/home/a.example/' + name, listed_snapshots(
                [[{}, [{'id': SNAPSHOT, 'time': '', 'paths': ['/home/a.example/' + name]}]]],
                'a.example')[0][1][0]['paths'])


class RestorePageTests(unittest.TestCase):
    """The page script shows what the list holds as text; it never makes markup of it."""

    def setUp(self):
        # The script without its comment lines.
        self.script = '\n'.join(line for line in (ROOT / SCRIPT).read_text().split('\n')
                                if not line.lstrip().startswith('//'))
        start = self.script.index("app.controller('restorev2backupoage'")
        self.controller = self.script[start:self.script.index("app.controller('CreateV2Backup'", start)]
        start = self.script.index('function v2SnapshotRows(')
        self.rows = self.script[start:self.script.index('function listpaths(', start)]

    def test_the_list_is_built_from_elements_and_text(self):
        self.assertIn('v2SnapshotRows(document, snapshots[i][1][j],', self.controller)
        for text in (self.controller, self.rows):
            for word in ('$compile(', 'innerHTML', 'outerHTML', 'insertAdjacentHTML', 'document.write',
                         '.html(', "'<tr", "'<td", "'<button"):
                self.assertNotIn(word, text, word)
        self.assertIn('node.textContent = text;', self.rows)
        self.assertIn("node.addEventListener('click', action);", self.rows)

    def test_the_page_loads_the_changed_script(self):
        page = (ROOT / PAGE).read_text()
        self.assertIn("<script defer src=\"{% static 'IncBackups/IncBackups.js' %}?v={{ CP_VERSION }}-restore-list-1\">"
                      "</script>", page)


if __name__ == '__main__':
    unittest.main()
