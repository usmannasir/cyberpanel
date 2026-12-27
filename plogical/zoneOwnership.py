"""Which account a DNS zone belongs to.

A zone belongs to the account stored with it. That account manages it, and so does
the reseller above it; administrators manage every zone. A website of the same name
gives no right to a zone that is already here.

Run as root, this file shows the zones whose website has another owner, and gives a
zone to another account:

    /usr/local/CyberCP/bin/python /usr/local/CyberCP/plogical/zoneOwnership.py list
    /usr/local/CyberCP/bin/python /usr/local/CyberCP/plogical/zoneOwnership.py assign example.com username
"""
import os
import re
import sys

ZONE_LABEL = r'[a-z0-9_](?:[a-z0-9_/-]{0,61}[a-z0-9_])?'
ZONE_NAME = re.compile(r'(?:%s\.)+%s' % (ZONE_LABEL, ZONE_LABEL))


def zone_name(value):
    """The name in the form in which DNS keeps it, or ValueError."""
    name = value.strip().lower() if isinstance(value, str) else ''
    if name.endswith('.'):
        name = name[:-1]
    if len(name) > 253 or not ZONE_NAME.fullmatch(name):
        raise ValueError('Enter a valid domain name.')
    return name


def inside_zone(name, zone):
    """Whether a record of this name lies in the zone: its own name or one below it."""
    name, zone = str(name).lower().rstrip('.'), str(zone).lower().rstrip('.')
    return name == zone or name.endswith('.' + zone)


def check_record_name(name, zone, currentACL):
    """ValueError for a record name outside the zone.

    A record is part of its zone only when its name is: another name is not the
    business of this zone's owner.
    """
    if currentACL['admin'] != 1 and not inside_zone(name, zone):
        raise ValueError('The record name must be %s or end in .%s' % (zone, zone))


def names_above(name):
    """example.com and com for www.example.com."""
    parts = name.split('.')
    return ['.'.join(parts[index:]) for index in range(1, len(parts))]


def owns(account, admin):
    """Whether something of this account is the caller's: their own or that of a user under them."""
    return account is not None and (account.pk == admin.pk or account.owner == admin.pk)


def related(first, second):
    """The same account, or a reseller and a user of that reseller."""
    return owns(first, second) or owns(second, first)


def owns_zone(zone, admin):
    return owns(zone.admin, admin)


def is_administrator(account):
    from plogical.acl import ACLManager
    return ACLManager.loadedACL(account.pk)['admin'] == 1


def _zones(names, below=None):
    from django.db.models import Q
    from dns.models import Domains
    wanted = Q(name__in=names)
    if below is not None:
        wanted |= Q(name__endswith='.' + below)
    return list(Domains.objects.filter(wanted))


def _sites(names, below=None):
    """Name and account of the websites, child domains and aliases that have one of these names."""
    from django.db.models import Q
    from websiteFunctions.models import ChildDomains, Websites, aliasDomains
    found = []
    for model, field, account in ((Websites, 'domain', 'admin'), (ChildDomains, 'domain', 'master__admin'),
                                  (aliasDomains, 'aliasDomain', 'master__admin')):
        wanted = Q(**{field + '__in': names})
        if below is not None:
            wanted |= Q(**{field + '__endswith': '.' + below})
        for row in model.objects.filter(wanted).select_related(account):
            website = row if model is Websites else row.master
            found.append((getattr(row, field).lower(), website.admin))
    return found


def _split(name):
    """The registrable domain of a name (example.com for www.example.com, empty when it has none) and its suffix."""
    import tldextract
    parts = tldextract.TLDExtract(cache_dir=None)(name)
    return (parts.domain + '.' + parts.suffix if parts.domain and parts.suffix else ''), parts.suffix


def creation_refusal(name, admin, currentACL):
    """Why this account cannot have a new zone of this name here, or None.

    A name that nobody on this server uses stays free for everyone: a zone needs no
    website. A name at, above or below something of another account is not free.
    """
    if _zones([name]):
        return 'A DNS zone for %s already exists on this server.' % name
    if currentACL['admin'] == 1:
        return None
    if _split(name)[1] == name:
        return 'Enter a complete domain name.'
    above = names_above(name)
    sites = _sites([name] + above, name)
    if any(site == name and owns(account, admin) for site, account in sites):
        return None
    if (any(not owns(account, admin) for site, account in sites)
            or any(not owns_zone(zone, admin) for zone in _zones(above, name))):
        return '%s belongs to another account on this server. Ask your administrator to create this zone.' % name
    return None


