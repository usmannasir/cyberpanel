"""A backup schedule is managed by an administrator or by the user whose websites it holds."""
import ast
import json
from pathlib import Path
from types import SimpleNamespace
import unittest

from plogical.test_child_domain_conversion import load_method

ROOT = Path(__file__).resolve().parents[1]
SOURCE = 'IncBackups/views.py'
HANDLERS = ('submit_backup_schedule', 'get_current_backup_schedules', 'fetch_sites', 'schedule_delete',
            'save_changes', 'remove_site', 'add_website')
HELPERS = ('SCHEDULE_FREQUENCIES', '_get_user_acl', '_whole_number', '_owns_site', '_may_schedule_sites',
           '_may_manage_schedule', '_managed_schedule')
DENIED = 'You are not authorized to access this resource.'

# Who is who. Rita is a reseller: Carl is her user. Nora has no "Schedule Backup" permission.
ADMIN, ALICE, BOB, RITA, CARL, NORA = 1, 2, 3, 4, 5, 6
OWNERS = {ADMIN: 1, ALICE: 1, BOB: 1, RITA: 1, CARL: RITA, NORA: 1}
WEBSITES = {'a.example': ALICE, 'a2.example': ALICE, 'b.example': BOB, 'b2.example': BOB, 'c.example': CARL,
            'c2.example': CARL, 'r.example': RITA, 'n.example': NORA}
CHILD_DOMAINS = {'shop.a.example': 'a.example'}
OFFERED = ('local', 'sftp:203.0.113.9', 's3:s3.amazonaws.com/AKIAEXAMPLE')


def load_functions(relative_path, names, namespace):
    """Run the named top-level functions and assignments of a source file in a namespace of stand-ins."""
    tree = ast.parse((ROOT / relative_path).read_text())
    wanted = [node for node in tree.body
              if (isinstance(node, ast.FunctionDef) and node.name in names)
              or (isinstance(node, ast.Assign) and any(getattr(target, 'id', None) in names
                                                        for target in node.targets))]
    missing = set(names) - {getattr(node, 'name', None) or node.targets[0].id for node in wanted}
    assert not missing, 'not in %s: %s' % (relative_path, sorted(missing))
    exec(compile(ast.Module(body=wanted, type_ignores=[]), relative_path, 'exec'), namespace)
    return namespace


class Schedules:
    """The two schedule tables, held in memory, with the few calls the handlers make."""

    def __init__(self):
        self.jobs, self.sites, self.last = [], [], 0
        store = self

        class Related:
            def __init__(self, rows):
                self.rows = rows

            def all(self):
                return self

            def count(self):
                return len(self.rows)

            def __iter__(self):
                return iter(self.rows)

        class Job:
            class objects:
                @staticmethod
                def all():
                    return list(store.jobs)

                @staticmethod
                def get(pk=None, id=None):
                    number = pk if pk is not None else id
                    found = [job for job in store.jobs if str(job.id) == str(number)]
                    if len(found) != 1 or isinstance(number, (dict, list, bool)):
                        raise LookupError('BackupJob matching query does not exist.')
                    return found[0]

            def __init__(self, **fields):
                self.id = None
                self.__dict__.update(fields)

            def save(self):
                if self.id is None:
                    store.last += 1
                    self.id = store.last
                    store.jobs.append(self)

            def delete(self):
                store.jobs.remove(self)
                store.sites[:] = [site for site in store.sites if site.job is not self]

            @property
            def jobsites_set(self):
                return Related([site for site in store.sites if site.job is self])

        class Site:
            class objects:
                @staticmethod
                def get(job, website):
                    found = [site for site in store.sites if site.job is job and site.website == website]
                    if len(found) != 1:
                        raise LookupError('JobSites matching query does not exist.')
                    return found[0]

            def __init__(self, job, website):
                self.job, self.website, self.id = job, website, None

            def save(self):
                if self.id is None:
                    store.last += 1
                    self.id = store.last
                    store.sites.append(self)

            def delete(self):
                store.sites.remove(self)

        self.Job, self.Site = Job, Site

    def add(self, *websites, **fields):
        """A schedule as an earlier version stored it: no owner, any website names."""
        values = dict(destination='local', frequency='Daily', retention=0, websiteData=1, websiteDatabases=1,
                      websiteDataEmails=0)
        values.update(fields)
        job = self.Job(**values)
        job.save()
        for website in websites:
            self.Site(job, website).save()
        return job

    def websites(self, job):
        return [site.website for site in job.jobsites_set]


