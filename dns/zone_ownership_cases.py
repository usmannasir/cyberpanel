"""The cases of test_zone_ownership.py, on the panel's own models in a database in memory.

Run by that file in a process of its own: the database is chosen before Django starts.
"""
import json
import os
import unittest
from unittest import mock

os.environ['DJANGO_SETTINGS_MODULE'] = 'CyberCP.settings'
from django.conf import settings
settings.DATABASES = {'default': {'ENGINE': 'django.db.backends.sqlite3', 'NAME': ':memory:'}}
settings.DATABASE_ROUTERS = []
import django
django.setup()

from django.db import connection
from django.http import HttpResponse

from dns.dnsManager import DNSManager
from dns.models import Domains, Records
from emailDelivery.emailDeliveryManager import EmailDeliveryManager
from loginSystem.models import ACL, Administrator
from manageServices.models import PDNSStatus, SlaveServers
from packages.models import Package
from plogical import zoneOwnership
from plogical.acl import ACLManager
from plogical.dnsUtilities import DNS
from websiteFunctions.models import ChildDomains, Websites, aliasDomains
from websiteFunctions.website import WebsiteManager

with connection.schema_editor() as editor:
    for model in (ACL, Administrator, Package, Websites, ChildDomains, aliasDomains, Domains, Records,
                  PDNSStatus, SlaveServers):
        editor.create_model(model)

ALLOWED = ('createNameServer', 'createDNSZone', 'deleteZone', 'addDeleteRecords', 'createWebsite',
           'modifyWebsite', 'deleteWebsite')


class Extractor:
    """The parts of a name as tldextract gives them, for the suffixes used here."""

    def __init__(self, cache_dir=None):
        pass

    def __call__(self, name):
        labels = name.split('.')
        known = [index for index in range(len(labels)) if '.'.join(labels[index:]) in ('test', 'co.test')]
        first = known[0]
        return mock.Mock(suffix='.'.join(labels[first:]), domain=labels[first - 1] if first else '',
                         subdomain='.'.join(labels[:max(first - 1, 0)]))


class Accounts(unittest.TestCase):
    """An administrator, a reseller with two customers, and a customer of the administrator."""

    def setUp(self):
        for model in (Records, Domains, aliasDomains, ChildDomains, Websites, Package, Administrator, ACL,
                      PDNSStatus, SlaveServers):
            model.objects.all()._raw_delete('default')
        chief = ACL.objects.create(name='admin', adminStatus=1, config=json.dumps({'adminStatus': 1}))
        user = ACL.objects.create(name='user', adminStatus=0,
                                  config=json.dumps(dict({'adminStatus': 0}, **{name: 1 for name in ALLOWED})))
        self.admin = self.account('chief', chief, 0)
        self.reseller = self.account('reseller', user, self.admin.pk)
        self.first = self.account('first', user, self.reseller.pk)
        self.second = self.account('second', user, self.reseller.pk)
        self.other = self.account('other', user, self.admin.pk)
        self.package = Package.objects.create(
            admin=self.admin, packageName='Default', diskSpace=1, bandwidth=1, emailAccounts=1, dataBases=1,
            ftpAccounts=1, allowedDomains=1)
        started = [mock.patch('tldextract.TLDExtract', Extractor),
                   mock.patch('plogical.dnsUtilities.ProcessUtilities.decideDistro', return_value='centos'),
                   mock.patch('plogical.dnsUtilities.DNS.cfTemplate'),
                   mock.patch('builtins.open', side_effect=self.opened)]
        self.real_open = open
        for patch in started:
            patch.start()
            self.addCleanup(patch.stop)

    def opened(self, name, *arguments, **options):
        if name == '/etc/cyberpanel/machineIP':
            return mock.mock_open(read_data='192.0.2.10\n')()
        return self.real_open(name, *arguments, **options)

    @staticmethod
    def account(name, acl, owner):
        row = Administrator(userName=name, password='x', email=name + '@panel.test', type=1, owner=owner, acl=acl)
        super(Administrator, row).save()
        return row

    def site(self, name, admin):
        return Websites.objects.create(admin=admin, package=self.package, domain=name, adminEmail='x@panel.test',
                                       phpSelection='PHP 8.3', ssl=0, externalApp='app')

    @staticmethod
    def zone(name, admin):
        return Domains.objects.create(name=name, admin=admin, type='MASTER')

    @staticmethod
    def rights(admin):
        return ACLManager.loadedACL(admin.pk)

    def check(self, name, admin, **options):
        return ACLManager.checkOwnershipZone(name, admin, self.rights(admin), **options)

    @staticmethod
    def call(method, admin, data):
        return json.loads(getattr(DNSManager(), method)(admin.pk, data).content)


