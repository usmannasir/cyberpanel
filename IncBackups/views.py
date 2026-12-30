import json
import os
import shlex
import stat
import time
from pathlib import Path
from random import randint

from django.shortcuts import HttpResponse, redirect

from backup.backupManager import BackupManager
from loginSystem.models import Administrator
from loginSystem.views import loadLoginPage
from plogical.statusUtilities import status_number
from plogical.Backupsv2 import CPBackupsV2
from plogical.CyberCPLogFileWriter import CyberCPLogFileWriter as logging
from plogical.acl import ACLManager
from plogical.premiumEntitlements import entitlement_remembered, premium_entitlement_required
from plogical.backupV2Repository import listed_snapshots, repository_names
from plogical.httpProc import httpProc
from plogical.processUtilities import ProcessUtilities as pu
from plogical.virtualHostUtilities import virtualHostUtilities as vhu
from websiteFunctions.models import Websites
from .IncBackupProvider import IncBackupProvider
from .IncBackupPath import IncBackupPath
from .IncBackupsControl import IncJobs
from .destinations import is_offered, offered
from .jobStatus import job_end, DONE, FAILED
from .models import IncJob, BackupJob, JobSites, JobSnapshots




def def_renderer(request, templateName, args, context=None):
    proc = httpProc(request, templateName,
                    args, context)
    return proc.render()


def _get_destinations(local: bool = False):
    return offered(local)


def _get_user_acl(request):
    user_id = request.session['userID']
    current_acl = ACLManager.loadedACL(user_id)
    return user_id, current_acl


# What the schedule page offers as backup frequency.
SCHEDULE_FREQUENCIES = ('Daily', 'Weekly')


def _single_name(value):
    """Whether a destination name can be a file name of its own: one path part, no blanks."""
    return isinstance(value, str) and value not in ('', '.', '..') and '/' not in value and '\\' not in value \
        and not any(char.isspace() or ord(char) < 32 for char in value)


def _whole_number(value):
    """The value as a whole number of zero or more, or None when it is not one."""
    if isinstance(value, str) and 0 < len(value) < 11 and all(char in '0123456789' for char in value):
        value = int(value)
    if isinstance(value, int) and not isinstance(value, bool) and 0 <= value <= 2147483647:
        return value
    return None


def _owns_site(site, admin, current_acl):
    """Whether this user may act on this website. A name that is no website is nobody's."""
    try:
        return isinstance(site, str) and ACLManager.checkOwnership(site, admin, current_acl) == 1
    except BaseException:
        return False


def _may_schedule_sites(sites, admin, current_acl):
    """Whether this user may make a schedule for these websites.

    Whoever is not an administrator names at least one website, and every
    one of them is their own or one of their users'.
    """
    if not isinstance(sites, list) or not all(isinstance(site, str) for site in sites):
        return False
    if current_acl['admin'] == 1:
        return True
    return bool(sites) and all(_owns_site(site, admin, current_acl) for site in sites)


def _may_manage_schedule(job, admin, current_acl):
    """Whether this user may see and change this backup schedule.

    A schedule has no owner of its own. An administrator manages every
    schedule; anyone else only a schedule in which every website is their
    own or one of their users'. A schedule without websites, or with a
    website that no longer exists, is left to the administrators.
    """
    if current_acl['admin'] == 1:
        return True
    sites = [jobsite.website for jobsite in job.jobsites_set.all()]
    return bool(sites) and all(_owns_site(site, admin, current_acl) for site in sites)


def _managed_schedule(job_id, admin, current_acl):
    """The schedule with this number, or None when this user may not manage it.

    A number that names no schedule and somebody else's schedule get the same
    answer. For an administrator a missing schedule is the error it was.
    """
    if current_acl['admin'] == 1:
        return BackupJob.objects.get(pk=job_id)
    try:
        job = BackupJob.objects.get(pk=job_id)
    except BaseException:
        return None
    return job if _may_manage_schedule(job, admin, current_acl) else None




def create_backup(request):

    try:
        user_id, current_acl = _get_user_acl(request)
        if ACLManager.currentContextPermission(current_acl, 'createBackup') == 0:
            return ACLManager.loadError()

        websites = ACLManager.findAllSites(current_acl, user_id)

        destinations = _get_destinations(local=True)

        return def_renderer(request, 'IncBackups/createBackup.html',
                            {'websiteList': websites, 'destinations': destinations}, 'createBackup')
    except BaseException as msg:
        logging.writeToFile(str(msg))
        return redirect(loadLoginPage)


def backup_destinations(request):
    try:
        user_id, current_acl = _get_user_acl(request)
        if ACLManager.currentContextPermission(current_acl, 'addDeleteDestinations') == 0:
            return ACLManager.loadError()

        return def_renderer(request, 'IncBackups/incrementalDestinations.html', {}, 'addDeleteDestinations')
    except BaseException as msg:
        logging.writeToFile(str(msg))
        return redirect(loadLoginPage)