class ScheduleTestCase(unittest.TestCase):
    def setUp(self):
        self.store = Schedules()
        admins = {pk: SimpleNamespace(pk=pk, owner=owner) for pk, owner in OWNERS.items()}

        def rows(found):
            def get(**conditions):
                try:
                    return found(**conditions)
                except KeyError:
                    raise LookupError('matching query does not exist.')
            return SimpleNamespace(objects=SimpleNamespace(get=get))

        websites = rows(lambda domain: SimpleNamespace(admin=admins[WEBSITES[domain]]))
        children = rows(lambda domain: SimpleNamespace(master=websites.objects.get(domain=CHILD_DOMAINS[domain])))
        response = lambda content: content

        # The panel's own ownership rule and its own refusal, over the stand-in tables.
        acl = SimpleNamespace(
            checkOwnership=load_method('plogical/acl.py', 'ACLManager', 'checkOwnership',
                                       dict(Websites=websites, ChildDomains=children)),
            currentContextPermission=load_method('plogical/acl.py', 'ACLManager', 'currentContextPermission', {}),
            loadErrorJson=load_method('plogical/acl.py', 'ACLManager', 'loadErrorJson',
                                      dict(json=json, HttpResponse=response)),
            loadedACL=lambda pk: {'admin': 1} if pk == ADMIN else {'admin': 0, 'scheduleBackups': int(pk != NORA)})

        self.views = load_functions(SOURCE, HANDLERS + HELPERS, dict(
            json=json, HttpResponse=response, ACLManager=acl,
            Administrator=rows(lambda pk: admins[pk]), BackupJob=self.store.Job, JobSites=self.store.Site,
            is_offered=lambda value, local=False: isinstance(value, str) and value in OFFERED[0 if local else 1:]))

        # Stored before the fix: rows without an owner.
        self.alices = self.store.add('a.example')
        self.bobs = self.store.add('b.example')
        self.carls = self.store.add('c.example')
        self.mixed = self.store.add('a.example', 'b.example')
        self.empty = self.store.add()
        self.gone = self.store.add('deleted.example')
        self.partly_gone = self.store.add('a.example', 'deleted.example')

    def call(self, handler, user, **body):
        request = SimpleNamespace(session={'userID': user}, body=json.dumps(body).encode())
        return json.loads(self.views[handler](request))

    def assertRefused(self, answer, flag):
        self.assertEqual({'status': 0, 'errorMessage': DENIED, 'error_message': DENIED, flag: 0}, answer)

    def listed(self, user):
        answer = self.call('get_current_backup_schedules', user)
        self.assertEqual(1, answer['status'])
        return [row['id'] for row in answer['data']]


class ListingTests(ScheduleTestCase):
    def test_administrator_sees_every_schedule(self):
        self.assertEqual([job.id for job in self.store.jobs], self.listed(ADMIN))
        self.assertEqual(7, len(self.listed(ADMIN)))

    def test_user_sees_only_schedules_of_own_websites(self):
        self.assertEqual([self.alices.id], self.listed(ALICE))
        self.assertEqual([self.bobs.id], self.listed(BOB))
        self.assertEqual([self.carls.id], self.listed(CARL))

    def test_reseller_sees_the_schedule_of_a_user_of_theirs(self):
        self.assertEqual([self.carls.id], self.listed(RITA))

    def test_row_is_what_it_was(self):
        row = self.call('get_current_backup_schedules', ALICE)['data'][0]
        self.assertEqual({'id': self.alices.id, 'destination': 'local', 'frequency': 'Daily', 'retention': 0,
                          'numberOfSites': 1}, row)

    def test_without_the_permission_nothing_is_listed(self):
        self.assertRefused(self.call('get_current_backup_schedules', NORA), 'fetchStatus')