class OwnershipCheckTests(Accounts):
    def test_owner_reseller_and_administrator_manage_a_zone(self):
        self.zone('first.test', self.first)
        self.assertEqual([1, 1, 1], [self.check('first.test', who) for who in (self.first, self.reseller, self.admin)])
        self.assertEqual([0, 0], [self.check('first.test', who) for who in (self.second, self.other)])

    def test_website_of_the_same_name_gives_no_right_to_a_zone(self):
        self.zone('kept.test', self.other)
        self.site('kept.test', self.first)
        self.assertEqual(0, self.check('kept.test', self.first))
        self.assertEqual(0, self.check('kept.test', self.reseller))
        self.assertEqual(1, self.check('kept.test', self.other))

    def test_child_domain_of_the_same_name_gives_no_right_to_a_zone(self):
        self.zone('kept.test', self.other)
        ChildDomains.objects.create(master=self.site('first.test', self.first), domain='kept.test', path='/x', ssl=0,
                                    phpSelection='PHP 8.3')
        self.assertEqual(0, self.check('kept.test', self.first))

    def test_zone_without_an_account_is_for_administrators(self):
        self.zone('nobody.test', None)
        self.site('nobody.test', self.first)
        self.assertEqual((0, 1), (self.check('nobody.test', self.first), self.check('nobody.test', self.admin)))

    def test_own_cloudflare_account_needs_the_website_or_the_zone(self):
        self.site('first.test', self.first)
        self.assertEqual(1, self.check('first.test', self.first, ownCloudFlare=True))
        self.zone('first.test', self.admin)
        self.assertEqual(1, self.check('first.test', self.first, ownCloudFlare=True))
        self.assertEqual(0, self.check('first.test', self.other, ownCloudFlare=True))

    def test_the_list_and_the_check_agree(self):
        for name, who in (('a.test', self.first), ('b.test', self.reseller), ('c.test', self.other),
                          ('d.test', self.admin)):
            self.zone(name, who)
        self.site('c.test', self.first)
        for who in (self.first, self.reseller, self.other, self.admin):
            listed = ACLManager.findAllDNSZones(self.rights(who), who.pk)
            self.assertEqual(sorted(listed), [name for name in ('a.test', 'b.test', 'c.test', 'd.test')
                                              if self.check(name, who) == 1])