def add_destination(request):
    try:
        user_id, current_acl = _get_user_acl(request)
        if ACLManager.currentContextPermission(current_acl, 'addDeleteDestinations') == 0:
            return ACLManager.loadErrorJson('destStatus', 0)

        data = json.loads(request.body)

        if data['type'].lower() == IncBackupProvider.SFTP.name.lower():
            path = Path(IncBackupPath.SFTP.value)
            path.mkdir(exist_ok=True)

            ip_address = data['IPAddress']
            password = data['password']
            port = data.get('backupSSHPort', '22')

            # The name becomes a file name here and a line of the SSH settings,
            # and the three go into a command run as root: a name of one path
            # part, a text password and a port number, each kept as one word.
            if not _single_name(ip_address) or not isinstance(password, str) or _whole_number(port) is None:
                final_dic = {'status': 0, 'error_message': 'Invalid host name, password or port.'}
                final_json = json.dumps(final_dic)
                return HttpResponse(final_json)

            address_file = path / ip_address

            if address_file.exists():
                final_dic = {'status': 0, 'error_message': 'This destination already exists.'}
                final_json = json.dumps(final_dic)
                return HttpResponse(final_json)

            python_path = Path('/usr/local/CyberCP/bin/python')
            backup_utils = Path(vhu.cyberPanel) / "plogical/backupUtilities.py"

            exec_args = "submitDestinationCreation --ipAddress %s --password %s --port %s --user %s" % \
                        (shlex.quote(ip_address), shlex.quote(password), shlex.quote(str(port)), 'root')

            exec_cmd = "%s %s %s" % (python_path, backup_utils, exec_args)

            if Path(pu.debugPath).exists():
                logging.writeToFile(exec_cmd)

            output = pu.outputExecutioner(exec_cmd)

            if Path(pu.debugPath).exists():
                logging.writeToFile(output)

            if output.find('1,') > -1:
                content = '%s\n%s' % (ip_address, port)
                with open(address_file, 'w') as outfile:
                    outfile.write(content)

                command = 'cat /root/.ssh/config'
                current_config = pu.outputExecutioner(command)

                tmp_file = '/home/cyberpanel/sshconfig'
                with open(tmp_file, 'w') as outfile:
                    if current_config.find('cat') == -1:
                        outfile.write(current_config)

                    content = "Host %s\n" \
                              "    IdentityFile ~/.ssh/cyberpanel\n" \
                              "    Port %s\n" % (ip_address, port)
                    if current_config.find(ip_address) == -1:
                        outfile.write(content)

                command = 'mv %s /root/.ssh/config' % tmp_file
                pu.executioner(command)

                command = 'chown root:root /root/.ssh/config'
                pu.executioner(command)

                final_dic = {'status': 1, 'error_message': 'None'}
            else:
                final_dic = {'status': 0, 'error_message': output}
            final_json = json.dumps(final_dic)
            return HttpResponse(final_json)

        if data['type'].lower() == IncBackupProvider.AWS.name.lower():
            path = Path(IncBackupPath.AWS.value)
            path.mkdir(exist_ok=True)

            access_key = data['AWS_ACCESS_KEY_ID']
            secret_key = data['AWS_SECRET_ACCESS_KEY']

            # The key is the name of the file that holds the secret.
            if not _single_name(access_key) or not isinstance(secret_key, str):
                final_dic = {'status': 0, 'error_message': 'Invalid access key or secret key.'}
                final_json = json.dumps(final_dic)
                return HttpResponse(final_json)

            aws_file = path / access_key

            with open(aws_file, 'w') as outfile:
                outfile.write(secret_key)

            aws_file.chmod(stat.S_IRUSR | stat.S_IWUSR)

            final_dic = {'status': 1}
            final_json = json.dumps(final_dic)
            return HttpResponse(final_json)
    except BaseException as msg:
        final_dic = {'status': 0, 'error_message': str(msg)}
        final_json = json.dumps(final_dic)
        return HttpResponse(final_json)


def populate_current_records(request):
    try:
        user_id, current_acl = _get_user_acl(request)
        if ACLManager.currentContextPermission(current_acl, 'addDeleteDestinations') == 0:
            return ACLManager.loadErrorJson('fetchStatus', 0)

        data = json.loads(request.body)

        json_data = []
        if data['type'].lower() == IncBackupProvider.SFTP.name.lower():
            path = Path(IncBackupPath.SFTP.value)

            if path.exists():
                for item in path.iterdir():
                    with open(item, 'r') as infile:
                        _file = infile.readlines()
                        json_data.append({
                            'ip': _file[0].strip('\n'),
                            'port': _file[1],
                        })
            else:
                final_json = json.dumps({'status': 1, 'error_message': "None", "data": ''})
                return HttpResponse(final_json)

        if data['type'].lower() == IncBackupProvider.AWS.name.lower():
            path = Path(IncBackupPath.AWS.value)

            if path.exists():
                for item in path.iterdir():
                    json_data.append({'AWS_ACCESS_KEY_ID': item.name})
            else:
                final_json = json.dumps({'status': 1, 'error_message': "None", "data": ''})
                return HttpResponse(final_json)

        final_json = json.dumps({'status': 1, 'error_message': "None", "data": json_data})
        return HttpResponse(final_json)
    except BaseException as msg:
        final_dic = {'status': 0, 'error_message': str(msg)}
        final_json = json.dumps(final_dic)
        return HttpResponse(final_json)

def remove_destination(request):
    try:
        user_id, current_acl = _get_user_acl(request)
        if ACLManager.currentContextPermission(current_acl, 'addDeleteDestinations') == 0:
            return ACLManager.loadErrorJson('destStatus', 0)

        data = json.loads(request.body)

        if 'IPAddress' in data:
            file_name = data['IPAddress']

            # Destination names are single path components (IP/host); reject any
            # path separators, parent refs or absolute paths to prevent traversal.
            if (not file_name) or ('/' in file_name) or ('\\' in file_name) \
                    or file_name in ('.', '..') or os.path.isabs(file_name):
                return ACLManager.loadErrorJson('destStatus', 0)

            if data['type'].lower() == IncBackupProvider.SFTP.name.lower():
                base = Path(IncBackupPath.SFTP.value).resolve()
                dest_file = (base / file_name).resolve()
                if base not in dest_file.parents:
                    return ACLManager.loadErrorJson('destStatus', 0)
                dest_file.unlink()

            if data['type'].lower() == IncBackupProvider.AWS.name.lower():
                base = Path(IncBackupPath.AWS.value).resolve()
                dest_file = (base / file_name).resolve()
                if base not in dest_file.parents:
                    return ACLManager.loadErrorJson('destStatus', 0)
                dest_file.unlink()

        final_dic = {'status': 1, 'error_message': 'None'}
        final_json = json.dumps(final_dic)
        return HttpResponse(final_json)
    except BaseException as msg:
        final_dic = {'destStatus': 0, 'error_message': str(msg)}
        final_json = json.dumps(final_dic)
        return HttpResponse(final_json)

def fetch_current_backups(request):
    try:
        user_id, current_acl = _get_user_acl(request)
        admin = Administrator.objects.get(pk=user_id)

        data = json.loads(request.body)
        backup_domain = data['websiteToBeBacked']

        if ACLManager.checkOwnership(backup_domain, admin, current_acl) == 1:
            pass
        else:
            return ACLManager.loadErrorJson('fetchStatus', 0)

        if 'backupDestinations' in data:
            backup_destinations = data['backupDestinations']

            # Only the remote destinations the restore page lists.
            if not is_offered(backup_destinations):
                final_json = json.dumps({'status': 0, 'error_message': "Select one of the listed backup destinations."})
                return HttpResponse(final_json)

            extra_args = {'website': backup_domain, 'backupDestinations': backup_destinations}

            if 'password' in data:
                extra_args['password'] = data['password']
            else:
                final_json = json.dumps({'status': 0, 'error_message': "Please supply the password."})
                return HttpResponse(final_json)

            start_job = IncJobs('Dummy', extra_args)
            return start_job.fetchCurrentBackups()
        else:
            website = Websites.objects.get(domain=backup_domain)
            backups = website.incjob_set.all()
            json_data = []
            for backup in reversed(backups):
                snapshots = []
                jobs = backup.jobsnapshots_set.all()
                for job in jobs:
                    snapshots.append({'type': job.type, 'snapshotid': job.snapshotid, 'destination': job.destination})
                json_data.append({'id': backup.id,
                                  'date': str(backup.date),
                                  'snapshots': snapshots
                                  })
            final_json = json.dumps({'status': 1, 'error_message': "None", "data": json_data})
            return HttpResponse(final_json)
    except BaseException as msg:
        final_dic = {'status': 0, 'error_message': str(msg)}
        final_json = json.dumps(final_dic)
        return HttpResponse(final_json)