class ReadingAndChangingTests(ScheduleTestCase):
    """fetch_sites, save_changes and schedule_delete take the number of a schedule."""

    def everyones_view(self):
        return [(job.id, self.store.websites(job), job.websiteData, job.websiteDatabases, job.websiteDataEmails)
                for job in self.store.jobs]

    def test_owner_reseller_and_administrator_read_the_websites(self):
        for user, job in ((ALICE, self.alices), (RITA, self.carls), (CARL, self.carls), (ADMIN, self.alices),
                          (ADMIN, self.mixed), (ADMIN, self.gone)):
            answer = self.call('fetch_sites', user, id=job.id)
            self.assertEqual(1, answer['status'], (user, job.id))
            self.assertEqual(self.store.websites(job), [row['website'] for row in answer['data']])
        self.assertEqual([], self.call('fetch_sites', ADMIN, id=self.empty.id)['data'])

    def test_another_users_schedule_is_refused_by_all_three(self):
        before = self.everyones_view()
        for user, job in ((BOB, self.alices), (ALICE, self.bobs), (RITA, self.alices), (ALICE, self.carls),
                          (CARL, self.bobs)):
            self.assertRefused(self.call('fetch_sites', user, id=job.id), 'fetchStatus')
            self.assertRefused(self.call('save_changes', user, id=job.id, websiteData=0, websiteEmails=1),
                               'scheduleStatus')
            self.assertRefused(self.call('schedule_delete', user, id=job.id), 'scheduleStatus')
        self.assertEqual(before, self.everyones_view())

    def test_schedule_that_is_not_all_the_users_is_refused(self):
        before = self.everyones_view()
        for job in (self.mixed, self.empty, self.gone, self.partly_gone):
            for user in (ALICE, BOB, RITA):
                self.assertRefused(self.call('fetch_sites', user, id=job.id), 'fetchStatus')
                self.assertRefused(self.call('save_changes', user, id=job.id, websiteData=0), 'scheduleStatus')
                self.assertRefused(self.call('schedule_delete', user, id=job.id), 'scheduleStatus')
        self.assertEqual(before, self.everyones_view())

    def test_missing_schedule_answers_like_somebody_elses(self):
        somebody_elses = self.call('fetch_sites', BOB, id=self.alices.id)
        for number in (999, '999', 0, -1, 'x', None, {'pk': self.alices.id}, [self.alices.id], True):
            self.assertEqual(somebody_elses, self.call('fetch_sites', BOB, id=number), repr(number))
            self.assertRefused(self.call('save_changes', BOB, id=number), 'scheduleStatus')
            self.assertRefused(self.call('schedule_delete', BOB, id=number), 'scheduleStatus')

    def test_missing_schedule_is_the_error_it_was_for_an_administrator(self):
        for handler in ('fetch_sites', 'save_changes', 'schedule_delete'):
            answer = self.call(handler, ADMIN, id=999)
            self.assertEqual({'status': 0, 'error_message': 'BackupJob matching query does not exist.'}, answer)

    def test_owner_and_reseller_change_what_is_backed_up(self):
        for user, job in ((ALICE, self.alices), (RITA, self.carls), (ADMIN, self.mixed)):
            answer = self.call('save_changes', user, id=job.id, websiteData=0, websiteEmails=1, websiteDatabases=0)
            self.assertEqual({'status': 1, 'error_message': 'None'}, answer)
            self.assertEqual((0, 0, 1), (job.websiteData, job.websiteDatabases, job.websiteDataEmails))

    def test_owner_reseller_and_administrator_delete(self):
        for user, job in ((ALICE, self.alices), (RITA, self.carls), (ADMIN, self.mixed), (ADMIN, self.empty)):
            self.assertEqual({'status': 1, 'error_message': 'None'}, self.call('schedule_delete', user, id=job.id))
            self.assertNotIn(job, self.store.jobs)
        self.assertEqual(3, len(self.store.jobs))

    def test_without_the_permission_everything_is_refused(self):
        own = self.store.add('n.example')
        self.assertRefused(self.call('fetch_sites', NORA, id=own.id), 'fetchStatus')
        self.assertRefused(self.call('save_changes', NORA, id=own.id), 'scheduleStatus')
        self.assertRefused(self.call('schedule_delete', NORA, id=own.id), 'scheduleStatus')
        self.assertRefused(self.call('remove_site', NORA, id=own.id, website='n.example'), 'scheduleStatus')
        self.assertRefused(self.call('add_website', NORA, id=own.id, website='n.example'), 'scheduleStatus')
        self.assertRefused(self.call('submit_backup_schedule', NORA, backupDestinations='local', backupFreq='Daily',
                                     backupRetention=0, websitesToBeBacked=['n.example']), 'scheduleStatus')
        self.assertEqual(['n.example'], self.store.websites(own))