def nameserver_refusal(name, admin, currentACL):
    """Why this account cannot set up nameservers under this name, or None.

    The records go into the zone of the name, or of its registrable domain, which is
    made when it is missing.
    """
    if currentACL['admin'] == 1:
        return None
    for wanted in sorted(set(part for part in (name, _split(name)[0]) if part)):
        zones = _zones([wanted])
        if not zones:
            refusal = creation_refusal(wanted, admin, currentACL)
            if refusal is not None:
                return refusal
        elif not owns_zone(zones[0], admin):
            return 'The DNS zone %s belongs to another account.' % wanted
    return None


def site_allowed(name, admin, currentACL, siteOwner):
    """Whether a website, child domain or alias of this name may be added.

    Its DNS records go into the nearest zone that is here. A zone of an administrator
    is shared, as it is for customers who get a name under the provider's own domain.
    """
    name = name.lower()
    names = [name] + names_above(name)
    zones = dict((zone.name.lower(), zone) for zone in _zones(names))
    if not zones:
        return True
    own = set(site for site, account in _sites(names)
              if owns(account, admin) or related(account, siteOwner))
    for candidate in names:
        if candidate in own:
            return True
        zone = zones.get(candidate)
        if zone is None:
            continue
        if zone.admin is None or is_administrator(zone.admin):
            return True
        allowed = currentACL['admin'] == 1 or related(zone.admin, admin)
        if candidate == name:
            # The main administrator stands above every account: that alone
            # does not make a customer's zone the zone of an administrator's site.
            allowed = allowed and related(zone.admin, siteOwner) and not is_administrator(siteOwner)
        return allowed
    return True


def account_for_new_zone(name, admin):
    """Who gets the zone that is made with a new site: the owner of the website of that name.

    A site below a domain makes the zone of the whole domain. When that domain is
    itself a website here, its zone is not the new site's.
    """
    for site, account in _sites([name]):
        return account
    return admin


def zone_of_another(name, admin, currentACL):
    """Whether the zone of this name is here and not the caller's."""
    return currentACL['admin'] != 1 and any(not owns_zone(zone, admin) for zone in _zones([name]))


def follow_site(website, previousOwner, newOwner):
    """Give the zones of a website, its child domains and its aliases to the website's new owner.

    Only zones of the previous owner go along.
    """
    from dns.models import Domains
    names = [website.domain]
    names += list(website.childdomains_set.values_list('domain', flat=True))
    names += list(website.aliasdomains_set.values_list('aliasDomain', flat=True))
    return Domains.objects.filter(name__in=names, admin=previousOwner).update(admin=newOwner)


def differing_zones():
    """Zone, zone owner and site owner for every zone whose site belongs to an unrelated account."""
    from dns.models import Domains
    zones = dict((zone.name.lower(), zone) for zone in Domains.objects.all())
    found = []
    for site, account in _sites(list(zones)):
        owner = zones[site].admin
        if owner is None or not related(owner, account):
            found.append((site, owner.userName if owner is not None else '-', account.userName))
    return sorted(found)


def main(arguments):
    from dns.models import Domains
    from loginSystem.models import Administrator
    if arguments == ['list']:
        for zone, owner, account in differing_zones():
            print('%s: zone of %s, website of %s' % (zone, owner, account))
        return 0
    if len(arguments) == 3 and arguments[0] == 'assign':
        zone = Domains.objects.filter(name=zone_name(arguments[1])).first()
        account = Administrator.objects.filter(userName=arguments[2]).first()
        if zone is None or account is None:
            print('There is no such %s.' % ('zone' if zone is None else 'account'))
            return 1
        Domains.objects.filter(pk=zone.pk).update(admin=account)
        print('%s now belongs to %s.' % (zone.name, account.userName))
        return 0
    print('Usage: zoneOwnership.py list | assign <zone> <username>')
    return 2


if __name__ == '__main__':
    sys.path.append('/usr/local/CyberCP')
    os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'CyberCP.settings')
    import django
    django.setup()
    sys.exit(main(sys.argv[1:]))
