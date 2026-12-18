import sys
sys.path.append('/usr/local/CyberCP')
from plogical import CyberCPLogFileWriter as logging
import subprocess
import shlex
import argparse
from plogical.virtualHostUtilities import virtualHostUtilities
import os
import tarfile
import shutil
import time
import tempfile
from plogical.mailUtilities import mailUtilities
from plogical.processUtilities import ProcessUtilities
from plogical.installUtilities import installUtilities

class modSec:

    installLogPath = "/home/cyberpanel/modSecInstallLog"
    tempRulesFile = "/home/cyberpanel/tempModSecRules"
    mirrorPath = "cyberpanel.net"

    # Compatible ModSecurity binaries (built against custom OLS headers)
    # These prevent ABI incompatibility crashes (Signal 11/SIGSEGV)
    MODSEC_COMPATIBLE = {
        'rhel8': {'url': 'https://cyberpanel.net/mod_security-3.0.18-x86_64-rhel8.so',
                  'sha256': '334031c8ff71b8e4a0a33a0adcacce78e26ee2e306ba1141ee28e675c1808382',
                  'core_sha256': '7e4e05830ee934a75ae03234aa00f7730512cd0e51b2a47e234cf95824898341'},
        'rhel9': {'url': 'https://cyberpanel.net/mod_security-3.0.18-crs-x86_64-rhel9.so',
                  'sha256': '80d5bf95560f611600a39740309ecebbe63516a3d4d44108ebdbc91de864f070',
                  'core_sha256': '5939c7e1be46f875158e8a2aad70f3e4ceed17872eb2a891c9c703deade0fb43'},
        'rhel10': {'url': 'https://cyberpanel.net/mod_security-3.0.18-x86_64-rhel10.so',
                   'sha256': '35df338c6084034c50433310df277f954cf7d85052b04121e996d9f4ef804e67',
                   'core_sha256': '5ca855133e96f1fd1062939c9d97686e431a137e4fd22a901bfecb0546510e45'},
        'ubuntu': {'url': 'https://cyberpanel.net/mod_security-3.0.18-crs-x86_64-ubuntu.so',
                   'sha256': 'a4e65b63574dd18dc59f8ea7a5e2247edcd0ec2f603415b00ab3f7216c6f6f37',
                   'core_sha256': 'f2f20c9bd50bc24dc241a78461f02118eb14cbd171f93236e5f4fa936be0129f'},
        'ubuntu26': {'url': 'https://cyberpanel.net/mod_security-3.0.18-crs-x86_64-ubuntu26.so',
                     'sha256': 'c1b3b8f6ec1f6f4444496407d8bee8ae3a06db4f852e21e2c2010becf3d44164',
                     'core_sha256': 'f2f20c9bd50bc24dc241a78461f02118eb14cbd171f93236e5f4fa936be0129f'},
        'ubuntu22': {'url': 'https://cyberpanel.net/mod_security-3.0.18-crs-x86_64-ubuntu.so',
                     'sha256': 'a4e65b63574dd18dc59f8ea7a5e2247edcd0ec2f603415b00ab3f7216c6f6f37',
                     'core_sha256': '348fe4e7f962556270eece2e7e4657e8dbb2608e729f814d2a28087788ad019d'}}

    # Accept the previous official pairs on installations awaiting upgrade.
    MODSEC_PREVIOUS = {
        'rhel8': (
            {'url': 'https://cyberpanel.net/mod_security-3.0.18-x86_64-rhel8.so',
             'sha256': '334031c8ff71b8e4a0a33a0adcacce78e26ee2e306ba1141ee28e675c1808382',
             'core_sha256': 'eae983e9f4e5aa0535687a30e9714d2d337b21308e14b30b62975b0133292aa9'},
            {'url': 'https://cyberpanel.net/mod_security-2.5.6-x86_64-rhel8.so',
             'sha256': '12b5139447af8c5a17a9d278746f0d5f20e90e2a620951a15e4945ab0a75f708',
             'core_sha256': 'b03111ae378b56cb487c3cb57d19e1f0adc1145516454f1eb7a7093661ccbc2b'},),
        'rhel9': (
            {'url': 'https://cyberpanel.net/mod_security-3.0.18-crs-x86_64-rhel9.so',
             'sha256': '80d5bf95560f611600a39740309ecebbe63516a3d4d44108ebdbc91de864f070',
             'core_sha256': 'd31b655414891f19dfe42aa5d332432ef60b9cf31a3aad2c01b47c3440e26052'},
            {'url': 'https://cyberpanel.net/mod_security-crs-scopes-x86_64-rhel9.so',
             'sha256': 'e45ab08d016a22b5cb3ae4a10babeb848a1a6a8f14c9bc49d288a25462f872f1',
             'core_sha256': '0792b848f9912ee092f17272575513a960bcc23e5a237e95b8c632e7ed2513df'},
            {'url': 'https://cyberpanel.net/mod_security-2.5.6-x86_64-rhel9.so',
             'sha256': '0e9ea48580bdb103131506ce2258ae910cfc2e49c6ca742ea8d1e0927909c9e9',
             'core_sha256': '03e0b86b6ecd6605896c6e8049f1d4ff80cb88bfc667e74f5a48acf34dfa2aec'},),
        'rhel10': (
            {'url': 'https://cyberpanel.net/mod_security-3.0.18-x86_64-rhel10.so',
             'sha256': '35df338c6084034c50433310df277f954cf7d85052b04121e996d9f4ef804e67',
             'core_sha256': '840abf736ab4f76879595c1861fa025cc7e5a515f9f78ce6fcd775f83a45e880'},
            {'url': 'https://cyberpanel.net/mod_security-2.5.6-x86_64-rhel10.so',
             'sha256': 'a6748193c53193accdba1799019a1149fa6fbddc4bca847f1a6361450b006bde',
             'core_sha256': 'fb65d7f438da8f7dfa4057b9c42d5f0b50d8b742e0e9bef1959fc0b432837c96'},),
        'ubuntu': (
            {'url': 'https://cyberpanel.net/mod_security-3.0.18-crs-x86_64-ubuntu.so',
             'sha256': 'a4e65b63574dd18dc59f8ea7a5e2247edcd0ec2f603415b00ab3f7216c6f6f37',
             'core_sha256': '404fcb6dfd57a203d29991025dbe775fec3698e94d62170ee90bb479ad527d2b'},
            {'url': 'https://cyberpanel.net/mod_security-crs-scopes-x86_64-ubuntu.so',
             'sha256': '62e0feec6a3914e889750cef4e07942db21ba35c77ffa83c86f707e4d4463fbe',
             'core_sha256': 'b9cc7c65c56349f3a10ede68c59ae6188bb6eda6ace4d1f3f27b827d3caf83b5'},
            {'url': 'https://cyberpanel.net/mod_security-2.5.6-x86_64-ubuntu.so',
             'sha256': '640966b5c93922809327db4df59c5955d32211a7faad0311863236d98a617536',
             'core_sha256': 'a533f7158c2d40c354b6bdc71cd1742ad269ce051e57030a5a9b8c25cac76a1f'},),
        'ubuntu26': (
            {'url': 'https://cyberpanel.net/mod_security-3.0.18-crs-x86_64-ubuntu26.so',
             'sha256': 'c1b3b8f6ec1f6f4444496407d8bee8ae3a06db4f852e21e2c2010becf3d44164',
             'core_sha256': '404fcb6dfd57a203d29991025dbe775fec3698e94d62170ee90bb479ad527d2b'},
            {'url': 'https://cyberpanel.net/mod_security-crs-scopes-x86_64-ubuntu26.so',
             'sha256': '3f6711cb51fe2fb896a54582d01d19f92f48fabc89b43a07667af54c42115153',
             'core_sha256': 'b9cc7c65c56349f3a10ede68c59ae6188bb6eda6ace4d1f3f27b827d3caf83b5'},
            {'url': 'https://cyberpanel.net/mod_security-2.5.6-x86_64-ubuntu26.so',
             'sha256': '057dd4a47ec7baa189f71c26a3ca4b180eea168c17d3a83c69dd47e4bc3df9ae',
             'core_sha256': 'a533f7158c2d40c354b6bdc71cd1742ad269ce051e57030a5a9b8c25cac76a1f'},),
        'ubuntu22': (
            {'url': 'https://cyberpanel.net/mod_security-3.0.18-crs-x86_64-ubuntu.so',
             'sha256': 'a4e65b63574dd18dc59f8ea7a5e2247edcd0ec2f603415b00ab3f7216c6f6f37',
             'core_sha256': '3cf1fa648c024f472e0c646544794a9d1b34dc44c7ed56697c1a4bd33ff7fa36'},
            {'url': 'https://cyberpanel.net/mod_security-crs-scopes-x86_64-ubuntu.so',
             'sha256': '62e0feec6a3914e889750cef4e07942db21ba35c77ffa83c86f707e4d4463fbe',
             'core_sha256': '863687f29a529d379224fe32115d9326028038dd2d38e5aac26ddb4bc5a3bf55'},
            {'url': 'https://cyberpanel.net/mod_security-crs-scopes-x86_64-ubuntu.so',
             'sha256': '62e0feec6a3914e889750cef4e07942db21ba35c77ffa83c86f707e4d4463fbe',
             'core_sha256': 'b9cc7c65c56349f3a10ede68c59ae6188bb6eda6ace4d1f3f27b827d3caf83b5'},
            {'url': 'https://cyberpanel.net/mod_security-2.5.6-x86_64-ubuntu.so',
             'sha256': '640966b5c93922809327db4df59c5955d32211a7faad0311863236d98a617536',
             'core_sha256': 'a533f7158c2d40c354b6bdc71cd1742ad269ce051e57030a5a9b8c25cac76a1f'},)}

    @staticmethod
    def detectPlatform():
        """Select the native ModSecurity build, without guessing unknown OS ABIs."""
        try:
            with open('/etc/os-release') as handle:
                values = dict(line.strip().split('=', 1) for line in handle if '=' in line)
            os_id = values.get('ID', '').strip('"\'').lower()
            version = values.get('VERSION_ID', '').strip('"\'')
            major = int(version.split('.')[0])
            if os_id == 'ubuntu':
                if major == 26:
                    return 'ubuntu26'
                if version == '22.04':
                    return 'ubuntu22'
                if major in (22, 24):
                    return 'ubuntu'
                return None
            if os_id == 'debian':
                return 'ubuntu' if major >= 12 else None
            if os_id in ('rhel', 'almalinux', 'rocky', 'centos', 'cloudlinux', 'ol'):
                return 'rhel%d' % major if major in (8, 9, 10) else None
        except (OSError, ValueError):
            pass
        return None

    @staticmethod
    def downloadCompatibleModSec(platform):
        """Install a verified module only alongside the matching custom core ABI."""
        try:
            import hashlib
            import re
            config = modSec.MODSEC_COMPATIBLE.get(platform)
            if not config or not re.fullmatch(r'[0-9a-f]{64}', config['sha256']):
                logging.CyberCPLogFileWriter.writeToFile(
                    "No published compatible ModSecurity for platform %s" % platform)
                return False
            with open('/usr/local/lsws/bin/openlitespeed', 'rb') as core:
                core_bytes = core.read()
                core_digest = hashlib.sha256(core_bytes).hexdigest()
                # Match an exact published core/WAF pair, including retained
                # earlier Jammy pairs while an installation awaits upgrade.
                candidates = (config,) + modSec.MODSEC_PREVIOUS.get(platform, ())
                config = next((entry for entry in candidates
                               if core_digest == entry.get('core_sha256')), {})
                if (b'cyberpanel_lsi_api_abi_v1' not in core_bytes or
                        core_digest != config.get('core_sha256') or
                        not re.fullmatch(r'[0-9a-f]{64}', config.get('sha256', ''))):
                    logging.CyberCPLogFileWriter.writeToFile(
                        "Upgrade CyberPanel to the complete compatible OpenLiteSpeed security bundle before installing this ModSecurity build")
                    return False
            modsec_path = '/usr/local/lsws/modules/mod_security.so'
            with tempfile.TemporaryDirectory(prefix='.modsec-', dir=os.path.dirname(modsec_path)) as staging:
                tmp_path = os.path.join(staging, 'mod_security.so')
                if subprocess.call(['wget', '--https-only', '-q', config['url'], '-O', tmp_path]) != 0:
                    return False
                digest = hashlib.sha256()
                with open(tmp_path, 'rb') as artifact:
                    for block in iter(lambda: artifact.read(65536), b''):
                        digest.update(block)
                if digest.hexdigest() != config['sha256']:
                    logging.CyberCPLogFileWriter.writeToFile('ModSecurity checksum mismatch')
                    return False
                dependencies = subprocess.run(['ldd', tmp_path], stdout=subprocess.PIPE, stderr=subprocess.PIPE, universal_newlines=True, timeout=30)
                if dependencies.returncode != 0 or 'not found' in dependencies.stdout + dependencies.stderr:
                    logging.CyberCPLogFileWriter.writeToFile('ModSecurity runtime dependencies are unavailable')
                    return False
                if os.path.exists(modsec_path):
                    shutil.copy2(modsec_path, modsec_path + '.stock')
                os.chmod(tmp_path, 0o644)
                os.replace(tmp_path, modsec_path)
            logging.CyberCPLogFileWriter.writeToFile('Installed compatible ModSecurity binary')
            return True
        except Exception as error:
            logging.CyberCPLogFileWriter.writeToFile(str(error) + ' [downloadCompatibleModSec]')
            return False



    @staticmethod
    def isCustomOLSBinaryInstalled():
        """Detect if custom OpenLiteSpeed binary is installed"""
        try:
            OLS_BINARY_PATH = "/usr/local/lsws/bin/openlitespeed"

            if not os.path.exists(OLS_BINARY_PATH):
                return False

            # Check for PHPConfig function signature in binary
            command = f'strings {OLS_BINARY_PATH}'
            result = subprocess.run(command, shell=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE, universal_newlines=True, timeout=10)

            if result.returncode == 0:
                # Look for custom binary markers
                return 'set_php_config_value' in result.stdout or 'PHPConfig LSIAPI' in result.stdout

            return False

        except Exception as msg:
            logging.CyberCPLogFileWriter.writeToFile(f"WARNING: Could not detect OLS binary type: {msg}")
            return False

    @staticmethod
    def detectBinarySuffix():
        """Detect which binary suffix to use based on OS distribution
        Returns 'ubuntu' for Ubuntu/Debian systems
        Returns 'rhel8' for RHEL/AlmaLinux/Rocky 8.x systems
        Returns 'rhel9' for RHEL/AlmaLinux/Rocky 9.x systems
        """
        try:
            # Check if we're on RHEL/CentOS/AlmaLinux or Ubuntu/Debian
            if os.path.exists('/etc/os-release'):
                with open('/etc/os-release', 'r') as f:
                    os_release = f.read().lower()

                # Check for Ubuntu/Debian FIRST
                if 'ubuntu' in os_release or 'debian' in os_release:
                    return 'ubuntu'

                # Check for RHEL-based distributions
                if any(x in os_release for x in ['almalinux', 'rocky', 'rhel', 'centos stream']):
                    # Extract version number
                    for line in os_release.split('\n'):
                        if 'version_id' in line:
                            version = line.split('=')[1].strip('"').split('.')[0]
                            if version == '9':
                                return 'rhel9'
                            elif version == '8':
                                return 'rhel8'

            # Check CentOS/RHEL path (legacy method)
            if os.path.exists('/etc/redhat-release'):
                data = open('/etc/redhat-release', 'r').read()
                if 'release 9' in data:
                    return 'rhel9'
                elif 'release 8' in data:
                    return 'rhel8'

            # Default to ubuntu
            return 'ubuntu'

        except Exception as msg:
            logging.CyberCPLogFileWriter.writeToFile(f"Error detecting OS: {msg}, defaulting to Ubuntu binaries")
            return 'ubuntu'

    @staticmethod
    def installCompatibleModSecurity():
        """Use the release-pinned module and ABI/dependency checks for custom OLS."""
        try:
            mailUtilities.checkHome()
            with open(modSec.installLogPath, 'w') as log:
                log.write("Installing release-compatible ModSecurity...\n")
            if not modSec.downloadCompatibleModSec(modSec.detectPlatform()):
                raise RuntimeError("No verified compatible module could be installed; check the installation log")
            with open(modSec.installLogPath, 'a') as log:
                log.write("ModSecurity Installed (ABI-compatible version).[200]\n")
            return 1
        except Exception as error:
            with open(modSec.installLogPath, 'a') as log:
                log.write("ERROR: %s\nCan not be installed.[404]\n" % error)
            logging.CyberCPLogFileWriter.writeToFile(str(error) + " [installCompatibleModSecurity]")
            return 0

    @staticmethod
    def installModSec():
        try:
            mailUtilities.checkHome()

            # Check if custom OLS binary is installed
            if modSec.isCustomOLSBinaryInstalled():
                # Install compatible ModSecurity for custom OLS
                with open(modSec.installLogPath, 'w') as f:
                    f.write("Detected custom OpenLiteSpeed binary\n")
                    f.write("Installing ABI-compatible ModSecurity...\n")

                return modSec.installCompatibleModSecurity()

            # Stock OLS binary - use package manager as usual
            if ProcessUtilities.decideDistro() == ProcessUtilities.centos or ProcessUtilities.decideDistro() == ProcessUtilities.cent8:
                command = 'sudo yum install ols-modsecurity -y'
            else:
                command = 'sudo DEBIAN_FRONTEND=noninteractive apt-get install ols-modsecurity -y'

            cmd = shlex.split(command)

            with open(modSec.installLogPath, 'w') as f:
                res = subprocess.call(cmd, stdout=f)

            if res != 0:
                writeToFile = open(modSec.installLogPath, 'a')
                writeToFile.writelines("Can not be installed.[404]\n")
                writeToFile.close()
                logging.CyberCPLogFileWriter.writeToFile("[Could not Install]")
                return 0
            else:
                writeToFile = open(modSec.installLogPath, 'a')
                writeToFile.writelines("Package installation completed; checking compatibility.\n")
                writeToFile.close()

            # Check if custom OLS binary is installed - if so, replace with compatible ModSecurity
            custom_ols_marker = "/usr/local/lsws/modules/cyberpanel_ols.so"
            if os.path.exists(custom_ols_marker):
                writeToFile = open(modSec.installLogPath, 'a')
                writeToFile.writelines("Custom OLS detected, installing compatible ModSecurity...\n")
                writeToFile.close()

                platform = modSec.detectPlatform()
                if modSec.downloadCompatibleModSec(platform):
                    writeToFile = open(modSec.installLogPath, 'a')
                    writeToFile.writelines("Compatible ModSecurity installed successfully.\n")
                    writeToFile.close()
                else:
                    writeToFile = open(modSec.installLogPath, 'a')
                    writeToFile.writelines("ERROR: Could not install compatible ModSecurity.[404]\n")
                    writeToFile.close()
                    return 0

            with open(modSec.installLogPath, 'a') as log:
                log.write("ModSecurity Installed.[200]\n")
            return 1
        except BaseException as msg:
            with open(modSec.installLogPath, 'a') as log:
                log.write("ERROR: %s\nCan not be installed.[404]\n" % msg)
            logging.CyberCPLogFileWriter.writeToFile(str(msg) + "[installModSec]")
            return 0

    @staticmethod
    def installModSecConfigs():
        try:
            ## Try making a dir that will store ModSec configurations
            path = os.path.join(virtualHostUtilities.Server_root,"conf/modsec")
            try:
                os.mkdir(path)
            except:
                logging.CyberCPLogFileWriter.writeToFile(
                    "ModSecurity rules directory already exists." + "  [installModSecConfigs]")

            initialConfigs = """
module mod_security {
modsecurity  on
modsecurity_rules `
SecDebugLogLevel 0
SecDebugLog /usr/local/lsws/logs/modsec.log
SecAuditEngine on
SecAuditLogRelevantStatus "^(?:5|4(?!04))"
SecAuditLogParts AFH
SecAuditLogType Serial
SecAuditLog /usr/local/lsws/logs/auditmodsec.log
SecRuleEngine On
`
modsecurity_rules_file /usr/local/lsws/conf/modsec/rules.conf
}
"""

            confFile = os.path.join(virtualHostUtilities.Server_root,"conf/httpd_config.conf")

            confData = open(confFile).readlines()
            confData.reverse()

            modSecConfigFlag = False

            for items in confData:
                if items.find('module mod_security') > -1:
                    modSecConfigFlag = True
                    break

            if modSecConfigFlag == False:
                conf = open(confFile,'a+')
                conf.write(initialConfigs)
                conf.close()

            rulesFilePath = os.path.join(virtualHostUtilities.Server_root,"conf/modsec/rules.conf")

            if not os.path.exists(rulesFilePath):
                initialRules = """SecRule ARGS "\.\./" "t:normalisePathWin,id:99999,severity:4,msg:'Drive Access' ,log,auditlog,deny"
"""
                rule = open(rulesFilePath,'a+')
                rule.write(initialRules)
                rule.close()

            # Loading the package alone does not activate the newly written module block.
            validation = subprocess.run(
                [os.path.join(virtualHostUtilities.Server_root, 'bin/openlitespeed'), '-t'],
                stdout=subprocess.PIPE, stderr=subprocess.PIPE, universal_newlines=True, timeout=30)
            # OLS -t returns 1 for warnings, 2 for errors.
            if validation.returncode not in (0, 1) or "[ERROR]" in validation.stderr + validation.stdout:
                raise RuntimeError("OpenLiteSpeed configuration validation failed; server was not restarted: " +
                                   (validation.stderr + validation.stdout)[-2000:])
            activation = subprocess.run(
                [os.path.join(virtualHostUtilities.Server_root, 'bin/lswsctrl'), 'restart'],
                stdout=subprocess.PIPE, stderr=subprocess.PIPE, universal_newlines=True, timeout=60)
            if activation.returncode != 0:
                raise RuntimeError("OpenLiteSpeed could not activate ModSecurity: " +
                                   (activation.stderr + activation.stdout)[-2000:])
            print("1,None")
            return

        except BaseException as msg:
            logging.CyberCPLogFileWriter.writeToFile(
                str(msg) + "  [installModSecConfigs]")
            print("0," + str(msg))

    @staticmethod
    def saveModSecConfigs(tempConfigPath):
        try:

            data = open(tempConfigPath).readlines()
            os.remove(tempConfigPath)

            if ProcessUtilities.decideServer() == ProcessUtilities.OLS:

                confFile = os.path.join(virtualHostUtilities.Server_root, "conf/httpd_config.conf")
                confData = open(confFile).readlines()
                conf = open(confFile, 'w')

                for items in confData:

                    if items.find('modsecurity ') > -1:
                        conf.writelines(data[0])
                        continue
                    elif items.find('SecAuditEngine ') > -1:
                        conf.writelines(data[1])
                        continue
                    elif items.find('SecRuleEngine ') > -1:
                        conf.writelines(data[2])
                        continue
                    elif items.find('SecDebugLogLevel') > -1:
                        conf.writelines(data[3])
                        continue
                    elif items.find('SecAuditLogRelevantStatus ') > -1:
                        conf.writelines(data[5])
                        continue
                    elif items.find('SecAuditLogParts ') > -1:
                        conf.writelines(data[4])
                        continue
                    elif items.find('SecAuditLogType ') > -1:
                        conf.writelines(data[6])
                        continue
                    else:
                        conf.writelines(items)

                conf.close()

                installUtilities.reStartLiteSpeed()

                print("1,None")
                return
            else:
                confFile = os.path.join(virtualHostUtilities.Server_root, "conf/modsec.conf")
                confData = open(confFile).readlines()
                conf = open(confFile, 'w')

                for items in confData:

                    if items.find('SecAuditEngine ') > -1:
                        conf.writelines(data[0])
                        continue
                    elif items.find('SecRuleEngine ') > -1:
                        conf.writelines(data[1])
                        continue
                    elif items.find('SecDebugLogLevel') > -1:
                        conf.writelines(data[2])
                        continue
                    elif items.find('SecAuditLogRelevantStatus ') > -1:
                        conf.writelines(data[4])
                        continue
                    elif items.find('SecAuditLogParts ') > -1:
                        conf.writelines(data[3])
                        continue
                    elif items.find('SecAuditLogType ') > -1:
                        conf.writelines(data[5])
                        continue
                    else:
                        conf.writelines(items)

                conf.close()

                installUtilities.reStartLiteSpeed()

                print("1,None")
                return

        except BaseException as msg:
            logging.CyberCPLogFileWriter.writeToFile(
                str(msg) + "  [saveModSecConfigs]")
            print("0," + str(msg))

    @staticmethod
    def saveModSecRules():
        try:
            rulesFile = open(modSec.tempRulesFile,'r')
            data = rulesFile.read()
            rulesFile.close()

            if ProcessUtilities.decideServer() == ProcessUtilities.OLS:
                rulesFilePath = os.path.join(virtualHostUtilities.Server_root, "conf/modsec/rules.conf")
            else:
                rulesFilePath = os.path.join(virtualHostUtilities.Server_root, "conf/rules.conf")

            rulesFile = open(rulesFilePath,'w')
            rulesFile.write(data)
            rulesFile.close()

            installUtilities.reStartLiteSpeed()

            print("1,None")
            return

        except BaseException as msg:
            logging.CyberCPLogFileWriter.writeToFile(
                str(msg) + "  [saveModSecRules]")
            print("0," + str(msg))

    @staticmethod
    def setupComodoRules():
        try:
            if ProcessUtilities.decideServer() == ProcessUtilities.OLS:
                pathTOOWASPFolder = os.path.join(virtualHostUtilities.Server_root, "conf/modsec/comodo")
                extractLocation = os.path.join(virtualHostUtilities.Server_root, "conf/modsec")

                if os.path.exists('comodo.tar.gz'):
                    os.remove('comodo.tar.gz')

                command = "wget https://" + modSec.mirrorPath + "/modsec/comodo.tar.gz"
                result = subprocess.call(shlex.split(command))

                # Rules already on the server stay until a complete archive has
                # arrived: the configuration may still load them.
                if result != 0 or not os.path.isfile('comodo.tar.gz') or not tarfile.is_tarfile('comodo.tar.gz'):
                    if os.path.exists('comodo.tar.gz'):
                        os.remove('comodo.tar.gz')
                    return 0

                if os.path.exists(pathTOOWASPFolder):
                    shutil.rmtree(pathTOOWASPFolder)

                tar = tarfile.open('comodo.tar.gz')
                tar.extractall(extractLocation)
                tar.close()

                return 1
            else:
                if os.path.exists('/usr/local/lsws/conf/comodo_litespeed'):
                    shutil.rmtree('/usr/local/lsws/conf/comodo_litespeed')

                extractLocation = os.path.join(virtualHostUtilities.Server_root, "conf")

                if os.path.exists('cpanel_litespeed_vendor'):
                    os.remove('cpanel_litespeed_vendor')

                command = "wget https://waf.comodo.com/api/cpanel_litespeed_vendor"
                result = subprocess.call(shlex.split(command))

                if result == 1:
                    return 0

                command = "unzip cpanel_litespeed_vendor -d " + extractLocation
                subprocess.call(shlex.split(command))

                return 1

        except BaseException as msg:
            logging.CyberCPLogFileWriter.writeToFile(
                str(msg) + "  [setupComodoRules]")
            return 0

    @staticmethod
    def installComodo():
        try:

            if ProcessUtilities.decideServer() == ProcessUtilities.OLS:
                if modSec.setupComodoRules() == 0:
                    print('0, Unable to download Comodo Rules; nothing on this server was changed.')
                    return

                owaspRulesConf = """modsecurity_rules_file /usr/local/lsws/conf/modsec/comodo/modsecurity.conf
    modsecurity_rules_file /usr/local/lsws/conf/modsec/comodo/00_Init_Initialization.conf
    modsecurity_rules_file /usr/local/lsws/conf/modsec/comodo/01_Init_AppsInitialization.conf
    modsecurity_rules_file /usr/local/lsws/conf/modsec/comodo/02_Global_Generic.conf
    modsecurity_rules_file /usr/local/lsws/conf/modsec/comodo/03_Global_Agents.conf
    modsecurity_rules_file /usr/local/lsws/conf/modsec/comodo/04_Global_Domains.conf
    modsecurity_rules_file /usr/local/lsws/conf/modsec/comodo/05_Global_Backdoor.conf
    modsecurity_rules_file /usr/local/lsws/conf/modsec/comodo/06_XSS_XSS.conf
    modsecurity_rules_file /usr/local/lsws/conf/modsec/comodo/07_Global_Other.conf
    modsecurity_rules_file /usr/local/lsws/conf/modsec/comodo/08_Bruteforce_Bruteforce.conf
    modsecurity_rules_file /usr/local/lsws/conf/modsec/comodo/09_HTTP_HTTP.conf
    modsecurity_rules_file /usr/local/lsws/conf/modsec/comodo/10_HTTP_HTTPDoS.conf
    modsecurity_rules_file /usr/local/lsws/conf/modsec/comodo/11_HTTP_Protocol.conf
    modsecurity_rules_file /usr/local/lsws/conf/modsec/comodo/12_HTTP_Request.conf
    modsecurity_rules_file /usr/local/lsws/conf/modsec/comodo/13_Outgoing_FilterGen.conf
    modsecurity_rules_file /usr/local/lsws/conf/modsec/comodo/14_Outgoing_FilterASP.conf
    modsecurity_rules_file /usr/local/lsws/conf/modsec/comodo/15_Outgoing_FilterPHP.conf
    modsecurity_rules_file /usr/local/lsws/conf/modsec/comodo/16_Outgoing_FilterSQL.conf
    modsecurity_rules_file /usr/local/lsws/conf/modsec/comodo/17_Outgoing_FilterOther.conf
    modsecurity_rules_file /usr/local/lsws/conf/modsec/comodo/18_Outgoing_FilterInFrame.conf
    modsecurity_rules_file /usr/local/lsws/conf/modsec/comodo/19_Outgoing_FiltersEnd.conf
    modsecurity_rules_file /usr/local/lsws/conf/modsec/comodo/20_PHP_PHPGen.conf
    modsecurity_rules_file /usr/local/lsws/conf/modsec/comodo/21_SQL_SQLi.conf
    modsecurity_rules_file /usr/local/lsws/conf/modsec/comodo/22_Apps_Joomla.conf
    modsecurity_rules_file /usr/local/lsws/conf/modsec/comodo/23_Apps_JComponent.conf
    modsecurity_rules_file /usr/local/lsws/conf/modsec/comodo/24_Apps_WordPress.conf
    modsecurity_rules_file /usr/local/lsws/conf/modsec/comodo/25_Apps_WPPlugin.conf
    modsecurity_rules_file /usr/local/lsws/conf/modsec/comodo/26_Apps_WHMCS.conf
    modsecurity_rules_file /usr/local/lsws/conf/modsec/comodo/27_Apps_Drupal.conf
    modsecurity_rules_file /usr/local/lsws/conf/modsec/comodo/28_Apps_OtherApps.conf
    """

                confFile = os.path.join(virtualHostUtilities.Server_root, "conf/httpd_config.conf")

                confData = open(confFile).readlines()

                conf = open(confFile, 'w')

                for items in confData:
                    if items.find('/usr/local/lsws/conf/modsec/rules.conf') > -1:
                        conf.write(owaspRulesConf)
                        conf.writelines(items)
                        continue
                    else:
                        conf.writelines(items)

                conf.close()

                installUtilities.reStartLiteSpeed()
                print("1,None")
                return
            else:
                if os.path.exists('/usr/local/lsws/conf/comodo_litespeed'):
                    shutil.rmtree('/usr/local/lsws/conf/comodo_litespeed')

                extractLocation = os.path.join(virtualHostUtilities.Server_root, "conf")

                if os.path.exists('cpanel_litespeed_vendor'):
                    os.remove('cpanel_litespeed_vendor')

                command = "wget --no-check-certificate https://waf.comodo.com/api/cpanel_litespeed_vendor"
                result = subprocess.call(shlex.split(command))

                if result == 1:
                    return 0

                command = "unzip cpanel_litespeed_vendor -d " + extractLocation
                result = subprocess.call(shlex.split(command))

                command = 'sudo chown -R lsadm:lsadm /usr/local/lsws/conf'
                subprocess.call(shlex.split(command))

                installUtilities.reStartLiteSpeed()
                print("1,None")
                return

        except BaseException as msg:
            logging.CyberCPLogFileWriter.writeToFile(
                str(msg) + "  [installComodo]")
            print("0," + str(msg))

    @staticmethod
    def disableComodo():
        try:

            if ProcessUtilities.decideServer() == ProcessUtilities.OLS:
                confFile = os.path.join(virtualHostUtilities.Server_root, "conf/httpd_config.conf")
                confData = open(confFile).readlines()
                conf = open(confFile, 'w')

                for items in confData:
                    if items.find('modsec/comodo') > -1:
                        continue
                    else:
                        conf.writelines(items)

                conf.close()
                installUtilities.reStartLiteSpeed()

                print("1,None")

            else:
                try:
                    shutil.rmtree('/usr/local/lsws/conf/comodo_litespeed')
                except BaseException as msg:
                    logging.CyberCPLogFileWriter.writeToFile(str(msg) + ' [disableComodo]')

                installUtilities.reStartLiteSpeed()
                print("1,None")


        except BaseException as msg:
            logging.CyberCPLogFileWriter.writeToFile(
                str(msg) + "  [disableComodo]")
            print("0," + str(msg))

    @staticmethod
    def setupOWASPRules():
        try:
            pathTOOWASPFolder = os.path.join(virtualHostUtilities.Server_root, "conf/modsec/owasp")
            pathToOWASFolderNew = '%s/modsec/owasp-modsecurity-crs-3.0-master' % (virtualHostUtilities.vhostConfPath)

            command = 'mkdir -p /usr/local/lsws/conf/modsec'
            result = subprocess.call(shlex.split(command))
            if result != 0:
                logging.CyberCPLogFileWriter.writeToFile("Failed to create modsec directory [setupOWASPRules]")
                return 0

            if os.path.exists(pathToOWASFolderNew):
                shutil.rmtree(pathToOWASFolderNew)

            if os.path.exists(pathTOOWASPFolder):
                shutil.rmtree(pathTOOWASPFolder)

            if os.path.exists('owasp.tar.gz'):
                os.remove('owasp.tar.gz')

            command = "wget https://github.com/coreruleset/coreruleset/archive/refs/tags/v3.3.2.zip -O /usr/local/lsws/conf/modsec/owasp.zip"
            result = subprocess.call(shlex.split(command))

            if result != 0:
                logging.CyberCPLogFileWriter.writeToFile("Failed to download OWASP CRS from GitHub. Check internet connection. [setupOWASPRules]")
                return 0

            command = "unzip -o /usr/local/lsws/conf/modsec/owasp.zip -d /usr/local/lsws/conf/modsec/"
            result = subprocess.call(shlex.split(command))

            if result != 0:
                logging.CyberCPLogFileWriter.writeToFile("Failed to extract OWASP CRS zip file. Ensure unzip is installed. [setupOWASPRules]")
                return 0

            command = 'mv /usr/local/lsws/conf/modsec/coreruleset-3.3.2 /usr/local/lsws/conf/modsec/owasp-modsecurity-crs-3.0-master'
            result = subprocess.call(shlex.split(command))

            if result != 0:
                logging.CyberCPLogFileWriter.writeToFile("Failed to rename OWASP CRS directory. File may already exist. [setupOWASPRules]")
                return 0

            command = 'mv %s/crs-setup.conf.example %s/crs-setup.conf' % (pathToOWASFolderNew, pathToOWASFolderNew)
            result = subprocess.call(shlex.split(command))

            if result != 0:
                logging.CyberCPLogFileWriter.writeToFile("Failed to setup crs-setup.conf configuration file. [setupOWASPRules]")
                return 0

            command = 'mv %s/rules/REQUEST-900-EXCLUSION-RULES-BEFORE-CRS.conf.example %s/rules/REQUEST-900-EXCLUSION-RULES-BEFORE-CRS.conf' % (pathToOWASFolderNew, pathToOWASFolderNew)
            result = subprocess.call(shlex.split(command))

            if result != 0:
                logging.CyberCPLogFileWriter.writeToFile("Failed to setup REQUEST-900 exclusion rules. [setupOWASPRules]")
                return 0

            command = 'mv %s/rules/RESPONSE-999-EXCLUSION-RULES-AFTER-CRS.conf.example %s/rules/RESPONSE-999-EXCLUSION-RULES-AFTER-CRS.conf' % (
            pathToOWASFolderNew, pathToOWASFolderNew)
            result = subprocess.call(shlex.split(command))

            if result != 0:
                logging.CyberCPLogFileWriter.writeToFile("Failed to setup RESPONSE-999 exclusion rules. [setupOWASPRules]")
                return 0

            content = """include {pathToOWASFolderNew}/crs-setup.conf
include {pathToOWASFolderNew}/rules/REQUEST-900-EXCLUSION-RULES-BEFORE-CRS.conf
include {pathToOWASFolderNew}/rules/REQUEST-901-INITIALIZATION.conf
include {pathToOWASFolderNew}/rules/REQUEST-905-COMMON-EXCEPTIONS.conf
include {pathToOWASFolderNew}/rules/REQUEST-910-IP-REPUTATION.conf
include {pathToOWASFolderNew}/rules/REQUEST-911-METHOD-ENFORCEMENT.conf
include {pathToOWASFolderNew}/rules/REQUEST-912-DOS-PROTECTION.conf
include {pathToOWASFolderNew}/rules/REQUEST-913-SCANNER-DETECTION.conf
include {pathToOWASFolderNew}/rules/REQUEST-920-PROTOCOL-ENFORCEMENT.conf
include {pathToOWASFolderNew}/rules/REQUEST-921-PROTOCOL-ATTACK.conf
include {pathToOWASFolderNew}/rules/REQUEST-930-APPLICATION-ATTACK-LFI.conf
include {pathToOWASFolderNew}/rules/REQUEST-931-APPLICATION-ATTACK-RFI.conf
include {pathToOWASFolderNew}/rules/REQUEST-932-APPLICATION-ATTACK-RCE.conf
include {pathToOWASFolderNew}/rules/REQUEST-933-APPLICATION-ATTACK-PHP.conf
include {pathToOWASFolderNew}/rules/REQUEST-941-APPLICATION-ATTACK-XSS.conf
include {pathToOWASFolderNew}/rules/REQUEST-942-APPLICATION-ATTACK-SQLI.conf
include {pathToOWASFolderNew}/rules/REQUEST-943-APPLICATION-ATTACK-SESSION-FIXATION.conf
include {pathToOWASFolderNew}/rules/REQUEST-949-BLOCKING-EVALUATION.conf
include {pathToOWASFolderNew}/rules/RESPONSE-950-DATA-LEAKAGES.conf
include {pathToOWASFolderNew}/rules/RESPONSE-951-DATA-LEAKAGES-SQL.conf
include {pathToOWASFolderNew}/rules/RESPONSE-952-DATA-LEAKAGES-JAVA.conf
include {pathToOWASFolderNew}/rules/RESPONSE-953-DATA-LEAKAGES-PHP.conf
include {pathToOWASFolderNew}/rules/RESPONSE-954-DATA-LEAKAGES-IIS.conf
include {pathToOWASFolderNew}/rules/RESPONSE-959-BLOCKING-EVALUATION.conf
include {pathToOWASFolderNew}/rules/RESPONSE-980-CORRELATION.conf
include {pathToOWASFolderNew}/rules/RESPONSE-999-EXCLUSION-RULES-AFTER-CRS.conf
"""
            writeToFile = open('%s/owasp-master.conf' % (pathToOWASFolderNew), 'w')
            writeToFile.write(content.replace('{pathToOWASFolderNew}', pathToOWASFolderNew))
            writeToFile.close()

            return 1

        except BaseException as msg:
            print(str(msg))
            logging.CyberCPLogFileWriter.writeToFile(
                str(msg) + "  [setupOWASPRules]")
            return 0

    @staticmethod
    def installOWASP():
        try:
            if modSec.setupOWASPRules() == 0:
                print('0, Unable to download OWASP Rules.')
                return

            if ProcessUtilities.decideServer() == ProcessUtilities.OLS:
                owaspRulesConf = """
modsecurity_rules_file /usr/local/lsws/conf/modsec/owasp-modsecurity-crs-3.0-master/owasp-master.conf
"""

                confFile = os.path.join(virtualHostUtilities.Server_root, "conf/httpd_config.conf")

                confData = open(confFile).readlines()

                conf = open(confFile, 'w')

                for items in confData:
                    if items.find('/usr/local/lsws/conf/modsec/rules.conf') > -1:
                        conf.writelines(items)
                        conf.write(owaspRulesConf)
                        continue
                    else:
                        conf.writelines(items)

                conf.close()
            else:
                confFile = os.path.join('/usr/local/lsws/conf/modsec.conf')
                confData = open(confFile).readlines()

                conf = open(confFile, 'w')

                for items in confData:
                    if items.find('/conf/comodo_litespeed/') > -1:
                        conf.writelines(items)
                        conf.write('Include /usr/local/lsws/conf/modsec/owasp-modsecurity-crs-3.0-master/*.conf\n')
                        continue
                    else:
                        conf.writelines(items)

                conf.close()

            installUtilities.reStartLiteSpeed()

            print("1,None")

        except BaseException as msg:
            logging.CyberCPLogFileWriter.writeToFile(
                str(msg) + "  [installOWASP]")
            print("0," + str(msg))

    @staticmethod
    def disableOWASP():
        try:
            if ProcessUtilities.decideServer() == ProcessUtilities.OLS:
                confFile = os.path.join(virtualHostUtilities.Server_root, "conf/httpd_config.conf")
                confData = open(confFile).readlines()
                conf = open(confFile, 'w')

                for items in confData:
                    if items.find('modsec/owasp') > -1:
                        continue
                    else:
                        conf.writelines(items)

                conf.close()
                installUtilities.reStartLiteSpeed()

                print("1,None")
            else:
                confFile = os.path.join("/usr/local/lsws/conf/modsec.conf")
                confData = open(confFile).readlines()
                conf = open(confFile, 'w')

                for items in confData:
                    if items.find('modsec/owasp') > -1:
                        continue
                    else:
                        conf.writelines(items)

                conf.close()
                installUtilities.reStartLiteSpeed()

                print("1,None")

        except BaseException as msg:
            logging.CyberCPLogFileWriter.writeToFile(
                str(msg) + "  [disableOWASP]")
            print("0," + str(msg))

    @staticmethod
    def disableRuleFile(fileName, packName):
        try:

            confFile = os.path.join('/usr/local/lsws/conf/modsec/owasp-modsecurity-crs-3.0-master/owasp-master.conf')
            confData = open(confFile).readlines()
            conf = open(confFile, 'w')

            for items in confData:
                if items.find('modsec/' + packName) > -1 and items.find(fileName) > -1:
                    conf.write("#" + items)
                else:
                    conf.writelines(items)

            conf.close()

            installUtilities.reStartLiteSpeed()

            print("1,None")

        except BaseException as msg:
            logging.CyberCPLogFileWriter.writeToFile(
                str(msg) + "  [disableRuleFile]")
            print("0," + str(msg))

    @staticmethod
    def enableRuleFile(fileName, packName):
        try:

            confFile = os.path.join('/usr/local/lsws/conf/modsec/owasp-modsecurity-crs-3.0-master/owasp-master.conf')
            confData = open(confFile).readlines()
            conf = open(confFile, 'w')

            for items in confData:
                if items.find('modsec/' + packName) > -1 and items.find(fileName) > -1:
                    conf.write(items.lstrip('#'))
                else:
                    conf.writelines(items)

            conf.close()

            # if ProcessUtilities.decideServer() == ProcessUtilities.OLS:
            #     confFile = os.path.join('/usr/local/lsws/conf/modsec/owasp-modsecurity-crs-3.0-master/owasp-master.conf')
            #     confData = open(confFile).readlines()
            #     conf = open(confFile, 'w')
            #
            #     for items in confData:
            #         if items.find('modsec/' + packName) > -1 and items.find(fileName) > -1:
            #             conf.write(items.lstrip('#'))
            #         else:
            #             conf.writelines(items)
            #
            #     conf.close()
            # else:
            #     path = '/usr/local/lsws/conf/comodo_litespeed/'
            #     completePath = path + fileName
            #     completePathBak = path + fileName + '.bak'
            #
            #     command = 'mv ' + completePathBak + ' ' + completePath
            #     ProcessUtilities.executioner(command)

            installUtilities.reStartLiteSpeed()

            print("1,None")

        except BaseException as msg:
            logging.CyberCPLogFileWriter.writeToFile(
                str(msg) + "  [enableRuleFile]")
            print("0," + str(msg))