class ZoneCreationTests(Accounts):
    def create(self, who, name):
        return self.call('zoneCreation', who, {'zoneDomain': name})

    def test_unused_name_makes_a_zone_of_the_caller(self):
        self.assertEqual(1, self.create(self.first, ' Fresh.Test ')['zoneCreation'])
        zone = Domains.objects.get(name='fresh.test')
        self.assertEqual(self.first, zone.admin)
        self.assertEqual(['ns1.fresh.test hostmaster.fresh.test 1 10800 3600 1209600 3600'],
                         [record.content for record in Records.objects.filter(domainOwner=zone, type='SOA')])

    def test_zone_for_the_callers_own_website_and_below_it(self):
        self.site('first.test', self.first)
        self.assertEqual(1, self.create(self.first, 'first.test')['zoneCreation'])
        self.assertEqual(1, self.create(self.first, 'office.first.test')['zoneCreation'])
        self.assertEqual(1, self.create(self.reseller, 'shop.first.test')['zoneCreation'])

    def test_existing_zone_is_refused(self):
        self.zone('taken.test', self.other)
        for who in (self.first, self.other, self.admin):
            self.assertEqual(0, self.create(who, 'taken.test')['zoneCreation'])
        self.assertEqual(1, Domains.objects.count())

    def test_name_of_another_accounts_site_is_refused(self):
        site = self.site('other.test', self.other)
        ChildDomains.objects.create(master=site, domain='addon.test', path='/x', ssl=0, phpSelection='PHP 8.3')
        aliasDomains.objects.create(master=site, aliasDomain='alias.test')
        for name in ('other.test', 'addon.test', 'alias.test', 'mail.other.test'):
            self.assertEqual(0, self.create(self.first, name)['zoneCreation'], name)
        self.assertEqual(0, Domains.objects.count())
        self.assertEqual(1, self.create(self.admin, 'other.test')['zoneCreation'])

    def test_name_above_or_below_another_accounts_zone_is_refused(self):
        self.zone('other.test', self.other)
        self.zone('deep.branch.test', self.other)
        for name in ('mail.other.test', 'branch.test'):
            self.assertEqual(0, self.create(self.first, name)['zoneCreation'], name)
            self.assertEqual(1, self.create(self.other, name)['zoneCreation'], name)

    def test_own_site_under_the_providers_domain_may_have_a_zone(self):
        self.zone('hosting.test', self.admin)
        self.site('first.hosting.test', self.first)
        self.assertEqual(1, self.create(self.first, 'first.hosting.test')['zoneCreation'])
        self.assertEqual(0, self.create(self.first, 'free.hosting.test')['zoneCreation'])

    def test_a_domain_ending_or_an_invalid_name_is_refused(self):
        for name in ('test', 'co.test', '', 'two words.test', 'line\nbreak.test', None, 7):
            self.assertEqual(0, self.create(self.first, name)['zoneCreation'], name)
        self.assertEqual(0, Domains.objects.count())

    def test_reverse_zones_stay_possible(self):
        self.assertEqual('2.0.192.in-addr.arpa', zoneOwnership.zone_name('2.0.192.in-addr.arpa.'))
        self.assertEqual('0/25.2.0.192.in-addr.arpa', zoneOwnership.zone_name('0/25.2.0.192.in-addr.arpa'))


class NameserverFormTests(Accounts):
    def create(self, who, name, first=None):
        return self.call('NSCreation', who, {
            'domainForNS': name, 'ns1': first or 'ns1.' + name, 'ns2': 'ns2.' + name,
            'firstNSIP': '192.0.2.1', 'secondNSIP': '192.0.2.2'})

    def test_own_existing_zone_gets_the_records(self):
        for who, name in ((self.reseller, 'reseller.test'), (self.first, 'first.test')):
            zone = self.zone(name, who)
            self.assertEqual(1, self.create(self.reseller, name)['NSCreation'])
            self.assertEqual([('ns1.' + name, '192.0.2.1'), ('ns2.' + name, '192.0.2.2')], sorted(
                (record.name, record.content) for record in Records.objects.filter(domainOwner=zone, type='A')
                if record.name.startswith('ns')))

    def test_missing_zone_is_made_for_the_caller(self):
        self.assertEqual(1, self.create(self.reseller, 'fresh.test')['NSCreation'])
        self.assertEqual(self.reseller, Domains.objects.get(name='fresh.test').admin)

    def test_zone_of_another_account_is_left_alone(self):
        self.zone('other.test', self.other)
        self.zone('chief.test', self.admin)
        for name in ('other.test', 'chief.test', 'sub.other.test'):
            self.assertEqual(0, self.create(self.reseller, name)['NSCreation'], name)
        self.assertEqual(0, Records.objects.count())
        self.assertEqual(2, Domains.objects.count())
        self.assertEqual(1, self.create(self.admin, 'other.test')['NSCreation'])

    def test_website_of_another_account_without_a_zone_is_left_alone(self):
        self.site('other.test', self.other)
        self.assertEqual(0, self.create(self.reseller, 'other.test')['NSCreation'])
        self.assertEqual(0, Domains.objects.count())

    def test_nameserver_names_lie_in_the_zone(self):
        self.zone('reseller.test', self.reseller)
        self.assertEqual(0, self.create(self.reseller, 'reseller.test', 'ns1.elsewhere.test')['NSCreation'])
        self.assertEqual(0, Records.objects.count())