class WebsitesOfAScheduleTests(ScheduleTestCase):
    def test_user_adds_an_own_website_to_an_own_schedule(self):
        self.assertEqual({'status': 1, 'error_message': 'None'},
                         self.call('add_website', ALICE, id=self.alices.id, website='a2.example'))
        self.assertEqual(['a.example', 'a2.example'], self.store.websites(self.alices))
        # Asked twice, it is there once.
        self.call('add_website', ALICE, id=self.alices.id, website='a2.example')
        self.assertEqual(['a.example', 'a2.example'], self.store.websites(self.alices))

    def test_reseller_adds_a_website_of_a_user_of_theirs(self):
        self.assertEqual(1, self.call('add_website', RITA, id=self.carls.id, website='c2.example')['status'])
        self.assertEqual(['c.example', 'c2.example'], self.store.websites(self.carls))
        # Her own website makes the schedule one her user no longer manages; she still does.
        self.assertEqual(1, self.call('add_website', RITA, id=self.carls.id, website='r.example')['status'])
        self.assertEqual([self.carls.id], self.listed(RITA))
        self.assertEqual([], self.listed(CARL))

    def test_somebody_elses_website_does_not_join_an_own_schedule(self):
        for website in ('a.example', 'c.example', 'deleted.example', 'shop.a.example', '', None, ['b.example'],
                        {'website': 'b.example'}):
            self.assertRefused(self.call('add_website', BOB, id=self.bobs.id, website=website), 'scheduleStatus')
        self.assertEqual(['b.example'], self.store.websites(self.bobs))

    def test_own_website_does_not_join_somebody_elses_schedule(self):
        for job in (self.alices, self.carls, self.mixed, self.empty, self.gone):
            before = self.store.websites(job)
            self.assertRefused(self.call('add_website', BOB, id=job.id, website='b2.example'), 'scheduleStatus')
            self.assertEqual(before, self.store.websites(job))
        self.assertRefused(self.call('add_website', BOB, id=999, website='b2.example'), 'scheduleStatus')

    def test_administrator_adds_as_before(self):
        self.assertEqual(1, self.call('add_website', ADMIN, id=self.alices.id, website='b.example')['status'])
        self.assertEqual(1, self.call('add_website', ADMIN, id=self.empty.id, website='c.example')['status'])
        self.assertEqual(['a.example', 'b.example'], self.store.websites(self.alices))
        self.assertEqual(['c.example'], self.store.websites(self.empty))

    def test_user_removes_one_of_several_own_websites(self):
        job = self.store.add('a.example', 'a2.example')
        self.assertEqual({'status': 1, 'error_message': 'None'},
                         self.call('remove_site', ALICE, id=job.id, website='a2.example'))
        self.assertEqual(['a.example'], self.store.websites(job))

    def test_last_website_stays_for_a_user_and_goes_for_an_administrator(self):
        answer = self.call('remove_site', ALICE, id=self.alices.id, website='a.example')
        self.assertEqual(0, answer['status'])
        self.assertIn('Delete the schedule instead', answer['error_message'])
        self.assertEqual(['a.example'], self.store.websites(self.alices))
        # So the schedule never becomes one its user can no longer see.
        self.assertEqual([self.alices.id], self.listed(ALICE))
        self.assertEqual(1, self.call('remove_site', ADMIN, id=self.alices.id, website='a.example')['status'])
        self.assertEqual([], self.store.websites(self.alices))

    def test_website_is_not_removed_from_somebody_elses_schedule(self):
        for user, job, website in ((BOB, self.alices, 'a.example'), (BOB, self.mixed, 'a.example'),
                                   (BOB, self.mixed, 'b.example'), (ALICE, self.partly_gone, 'deleted.example'),
                                   (RITA, self.bobs, 'b.example'), (BOB, self.gone, 'deleted.example')):
            before = self.store.websites(job)
            self.assertRefused(self.call('remove_site', user, id=job.id, website=website), 'scheduleStatus')
            self.assertEqual(before, self.store.websites(job))

    def test_administrator_clears_a_schedule_that_holds_a_deleted_website(self):
        self.assertEqual(1, self.call('remove_site', ADMIN, id=self.partly_gone.id,
                                      website='deleted.example')['status'])
        # With only her own website left, the schedule is hers to manage again.
        self.assertEqual([self.alices.id, self.partly_gone.id], self.listed(ALICE))


