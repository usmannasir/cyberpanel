#!/usr/local/CyberCP/bin/python
import os, sys

sys.path.append('/usr/local/CyberCP')
import django

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "CyberCP.settings")
try:
    django.setup()
except:
    pass
from plogical import CyberCPLogFileWriter as logging
import subprocess
import shlex

DNS_TABLES_ERROR = None
try:
    from dns.models import Domains, Records, Comments, Cryptokeys, Domainmetadata
    from manageServices.models import PDNSStatus, SlaveServers
except BaseException as error:
    # Said in the log, not hidden: without these tables no DNS zone can be
    # read or removed in this program, and a website's deletion stops there.
    DNS_TABLES_ERROR = '%s: %s' % (type(error).__name__, error)
    try:
        logging.CyberCPLogFileWriter.writeToFile(
            'The DNS tables could not be loaded in this program (%s). [dnsUtilities]' % DNS_TABLES_ERROR)
    except BaseException:
        pass

import CloudFlare
from plogical.processUtilities import ProcessUtilities


class DNS:
    nsd_base = "/etc/nsd/nsd.conf"
    zones_base_dir = "/usr/local/lsws/conf/zones/"
    create_zone_dir = "/usr/local/lsws/conf/zones"
    defaultNameServersPath = '/home/cyberpanel/defaultNameservers'
    CFPath = '/home/cyberpanel/CloudFlare'

    @staticmethod
    def incrementSOASerial(zone):
        """Increment the serial on every SOA record for a primary zone."""
        if not zone or zone.type != 'MASTER':
            return False

        updated = False
        for soa_record in Records.objects.filter(domainOwner=zone, type='SOA'):
            try:
                soa_content = soa_record.content.split()
                soa_content[2] = str(int(soa_content[2]) + 1)
                soa_record.content = ' '.join(soa_content)
                soa_record.save(update_fields=['content'])
                updated = True
            except (AttributeError, IndexError, TypeError, ValueError) as error:
                logging.CyberCPLogFileWriter.writeToFile(
                    'Unable to increment SOA serial for zone %s: %s' % (zone.name, str(error))
                )
        return updated

    ## DNS Functions

    def loadCFKeys(self):
        from plogical.panelUserNames import existing_file_for_user
        cfFile = existing_file_for_user(DNS.CFPath, self.admin)

        if cfFile is not None:
            data = open(cfFile, 'r').readlines()
            self.email = data[0].rstrip('\n')
            self.key = data[1].rstrip('\n')
            self.status = data[2].rstrip('\n')
            return 1
        else:
            #logging.CyberCPLogFileWriter.writeToFile('User %s does not have CloudFlare configured.' % (self.admin.userName))
            return 0

    def cfTemplate(self, zoneDomain, admin, enableCheck=None):
        try:
            self.admin = admin
            if not self.loadCFKeys():
                return 0, 'Cloudflare credentials not configured.'
            if enableCheck is not None and self.status != 'Enable':
                return 0, 'Sync not enabled.'

            cf = CloudFlare.CloudFlare(email=self.email, token=self.key)
            zones = cf.zones.get(params={'name': zoneDomain, 'per_page': 50})
            if zones:
                zone = sorted(zones, key=lambda item: item['name'])[0]['id']
            else:
                zone = cf.zones.post(data={'jump_start': False, 'name': zoneDomain})['id']

            domain = Domains.objects.get(name=zoneDomain)
            for record in Records.objects.filter(domain_id=domain.id):
                DNS.createDNSRecordCloudFlare(cf, zone, record.name, record.type,
                                              record.content, record.prio, record.ttl)
            return 1, None
        except Exception as error:
            # A failed lookup/update must not turn into an attempt to recreate
            # the zone or a successful sync response.
            logging.CyberCPLogFileWriter.writeToFile(str(error) + '. [cfTemplate]')
            return 0, str(error)

    @staticmethod
    def dnsTemplate(domain, admin):
        try:

            ipFile = "/etc/cyberpanel/machineIP"
            f = open(ipFile)
            ipData = f.read()
            ipAddress = ipData.split('\n', 1)[0]


            import tldextract

            no_cache_extract = tldextract.TLDExtract(cache_dir=None)

            extractDomain = no_cache_extract(domain)
            topLevelDomain = extractDomain.domain + '.' + extractDomain.suffix
            subDomain = extractDomain.subdomain

            from plogical.zoneOwnership import account_for_new_zone
            zoneAdmin = account_for_new_zone(topLevelDomain, admin)

            if len(subDomain) == 0:
                if Domains.objects.filter(name=topLevelDomain).count() == 0:
                    try:
                        pdns = PDNSStatus.objects.get(pk=1)
                        if pdns.type == 'MASTER':
                            zone = Domains(admin=zoneAdmin, name=topLevelDomain, type="MASTER")
                            zone.save()

                            for items in SlaveServers.objects.all():
                                record = Records(domainOwner=zone,
                                                 domain_id=zone.id,
                                                 name=topLevelDomain,
                                                 type="NS",
                                                 content=items.slaveServer,
                                                 ttl=3600,
                                                 prio=0,
                                                 disabled=0,
                                                 auth=1)
                                record.save()
                        else:
                            zone = Domains(admin=zoneAdmin, name=topLevelDomain, type="NATIVE")
                    except:
                        zone = Domains(admin=zoneAdmin, name=topLevelDomain, type="NATIVE")

                    zone.save()

                    if zone.type == 'NATIVE':

                        if os.path.exists(DNS.defaultNameServersPath):
                            defaultNS = open(DNS.defaultNameServersPath, 'r').readlines()

                            for items in defaultNS:
                                if len(items) > 5:
                                    record = Records(domainOwner=zone,
                                                     domain_id=zone.id,
                                                     name=topLevelDomain,
                                                     type="NS",
                                                     content=items.rstrip('\n'),
                                                     ttl=3600,
                                                     prio=0,
                                                     disabled=0,
                                                     auth=1)
                                    record.save()
                        else:
                            record = Records(domainOwner=zone,
                                             domain_id=zone.id,
                                             name=topLevelDomain,
                                             type="NS",
                                             content='ns1.%s' % (topLevelDomain),
                                             ttl=3600,
                                             prio=0,
                                             disabled=0,
                                             auth=1)
                            record.save()

                            record = Records(domainOwner=zone,
                                             domain_id=zone.id,
                                             name=topLevelDomain,
                                             type="NS",
                                             content='ns2.%s' % (topLevelDomain),
                                             ttl=3600,
                                             prio=0,
                                             disabled=0,
                                             auth=1)
                            record.save()

                    content = "ns1." + topLevelDomain + " hostmaster." + topLevelDomain + " 1 10800 3600 1209600 3600"

                    # soaRecord = Records(domainOwner=zone,
                    #                     domain_id=zone.id,
                    #                     name=topLevelDomain,
                    #                     type="SOA",
                    #                     content=content,
                    #                     ttl=3600,
                    #                     prio=0,
                    #                     disabled=0,
                    #                     auth=1)
                    # soaRecord.save()

                    DNS.createDNSRecord(zone, topLevelDomain, "SOA", content, 0, 3600)

                    ## Main A record.

                    # record = Records(domainOwner=zone,
                    #                  domain_id=zone.id,
                    #                  name=topLevelDomain,
                    #                  type="A",
                    #                  content=ipAddress,
                    #                  ttl=3600,
                    #                  prio=0,
                    #                  disabled=0,
                    #                  auth=1)
                    # record.save()

                    DNS.createDNSRecord(zone, topLevelDomain, "A", ipAddress, 0, 3600)

                    # CNAME Records.

                    cNameValue = "www." + topLevelDomain

                    # record = Records(domainOwner=zone,
                    #                  domain_id=zone.id,
                    #                  name=cNameValue,
                    #                  type="CNAME",
                    #                  content=topLevelDomain,
                    #                  ttl=3600,
                    #                  prio=0,
                    #                  disabled=0,
                    #                  auth=1)
                    # record.save()

                    DNS.createDNSRecord(zone, cNameValue, "CNAME", topLevelDomain, 0, 3600)

                    cNameValue = "ftp." + topLevelDomain

                    # record = Records(domainOwner=zone,
                    #                  domain_id=zone.id,
                    #                  name=cNameValue,
                    #                  type="CNAME",
                    #                  content=topLevelDomain,
                    #                  ttl=3600,
                    #                  prio=0,
                    #                  disabled=0,
                    #                  auth=1)
                    # record.save()

                    DNS.createDNSRecord(zone, cNameValue, "CNAME", topLevelDomain, 0, 3600)

                    ## MX Record.

                    mxValue = topLevelDomain

                    # record = Records(domainOwner=zone,
                    #                  domain_id=zone.id,
                    #                  name=topLevelDomain,
                    #                  type="MX",
                    #                  content=mxValue,
                    #                  ttl=3600,
                    #                  prio="10",
                    #                  disabled=0,
                    #                  auth=1)
                    # record.save()

                    DNS.createDNSRecord(zone, topLevelDomain, "MX", mxValue, 10, 3600)

                    # record = Records(domainOwner=zone,
                    #                  domain_id=zone.id,
                    #                  name=mxValue,
                    #                  type="A",
                    #                  content=ipAddress,
                    #                  ttl=3600,
                    #                  prio=0,
                    #                  disabled=0,
                    #                  auth=1)
                    # record.save()

                    DNS.createDNSRecord(zone, mxValue, "A", ipAddress, 0, 3600)

                    ## TXT Records for mail

                    # record = Records(domainOwner=zone,
                    #                  domain_id=zone.id,
                    #                  name=topLevelDomain,
                    #                  type="TXT",
                    #                  content="v=spf1 a mx ip4:" + ipAddress + " ~all",
                    #                  ttl=3600,
                    #                  prio=0,
                    #                  disabled=0,
                    #                  auth=1)
                    # record.save()

                    DNS.createDNSRecord(zone, topLevelDomain, "TXT", "v=spf1 a mx ip4:" + ipAddress + " ~all", 0, 3600)

                    # record = Records(domainOwner=zone,
                    #                  domain_id=zone.id,
                    #                  name="_dmarc." + topLevelDomain,
                    #                  type="TXT",
                    #                  content="v=DMARC1; p=none",
                    #                  ttl=3600,
                    #                  prio=0,
                    #                  disabled=0,
                    #                  auth=1)
                    # record.save()

                    DNS.createDNSRecord(zone, "_dmarc." + topLevelDomain, "TXT", "v=DMARC1; p=none;", 0, 3600)

                    # record = Records(domainOwner=zone,
                    #                  domain_id=zone.id,
                    #                  name="_domainkey." + topLevelDomain,
                    #                  type="TXT",
                    #                  content="t=y; o=~;",
                    #                  ttl=3600,
                    #                  prio=0,
                    #                  disabled=0,
                    #                  auth=1)
                    # record.save()

                    DNS.createDNSRecord(zone, "_domainkey." + topLevelDomain, "TXT", "t=y; o=~;", 0, 3600)
            else:
                if Domains.objects.filter(name=topLevelDomain).count() == 0:
                    try:
                        pdns = PDNSStatus.objects.get(pk=1)
                        if pdns.type == 'MASTER':
                            zone = Domains(admin=zoneAdmin, name=topLevelDomain, type="MASTER")
                        else:
                            zone = Domains(admin=zoneAdmin, name=topLevelDomain, type="NATIVE")
                    except:
                        zone = Domains(admin=zoneAdmin, name=topLevelDomain, type="NATIVE")

                    zone.save()

                    content = "ns1." + topLevelDomain + " hostmaster." + topLevelDomain + " 1 10800 3600 1209600 3600"

                    # soaRecord = Records(domainOwner=zone,
                    #                     domain_id=zone.id,
                    #                     name=topLevelDomain,
                    #                     type="SOA",
                    #                     content=content,
                    #                     ttl=3600,
                    #                     prio=0,
                    #                     disabled=0,
                    #                     auth=1)
                    # soaRecord.save()

                    DNS.createDNSRecord(zone, topLevelDomain, "SOA", content, 0, 3600)

                    ## Main A record.

                    # record = Records(domainOwner=zone,
                    #                  domain_id=zone.id,
                    #                  name=topLevelDomain,
                    #                  type="A",
                    #                  content=ipAddress,
                    #                  ttl=3600,
                    #                  prio=0,
                    #                  disabled=0,
                    #                  auth=1)
                    # record.save()

                    DNS.createDNSRecord(zone, topLevelDomain, "A", ipAddress, 0, 3600)

                    # CNAME Records.

                    cNameValue = "www." + topLevelDomain

                    # record = Records(domainOwner=zone,
                    #                  domain_id=zone.id,
                    #                  name=cNameValue,
                    #                  type="CNAME",
                    #                  content=topLevelDomain,
                    #                  ttl=3600,
                    #                  prio=0,
                    #                  disabled=0,
                    #                  auth=1)
                    # record.save()

                    DNS.createDNSRecord(zone, cNameValue, "CNAME", topLevelDomain, 0, 3600)

                    cNameValue = "ftp." + topLevelDomain

                    # record = Records(domainOwner=zone,
                    #                  domain_id=zone.id,
                    #                  name=cNameValue,
                    #                  type="CNAME",
                    #                  content=topLevelDomain,
                    #                  ttl=3600,
                    #                  prio=0,
                    #                  disabled=0,
                    #                  auth=1)
                    # record.save()

                    DNS.createDNSRecord(zone, cNameValue, "CNAME", topLevelDomain, 0, 3600)

                    ## MX Record.

                    mxValue = topLevelDomain

                    # record = Records(domainOwner=zone,
                    #                  domain_id=zone.id,
                    #                  name=topLevelDomain,
                    #                  type="MX",
                    #                  content=mxValue,
                    #                  ttl=3600,
                    #                  prio="10",
                    #                  disabled=0,
                    #                  auth=1)
                    # record.save()

                    DNS.createDNSRecord(zone, mxValue, "MX", mxValue, 10, 3600)

                    # record = Records(domainOwner=zone,
                    #                  domain_id=zone.id,
                    #                  name=mxValue,
                    #                  type="A",
                    #                  content=ipAddress,
                    #                  ttl=3600,
                    #                  prio=0,
                    #                  disabled=0,
                    #                  auth=1)
                    # record.save()

                    DNS.createDNSRecord(zone, mxValue, "A", ipAddress, 0, 3600)

                    ## TXT Records for mail

                    # record = Records(domainOwner=zone,
                    #                  domain_id=zone.id,
                    #                  name=topLevelDomain,
                    #                  type="TXT",
                    #                  content="v=spf1 a mx ip4:" + ipAddress + " ~all",
                    #                  ttl=3600,
                    #                  prio=0,
                    #                  disabled=0,
                    #                  auth=1)
                    # record.save()

                    DNS.createDNSRecord(zone, topLevelDomain, "TXT", "v=spf1 a mx ip4:" + ipAddress + " ~all", 0, 3600)

                    # record = Records(domainOwner=zone,
                    #                  domain_id=zone.id,
                    #                  name="_dmarc." + topLevelDomain,
                    #                  type="TXT",
                    #                  content="v=DMARC1; p=none",
                    #                  ttl=3600,
                    #                  prio=0,
                    #                  disabled=0,
                    #                  auth=1)
                    # record.save()

                    DNS.createDNSRecord(zone, "_dmarc." + topLevelDomain, "TXT", "v=DMARC1; p=none;", 0, 3600)

                    # record = Records(domainOwner=zone,
                    #                  domain_id=zone.id,
                    #                  name="_domainkey." + topLevelDomain,
                    #                  type="TXT",
                    #                  content="t=y; o=~;",
                    #                  ttl=3600,
                    #                  prio=0,
                    #                  disabled=0,
                    #                  auth=1)
                    # record.save()

                    DNS.createDNSRecord(zone, "_domainkey." + topLevelDomain, "TXT", "t=y; o=~;", 0, 3600)

                ## Creating sub-domain level record.

                zone = Domains.objects.get(name=topLevelDomain)

                actualSubDomain = subDomain + "." + topLevelDomain

                ## Main A record.

                DNS.createDNSRecord(zone, actualSubDomain, "A", ipAddress, 0, 3600)

                ## Mail Record

                if ('mail.%s' % (actualSubDomain)).find('mail.mail') == -1:
                    DNS.createDNSRecord(zone, 'mail.' + actualSubDomain, "A", ipAddress, 0, 3600)

                # CNAME Records.

                cNameValue = "www." + actualSubDomain

                DNS.createDNSRecord(zone, cNameValue, "CNAME", actualSubDomain, 0, 3600)

                ## MX Records

                mxValue = actualSubDomain

                # record = Records(domainOwner=zone,
                #                  domain_id=zone.id,
                #                  name=actualSubDomain,
                #                  type="MX",
                #                  content=mxValue,
                #                  ttl=3600,
                #                  prio="10",
                #                  disabled=0,
                #                  auth=1)
                # record.save()

                DNS.createDNSRecord(zone, actualSubDomain, "MX", mxValue, 10, 3600)

                ## TXT Records

                # record = Records(domainOwner=zone,
                #                  domain_id=zone.id,
                #                  name=actualSubDomain,
                #                  type="TXT",
                #                  content="v=spf1 a mx ip4:" + ipAddress + " ~all",
                #                  ttl=3600,
                #                  prio=0,
                #                  disabled=0,
                #                  auth=1)
                # record.save()

                DNS.createDNSRecord(zone, actualSubDomain, "TXT", "v=spf1 a mx ip4:" + ipAddress + " ~all", 0, 3600)

                # record = Records(domainOwner=zone,
                #                  domain_id=zone.id,
                #                  name="_dmarc." + actualSubDomain,
                #                  type="TXT",
                #                  content="v=DMARC1; p=none",
                #                  ttl=3600,
                #                  prio=0,
                #                  disabled=0,
                #                  auth=1)
                # record.save()

                DNS.createDNSRecord(zone, "_dmarc." + actualSubDomain, "TXT", "v=DMARC1; p=none;", 0, 3600)

                # record = Records(domainOwner=zone,
                #                  domain_id=zone.id,
                #                  name="_domainkey." + actualSubDomain,
                #                  type="TXT",
                #                  content="t=y; o=~;",
                #                  ttl=3600,
                #                  prio=0,
                #                  disabled=0,
                #                  auth=1)
                # record.save()

                DNS.createDNSRecord(zone, "_domainkey." + actualSubDomain, "TXT", "t=y; o=~;", 0, 3600)

            if ProcessUtilities.decideDistro() == ProcessUtilities.ubuntu or ProcessUtilities.decideDistro() == ProcessUtilities.ubuntu20:
                command = 'sudo systemctl restart pdns'
                ProcessUtilities.executioner(command)

            dns = DNS()
            dns.cfTemplate(domain, admin)

        except BaseException as msg:
            logging.CyberCPLogFileWriter.writeToFile(
                "We had errors while creating DNS records for: " + domain + ". Error message: " + str(msg))

    @staticmethod
    def readDKIMPublicFile(path):
        """The text of the public half of a DKIM key.

        On AlmaLinux, Rocky Linux and CloudLinux the keys folder is closed to
        the panel's own account (root:opendkim, 750), so a page of the panel
        cannot read the file itself: there it is read with privilege.
        """
        try:
            with open(path) as handle:
                return handle.read()
        except PermissionError:
            if os.geteuid() == 0:
                raise
        return ProcessUtilities.outputExecutioner('cat ' + shlex.quote(path))

    @staticmethod
    def createDKIMRecords(domain):
        try:

            import tldextract

            no_cache_extract = tldextract.TLDExtract(cache_dir=None)

            extractDomain = no_cache_extract(domain)
            topLevelDomain = extractDomain.domain + '.' + extractDomain.suffix
            subDomain = extractDomain.subdomain

            zone = Domains.objects.get(name=topLevelDomain)

            if '/' in topLevelDomain or topLevelDomain.startswith('.'):
                raise ValueError('Not a domain name: %s' % topLevelDomain)
            path = "/etc/opendkim/keys/" + topLevelDomain + "/default.txt"
            output = DNS.readDKIMPublicFile(path)
            from plogical.dkimPublicKey import parse_dkim_public_key
            publicKey = '"' + parse_dkim_public_key(output) + '"'

            if Records.objects.filter(domainOwner=zone, name="default._domainkey." + topLevelDomain).count() == 0:

                record = Records(domainOwner=zone,
                                 domain_id=zone.id,
                                 name="default._domainkey." + topLevelDomain,
                                 type="TXT",
                                 content=publicKey,
                                 ttl=3600,
                                 prio=0,
                                 disabled=0,
                                 auth=1)
                record.save()
            #### in else we need to update record if new key found
            else:
                Records.objects.filter(domainOwner=zone, name="default._domainkey." + topLevelDomain).update(content=publicKey)


            if len(subDomain) > 0:
                if Records.objects.filter(domainOwner=zone, name="default._domainkey." + domain).count() == 0:
                    record = Records(domainOwner=zone,
                                     domain_id=zone.id,
                                     name="default._domainkey." + domain,
                                     type="TXT",
                                     content=publicKey,
                                     ttl=3600,
                                     prio=0,
                                     disabled=0,
                                     auth=1)
                    record.save()
                #### in else we need to update record of new key found
                else:
                    Records.objects.filter(domainOwner=zone, name="default._domainkey." + domain).update(content=publicKey)

            if ProcessUtilities.decideDistro() == ProcessUtilities.ubuntu or ProcessUtilities.decideDistro() == ProcessUtilities.ubuntu20:
                command = ' systemctl restart pdns'
                ProcessUtilities.executioner(command)

            ## Add record to CF If sync enabled

            dns = DNS()
            dns.admin = zone.admin
            if dns.loadCFKeys():
                cf = CloudFlare.CloudFlare(email=dns.email, token=dns.key)

                if dns.status == 'Enable':
                    try:
                        params = {'name': domain, 'per_page': 50}
                        zones = cf.zones.get(params=params)

                        for zone in sorted(zones, key=lambda v: v['name']):
                            zone = zone['id']

                            DNS.createDNSRecordCloudFlare(cf, zone, "default._domainkey." + topLevelDomain, 'TXT',
                                                          publicKey, 0,
                                                          3600)


                    except CloudFlare.exceptions.CloudFlareAPIError as e:
                        logging.CyberCPLogFileWriter.writeToFile(str(e))
                        return 0
                    except Exception as e:
                        logging.CyberCPLogFileWriter.writeToFile(str(e))
                        return 0

            return 1

        except BaseException as msg:
            logging.CyberCPLogFileWriter.writeToFile(
                "We had errors while creating DKIM record for: " + domain + ". Error message: " + str(msg))
            return 0

    @staticmethod
    def getZoneObject(virtualHostName):
        try:
            return Domains.objects.get(name=virtualHostName)
        except:
            return 0

    @staticmethod
    def _cloudflareContent(record_type, value):
        if record_type == 'TXT' and value.startswith('"'):
            # PowerDNS/OpenDKIM can store one TXT value as quoted chunks.
            # Cloudflare returns that same value as a single unquoted string.
            return ''.join(shlex.split(value))
        if record_type in ('CNAME', 'MX', 'NS', 'PTR'):
            return value.rstrip('.').lower()
        return value

    @staticmethod
    def createDNSRecordCloudFlare(cf, zone, name, type, value, priority, ttl):
        # Cloudflare owns its SOA; it cannot be copied from PowerDNS.
        if type == 'SOA':
            return
        name = name.rstrip('.').lower()
        value = DNS._cloudflareContent(type, value)
        dns_record = {'name': name, 'type': type, 'content': value}
        if ttl > 0:
            dns_record['ttl'] = ttl
        if type == 'MX':
            dns_record['priority'] = priority

        records = []
        page = 1
        while True:
            batch = cf.zones.dns_records.get(zone, params={
                'name': name, 'type': type, 'page': page, 'per_page': 100,
            })
            records.extend(record for record in batch
                           if record['name'].rstrip('.').lower() == name
                           and record['type'] == type)
            if len(batch) < 100:
                break
            page += 1

        # These names represent one policy/key. Never add a second value or
        # choose arbitrarily between existing policies managed outside the panel.
        labels = name.split('.')
        single_policy = type == 'TXT' and (
            labels[0] == '_dmarc' or (len(labels) > 2 and labels[1] == '_domainkey'))
        if single_policy and len(records) > 1:
            raise ValueError('Multiple Cloudflare TXT records for %s; reconcile '
                             'the existing mail policy/key records before syncing.' % name)

        matching = [record for record in records
                    if DNS._cloudflareContent(type, record['content']) == value
                    and (type != 'MX' or record.get('priority') == priority)]
        target = records[0] if single_policy and records else (matching[0] if matching else None)
        if target is None:
            return cf.zones.dns_records.post(zone, data=dns_record)

        # PATCH only managed fields, preserving proxy status, comments and tags.
        changes = {}
        if DNS._cloudflareContent(type, target['content']) != value:
            changes['content'] = value
        if ttl > 0 and not target.get('proxied') and target.get('ttl') != ttl:
            changes['ttl'] = ttl
        if changes:
            return cf.zones.dns_records.patch(zone, target['id'], data=changes)
        return target

    @staticmethod
    def createDNSRecord(zone, name, type, value, priority, ttl):
        try:

            if Records.objects.filter(name=name, type=type, content=value).count() > 0:
                return

            DNS.incrementSOASerial(zone)


            if type == 'NS':
                if Records.objects.filter(name=name, type=type, content=value).count() == 0:
                    record = Records(domainOwner=zone,
                                     domain_id=zone.id,
                                     name=name,
                                     type=type,
                                     content=value,
                                     ttl=ttl,
                                     prio=priority,
                                     disabled=0,
                                     auth=1)
                    record.save()

                    if ProcessUtilities.decideDistro() == ProcessUtilities.ubuntu or ProcessUtilities.decideDistro() == ProcessUtilities.ubuntu20:
                        command = 'ls -la /etc/systemd/system/multi-user.target.wants/pdns.service'
                        result = ProcessUtilities.outputExecutioner(command)

                        if result.find('No such file') == -1:
                            command = 'sudo systemctl restart pdns'
                            ProcessUtilities.executioner(command)

                return

            if type == 'SOA':
                if Records.objects.filter(name=name, type=type, content=value).count() == 0:
                    record = Records(domainOwner=zone,
                                     domain_id=zone.id,
                                     name=name,
                                     type=type,
                                     content=value,
                                     ttl=ttl,
                                     prio=priority,
                                     disabled=0,
                                     auth=1)
                    record.save()

                    if ProcessUtilities.decideDistro() == ProcessUtilities.ubuntu or ProcessUtilities.decideDistro() == ProcessUtilities.ubuntu20:
                        command = 'ls -la /etc/systemd/system/multi-user.target.wants/pdns.service'
                        result = ProcessUtilities.outputExecutioner(command)

                        if result.find('No such file') == -1:
                            command = 'sudo systemctl restart pdns'
                            ProcessUtilities.executioner(command)

                return

            if type == 'TXT':
                if Records.objects.filter(name=name, type=type, content=value).count() == 0:
                    record = Records(domainOwner=zone,
                                     domain_id=zone.id,
                                     name=name,
                                     type=type,
                                     content=value,
                                     ttl=ttl,
                                     prio=priority,
                                     disabled=0,
                                     auth=1)
                    record.save()

                    if ProcessUtilities.decideDistro() == ProcessUtilities.ubuntu or ProcessUtilities.decideDistro() == ProcessUtilities.ubuntu20:
                        command = 'ls -la /etc/systemd/system/multi-user.target.wants/pdns.service'
                        result = ProcessUtilities.outputExecutioner(command)

                        if result.find('No such file') == -1:
                            command = 'sudo systemctl restart pdns'
                            ProcessUtilities.executioner(command)
                return

            if type == 'MX':
                record = Records(domainOwner=zone,
                                 domain_id=zone.id,
                                 name=name,
                                 type=type,
                                 content=value,
                                 ttl=ttl,
                                 prio=str(priority),
                                 disabled=0,
                                 auth=1)
                record.save()

                if ProcessUtilities.decideDistro() == ProcessUtilities.ubuntu or ProcessUtilities.decideDistro() == ProcessUtilities.ubuntu20:
                    command = 'ls -la /etc/systemd/system/multi-user.target.wants/pdns.service'
                    result = ProcessUtilities.outputExecutioner(command)

                    if result.find('No such file') == -1:
                        command = 'sudo systemctl restart pdns'
                        ProcessUtilities.executioner(command)
                return

            if Records.objects.filter(name=name, type=type).count() == 0:
                record = Records(domainOwner=zone,
                                 domain_id=zone.id,
                                 name=name,
                                 type=type,
                                 content=value,
                                 ttl=ttl,
                                 prio=priority,
                                 disabled=0,
                                 auth=1)
                record.save()
                if ProcessUtilities.decideDistro() == ProcessUtilities.ubuntu or ProcessUtilities.decideDistro() == ProcessUtilities.ubuntu20:

                    command = 'ls -la /etc/systemd/system/multi-user.target.wants/pdns.service'
                    result = ProcessUtilities.outputExecutioner(command)

                    if result.find('No such file') == -1:
                        command = 'sudo systemctl restart pdns'
                        ProcessUtilities.executioner(command)

            ## Add Record to CF if SYNC Enabled

            try:

                dns = DNS()
                dns.admin = zone.admin
                dns.loadCFKeys()

                cf = CloudFlare.CloudFlare(email=dns.email, token=dns.key)

                if dns.status == 'Enable':
                    try:
                        params = {'name': zone.name, 'per_page': 50}
                        zones = cf.zones.get(params=params)

                        for zone in sorted(zones, key=lambda v: v['name']):
                            zone = zone['id']

                            DNS.createDNSRecordCloudFlare(cf, zone, name, type, value, priority, ttl)

                    except CloudFlare.exceptions.CloudFlareAPIError as e:
                        logging.CyberCPLogFileWriter.writeToFile(str(e))
                    except Exception as e:
                        logging.CyberCPLogFileWriter.writeToFile(str(e))
            except:
                pass

        except BaseException as msg:
            logging.CyberCPLogFileWriter.writeToFile(str(msg) + " [createDNSRecord]")

    @staticmethod
    def deleteDNSZone(virtualHostName):
        if 'Domains' not in globals():
            logging.CyberCPLogFileWriter.writeToFile(
                'The DNS zone of %s was not removed: the DNS tables could not be loaded in this program (%s). '
                'Another Python package named "dns" may stand in for the panel\'s own. [deleteDNSZone]'
                % (virtualHostName, globals().get('DNS_TABLES_ERROR')))
            return 0
        from django.db import transaction
        try:
            with transaction.atomic():
                delZone = Domains.objects.select_for_update().get(name=virtualHostName)
                # PowerDNS tables use integer domain_id columns, not Django
                # foreign keys. Delete their rows explicitly before the zone.
                for model in (Records, Comments, Cryptokeys, Domainmetadata):
                    model.objects.filter(domain_id=delZone.pk).delete()
                delZone.delete()
            return 1
        except Domains.DoesNotExist:
            return 1  # Already removed: a partial website deletion may be retried.
        except Exception as error:
            logging.CyberCPLogFileWriter.writeToFile(
                '%s [deleteDNSZone: %s]' % (error, virtualHostName))
            return 0

    @staticmethod
    def zoneExists(virtualHostName):
        """Whether a zone of exactly this name is kept here.

        Asked before a website is created, to know whether the zone is the
        creation's own. An answer that cannot be had counts as yes: a zone
        is then never removed as if the creation had made it.
        """
        try:
            return Domains.objects.filter(name=virtualHostName).exists()
        except Exception as error:
            logging.CyberCPLogFileWriter.writeToFile('%s [zoneExists: %s]' % (error, virtualHostName))
            return True

    @staticmethod
    def createDNSZone(virtualHostName, admin):
        try:
            zone = Domains(admin=admin, name=virtualHostName, type="NATIVE")
            zone.save()
        except:
            ## There does not exist a zone for this domain.
            pass

    @staticmethod
    def getDNSRecords(virtualHostName):
        try:
            zone = Domains.objects.get(name=virtualHostName)
            zone.save()
            return zone.records_set.all()
        except:
            ## There does not exist a zone for this domain.
            pass

    @staticmethod
    def getDNSZones():
        try:
            return Domains.objects.all()
        except:
            pass

    @staticmethod
    def deleteDNSRecord(recordID):
        try:
            delRecord = Records.objects.get(id=recordID)
            zone = delRecord.domainOwner
            recordType = delRecord.type
            delRecord.delete()
            if recordType != 'SOA':
                DNS.incrementSOASerial(zone)
        except:
            ## There does not exist a zone for this domain.
            pass

    @staticmethod
    def ConfigurePowerDNSInAcme():
        try:
            from plogical.randomPassword import generate_pass
            path = '/root/.acme.sh/account.conf'

            APIKey = generate_pass(16)

            CurrentContent = ProcessUtilities.outputExecutioner(f'cat {path}')

            if CurrentContent.find('PDNS_Url') == -1:
                PDNSContent = f"""
PDNS_Url='http://localhost:8081'
PDNS_ServerId='localhost'
PDNS_Token='{APIKey}'
"""

                command = f'echo "{PDNSContent}" >> {path}'
                ProcessUtilities.executioner(command,None, True)

                if ProcessUtilities.decideDistro() == ProcessUtilities.centos or ProcessUtilities.decideDistro() == ProcessUtilities.cent8:
                    PDNSPath = '/etc/pdns/pdns.conf'
                else:
                    PDNSPath = '/etc/powerdns/pdns.conf'


                PDNSConf = f"""
# Turn on the webserver API
webserver=yes
webserver-address=0.0.0.0
webserver-port=8081

# Set the API key for accessing the API
api=yes
api-key={APIKey}

webserver-allow-from=0.0.0.0/0
"""
                command = f'echo "{PDNSConf}" >> {PDNSPath}'
                ProcessUtilities.executioner(command,None, True)

                command = 'systemctl restart pdns'
                ProcessUtilities.executioner(command)


            return 1, None

        except BaseException as msg:
            logging.CyberCPLogFileWriter.writeToFile(f'ConfigurePowerDNSInAcme, Error: {str(msg)}')
            return 0, str(msg)

    @staticmethod
    def ConfigureCloudflareInAcme(SAVED_CF_Key, SAVED_CF_Email, mode='global_key'):
        try:
            from plogical.cloudflareCredentials import request as credential_request
            credential_request('save', {'mode': mode, 'secret': SAVED_CF_Key, 'email': SAVED_CF_Email})
            return 1, None
        except ValueError:
            return 0, 'Cloudflare settings could not be saved.'