class RecordNameTests(Accounts):
    def setUp(self):
        super().setUp()
        self.own = self.zone('first.test', self.first)

    def add(self, name, who=None, kind='A', **content):
        return self.call('addDNSRecord', who or self.first, dict(
            {'selectedZone': 'first.test', 'recordType': kind, 'recordName': name, 'ttl': 300,
             'recordContentA': '192.0.2.5'}, **content))

    def test_ordinary_names(self):
        for name in ('@', 'www', '*', '_dmarc', 'api.first.test', 'First.Test'):
            self.assertEqual(1, self.add(name)['status'], name)
        self.assertEqual(1, self.add('first.test', kind='NS', recordContentNS='ns1.first.test')['status'])
        self.assertEqual(1, self.add('first.test', kind='SOA', recordContentSOA='ns1 host 1 2 3 4 5')['status'])
        self.assertEqual({'first.test', 'www.first.test', '*.first.test', '_dmarc.first.test', 'api.first.test',
                          'First.Test'}, set(Records.objects.values_list('name', flat=True)))

    def test_name_outside_the_zone_is_refused(self):
        for name, kind in (('www.other.test', 'A'), ('notfirst.test', 'A'), ('other.test', 'NS'),
                           ('other.test', 'SOA')):
            answer = self.add(name, kind=kind, recordContentNS='ns1.first.test', recordContentSOA='ns1 host 1 2 3 4 5')
            self.assertEqual(0, answer['status'], name)
            self.assertIn('first.test', answer['error_message'])
        self.assertEqual(0, Records.objects.count())

    def test_record_is_not_renamed_out_of_the_zone(self):
        record = Records.objects.create(domainOwner=self.own, domain_id=self.own.pk, name='www.first.test', type='A',
                                        content='192.0.2.5', ttl=300, prio=0)
        change = {'selectedZone': 'first.test', 'id': record.pk, 'nameNow': 'www.other.test', 'ttlNow': None,
                  'priorityNow': None, 'contentNow': None}
        self.assertEqual(0, self.call('updateRecord', self.first, change)['status'])
        self.assertEqual(1, self.call('updateRecord', self.first, dict(change, nameNow='new.first.test'))['status'])
        self.assertEqual('new.first.test', Records.objects.get(pk=record.pk).name)

    def test_another_accounts_zone_is_refused_in_every_request(self):
        self.site('first.test', self.other)
        record = Records.objects.create(domainOwner=self.own, domain_id=self.own.pk, name='first.test', type='A',
                                        content='192.0.2.5', ttl=300, prio=0)
        self.assertNotEqual(1, self.add('www', who=self.other).get('status'))
        self.assertNotEqual(1, self.call('getCurrentRecordsForDomain', self.other, {
            'selectedZone': 'first.test', 'currentSelection': 'aRecord'}).get('fetchStatus'))
        self.assertNotEqual(1, self.call('updateRecord', self.other, {
            'selectedZone': 'first.test', 'id': record.pk, 'nameNow': None, 'ttlNow': 60, 'priorityNow': None,
            'contentNow': None}).get('status'))
        with mock.patch.object(ACLManager, 'loadError', return_value=HttpResponse('{}')):
            self.assertEqual({}, self.call('deleteDNSRecord', self.other, {'id': record.pk}))
            self.assertEqual({}, self.call('submitZoneDeletion', self.other, {'zoneDomain': 'first.test'}))
        self.assertEqual((1, 1), (Records.objects.count(), Domains.objects.count()))
        self.assertEqual(1, self.call('submitZoneDeletion', self.first, {'zoneDomain': 'first.test'})['delete_status'])