def submit_backup_creation(request):
    try:
        user_id, current_acl = _get_user_acl(request)
        admin = Administrator.objects.get(pk=user_id)

        data = json.loads(request.body)
        backup_domain = data['websiteToBeBacked']
        backup_destinations = data['backupDestinations']

        if ACLManager.checkOwnership(backup_domain, admin, current_acl) == 1:
            pass
        else:
            return ACLManager.loadErrorJson('metaStatus', 0)

        # The destination is part of the commands of the backup: only one the page lists.
        if not is_offered(backup_destinations, local=True):
            final_json = json.dumps({'status': 0, 'metaStatus': 0,
                                     'error_message': "Select one of the listed backup destinations."})
            return HttpResponse(final_json)

        temp_path = Path("/home/cyberpanel/") / status_number()

        extra_args = {}
        extra_args['website'] = backup_domain
        extra_args['tempPath'] = str(temp_path)
        extra_args['backupDestinations'] = backup_destinations
        extra_args['websiteData'] = data['websiteData'] if 'websiteData' in data else False
        extra_args['websiteEmails'] = data['websiteEmails'] if 'websiteEmails' in data else False
        extra_args['websiteSSLs'] = data['websiteSSLs'] if 'websiteSSLs' in data else False
        extra_args['websiteDatabases'] = data['websiteDatabases'] if 'websiteDatabases' in data else False

        start_job = IncJobs('createBackup', extra_args)
        start_job.start()

        time.sleep(2)

        final_json = json.dumps({'status': 1, 'error_message': "None", 'tempPath': str(temp_path)})
        return HttpResponse(final_json)
    except BaseException as msg:
        logging.writeToFile(str(msg))
        final_dic = {'status': 0, 'metaStatus': 0, 'error_message': str(msg)}
        final_json = json.dumps(final_dic)
        return HttpResponse(final_json)

def get_backup_status(request):
    try:
        data = json.loads(request.body)

        status = data['tempPath']
        backup_domain = data['websiteToBeBacked']

        user_id, current_acl = _get_user_acl(request)
        admin = Administrator.objects.get(pk=user_id)
        if ACLManager.checkOwnership(backup_domain, admin, current_acl) == 1:
            pass
        else:
            return ACLManager.loadErrorJson('fetchStatus', 0)

        # The path comes from the browser. It is read only when it is one of
        # the panel's own status files and a plain file, never a link.
        from plogical import statusUtilities
        try:
            if not ACLManager.CheckStatusFilleLoc(status):
                raise ValueError('Invalid status file.')
            result = statusUtilities.read_status_file(status)
        except ValueError:
            data_ret = {'abort': 1, 'installStatus': 0, 'installationProgress': "100",
                        'currentStatus': 'Invalid status file.'}
            json_data = json.dumps(data_ret)
            return HttpResponse(json_data)

        ## file name read ends

        if result:

            # The file holds program messages and the names of files and mail
            # folders: how the job ended is read from its failure mark and its
            # last line, never from a word found somewhere in it.
            ended = job_end(result)

            if ended == DONE:

                ### Removing Files

                os.remove(status)

                final_json = json.dumps(
                    {'backupStatus': 1, 'error_message': "None", "status": result, "abort": 1})
                return HttpResponse(final_json)

            elif ended == FAILED:
                ## removing status file, so that backup can re-run
                try:
                    os.remove(status)
                except:
                    pass

                final_json = json.dumps(
                    {'backupStatus': 1, 'error_message': "None", "status": result,
                     "abort": 1})
                return HttpResponse(final_json)
            else:
                final_json = json.dumps(
                    {'backupStatus': 1, 'error_message': "None", "status": result,
                     "abort": 0})
                return HttpResponse(final_json)
        else:
            final_json = json.dumps({'backupStatus': 1, 'error_message': "None", "status": 1, "abort": 0})
            return HttpResponse(final_json)
    except BaseException as msg:
        final_dic = {'backupStatus': 0, 'error_message': str(msg)}
        final_json = json.dumps(final_dic)
        logging.writeToFile(str(msg) + " [backupStatus]")
        return HttpResponse(final_json)

def delete_backup(request):
    try:

        user_id, current_acl = _get_user_acl(request)
        admin = Administrator.objects.get(pk=user_id)
        data = json.loads(request.body)
        backup_domain = data['websiteToBeBacked']

        if ACLManager.checkOwnership(backup_domain, admin, current_acl) == 1:
            pass
        else:
            return ACLManager.loadErrorJson('fetchStatus', 0)

        backup_id = data['backupID']

        ### Scope the IncJob to the owned domain: the ownership check above only
        ### covers backup_domain, while DeleteSnapShot derives its target repo and
        ### system user from the IncJob itself. Without this, a caller could pass
        ### their own domain but another tenant's backup_id and delete that tenant's
        ### snapshots as root.
        try:
            inc_job = IncJob.objects.get(id=backup_id, website__domain=backup_domain)
        except IncJob.DoesNotExist:
            return ACLManager.loadErrorJson('fetchStatus', 0)

        job = IncJobs(None, None)
        job.DeleteSnapShot(inc_job)

        inc_job.delete()

        final_dic = {'status': 1, 'error_message': 'None'}
        final_json = json.dumps(final_dic)
        return HttpResponse(final_json)
    except BaseException as msg:
        final_dic = {'destStatus': 0, 'error_message': str(msg)}
        final_json = json.dumps(final_dic)
        return HttpResponse(final_json)

def fetch_restore_points(request):
    try:
        user_id, current_acl = _get_user_acl(request)
        admin = Administrator.objects.get(pk=user_id)
        data = json.loads(request.body)
        backup_domain = data['websiteToBeBacked']

        if ACLManager.checkOwnership(backup_domain, admin, current_acl) == 1:
            pass
        else:
            return ACLManager.loadErrorJson('fetchStatus', 0)

        data = json.loads(request.body)
        job_id = data['id']

        ### Scope the IncJob to the owned domain, otherwise another tenant's
        ### restore points can be listed by supplying their job id.
        try:
            inc_job = IncJob.objects.get(id=job_id, website__domain=backup_domain)
        except IncJob.DoesNotExist:
            return ACLManager.loadErrorJson('fetchStatus', 0)

        backups = inc_job.jobsnapshots_set.all()

        json_data = []
        for items in backups:
            json_data.append({'id': items.id,
                              'snapshotid': items.snapshotid,
                              'type': items.type,
                              'destination': items.destination,
                              })

        final_json = json.dumps({'status': 1, 'error_message': "None", "data": json_data})
        return HttpResponse(final_json)
    except BaseException as msg:
        final_dic = {'status': 0, 'error_message': str(msg)}
        final_json = json.dumps(final_dic)
        return HttpResponse(final_json)

