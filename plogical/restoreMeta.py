#!/usr/local/CyberCP/bin/python
import os.path
import sys

sys.path.append('/usr/local/CyberCP')
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "CyberCP.settings")
import django
django.setup()

from websiteFunctions.models import Websites
from plogical.CyberCPLogFileWriter import CyberCPLogFileWriter as logging
from xml.etree import ElementTree
import plogical.mysqlUtilities as mysqlUtilities
from plogical import databaseAccounts
from databases.models import Databases
import argparse
from managePHP.phpConfig import stored_php_selection
from plogical.acl import ACLManager
from plogical.backupV2Repository import own_mailbox
from plogical.fileSystemSecurity import read_text_file_under
from plogical.siteValues import checked_backup_metadata, site_home
try:
    from plogical.virtualHostUtilities import virtualHostUtilities
    from plogical.mailUtilities import mailUtilities
    from plogical.processUtilities import ProcessUtilities
except:
    pass


class restoreMeta():

    @staticmethod
    def startRestore(metaPath, statusPath, websiteName):
        """Rebuild what the metadata of a website lists, for that website and no other.

        The metadata lies in the website's own folder, whose owner can write
        anything into it, and this runs as root. The website is therefore the
        one the restore was started for, and every name in the file is held to
        what its owner could create on the pages.
        """
        try:

            website = Websites.objects.get(domain=websiteName)
            masterDomain = website.domain
            owner = website.admin
            ownerACL = ACLManager.loadedACL(owner.pk)

            backupMetaData = ElementTree.fromstring(
                read_text_file_under(site_home(masterDomain), metaPath).encode('utf-8'))
            checked_backup_metadata(backupMetaData, masterDomain)
            for name in ([child.findtext('domain') for child in backupMetaData.findall('ChildDomains/domain')]
                         + [alias.text for alias in backupMetaData.findall('Aliases/alias')]):
                if ACLManager.checkSiteName(name, owner, ownerACL, masterDomain=masterDomain) == 0:
                    raise ValueError(ACLManager.siteNameError(name, ownerACL))

            ########### Creating child/sub/addon/parked domains

            logging.statusWriter(statusPath, "Creating Child Domains!", 1)

            ### Restoring Child Domains if any.

            childDomains = backupMetaData.findall('ChildDomains/domain')

            try:
                for childDomain in childDomains:

                    domain = childDomain.find('domain').text
                    phpSelection = childDomain.find('phpSelection').text
                    path = childDomain.find('path').text
                    from plogical.childDomainState import normalize_child_state
                    savedState = childDomain.findtext('state')
                    independentState = None if savedState is None else normalize_child_state(savedState)

                    result = virtualHostUtilities.createDomain(masterDomain, domain, stored_php_selection(phpSelection), path, 0, 0, 0,
                                                               owner.userName, 0, independentState=independentState)
                    if result[0] != 1:
                        raise RuntimeError('Could not restore child domain %s: %s' % (domain, result[1]))
                    virtualHostUtilities.restoreChildDomainState(domain, independentState, masterDomain)
            except BaseException as msg:
                logging.writeToFile(str(msg) + " [startRestore]")
                return 0

            ## Restore Aliases

            logging.statusWriter(statusPath, "Restoring Domain Aliases!", 1)

            aliases = backupMetaData.findall('Aliases/alias')

            for items in aliases:
                virtualHostUtilities.createAlias(masterDomain, items.text, 0, "", "", owner.userName)

            ## Restoring email accounts

            logging.statusWriter(statusPath, "Restoring email accounts!", 1)

            emailAccounts = backupMetaData.findall('emails/emailAccount')

            try:
                for emailAccount in emailAccounts:

                    email = emailAccount.find('email').text
                    if not own_mailbox(email, masterDomain):
                        logging.statusWriter(statusPath, 'Left out, because it is not a mailbox of this website: %r'
                                             % str(email)[:80])
                        continue
                    username = email.split("@")[0]
                    password = emailAccount.find('password').text

                    result = mailUtilities.createEmailAccount(masterDomain, username, password)
                    if result[0] == 0:
                        logging.statusWriter(statusPath, 'Email existed, updating password according to last snapshot. %s' % (email))
                        if mailUtilities.changeEmailPassword(email, password, 1)[0] == 0:
                            logging.statusWriter(statusPath,
                                                 'Failed changing password for: %s' % (
                                                     email))
                        else:
                            logging.statusWriter(statusPath,
                                                 'Password changed for: %s' % (
                                                     email))

                    else:
                        logging.statusWriter(statusPath,
                                             'Email created: %s' % (
                                                 email))

            except BaseException as msg:
                logging.writeToFile(str(msg) + " [startRestore]")
                return 0

            ## Emails restored

            ## restoring databases

            logging.statusWriter(statusPath, "Restoring Databases!", 1)

            ## Create databases

            databases = backupMetaData.findall('Databases/database')

            for database in databases:

                dbName = database.find('dbName').text

                logging.writeToFile('Multi-user database backup metadata detected..')

                first = 1

                databaseUsers = database.findall('databaseUsers')

                # The first listed account can be one of the server or a
                # phpMyAdmin account: the database is registered with its own user.
                registeredUser = databaseAccounts.restored_database_user(
                    [databaseUser.findtext('dbUser') for databaseUser in databaseUsers])

                for databaseUser in databaseUsers:

                    dbUser = databaseUser.find('dbUser').text
                    dbHost = databaseUser.find('dbHost').text
                    password = databaseUser.find('password').text

                    if os.path.exists(ProcessUtilities.debugPath):
                        logging.writeToFile('Database user: %s' % (dbUser))
                        logging.writeToFile('Database host: %s' % (dbHost))

                    if first:

                        first = 0

                        if registeredUser is None:
                            raise RuntimeError('Backup database has no account metadata: %s' % dbName)
                        result = mysqlUtilities.mysqlUtilities.prepareDatabaseForRestore(dbName, registeredUser,
                                                                                         website)
                        if result[0] != 1:
                            raise RuntimeError(result[1])

                    if mysqlUtilities.mysqlUtilities.restoreDatabaseUser(dbName, dbUser, password, dbHost) != 1:
                        raise RuntimeError('Database account restore failed: %s' % dbName)


            ## Databases restored

            try:
                os.remove(metaPath)
            except:
                pass

            return 1
        except BaseException as msg:
            logging.writeToFile(str(msg) + " [startRestore]")
            logging.statusWriter(statusPath, 'Database metadata restore failed: %s [404]' % msg)
            return 0

def main():

    parser = argparse.ArgumentParser(description='CyberPanel Installer')
    parser.add_argument('function', help='Specific a function to call!')
    parser.add_argument('--metaPath', help='')
    parser.add_argument('--statusFile', help='!')
    parser.add_argument('--website', help='The website whose metadata this is.')

    ## backup restore arguments

    parser.add_argument('--backupFile', help='')
    parser.add_argument('--dir', help='')

    args = parser.parse_args()


    if args.function == "submitRestore":
        raise SystemExit(0 if restoreMeta.startRestore(args.metaPath, args.statusFile, args.website) == 1 else 1)

if __name__ == "__main__":
    main()