class ZoneDeletionTests(Accounts):
    def delete(self, who, name):
        with mock.patch.object(ACLManager, 'loadError', return_value=HttpResponse('{}')):
            return self.call('submitZoneDeletion', who, {'zoneDomain': name}).get('delete_status')

    def test_administrator_deletes_every_zone_the_page_lists(self):
        self.zone('first.test', self.first)
        self.zone('chief.test', self.admin)
        for name in ACLManager.findAllDNSZones(self.rights(self.admin), self.admin.pk):
            self.assertEqual(1, self.delete(self.admin, name), name)
        self.assertEqual(0, Domains.objects.count())

    def test_others_delete_their_own_and_their_users_zones_only(self):
        for name, who in (('first.test', self.first), ('second.test', self.second), ('other.test', self.other)):
            self.zone(name, who)
        self.assertEqual([None, None], [self.delete(self.first, name) for name in ('second.test', 'other.test')])
        self.assertEqual([1, 1], [self.delete(self.reseller, name) for name in ('first.test', 'second.test')])
        self.assertEqual(['other.test'], list(Domains.objects.values_list('name', flat=True)))

    def test_the_way_out_of_a_refused_name_is_named(self):
        self.assertIn('Delete Zone', ACLManager.siteNameError('other.test', self.rights(self.admin)))
        self.assertIn('Ask your administrator', ACLManager.siteNameError('other.test', self.rights(self.first)))


class MailServiceTests(Accounts):
    def test_its_records_go_only_into_a_zone_of_the_account(self):
        self.zone('first.test', self.first)
        manager = EmailDeliveryManager()
        records = {'success': True, 'data': {'records': [{'host': 'm._domainkey.first.test', 'type': 'TXT', 'value': 'k'}]}}
        with mock.patch.object(manager, '_accountApiCall', return_value=records), \
                mock.patch('emailDelivery.emailDeliveryManager.CyberMailDomain.objects.get'):
            for who, stored in ((self.other, 0), (self.first, 1)):
                account = mock.Mock(admin=who, email='x@panel.test')
                self.assertEqual(bool(stored), manager._autoConfigureDnsForDomain(account, 'first.test')['success'])
                self.assertEqual(stored, Records.objects.count())