def restore_point(request):
    try:
        user_id, current_acl = _get_user_acl(request)
        admin = Administrator.objects.get(pk=user_id)

        data = json.loads(request.body)
        backup_domain = data['websiteToBeBacked']
        job_id = data['jobid']

        if ACLManager.checkOwnership(backup_domain, admin, current_acl) == 1:
            pass
        else:
            return ACLManager.loadErrorJson('metaStatus', 0)

        ### For the local restore path jobid is a JobSnapshots primary key; ensure it
        ### belongs to the owned domain so another tenant's snapshot cannot be targeted.
        if data['reconstruct'] != 'remote':
            if not JobSnapshots.objects.filter(id=job_id, job__website__domain=backup_domain).exists():
                return ACLManager.loadErrorJson('metaStatus', 0)
        # A remote restore names its destination: only one the restore page lists.
        elif not is_offered(data['backupDestinations']):
            final_json = json.dumps({'status': 0, 'metaStatus': 0,
                                     'error_message': "Select one of the listed backup destinations."})
            return HttpResponse(final_json)

        temp_path = Path("/home/cyberpanel/") / status_number()

        if data['reconstruct'] == 'remote':
            extraArgs = {}
            extraArgs['website'] = backup_domain
            extraArgs['jobid'] = job_id
            extraArgs['tempPath'] = str(temp_path)
            extraArgs['reconstruct'] = data['reconstruct']
            extraArgs['backupDestinations'] = data['backupDestinations']
            extraArgs['password'] = data['password']
            extraArgs['path'] = data['path']
        else:
            extraArgs = {}
            extraArgs['website'] = backup_domain
            extraArgs['jobid'] = job_id
            extraArgs['tempPath'] = str(temp_path)
            extraArgs['reconstruct'] = data['reconstruct']

        start_job = IncJobs('restorePoint', extraArgs)
        start_job.start()

        time.sleep(2)

        final_json = json.dumps({'status': 1, 'error_message': "None", 'tempPath': str(temp_path)})
        return HttpResponse(final_json)
    except BaseException as msg:
        logging.writeToFile(str(msg))
        final_dic = {'status': 0, 'metaStatus': 0, 'error_message': str(msg)}
        final_json = json.dumps(final_dic)
        return HttpResponse(final_json)


def schedule_backups(request):
    try:
        user_id, current_acl = _get_user_acl(request)
        if ACLManager.currentContextPermission(current_acl, 'scheduleBackups') == 0:
            return ACLManager.loadError()

        websites = ACLManager.findAllSites(current_acl, user_id)

        destinations = _get_destinations(local=True)

        return def_renderer(request, 'IncBackups/backupSchedule.html',
                            {'websiteList': websites, 'destinations': destinations}, 'scheduleBackups')
    except BaseException as msg:
        logging.writeToFile(str(msg))
        return redirect(loadLoginPage)


def submit_backup_schedule(request):
    try:
        user_id, current_acl = _get_user_acl(request)
        if ACLManager.currentContextPermission(current_acl, 'scheduleBackups') == 0:
            return ACLManager.loadErrorJson('scheduleStatus', 0)
        admin = Administrator.objects.get(pk=user_id)

        data = json.loads(request.body)

        backup_dest = data['backupDestinations']
        backup_freq = data['backupFreq']
        backup_retention = _whole_number(data['backupRetention'])
        backup_sites = data['websitesToBeBacked']

        # The scheduler backs up every website of a schedule, as root: a
        # schedule holds only websites of the user who makes it.
        if not _may_schedule_sites(backup_sites, admin, current_acl):
            return ACLManager.loadErrorJson('scheduleStatus', 0)

        # The rest of a schedule is what the page offers, nothing else.
        if not is_offered(backup_dest, local=True):
            final_json = json.dumps({'status': 0, 'error_message': "Select one of the listed backup destinations."})
            return HttpResponse(final_json)

        if backup_freq not in SCHEDULE_FREQUENCIES:
            final_json = json.dumps({'status': 0, 'error_message': "Select Daily or Weekly as the backup frequency."})
            return HttpResponse(final_json)

        if backup_retention is None:
            final_json = json.dumps({'status': 0, 'error_message': "Backup retention must be a whole number."})
            return HttpResponse(final_json)

        backup_data = 1 if 'websiteData' in data else 0
        backup_emails = 1 if 'websiteEmails' in data else 0
        backup_databases = 1 if 'websiteDatabases' in data else 0

        backup_job = BackupJob(websiteData=backup_data, websiteDataEmails=backup_emails,
                               websiteDatabases=backup_databases, destination=backup_dest, frequency=backup_freq,
                               retention=backup_retention)
        backup_job.save()

        for site in backup_sites:
            backup_site_job = JobSites(job=backup_job, website=site)
            backup_site_job.save()

        final_json = json.dumps({'status': 1, 'error_message': "None"})
        return HttpResponse(final_json)
    except BaseException as msg:
        final_json = json.dumps({'status': 0, 'error_message': str(msg)})
        return HttpResponse(final_json)


def get_current_backup_schedules(request):
    try:
        user_id, current_acl = _get_user_acl(request)
        if ACLManager.currentContextPermission(current_acl, 'scheduleBackups') == 0:
            return ACLManager.loadErrorJson('fetchStatus', 0)
        admin = Administrator.objects.get(pk=user_id)

        records = BackupJob.objects.all()

        json_data = []
        for items in records:
            # Only the schedules this user may manage are listed.
            if not _may_manage_schedule(items, admin, current_acl):
                continue
            json_data.append({'id': items.id,
                              'destination': items.destination,
                              'frequency': items.frequency,
                              'retention': items.retention,
                              'numberOfSites': items.jobsites_set.all().count()
                              })
        final_json = json.dumps({'status': 1, 'error_message': "None", "data": json_data})
        return HttpResponse(final_json)
    except BaseException as msg:
        final_dic = {'status': 0, 'error_message': str(msg)}
        final_json = json.dumps(final_dic)
        return HttpResponse(final_json)


def fetch_sites(request):
    try:
        user_id, current_acl = _get_user_acl(request)
        if ACLManager.currentContextPermission(current_acl, 'scheduleBackups') == 0:
            return ACLManager.loadErrorJson('fetchStatus', 0)
        admin = Administrator.objects.get(pk=user_id)

        data = json.loads(request.body)

        job = _managed_schedule(data['id'], admin, current_acl)
        if job is None:
            return ACLManager.loadErrorJson('fetchStatus', 0)

        json_data = []
        for jobsite in job.jobsites_set.all():
            json_data.append({'id': jobsite.id,
                              'website': jobsite.website,
                              })
        final_json = json.dumps({'status': 1, 'error_message': "None", "data": json_data,
                                 'websiteData': job.websiteData, 'websiteDatabases': job.websiteDatabases,
                                 'websiteEmails': job.websiteDataEmails})
        return HttpResponse(final_json)
    except BaseException as msg:
        final_dic = {'status': 0, 'error_message': str(msg)}
        final_json = json.dumps(final_dic)
        return HttpResponse(final_json)


