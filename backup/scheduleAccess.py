"""Who may see and change a backup schedule of the Backup pages.

The scheduler backs up every website of a schedule as root and sends it to the
schedule's destination. An administrator manages every schedule. Anyone else
manages a schedule in which every website is their own or one of their users',
and, while it has no website yet, only one they made themselves.
"""
import json

from plogical.IncScheduler import IncScheduler
from plogical.acl import ACLManager
from websiteFunctions.models import NormalBackupJobs

CREATED_BY = 'createdBy'


def owns(domain, admin, currentACL):
    """A name that is no website is nobody's."""
    try:
        return isinstance(domain, str) and ACLManager.checkOwnership(domain, admin, currentACL) == 1
    except BaseException:
        return False


def may_manage(job, admin, currentACL):
    if currentACL['admin'] == 1:
        return True
    try:
        config = json.loads(job.config)
    except (TypeError, ValueError):
        return False
    if config.get(IncScheduler.allSites) == 'all':
        return False
    sites = [site.domain.domain for site in job.normalbackupsites_set.all()]
    if not sites:
        return config.get(CREATED_BY) == admin.pk
    return all(owns(site, admin, currentACL) for site in sites)


def created_by(job, admin):
    """Who made the schedule; the one who saves it now when that is not known."""
    try:
        return json.loads(job.config).get(CREATED_BY, admin.pk)
    except (AttributeError, TypeError, ValueError):
        return admin.pk


def managed_job(name, admin, currentACL):
    """The schedule of this name, or None: a missing one and somebody else's get the same answer."""
    for job in NormalBackupJobs.objects.filter(name=name):
        if may_manage(job, admin, currentACL):
            return job
    return None