class SiteTests(Accounts):
    def allowed(self, name, who, owner=None):
        return ACLManager.checkSiteName(name, who, self.rights(who), owner or who) == 1

    def test_name_without_a_zone_is_free(self):
        self.assertTrue(self.allowed('fresh.test', self.first))

    def test_own_zone_and_the_zones_of_own_customers(self):
        self.zone('first.test', self.first)
        self.zone('reseller.test', self.reseller)
        self.assertTrue(self.allowed('first.test', self.first))
        self.assertTrue(self.allowed('first.test', self.reseller, self.first))
        self.assertTrue(self.allowed('second.reseller.test', self.second))
        self.assertTrue(self.allowed('blog.first.test', self.reseller, self.second))

    def test_zone_of_an_unrelated_account(self):
        self.zone('other.test', self.other)
        self.zone('second.test', self.second)
        self.assertFalse(self.allowed('other.test', self.first))
        self.assertFalse(self.allowed('blog.other.test', self.first))
        self.assertFalse(self.allowed('blog.second.test', self.first))
        # A site of its own under that zone, set up by an administrator, may still grow.
        self.site('blog.other.test', self.first)
        self.assertTrue(self.allowed('img.blog.other.test', self.first))

    def test_administrator_is_told_about_a_customers_zone_of_that_name(self):
        self.zone('other.test', self.other)
        self.assertFalse(self.allowed('other.test', self.admin, self.first))
        self.assertFalse(self.allowed('other.test', self.admin, self.admin))
        self.assertTrue(self.allowed('other.test', self.admin, self.other))
        self.assertTrue(self.allowed('blog.other.test', self.admin, self.first))

    def test_zone_of_an_administrator_is_shared(self):
        self.zone('hosting.test', self.admin)
        self.assertTrue(self.allowed('hosting.test', self.first))
        self.assertTrue(self.allowed('new.hosting.test', self.first))

    def test_child_domain_is_judged_by_the_owner_of_its_website(self):
        self.site('first.test', self.first)
        self.zone('addon.test', self.first)
        self.assertEqual(1, ACLManager.checkSiteName('addon.test', self.admin, self.rights(self.admin),
                                                     masterDomain='first.test'))

    def test_requests_stop_before_anything_is_created(self):
        self.zone('other.test', self.other)
        self.site('first.test', self.first)
        base = {'domainName': 'other.test', 'phpSelection': 'PHP 8.3', 'package': 'Default', 'ssl': 1,
                'adminEmail': 'x@panel.test', 'websiteOwner': 'first', 'path': '', 'masterDomain': 'first.test',
                'aliasDomain': 'other.test', 'openBasedir': 1}
        with mock.patch('websiteFunctions.website.ProcessUtilities') as root, \
                mock.patch('websiteFunctions.website.apache_backend_entitlement_error', return_value=None), \
                mock.patch.object(ACLManager, 'CheckDomainBlackList', return_value=1):
            for method in ('submitWebsiteCreation', 'submitDomainCreation', 'submitAliasCreation'):
                answer = json.loads(getattr(WebsiteManager(), method)(self.first.pk, dict(base)).content)
                self.assertIn('belongs to another account', answer['error_message'], method)
            root.popenExecutioner.assert_not_called()
            root.outputExecutioner.assert_not_called()

    def test_deleting_a_website_leaves_the_zone_of_another_account(self):
        self.zone('chief.test', self.admin)
        self.zone('first.test', self.first)
        self.site('chief.test', self.first)
        self.site('first.test', self.first)
        commands = []
        with mock.patch('plogical.websiteDeletion.wait_for_deletion',
                        side_effect=lambda command, *rest: commands.append(command) or 'failed'):
            for who, name in ((self.first, 'chief.test'), (self.first, 'first.test'), (self.admin, 'chief.test')):
                WebsiteManager().submitWebsiteDeletion(who.pk, {'websiteName': name})
        self.assertEqual([True, False, False], [command.endswith(' --keep dns') for command in commands])

    def test_zones_go_along_when_a_website_gets_a_new_owner(self):
        site = self.site('first.test', self.first)
        ChildDomains.objects.create(master=site, domain='addon.test', path='/x', ssl=0, phpSelection='PHP 8.3')
        aliasDomains.objects.create(master=site, aliasDomain='alias.test')
        for name, who in (('first.test', self.first), ('addon.test', self.first), ('alias.test', self.first),
                          ('separate.test', self.first), ('other.test', self.other)):
            self.zone(name, who)
        ACLManager.moveSiteZones(site, self.first, self.second)
        self.assertEqual({'first.test': 'second', 'addon.test': 'second', 'alias.test': 'second',
                          'separate.test': 'first', 'other.test': 'other'},
                         dict(Domains.objects.values_list('name', 'admin__userName')))

    def test_new_zone_of_a_whole_domain_goes_to_its_website(self):
        self.site('other.test', self.other)
        DNS.dnsTemplate('blog.other.test', self.first)
        DNS.dnsTemplate('fresh.test', self.first)
        self.assertEqual({'other.test': 'other', 'fresh.test': 'first'},
                         dict(Domains.objects.values_list('name', 'admin__userName')))


class ExistingZonesTests(Accounts):
    def test_differing_zones_are_listed_and_assigned(self):
        self.zone('moved.test', self.other)
        self.site('moved.test', self.first)
        self.zone('fine.test', self.first)
        self.site('fine.test', self.first)
        self.assertEqual([('moved.test', 'other', 'first')], zoneOwnership.differing_zones())
        with mock.patch('builtins.print') as shown:
            self.assertEqual(0, zoneOwnership.main(['list']))
            shown.assert_called_once_with('moved.test: zone of other, website of first')
            self.assertEqual(1, zoneOwnership.main(['assign', 'moved.test', 'nobody']))
            self.assertEqual(0, zoneOwnership.main(['assign', 'moved.test', 'first']))
            self.assertEqual(2, zoneOwnership.main([]))
        self.assertEqual([], zoneOwnership.differing_zones())
        self.assertEqual(1, self.check('moved.test', self.first))


if __name__ == '__main__':
    unittest.main()