def schedule_delete(request):
    try:
        user_id, current_acl = _get_user_acl(request)
        if ACLManager.currentContextPermission(current_acl, 'scheduleBackups') == 0:
            return ACLManager.loadErrorJson('scheduleStatus', 0)
        admin = Administrator.objects.get(pk=user_id)

        data = json.loads(request.body)

        job_id = data['id']

        backup_job = _managed_schedule(job_id, admin, current_acl)
        if backup_job is None:
            return ACLManager.loadErrorJson('scheduleStatus', 0)
        backup_job.delete()

        final_json = json.dumps({'status': 1, 'error_message': "None"})
        return HttpResponse(final_json)
    except BaseException as msg:
        final_json = json.dumps({'status': 0, 'error_message': str(msg)})
        return HttpResponse(final_json)


def restore_remote_backups(request):
    try:
        user_id, current_acl = _get_user_acl(request)
        if ACLManager.currentContextPermission(current_acl, 'createBackup') == 0:
            return ACLManager.loadError()

        websites = ACLManager.findAllSites(current_acl, user_id)

        destinations = _get_destinations()

        return def_renderer(request, 'IncBackups/restoreRemoteBackups.html',
                            {'websiteList': websites, 'destinations': destinations}, 'createBackup')
    except BaseException as msg:
        logging.writeToFile(str(msg))
        return redirect(loadLoginPage)


def save_changes(request):
    try:
        user_id, current_acl = _get_user_acl(request)
        if ACLManager.currentContextPermission(current_acl, 'scheduleBackups') == 0:
            return ACLManager.loadErrorJson('scheduleStatus', 0)
        admin = Administrator.objects.get(pk=user_id)

        data = json.loads(request.body)

        job_id = data['id']

        backup_data = data['websiteData'] if 'websiteData' in data else 0
        backup_emails = data['websiteEmails'] if 'websiteEmails' in data else 0
        backup_databases = data['websiteDatabases'] if 'websiteDatabases' in data else 0

        job = _managed_schedule(job_id, admin, current_acl)
        if job is None:
            return ACLManager.loadErrorJson('scheduleStatus', 0)

        job.websiteData = int(backup_data)
        job.websiteDatabases = int(backup_databases)
        job.websiteDataEmails = int(backup_emails)
        job.save()

        final_json = json.dumps({'status': 1, 'error_message': "None"})
        return HttpResponse(final_json)
    except BaseException as msg:
        final_json = json.dumps({'status': 0, 'error_message': str(msg)})
        return HttpResponse(final_json)


def remove_site(request):
    try:
        user_id, current_acl = _get_user_acl(request)
        if ACLManager.currentContextPermission(current_acl, 'scheduleBackups') == 0:
            return ACLManager.loadErrorJson('scheduleStatus', 0)
        admin = Administrator.objects.get(pk=user_id)

        data = json.loads(request.body)

        job_id = data['id']
        website = data['website']
        job = _managed_schedule(job_id, admin, current_acl)
        if job is None:
            return ACLManager.loadErrorJson('scheduleStatus', 0)
        site = JobSites.objects.get(job=job, website=website)

        # Whoever is not an administrator manages a schedule through its
        # websites, so its last website stays: the schedule is deleted instead.
        if current_acl['admin'] != 1 and job.jobsites_set.all().count() < 2:
            final_json = json.dumps({'status': 0, 'error_message': "This is the only website of the schedule. "
                                                                   "Delete the schedule instead."})
            return HttpResponse(final_json)

        site.delete()

        final_json = json.dumps({'status': 1, 'error_message': "None"})
        return HttpResponse(final_json)
    except BaseException as msg:
        final_json = json.dumps({'status': 0, 'error_message': str(msg)})
        return HttpResponse(final_json)


def add_website(request):
    try:
        user_id, current_acl = _get_user_acl(request)
        if ACLManager.currentContextPermission(current_acl, 'scheduleBackups') == 0:
            return ACLManager.loadErrorJson('scheduleStatus', 0)
        admin = Administrator.objects.get(pk=user_id)

        data = json.loads(request.body)

        job_id = data['id']
        website = data['website']

        # Both are needed: the schedule is one this user may manage, and the
        # website that joins it is their own or one of their users'.
        job = _managed_schedule(job_id, admin, current_acl)
        if job is None or (current_acl['admin'] != 1 and not _owns_site(website, admin, current_acl)):
            return ACLManager.loadErrorJson('scheduleStatus', 0)

        try:
            JobSites.objects.get(job=job, website=website)
        except BaseException:
            site = JobSites(job=job, website=website)
            site.save()

        final_json = json.dumps({'status': 1, 'error_message': "None"})
        return HttpResponse(final_json)
    except BaseException as msg:
        final_json = json.dumps({'status': 0, 'error_message': str(msg)})
        return HttpResponse(final_json)

#### Backups v2

def ConfigureV2Backup(request):
    try:
        user_id, current_acl = _get_user_acl(request)

        if ACLManager.currentContextPermission(current_acl, 'createBackup') == 0:
            return ACLManager.loadError()

        if ACLManager.CheckForPremFeature('all'):
            BackupStat = 1
        else:
            BackupStat = 0

        websites = ACLManager.findAllSites(current_acl, user_id)
        #
        # destinations = _get_destinations(local=True)
        proc = httpProc(request, 'IncBackups/ConfigureV2Backup.html', {'websiteList': websites, 'BackupStat': BackupStat})
        return proc.render()

    except BaseException as msg:
        logging.writeToFile(str(msg))
        return redirect(loadLoginPage)

def BeginV2GDriveSetup(request):
    from .gdrive_oauth import begin
    return begin(request)


def GDriveSetupStatus(request):
    from .gdrive_oauth import status
    return status(request, mode='v2')


def ConfigureV2BackupSetup(request):
    from .gdrive_oauth import complete
    return complete(request)

def CreateV2Backup(request):
    try:
        userID = request.session['userID']
        bm = BackupManager()
        return bm.CreateV2backupSite(request, userID)
    except KeyError:
        return redirect(loadLoginPage)


def DeleteRepoV2(request):
    try:
        userID = request.session['userID']
        bm = BackupManager()
        return bm.DeleteRepoV2(request, userID)
    except KeyError:
        return redirect(loadLoginPage)

