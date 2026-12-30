#!/usr/local/CyberCP/bin/python
import os
import os.path
import shlex
import subprocess
import sys
import requests
sys.path.append('/usr/local/CyberCP')
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "CyberCP.settings")

import django

try:
    django.setup()
except:
    pass
import threading as multi
from plogical.processUtilities import ProcessUtilities
from .models import IncJob, JobSnapshots
from .destinations import is_offered
from .resticOutput import extract_snapshot_id
from . import mailArchive
from websiteFunctions.models import Websites
import plogical.randomPassword as randomPassword
from plogical.CyberCPLogFileWriter import CyberCPLogFileWriter as logging
import plogical.mysqlUtilities as mysqlUtilities
import json
from django.shortcuts import HttpResponse

try:
    from plogical.virtualHostUtilities import virtualHostUtilities
    from plogical.mailUtilities import mailUtilities
except:
    pass


def dump_database_name(path):
    """The database a dump file holds: its file name without the `.sql` ending."""
    name = path.split('/')[-1]
    return name[:-len('.sql')] if name.endswith('.sql') else name


class IncJobs(multi.Thread):

    def __init__(self, function, extraArgs):
        multi.Thread.__init__(self)
        self.function = function
        self.extraArgs = extraArgs
        self.repoPath = ''
        self.passwordFile = ''
        self.statusPath = ''
        self.website = ''
        self.backupDestinations = ''
        self.jobid = 0
        self.metaPath = ''
        self.path = ''
        self.reconstruct = ''

    def run(self):

        if self.function == 'createBackup':
            self.createBackup()
        elif self.function == 'restorePoint':
            self.restorePoint()
        elif self.function == 'remoteRestore':
            self.restorePoint()

    def getRemoteBackups(self):
        # The password and the destination come with the request: each is one
        # word of the command, whatever it holds.
        if self.backupDestinations[:4] == 'sftp':
            path = '/home/backup/%s' % (self.website)
            command = 'export RESTIC_PASSWORD=%s PATH=${PATH}:/usr/bin && restic -r %s snapshots' % (
                shlex.quote(str(self.passwordFile)), shlex.quote('%s:%s' % (self.backupDestinations, path)))
            return ProcessUtilities.outputExecutioner(command, self.externalApp).split('\n')
        else:
            key, secret = self.getAWSData()
            command = 'export RESTIC_PASSWORD=%s AWS_ACCESS_KEY_ID=%s AWS_SECRET_ACCESS_KEY=%s  && restic -r s3:s3.amazonaws.com/%s snapshots' % (
                shlex.quote(str(self.passwordFile)), key, secret, self.website)
            return ProcessUtilities.outputExecutioner(command, self.externalApp).split('\n')

    def fetchCurrentBackups(self):
        try:
            self.website = self.extraArgs['website']
            self.backupDestinations = self.extraArgs['backupDestinations']
            self.passwordFile = self.extraArgs['password']

            result = self.getRemoteBackups()

            activator = 0
            json_data = []
            if result[0].find('unable to open config file') == -1:
                for items in reversed(result):

                    if items.find('---------------') > -1:
                        if activator == 0:
                            activator = 1
                            continue
                        else:
                            activator = 0

                    if activator:
                        entry = items.split(' ')
                        json_data.append({'id': entry[0],
                                          'date': "%s %s" % (entry[2], entry[3]),
                                          'host': entry[5],
                                          'path': entry[-1]
                                          })
            final_json = json.dumps({'status': 1, 'error_message': "None", "data": json_data})
            return HttpResponse(final_json)

        except BaseException as msg:
            logging.writeToFile(str(msg))

    ## Find restore path

    def findRestorePath(self):

        if ProcessUtilities.decideDistro() == ProcessUtilities.centos or ProcessUtilities.decideDistro() == ProcessUtilities.cent8 \
                or ProcessUtilities.decideDistro() == ProcessUtilities.ubuntu20:
            self.restoreTarget = '/'
            return 1
        else:
            if self.jobid.type[:8] == 'database':
                self.restoreTarget = '/usr/local/CyberCP/tmp/'
            elif self.jobid.type[:4] == 'data':
                self.restoreTarget = '/home/'
            elif self.jobid.type[:5] == 'email':
                self.restoreTarget = '/home/vmail/'
            elif self.jobid.type[:4] == 'meta':
                self.restoreTarget = '/home/%s/' % (self.website)

    ####

    def getAWSData(self):
        key = self.backupDestinations.split('/')[-1]
        path = '/home/cyberpanel/aws/%s' % (key)
        secret = open(path, 'r').read()
        # Both are written into command lines: each stays one word there.
        return shlex.quote(key), shlex.quote(secret)

    ## Last argument delete is set when the snapshot is to be deleted from this repo, when this argument is set, any preceding argument is not used

    def awsFunction(self, fType, backupPath=None, snapshotID=None, bType=None, delete=None):
        try:
            if fType == 'backup':
                key, secret = self.getAWSData()

                # Define our excludes file for use with restic
                backupExcludesFile = '/home/%s/backup-exclude.conf' % (self.website.domain)
                resticBackupExcludeCMD = ' --exclude-file=%s' % (backupExcludesFile)

                command = f'AWS_ACCESS_KEY_ID=%s AWS_SECRET_ACCESS_KEY=%s restic -r s3:s3.amazonaws.com/%s backup %s --password-file %s --exclude /home/{self.website.domain}/logs --exclude /home/%s/backup --exclude /home/%s/incbackup' % (
                    key, secret, self.website.domain, shlex.quote(backupPath), self.passwordFile, self.website.domain, self.website.domain)

                # If /home/%s/backup-exclude.conf file exists lets pass this to restic by appending the command to end.
                if os.path.isfile(backupExcludesFile):
                    command = command + resticBackupExcludeCMD
                result = ProcessUtilities.outputExecutioner(command, self.externalApp)

                if result.find('saved') == -1:
                    logging.statusWriter(self.statusPath, '%s. [5009].' % (result), 1)
                    return 0

                snapShotid = extract_snapshot_id(result)

                if os.path.exists(ProcessUtilities.debugPath):
                    logging.writeToFile(f'Snapshot id {snapShotid} from result {result}.')


                if bType == 'database':
                    newSnapshot = JobSnapshots(job=self.jobid,
                                               type='%s:%s' % (bType, dump_database_name(backupPath)),
                                               snapshotid=snapShotid,
                                               destination=self.backupDestinations)
                else:
                    newSnapshot = JobSnapshots(job=self.jobid, type='%s:%s' % (bType, backupPath),
                                               snapshotid=snapShotid,
                                               destination=self.backupDestinations)
                newSnapshot.save()
                return 1
            else:
                if self.reconstruct == 'remote':
                    self.backupDestinations = self.backupDestinations

                    key, secret = self.getAWSData()

                    # The password and the snapshot come with the request:
                    # each is one word of the command, whatever it holds.
                    command = 'export RESTIC_PASSWORD=%s AWS_ACCESS_KEY_ID=%s AWS_SECRET_ACCESS_KEY=%s  && restic -r s3:s3.amazonaws.com/%s restore %s --target %s' % (
                        shlex.quote(str(self.passwordFile)),
                        key, secret, self.website, shlex.quote(str(snapshotID)), self.restoreTarget)

                    result = ProcessUtilities.outputExecutioner(command, self.externalApp)

                    if result.find('restoring') == -1:
                        logging.statusWriter(self.statusPath, 'Failed: %s. [5009]' % (result), 1)
                        return 0
                elif delete:

                    self.backupDestinations = self.jobid.destination

                    key, secret = self.getAWSData()

                    command = 'AWS_ACCESS_KEY_ID=%s AWS_SECRET_ACCESS_KEY=%s restic -r s3:s3.amazonaws.com/%s forget %s --password-file %s' % (
                        key, secret, self.website, snapshotID, self.passwordFile)

                    result = ProcessUtilities.outputExecutioner(command, self.externalApp)

                    if result.find('removed snapshot') > -1 or result.find('deleted') > -1:
                        pass
                    else:
                        logging.statusWriter(self.statusPath, 'Failed: %s. [5009]' % (result), 1)
                        return 0

                    command = 'AWS_ACCESS_KEY_ID=%s AWS_SECRET_ACCESS_KEY=%s restic -r s3:s3.amazonaws.com/%s prune --password-file %s' % (
                        key, secret, self.website, self.passwordFile)

                    ProcessUtilities.outputExecutioner(command, self.externalApp)
                else:
                    self.backupDestinations = self.jobid.destination

                    key, secret = self.getAWSData()

                    command = 'AWS_ACCESS_KEY_ID=%s AWS_SECRET_ACCESS_KEY=%s restic -r s3:s3.amazonaws.com/%s restore %s --password-file %s --target %s' % (
                        key, secret, self.website, snapshotID, self.passwordFile, self.restoreTarget)

                    result = ProcessUtilities.outputExecutioner(command, self.externalApp)

                    if result.find('restoring') == -1:
                        logging.statusWriter(self.statusPath, 'Failed: %s. [5009]' % (result), 1)
                        return 0

                return 1
        except BaseException as msg:
            logging.statusWriter(self.statusPath, "%s [88][5009]" % (str(msg)), 1)
            return 0

    ## Last argument delete is set when the snapshot is to be deleted from this repo, when this argument is set, any preceding argument is not used

    def localFunction(self, backupPath, type, restore=None, delete=None):

        if restore == None:
            # Define our excludes file for use with restic
            backupExcludesFile = '/home/%s/backup-exclude.conf' % (self.website.domain)
            resticBackupExcludeCMD = ' --exclude-file=%s' % (backupExcludesFile)

            command = 'restic -r %s backup %s --password-file %s --exclude %s --exclude /home/%s/backup --exclude /home/%s/logs' % (
                self.repoPath, shlex.quote(backupPath), self.passwordFile, self.repoPath,
                self.website.domain, self.website.domain)
            # If /home/%s/backup-exclude.conf file exists lets pass this to restic by appending the command to end.
            if os.path.isfile(backupExcludesFile):
                command = command + resticBackupExcludeCMD
            result = ProcessUtilities.outputExecutioner(command, self.externalApp)

            if result.find('saved') == -1:
                logging.statusWriter(self.statusPath, '%s. [5009].' % (result), 1)
                return 0

            snapShotid = extract_snapshot_id(result)

            if type == 'database':
                newSnapshot = JobSnapshots(job=self.jobid,
                                           type='%s:%s' % (type, dump_database_name(backupPath)),
                                           snapshotid=snapShotid,
                                           destination=self.backupDestinations)
            else:
                newSnapshot = JobSnapshots(job=self.jobid, type='%s:%s' % (type, backupPath), snapshotid=snapShotid,
                                           destination=self.backupDestinations)
            newSnapshot.save()
            return 1
        elif delete:

            repoLocation = '/home/%s/incbackup' % (self.website)

            command = 'restic -r %s forget %s --password-file %s' % (repoLocation, self.jobid.snapshotid, self.passwordFile)
            result = ProcessUtilities.outputExecutioner(command, self.externalApp)

            if result.find('removed snapshot') > -1 or result.find('deleted') > -1:
                pass
            else:
                logging.statusWriter(self.statusPath, 'Failed: %s. [5009]' % (result), 1)
                return 0

            command = 'restic -r %s prune --password-file %s' % (repoLocation, self.passwordFile)
            ProcessUtilities.outputExecutioner(command, self.externalApp)

            return 1
        else:
            repoLocation = '/home/%s/incbackup' % (self.website)
            command = 'restic -r %s restore %s --target %s --password-file %s' % (
                repoLocation, self.jobid.snapshotid, self.restoreTarget, self.passwordFile)

            result = ProcessUtilities.outputExecutioner(command, self.externalApp)

            if result.find('restoring') == -1:
                logging.statusWriter(self.statusPath, 'Failed: %s. [5009]' % (result), 1)
                return 0

            return 1

    ## Last argument delete is set when the snapshot is to be deleted from this repo, when this argument is set, any preceding argument is not used

    def sftpFunction(self, backupPath, type, restore=None, delete=None):
        # SFTP repositories are not served. The job is told so: a step that
        # ends without a word leaves whoever waits for the job waiting.
        logging.statusWriter(self.statusPath,
                             'Incremental backups do not work with an SFTP destination in this version. [5009]', 1)
        return 0
        if restore == None:
            # Define our excludes file for use with restic
            backupExcludesFile = '/home/%s/backup-exclude.conf' % (self.website.domain)
            resticBackupExcludeCMD = ' --exclude-file=%s' % (backupExcludesFile)
            remotePath = '/home/backup/%s' % (self.website.domain)
            command = 'export PATH=${PATH}:/usr/bin && restic -r %s:%s backup %s --password-file %s --exclude %s --exclude /home/%s/backup --exclude /home/%s/logs' % (
                self.backupDestinations, remotePath, shlex.quote(backupPath), self.passwordFile,
                self.repoPath, self.website.domain, self.website.domain)
            # If /home/%s/backup-exclude.conf file exists lets pass this to restic by appending the command to end.
            if os.path.isfile(backupExcludesFile):
                command = command + resticBackupExcludeCMD
            result = ProcessUtilities.outputExecutioner(command, self.externalApp)

            if result.find('saved') == -1:
                logging.statusWriter(self.statusPath, '%s. [5009].' % (result), 1)
                return 0

            snapShotid = extract_snapshot_id(result)

            if type == 'database':
                newSnapshot = JobSnapshots(job=self.jobid,
                                           type='%s:%s' % (type, dump_database_name(backupPath)),
                                           snapshotid=snapShotid,
                                           destination=self.backupDestinations)
            else:
                newSnapshot = JobSnapshots(job=self.jobid, type='%s:%s' % (type, backupPath), snapshotid=snapShotid,
                                           destination=self.backupDestinations)
            newSnapshot.save()
            return 1
        elif delete:
            repoLocation = '/home/backup/%s' % (self.website)
            command = 'export PATH=${PATH}:/usr/bin && restic -r %s:%s forget %s --password-file %s' % (
                self.jobid.destination, repoLocation, self.jobid.snapshotid, self.passwordFile)
            result = ProcessUtilities.outputExecutioner(command, self.externalApp)

            if result.find('removed snapshot') > -1 or result.find('deleted') > -1:
                pass
            else:
                logging.statusWriter(self.statusPath, 'Failed: %s. [5009]' % (result), 1)
                return 0

            command = 'export PATH=${PATH}:/usr/bin && restic -r %s:%s prune --password-file %s' % (self.jobid.destination, repoLocation, self.passwordFile)
            ProcessUtilities.outputExecutioner(command, self.externalApp)
        else:
            if self.reconstruct == 'remote':
                repoLocation = '/home/backup/%s' % (self.website)
                command = 'export RESTIC_PASSWORD=%s PATH=${PATH}:/usr/bin && restic -r %s:%s restore %s --target %s' % (
                    self.passwordFile,
                    self.backupDestinations, repoLocation, self.jobid, self.restoreTarget)
                result = ProcessUtilities.outputExecutioner(command, self.externalApp)
                if result.find('restoring') == -1:
                    logging.statusWriter(self.statusPath, 'Failed: %s. [5009]' % (result), 1)
                    return 0
            else:
                repoLocation = '/home/backup/%s' % (self.website)
                command = 'export PATH=${PATH}:/usr/bin && restic -r %s:%s restore %s --target %s --password-file %s' % (
                    self.jobid.destination, repoLocation, self.jobid.snapshotid, self.restoreTarget, self.passwordFile)
                result = ProcessUtilities.outputExecutioner(command, self.externalApp)
                if result.find('restoring') == -1:
                    logging.statusWriter(self.statusPath, 'Failed: %s. [5009]' % (result), 1)
                    return 0

            return 1

    def restoreData(self):
        try:

            if self.reconstruct == 'remote':
                if self.backupDestinations[:4] == 'sftp':
                    if self.sftpFunction('none', 'none', 1) == 0:
                        return 0
                else:
                    if self.awsFunction('restore', '', self.jobid) == 0:
                        return 0
            else:
                if self.jobid.destination == 'local':
                    return self.localFunction('none', 'none', 1)
                elif self.jobid.destination[:4] == 'sftp':
                    return self.sftpFunction('none', 'none', 1)
                else:
                    return self.awsFunction('restore', '', self.jobid.snapshotid)

            return 1

        except BaseException as msg:
            logging.statusWriter(self.statusPath, "%s [138][5009]" % (str(msg)), 1)
            return 0

    def databaseOfDump(self, fileName):
        """The database a dump file is restored into; it must be one of this website's own."""
        from databases.models import Databases
        name = dump_database_name(fileName)
        website = getattr(self.website, 'domain', self.website)
        if not Databases.objects.filter(dbName=name, website__domain=website).exists():
            raise BaseException('The database %s does not belong to %s.' % (name, website))
        return name

    def noteKeptObjects(self, restored, database):
        """Say so when the data is restored but views, triggers or routines stay with the locked import account."""
        if restored == 2:
            logging.statusWriter(self.statusPath,
                                 'Database %s was restored. Its views, triggers or routines could not be given to '
                                 'the database user and belong to a locked import account; see the CyberPanel main '
                                 'log.' % database, 1)

    def restoreDatabase(self):
        try:

            if self.reconstruct == 'remote':
                # The name comes with the request: nothing is fetched or
                # loaded unless the database is this website's.
                database = self.databaseOfDump(self.path.split('/')[-1])

                if self.backupDestinations[:4] == 'sftp':
                    if self.sftpFunction('none', 'none', 1) == 0:
                        return 0
                else:
                    if self.awsFunction('restore', '', self.jobid) == 0:
                        return 0

                ## Restore proper permissions

                command = 'chown cyberpanel:cyberpanel /home/cyberpanel'
                ProcessUtilities.executioner(command)

                # Database dumps pass through this directory: it stays closed
                # to every other account.
                command = 'chmod 700 /home/cyberpanel'
                ProcessUtilities.executioner(command)

                ##

                restored = mysqlUtilities.mysqlUtilities.restoreDatabaseBackup(database,
                                                                                 '/usr/local/CyberCP/tmp', 'dummy', 'dummy')
                if restored == 0:
                    raise BaseException
                self.noteKeptObjects(restored, database)
            else:

                database = self.databaseOfDump(self.jobid.type.split(':')[1])

                if self.jobid.destination == 'local':
                    if self.localFunction('none', 'none', 1) == 0:
                        return 0
                elif self.jobid.destination[:4] == 'sftp':
                    if self.sftpFunction('none', 'none', 1) == 0:
                        return 0
                else:
                    if self.awsFunction('restore', '', self.jobid.snapshotid) == 0:
                        return 0


                restored = mysqlUtilities.mysqlUtilities.restoreDatabaseBackup(database,
                                                                                 '/home/%s' % (self.website), 'dummy', 'dummy')
                if restored == 0:
                    raise BaseException('Can not restore database backup.')
                self.noteKeptObjects(restored, database)

            try:
                if self.reconstruct == 'remote':
                    os.remove('/usr/local/CyberCP/tmp/%s' % (self.path.split('/')[-1]))
                else:
                    os.remove('/usr/local/CyberCP/tmp/%s.sql' % (self.jobid.type.split(':')[1]))
                    os.remove('/home/%s/%s.sql' % (self.website.domain, self.jobid.type.split(':')[1]))
            except BaseException as msg:
                logging.writeToFile(str(msg))

            return 1

        except BaseException as msg:
            logging.statusWriter(self.statusPath, "%s [160][5009]" % (str(msg)), 1)
            return 0

    def mailRepository(self, destination, domain):
        """The repository of a website as restic is told it, and the stored AWS key it needs, if any."""
        if destination == 'local':
            return '/home/%s/incbackup' % domain, None
        return 's3:s3.amazonaws.com/%s' % domain, destination.split('/')[-1]

    def restoreEmail(self):
        """Bring the mail of a snapshot back. It is done only when the mail helper says so."""
        typedPassword = None
        try:
            domain = getattr(self.website, 'domain', self.website)

            if self.reconstruct == 'remote':
                destination, snapshot = self.backupDestinations, self.jobid
            else:
                destination, snapshot = self.jobid.destination, self.jobid.snapshotid

            if destination[:4] == 'sftp':
                return self.sftpFunction('none', 'none', 1)

            if self.reconstruct == 'remote':
                # Here the password is the one typed for the remote repository.
                # It is left in a private file for the helper, which gives it
                # to restic alone: a command line can be read by every account.
                typedPassword = mailArchive.keep_secret(self.passwordFile)
                secret = dict(password_from=typedPassword)
            else:
                secret = dict(password_file=self.passwordFile)

            # The mail store is the mail account's and the repository the
            # website's. The helper runs restic as the website and writes the
            # mail as the mail account; see IncBackups/mailArchive.py.
            repository, awsKey = self.mailRepository(destination, domain)
            command = mailArchive.helper_command('restore', domain, self.externalApp, repository,
                                                 aws_key=awsKey, snapshot=snapshot, **secret)
            outcome, detail = mailArchive.read_outcome(ProcessUtilities.outputExecutioner(command))

            if outcome != mailArchive.RESTORED:
                logging.statusWriter(self.statusPath, '%s [IncJobs.restoreEmail][5009]' % detail, 1)
                return 0

            logging.statusWriter(self.statusPath, 'Mail restored to %s: %s.' % (
                mailArchive.mail_folder(domain), detail), 1)
            return 1

        except BaseException as msg:
            logging.statusWriter(self.statusPath, "%s [46][5009]" % (str(msg)), 1)
            return 0
        finally:
            mailArchive.forget_secret(typedPassword)

    def reconstructWithMeta(self):
        try:

            if self.reconstruct == 'remote':
                if self.backupDestinations[:4] == 'sftp':
                    if self.sftpFunction('none', 'none', 1) == 0:
                        return 0
                else:
                    if self.awsFunction('restore', '', self.jobid) == 0:
                        return 0
            else:
                if self.jobid.destination == 'local':
                    if self.localFunction('none', 'none', 1) == 0:
                        return 0
                elif self.jobid.destination[:4] == 'sftp':
                    if self.sftpFunction('none', 'none', 1) == 0:
                        return 0
                else:
                    if self.awsFunction('restore', '', self.jobid.snapshotid) == 0:
                        return 0

            metaPathNew = '/home/%s/meta.xml' % (self.website)
            execPath = "nice -n 10 /usr/local/CyberCP/bin/python " + virtualHostUtilities.cyberPanel + "/plogical/restoreMeta.py"
            execPath = execPath + " submitRestore --metaPath %s --statusFile %s --website %s" % (
                shlex.quote(metaPathNew), shlex.quote(self.statusPath), shlex.quote(str(self.website)))
            result = ProcessUtilities.outputExecutioner(execPath)
            logging.statusWriter(self.statusPath, result, 1)

            try:
                os.remove(metaPathNew)
            except:
                pass

            return 1
        except BaseException as msg:
            logging.statusWriter(self.statusPath, "%s [46][5009]" % (str(msg)), 1)
            return 0

    def restorePoint(self):
        try:

            self.statusPath = self.extraArgs['tempPath']
            self.website = self.extraArgs['website']
            jobid = self.extraArgs['jobid']
            self.reconstruct = self.extraArgs['reconstruct']

            WebsiteObject = Websites.objects.get(domain=self.website)

            self.externalApp = WebsiteObject.externalApp

            if self.reconstruct == 'remote':

                self.findRestorePath()

                self.jobid = self.extraArgs['jobid']
                self.backupDestinations = self.extraArgs['backupDestinations']
                self.passwordFile = self.extraArgs['password']
                self.path = self.extraArgs['path']

                # A snapshot of mail is known by where its path starts. A part
                # of a name decides nothing: domains and databases have such parts.
                if self.path == mailArchive.archive_path(self.website) \
                        or self.path.startswith(mailArchive.MAIL_ROOT + '/'):
                    message = 'Restoring email..'
                    logging.statusWriter(self.statusPath, message, 1)
                    if self.restoreEmail() == 0:
                        return 0
                    message = 'Emails restored.'
                    logging.statusWriter(self.statusPath, message, 1)
                elif self.path.find('.sql') > -1:
                    message = 'Restoring database..'
                    logging.statusWriter(self.statusPath, message, 1)
                    if self.restoreDatabase() == 0:
                        return 0
                    message = 'Database restored.'
                    logging.statusWriter(self.statusPath, message, 1)
                elif self.path == '/home/%s' % (self.website):
                    message = 'Restoring data..'
                    logging.statusWriter(self.statusPath, message, 1)
                    if self.restoreData() == 0:
                        return 0
                    message = 'Data restored..'
                    logging.statusWriter(self.statusPath, message, 1)
                elif self.path.find('meta.xml') > -1:
                    message = 'Reconstructing with meta..'
                    logging.statusWriter(self.statusPath, message, 1)
                    if self.reconstructWithMeta() == 0:
                        return 0
                    message = 'Reconstructed'
                    logging.statusWriter(self.statusPath, message, 1)
            else:

                self.jobid = JobSnapshots.objects.get(pk=jobid)

                self.findRestorePath()

                message = 'Starting restore of %s for %s.' % (self.jobid.snapshotid, self.website)
                logging.statusWriter(self.statusPath, message, 1)
                self.passwordFile = '/home/%s/%s' % (self.website, self.website)

                ##

                if self.jobid.type[:8] == 'database':
                    message = 'Restoring database..'
                    logging.statusWriter(self.statusPath, message, 1)
                    if self.restoreDatabase() == 0:
                        return 0
                    message = 'Database restored.'
                    logging.statusWriter(self.statusPath, message, 1)
                elif self.jobid.type[:4] == 'data':
                    message = 'Restoring data..'
                    logging.statusWriter(self.statusPath, message, 1)
                    if self.restoreData() == 0:
                        return 0
                    message = 'Data restored.'
                    logging.statusWriter(self.statusPath, message, 1)
                elif self.jobid.type[:5] == 'email':
                    message = 'Restoring email..'
                    logging.statusWriter(self.statusPath, message, 1)
                    if self.restoreEmail() == 0:
                        return 0
                    message = 'Emails restored.'
                    logging.statusWriter(self.statusPath, message, 1)
                elif self.jobid.type[:4] == 'meta':
                    message = 'Reconstructing with meta..'
                    logging.statusWriter(self.statusPath, message, 1)
                    if self.reconstructWithMeta() == 0:
                        return 0
                    message = 'Reconstructed'
                    logging.statusWriter(self.statusPath, message, 1)

            logging.statusWriter(self.statusPath, 'Completed', 1)
        except BaseException as msg:
            logging.statusWriter(self.extraArgs['tempPath'], str(msg), 1)

    ### Backup functions

    def prepareBackupMeta(self):
        metaPath = None
        from plogical.backupUtilities import backupUtilities
        try:

            ## Use the meta function from backup utils for future improvements.

            if os.path.exists(ProcessUtilities.debugPath):
                logging.writeToFile('Creating meta for %s. [IncBackupsControl.py]' % (self.website.domain))

            status, message, metaPath = backupUtilities.prepareBackupMeta(self.website.domain, None, None, None, 0)

            ## meta generated

            if status == 1:
                logging.statusWriter(self.statusPath, 'Meta data is ready..', 1)
                metaPathNew = '/home/%s/meta.xml' % (self.website.domain)

                command = 'chown %s:%s %s' % (self.externalApp, self.externalApp, metaPath)
                ProcessUtilities.executioner(command)

                command = 'mv %s %s' % (metaPath, metaPathNew)
                moved, output = ProcessUtilities.outputExecutioner(
                    command, self.externalApp, shell=False, retRequired=True)
                if moved != 1:
                    raise OSError('Unable to move backup metadata: %s' % output)
                return 1
            else:
                logging.statusWriter(self.statusPath, "%s [544][5009]" % (message), 1)
                return 0

        except BaseException as msg:
            logging.statusWriter(self.statusPath, "%s [548][5009]" % (str(msg)), 1)
            return 0
        finally:
            if metaPath and metaPath != 'None':
                backupUtilities.cleanupBackupMeta(metaPath)

    def backupData(self):
        try:
            logging.statusWriter(self.statusPath, 'Backing up data..', 1)
            backupPath = '/home/%s' % (self.website.domain)

            if self.backupDestinations == 'local':
                if self.localFunction(backupPath, 'data') == 0:
                    return 0
            elif self.backupDestinations[:4] == 'sftp':
                if self.sftpFunction(backupPath, 'data') == 0:
                    return 0
            else:
                if self.awsFunction('backup', backupPath, '', 'data') == 0:
                    return 0

            logging.statusWriter(self.statusPath,
                                 'Data for %s backed to %s.' % (self.website.domain, self.backupDestinations), 1)
            return 1
        except BaseException as msg:
            logging.statusWriter(self.statusPath, '%s. [IncJobs.backupData.223][5009]' % str(msg), 1)
            return 0

    def removeDump(self, path, user=None):
        """Remove a dump file, as root or as the account whose directory it is in; a failure is only reported."""
        try:
            ProcessUtilities.executioner('rm -f %s' % shlex.quote(path), user)
        except BaseException as msg:
            logging.statusWriter(self.statusPath,
                                 'Failed to delete database: %s. [IncJobs.backupDatabases.456]' % str(msg), 1)

    def backupDatabases(self):
        try:
            logging.statusWriter(self.statusPath, 'Backing up databases..', 1)

            databases = self.website.databases_set.all()

            for items in databases:

                ###

                UploadPath = '/usr/local/CyberCP/tmp'

                if not os.path.exists(UploadPath):
                    command = 'mkdir %s' % (UploadPath)
                    ProcessUtilities.executioner(command)

                command = 'chown cyberpanel:cyberpanel %s' % (UploadPath)
                ProcessUtilities.executioner(command)

                # Website accounts read their own temporary files in this
                # directory by name; nobody but the panel creates or lists
                # files in it, and the dump itself is private.
                command = 'chmod 711 %s' % (UploadPath)
                ProcessUtilities.executioner(command)

                ###

                dbPath = '%s/%s.sql' % (UploadPath, items.dbName)
                dbPathNew = '/home/%s/%s.sql' % (self.website.domain, items.dbName)

                # A dump an earlier run left in the website's directory must
                # never be what this snapshot saves.
                self.removeDump(dbPathNew, self.externalApp)

                # The snapshot is made of one plain dump, whatever the server's
                # setting for compressed dumps is.
                if mysqlUtilities.mysqlUtilities.createDatabaseBackup(items.dbName, UploadPath,
                                                                      use_compression=False) == 0:
                    return 0

                if os.path.exists(ProcessUtilities.debugPath):
                    logging.writeToFile(f'Backup created for DB Incscheduler.backupDatabases')

                try:
                    # The dump is a private file of the panel. It is given to the
                    # website's account, which makes the copy the snapshot saves.
                    command = 'chown %s:%s %s' % (self.externalApp, self.externalApp, shlex.quote(dbPath))
                    ProcessUtilities.executioner(command)

                    command = 'cp %s %s' % (shlex.quote(dbPath), shlex.quote(dbPathNew))
                    copied, output = ProcessUtilities.outputExecutioner(
                        command, self.externalApp, shell=False, retRequired=True)
                    if copied != 1:
                        logging.statusWriter(
                            self.statusPath,
                            'The dump of database %s could not be handed to the website: %s. '
                            '[IncJobs.backupDatabases][5009]' % (items.dbName, str(output).strip()), 1)
                        return 0

                    if self.backupDestinations == 'local':
                        if self.localFunction(dbPathNew, 'database') == 0:
                            return 0
                    elif self.backupDestinations[:4] == 'sftp':
                        if self.sftpFunction(dbPathNew, 'database') == 0:
                            return 0

                    else:
                        if self.awsFunction('backup', dbPathNew, '', 'database') == 0:
                            return 0
                finally:
                    # Neither copy outlives the snapshot.
                    self.removeDump(dbPath)
                    self.removeDump(dbPathNew, self.externalApp)

            return 1
        except BaseException as msg:
            logging.statusWriter(self.statusPath, '%s. [IncJobs.backupDatabases.269][5009]' % str(msg), 1)
            return 0

    def emailBackup(self):
        """Save the website's mail as one snapshot.

        The step reports mail as backed up only when a snapshot of it was
        saved. A website without a mail folder is said to have none, and a
        mail folder that is there but cannot be read fails the job.
        """
        try:
            logging.statusWriter(self.statusPath, 'Backing up emails..', 1)

            domain = self.website.domain
            mailFolder = mailArchive.mail_folder(domain)

            if self.backupDestinations[:4] == 'sftp':
                return self.sftpFunction(mailFolder, 'email')

            # Neither this process nor the website's account can look into the
            # mail store, so neither can tell whether there is mail, let alone
            # read it. The helper finds that out with root privilege, has the
            # mail account read the mail and the website's account write the
            # snapshot; see IncBackups/mailArchive.py.
            repository, awsKey = self.mailRepository(self.backupDestinations, domain)
            command = mailArchive.helper_command('backup', domain, self.externalApp, repository,
                                                 password_file=self.passwordFile, aws_key=awsKey)
            outcome, detail = mailArchive.read_outcome(ProcessUtilities.outputExecutioner(command))

            if outcome == mailArchive.SAVED:
                JobSnapshots(job=self.jobid, type='email:%s' % mailFolder, snapshotid=detail,
                             destination=self.backupDestinations).save()
                logging.statusWriter(self.statusPath,
                                     'Emails for %s backed to %s.' % (domain, self.backupDestinations), 1)
                return 1

            if outcome == mailArchive.NO_FOLDER:
                logging.statusWriter(self.statusPath,
                                     'No mail folder exists for %s (%s): there are no emails to back up.' % (
                                         domain, mailFolder), 1)
                return 1

            logging.statusWriter(self.statusPath, '%s [IncJobs.emailBackup][5009]' % detail, 1)
            return 0
        except BaseException as msg:
            logging.statusWriter(self.statusPath, '%s. [IncJobs.emailBackup.269][5009]' % str(msg), 1)
            return 0

    def metaBackup(self):
        try:
            logging.statusWriter(self.statusPath, 'Backing up meta..', 1)

            backupPath = '/home/%s/meta.xml' % (self.website.domain)

            if self.backupDestinations == 'local':
                if self.localFunction(backupPath, 'meta') == 0:
                    return 0
            elif self.backupDestinations[:4] == 'sftp':
                if self.sftpFunction(backupPath, 'meta') == 0:
                    return 0
            else:
                if self.awsFunction('backup', backupPath, '', 'meta') == 0:
                    return 0

            logging.statusWriter(self.statusPath,
                                 'Meta for %s backed to %s.' % (self.website.domain, self.backupDestinations), 1)
            return 1
        except BaseException as msg:
            logging.statusWriter(self.statusPath, '%s. [IncJobs.metaBackup.269][5009]' % str(msg), 1)
            return 0

    def initiateRepo(self):
        try:
            logging.statusWriter(self.statusPath, 'Will first initiate backup repo..', 1)

            if self.backupDestinations == 'local':
                command = 'restic init --repo %s --password-file %s' % (self.repoPath, self.passwordFile)
                result = ProcessUtilities.outputExecutioner(command, self.externalApp)

                if os.path.exists(ProcessUtilities.debugPath):
                    logging.writeToFile(result)

                if result.find('config file already exists') == -1:
                    logging.statusWriter(self.statusPath, result, 1)

            elif self.backupDestinations[:4] == 'sftp':
                remotePath = '/home/backup/%s' % (self.website.domain)
                command = 'export PATH=${PATH}:/usr/bin && restic init --repo %s --password-file %s' % (
                    shlex.quote('%s:%s' % (self.backupDestinations, remotePath)), self.passwordFile)
                result = ProcessUtilities.outputExecutioner(command, self.externalApp)

                if os.path.exists(ProcessUtilities.debugPath):
                    logging.writeToFile(result)

                if result.find('config file already exists') == -1:
                    logging.statusWriter(self.statusPath, result, 1)
            else:
                key, secret = self.getAWSData()
                command = 'AWS_ACCESS_KEY_ID=%s AWS_SECRET_ACCESS_KEY=%s restic -r s3:s3.amazonaws.com/%s init --password-file %s' % (
                    key, secret, self.website.domain, self.passwordFile)
                result = ProcessUtilities.outputExecutioner(command, self.externalApp)

                if os.path.exists(ProcessUtilities.debugPath):
                    logging.writeToFile(result)

                if result.find('config file already exists') == -1:
                    logging.statusWriter(self.statusPath, result, 1)

            logging.statusWriter(self.statusPath,
                                 'Repo %s initiated for %s.' % (self.backupDestinations, self.website.domain), 1)
            return 1
        except BaseException as msg:
            logging.statusWriter(self.statusPath, '%s. [IncJobs.initiateRepo.47][5009]' % str(msg), 1)
            return 0

    def sendEmail(self, password):
        SUBJECT = "Backup Repository password for %s" % (self.website.domain)
        text = """Password: %s
This is password for your incremental backup repository, please save it in safe place as it will be required when you want to restore backup for this site on remote server.
""" % (password)

        sender = 'cyberpanel@%s' % (self.website.domain)
        TO = [self.website.adminEmail]
        message = """\
From: %s
To: %s
Subject: %s

%s
""" % (sender, ", ".join(TO), SUBJECT, text)
        mailUtilities.SendEmail(sender, TO, message)

    def createBackup(self):

        try:

            self.statusPath = self.extraArgs['tempPath']
            website = self.extraArgs['website']
            self.backupDestinations = self.extraArgs['backupDestinations']
            websiteData = self.extraArgs['websiteData']
            websiteEmails = self.extraArgs['websiteEmails']
            websiteDatabases = self.extraArgs['websiteDatabases']

            # The destination comes with a request or from a stored schedule
            # and is part of the commands below. A scheduled backup runs them
            # as root, so nothing is run for a destination the panel does not
            # offer itself.
            if not is_offered(self.backupDestinations, local=True):
                logging.statusWriter(self.statusPath,
                                     'The backup destination is not one of the configured destinations. [5009]', 1)
                return 0

            ### Checking if restic is installed before moving on

            command = 'restic'

            if ProcessUtilities.outputExecutioner(command).find('restic is a backup program which') == -1:
                try:

                    CentOSPath = '/etc/redhat-release'

                    if os.path.exists(CentOSPath):
                            command = 'yum install -y yum-plugin-copr'
                            ProcessUtilities.executioner(command)
                            command = 'yum copr enable -y copart/restic'
                            ProcessUtilities.executioner(command)
                            command = 'yum install -y restic'
                            ProcessUtilities.executioner(command)

                    else:
                        command = 'apt-get update -y'
                        ProcessUtilities.executioner(command)

                        command = 'apt-get install restic -y'
                        ProcessUtilities.executioner(command)

                except:
                    logging.statusWriter(self.statusPath,
                                         'It seems restic is not installed, for incremental backups to work '
                                         'restic must be installed. You can manually install restic using this '
                                         'guide -> https://cyberpanel.net/KnowledgeBase/. [5009]', 1)
                    pass

                return 0

            ## Restic check completed.

            self.website = Websites.objects.get(domain=website)
            self.externalApp = self.website.externalApp

            self.jobid = IncJob(website=self.website)
            self.jobid.save()

            self.passwordFile = '/home/%s/%s' % (self.website.domain, self.website.domain)

            self.repoPath = '/home/%s/incbackup' % (self.website.domain)

            command = 'ls -la %s' % (self.passwordFile)
            output = ProcessUtilities.outputExecutioner(command, self.externalApp)

            if output.find('No such file or directory') > -1:
                password = randomPassword.generate_pass()
                command = 'echo "%s" > %s' % (password, self.passwordFile)
                ProcessUtilities.executioner(command, self.externalApp, True)

                command = 'chmod 600 %s' % (self.passwordFile)
                ProcessUtilities.executioner(command, self.externalApp)

                self.sendEmail(password)

            ## Completed password generation

            if self.initiateRepo() == 0:
                return 0

            if self.prepareBackupMeta() == 0:
                return 0

            if websiteData:
                if self.backupData() == 0:
                    return 0

            if websiteDatabases:
                if self.backupDatabases() == 0:
                    return 0

            ## The meta snapshot comes before the mail, so that what the job
            ## has saved by then can rebuild the website even if the mail step fails.

            metaSaved = self.metaBackup()

            metaPathNew = '/home/%s/meta.xml' % (self.website.domain)

            try:
                command = 'rm -f %s' % (metaPathNew)
                ProcessUtilities.executioner(command)
            except BaseException as msg:
                logging.statusWriter(self.statusPath,
                                     'Failed to delete meta file: %s. [IncJobs.createBackup.591]' % str(msg), 1)

            # Without its meta snapshot the backup cannot rebuild the website:
            # the job has failed, and the step has said why.
            if metaSaved == 0:
                return 0

            if websiteEmails:
                if self.emailBackup() == 0:
                    return 0

            ## Backup job done

            logging.statusWriter(self.statusPath, 'Completed', 1)

        except BaseException as msg:
            logging.statusWriter(self.statusPath,
                                 'Failed to create incremental backup: %s. [5009][IncJobs.createBackup.913]' % str(msg), 1)


    ### Delete Snapshot

    def DeleteSnapShot(self, inc_job):
        try:

            self.statusPath = logging.fileName

            job_snapshots = inc_job.jobsnapshots_set.all()

            ### Fetch the website name from JobSnapshot object and set these variable as they are needed in called functions below

            self.website = job_snapshots[0].job.website.domain
            self.externalApp = job_snapshots[0].job.website.externalApp
            self.passwordFile = '/home/%s/%s' % (self.website, self.website)

            for job_snapshot in job_snapshots:

                ## Functions above use the self.jobid varilable to extract information about this snapshot, so this below variable needs to be set

                self.jobid = job_snapshot

                if self.jobid.destination == 'local':
                    self.localFunction('none', 'none', 0, 1)
                elif self.jobid.destination[:4] == 'sftp':
                    self.sftpFunction('none', 'none', 0, 1)
                else:
                    self.awsFunction('restore', '', self.jobid.snapshotid, None, 1)

            return 1

        except BaseException as msg:
            logging.statusWriter(self.statusPath, "%s [903:DeleteSnapShot][5009]" % (str(msg)), 1)
            return 0
