import argparse
import json
import os
import shlex
import sys
import time

import paramiko
import requests
import json
import configparser
from django.http import HttpResponse

sys.path.append('/usr/local/CyberCP')
import django
import plogical.CyberCPLogFileWriter as logging

import plogical.mysqlUtilities as mysqlUtilities
from plogical import databaseAccounts
from plogical import databaseGrants
from plogical.backupV2Repository import (
    BACKED_UP_OWNER_FIELDS,
    database_name_from_snapshot_path,
    forget_selection,
    schedule_entry,
    own_dns_name,
    own_mailbox,
    rclone_section,
    remove_section_command,
    restore_command,
    restore_target,
    rustic_repository,
    snapshot_id,
    soa_to_keep,
    website_exclude_arguments,
)
from plogical.gdriveRefresh import custom_client, legacy_access_token, update_legacy_remote_as_user

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "CyberCP.settings")
try:
    django.setup()
except:
    pass

from plogical.processUtilities import ProcessUtilities
from plogical.processUtilities import ProcessUtilities as pu

import threading as multi


class CPBackupsV2(multi.Thread):
    PENDING_START = 0
    RUNNING = 1
    COMPLETED = 2
    FAILED = 3

    ### What the email step returns for a website that has no mail folder
    NO_MAIL_FOLDER = 2

    ### RCLONE BACKEND TYPES
    SFTP = 1
    LOCAL = 2
    GDrive = 3

    RUSTIC_PATH = '/usr/bin/rustic'
    RCLONE_CONFIG = '/root/.config/rclone/rclone.conf'
    command = 'rclone obscure hosting'

    def __init__(self, data):
        multi.Thread.__init__(self)
        self.data = data
        try:
            self.function = data['function']
        except:
            pass

        statusRes, message = self.InstallRustic()

        ### set self.website as it is needed in many functions
        from websiteFunctions.models import Websites
        self.website = Websites.objects.get(domain=self.data['domain'])

        self.LocalRclonePath = f'/home/{self.website.domain}/.config/rclone'
        self.ConfigFilePath = f'{self.LocalRclonePath}/rclone.conf'

        reponame = self.data['BackendName']
        # The name in the request only finds the website; paths are made from
        # the name the website is stored under.
        self.repo = rustic_repository(reponame, self.website.domain)
        if reponame != 'local':
            try:
                command = 'rclone config dump'
                token = json.loads(ProcessUtilities.outputExecutioner(
                    command, self.website.externalApp, True).rstrip('\n'))
                repoConfig = token.get(reponame, {})
                # Custom-client remotes are refreshed by rclone itself using the
                # client saved with that remote. Never overwrite them using the
                # legacy platform's unrelated OAuth client.
                if repoConfig.get('type') == 'drive' and repoConfig.get('token') and not custom_client(repoConfig):
                    refreshToken = json.loads(
                        repoConfig['token'])['refresh_token']
                    newAccessToken = self.refresh_V2Gdive_token(refreshToken)
                    if newAccessToken:
                        update_legacy_remote_as_user(self.website.domain, self.website.externalApp,
                                                     reponame, newAccessToken, refreshToken)
            except BaseException:
                logging.CyberCPLogFileWriter.writeToFile(
                    'Failed to refresh the backup repository access token.')



        ## Set up the repo name to be used

        ### This will contain list of all snapshots id generated and it will be merged

        self.snapshots = []

        ##

        self.StatusFile = f'/home/cyberpanel/{self.website.domain}_rustic_backup_log'
        self.StatusFile_Restore = f'/home/cyberpanel/{self.website.domain}_rustic_backup_log_Restore'

        ## restore or backup?

        self.restore = 0

        if os.path.exists(self.StatusFile):
            os.remove(self.StatusFile)


        #### i want to keep a merge flag, if not delete all snapshots in case of backup fail

        self.MergeSnapshotFlag = 1

        # ### delete repo function
        # try:
        #     self.repo = data['BackendName']
        # except:
        #     pass

    def run(self):
        try:
            if self.function == 'InitiateBackup':
                self.InitiateBackup()
            elif self.function == 'InitiateRestore':
                self.InitiateRestore()
        except BaseException as msg:
            logging.CyberCPLogFileWriter.writeToFile(str(msg) + ' [CPBackupsV2.run]')

    def FetchSnapShots(self):
        try:
            command = f'rustic -r {self.repo} snapshots --password "" --json 2>/dev/null'
            # SLSkjoSCczb6wxTMCBPmBMGq/UDSpp28-u cyber5986 rustic -r rclone:None:cyberpanel.net snapshots --password "" --json 2>/dev/null
            result = json.loads(
                ProcessUtilities.outputExecutioner(command, self.website.externalApp, True).rstrip('\n'))
            return 1, result
        except BaseException as msg:
            return 0, str(msg)

    def SetupRcloneBackend(self, type, config):
        try:
            self.LocalRclonePath = f'/home/{self.website.domain}/.config/rclone'
            self.ConfigFilePath = f'{self.LocalRclonePath}/rclone.conf'

            command = f'mkdir -p {self.LocalRclonePath}'
            ProcessUtilities.executioner(command, self.website.externalApp)


            if type == CPBackupsV2.SFTP:
                ## config = {"name":, "host":, "user":, "port":, "path":, "password":,}


                ### first check sftp credentails details

                # Connect to the remote server using the private key
                ssh = paramiko.SSHClient()
                ssh.set_missing_host_key_policy(paramiko.AutoAddPolicy())

                try:
                    # Connect to the server using the private key
                    ssh.connect(config["host"], username=config["user"], password=config["password"], port=config["sshPort"])
                    ssh.close()
                    if os.path.exists(ProcessUtilities.debugPath):
                        logging.CyberCPLogFileWriter.writeToFile(f'Successfully connected to {config["host"]} through user {config["user"]}')
                except BaseException as msg:
                    return 0, str(msg)



                # The password comes from the browser: it is one quoted argument,
                # and the tool runs as the site's own user.
                command = 'rclone obscure %s' % shlex.quote(str(config["password"]))
                ObsecurePassword = ProcessUtilities.outputExecutioner(
                    command, self.website.externalApp).rstrip('\n')

                self.AppendRcloneSection(rclone_section(config["Repo_Name"], [
                    ('type', 'sftp'), ('host', config["host"]), ('user', config["user"]),
                    ('pass', ObsecurePassword), ('port', config["sshPort"])]))
                return 1, None
            elif type == CPBackupsV2.GDrive:
                token = """{"access_token":"%s","token_type":"Bearer","refresh_token":"%s", "expiry":"2024-04-08T21:53:00.123456789Z"}""" % (
                config["token"], config["refresh_token"])

                if config["client_id"] == 'undefined':
                    config["client_id"] = ''
                    config["client_secret"] = ''

                self.AppendRcloneSection(rclone_section(config["accountname"], [
                    ('type', 'drive'), ('scope', 'drive'), ('client_id', config["client_id"]),
                    ('client_secret', config["client_secret"]), ('token', token), ('team_drive', '')]))
                return 1, None
        except BaseException as msg:
            logging.CyberCPLogFileWriter.writeToFile(str(msg) + ' [Configure.run]')
            return 0, str(msg)

    def AppendRcloneSection(self, content):
        # The section holds storage credentials. It is handed to the site's own
        # user in a private file and appended by that user, never through a
        # command line that contains it.
        from plogical.acl import ACLManager
        from plogical.fileSystemSecurity import write_shared_temp_file
        ACLManager.CreateSecureDir()
        tempPath = write_shared_temp_file(content, 0o600)
        try:
            command = 'chown %s:%s %s' % (self.website.externalApp, self.website.externalApp, tempPath)
            ProcessUtilities.executioner(command)
            command = 'dd if=%s of=%s oflag=append conv=notrunc status=none' % (
                shlex.quote(tempPath), shlex.quote(self.ConfigFilePath))
            ProcessUtilities.executioner(command, self.website.externalApp)
        finally:
            ProcessUtilities.executioner('rm -f %s' % tempPath)

        command = 'chmod 600 %s' % shlex.quote(self.ConfigFilePath)
        ProcessUtilities.executioner(command, self.website.externalApp)

    @staticmethod
    def FetchCurrentTimeStamp():
        import time
        return str(time.time())

    def UpdateStatus(self, message, status):

        if status == CPBackupsV2.FAILED:
            self.website.BackupLock = 0
            self.website.save()
            ### delete leftover dbs if backup fails

            command = f'rm -f {self.FinalPathRuctic}/*.sql'
            ProcessUtilities.executioner(command, None, True)

            file = open(self.StatusFile, 'a')
            file.writelines("[" + time.strftime(
                "%m.%d.%Y_%H-%M-%S") + ":FAILED] " + message + "[404]" + "\n")
            file.close()

            ### if backup failed, we need to prune snapshots as they are not needed.
            # Only the snapshots this run made are removed. A run that made
            # none, such as a restore, would name none: the command is not run.

            if self.snapshots:
                snapshots = ''
                for snapshot in self.snapshots:
                    snapshots = f'{snapshots} {snapshot}'

                command = f'rustic -r {self.repo} forget {snapshots}  --password ""'
                result = ProcessUtilities.outputExecutioner(command, self.website.externalApp, True)

                if os.path.exists(ProcessUtilities.debugPath):
                    logging.CyberCPLogFileWriter.writeToFile(result)

        elif status == CPBackupsV2.COMPLETED:
            self.website.BackupLock = 0
            self.website.save()
            file = open(self.StatusFile, 'a')
            file.writelines("[" + time.strftime(
                "%m.%d.%Y_%H-%M-%S") + ":COMPLETED] " + message + "[200]" + "\n")
            file.close()
        else:
            file = open(self.StatusFile, 'a')
            file.writelines("[" + time.strftime(
                "%m.%d.%Y_%H-%M-%S") + ":INFO] " + message + "\n")
            file.close()

    def WriteConfig(self, content):
        """Put the settings file of this backup into the work folder as the website's own account.

        The work folder belongs to the website's account between backups.
        Nothing in it is written, given away or changed with privilege: the
        panel writes a private file of its own, gives that file to the
        website's account, and that account copies it into place.
        """
        from plogical.acl import ACLManager
        from plogical.fileSystemSecurity import write_shared_temp_file
        user = self.website.externalApp
        target = shlex.quote(f'{self.FinalPathRuctic}/config.json')

        command = f'chown {user}:{user} {self.FinalPathRuctic}'
        ProcessUtilities.executioner(command)

        ACLManager.CreateSecureDir()
        tempPath = write_shared_temp_file(content, 0o600)
        try:
            command = 'chown %s:%s %s' % (user, user, tempPath)
            ProcessUtilities.executioner(command)
            # Whatever lies where the file goes is removed, and the file
            # written, by the website's account only.
            ProcessUtilities.outputExecutioner('rm -rf %s' % target, user, True)
            ProcessUtilities.outputExecutioner('install -m 600 %s %s' % (shlex.quote(tempPath), target), user, True)
        finally:
            ProcessUtilities.executioner('rm -f %s' % tempPath)

    ## parent is used to link this snapshot with master snapshot
    def BackupConfig(self):
        ### Backup config file to rustic

        command = f'chown {self.website.externalApp}:{self.website.externalApp} {self.FinalPathRuctic}'
        ProcessUtilities.executioner(command)

        # The repository lies in the website's home or in its own storage. It
        # is created by the website's account, and the command is given to that
        # account the same way from the panel and from the scheduled job,
        # whatever the website is called.
        command = f'rustic init -r {self.repo} --password ""'
        ProcessUtilities.outputExecutioner(command, self.website.externalApp, True)

        # command = f'chown cyberpanel:cyberpanel {self.FinalPathRuctic}'
        # ProcessUtilities.executioner(command)

        # The settings file was written by the website's account (WriteConfig)
        # and is read by it here; it is never given away with privilege.
        command = f'rustic -r {self.repo} backup {self.FinalPathRuctic}/config.json --json --password "" 2>/dev/null'
        status, result = ProcessUtilities.outputExecutioner(command, self.website.externalApp, True, None, True)

        if os.path.exists(ProcessUtilities.debugPath):
            logging.CyberCPLogFileWriter.writeToFile(f'Status {str(status)}')

        if status:

            result = json.loads(result.rstrip('\n'))

            try:
                SnapShotID = result['id']  ## snapshot id that we need to store in db
                files_new = result['summary']['files_new']  ## basically new files in backup
                total_duration = result['summary']['total_duration']  ## time taken

                self.snapshots.append(SnapShotID)

            except BaseException as msg:
                self.UpdateStatus(f'Backup failed as no snapshot id found, error: {str(msg)}', CPBackupsV2.FAILED)
                return 0

            return 1
        else:
            self.UpdateStatus(f'Backup failed , error: {str(result)}', CPBackupsV2.FAILED)
            return 0

    def MergeSnapshots(self):
        snapshots = ''
        for snapshot in self.snapshots:
            snapshots = f'{snapshots} {snapshot}'

        if self.MergeSnapshotFlag:
            command = f'rustic -r {self.repo} merge {snapshots}  --password "" --json'
            result = ProcessUtilities.outputExecutioner(command, self.website.externalApp, True)

            if os.path.exists(ProcessUtilities.debugPath):
                logging.CyberCPLogFileWriter.writeToFile(result)

        command = f'rustic -r {self.repo} forget {snapshots}  --password ""'
        result = ProcessUtilities.outputExecutioner(command, self.website.externalApp, True)

        if os.path.exists(ProcessUtilities.debugPath):
            logging.CyberCPLogFileWriter.writeToFile(result)

    def InitiateBackup(self):
        logging.CyberCPLogFileWriter.writeToFile("[Create Backup start]")
        from websiteFunctions.models import Websites, Backupsv2
        from django.forms.models import model_to_dict
        from plogical.mysqlUtilities import mysqlUtilities
        self.website = Websites.objects.get(domain=self.data['domain'])

        # A backup that stops at its first checks (too little free disk space,
        # a backup program that could not be installed) is reported like any
        # other failure, which clears the dumps in this working directory.
        self.FinalPathRuctic = f"{self.data['BasePath']}/{self.website.domain}"

        ## Base path is basically the path set by user where all the backups will be housed

        if not os.path.exists(self.data['BasePath']):
            command = f"mkdir -p {self.data['BasePath']}"
            ProcessUtilities.executioner(command)

            #command = f"chmod 711 {self.data['BasePath']}"
            #ProcessUtilities.executioner(command)

        self.StartingTimeStamp = CPBackupsV2.FetchCurrentTimeStamp()

        ### Init rustic repo in main func so dont need to do again and again

        while (1):

            self.website = Websites.objects.get(domain=self.data['domain'])

            if self.website.BackupLock == 0:

                Disk1 = f"du -sm /home/{self.website.domain}/"
                Disk2 = "2>/dev/null | awk '{print $1}'"

                self.WebsiteDiskUsage = int(
                    ProcessUtilities.outputExecutioner(f"{Disk1} {Disk2}", 'root', True).rstrip('\n'))

                self.CurrentFreeSpaceOnDisk = int(
                    ProcessUtilities.outputExecutioner("df -m / | awk 'NR==2 {print $4}'", 'root', True).rstrip('\n'))

                if self.WebsiteDiskUsage > self.CurrentFreeSpaceOnDisk:
                    self.UpdateStatus(f'Not enough disk space on the server to backup this website.',
                                      CPBackupsV2.FAILED)
                    return 0

                self.UpdateStatus('Checking if backup modules installed,0', CPBackupsV2.RUNNING)

                ### Before doing anything install rustic

                statusRes, message = self.InstallRustic()

                if statusRes == 0:
                    self.UpdateStatus(f'Failed to install Rustic, error: {CPBackupsV2.StatusText(message)}',
                                      CPBackupsV2.FAILED)
                    return 0

                # = Backupsv2(website=self.website, fileName='backup-' + self.data['domain'] + "-" + time.strftime("%m.%d.%Y_%H-%M-%S"), status=CPBackupsV2.RUNNING, BasePath=self.data['BasePath'])
                # self.buv2.save()

                # self.FinalPath = f"{self.data['BasePath']}/{self.buv2.fileName}"

                ### Rustic backup final path

                self.FinalPathRuctic = f"{self.data['BasePath']}/{self.website.domain}"

                # command = f"mkdir -p {self.FinalPath}"
                # ProcessUtilities.executioner(command)

                # command = f"chown {website.externalApp}:{website.externalApp} {self.FinalPath}"
                # ProcessUtilities.executioner(command)

                # command = f'chown cyberpanel:cyberpanel {self.FinalPath}'
                # ProcessUtilities.executioner(command)

                # command = f"chmod 711 {self.FinalPath}"
                # ProcessUtilities.executioner(command)

                command = f"mkdir -p {self.FinalPathRuctic}"
                ProcessUtilities.executioner(command)

                command = f'chown cyberpanel:cyberpanel {self.FinalPathRuctic}'
                ProcessUtilities.executioner(command)

                command = f"chmod 711 {self.FinalPathRuctic}"
                ProcessUtilities.executioner(command)

                try:

                    self.UpdateStatus('Creating backup config,0', CPBackupsV2.RUNNING)

                    Config = {'MainWebsite': model_to_dict(self.website,
                                                           fields=['domain', 'adminEmail', 'phpSelection', 'state',
                                                                   'config'])}
                    # The backup lies in the website's own storage, where the
                    # website's account reads it: it says who owns the website
                    # and holds nothing that account signs in to the panel with.
                    Config['admin'] = model_to_dict(self.website.admin, fields=list(BACKED_UP_OWNER_FIELDS))
                    Config['acl'] = model_to_dict(self.website.admin.acl)

                    ### Child domains to config

                    ChildsList = []

                    for childDomains in self.website.childdomains_set.all():
                        print(childDomains.domain)
                        ChildsList.append(model_to_dict(childDomains))

                    Config['ChildDomains'] = ChildsList

                    # print(str(Config))

                    ### Databases

                    connection, cursor = mysqlUtilities.setupConnection()

                    if connection == 0:
                        return 0

                    dataBases = self.website.databases_set.all()
                    DBSList = []

                    for db in dataBases:

                        # A grant is stored under the plain name or under its escaped form.
                        # Only the database's own accounts are recorded: not the account
                        # a panel user signs in to phpMyAdmin with, nor one of the server.
                        DBUsers = [(host, user) for user, host in databaseAccounts.backed_up_accounts(
                            databaseGrants.accounts_granted(cursor, db.dbName), db.dbUser)]

                        UserList = []

                        for databaseUser in DBUsers:
                            query = f"SELECT password FROM `mysql`.`user` WHERE `Host`='{databaseUser[0]}' AND `User`='{databaseUser[1]}';"
                            cursor.execute(query)
                            resp = cursor.fetchall()
                            print(resp)
                            UserList.append({'user': databaseUser[1], 'host': databaseUser[0], 'password': resp[0][0]})

                        DBSList.append({db.dbName: UserList})

                    Config['databases'] = DBSList

                    WPSitesList = []

                    for wpsite in self.website.wpsites_set.all():
                        WPSitesList.append(model_to_dict(wpsite, fields=['title', 'path', 'FinalURL', 'AutoUpdates',
                                                                         'PluginUpdates', 'ThemeUpdates',
                                                                         'WPLockState']))

                    Config['WPSites'] = WPSitesList
                    self.config = Config

                    ### DNS Records

                    try:
                        from dns.models import Domains

                        self.dnsDomain = Domains.objects.get(name=self.website.domain)

                        DNSRecords = []

                        for record in self.dnsDomain.records_set.all():
                            DNSRecords.append(model_to_dict(record))

                        Config['MainDNSDomain'] = model_to_dict(self.dnsDomain)
                        Config['DNSRecords'] = DNSRecords
                    except:
                        pass

                    ### Email accounts

                    try:
                        from mailServer.models import Domains

                        self.emailDomain = Domains.objects.get(domain=self.website.domain)

                        EmailAddrList = []

                        for record in self.emailDomain.eusers_set.all():
                            EmailAddrList.append(model_to_dict(record))

                        Config['MainEmailDomain'] = model_to_dict(self.emailDomain)
                        Config['EmailAddresses'] = EmailAddrList
                    except:
                        pass

                    # command = f"echo '{json.dumps(Config)}' > {self.FinalPath}/config.json"
                    # ProcessUtilities.executioner(command, self.website.externalApp, True)

                    self.WriteConfig(json.dumps(Config))

                    if self.BackupConfig() == 0:
                        return 0

                    self.UpdateStatus('Backup config created,5', CPBackupsV2.RUNNING)
                except BaseException as msg:
                    self.UpdateStatus(f'Failed during config generation, Error: {str(msg)}', CPBackupsV2.FAILED)
                    return 0

                try:
                    if self.data['BackupDatabase']:
                        self.UpdateStatus('Backing up databases..,10', CPBackupsV2.RUNNING)
                        if self.BackupDataBasesRustic() == 0:
                            self.UpdateStatus(f'Failed to create backup for databases.', CPBackupsV2.FAILED)
                            self.MergeSnapshotFlag = 0
                            #return 0
                        else:
                            self.UpdateStatus('Database backups completed successfully..,25', CPBackupsV2.RUNNING)

                    if self.data['BackupData'] and self.MergeSnapshotFlag:
                        self.UpdateStatus('Backing up website data..,30', CPBackupsV2.RUNNING)
                        if self.BackupRustic() == 0:
                            self.UpdateStatus(f'Failed to create backup for data..', CPBackupsV2.FAILED)
                            self.MergeSnapshotFlag = 0
                            # return 0
                        else:
                            self.UpdateStatus('Website data backup completed successfully..,70', CPBackupsV2.RUNNING)

                    if self.data['BackupEmails'] and self.MergeSnapshotFlag:
                        self.UpdateStatus('Backing up emails..,75', CPBackupsV2.RUNNING)
                        emailsSaved = self.BackupEmailsRustic()
                        if emailsSaved == 0:
                            self.UpdateStatus(f'Failed to create backup for emails..', CPBackupsV2.FAILED)
                            self.MergeSnapshotFlag = 0
                        elif emailsSaved == CPBackupsV2.NO_MAIL_FOLDER:
                            self.UpdateStatus('This website has no mail folder: there are no emails to back up..,85',
                                              CPBackupsV2.RUNNING)
                        else:
                            self.UpdateStatus('Emails backup completed successfully..,85', CPBackupsV2.RUNNING)

                    ### Finally change the backup rustic folder to the website user owner

                    command = f'chown {self.website.externalApp}:{self.website.externalApp} {self.FinalPathRuctic}'
                    ProcessUtilities.executioner(command)

                    if not self.MergeSnapshotFlag:
                        # A step failed and has said so, and the snapshots of this
                        # run are forgotten: the job does not end as completed.
                        return 0

                    if os.path.exists(ProcessUtilities.debugPath):
                        logging.CyberCPLogFileWriter.writeToFile(f'Snapshots to be merged {str(self.snapshots)}')

                    self.MergeSnapshots()

                    self.UpdateStatus('Completed', CPBackupsV2.COMPLETED)
                    return 1

                    break
                except BaseException as msg:
                    self.UpdateStatus(f'Failed, Error: {str(msg)}', CPBackupsV2.FAILED)
                    return 0
            else:
                time.sleep(5)

                ### If website lock is there for more then 20 minutes it means old backup is stucked or backup job failed, thus continue backup

                if float(CPBackupsV2.FetchCurrentTimeStamp()) > (float(self.StartingTimeStamp) + 1200):
                    self.website = Websites.objects.get(domain=self.data['domain'])
                    self.website.BackupLock = 0
                    self.website.save()

    def BackupDataBasesRustic(self):

        ### This function will backup databases of the website, also need to take care of database that we need to exclude
        ### excluded databases are in a list self.data['ExcludedDatabases'] only backup databases if backupdatabase check is on
        ## For example if self.data['BackupDatabase'] is one then only run this function otherwise not

        # command = f'chown {self.website.externalApp}:{self.website.externalApp} {self.FinalPathRuctic}'
        # ProcessUtilities.executioner(command)

        # Created by the website's account, in the scheduled job too (see BackupConfig).
        command = f'rustic init -r {self.repo} --password ""'
        ProcessUtilities.outputExecutioner(command, self.website.externalApp, True)

        command = f'chown cyberpanel:cyberpanel {self.FinalPathRuctic}'
        ProcessUtilities.executioner(command)

        from plogical.mysqlUtilities import mysqlUtilities

        for dbs in self.config['databases']:

            ### Pending: Need to only backup database present in the list of databases that need backing up

            for key, value in dbs.items():
                print(f'DB {key}')

                CurrentDBPath = f"{self.FinalPathRuctic}/{key}.sql"

                DBResult, SnapID = mysqlUtilities.createDatabaseBackup(key, self.FinalPathRuctic, 1, self.repo,
                                                                       self.website.externalApp)

                if DBResult == 1:
                    self.snapshots.append(SnapID)

                    # command = f'chown {self.website.externalApp}:{self.website.externalApp} {CurrentDBPath}'
                    # ProcessUtilities.executioner(command)

                    ## Now pack config into same thing

                    # command = f'chown {self.website.externalApp}:{self.website.externalApp} {self.FinalPathRuctic}/config.json'
                    # ProcessUtilities.executioner(command)

                    # command = f'rustic -r {self.repo} backup {CurrentDBPath} --password "" --json 2>/dev/null'
                    # print(f'db command rustic: {command}')
                    # result = json.loads(
                    #     ProcessUtilities.outputExecutioner(command, self.website.externalApp, True).rstrip('\n'))
                    #
                    # try:
                    #     SnapShotID = result['id']  ## snapshot id that we need to store in db
                    #     files_new = result['summary']['files_new']  ## basically new files in backup
                    #     total_duration = result['summary']['total_duration']  ## time taken
                    #
                    #     self.snapshots.append(SnapShotID)
                    #
                    #     ### Config is saved with each database, snapshot of config is attached to db snapshot with parent
                    #
                    #     #self.BackupConfig(SnapShotID)
                    #
                    #     command = f'chown cyberpanel:cyberpanel {self.FinalPathRuctic}'
                    #     ProcessUtilities.executioner(command)
                    #
                    # except BaseException as msg:
                    #     self.UpdateStatus(f'Backup failed as no snapshot id found, error: {str(msg)}',
                    #                       CPBackupsV2.FAILED)
                    #     return 0
                    #
                    #
                    # for dbUsers in value:
                    #     print(f'User: {dbUsers["user"]}, Host: {dbUsers["host"]}, Pass: {dbUsers["password"]}')
                    #
                    # command = f'rm -f {CurrentDBPath}'
                    # ProcessUtilities.executioner(command)

                else:
                    command = f'rm -f {CurrentDBPath}'
                    ProcessUtilities.executioner(command)
                    self.UpdateStatus(f'Failed to create backup for database {key}.', CPBackupsV2.FAILED)
                    return 0

        return 1

    def BackupRustic(self):

        ### This function will backup data of the website, also need to take care of directories that we need to exclude
        ### excluded directories are in a list self.data['ExcludedDirectories'] only backup data if backupdata check is on
        ## For example if self.data['BackupData'] is one then only run this function otherwise not

        # command = f'chown {self.website.externalApp}:{self.website.externalApp} {self.FinalPathRuctic}'
        # ProcessUtilities.executioner(command)

        # Created by the website's account, in the scheduled job too (see BackupConfig).
        command = f'rustic init -r {self.repo} --password ""'
        ProcessUtilities.outputExecutioner(command, self.website.externalApp, True)

        source = f'/home/{self.website.domain}'

        # command = f'chown {self.website.externalApp}:{self.website.externalApp} {self.FinalPathRuctic}/config.json'
        # ProcessUtilities.executioner(command)

        ## Pending add user provided folders in the exclude list

        exclude = website_exclude_arguments(source)

        command = f'rustic -r {self.repo} backup {source} --password "" {exclude} --json 2>/dev/null'
        status, result = ProcessUtilities.outputExecutioner(command, self.website.externalApp, True, None, True)

        if os.path.exists(ProcessUtilities.debugPath):
            logging.CyberCPLogFileWriter.writeToFile(f'Status code {status}')

        if status:
            result = json.loads(result.rstrip('\n'))

            try:
                SnapShotID = result['id']  ## snapshot id that we need to store in db
                files_new = result['summary']['files_new']  ## basically new files in backup
                total_duration = result['summary']['total_duration']  ## time taken

                self.snapshots.append(SnapShotID)

                ### Config is saved with each backup, snapshot of config is attached to data snapshot with parent

                # self.BackupConfig(SnapShotID)
            except BaseException as msg:
                self.UpdateStatus(f'Backup failed as no snapshot id found, error: {str(msg)}', CPBackupsV2.FAILED)
                return 0

            # self.UpdateStatus(f'Rustic command result id: {SnapShotID}, files new {files_new}, total_duration {total_duration}', CPBackupsV2.RUNNING)

            return 1
        else:
            self.UpdateStatus(f'Backup failed, error: {str(result)}', CPBackupsV2.FAILED)
            return 0

    def BackupEmailsRustic(self):

        ### This function will backup emails of the website, also need to take care of emails that we need to exclude
        ### excluded emails are in a list self.data['ExcludedEmails'] only backup data if backupemail check is on
        ## For example if self.data['BackupEmails'] is one then only run this function otherwise not

        # command = f'chown {self.website.externalApp}:{self.website.externalApp} {self.FinalPathRuctic}'
        # ProcessUtilities.executioner(command)

        # Created by the website's account, in the scheduled job too (see BackupConfig).
        command = f'rustic init -r {self.repo} --password ""'
        ProcessUtilities.outputExecutioner(command, self.website.externalApp, True)

        # command = f'chown {self.website.externalApp}:{self.website.externalApp} {self.FinalPathRuctic}/config.json'
        # ProcessUtilities.executioner(command)

        # The mail store is the mail account's; the repository, and the rclone
        # settings it is reached with, are the website's. Neither rustic nor
        # rclone runs with privilege on those settings: the helper has the
        # mail account read the mail and the website's account store it as
        # one archive. See IncBackups/mailArchive.py.
        from IncBackups import mailArchive
        command = mailArchive.helper_command('backup', self.website.domain, self.website.externalApp,
                                             shlex.split(self.repo)[0], program='rustic')
        outcome, detail = mailArchive.read_outcome(ProcessUtilities.outputExecutioner(command))

        if outcome == mailArchive.NO_FOLDER:
            return CPBackupsV2.NO_MAIL_FOLDER

        if outcome != mailArchive.SAVED:
            self.UpdateStatus(CPBackupsV2.StatusText(detail), CPBackupsV2.FAILED)
            return 0

        self.snapshots.append(detail)

        return 1

    @staticmethod
    def StatusText(text):
        """Text for a status line, which ends in a mark and may end in `,<percent>`.

        The messages of the programs a step ran carry the names of files and
        mail folders, so brackets and commas in them are replaced.
        """
        return str(text).replace('[', '(').replace(']', ')').replace(',', ';')

    @staticmethod
    def FailureText(what, output):
        """One status line for a step whose program ended with an error.

        `output` is what the program printed, or None when the command was
        not run because it is too long for the panel to learn its result.
        rustic gives its reason under a line "Message:" and ends with advice
        and a note on backtraces: that reason is given, and with it the last
        error rclone reported for the storage. Of any other output the last
        lines are given.
        """
        if output is None:
            return '%s: the command for it is too long for the panel to run it and learn its result.' % what
        lines = [''.join(char if char.isprintable() else '?' for char in line.strip())
                 for line in str(output).splitlines()]
        said = []
        if 'Message:' in lines:
            for line in lines[lines.index('Message:') + 1:]:
                if line:
                    said.append(line)
                elif said:
                    break
            said = said[:3]
            storage = [line[line.index(mark):] for line in lines if 'rclone output:' in line
                       for mark in ('CRITICAL', 'ERROR') if mark in line]
            said += storage[-1:]
        if not said:
            said = [line for line in lines if line][-3:]
        reason = ' | '.join(line if len(line) <= 300 else line[:300] + ' ...' for line in said)
        if len(reason) > 600:
            reason = reason[:600] + ' ...'
        if not reason:
            return '%s: the backup program ended with an error and gave no reason.' % what
        return CPBackupsV2.StatusText('%s. The backup program said: %s' % (what, reason))

    @staticmethod
    def KeepOneSOA(zone):
        """Leave a DNS zone with at most one SOA record; return whether it has one.

        Restores of earlier versions added the SOA record of the backup next
        to the zone's own when the zone had changed since the backup was
        made. Of several the one with the highest serial stays,
        the others are removed, and the serial is raised once so that
        secondary name servers take the zone again.
        """
        from dns.models import Records
        from plogical.dnsUtilities import DNS
        records = list(Records.objects.filter(domainOwner=zone, type='SOA').order_by('id'))
        if len(records) > 1:
            keep = soa_to_keep([(record.id, record.content) for record in records])
            for record in records:
                if record.id != keep:
                    record.delete()
            DNS.incrementSOASerial(zone)
        return len(records) > 0

    #### Resote Functions

    def RestoreConfig(self):
        try:

            self.UpdateStatus(f'Restoring config..,10',
                              CPBackupsV2.RUNNING)
            ConfigPath = f'/home/backup/{self.website.domain}/config.json'
            RestoreConfigPath = f'/home/{self.website.domain}/'
            snapshot = snapshot_id(self.data["snapshotid"])

            command = f'rustic -r {self.repo} restore {snapshot}:{ConfigPath} {RestoreConfigPath} --password ""  2>&1'
            restored, said = ProcessUtilities.outputWithStatus(command, self.website.externalApp)

            # Nothing is changed without the settings file of this snapshot: a
            # file that an earlier restore left in the website's home is not it.
            if restored != 1:
                return 0, CPBackupsV2.FailureText(
                    'The settings file of this snapshot could not be read from the backup storage', said)

            # The file was just restored into the site's own home, a directory its
            # user controls: read it as that user, never with privilege.
            try:
                ConfigContent = json.loads(ProcessUtilities.outputExecutioner(
                    f'cat /home/{self.website.domain}/config.json', self.website.externalApp).rstrip('\n'))
            except ValueError:
                return 0, 'The settings file of this snapshot is not a readable settings file.'

            ### ACL Creation code

            # ### First check if the acl exists
            # from loginSystem.models import ACL, Administrator
            # from django.http import HttpRequest
            # requestNew = HttpRequest()
            # try:
            #     if os.path.exists(ProcessUtilities.debugPath):
            #         logging.CyberCPLogFileWriter.writeToFile(f'ACL in config: {ConfigContent["acl"]}')
            #     acl = ACL.objects.get(name=ConfigContent['acl']['name'])
            # except:
            #     if os.path.exists(ProcessUtilities.debugPath):
            #         logging.CyberCPLogFileWriter.writeToFile('ACL Already existed.')
            #     requestNew.session['userID'] = Administrator.objects.get(userName='admin').id
            #     from userManagment.views import createACLFunc
            #     dataToPass = ConfigContent['acl']
            #     dataToPass['makeAdmin'] = ConfigContent['acl']['adminStatus']
            #     requestNew._body = json.dumps(dataToPass)
            #
            #     if os.path.exists(ProcessUtilities.debugPath):
            #         logging.CyberCPLogFileWriter.writeToFile(f'Passed content to Create ACL Func: {json.dumps(dataToPass)}')
            #
            #     resp = createACLFunc(requestNew)
            #     if os.path.exists(ProcessUtilities.debugPath):
            #         logging.CyberCPLogFileWriter.writeToFile(f'CreateACLFunc stats: {str(resp.content)}')

            ### Create DNS Records

            try:
                from dns.models import Domains
                zone = Domains.objects.get(name=self.website.domain)
                from plogical.dnsUtilities import DNS

                # A zone has one SOA record. Its content carries the zone's
                # serial, so once the zone has changed, the one in the backup
                # is no longer the same text as the zone's own, and a restore
                # added it as one more. The zone keeps its own; the backup's
                # is taken only by a zone that has none.
                zoneHasSOA = CPBackupsV2.KeepOneSOA(zone)

                for record in ConfigContent['DNSRecords']:
                    # The configuration comes out of the customer's own backup:
                    # it may only name records of this website's own zone.
                    if not own_dns_name(record['name'], self.website.domain):
                        continue
                    if record['type'] == 'SOA':
                        if zoneHasSOA:
                            continue
                        zoneHasSOA = True
                    DNS.createDNSRecord(zone, record['name'], record['type'], record['content'], 0, record['ttl'])
            except BaseException as msg:
                self.UpdateStatus(f'Error in RestoreConfig while restoring dns config. Error: {str(msg)}',
                                      CPBackupsV2.RUNNING)


            ### Create Emails Accounts


            #logging.statusWriter(statusPath, "Restoring email accounts!", 1)

            try:

                from plogical.mailUtilities import mailUtilities
                for emailAccount in ConfigContent['EmailAddresses']:

                    email = emailAccount['email']
                    # The configuration comes out of the customer's own backup:
                    # it may only name mailboxes of this website's domain.
                    if not own_mailbox(email, self.website.domain):
                        continue
                    username = email.split("@")[0]
                    password = emailAccount['password']

                    result = mailUtilities.createEmailAccount(self.website.domain, username, password)
                    if result[0] == 0:
                        # #logging.statusWriter(statusPath,
                        #                      'Email existed, updating password according to last snapshot. %s' % (
                        #                          email))
                        if mailUtilities.changeEmailPassword(email, password, 1)[0] == 0:
                            # logging.statusWriter(statusPath,
                            #                      'Failed changing password for: %s' % (
                            #                          email))
                            pass
                        else:
                            pass
                            # logging.statusWriter(statusPath,
                            #                      'Password changed for: %s' % (
                            #                          email))

                    else:
                        pass
                        # logging.statusWriter(statusPath,
                        #                      'Email created: %s' % (
                        #                          email))
            except BaseException as msg:
                self.UpdateStatus(f'Error in RestoreConfig while restoring email config. Error: {str(msg)}',
                                          CPBackupsV2.RUNNING)


            ### Restoring DBs

            try:

                from databases.models import Databases, DatabasesUsers

                for database in ConfigContent['databases']:

                    dbName = list(database.keys())[0]

                    if os.path.exists(ProcessUtilities.debugPath):
                        logging.CyberCPLogFileWriter.writeToFile(f'Databasename: {dbName}')

                    first = 1

                    databaseUsers = database[dbName]

                    # The first listed account can be one of the server or a
                    # phpMyAdmin account: the database is registered with its own user.
                    registeredUser = databaseAccounts.restored_database_user(
                        [databaseUser['user'] for databaseUser in databaseUsers])

                    for databaseUser in databaseUsers:

                        dbUser = databaseUser['user']
                        dbHost = databaseUser['host']
                        password = databaseUser['password']

                        if os.path.exists(ProcessUtilities.debugPath):
                            logging.CyberCPLogFileWriter.writeToFile('Database user: %s' % (dbUser))
                            logging.CyberCPLogFileWriter.writeToFile('Database host: %s' % (dbHost))

                        if first:

                            first = 0

                            if registeredUser is None:
                                raise RuntimeError('Backup database has no account metadata: %s' % dbName)
                            result = mysqlUtilities.mysqlUtilities.prepareDatabaseForRestore(dbName, registeredUser, self.website)
                            if result[0] != 1:
                                raise RuntimeError(result[1])

                        if mysqlUtilities.mysqlUtilities.restoreDatabaseUser(dbName, dbUser, password, dbHost) != 1:
                            raise RuntimeError('Database account restore failed: %s' % dbName)
            except BaseException as msg:
                self.UpdateStatus(f'Error in RestoreConfig while restoring database config. Error: {str(msg)}', CPBackupsV2.RUNNING)
                return 0, str(msg)

            return 1, None

        except BaseException as msg:
            return 0, str(msg)

    def InitiateRestore(self):

        ### if restore then status file should be restore status file

        self.restore = 1
        # self.StatusFile = self.StatusFile_Restore

        from websiteFunctions.models import Websites
        from plogical.mysqlUtilities import mysqlUtilities
        self.website = Websites.objects.get(domain=self.data['domain'])

        # A refusal below is reported like any other failure, which clears
        # this working directory.
        self.FinalPathRuctic = f"{self.data['BasePath']}/{self.website.domain}"

        # The snapshot and the path come from the browser. Nothing runs unless
        # they name a snapshot and this website's own files, mail or database.
        try:
            snapshot = snapshot_id(self.data['snapshotid'])
            restoreKind, restoreValue = restore_target(self.data['path'], self.website.domain)
        except (ValueError, KeyError) as error:
            self.UpdateStatus(str(error), CPBackupsV2.FAILED)
            return 0

        self.UpdateStatus('Started restoring,20', CPBackupsV2.RUNNING)

        ## Base path is basically the path set by user where all the backups will be housed

        if not os.path.exists(self.data['BasePath']):
            command = f"mkdir -p {self.data['BasePath']}"
            ProcessUtilities.executioner(command)

            #command = f"chmod 711 {self.data['BasePath']}"
            #ProcessUtilities.executioner(command)

        self.StartingTimeStamp = CPBackupsV2.FetchCurrentTimeStamp()

        ### Init rustic repo in main func so dont need to do again and again

        while (1):

            self.website = Websites.objects.get(domain=self.data['domain'])

            if self.website.BackupLock == 0:

                Disk1 = f"du -sm /home/{self.website.domain}/"
                Disk2 = "2>/dev/null | awk '{print $1}'"

                self.WebsiteDiskUsage = int(
                    ProcessUtilities.outputExecutioner(f"{Disk1} {Disk2}", 'root', True).rstrip('\n'))

                self.CurrentFreeSpaceOnDisk = int(
                    ProcessUtilities.outputExecutioner("df -m / | awk 'NR==2 {print $4}'", 'root', True).rstrip('\n'))

                if self.WebsiteDiskUsage > self.CurrentFreeSpaceOnDisk:
                    self.UpdateStatus(f'Not enough disk space on the server to restore this website.',
                                      CPBackupsV2.FAILED)
                    return 0

                ### Rustic backup final path

                self.FinalPathRuctic = f"{self.data['BasePath']}/{self.website.domain}"

                command = f"mkdir -p {self.FinalPathRuctic}"
                ProcessUtilities.executioner(command)

                command = f'chown cyberpanel:cyberpanel {self.FinalPathRuctic}'
                ProcessUtilities.executioner(command)

                command = f"chmod 711 {self.FinalPathRuctic}"
                ProcessUtilities.executioner(command)

                ### Find Restore path first, if path is db, only then restore it to cp

                status, message = self.RestoreConfig()
                if status == 0:
                    self.UpdateStatus(f'Failed to restore config, Error {message}',
                                      CPBackupsV2.FAILED)
                    return 0

                if restoreKind == 'database':
                    # The dump is imported with the panel's own database account,
                    # so it goes only into a database registered to this website.
                    from databases.models import Databases
                    if not Databases.objects.filter(dbName=restoreValue, website=self.website).exists():
                        self.UpdateStatus('This database does not belong to the selected website.',
                                          CPBackupsV2.FAILED)
                        return 0
                    restoreStatus = mysqlUtilities.restoreDatabaseBackup(
                        restoreValue,
                        None, None,
                        None, None, 1, self.repo,
                        self.website.externalApp, snapshot)
                    if restoreStatus == 0:
                        self.UpdateStatus(
                            'Failed to restore the database: the backup program could not read it from this '
                            'snapshot or the database server did not take it. See the CyberPanel main log.',
                            CPBackupsV2.FAILED)
                        return 0
                    if restoreStatus == 2:
                        # The data is loaded; the objects keep working under the locked import account.
                        self.UpdateStatus(
                            'The database was restored. Its views, triggers or routines could not be given to the '
                            'database user and belong to a locked import account; see the CyberPanel main log.',
                            CPBackupsV2.RUNNING)

                elif restoreKind == 'mail':
                    # Mail saved as a folder tree could only be written back by
                    # running rustic and rclone with privilege on settings the
                    # website's account controls. That is not done.
                    self.UpdateStatus(
                        'The mail in this snapshot was saved as a folder tree by an earlier version of Backup V2. '
                        'The panel does not restore mail in that form. Take a new backup to be able to restore mail.',
                        CPBackupsV2.FAILED)
                    return 0

                elif restoreKind == 'mailarchive':
                    # The website's account reads the archive out of its
                    # repository and the mail account unpacks it.
                    from IncBackups import mailArchive
                    command = mailArchive.helper_command('restore', self.website.domain, self.website.externalApp,
                                                         shlex.split(self.repo)[0], program='rustic',
                                                         snapshot=snapshot)
                    outcome, detail = mailArchive.read_outcome(ProcessUtilities.outputExecutioner(command))

                    if outcome != mailArchive.RESTORED:
                        self.UpdateStatus(CPBackupsV2.StatusText(detail), CPBackupsV2.FAILED)
                        return 0

                    self.UpdateStatus('Mail restored: %s..,90' % CPBackupsV2.StatusText(detail), CPBackupsV2.RUNNING)

                else:

                    # The result is the backup program's own exit status, also
                    # in a restore started from a page.
                    command = restore_command(self.repo, snapshot, restoreValue)
                    restoreStatus, result = ProcessUtilities.outputWithStatus(command, self.website.externalApp)

                    if os.path.exists(ProcessUtilities.debugPath):
                        logging.CyberCPLogFileWriter.writeToFile(str(result))

                    if restoreStatus != 1:
                        reason = CPBackupsV2.FailureText('Failed to restore the selected path', result)
                        if result is None:
                            reason += ' Restore a folder above it.'
                        self.UpdateStatus(reason, CPBackupsV2.FAILED)
                        return 0

                self.UpdateStatus('Completed', CPBackupsV2.COMPLETED)

                return 1


            else:
                time.sleep(5)

                ### If website lock is there for more then 20 minutes it means old backup is stucked or backup job failed, thus continue backup

                if float(CPBackupsV2.FetchCurrentTimeStamp()) > (float(self.StartingTimeStamp) + 1200):
                    self.website = Websites.objects.get(domain=self.data['domain'])
                    self.website.BackupLock = 0
                    self.website.save()

    ### Delete Snapshots

    def DeleteSnapshots(self, deleteString):

        ### if restore then status file should be restore status file

        from websiteFunctions.models import Websites
        self.website = Websites.objects.get(domain=self.data['domain'])

        command = f'rustic -r {self.repo} forget {forget_selection(deleteString)} --prune --password ""  2>/dev/null'
        result = ProcessUtilities.outputExecutioner(command, self.website.externalApp, True)

        if os.path.exists(ProcessUtilities.debugPath):
            logging.CyberCPLogFileWriter.writeToFile(result)

    @staticmethod
    def FetchCurrentSchedules(website):
        try:
            finalConfigPath = f'/home/cyberpanel/v2backups/{website}'

            if os.path.exists(finalConfigPath):
                command = f'cat {finalConfigPath}'
                RetResult = ProcessUtilities.outputExecutioner(command)
                print(repr(RetResult))
                BackupConfig = json.loads(ProcessUtilities.outputExecutioner(command).rstrip('\n'))

                schedules = []
                for value in BackupConfig['schedules']:

                    schedules.append({
                                      'repo': value['repo'],
                                      'frequency': value['frequency'],
                                      'websiteData': value['websiteData'],
                                      'websiteEmails': value['websiteEmails'],
                                      'websiteDatabases': value['websiteDatabases'],
                                      'lastRun': value['lastRun'],
                                      'retention': value['retention'],
                                      'domain': website
                                      })

                return 1, schedules
            else:
                return 1, []

        except BaseException as msg:
            return 0, str(msg)

    @staticmethod
    def refresh_V2Gdive_token(refresh_token):
        try:
            return legacy_access_token(refresh_token)
        except Exception:
            logging.CyberCPLogFileWriter.writeToFile('Google Drive authorization failed.')
            return None

    @staticmethod
    def DeleteSchedule(website, repo, frequency, websiteData, websiteDatabases, websiteEmails):
        try:
            finalConfigPath = f'/home/cyberpanel/v2backups/{website}'

            if os.path.exists(finalConfigPath):
                command = f'cat {finalConfigPath}'
                RetResult = ProcessUtilities.outputExecutioner(command)
                print(repr(RetResult))
                BackupConfig = json.loads(ProcessUtilities.outputExecutioner(command).rstrip('\n'))
                counter = 0

                for value in BackupConfig['schedules']:

                    if value['repo'] == repo and value['frequency'] == frequency and value['websiteData'] == websiteData and \
                            value['websiteEmails'] == websiteEmails and value['websiteDatabases'] == websiteDatabases:
                        del BackupConfig['schedules'][counter]
                        break
                    else:
                        counter = counter  + 1

                FinalContent = json.dumps(BackupConfig)
                WriteToFile = open(finalConfigPath, 'w')
                WriteToFile.write(FinalContent)
                WriteToFile.close()

                return 1, BackupConfig
            else:
                return 1, []

        except BaseException as msg:
            return 0, str(msg)

    @staticmethod
    def CreateScheduleV2(website, repo, frequency, websiteData, websiteDatabases, websiteEmails, retention):
        try:

            # The scheduled job runs as root and reads this entry back.
            entry = schedule_entry(repo, frequency, retention, websiteData, websiteDatabases, websiteEmails)

            finalConfigPath = f'/home/cyberpanel/v2backups/{website}'

            if not os.path.exists('/home/cyberpanel/v2backups/'):

                command = 'mkdir -p /home/cyberpanel/v2backups/'
                ProcessUtilities.executioner(command, 'cyberpanel')


            if os.path.exists(finalConfigPath):

                command = f'cat {finalConfigPath}'
                RetResult = ProcessUtilities.outputExecutioner(command)
                print(repr(RetResult))
                BackupConfig = json.loads(ProcessUtilities.outputExecutioner(command).rstrip('\n'))

                try:
                    BackupConfig['schedules'].append(entry)
                except:
                    BackupConfig['schedules'] = [entry]

                # BackupConfig['schedules'] = {"retention": "7", "frequency": frequency, "websiteData": websiteData,
                #                       "websiteEmails": websiteEmails, "websiteDatabases": websiteDatabases,
                #                       "lastRun": ""}

                FinalContent = json.dumps(BackupConfig)
                WriteToFile = open(finalConfigPath, 'w')
                WriteToFile.write(FinalContent)
                WriteToFile.close()
                return 1, BackupConfig
            else:
                BackupConfig = {'site': website, 'schedules': [entry]}

                FinalContent = json.dumps(BackupConfig)
                WriteToFile = open(finalConfigPath, 'w')
                WriteToFile.write(FinalContent)
                WriteToFile.close()

                return 1, BackupConfig

        except BaseException as msg:
            return 0, str(msg)



    @staticmethod
    def DeleteRepoScheduleV2(website, repo, eu):
        try:
            finalConfigPath = f'/home/{website}/.config/rclone/rclone.conf'

            if os.path.exists(finalConfigPath):
                # The name comes from the browser: only a backend name can
                # select the section that is removed.
                command = remove_section_command(repo, finalConfigPath)
                ProcessUtilities.outputExecutioner(command, eu, True)


                return 1, 'Done'
            else:
                return 0, "Repo not found!"
        except BaseException as msg:
            return 0, str(msg)
    # def BackupEmails(self):
    #
    #     ### This function will backup emails of the website, also need to take care of emails that we need to exclude
    #     ### excluded emails are in a list self.data['ExcludedEmails'] only backup data if backupemail check is on
    #     ## For example if self.data['BackupEmails'] is one then only run this function otherwise not
    #
    #     destination = f'{self.FinalPath}/emails'
    #     source = f'/home/vmail/{self.website.domain}'
    #
    #     ## Pending add user provided folders in the exclude list
    #
    #     exclude = f'--exclude=.cache --exclude=.cache --exclude=.cache --exclude=.wp-cli ' \
    #               f'--exclude=backup --exclude=incbackup --exclude=incbackup --exclude=logs --exclude=lscache'
    #
    #     command = f'mkdir -p {destination}'
    #     ProcessUtilities.executioner(command, 'cyberpanel')
    #
    #     command = f'chown vmail:vmail {destination}'
    #     ProcessUtilities.executioner(command)
    #
    #     command = f'rsync -av  {source}/ {destination}/'
    #     ProcessUtilities.executioner(command, 'vmail')
    #
    #     return 1

    # def BackupDataBases(self):
    #
    #     ### This function will backup databases of the website, also need to take care of database that we need to exclude
    #     ### excluded databases are in a list self.data['ExcludedDatabases'] only backup databases if backupdatabase check is on
    #     ## For example if self.data['BackupDatabase'] is one then only run this function otherwise not
    #
    #     command = f'chown {self.website.externalApp}:{self.website.externalApp} {self.FinalPathRuctic}'
    #     ProcessUtilities.executioner(command)
    #
    #     command = f'rustic init -r {self.FinalPathRuctic} --password ""'
    #     ProcessUtilities.executioner(command, self.website.externalApp)
    #
    #     command = f'chown cyberpanel:cyberpanel {self.FinalPathRuctic}'
    #     ProcessUtilities.executioner(command)
    #
    #     from plogical.mysqlUtilities import mysqlUtilities
    #
    #     for dbs in self.config['databases']:
    #
    #         ### Pending: Need to only backup database present in the list of databases that need backing up
    #
    #         for key, value in dbs.items():
    #             print(f'DB {key}')
    #
    #             if mysqlUtilities.createDatabaseBackup(key, self.FinalPath) == 0:
    #                 self.UpdateStatus(f'Failed to create backup for database {key}.', CPBackupsV2.RUNNING)
    #                 return 0
    #
    #             for dbUsers in value:
    #                 print(f'User: {dbUsers["user"]}, Host: {dbUsers["host"]}, Pass: {dbUsers["password"]}')
    #
    #
    #
    #     return 1

    # def BackupData(self):
    #
    #     ### This function will backup data of the website, also need to take care of directories that we need to exclude
    #     ### excluded directories are in a list self.data['ExcludedDirectories'] only backup data if backupdata check is on
    #     ## For example if self.data['BackupData'] is one then only run this function otherwise not
    #
    #     destination = f'{self.FinalPath}/data'
    #     source = f'/home/{self.website.domain}'
    #
    #     ## Pending add user provided folders in the exclude list
    #
    #     exclude = f'--exclude=.cache --exclude=.cache --exclude=.cache --exclude=.wp-cli ' \
    #               f'--exclude=backup --exclude=incbackup --exclude=incbackup --exclude=logs --exclude=lscache'
    #
    #     command = f'mkdir -p {destination}'
    #     ProcessUtilities.executioner(command, 'cyberpanel')
    #
    #     command = f'chown {self.website.externalApp}:{self.website.externalApp} {destination}'
    #     ProcessUtilities.executioner(command)
    #
    #     command = f'rsync -av {exclude}  {source}/ {destination}/'
    #     ProcessUtilities.executioner(command, self.website.externalApp)
    #
    #     return 1

    def InstallRustic(self):
        """Make sure rustic and rclone are installed. Returns (1, None), or (0, why not).

        Programs that are in place as files of root are left as they are.
        Otherwise plogical/backupV2Programs.py is run: it installs a missing
        program in one fixed version, used only when the downloaded file has
        the checksum the project published for it, and gives an installed
        program's file to root without changing the program. The installer
        runs with privilege and takes nothing from the request.
        """
        try:
            from plogical import backupV2Programs

            if backupV2Programs.present():
                return 1, None

            output = ProcessUtilities.outputExecutioner(backupV2Programs.install_command())
            return backupV2Programs.read_outcome(output)

        except BaseException as msg:
            print('Error: %s' % msg)
            return 0, str(msg)


if __name__ == "__main__":
    try:
        parser = argparse.ArgumentParser(description='CyberPanel Backup Generator')
        parser.add_argument('function', help='Specify a function to call!')
        parser.add_argument('--path', help='')

        args = parser.parse_args()

        if args.function == "BackupDataBases":
            cpbuv2 = CPBackupsV2({'finalPath': args.path})
            # cpbuv2.BackupDataBases()

    except:
        cpbuv2 = CPBackupsV2(
            {'function': 'InitiateRestore', 'domain': 'cyberpanel.net', 'BasePath': '/home/backup', 'SnapShotID': 1,
             'BackendName': 'usman'})
        cpbuv2.InitiateRestore()