@premium_entitlement_required('all', label='Backup V2', flags=('installStatus', 'fetchStatus'))
def CreateV2BackupButton(request):
    try:
        userID = request.session['userID']
        data = json.loads(request.body)
        Selectedwebsite = data['Selectedwebsite']
        Selectedrepo = data['Selectedrepo']


        currentACL = ACLManager.loadedACL(userID)
        admin = Administrator.objects.get(pk=userID)

        # The Backup V2 pages ask for "Create Backup"; so does what they send.
        if currentACL['admin'] != 1 and currentACL.get('createBackup') != 1:
            return ACLManager.loadErrorJson('installStatus', 0)

        if ACLManager.checkOwnership(Selectedwebsite, admin, currentACL) == 1:
            pass
        else:
            return ACLManager.loadError()


        extra_args = {}
        extra_args['function'] = 'InitiateBackup'
        extra_args['website'] = Selectedwebsite
        extra_args['domain'] = Selectedwebsite
        extra_args['BasePath'] = '/home/backup'
        extra_args['BackendName'] = Selectedrepo
        extra_args['BackupData'] = data['websiteData'] if 'websiteData' in data else False
        extra_args['BackupEmails'] = data['websiteEmails'] if 'websiteEmails' in data else False
        extra_args['BackupDatabase'] = data['websiteDatabases'] if 'websiteDatabases' in data else False

        background = CPBackupsV2(extra_args)
        background.start()

        # background = CPBackupsV2({'domain': Selectedwebsite, 'BasePath': '/home/backup', 'BackupDatabase': 1, 'BackupData': 1,
        #      'BackupEmails': 1, 'BackendName': Selectedrepo, 'function': 'InitiateBackup', })
        # background.start()

        time.sleep(2)

        data_ret = {'status': 1, 'installStatus': 1, 'error_message': 'None',}
        json_data = json.dumps(data_ret)
        return HttpResponse(json_data)

    except BaseException as msg:
        data_ret = {'status': 0, 'installStatus': 0, 'error_message': str(msg)}
        json_data = json.dumps(data_ret)
        return HttpResponse(json_data)

# The Backup V2 pages ask for the progress of a job every second. The add-on,
# once confirmed, is taken as active by this request for an hour.
V2_PROGRESS_ADDON_SECONDS = 3600


def CreateV2BackupStatus(request):
    try:
        userID = request.session['userID']
        if not entitlement_remembered(request, 'all', V2_PROGRESS_ADDON_SECONDS, 'backupV2AddonConfirmed'):
            # "abort" ends the page's questions; a job that is running goes on.
            return HttpResponse(json.dumps({
                'status': 0, 'abort': 1, 'installStatus': 0, 'installationProgress': "0",
                'error_message': 'An active Backup V2 entitlement is required to see the progress of a job. '
                                 'A job that is already running goes on.'}))
        bm = BackupManager()
        return bm.CreateV2BackupStatus(userID, json.loads(request.body))
    except KeyError:
        return redirect(loadLoginPage)

def RestoreV2backupSite(request):
    try:
        userID = request.session['userID']
        bm = BackupManager()
        return bm.RestoreV2backupSite(request, userID)
    except KeyError:
        return redirect(loadLoginPage)

@premium_entitlement_required('all', label='Backup V2', flags=('installStatus', 'fetchStatus'))
def RestorePathV2(request):
    try:
        userID = request.session['userID']
        data = json.loads(request.body)
        SnapShotId = data['snapshotid']
        Path = data['path']
        Selectedwebsite = data['selwebsite']
        Selectedrepo = data['selectedrepo']

        currentACL = ACLManager.loadedACL(userID)
        admin = Administrator.objects.get(pk=userID)

        # The Backup V2 pages ask for "Create Backup"; so does what they send.
        if currentACL['admin'] != 1 and currentACL.get('createBackup') != 1:
            return ACLManager.loadErrorJson('installStatus', 0)

        if ACLManager.checkOwnership(str(Selectedwebsite), admin, currentACL) == 1:
            pass
        else:
            return ACLManager.loadError()

        extra_args = {}
        extra_args['function'] = 'InitiateRestore'
        extra_args['website'] = Selectedwebsite
        extra_args['domain'] = Selectedwebsite
        extra_args['BasePath'] = '/home/backup'
        extra_args['BackendName'] = Selectedrepo
        extra_args['path'] = Path
        extra_args['snapshotid'] = SnapShotId
        # extra_args['BackupData'] = data['websiteData'] if 'websiteData' in data else False
        # extra_args['BackupEmails'] = data['websiteEmails'] if 'websiteEmails' in data else False
        # extra_args['BackupDatabase'] = data['websiteDatabases'] if 'websiteDatabases' in data else False


        background = CPBackupsV2(extra_args)
        background.start()

        # vm = CPBackupsV2({'domain': Selectedwebsite, 'BackendName': Selectedrepo, "function": "", 'BasePath': '/home/backup'})
        # status = vm.InitiateRestore(SnapShotId, Path)

        data_ret = {'status': 1, 'installStatus': 1, 'error_message': 'None',}
        json_data = json.dumps(data_ret)
        return HttpResponse(json_data)

    except BaseException as msg:
        data_ret = {'status': 0, 'installStatus': 0, 'error_message': str(msg)}
        json_data = json.dumps(data_ret)
        return HttpResponse(json_data)

@premium_entitlement_required('all', label='Backup V2', flags=('installStatus', 'fetchStatus'))
def DeleteSnapshotV2Final(request):
    try:
        userID = request.session['userID']
        data = json.loads(request.body)
        SnapShotId = data['snapshotid']
        Selectedwebsite = data['selwebsite']
        Selectedrepo = data['selectedrepo']

        currentACL = ACLManager.loadedACL(userID)
        admin = Administrator.objects.get(pk=userID)

        # The Backup V2 pages ask for "Create Backup"; so does what they send.
        if currentACL['admin'] != 1 and currentACL.get('createBackup') != 1:
            return ACLManager.loadErrorJson('installStatus', 0)

        if ACLManager.checkOwnership(str(Selectedwebsite), admin, currentACL) == 1:
            pass
        else:
            return ACLManager.loadError()

        extra_args = {}
        extra_args['function'] = 'InitiateRestore'
        extra_args['website'] = Selectedwebsite
        extra_args['domain'] = Selectedwebsite
        extra_args['BasePath'] = '/home/backup'
        extra_args['BackendName'] = Selectedrepo
        extra_args['snapshotid'] = SnapShotId
        # extra_args['BackupData'] = data['websiteData'] if 'websiteData' in data else False
        # extra_args['BackupEmails'] = data['websiteEmails'] if 'websiteEmails' in data else False
        # extra_args['BackupDatabase'] = data['websiteDatabases'] if 'websiteDatabases' in data else False


        background = CPBackupsV2(extra_args)
        background.DeleteSnapshots(SnapShotId)

        # vm = CPBackupsV2({'domain': Selectedwebsite, 'BackendName': Selectedrepo, "function": "", 'BasePath': '/home/backup'})
        # status = vm.InitiateRestore(SnapShotId, Path)

        data_ret = {'status': 1, 'installStatus': 1, 'error_message': 'None',}
        json_data = json.dumps(data_ret)
        return HttpResponse(json_data)

    except BaseException as msg:
        data_ret = {'status': 0, 'installStatus': 0, 'error_message': str(msg)}
        json_data = json.dumps(data_ret)
        return HttpResponse(json_data)

