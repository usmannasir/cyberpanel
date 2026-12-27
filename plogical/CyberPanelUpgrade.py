import json
import os.path
import sys
import argparse
import requests

sys.path.append('/usr/local/CyberCP')
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "CyberCP.settings")

class UpgradeCyberPanel:

    LogURL = "https://platform.cyberpersons.com/settings/RecvData"

    def __init__(self, branch, mail, dns, ftp):
        ipFile = "/etc/cyberpanel/machineIP"
        f = open(ipFile)
        ipData = f.read()
        self.ipAddress = ipData.split('\n', 1)[0]
        self.branch = branch
        self.mail = mail
        self.ftp = ftp
        self.dns = dns

    def PostStatus(self, message):
        finalData = json.dumps({'ipAddress': self.ipAddress, "UpgradeCyberPanelStatus": message})

        try:
            resp = requests.post(UpgradeCyberPanel.LogURL, data=finalData, timeout=10)
        except:
            pass

    def UpgardeNow(self):
        from cyberpanel_firewall_migration import CSF_UPGRADE_MESSAGE, csf_present

        if csf_present():
            self.PostStatus(CSF_UPGRADE_MESSAGE + ' [404]')
            return 0

        from plogical.upgrade import Upgrade

        ## If any update command fails this check make sure upgrade process does not quit

        Upgrade.FromCloud = 1

        # downloadAndUpgrade stages source and private state before activation,
        # and restores the original tree if activation fails. A second rollback
        # through a fixed CyberCPBak directory could restore stale files.

        self.PostStatus('Upgrading/Downgrading to branch %s..,10' % (self.branch))

        status, message = Upgrade.downloadAndUpgrade(None, self.branch)

        if status == 0:
            self.PostStatus('Failed to upgrade, error %s.[404]' % (message))
            return 0

        self.PostStatus('CyberPanel is now on %s..,40' % (self.branch))

        ##

        self.PostStatus('Updating database..,45')

        Upgrade.mailServerMigrations()
        Upgrade.emailMarketingMigrationsa()
        Upgrade.dockerMigrations()
        Upgrade.CLMigrations()
        Upgrade.IncBackupMigrations()
        Upgrade.applyLoginSystemMigrations()
        if not Upgrade.applyFirewallMigrations():
            self.PostStatus('Required firewall database migrations failed. [404]')
            return 0
        Upgrade.s3BackupMigrations()
        Upgrade.containerMigrations()
        Upgrade.manageServiceMigrations()
        Upgrade.repairDatabaseGrants()
        Upgrade.reportN8NSites()
        Upgrade.relocateScannerBackups()
        Upgrade.removeStaleBackupStaging()
        Upgrade.removeLoggedPasswords()

        self.PostStatus('Database updated.,55')

        ## Put function here to update custom ACLs

        Upgrade.UpdateConfigOfCustomACL()
        Upgrade.enableServices()
        Upgrade.someDirectories()
        Upgrade.GeneralMigrations()

        # Each of these two steps handles its own errors and lets one thing
        # out: an OpenLiteSpeed configuration change the server could not be
        # brought back from. That ends the upgrade here and is reported like
        # every other failure of it.
        #
        # This script and the Upgrade class it imported belong to the release
        # that was installed when the upgrade began. A step that a release
        # adds to this list therefore first runs on the upgrade after the one
        # that installs it.
        try:
            Upgrade.sensitiveFileProtectionMigration()
            Upgrade.reconcileHTTPSListenerMaps()
        except Exception as error:
            self.PostStatus('OpenLiteSpeed configuration migration failed, error %s. [404]' % (error))
            return 0

        ## Upgrade version

        self.PostStatus('Fixing permissions,70')

        Upgrade.fixPermissions()

        ##

        Upgrade.upgradeVersion()
        Upgrade.UpdateMaxSSLCons()

        command = 'systemctl restart lscpd'
        if not Upgrade.executioner(command, command, 1):
            self.PostStatus('Failed to execute %s. [404]' % (command))
            return 0

        self.PostStatus('CyberPanel Upgraded/Downgraded to %s. [200]' % (self.branch))


def main():
    parser = argparse.ArgumentParser(description='CyberPanel Installer')
    parser.add_argument('--branch', help='Branch to install.')
    parser.add_argument('--mail', help='Upgrade mail services.')
    parser.add_argument('--dns', help='Upgrade dns services.')
    parser.add_argument('--ftp', help='Upgrade ftp services.')

    args = parser.parse_args()

    uc = UpgradeCyberPanel(args.branch,int(args.mail),int(args.dns),int(args.ftp))
    return 1 if uc.UpgardeNow() == 0 else 0


if __name__ == "__main__":
    sys.exit(main())
