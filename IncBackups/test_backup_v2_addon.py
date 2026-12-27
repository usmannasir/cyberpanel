"""Which Backup V2 requests ask for the paid add-on, and how the progress request asks."""
import ast
import json
from types import SimpleNamespace
import unittest

from IncBackups.test_backup_v2_access import SOURCE, load_functions, tree_of

LOGIN = 'the sign-in page'
KEY = 'backupV2AddonConfirmed'


def decorated():
    """handler -> whether it carries the add-on check as a decorator, for every top-level function of the views."""
    found = {}
    for node in tree_of(SOURCE).body:
        if isinstance(node, ast.FunctionDef):
            names = [ast.dump(decorator) for decorator in node.decorator_list]
            found[node.name] = any('premium_entitlement_required' in name for name in names)
    return found


class Addon(object):
    """Stands in for the add-on service: answers what it is told to and counts the questions."""

    def __init__(self, answer=1):
        self.answer, self.asked = answer, 0

    def CheckForPremFeature(self, feature):
        self.asked += 1
        if isinstance(self.answer, Exception):
            raise self.answer
        return self.answer


def remembered(addon, clock):
    return load_functions('plogical/premiumEntitlements.py', ('entitlement_remembered',), dict(
        ACLManager=addon, time=SimpleNamespace(time=lambda: clock[0])))['entitlement_remembered']


class RememberedTests(unittest.TestCase):
    def test_a_yes_is_noted_in_the_session_and_answers_for_the_given_time(self):
        addon, clock = Addon(1), [1000.0]
        check = remembered(addon, clock)
        request = SimpleNamespace(session={})
        self.assertTrue(check(request, 'all', 3600, KEY))
        self.assertEqual({KEY: 1000.0}, request.session)
        # Every second for an hour: the service is not asked again, even when it would now say no.
        addon.answer = 0
        for clock[0] in (1001.0, 1002.0, 2800.0, 4600.0):
            self.assertTrue(check(request, 'all', 3600, KEY))
        self.assertEqual(1, addon.asked)
        # After that it is asked again, and its answer counts.
        clock[0] = 4601.0
        self.assertFalse(check(request, 'all', 3600, KEY))
        self.assertEqual(2, addon.asked)

    def test_a_no_is_never_noted(self):
        for answer in (0, None, '1', True, 2, OSError('no route to host')):
            addon, clock = Addon(answer), [1000.0]
            check = remembered(addon, clock)
            request = SimpleNamespace(session={})
            self.assertFalse(check(request, 'all', 3600, KEY), repr(answer))
            self.assertFalse(check(request, 'all', 3600, KEY), repr(answer))
            self.assertEqual({}, request.session)
            self.assertEqual(2, addon.asked)

    def test_a_note_that_is_no_time_or_lies_in_the_future_does_not_count(self):
        for noted in ('yes', None, [], 5000.0, float('nan')):
            addon, clock = Addon(0), [1000.0]
            self.assertFalse(remembered(addon, clock)(SimpleNamespace(session={KEY: noted}), 'all', 3600, KEY), repr(noted))
            self.assertEqual(1, addon.asked)

    def test_each_session_has_its_own_note(self):
        addon, clock = Addon(1), [1000.0]
        check = remembered(addon, clock)
        first, second = SimpleNamespace(session={}), SimpleNamespace(session={})
        self.assertTrue(check(first, 'all', 3600, KEY))
        addon.answer = 0
        self.assertFalse(check(second, 'all', 3600, KEY))
        self.assertTrue(check(first, 'all', 3600, KEY))