@premium_entitlement_required('all', label='Backup V2', flags=('installStatus', 'fetchStatus'))
def selectwebsiteRetorev2(request):
    try:
        userID = request.session['userID']
        data = json.loads(request.body)
        Selectedwebsite = data['Selectedwebsite']

        currentACL = ACLManager.loadedACL(userID)
        admin = Administrator.objects.get(pk=userID)

        # The Backup V2 pages ask for "Create Backup"; so does what they send.
        if currentACL['admin'] != 1 and currentACL.get('createBackup') != 1:
            return ACLManager.loadErrorJson('fetchStatus', 0)

        if ACLManager.checkOwnership(str(Selectedwebsite), admin, currentACL) == 1:
            pass
        else:
            return ACLManager.loadError()

        obj = Websites.objects.get(domain = str(Selectedwebsite))
        #/home/cyberpanel.net/.config/rclone/rclone.conf
        path = '/home/%s/.config/rclone/rclone.conf' %(obj.domain)

        # The file lies in the site's own home: it is read as that user.
        command = 'cat %s'%(path)
        result = pu.outputExecutioner(command, obj.externalApp)
        matches = repository_names(result)
        final_json = json.dumps({'status': 1, 'fetchStatus': 1,
                                 'error_message': "None", "data": matches})
        return HttpResponse(final_json)


        # final_json = json.dumps({'status': 1, 'fetchStatus': 1, 'error_message': "None", "data": 1})
        # return HttpResponse(final_json)
    except BaseException as msg:
        final_dic = {'status': 0, 'fetchStatus': 0, 'error_message': str(msg)}
        final_json = json.dumps(final_dic)
        return HttpResponse(final_json)

@premium_entitlement_required('all', label='Backup V2', flags=('installStatus', 'fetchStatus'))
def ConfigureSftpV2Backup(request):
    try:
        userID = request.session['userID']
        data = json.loads(request.body)
        Selectedwebsite = data['Selectedwebsite']
        sfptpasswd = data['sfptpasswd']
        hostName = data['hostName']
        UserName = data['UserName']
        Repo_Name = data['Repo_Name']
        #sshPort = data['sshPort']
        currentACL = ACLManager.loadedACL(userID)
        admin = Administrator.objects.get(pk=userID)

        # The Backup V2 pages ask for "Create Backup"; so does what they send.
        if currentACL['admin'] != 1 and currentACL.get('createBackup') != 1:
            return ACLManager.loadErrorJson('fetchStatus', 0)

        if ACLManager.checkOwnership(str(Selectedwebsite), admin, currentACL) == 1:
            pass
        else:
            return ACLManager.loadError()

        req_data = {}
        req_data['name'] = 'SFTP'
        req_data['host'] = hostName
        req_data['user'] = UserName
        req_data['password'] = sfptpasswd
        req_data['Repo_Name'] = Repo_Name

        try:
            req_data['sshPort'] = data['sshPort']
        except:
            req_data['sshPort'] = '22'


        cpbuv2 = CPBackupsV2(
            {'domain': Selectedwebsite, 'BasePath': '/home/backup', 'BackupDatabase': 1, 'BackupData': 1,
             'BackupEmails': 1, 'BackendName': 'SFTP', 'function': None})

        status, message = cpbuv2.SetupRcloneBackend(CPBackupsV2.SFTP, req_data)

        from plogical.processUtilities import ProcessUtilities

        if os.path.exists(ProcessUtilities.debugPath):
            logging.writeToFile(f'Response from SetupRcloneBackend is {str(status)} and message {str(message)}')

        if status == 0:
            data_ret = {'status': 0, 'error_message': message}
            json_data = json.dumps(data_ret)
            return HttpResponse(json_data)

        # return ConfigureV2Backup(request)

        final_json = json.dumps({'status': 1, 'fetchStatus': 1, 'error_message': "None", "data": None})
        return HttpResponse(final_json)


    except BaseException as msg:
        final_dic = {'status': 0, 'fetchStatus': 0, 'error_message': str(msg)}
        final_json = json.dumps(final_dic)
        return HttpResponse(final_json)

@premium_entitlement_required('all', label='Backup V2', flags=('installStatus', 'fetchStatus'))
def selectwebsiteCreatev2(request):
    try:
        userID = request.session['userID']
        data = json.loads(request.body)
        Selectedwebsite = data['Selectedwebsite']

        currentACL = ACLManager.loadedACL(userID)
        admin = Administrator.objects.get(pk=userID)

        # The Backup V2 pages ask for "Create Backup"; so does what they send.
        if currentACL['admin'] != 1 and currentACL.get('createBackup') != 1:
            return ACLManager.loadErrorJson('fetchStatus', 0)

        if ACLManager.checkOwnership(str(Selectedwebsite), admin, currentACL) == 1:
            pass
        else:
            return ACLManager.loadError()

        obj = Websites.objects.get(domain = str(Selectedwebsite))
        #/home/cyberpanel.net/.config/rclone/rclone.conf
        path = '/home/%s/.config/rclone/rclone.conf' %(obj.domain)

        # The file lies in the site's own home: it is read as that user.
        command = 'cat %s'%(path)
        CurrentContent = pu.outputExecutioner(command, obj.externalApp)

        # The schedule file is found by the name the website is stored under.
        status, currentSchedules = CPBackupsV2.FetchCurrentSchedules(obj.domain)


        matches = repository_names(CurrentContent)
        final_json = json.dumps({'status': 1, 'fetchStatus': 1,
                                 'error_message': "None", "data": matches,
                                 'currentSchedules': currentSchedules})
        return HttpResponse(final_json)


        # logging.writeToFile(str(CurrentContent))
        # final_json = json.dumps({'status': 1, 'fetchStatus': 1, 'error_message': "None", "data": None})
        # return HttpResponse(final_json)
        #


    except BaseException as msg:
        final_dic = {'status': 0, 'fetchStatus': 0, 'error_message': str(msg)}
        final_json = json.dumps(final_dic)
        return HttpResponse(final_json)