class NewScheduleTests(ScheduleTestCase):
    def submit(self, user, websites, **changes):
        body = dict(backupDestinations='local', backupFreq='Daily', backupRetention=7, websiteData=True,
                    websiteDatabases=True, websitesToBeBacked=websites)
        body.update(changes)
        for key in [key for key, value in body.items() if value is KeyError]:
            del body[key]
        before = list(self.store.jobs)
        answer = self.call('submit_backup_schedule', user, **body)
        made = [job for job in self.store.jobs if job not in before]
        return answer, made

    def test_user_schedules_own_websites(self):
        answer, made = self.submit(ALICE, ['a.example', 'a2.example'], backupFreq='Weekly')
        self.assertEqual({'status': 1, 'error_message': 'None'}, answer)
        job = made[0]
        self.assertEqual(['a.example', 'a2.example'], self.store.websites(job))
        self.assertEqual(('local', 'Weekly', 7, 1, 1, 0), (job.destination, job.frequency, job.retention,
                                                          job.websiteData, job.websiteDatabases,
                                                          job.websiteDataEmails))
        self.assertIn(job.id, self.listed(ALICE))
        self.assertNotIn(job.id, self.listed(BOB))

    def test_reseller_schedules_a_website_of_a_user_of_theirs(self):
        answer, made = self.submit(RITA, ['c.example'])
        self.assertEqual(1, answer['status'])
        self.assertEqual(['c.example'], self.store.websites(made[0]))
        # The user sees it too: it holds nothing but their website.
        self.assertIn(made[0].id, self.listed(CARL))

    def test_somebody_elses_or_unknown_website_makes_no_schedule(self):
        for websites in (['a.example'], ['b.example', 'a.example'], ['c.example'], ['deleted.example'],
                         ['b.example', 'never.example'], ['shop.a.example'], [], 'b.example', None,
                         [['b.example']], [{'domain': 'b.example'}], [None], {'b.example': 1}, [7]):
            answer, made = self.submit(BOB, websites)
            self.assertRefused(answer, 'scheduleStatus')
            self.assertEqual([], made, repr(websites))
        self.assertEqual(7, len(self.store.jobs))

    def test_user_of_a_reseller_schedules_only_own_websites(self):
        answer, made = self.submit(CARL, ['c.example', 'c2.example'])
        self.assertEqual(1, answer['status'])
        # Rita is Carl's reseller: her own websites are not his.
        for websites in (['r.example'], ['c.example', 'r.example'], ['c.example', 'a.example']):
            answer, made = self.submit(CARL, websites)
            self.assertRefused(answer, 'scheduleStatus')
            self.assertEqual([], made)

    def test_administrator_schedules_as_before(self):
        # Any websites, and none at all: websites are added to the schedule afterwards.
        for websites in (['a.example', 'b.example', 'c.example'], ['not-yet.example'], []):
            answer, made = self.submit(ADMIN, websites)
            self.assertEqual({'status': 1, 'error_message': 'None'}, answer)
            self.assertEqual(websites, self.store.websites(made[0]))

    def test_websites_are_a_list_of_names_for_everyone(self):
        for websites in ('a.example', None, [['a.example']], [7], {'a.example': 1}):
            answer, made = self.submit(ADMIN, websites)
            self.assertRefused(answer, 'scheduleStatus')
            self.assertEqual([], made)

    def test_destination_is_one_the_page_offers(self):
        for user, websites in ((ADMIN, ['a.example']), (ALICE, ['a.example'])):
            for destination in OFFERED:
                answer, made = self.submit(user, websites, backupDestinations=destination)
                self.assertEqual(1, answer['status'], destination)
                self.assertEqual(destination, made[0].destination)
            for destination in ('sftp:203.0.113.10', 'sftp:203.0.113.9 ', 'local\n', 'Local', '', 'sftp:',
                                'sftp:203.0.113.9||id', 's3:s3.amazonaws.com/', 's3:s3.amazonaws.com/OTHER',
                                '/home/a.example', None, 7, ['local'], {'local': 1}):
                answer, made = self.submit(user, websites, backupDestinations=destination)
                self.assertEqual(0, answer['status'], repr(destination))
                self.assertIn('destination', answer['error_message'])
                self.assertEqual([], made, repr(destination))

    def test_frequency_is_one_the_page_offers(self):
        for frequency in ('Hourly', 'daily', 'Daily ', '', None, 1, ['Daily'], {'Daily': 1}, 'Daily; id'):
            for user in (ADMIN, ALICE):
                answer, made = self.submit(user, ['a.example'], backupFreq=frequency)
                self.assertEqual(0, answer['status'], repr(frequency))
                self.assertIn('frequency', answer['error_message'])
                self.assertEqual([], made, repr(frequency))

    def test_retention_is_a_whole_number(self):
        for retention, stored in ((0, 0), (7, 7), ('30', 30), ('0', 0), (3650, 3650)):
            answer, made = self.submit(ALICE, ['a.example'], backupRetention=retention)
            self.assertEqual(1, answer['status'], repr(retention))
            self.assertIs(type(made[0].retention), int)
            self.assertEqual(stored, made[0].retention)
        for retention in ('7 days', '', ' 7', '-1', -1, 7.5, 7.0, True, False, None, [7], {'days': 7}, '1e3',
                          '7; id', '99999999999', 2147483648):
            for user in (ADMIN, ALICE):
                answer, made = self.submit(user, ['a.example'], backupRetention=retention)
                self.assertEqual(0, answer['status'], repr(retention))
                self.assertIn('retention', answer['error_message'])
                self.assertEqual([], made, repr(retention))

    def test_request_that_lacks_a_value_is_the_error_it_was(self):
        for key in ('backupDestinations', 'backupFreq', 'backupRetention', 'websitesToBeBacked'):
            answer, made = self.submit(ADMIN, ['a.example'], **{key: KeyError})
            self.assertEqual({'status': 0, 'error_message': repr(key)}, answer)
            self.assertEqual([], made)


if __name__ == '__main__':
    unittest.main()