class ProgressRequestTests(unittest.TestCase):
    def setUp(self):
        self.addon, self.clock, self.managed = Addon(1), [1000.0], []
        test = self

        class BackupManager(object):
            def CreateV2BackupStatus(self, user, data):
                test.managed.append((user, data))
                return json.dumps({'abort': 0, 'installStatus': 0, 'installationProgress': '40',
                                   'currentStatus': 'Restoring'})

        namespace = load_functions(SOURCE, ('CreateV2BackupStatus',), dict(
            json=json, HttpResponse=lambda content: content, redirect=lambda page: LOGIN, loadLoginPage=None,
            BackupManager=BackupManager, entitlement_remembered=remembered(self.addon, self.clock),
            V2_PROGRESS_ADDON_SECONDS=self.seconds()))
        self.handler = namespace['CreateV2BackupStatus']

    @staticmethod
    def seconds():
        """The time written in the views for which a confirmed add-on answers."""
        for node in tree_of(SOURCE).body:
            if isinstance(node, ast.Assign) and getattr(node.targets[0], 'id', None) == 'V2_PROGRESS_ADDON_SECONDS':
                return ast.literal_eval(node.value)

    def ask(self, session):
        answer = self.handler(SimpleNamespace(session=session, body=json.dumps({'domain': 'a.example'}).encode()))
        return answer if answer == LOGIN else json.loads(answer)

    def test_with_the_add_on_the_progress_is_given_as_before(self):
        session = {'userID': 2}
        self.assertEqual({'abort': 0, 'installStatus': 0, 'installationProgress': '40', 'currentStatus': 'Restoring'},
                         self.ask(session))
        self.assertEqual([(2, {'domain': 'a.example'})], self.managed)

    def test_a_page_asking_every_second_asks_the_add_on_service_once_an_hour(self):
        self.assertEqual(3600, self.seconds())
        session = {'userID': 2}
        for second in range(0, 3601, 1):
            self.clock[0] = 1000.0 + second
            self.assertEqual(0, self.ask(session)['abort'])
        self.assertEqual(1, self.addon.asked)
        self.clock[0] += 1
        self.ask(session)
        self.assertEqual(2, self.addon.asked)

    def test_a_short_outage_of_the_add_on_service_does_not_hide_a_running_job(self):
        session = {'userID': 2}
        self.ask(session)
        self.addon.answer = OSError('timed out')
        self.clock[0] += 1800
        self.assertEqual('Restoring', self.ask(session)['currentStatus'])

    def test_without_the_add_on_the_page_is_told_to_stop_asking_and_why(self):
        self.addon.answer = 0
        answer = self.ask({'userID': 2})
        # "abort" ends the page's questions; without it the page would ask every second for ever.
        self.assertEqual((1, 0, 0), (answer['abort'], answer['installStatus'], answer['status']))
        self.assertIn('An active Backup V2 entitlement is required', answer['error_message'])
        self.assertEqual([], self.managed)

    def test_a_request_that_is_not_signed_in_asks_nobody(self):
        self.assertEqual(LOGIN, self.ask({}))
        self.assertEqual(0, self.addon.asked)
        self.assertEqual([], self.managed)


class WhichRequestsAskTests(unittest.TestCase):
    """The decision of update 143, written down so that a later change is a decision too."""

    def test_the_requests_that_make_or_read_backups_ask_for_the_add_on(self):
        found = decorated()
        for handler in ('CreateV2BackupButton', 'RestorePathV2', 'DeleteSnapshotV2Final', 'selectwebsiteRetorev2',
                        'ConfigureSftpV2Backup', 'selectwebsiteCreatev2', 'selectreporestorev2', 'CreateScheduleV2'):
            self.assertTrue(found[handler], handler)

    def test_removing_a_schedule_or_a_storage_does_not_ask_for_the_add_on(self):
        # A customer whose add-on has ended must still be able to stop a schedule
        # and to remove stored storage settings and their passwords.
        found = decorated()
        for handler in ('DeleteScheduleV2', 'DeleteV2BackupButton'):
            self.assertFalse(found[handler], handler)
            node = next(node for node in tree_of(SOURCE).body
                        if isinstance(node, ast.FunctionDef) and node.name == handler)
            names = {child.id for child in ast.walk(node) if isinstance(child, ast.Name)}
            self.assertFalse(names & {'entitlement_remembered', 'premium_entitlement_required'}, handler)
            self.assertNotIn('CheckForPremFeature', ast.dump(node), handler)

    def test_the_progress_request_asks_inside_after_the_sign_in_check(self):
        self.assertFalse(decorated()['CreateV2BackupStatus'])
        node = next(node for node in tree_of(SOURCE).body
                    if isinstance(node, ast.FunctionDef) and node.name == 'CreateV2BackupStatus')
        self.assertIn('entitlement_remembered', {child.id for child in ast.walk(node) if isinstance(child, ast.Name)})


if __name__ == '__main__':
    unittest.main()