def main():

    parser = argparse.ArgumentParser(description='CyberPanel Installer')
    parser.add_argument('function', help='Specific a function to call!')

    parser.add_argument('--tempConfigPath', help='Temporary path to configurations data!')
    parser.add_argument('--packName', help='ModSecurity supplier name!')
    parser.add_argument('--fileName', help='Filename to enable or disable!')

    args = parser.parse_args()

    if args.function == "installModSecConfigs":
        modSec.installModSecConfigs()
    elif args.function == "installModSec":
        modSec.installModSec()
    elif args.function == "saveModSecConfigs":
        modSec.saveModSecConfigs(args.tempConfigPath)
    elif args.function == "saveModSecRules":
        modSec.saveModSecRules()
    elif args.function == "setupOWASPRules":
        modSec.setupOWASPRules()
    elif args.function == "installOWASP":
        modSec.installOWASP()
    elif args.function == "disableOWASP":
        modSec.disableOWASP()
    elif args.function == "setupComodoRules":
        modSec.setupComodoRules()
    elif args.function == "installComodo":
        modSec.installComodo()
    elif args.function == "disableComodo":
        modSec.disableComodo()
    elif args.function == "disableRuleFile":
        modSec.disableRuleFile(args.fileName, args.packName)
    elif args.function == "enableRuleFile":
        modSec.enableRuleFile(args.fileName, args.packName)

if __name__ == "__main__":
    main()