@premium_entitlement_required('all', label='Backup V2', flags=('installStatus', 'fetchStatus'))
def selectreporestorev2(request):
    try:
        userID = request.session['userID']
        data = json.loads(request.body)
        Selectedrepo = data['Selectedrepo']
        Selectedwebsite= data['Selectedwebsite']
        currentACL = ACLManager.loadedACL(userID)
        admin = Administrator.objects.get(pk=userID)

        # The Backup V2 pages ask for "Create Backup"; so does what they send.
        if currentACL['admin'] != 1 and currentACL.get('createBackup') != 1:
            return ACLManager.loadErrorJson('fetchStatus', 0)

        if ACLManager.checkOwnership(str(Selectedwebsite), admin, currentACL) == 1:
            pass
        else:
            return ACLManager.loadError()


        # f'rustic -r testremote snapshots --password "" --json 2>/dev/null'
        # final_json = json.dumps({'status': 0, 'fetchStatus': 1, 'error_message': Selectedrepo })
        # return HttpResponse(final_json)

        vm = CPBackupsV2({'domain': Selectedwebsite, 'BackendName': Selectedrepo, "function":""})
        status, data = vm.FetchSnapShots()

        if status == 1:
            # The repository is the website account's own: the page gets the
            # snapshots' identifiers, times and restorable paths, as plain values.
            data = listed_snapshots(data, vm.website.domain)
            final_json = json.dumps({'status': 1, 'fetchStatus': 1, 'error_message': "None", "data": data})
            return HttpResponse(final_json)
        else:
            # final_json = json.dumps({'status': 0, 'fetchStatus': 1, 'error_message': ac,})
            final_json = json.dumps({'status': 0, 'fetchStatus': 1, 'error_message': 'Cannot Find!',})
            return HttpResponse(final_json)


    except BaseException as msg:
        final_dic = {'status': 0, 'fetchStatus': 0, 'error_message': str(msg)}
        final_json = json.dumps(final_dic)
        return HttpResponse(final_json)

def schedulev2Backups(request):
    try:
        userID = request.session['userID']
        bm = BackupManager()
        return bm.schedulev2Backups(request, userID)
    except KeyError:
        return redirect(loadLoginPage)

def DeleteScheduleV2(request):
    try:
        userID = request.session['userID']
        data = json.loads(request.body)
        Selectedwebsite = data['Selectedwebsite']
        repo = data['repo']
        frequency = data['frequency']
        websiteData = data['websiteData']
        websiteDatabases = data['websiteDatabases']
        websiteEmails = data['websiteEmails']

        currentACL = ACLManager.loadedACL(userID)
        admin = Administrator.objects.get(pk=userID)

        # The Backup V2 pages ask for "Create Backup"; so does what they send.
        if currentACL['admin'] != 1 and currentACL.get('createBackup') != 1:
            return ACLManager.loadErrorJson('fetchStatus', 0)

        if ACLManager.checkOwnership(str(Selectedwebsite), admin, currentACL) == 1:
            pass
        else:
            return ACLManager.loadError()

        # The schedule file is found by the name the website is stored under.
        Selectedwebsite = Websites.objects.get(domain=str(Selectedwebsite)).domain

        status, message = CPBackupsV2.DeleteSchedule(Selectedwebsite, repo, frequency, websiteData, websiteDatabases, websiteEmails)

        final_dic = {'status': 1, 'error_message': message}
        final_json = json.dumps(final_dic)
        return HttpResponse(final_json)

        # final_json = json.dumps({'status': 1, 'fetchStatus': 1, 'error_message': "None", "data": None})
        # return HttpResponse(final_json)


    except BaseException as msg:
        final_dic = {'status': 0, 'fetchStatus': 0, 'error_message': str(msg)}
        final_json = json.dumps(final_dic)
        return HttpResponse(final_json)

@premium_entitlement_required('all', label='Backup V2', flags=('installStatus', 'fetchStatus'))
def CreateScheduleV2(request):
    try:
        userID = request.session['userID']
        data = json.loads(request.body)
        Selectedwebsite = data['Selectedwebsite']
        repo = data['repo']
        frequency = data['frequency']
        retention = data['retention']
        websiteData = data['websiteData'] if 'websiteData' in data else False
        websiteDatabases = data['websiteDatabases'] if 'websiteDatabases' in data else False
        websiteEmails = data['websiteEmails'] if 'websiteEmails' in data else False

        #
        # extra_args['BackupData'] = data['websiteData'] if 'websiteData' in data else False
        # extra_args['BackupEmails'] = data['websiteEmails'] if 'websiteEmails' in data else False
        # extra_args['BackupDatabase'] = data['websiteDatabases'] if 'websiteDatabases' in data else False

        currentACL = ACLManager.loadedACL(userID)
        admin = Administrator.objects.get(pk=userID)

        # The Backup V2 pages ask for "Create Backup"; so does what they send.
        if currentACL['admin'] != 1 and currentACL.get('createBackup') != 1:
            return ACLManager.loadErrorJson('fetchStatus', 0)

        if ACLManager.checkOwnership(str(Selectedwebsite), admin, currentACL) == 1:
            pass
        else:
            return ACLManager.loadError()

        # The schedule file is found by the name the website is stored under.
        Selectedwebsite = Websites.objects.get(domain=str(Selectedwebsite)).domain

        status, message = CPBackupsV2.CreateScheduleV2(Selectedwebsite, repo, frequency, websiteData, websiteDatabases, websiteEmails, retention)

        final_dic = {'status': 1, 'error_message': message}
        final_json = json.dumps(final_dic)
        return HttpResponse(final_json)

        # final_json = json.dumps({'status': 1, 'fetchStatus': 1, 'error_message': "None", "data": None})
        # return HttpResponse(final_json)


    except BaseException as msg:
        final_dic = {'status': 0, 'fetchStatus': 0, 'error_message': str(msg)}
        final_json = json.dumps(final_dic)
        return HttpResponse(final_json)



def DeleteV2BackupButton(request):
    try:
        userID = request.session['userID']
        data = json.loads(request.body)
        Selectedwebsite = data['Selectedwebsite']
        repo = data['Selectedrepo']

        currentACL = ACLManager.loadedACL(userID)
        admin = Administrator.objects.get(pk=userID)

        # The Backup V2 pages ask for "Create Backup"; so does what they send.
        if currentACL['admin'] != 1 and currentACL.get('createBackup') != 1:
            return ACLManager.loadErrorJson('fetchStatus', 0)

        if ACLManager.checkOwnership(str(Selectedwebsite), admin, currentACL) == 1:
            pass
        else:
            return ACLManager.loadError()


        obj = Websites.objects.get(domain=str(Selectedwebsite))
        usr= obj.externalApp

        # The storage settings are found by the name the website is stored under.
        status, message = CPBackupsV2.DeleteRepoScheduleV2(obj.domain, repo, usr)

        if status == 1:
            final_dic = {'status': 1, 'error_message': message}
            final_json = json.dumps(final_dic)
            return HttpResponse(final_json)
        else:
            final_dic = {'status': 0, 'error_message': message}
            final_json = json.dumps(final_dic)
            return HttpResponse(final_json)

        # final_json = json.dumps({'status': 1, 'fetchStatus': 1, 'error_message': "None", "data": None})
        # return HttpResponse(final_json)


    except BaseException as msg:
        final_dic = {'status': 0, 'fetchStatus': 0, 'error_message': str(msg)}
        final_json = json.dumps(final_dic)
        return HttpResponse(final_json)
