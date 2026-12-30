from env_generator import build_database_config, rewrite_application_identity, require_fresh_application_installation
import shutil
import subprocess
import os
from mysqlUtilities import mysqlUtilities
import installLog as logging
import errno
import MySQLdb as mariadb
import install
from os.path import exists
import time
import install_utils
import urllib.request
import re

# distros - using from install_utils
centos = install_utils.centos
ubuntu = install_utils.ubuntu
cent8 = install_utils.cent8
openeuler = install_utils.openeuler


def get_Ubuntu_release():
    return install_utils.get_Ubuntu_release(use_print=True, exit_on_error=True)


def get_Ubuntu_code_name():
    """Get Ubuntu codename based on version"""
    # Single source of truth in install_utils so install.py's LiteSpeed repo
    # fallback and this MariaDB repo setup can never disagree on a codename.
    return install_utils.get_Ubuntu_code_name(get_Ubuntu_release())


# Using shared function from install_utils
FetchCloudLinuxAlmaVersionVersion = install_utils.FetchCloudLinuxAlmaVersionVersion

def quiet_error_log(config):
    """The server error log of an OpenLiteSpeed configuration at NOTICE, kept
    14 days. The package's own configuration logs at DEBUG, which fills the
    disk of a busy server. Other blocks and an explicit keepDays are kept."""
    def rewrite(block):
        text = re.sub(r'(?m)^(\s*logLevel\s+)DEBUG\s*$', r'\g<1>NOTICE', block.group(0))
        if not re.search(r'(?m)^\s*keepDays\s', text):
            text = text[:text.rindex('}')] + '  keepDays                14\n}'
        return text
    return re.sub(r'(?ms)^errorlog\s+\S+\s*\{.*?^\}', rewrite, config, count=1)


class InstallCyberPanel:
    mysql_Root_password = ""
    mysqlPassword = ""
    CloudLinux8 = 0

    def install_package(self, package_name, options=""):
        """Unified package installation across distributions"""
        command, shell = install_utils.get_package_install_command(self.distro, package_name, options)
        
        # InstallCyberPanel always uses verbose mode (no silent option)
        if self.distro == ubuntu:
            return install_utils.call(command, self.distro, command, command, 1, 1, os.EX_OSERR, shell)
        else:
            # For non-Ubuntu, original code didn't pass shell parameter
            return install_utils.call(command, self.distro, command, command, 1, 1, os.EX_OSERR)

    def manage_service(self, service_name, action="start"):
        """Unified service management"""
        service_map = {
            'mariadb': 'mariadb',
            'pureftpd': 'pure-ftpd-mysql' if self.distro == ubuntu else 'pure-ftpd',
            'pdns': 'pdns'
        }
        
        actual_service = service_map.get(service_name, service_name)
        
        # For AlmaLinux 9, try both mariadb and mysqld services
        if service_name == 'mariadb' and (self.distro == cent8 or self.distro == openeuler):
            # Try mariadb first, then mysqld if mariadb fails
            command = f'systemctl {action} {actual_service}'
            result = install_utils.call(command, self.distro, command, command, 1, 0, os.EX_OSERR)
            if result != 0:
                # If mariadb service fails, try mysqld
                command = f'systemctl {action} mysqld'
                return install_utils.call(command, self.distro, command, command, 1, 1, os.EX_OSERR)
            return result
        else:
            command = f'systemctl {action} {actual_service}'
            return install_utils.call(command, self.distro, command, command, 1, 1, os.EX_OSERR)

    def modify_file_content(self, file_path, replacements):
        """Generic file content modification"""
        try:
            with open(file_path, 'r') as f:
                data = f.readlines()
            
            with open(file_path, 'w') as f:
                for line in data:
                    modified_line = line
                    for old, new in replacements.items():
                        if old in line:
                            modified_line = line.replace(old, new)
                            break
                    f.write(modified_line)
            return True
        except IOError as e:
            logging.InstallLog.writeToFile(f'[ERROR] {str(e)} [modify_file_content]')
            return False

    def copy_config_file(self, source_dir, dest_path, mysql_mode='One'):
        """Handle configuration file copying with mode selection"""
        # For directories like 'dns' vs 'dns-one', 'pure-ftpd' vs 'pure-ftpd-one'
        # Default mode is 'One' which uses the -one directories
        if mysql_mode == 'Two':
            source_path = source_dir
        else:
            # Default mode 'One' uses directories with -one suffix
            source_path = f"{source_dir}-one"
        
        # Ensure we're working with absolute paths
        if not os.path.isabs(source_path):
            source_path = os.path.join(self.cwd, source_path)
        
        # Determine the actual file to copy
        if os.path.isdir(source_path):
            # If dest_path is a file (like pdns.conf), copy the specific file
            if dest_path.endswith('.conf'):
                # Look for the specific config file
                source_file = os.path.join(source_path, os.path.basename(dest_path))
                if os.path.exists(source_file):
                    if os.path.exists(dest_path):
                        os.remove(dest_path)
                    shutil.copy(source_file, dest_path)
                else:
                    raise IOError(f"Source file {source_file} not found")
            else:
                # If it's a directory, copy the whole directory
                if os.path.exists(dest_path):
                    if os.path.isdir(dest_path):
                        shutil.rmtree(dest_path)
                shutil.copytree(source_path, dest_path)
        else:
            raise IOError(f"Source path {source_path} not found")

    @staticmethod
    def ISARM():

        try:
            command = 'uname -a'
            try:
                result = subprocess.run(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE, universal_newlines=True, shell=True)
            except:
                result = subprocess.run(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE, universal_newlines=True, shell=True)

            if 'aarch64' in result.stdout:
                return True
            else:
                return False
        except:
            return False

    @staticmethod
    def OSFlags():
        if os.path.exists("/etc/redhat-release"):
            data = open('/etc/redhat-release', 'r').read()

            if data.find('CloudLinux 8') > -1 or data.find('cloudlinux 8') > -1:
                InstallCyberPanel.CloudLinux8 = 1

    def __init__(self, rootPath, cwd, distro, ent, serial=None, port=None, ftp=None, dns=None, publicip=None,
                 remotemysql=None, mysqlhost=None, mysqldb=None, mysqluser=None, mysqlpassword=None, mysqlport=None, appdb=None, appuser=None):
        self.server_root_path = rootPath
        self.cwd = cwd
        self.distro = distro
        self.ent = ent
        self.serial = serial
        self.port = port
        self.ftp = None
        self.dns = dns
        self.publicip = publicip
        self.remotemysql = remotemysql
        self.mysqlhost = mysqlhost
        self.mysqluser = mysqluser
        self.mysqlpassword = mysqlpassword
        self.mysqlport = mysqlport
        self.mysqldb = mysqldb
        self.appdb = appdb
        self.appuser = appuser

        ## TURN ON OS FLAGS FOR SPECIFIC NEEDS LATER

        InstallCyberPanel.OSFlags()

    @staticmethod
    def stdOut(message, log=0, exit=0, code=os.EX_OK):
        install_utils.stdOut(message, log, exit, code)

    @staticmethod
    def getLatestLSWSVersion():
        """Fetch the latest LSWS Enterprise version from LiteSpeed's website"""
        try:
            # Try to fetch from the download page
            url = "https://www.litespeedtech.com/products/litespeed-web-server/download"
            req = urllib.request.Request(url, headers={'User-Agent': 'Mozilla/5.0'})
            with urllib.request.urlopen(req, timeout=10) as response:
                html = response.read().decode('utf-8')

            # Look for the latest version pattern: lsws-X.Y.Z-ent
            version_pattern = r'lsws-(\d+\.\d+\.\d+)-ent'
            versions = re.findall(version_pattern, html)

            if versions:
                # Get the latest version
                latest_version = sorted(versions, key=lambda v: [int(x) for x in v.split('.')])[-1]
                InstallCyberPanel.stdOut(f"Found latest LSWS Enterprise version: {latest_version}", 1)
                return latest_version
            else:
                InstallCyberPanel.stdOut("Could not find version pattern in HTML, using fallback", 1)

        except Exception as e:
            InstallCyberPanel.stdOut(f"Failed to fetch latest LSWS version: {str(e)}, using fallback", 1)

        # Fallback to known latest version
        return "6.3.4"

    def detectArchitecture(self):
        """Detect system architecture - custom binaries only for x86_64"""
        try:
            import platform
            arch = platform.machine()
            return arch == "x86_64"
        except Exception as msg:
            logging.InstallLog.writeToFile(str(msg) + " [detectArchitecture]")
            return False

    def detectPlatform(self):
        """Detect OS platform for binary selection."""
        try:
            # Check for Ubuntu
            if os.path.exists('/etc/lsb-release'):
                with open('/etc/lsb-release', 'r') as f:
                    content = f.read()
                    if 'Ubuntu' in content or 'ubuntu' in content:
                        release = re.search(
                            r'DISTRIB_RELEASE=(\d+)\.(\d+)', content
                        )
                        releaseVersion = (
                            (int(release.group(1)), int(release.group(2)))
                            if release else None
                        )
                        if releaseVersion and releaseVersion < (22, 4):
                            InstallCyberPanel.stdOut(
                                "Ubuntu %s.%s detected: custom OLS binary "
                                "requires GLIBC_2.34 (Ubuntu 22.04+); keeping "
                                "stock OLS" % release.groups(),
                                1,
                            )
                            return 'skip'
                        if releaseVersion == (22, 4):
                            return 'ubuntu22'
                        if releaseVersion and releaseVersion[0] == 26:
                            return 'ubuntu26'
                        return 'ubuntu'

            # Check for RHEL-based distributions
            if os.path.exists('/etc/os-release'):
                with open('/etc/os-release', 'r') as f:
                    content = f.read().lower()

                    # Check for version 8.x (RHEL, AlmaLinux, Rocky, CloudLinux, CentOS 8)
                    if 'version="8.' in content or 'version_id="8.' in content:
                        if any(distro in content for distro in ['red hat', 'almalinux', 'rocky', 'cloudlinux', 'centos']):
                            return 'rhel8'

                    # Check for version 9.x
                    if 'version="9.' in content or 'version_id="9.' in content:
                        if any(distro in content for distro in ['red hat', 'almalinux', 'rocky', 'cloudlinux', 'centos']):
                            return 'rhel9'

                    # EL10 has a dedicated build because its compiler, crypto stack,
                    # and OpenLiteSpeed module ABI differ from the EL9 release set.
                    if 'version="10.' in content or 'version_id="10.' in content:
                        if any(distro in content for distro in ['red hat', 'almalinux', 'rocky', 'cloudlinux', 'centos']):
                            return 'rhel10'

            # Default to rhel9 if can't detect (safer default for newer systems)
            InstallCyberPanel.stdOut("WARNING: Could not detect platform, defaulting to rhel9", 1)
            return 'rhel9'

        except Exception as msg:
            logging.InstallLog.writeToFile(str(msg) + " [detectPlatform]")
            InstallCyberPanel.stdOut(f"ERROR detecting platform: {msg}, defaulting to rhel9", 1)
            return 'rhel9'

    def downloadCustomBinary(self, url, destination):
        """Download custom binary file"""
        try:
            InstallCyberPanel.stdOut(f"Downloading {os.path.basename(destination)}...", 1)

            # Plain wget keeps a trickling transfer alive for hours, and its exit
            # status was never read, so a partial file could pass the size check
            # below. The guarded fetch replaces slow or stalled attempts and
            # reports success only when wget exited cleanly.
            try:
                import guarded_download
                downloaded = guarded_download.fetch(
                    url, destination, lambda message: InstallCyberPanel.stdOut(message, 1))
            except Exception as msg:
                # A defect in the guard must not stop an installation that
                # plain wget can complete.
                InstallCyberPanel.stdOut(f"WARNING: Guarded download unavailable ({msg}); using plain wget", 1)
                downloaded = subprocess.call(
                    ['wget', '-q', '--show-progress', '-O', destination, '--', url]) == 0

            if not downloaded:
                logging.InstallLog.writeToFile(
                    "Download failed for %s [downloadCustomBinary]" % os.path.basename(destination))
                InstallCyberPanel.stdOut("ERROR: Download failed", 1)
                return False

            # Check if file was downloaded successfully by verifying it exists and has reasonable size
            if os.path.exists(destination):
                file_size = os.path.getsize(destination)
                # Verify file size is reasonable (at least 10KB to avoid error pages/empty files)
                if file_size > 10240:  # 10KB
                    if file_size > 1048576:  # 1MB
                        InstallCyberPanel.stdOut(f"Downloaded successfully ({file_size / (1024*1024):.2f} MB)", 1)
                    else:
                        InstallCyberPanel.stdOut(f"Downloaded successfully ({file_size / 1024:.2f} KB)", 1)

                    return True
                else:
                    InstallCyberPanel.stdOut(f"ERROR: Downloaded file too small ({file_size} bytes)", 1)
                    return False
            else:
                InstallCyberPanel.stdOut("ERROR: Download failed - file not found", 1)
                return False

        except Exception as msg:
            logging.InstallLog.writeToFile(str(msg) + " [downloadCustomBinary]")
            InstallCyberPanel.stdOut(f"ERROR: {msg}", 1)
            return False

    def verifyChecksum(self, file_path, expected_sha256):
        """Require a published SHA256 before accepting a release artifact."""
        if not expected_sha256 or not re.fullmatch(r'[0-9a-fA-F]{64}', expected_sha256):
            return False
        try:
            import hashlib
            h = hashlib.sha256()
            with open(file_path, 'rb') as f:
                for chunk in iter(lambda: f.read(1024 * 1024), b''):
                    h.update(chunk)
            actual = h.hexdigest()
            if actual.lower() == expected_sha256.lower():
                InstallCyberPanel.stdOut(f"SHA256 verified: {os.path.basename(file_path)}", 1)
                return True
            InstallCyberPanel.stdOut(f"ERROR: SHA256 mismatch for {os.path.basename(file_path)}", 1)
            InstallCyberPanel.stdOut(f"  expected: {expected_sha256}", 1)
            InstallCyberPanel.stdOut(f"  actual:   {actual}", 1)
            return False
        except Exception as msg:
            logging.InstallLog.writeToFile(str(msg) + " [verifyChecksum]")
            InstallCyberPanel.stdOut(f"ERROR: {msg} [verifyChecksum]", 1)
            return False

    def checkGlibcCompat(self, binary_path):
        """Pre-flight ABI check: ldd the downloaded binary and fail if any
        shared library is unresolved ('not found'). Prevents installing a
        binary that can't load on this OS (the GLIBC/libcrypt outage class).
        A fully static binary reports 'not a dynamic executable' (no
        'not found') and passes. ldd being unavailable is non-blocking.
        """
        try:
            result = subprocess.run(['ldd', binary_path], stdout=subprocess.PIPE, stderr=subprocess.PIPE, universal_newlines=True, timeout=15)
            output = (result.stdout or '') + (result.stderr or '')
            if 'not found' in output:
                InstallCyberPanel.stdOut("ERROR: Downloaded binary has unresolved libraries (incompatible with this OS):", 1)
                for line in output.splitlines():
                    if 'not found' in line:
                        InstallCyberPanel.stdOut(f"  {line.strip()}", 1)
                return False
            return True
        except Exception as msg:
            InstallCyberPanel.stdOut(f"WARNING: Could not run ldd pre-check ({msg}); continuing", 1)
            return True

    def installCustomOLSBinaries(self):
        """Install custom OpenLiteSpeed binaries with PHP config support

        True: the CyberPanel bundle is installed. 'stock': no CyberPanel build
        exists for this architecture or system, so the vendor core stays and the
        CyberPanel module must not be declared. False: the installation failed.
        """
        try:
            InstallCyberPanel.stdOut("Installing Custom OpenLiteSpeed Binaries", 1)
            InstallCyberPanel.stdOut("=" * 50, 1)

            # Check architecture
            if not self.detectArchitecture():
                InstallCyberPanel.stdOut("WARNING: Custom binaries only available for x86_64", 1)
                InstallCyberPanel.stdOut("Skipping custom binary installation", 1)
                InstallCyberPanel.stdOut("Standard OLS will be used", 1)
                return 'stock'

            # Detect platform
            platform = self.detectPlatform()
            InstallCyberPanel.stdOut(f"Detected platform: {platform}", 1)

            # Some platforms intentionally skip the custom overlay (e.g. Ubuntu 20.04,
            # where the binary's GLIBC requirement isn't met) and keep stock OLS.
            if platform == 'skip':
                InstallCyberPanel.stdOut("Custom binary installation skipped for this platform; using standard OLS", 1)
                return 'stock'

            # Paired security core 2.5.8 and paid module 2.7.8 release artifacts.
            # Core 2.5.8 (December 2026): the 2.5.7 core with the upstream OpenLiteSpeed 1.9.5
            # security fixes and its HTTP/3 library 4.12.1; same module ABI, so module 2.7.8
            # and ModSecurity 3.0.18 are unchanged. Ubuntu 22.04 gets 2.5.8-jammy.
            # Module 2.7.8 (December 2026) checks the licence outside of requests: with
            # 2.7.7 a licensed server whose licence service was unreachable made every
            # visit wait for it. Cores and ModSecurity are unchanged.
            # Includes: PHPConfig API, Origin Header Forwarding, ReadApacheConf (with Portmap), Auto-SSL (ACME v2), ModSecurity ABI Compatibility
            # The ABI marker prevents incompatible stock-core loading.
            # EL10 uses its dedicated ABI-matched release set. Existing platform
            # mappings use the same release with native runtime dependencies.
            BINARY_CONFIGS = {'rhel8': {'url': 'https://cyberpanel.net/openlitespeed-2.5.8-x86_64-rhel8',
                       'module_url': 'https://cyberpanel.net/cyberpanel_ols-2.7.8-x86_64-rhel8.so',
                       'modsec_url': 'https://cyberpanel.net/mod_security-3.0.18-x86_64-rhel8.so',
                       'sha256': {'binary': '7e4e05830ee934a75ae03234aa00f7730512cd0e51b2a47e234cf95824898341',
                                  'module': 'a4495c80084c438d9b5f1d2d4d2d537ba66b8b943d872078a14f85a3f95cc80e',
                                  'modsec': '334031c8ff71b8e4a0a33a0adcacce78e26ee2e306ba1141ee28e675c1808382'}},
             'rhel9': {'url': 'https://cyberpanel.net/openlitespeed-2.5.8-crs-scopes-x86_64-rhel9',
                       'module_url': 'https://cyberpanel.net/cyberpanel_ols-2.7.8-x86_64-rhel9.so',
                       'modsec_url': 'https://cyberpanel.net/mod_security-3.0.18-crs-x86_64-rhel9.so',
                       'sha256': {'binary': '5939c7e1be46f875158e8a2aad70f3e4ceed17872eb2a891c9c703deade0fb43',
                                  'module': '1f0496d2f215b17bd112bf0726b3b46bdcca5c18bf7c60a6b51fb864b0d881ff',
                                  'modsec': '80d5bf95560f611600a39740309ecebbe63516a3d4d44108ebdbc91de864f070'}},
             'rhel10': {'url': 'https://cyberpanel.net/openlitespeed-2.5.8-x86_64-rhel10',
                        'module_url': 'https://cyberpanel.net/cyberpanel_ols-2.7.8-x86_64-rhel10.so',
                        'modsec_url': 'https://cyberpanel.net/mod_security-3.0.18-x86_64-rhel10.so',
                        'sha256': {'binary': '5ca855133e96f1fd1062939c9d97686e431a137e4fd22a901bfecb0546510e45',
                                   'module': '9c1618427656ff4cb8054ca6e5e71797dc56ad862e22f339afc287006441e389',
                                   'modsec': '35df338c6084034c50433310df277f954cf7d85052b04121e996d9f4ef804e67'}},
             'ubuntu': {'url': 'https://cyberpanel.net/openlitespeed-2.5.8-crs-scopes-x86_64-ubuntu',
                        'module_url': 'https://cyberpanel.net/cyberpanel_ols-2.7.8-x86_64-ubuntu.so',
                        'modsec_url': 'https://cyberpanel.net/mod_security-3.0.18-crs-x86_64-ubuntu.so',
                        'sha256': {'binary': 'f2f20c9bd50bc24dc241a78461f02118eb14cbd171f93236e5f4fa936be0129f',
                                   'module': 'fbaed61e46f327e98d78c58e58bf0ee1abed7cf7f4863ac884de033536ddcc7f',
                                   'modsec': 'a4e65b63574dd18dc59f8ea7a5e2247edcd0ec2f603415b00ab3f7216c6f6f37'}},
             'ubuntu22': {'url': 'https://cyberpanel.net/openlitespeed-2.5.8-jammy-x86_64-ubuntu',
                        'module_url': 'https://cyberpanel.net/cyberpanel_ols-2.7.8-x86_64-ubuntu.so',
                        'modsec_url': 'https://cyberpanel.net/mod_security-3.0.18-crs-x86_64-ubuntu.so',
                        'sha256': {'binary': '348fe4e7f962556270eece2e7e4657e8dbb2608e729f814d2a28087788ad019d',
                                   'module': 'fbaed61e46f327e98d78c58e58bf0ee1abed7cf7f4863ac884de033536ddcc7f',
                                   'modsec': 'a4e65b63574dd18dc59f8ea7a5e2247edcd0ec2f603415b00ab3f7216c6f6f37'}},
             'ubuntu26': {'url': 'https://cyberpanel.net/openlitespeed-2.5.8-crs-scopes-x86_64-ubuntu',
                          'module_url': 'https://cyberpanel.net/cyberpanel_ols-2.7.8-x86_64-ubuntu.so',
                          'modsec_url': 'https://cyberpanel.net/mod_security-3.0.18-crs-x86_64-ubuntu26.so',
                          'sha256': {'binary': 'f2f20c9bd50bc24dc241a78461f02118eb14cbd171f93236e5f4fa936be0129f',
                                     'module': 'fbaed61e46f327e98d78c58e58bf0ee1abed7cf7f4863ac884de033536ddcc7f',
                                     'modsec': 'c1b3b8f6ec1f6f4444496407d8bee8ae3a06db4f852e21e2c2010becf3d44164'}}}

            config = BINARY_CONFIGS.get(platform)
            if not config:
                InstallCyberPanel.stdOut(f"ERROR: No binaries available for platform {platform}", 1)
                InstallCyberPanel.stdOut("Skipping custom binary installation", 1)
                return 'stock'

            if platform in ('rhel8', 'rhel9', 'rhel10'):
                # Every EL core links libaio.so.1. EL9 and EL10 receive it
                # with MariaDB-server earlier in the installation; a clean EL8
                # system does not, and the ABI preflight below then rejects
                # a correct download.
                InstallCyberPanel.stdOut(
                    "Installing OpenLiteSpeed runtime dependency libaio...",
                    1,
                )
                self.install_package('libaio')

            if platform == 'rhel10':
                InstallCyberPanel.stdOut(
                    "Installing AlmaLinux 10 OpenLiteSpeed runtime dependency...",
                    1,
                )
                self.install_package('udns')
            elif platform == 'ubuntu26':
                InstallCyberPanel.stdOut(
                    "Installing Ubuntu 26 ModSecurity runtime dependencies...",
                    1,
                )
                for package in (
                    'libxml2-16', 'libcurl3t64-gnutls', 'libyajl2',
                    'libgeoip1t64', 'liblmdb0', 'libpcre2-8-0',
                ):
                    self.install_package(package)

            OLS_BINARY_PATH = "/usr/local/lsws/bin/openlitespeed"
            MODULE_PATH = "/usr/local/lsws/modules/cyberpanel_ols.so"
            MODSEC_PATH = "/usr/local/lsws/modules/mod_security.so"
            control = '/usr/local/lsws/bin/lswsctrl'
            # A fresh installation includes WAF; upgrades preserve its installed state.
            required = [
                ('binary', config.get('url'), OLS_BINARY_PATH, 0o755, 'openlitespeed.backup'),
                ('module', config.get('module_url'), MODULE_PATH, 0o644, 'cyberpanel_ols.so.backup'),
            ]
            required.append(('modsec', config.get('modsec_url'), MODSEC_PATH,
                             0o644, 'mod_security.so.backup'))

            import tempfile
            import re

            def running():
                result = subprocess.run([control, 'status'], stdout=subprocess.PIPE,
                                        stderr=subprocess.PIPE, universal_newlines=True, timeout=30)
                match = re.search(r'is running with PID ([1-9][0-9]*)\.', result.stdout or '')
                if not match:
                    if 'is not running.' in (result.stdout or ''):
                        return None
                    raise RuntimeError('Cannot determine OpenLiteSpeed service state')
                try:
                    if os.path.samefile('/proc/%s/exe' % match.group(1), OLS_BINARY_PATH):
                        return match.group(1)
                except OSError:
                    pass
                raise RuntimeError('OpenLiteSpeed PID does not identify the installed executable')

            # Keep downloads private and validate the complete required set before
            # stopping the service or replacing any live bundle file.
            with tempfile.TemporaryDirectory(prefix='cyberpanel-ols-') as staging:
                downloads = {}
                for kind, url, target, mode, backup_name in required:
                    candidate = os.path.join(staging, kind)
                    if (not url or not self.downloadCustomBinary(url, candidate) or
                            not self.verifyChecksum(candidate, config['sha256'].get(kind)) or
                            not self.checkGlibcCompat(candidate)):
                        InstallCyberPanel.stdOut('ERROR: Required %s failed download, checksum or ABI verification; keeping the existing OLS bundle' % kind, 1)
                        return False
                    downloads[kind] = candidate

                from plogical.olsSecurityAssets import (SecurityAssetsTransaction,
                    SECURITY_ASSETS_URL, SECURITY_ASSETS_SHA256)
                import json
                security_archive = os.path.join(staging, 'security-assets.tar.gz')
                if not self.downloadCustomBinary(SECURITY_ASSETS_URL, security_archive):
                    InstallCyberPanel.stdOut('ERROR: Security assets download failed; keeping the existing OLS bundle', 1)
                    return False
                security_assets = SecurityAssetsTransaction(
                    security_archive, SECURITY_ASSETS_SHA256, fresh_install=True)

                # Backups and replacement files share the installation filesystem,
                # so a successful backup is mandatory and every replacement is atomic.
                from datetime import datetime
                backup_dir = tempfile.mkdtemp(
                    prefix='backup-' + datetime.now().strftime('%Y%m%d-%H%M%S-'),
                    dir='/usr/local/lsws')
                previous = {}
                for kind, url, target, mode, backup_name in required:
                    previous[target] = os.path.exists(target)
                    if previous[target]:
                        shutil.copy2(target, os.path.join(backup_dir, backup_name))
                    else:
                        with open(os.path.join(backup_dir, backup_name + '.absent'), 'w'):
                            pass
                    candidate = os.path.join(backup_dir, kind + '.new')
                    shutil.copy2(downloads[kind], candidate)
                    os.chmod(candidate, mode)

                with open(os.path.join(backup_dir, 'security_assets_backup.json'), 'w') as receipt:
                    json.dump({'backup_dir': security_assets.backup_dir}, receipt)

                was_running = running()
                unit = None
                if was_running and os.path.isdir('/run/systemd/system'):
                    # A direct controller stop can trigger the unit's restart
                    # policy while the installer is replacing the bundle.
                    result = subprocess.run([
                        'systemctl', 'show', 'lsws.service',
                        '--property=Id,LoadState,ActiveState,MainPID',
                    ], stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                        universal_newlines=True, timeout=30)
                    properties = dict(line.split('=', 1) for line in result.stdout.splitlines()
                                      if '=' in line)
                    if properties.get('LoadState') != 'not-found':
                        if (result.returncode or properties.get('LoadState') != 'loaded' or
                                properties.get('Id') not in ('lsws.service', 'lshttpd.service', 'openlitespeed.service') or
                                properties.get('ActiveState') != 'active' or
                                properties.get('MainPID') != was_running):
                            raise RuntimeError('OpenLiteSpeed systemd unit does not own the confirmed master PID')
                        unit = properties['Id']

                def service_command(action):
                    return ['systemctl', action, unit] if unit else [control, action]

                def stop_service():
                    result = subprocess.run(service_command('stop'), stdout=subprocess.PIPE,
                                            stderr=subprocess.PIPE, timeout=60)
                    if result.returncode == 0:
                        # The vendor unit uses delay-stop and KillMode=none.
                        # systemd can report inactive while the OLS master drains.
                        for attempt in range(26 if unit else 1):
                            if not running():
                                return
                            if unit and attempt < 25:
                                time.sleep(1)
                    raise RuntimeError('OpenLiteSpeed did not stop; bundle was not replaced')

                stopped = False
                touched = []
                try:
                    if was_running:
                        stopped = True
                        stop_service()
                    security_assets.apply()
                    for kind, url, target, mode, backup_name in required:
                        os.makedirs(os.path.dirname(target), exist_ok=True)
                        touched.append((target, backup_name))
                        os.replace(os.path.join(backup_dir, kind + '.new'), target)
                    result = subprocess.run([OLS_BINARY_PATH, '-v'], stdout=subprocess.PIPE,
                                            stderr=subprocess.PIPE, universal_newlines=True, timeout=10)
                    if result.returncode != 0 or 'LiteSpeed' not in ((result.stdout or '') + (result.stderr or '')):
                        raise RuntimeError('The new OpenLiteSpeed binary failed its version check')
                    if was_running:
                        # Daemon children inherit output pipes; do not wait for pipe EOF.
                        result = subprocess.run(service_command('start'), stdout=subprocess.DEVNULL,
                                                stderr=subprocess.DEVNULL, timeout=60)
                        time.sleep(3)
                        if result.returncode != 0 or not running():
                            raise RuntimeError('OpenLiteSpeed did not start with the new bundle')
                    InstallCyberPanel.stdOut('Custom OLS bundle installed; backup: ' + backup_dir, 1)
                    return True
                except Exception as error:
                    InstallCyberPanel.stdOut('ERROR: %s; restoring the previous OLS bundle' % error, 1)
                    try:
                        if touched:
                            # Atomic restoration is safe even if a failed start left
                            # a mapped executable; stop before restarting the old set.
                            if unit:
                                stop_service()
                            else:
                                try:
                                    subprocess.run(service_command('stop'), stdout=subprocess.PIPE,
                                                   stderr=subprocess.PIPE, timeout=60)
                                except Exception:
                                    pass  # Keep legacy unmanaged controller rollback behavior.
                            security_assets.rollback()
                            for target, backup_name in reversed(touched):
                                if previous[target]:
                                    restored = os.path.join(backup_dir, backup_name + '.restore')
                                    shutil.copy2(os.path.join(backup_dir, backup_name), restored)
                                    os.replace(restored, target)
                                elif os.path.exists(target):
                                    os.remove(target)
                        else:
                            security_assets.rollback()
                        if was_running and stopped:
                            result = subprocess.run(service_command('start'), stdout=subprocess.DEVNULL,
                                                    stderr=subprocess.DEVNULL, timeout=60)
                            time.sleep(3)
                            if result.returncode != 0 or not running():
                                raise RuntimeError('Previous bundle restored, but OpenLiteSpeed did not restart')
                    except Exception as rollback_error:
                        InstallCyberPanel.stdOut('ERROR: OLS rollback requires attention: %s; backup: %s' %
                                      (rollback_error, backup_dir), 1)
                    return False
        except Exception as error:
            InstallCyberPanel.stdOut('ERROR: Custom OLS overlay aborted: %s; existing bundle retained' % error, 1)
            return False

    def configureCustomModule(self, root='/usr/local/lsws'):
        """Configure CyberPanel module in OpenLiteSpeed config"""
        try:
            InstallCyberPanel.stdOut("Configuring CyberPanel module...", 1)

            # A declaration without the CyberPanel core and module makes every
            # configuration test fail and stops every later upgrade.
            from plogical.olsStockClassifier import module_declarable
            if not module_declarable(root):
                InstallCyberPanel.stdOut("The CyberPanel OpenLiteSpeed build is not installed; "
                                         "the CyberPanel module is not declared", 1)
                return True

            CONFIG_FILE = os.path.join(root, "conf/httpd_config.conf")

            if not os.path.exists(CONFIG_FILE):
                InstallCyberPanel.stdOut("WARNING: Config file not found", 1)
                InstallCyberPanel.stdOut("Module will be auto-loaded", 1)
                return True

            # Check if module is already configured
            with open(CONFIG_FILE, 'r') as f:
                content = f.read()
            if 'cyberpanel_ols' in content:
                # Module present - make sure it isn't disabled. A stray
                # 'ls_enabled 0' inside the block silently turns off LSCache
                # and every .htaccess feature, so flip it back on.
                import re
                new_content = re.sub(
                    r'(module\s+cyberpanel_ols\s*\{.*?\})',
                    lambda m: re.sub(r'ls_enabled\s+0', 'ls_enabled          1', m.group(0)),
                    content,
                    flags=re.DOTALL,
                )
                if new_content != content:
                    shutil.copy2(CONFIG_FILE, f"{CONFIG_FILE}.backup")
                    with open(CONFIG_FILE, 'w') as f:
                        f.write(new_content)
                    InstallCyberPanel.stdOut("Module was disabled (ls_enabled 0); re-enabled LSCache module", 1)
                else:
                    InstallCyberPanel.stdOut("Module already configured", 1)
                return True

            # Add module configuration
            module_config = """
module cyberpanel_ols {
  ls_enabled          1
}
"""
            # Backup config
            shutil.copy2(CONFIG_FILE, f"{CONFIG_FILE}.backup")

            # Append module config
            with open(CONFIG_FILE, 'a') as f:
                f.write(module_config)

            InstallCyberPanel.stdOut("Module configured successfully", 1)
            return True

        except Exception as msg:
            logging.InstallLog.writeToFile(str(msg) + " [configureCustomModule]")
            InstallCyberPanel.stdOut(f"WARNING: Module configuration failed: {msg}", 1)
            InstallCyberPanel.stdOut("Module may still work via auto-load", 1)
            return True  # Non-fatal

    def installLiteSpeed(self):
        if self.ent == 0:
            # Install standard OpenLiteSpeed package
            self.install_package('openlitespeed')

            # Install custom binaries with PHP config support
            # This replaces the standard binary with enhanced version
            installed = self.installCustomOLSBinaries()
            if installed is True:
                self.configureCustomModule()
            elif installed == 'stock':
                InstallCyberPanel.stdOut('Stock OpenLiteSpeed kept for this platform; '
                                         'the CyberPanel module is not declared', 1)
            else:
                raise RuntimeError("Custom OLS bundle installation failed; installation stopped before further configuration changes. Check the install log and any rollback diagnostics.")

            # The vendor package's first start can leave upload swap folders
            # owned by its worker account; the CyberPanel core cannot use them.
            try:
                from plogical import olsSwapRepair
                repaired = olsSwapRepair.repair()
                if repaired:
                    InstallCyberPanel.stdOut('OpenLiteSpeed upload swap folders: owner corrected on %d entries.'
                                             % repaired, 1)
            except Exception as swap_error:
                InstallCyberPanel.stdOut('WARNING: OpenLiteSpeed upload swap folders were not checked: %s'
                                         % swap_error, 1)

            # The vendor package still owns the replaced files. Without a lasting
            # hold the next operating-system update restores the stock core.
            try:
                from plogical.olsPackageProtection import protect
                guard = protect()
                if guard['state'] in ('refused', 'failed'):
                    InstallCyberPanel.stdOut('WARNING: OpenLiteSpeed package protection was not applied (%s): %s '
                                             'A system package update can replace the CyberPanel OpenLiteSpeed build.'
                                             % (guard['state'], guard['reason']), 1)
                else:
                    InstallCyberPanel.stdOut('OpenLiteSpeed package protection: %s %s'
                                             % (guard['state'], ' '.join(guard['packages'])), 1)
            except Exception as error:
                InstallCyberPanel.stdOut('WARNING: OpenLiteSpeed package protection was not applied: ' + str(error), 1)

            try:
                from plogical.olsWebAdmin import patch_webadmin_release_notice
                notice = patch_webadmin_release_notice()
                InstallCyberPanel.stdOut('WebAdmin release notice: ' + notice['status'], 1)
            except Exception as error:
                InstallCyberPanel.stdOut('WARNING: WebAdmin release notice was not updated: ' + str(error), 1)

            # Enable Auto-SSL in httpd_config.conf
            try:
                import re
                conf_path = '/usr/local/lsws/conf/httpd_config.conf'
                if os.path.exists(conf_path):
                    with open(conf_path, 'r') as f:
                        content = f.read()
                    if 'autoSSL' not in content:
                        content = re.sub(
                            r'(adminEmails\s+\S+)',
                            r'\1\nautoSSL                   1\nacmeEmail                 admin@cyberpanel.net',
                            content,
                            count=1
                        )
                        with open(conf_path, 'w') as f:
                            f.write(content)
                        InstallCyberPanel.stdOut("Auto-SSL enabled in httpd_config.conf", 1)
            except Exception as e:
                InstallCyberPanel.stdOut(f"WARNING: Could not enable Auto-SSL: {e}", 1)

        else:
            try:
                try:
                    command = 'groupadd nobody'
                    install_utils.call(command, self.distro, command, command, 1, 0, os.EX_OSERR)
                except:
                    pass

                try:
                    command = 'usermod -a -G nobody nobody'
                    install_utils.call(command, self.distro, command, command, 1, 0, os.EX_OSERR)
                except:
                    pass

                # Get the latest LSWS Enterprise version dynamically
                lsws_version = InstallCyberPanel.getLatestLSWSVersion()

                if InstallCyberPanel.ISARM():
                    command = f'wget https://www.litespeedtech.com/packages/6.0/lsws-{lsws_version}-ent-aarch64-linux.tar.gz'
                else:
                    command = f'wget https://www.litespeedtech.com/packages/6.0/lsws-{lsws_version}-ent-x86_64-linux.tar.gz'

                install_utils.call(command, self.distro, command, command, 1, 1, os.EX_OSERR)

                if InstallCyberPanel.ISARM():
                    command = f'tar zxf lsws-{lsws_version}-ent-aarch64-linux.tar.gz'
                else:
                    command = f'tar zxf lsws-{lsws_version}-ent-x86_64-linux.tar.gz'

                install_utils.call(command, self.distro, command, command, 1, 1, os.EX_OSERR)

                if str.lower(self.serial) == 'trial':
                    command = f'wget -q --output-document=lsws-{lsws_version}/trial.key https://license.litespeedtech.com/reseller/trial.key'
                if self.serial == '1111-2222-3333-4444':
                    command = f'wget -q --output-document=/root/cyberpanel/install/lsws-{lsws_version}/trial.key https://license.litespeedtech.com/reseller/trial.key'
                    install_utils.call(command, self.distro, command, command, 1, 1, os.EX_OSERR)
                else:
                    writeSerial = open(f'lsws-{lsws_version}/serial.no', 'w')
                    writeSerial.writelines(self.serial)
                    writeSerial.close()

                shutil.copy('litespeed/install.sh', f'lsws-{lsws_version}/')
                shutil.copy('litespeed/functions.sh', f'lsws-{lsws_version}/')

                os.chdir(f'lsws-{lsws_version}')

                command = 'chmod +x install.sh'
                install_utils.call(command, self.distro, command, command, 1, 1, os.EX_OSERR)

                command = 'chmod +x functions.sh'
                install_utils.call(command, self.distro, command, command, 1, 1, os.EX_OSERR)

                command = './install.sh'
                install_utils.call(command, self.distro, command, command, 1, 1, os.EX_OSERR)

                os.chdir(self.cwd)
                confPath = '/usr/local/lsws/conf/'
                shutil.copy('litespeed/httpd_config.xml', confPath)
                shutil.copy('litespeed/modsec.conf', confPath)
                shutil.copy('litespeed/httpd.conf', confPath)

                command = 'chown -R lsadm:lsadm ' + confPath
                install_utils.call(command, self.distro, command, command, 1, 0, os.EX_OSERR)

            except BaseException as msg:
                logging.InstallLog.writeToFile('[ERROR] ' + str(msg) + " [installLiteSpeed]")
                return 0

            return 1

    def reStartLiteSpeed(self):
        command = install_utils.format_restart_litespeed_command(self.server_root_path)
        install_utils.call(command, self.distro, command, command, 1, 0, os.EX_OSERR)

    def fix_ols_configs(self):
        try:

            InstallCyberPanel.stdOut("Fixing OpenLiteSpeed configurations!", 1)

            ## remove example virtual host

            data = open(self.server_root_path + "conf/httpd_config.conf", 'r').readlines()

            kept = [items for items in data if not (items.find("map") > -1 and items.find("Example") > -1)]

            writeDataToFile = open(self.server_root_path + "conf/httpd_config.conf", 'w')
            writeDataToFile.write(quiet_error_log(''.join(kept)))
            writeDataToFile.close()

            InstallCyberPanel.stdOut("OpenLiteSpeed Configurations fixed!", 1)
        except IOError as msg:
            logging.InstallLog.writeToFile('[ERROR] ' + str(msg) + " [fix_ols_configs]")
            return 0

        return self.reStartLiteSpeed()

    def changePortTo80(self):
        try:
            InstallCyberPanel.stdOut("Changing default port to 80..", 1)

            file_path = self.server_root_path + "conf/httpd_config.conf"
            if self.modify_file_content(file_path, {"*:8088": "*:80"}):
                InstallCyberPanel.stdOut("Default port is now 80 for OpenLiteSpeed!", 1)
            else:
                return 0

        except Exception as msg:
            logging.InstallLog.writeToFile('[ERROR] ' + str(msg) + " [changePortTo80]")
            return 0

        return self.reStartLiteSpeed()

    def installAllPHPVersions(self):
        php_versions = ['71', '72', '73', '74', '80', '81', '82', '83']
        
        if self.distro == ubuntu:
            # Install base PHP 7.x packages
            command = 'DEBIAN_FRONTEND=noninteractive apt-get -y install ' \
                      'lsphp7? lsphp7?-common lsphp7?-curl lsphp7?-dev lsphp7?-imap lsphp7?-intl lsphp7?-json ' \
                      'lsphp7?-ldap lsphp7?-mysql lsphp7?-opcache lsphp7?-pspell lsphp7?-recode ' \
                      'lsphp7?-sqlite3 lsphp7?-tidy'
            # Its result is not checked (not every 7.x package exists on every
            # release), so a busy package lock would skip them without a word.
            install_utils.wait_for_package_locks()
            os.system(command)
            
            # Install PHP 8.x versions
            for version in php_versions[4:]:  # 80, 81, 82, 83
                self.install_package(f'lsphp{version}*')
                
        elif self.distro == centos:
            # First install the group
            command = 'yum -y groupinstall lsphp-all'
            install_utils.call(command, self.distro, command, command, 1, 1, os.EX_OSERR)
            
            InstallCyberPanel.stdOut("LiteSpeed PHPs successfully installed!", 1)
            
            # Install individual PHP versions
            for version in php_versions:
                self.install_package(f'lsphp{version}*', '--skip-broken')
                
        elif self.distro == cent8:
            # Install PHP versions in batches with exclusions
            exclude_flags = "--exclude lsphp73-pecl-zip --exclude *imagick*"
            
            # First batch: PHP 7.x and 8.0
            versions_batch1 = ' '.join([f'lsphp{v}*' for v in php_versions[:5]])
            self.install_package(versions_batch1, f'{exclude_flags} --skip-broken')
            
            # Second batch: PHP 8.1+
            versions_batch2 = ' '.join([f'lsphp{v}*' for v in php_versions[5:]])
            self.install_package(versions_batch2, f'{exclude_flags} --skip-broken')
            
        elif self.distro == openeuler:
            # Install all PHP versions at once
            all_versions = ' '.join([f'lsphp{v}*' for v in php_versions])
            self.install_package(all_versions)
            
        if self.distro != ubuntu:
            InstallCyberPanel.stdOut("LiteSpeed PHPs successfully installed!", 1)

    def installSieve(self):
        """Install Sieve (Dovecot Sieve) for email filtering on all OS variants"""
        try:
            InstallCyberPanel.stdOut("Installing Sieve (Dovecot Sieve) for email filtering...", 1)

            if self.distro == ubuntu:
                # Install dovecot-sieve and dovecot-managesieved
                self.install_package('dovecot-sieve dovecot-managesieved')
            else:
                # For CentOS/AlmaLinux/OpenEuler
                self.install_package('dovecot-pigeonhole')

            # Dovecot 2.4 uses named-list syntax. Ubuntu 26 ships a compatible
            # ManageSieve config and our Dovecot 2.4 template enables it.
            if not (self.distro == ubuntu and get_Ubuntu_release() >= 26.0):
                managesieve_conf = '/etc/dovecot/conf.d/20-managesieve.conf'
                os.makedirs('/etc/dovecot/conf.d', exist_ok=True)
                with open(managesieve_conf, 'w') as f:
                    f.write("""protocols = $protocols sieve

service managesieve-login {
  inet_listener sieve {
    port = 4190
  }
}

service managesieve {
  process_limit = 256
}

protocol sieve {
  managesieve_notify_capability = mailto
  managesieve_sieve_capability = fileinto reject envelope encoded-character vacation subaddress comparator-i;ascii-numeric relational regex imap4flags copy include variables body enotify environment mailbox date index ihave duplicate mime foreverypart extracttext
}
""")

            # Add Sieve port 4190 to firewall
            try:
                import firewall.core.fw as fw
                subprocess.call(['firewall-cmd', '--permanent', '--add-port=4190/tcp'], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                subprocess.call(['firewall-cmd', '--reload'], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            except Exception:
                # firewalld may not be available, try ufw
                subprocess.call(['ufw', 'allow', '4190/tcp'], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

            InstallCyberPanel.stdOut("Sieve successfully installed and configured!", 1)
            return 1

        except BaseException as msg:
            logging.InstallLog.writeToFile('[ERROR] ' + str(msg) + " [installSieve]")
            return 0

    @staticmethod
    def setupWebmail():
        """Set up Dovecot master user and webmail config for SSO"""
        try:
            # Skip if dovecot not installed
            if not os.path.exists('/etc/dovecot/dovecot.conf'):
                InstallCyberPanel.stdOut("Dovecot not installed, skipping webmail setup.", 1)
                return 1

            # Skip if already configured
            if os.path.exists('/etc/cyberpanel/webmail.conf') and os.path.exists('/etc/dovecot/master-users'):
                InstallCyberPanel.stdOut("Webmail master user already configured.", 1)
                return 1

            InstallCyberPanel.stdOut("Setting up webmail master user for SSO...", 1)

            import secrets, string
            chars = string.ascii_letters + string.digits
            master_password = ''.join(secrets.choice(chars) for _ in range(32))

            # Hash the password using doveadm
            result = subprocess.run(
                ['doveadm', 'pw', '-s', 'SHA512-CRYPT', '-p', master_password],
                stdout=subprocess.PIPE, stderr=subprocess.PIPE, universal_newlines=True
            )
            if result.returncode != 0:
                logging.InstallLog.writeToFile('[ERROR] doveadm pw failed: ' + result.stderr + " [setupWebmail]")
                return 0

            password_hash = result.stdout.strip()

            # Write /etc/dovecot/master-users
            with open('/etc/dovecot/master-users', 'w') as f:
                f.write('cyberpanel_master:' + password_hash + '\n')
            os.chmod('/etc/dovecot/master-users', 0o600)
            subprocess.call(['chown', 'dovecot:dovecot', '/etc/dovecot/master-users'])

            # Ensure /etc/cyberpanel/ exists
            os.makedirs('/etc/cyberpanel', exist_ok=True)

            # Write /etc/cyberpanel/webmail.conf
            import json as json_module
            webmail_conf = {
                'master_user': 'cyberpanel_master',
                'master_password': master_password
            }
            with open('/etc/cyberpanel/webmail.conf', 'w') as f:
                json_module.dump(webmail_conf, f)
            os.chmod('/etc/cyberpanel/webmail.conf', 0o600)
            subprocess.call(['chown', 'cyberpanel:cyberpanel', '/etc/cyberpanel/webmail.conf'])

            # Patch dovecot.conf if master passdb block missing
            dovecot_conf_path = '/etc/dovecot/dovecot.conf'
            with open(dovecot_conf_path, 'r') as f:
                dovecot_content = f.read()

            if 'auth_master_user_separator' not in dovecot_content:
                master_block = """auth_master_user_separator = *

passdb {
    driver = passwd-file
    master = yes
    args = /etc/dovecot/master-users
    result_success = continue
}

"""
                dovecot_content = dovecot_content.replace(
                    'passdb {',
                    master_block + 'passdb {',
                    1
                )
                with open(dovecot_conf_path, 'w') as f:
                    f.write(dovecot_content)

            # Restart Dovecot to pick up changes
            subprocess.call(['systemctl', 'restart', 'dovecot'])

            InstallCyberPanel.stdOut("Webmail master user setup complete!", 1)
            return 1

        except BaseException as msg:
            logging.InstallLog.writeToFile('[ERROR] ' + str(msg) + " [setupWebmail]")
            return 0

    def installMySQL(self, mysql):

        ############## Install mariadb ######################

        # Remote installations need the command-line client for database
        # backup, restore and diagnostics, but must not install or activate a
        # second database server on the panel host. Keep the complete existing
        # server installation path below unchanged for local installations.
        if self.remotemysql == 'ON':
            if self.distro == ubuntu:
                command = ('DEBIAN_FRONTEND=noninteractive apt-get install '
                           'mariadb-client -y')
            else:
                command = 'dnf install mariadb -y'
            install_utils.call(command, self.distro, command, command, 1, 1,
                               os.EX_OSERR, True)
            return

        if self.distro == ubuntu:

            command = 'DEBIAN_FRONTEND=noninteractive apt-get install software-properties-common apt-transport-https curl -y'
            install_utils.call(command, self.distro, command, command, 1, 1, os.EX_OSERR, True)

            command = "mkdir -p /etc/apt/keyrings"
            install_utils.call(command, self.distro, command, command, 1, 1, os.EX_OSERR)

            command = "curl -o /etc/apt/keyrings/mariadb-keyring.pgp 'https://mariadb.org/mariadb_release_signing_key.pgp'"
            install_utils.call(command, self.distro, command, command, 1, 1, os.EX_OSERR)
            RepoPath = '/etc/apt/sources.list.d/mariadb.sources'
            RepoContent = f"""
# MariaDB 10.11 repository list - created 2023-12-11 07:53 UTC
# https://mariadb.org/download/
X-Repolib-Name: MariaDB
Types: deb
# deb.mariadb.org is a dynamic mirror if your preferred mirror goes offline. See https://mariadb.org/mirrorbits/ for details.
# URIs: https://deb.mariadb.org/10.11/ubuntu
URIs: https://mirrors.gigenet.com/mariadb/repo/10.11/ubuntu
Suites: jammy
Components: main main/debug
Signed-By: /etc/apt/keyrings/mariadb-keyring.pgp
"""

            # MariaDB 10.11's Ubuntu repository stops at noble, so 26.04 cannot use it.
            mariadb_version = '11.8' if get_Ubuntu_release() >= 26.04 else '10.11'

            # Ubuntu 26.04 ships MariaDB 11.8 in its own archive, so use the distro
            # packages there and skip mariadb.org entirely. This is not just convenience:
            # PowerDNS 5.0's pdns-backend-mysql links against libmysqlclient24, and
            # mariadb.org's libmariadb3-compat only Provides libmysqlclient up to 21, so
            # that dependency is unsatisfiable against their packages. Ubuntu's own
            # mariadb-common Depends on mysql-common and is built to coexist with the
            # MySQL client libraries, so PowerDNS installs cleanly beside it. It also
            # sidesteps the MaxScale repository, which 404s for resolute.
            #
            # 24.04 and earlier keep mariadb.org exactly as before - there
            # pdns-backend-mysql wants libmysqlclient21, which their compat package does
            # provide, so nothing needs to change.
            #
            # For those releases, mariadb_repo_setup also adds MaxScale and Tools, which
            # CyberPanel never installs (the RHEL path below disables MaxScale for the
            # same reason), so both are skipped.
            if get_Ubuntu_release() >= 26.04:
                install_utils.writeToFile(
                    f"Ubuntu {get_Ubuntu_release()}: using the distro's own MariaDB {mariadb_version} "
                    "instead of the mariadb.org repository (PowerDNS needs libmysqlclient24).")

                # A previous run of this installer may have configured mariadb.org.
                # Leaving it in place would keep apt preferring those packages and
                # reintroduce the libmysqlclient24 conflict, so drop the sources files.
                for staleRepo in ('/etc/apt/sources.list.d/mariadb.sources',
                                  '/etc/apt/sources.list.d/mariadb.list'):
                    if os.path.exists(staleRepo):
                        install_utils.writeToFile(f"Removing stale MariaDB repository {staleRepo}")
                        try:
                            os.remove(staleRepo)
                        except OSError as e:
                            logging.InstallLog.writeToFile(
                                f"[ERROR] Unable to remove {staleRepo}: {e}")
            elif get_Ubuntu_release() > 21.00:
                command = f'curl -LsS https://downloads.mariadb.com/MariaDB/mariadb_repo_setup | sudo bash -s -- --mariadb-server-version={mariadb_version} --skip-maxscale --skip-tools'
                result = install_utils.call(command, self.distro, command, command, 1, 0, os.EX_OSERR, True)
                
                # If the download fails, use manual repo configuration as fallback
                if result != 1:
                    install_utils.writeToFile("MariaDB repo setup script failed, using manual configuration...")
                    
                    # First, ensure directories exist
                    command = 'mkdir -p /usr/share/keyrings /etc/apt/sources.list.d'
                    install_utils.call(command, self.distro, command, command, 1, 1, os.EX_OSERR, True)
                    
                    # Download and add MariaDB signing key
                    command = 'curl -fsSL https://mariadb.org/mariadb_release_signing_key.pgp | gpg --dearmor -o /usr/share/keyrings/mariadb-keyring.pgp'
                    install_utils.call(command, self.distro, command, command, 1, 1, os.EX_OSERR, True)
                    
                    # Use multiple mirror options for better reliability
                    RepoPath = '/etc/apt/sources.list.d/mariadb.list'
                    codename = get_Ubuntu_code_name()
                    RepoContent = f"""# MariaDB {mariadb_version} repository list - manual fallback
# Primary mirror
deb [arch=amd64,arm64,ppc64el,s390x signed-by=/usr/share/keyrings/mariadb-keyring.pgp] https://mirror.mariadb.org/repo/{mariadb_version}/ubuntu {codename} main

# Alternative mirrors (uncomment if primary fails)
# deb [arch=amd64,arm64,ppc64el,s390x signed-by=/usr/share/keyrings/mariadb-keyring.pgp] https://mirrors.gigenet.com/mariadb/repo/{mariadb_version}/ubuntu {codename} main
# deb [arch=amd64,arm64,ppc64el,s390x signed-by=/usr/share/keyrings/mariadb-keyring.pgp] https://ftp.osuosl.org/pub/mariadb/repo/{mariadb_version}/ubuntu {codename} main
"""
                    
                    WriteToFile = open(RepoPath, 'w')
                    WriteToFile.write(RepoContent)
                    WriteToFile.close()
                    
                    install_utils.writeToFile("Manual MariaDB repository configuration completed.")



            command = 'DEBIAN_FRONTEND=noninteractive apt-get update -y'
            install_utils.call(command, self.distro, command, command, 1, 1, os.EX_OSERR, True)


            command = "DEBIAN_FRONTEND=noninteractive apt-get install mariadb-server -y"
        elif self.distro == centos:

            RepoPath = '/etc/yum.repos.d/mariadb.repo'
            RepoContent = f"""
[mariadb]
name = MariaDB
baseurl = http://yum.mariadb.org/10.11/rhel8-amd64
module_hotfixes=1
gpgkey=https://yum.mariadb.org/RPM-GPG-KEY-MariaDB
gpgcheck=1            
"""
            WriteToFile = open(RepoPath, 'w')
            WriteToFile.write(RepoContent)
            WriteToFile.close()

            command = 'dnf install mariadb-server -y'
        elif self.distro == cent8 or self.distro == openeuler:

            clAPVersion = FetchCloudLinuxAlmaVersionVersion()
            type = clAPVersion.split('-')[0]
            version = int(clAPVersion.split('-')[1])


            if type == 'cl' and version >= 88:

                command = 'yum remove db-governor db-governor-mysql -y'
                install_utils.call(command, self.distro, command, command, 1, 1, os.EX_OSERR, True)

                command = 'yum install governor-mysql -y'
                install_utils.call(command, self.distro, command, command, 1, 1, os.EX_OSERR, True)

                command = '/usr/share/lve/dbgovernor/mysqlgovernor.py --mysql-version=mariadb106'
                install_utils.call(command, self.distro, command, command, 1, 1, os.EX_OSERR, True)

                command = '/usr/share/lve/dbgovernor/mysqlgovernor.py --install --yes'

            else:

                command = 'curl -LsS https://downloads.mariadb.com/MariaDB/mariadb_repo_setup | sudo bash -s -- --mariadb-server-version=10.11'
                install_utils.call(command, self.distro, command, command, 1, 1, os.EX_OSERR, True)

                command = 'yum remove mariadb* -y'
                install_utils.call(command, self.distro, command, command, 1, 1, os.EX_OSERR, True)

                if self.detectPlatform() != 'rhel10':
                    command = 'sudo dnf -qy module disable mariadb'
                    install_utils.call(command, self.distro, command, command, 1, 1, os.EX_OSERR, True)

                    command = 'sudo dnf module reset mariadb -y'
                    install_utils.call(command, self.distro, command, command, 1, 1, os.EX_OSERR, True)

                # Disable problematic mariadb-maxscale repository to avoid 404 errors
                command = 'dnf config-manager --disable mariadb-maxscale'
                install_utils.call(command, self.distro, command, command, 1, 0, os.EX_OSERR, True)

                # Clear dnf cache to avoid repository issues
                command = 'dnf clean all'
                install_utils.call(command, self.distro, command, command, 1, 1, os.EX_OSERR, True)

                command = 'dnf install MariaDB-server MariaDB-client MariaDB-backup -y'

        install_utils.call(command, self.distro, command, command, 1, 1, os.EX_OSERR, True)

        ############## Start mariadb ######################

        self.startMariaDB()

    def changeMYSQLRootPassword(self):
        if self.remotemysql == 'OFF':
            if self.distro == ubuntu:
                if get_Ubuntu_release() >= 26.0:
                    passwordCMD = "DROP DATABASE IF EXISTS test;DELETE FROM mysql.db WHERE Db='test' OR Db='test\\_%%';ALTER USER 'root'@'localhost' IDENTIFIED VIA mysql_native_password USING PASSWORD('%s');GRANT ALL PRIVILEGES ON *.* TO 'root'@'localhost' WITH GRANT OPTION;flush privileges;" % (
                        InstallCyberPanel.mysql_Root_password)
                else:
                    passwordCMD = "use mysql;DROP DATABASE IF EXISTS test;DELETE FROM mysql.db WHERE Db='test' OR Db='test\\_%%';GRANT ALL PRIVILEGES ON *.* TO 'root'@'localhost' IDENTIFIED BY '%s';UPDATE user SET plugin='' WHERE User='root';flush privileges;" % (
                        InstallCyberPanel.mysql_Root_password)
            else:
                passwordCMD = "use mysql;DROP DATABASE IF EXISTS test;DELETE FROM mysql.db WHERE Db='test' OR Db='test\\_%%';GRANT ALL PRIVILEGES ON *.* TO 'root'@'localhost' IDENTIFIED BY '%s';flush privileges;" % (
                    InstallCyberPanel.mysql_Root_password)

            # For AlmaLinux 9, try mysql command first, then mariadb
            if self.distro == cent8 or self.distro == openeuler:
                command = 'mysql -u root -e "' + passwordCMD + '"'
                result = install_utils.call(command, self.distro, command, command, 0, 0, os.EX_OSERR)
                if result != 0:
                    # If mysql command fails, try mariadb
                    command = 'mariadb -u root -e "' + passwordCMD + '"'
                    install_utils.call(command, self.distro, command, command, 0, 0, os.EX_OSERR)
            else:
                command = 'mariadb -u root -e "' + passwordCMD + '"'
                install_utils.call(command, self.distro, command, command, 0, 0, os.EX_OSERR)

    def startMariaDB(self):

        if self.remotemysql == 'OFF':
            ############## Start mariadb ######################
            self.manage_service('mariadb', 'start')

            ############## Enable mariadb at system startup ######################

            if os.path.exists('/etc/systemd/system/mysqld.service'):
                os.remove('/etc/systemd/system/mysqld.service')
            if os.path.exists('/etc/systemd/system/mariadb.service'):
                os.remove('/etc/systemd/system/mariadb.service')

            self.manage_service('mariadb', 'enable')

    def fixMariaDB(self):
        self.stdOut("Setup MariaDB so it can support Cyberpanel's needs")

        conn = mariadb.connect(user='root', passwd=self.mysql_Root_password)
        cursor = conn.cursor()
        cursor.execute('set global innodb_file_per_table = on;')
        if not (self.distro == ubuntu and get_Ubuntu_release() >= 26.0):
            try:
                cursor.execute('set global innodb_file_format = Barracuda;')
                cursor.execute('set global innodb_large_prefix = on;')
            except BaseException as msg:
                self.stdOut('%s. [ERROR:335]' % (str(msg)))
        cursor.close()
        conn.close()

        try:
            fileName = '/etc/mysql/mariadb.conf.d/50-server.cnf'
            data = open(fileName, 'r').readlines()

            writeDataToFile = open(fileName, 'w')
            for line in data:
                writeDataToFile.write(line.replace('utf8mb4', 'utf8'))
            writeDataToFile.close()
        except IOError as err:
            self.stdOut("[ERROR] Error in setting: " + fileName + ": " + str(err), 1, 1, os.EX_OSERR)

        # Use the manage_service method for consistent service management
        if self.distro == cent8 or self.distro == openeuler:
            # Try mariadb first, then mysqld
            result = os.system('systemctl restart mariadb')
            if result != 0:
                os.system('systemctl restart mysqld')
        else:
            os.system('systemctl restart mariadb')

        self.stdOut("MariaDB is now setup so it can support Cyberpanel's needs")

    def installPureFTPD(self):
        if self.distro == ubuntu:
            self.install_package('pure-ftpd-mysql')

            if get_Ubuntu_release() == 18.10:
                # Special handling for Ubuntu 18.10
                packages = [
                    ('pure-ftpd-common_1.0.47-3_all.deb', 'wget https://rep.cyberpanel.net/pure-ftpd-common_1.0.47-3_all.deb'),
                    ('pure-ftpd-mysql_1.0.47-3_amd64.deb', 'wget https://rep.cyberpanel.net/pure-ftpd-mysql_1.0.47-3_amd64.deb')
                ]
                
                for filename, wget_cmd in packages:
                    install_utils.call(wget_cmd, self.distro, wget_cmd, wget_cmd, 1, 1, os.EX_OSERR)
                    command = f'dpkg --install --force-confold {filename}'
                    install_utils.call(command, self.distro, command, command, 1, 1, os.EX_OSERR)
        else:
            self.install_package('pure-ftpd')

        ####### Install pureftpd to system startup

        command = "systemctl enable " + install.preFlightsChecks.pureFTPDServiceName(self.distro)
        install_utils.call(command, self.distro, command, command, 1, 1, os.EX_OSERR)

        ###### FTP Groups and user settings settings

        command = 'groupadd -g 2001 ftpgroup'
        install_utils.call(command, self.distro, command, command, 1, 1, os.EX_OSERR)

        command = 'useradd -u 2001 -s /bin/false -d /bin/null -c "pureftpd user" -g ftpgroup ftpuser'
        install_utils.call(command, self.distro, command, command, 1, 1, os.EX_OSERR)

    def startPureFTPD(self):
        ############## Start pureftpd ######################
        serviceName = install.preFlightsChecks.pureFTPDServiceName(self.distro)
        
        # During fresh installation, don't start Pure-FTPd yet
        # It will be started after Django migrations create the required tables
        InstallCyberPanel.stdOut("Pure-FTPd enabled for startup.", 1)
        InstallCyberPanel.stdOut("Note: Pure-FTPd will start after database setup is complete.", 1)
        logging.InstallLog.writeToFile("Pure-FTPd enabled but not started - waiting for Django migrations")

    def installPureFTPDConfigurations(self, mysql):
        try:
            ## setup ssl for ftp

            InstallCyberPanel.stdOut("Configuring PureFTPD..", 1)

            try:
                if not os.path.exists("/etc/ssl/private"):
                    os.makedirs("/etc/ssl/private", mode=0o755)
            except OSError as e:
                if e.errno != errno.EEXIST:
                    logging.InstallLog.writeToFile("[ERROR] Could not create directory for FTP SSL: " + str(e))
                    raise

            if (self.distro == centos or self.distro == cent8 or self.distro == openeuler) or (
                    self.distro == ubuntu and get_Ubuntu_release() == 18.14):
                command = 'openssl req -newkey rsa:1024 -new -nodes -x509 -days 3650 -subj "/C=US/ST=Denial/L=Springfield/O=Dis/CN=www.example.com" -keyout /etc/ssl/private/pure-ftpd.pem -out /etc/ssl/private/pure-ftpd.pem'
            else:
                command = 'openssl req -x509 -nodes -days 7300 -newkey rsa:2048 -subj "/C=US/ST=Denial/L=Sprinal-ield/O=Dis/CN=www.example.com" -keyout /etc/ssl/private/pure-ftpd.pem -out /etc/ssl/private/pure-ftpd.pem'

            install_utils.call(command, self.distro, command, command, 1, 0, os.EX_OSERR)

            os.chdir(self.cwd)
            ftpdPath = "/etc/pure-ftpd"

            self.copy_config_file("pure-ftpd", ftpdPath, mysql)

            if self.distro == ubuntu:
                try:
                    os.mkdir('/etc/pure-ftpd/conf')
                    os.mkdir('/etc/pure-ftpd/auth')
                    os.mkdir('/etc/pure-ftpd/db')
                except OSError as err:
                    self.stdOut("[ERROR] Error creating extra pure-ftpd directories: " + str(err), ".  Should be ok", 1)

            data = open(ftpdPath + "/pureftpd-mysql.conf", "r").readlines()

            writeDataToFile = open(ftpdPath + "/pureftpd-mysql.conf", "w")

            dataWritten = "MYSQLPassword " + InstallCyberPanel.mysqlPassword + '\n'
            for items in data:
                if items.find("MYSQLPassword") > -1:
                    writeDataToFile.writelines(dataWritten)
                else:
                    writeDataToFile.writelines(items)

            writeDataToFile.close()

            ftpConfPath = '/etc/pure-ftpd/pureftpd-mysql.conf'
            rewrite_application_identity(ftpConfPath, self.appdb or 'cyberpanel', self.appuser or 'cyberpanel')

            if self.remotemysql == 'ON':
                command = "sed -i 's|localhost|%s|g' %s" % (self.mysqlhost, ftpConfPath)
                install_utils.call(command, self.distro, command, command, 1, 1, os.EX_OSERR)

                command = "sed -i 's|3306|%s|g' %s" % (self.mysqlport, ftpConfPath)
                install_utils.call(command, self.distro, command, command, 1, 1, os.EX_OSERR)

                command = "sed -i 's|MYSQLSocket /var/lib/mysql/mysql.sock||g' %s" % (ftpConfPath)
                install_utils.call(command, self.distro, command, command, 1, 1, os.EX_OSERR)

            if self.distro == ubuntu:

                if os.path.exists('/etc/pure-ftpd/db/mysql.conf'):
                    os.remove('/etc/pure-ftpd/db/mysql.conf')
                    shutil.copy(ftpdPath + "/pureftpd-mysql.conf", '/etc/pure-ftpd/db/mysql.conf')
                else:
                    shutil.copy(ftpdPath + "/pureftpd-mysql.conf", '/etc/pure-ftpd/db/mysql.conf')

                command = 'echo 1 > /etc/pure-ftpd/conf/TLS'
                subprocess.call(command, shell=True)

                command = 'echo %s > /etc/pure-ftpd/conf/ForcePassiveIP' % (self.publicip)
                subprocess.call(command, shell=True)

                command = 'echo "40110 40210" > /etc/pure-ftpd/conf/PassivePortRange'
                subprocess.call(command, shell=True)

                command = 'echo "no" > /etc/pure-ftpd/conf/UnixAuthentication'
                subprocess.call(command, shell=True)

                command = 'echo "/etc/pure-ftpd/db/mysql.conf" > /etc/pure-ftpd/conf/MySQLConfigFile'
                subprocess.call(command, shell=True)

                command = 'ln -s /etc/pure-ftpd/conf/MySQLConfigFile /etc/pure-ftpd/auth/30mysql'
                install_utils.call(command, self.distro, command, command, 1, 1, os.EX_OSERR)

                command = 'ln -s /etc/pure-ftpd/conf/UnixAuthentication /etc/pure-ftpd/auth/65unix'
                install_utils.call(command, self.distro, command, command, 1, 1, os.EX_OSERR)

                command = 'systemctl restart pure-ftpd-mysql.service'
                install_utils.call(command, self.distro, command, command, 1, 1, os.EX_OSERR)




                if get_Ubuntu_release() > 21.00:
                    ### change mysql md5 to crypt

                    command = "sed -i 's/MYSQLCrypt md5/MYSQLCrypt crypt/g' /etc/pure-ftpd/db/mysql.conf"
                    install_utils.call(command, self.distro, command, command, 1, 1, os.EX_OSERR)

                    command = "systemctl restart pure-ftpd-mysql.service"
                    install_utils.call(command, self.distro, command, command, 1, 1, os.EX_OSERR)
            else:

                try:
                    clAPVersion = FetchCloudLinuxAlmaVersionVersion()
                    type = clAPVersion.split('-')[0]
                    version = int(clAPVersion.split('-')[1])

                    if type == 'al' and version >= 90:
                        command = "sed -i 's/MYSQLCrypt md5/MYSQLCrypt crypt/g' /etc/pure-ftpd/pureftpd-mysql.conf"
                        install_utils.call(command, self.distro, command, command, 1, 1, os.EX_OSERR)
                except:
                    pass



            InstallCyberPanel.stdOut("PureFTPD configured!", 1)

        except IOError as msg:
            logging.InstallLog.writeToFile('[ERROR] ' + str(msg) + " [installPureFTPDConfigurations]")
            return 0

    def installPowerDNS(self):
        try:
            keep_resolved = self.distro == ubuntu and get_Ubuntu_release() >= 26.0
            if (self.distro == ubuntu or self.distro == cent8 or self.distro == openeuler) and not keep_resolved:
                # Stop and disable systemd-resolved
                self.manage_service('systemd-resolved', 'stop')
                self.manage_service('systemd-resolved.service', 'disable')

                try:
                    os.rename('/etc/resolv.conf', '/etc/resolv.conf.bak')
                except OSError as e:
                    if e.errno != errno.EEXIST and e.errno != errno.ENOENT:
                        InstallCyberPanel.stdOut("[ERROR] Unable to rename /etc/resolv.conf to install PowerDNS: " +
                                                 str(e), 1, 1, os.EX_OSERR)
                
                # Create a temporary resolv.conf with Google DNS for package installation
                try:
                    with open('/etc/resolv.conf', 'w') as f:
                        f.write('nameserver 8.8.8.8\n')
                        f.write('nameserver 8.8.4.4\n')
                    InstallCyberPanel.stdOut("Created temporary /etc/resolv.conf with Google DNS", 1)
                except IOError as e:
                    InstallCyberPanel.stdOut("[ERROR] Unable to create /etc/resolv.conf: " + str(e), 1, 1, os.EX_OSERR)

            # Install PowerDNS packages
            if self.distro == ubuntu:
                # Update package list first
                command = "DEBIAN_FRONTEND=noninteractive apt-get update"
                install_utils.call(command, self.distro, command, command, 1, 1, os.EX_OSERR, True)
                
                # Install PowerDNS packages
                command = "DEBIAN_FRONTEND=noninteractive apt-get -y install pdns-server pdns-backend-mysql"
                install_utils.call(command, self.distro, command, command, 1, 1, os.EX_OSERR, True)
                
                # Ensure service is stopped after installation for configuration
                command = 'systemctl stop pdns || true'
                install_utils.call(command, self.distro, command, command, 1, 0, os.EX_OSERR, True)
                return 1
            else:
                self.install_package('pdns pdns-backend-mysql')

        except BaseException as msg:
            logging.InstallLog.writeToFile('[ERROR] ' + str(msg) + " [powerDNS]")

    def installPowerDNSConfigurations(self, mysqlPassword, mysql):
        try:

            InstallCyberPanel.stdOut("Configuring PowerDNS..", 1)

            os.chdir(self.cwd)
            if self.distro == centos or self.distro == cent8 or self.distro == openeuler:
                dnsPath = "/etc/pdns/pdns.conf"
            else:
                dnsPath = "/etc/powerdns/pdns.conf"
                # Ensure directory exists for Ubuntu
                dnsDir = os.path.dirname(dnsPath)
                if not os.path.exists(dnsDir):
                    try:
                        os.makedirs(dnsDir, mode=0o755)
                    except OSError as e:
                        if e.errno != errno.EEXIST:
                            raise

            try:
                self.copy_config_file("dns", dnsPath, mysql)
            except Exception as e:
                InstallCyberPanel.stdOut("[ERROR] Failed to copy PowerDNS config: " + str(e), 1)
                logging.InstallLog.writeToFile('[ERROR] Failed to copy PowerDNS config: ' + str(e))
                raise

            # Verify the file was copied and has content
            if not os.path.exists(dnsPath):
                raise IOError(f"PowerDNS config file not found at {dnsPath} after copy")
            
            # Check if file has content
            with open(dnsPath, "r") as f:
                content = f.read()
                if not content or "launch=gmysql" not in content:
                    InstallCyberPanel.stdOut("[WARNING] PowerDNS config appears empty or incomplete, attempting to fix...", 1)
                    
                    # First try to re-copy
                    try:
                        if os.path.exists(dnsPath):
                            os.remove(dnsPath)
                        source_file = os.path.join(self.cwd, "dns-one", "pdns.conf")
                        shutil.copy2(source_file, dnsPath)
                    except Exception as copy_error:
                        InstallCyberPanel.stdOut("[WARNING] Failed to re-copy config: " + str(copy_error), 1)
                        
                        # Fallback: directly write the essential MySQL configuration
                        InstallCyberPanel.stdOut("[INFO] Directly writing MySQL backend configuration...", 1)
                        try:
                            mysql_config = f"""# PowerDNS MySQL Backend Configuration
launch=gmysql
gmysql-host=localhost
gmysql-port=3306
gmysql-user=cyberpanel
gmysql-password={mysqlPassword}
gmysql-dbname=cyberpanel

# Basic PowerDNS settings
daemon=no
guardian=no
setgid=pdns
setuid=pdns
"""
                            # If file exists and has some content, append our config
                            if os.path.exists(dnsPath) and content.strip():
                                # Check if it's just missing the MySQL part
                                with open(dnsPath, "a") as f:
                                    f.write("\n\n" + mysql_config)
                            else:
                                # Write a complete minimal config
                                with open(dnsPath, "w") as f:
                                    f.write(mysql_config)
                            
                            InstallCyberPanel.stdOut("[SUCCESS] MySQL backend configuration written directly", 1)
                        except Exception as write_error:
                            InstallCyberPanel.stdOut("[ERROR] Failed to write MySQL config: " + str(write_error), 1)
                            raise
            
            InstallCyberPanel.stdOut("PowerDNS config file prepared at: " + dnsPath, 1)
            
            data = open(dnsPath, "r").readlines()

            writeDataToFile = open(dnsPath, "w")

            dataWritten = "gmysql-password=" + mysqlPassword + "\n"

            for items in data:
                if items.find("gmysql-password") > -1:
                    writeDataToFile.writelines(dataWritten)
                else:
                    writeDataToFile.writelines(items)

            # if self.distro == ubuntu:
            #    os.fchmod(writeDataToFile.fileno(), stat.S_IRUSR | stat.S_IWUSR)

            writeDataToFile.close()

            if self.remotemysql == 'ON':
                command = "sed -i 's|gmysql-host=localhost|gmysql-host=%s|g' %s" % (self.mysqlhost, dnsPath)
                install_utils.call(command, self.distro, command, command, 1, 1, os.EX_OSERR)

                command = "sed -i 's|gmysql-port=3306|gmysql-port=%s|g' %s" % (self.mysqlport, dnsPath)
                install_utils.call(command, self.distro, command, command, 1, 1, os.EX_OSERR)

            rewrite_application_identity(dnsPath, self.appdb or 'cyberpanel', self.appuser or 'cyberpanel')

            # Set proper permissions for PowerDNS config
            if self.distro == ubuntu:
                # Ensure pdns user/group exists
                pdns_exists = subprocess.run(
                    ['id', '-u', 'pdns'],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL
                ).returncode == 0
                if not pdns_exists:
                    command = 'useradd -r -s /usr/sbin/nologin pdns'
                    install_utils.call(command, self.distro, command, command, 1, 0, os.EX_OSERR)
                
                command = 'chown root:pdns %s' % dnsPath
                install_utils.call(command, self.distro, command, command, 1, 0, os.EX_OSERR)
                
                command = 'chmod 640 %s' % dnsPath
                install_utils.call(command, self.distro, command, command, 1, 0, os.EX_OSERR)

            InstallCyberPanel.stdOut("PowerDNS configured!", 1)

        except IOError as msg:
            logging.InstallLog.writeToFile('[ERROR] ' + str(msg) + " [installPowerDNSConfigurations]")
            return 0
        return 1

    def startPowerDNS(self):

        ############## Start PowerDNS ######################

        self.manage_service('pdns', 'enable')
        
        # During fresh installation, don't start PowerDNS yet
        # It will be started after Django migrations create the required tables
        InstallCyberPanel.stdOut("PowerDNS enabled for startup.", 1)
        InstallCyberPanel.stdOut("Note: PowerDNS will start after database setup is complete.", 1)
        logging.InstallLog.writeToFile("PowerDNS enabled but not started - waiting for Django migrations")
        
        # The service will be started later after migrations run
        # or manually by the admin after installation completes


def Main(cwd, mysql, distro, ent, serial=None, port="8090", ftp=None, dns=None, publicip=None, remotemysql=None,
         mysqlhost=None, mysqldb=None, mysqluser=None, mysqlpassword=None, mysqlport=None, appdb=None, appuser=None,
         postfix=None):
    database_config = build_database_config(remote=(remotemysql == 'ON'), host=mysqlhost,
        port=mysqlport, root_db=mysqldb, root_user=mysqluser, app_db=appdb, app_user=appuser)
    require_fresh_application_installation(appdb)
    InstallCyberPanel.mysqlPassword = install_utils.generate_pass()
    InstallCyberPanel.mysql_Root_password = install_utils.generate_pass()

    file_name = '/etc/cyberpanel/mysqlPassword'

    if remotemysql == 'OFF':
        if os.access(file_name, os.F_OK):
            password = open(file_name, 'r')
            InstallCyberPanel.mysql_Root_password = password.readline()
            password.close()
        else:
            password = open(file_name, "w")
            password.writelines(InstallCyberPanel.mysql_Root_password)
            password.close()
    else:
        mysqlData = {'remotemysql': remotemysql, 'mysqlhost': mysqlhost, 'mysqldb': mysqldb, 'mysqluser': mysqluser,
                     'mysqlpassword': mysqlpassword, 'mysqlport': mysqlport,
                     'appdb': database_config['db_name'], 'appuser': database_config['db_user']}
        from json import dumps
        writeToFile = open(file_name, 'w')
        writeToFile.write(dumps(mysqlData))
        writeToFile.close()

        if install.preFlightsChecks.debug:
            # The file holds the remote administrative password; echoing it
            # would copy the credential into /root/install.log.
            print('Wrote remote MySQL connection details to %s '
                  '(host %s, port %s, user %s, password <set>)'
                  % (file_name, mysqlhost, mysqlport, mysqluser))
            time.sleep(10)

    try:
        command = 'chmod 640 %s' % (file_name)
        install_utils.call(command, distro, '[chmod]',
                                      '',
                                      1, 0, os.EX_OSERR)
        command = 'chown root:cyberpanel %s' % (file_name)
        install_utils.call(command, distro, '[chmod]',
                                      '',
                                      1, 0, os.EX_OSERR)
    except:
        pass

    # For RHEL-based systems (CentOS, AlmaLinux, Rocky, etc.), generate a separate password
    if distro in [centos, cent8, openeuler]:
        InstallCyberPanel.mysqlPassword = install_utils.generate_pass()
    else:
        # For Ubuntu/Debian, use the same password as root
        InstallCyberPanel.mysqlPassword = InstallCyberPanel.mysql_Root_password

    installer = InstallCyberPanel("/usr/local/lsws/", cwd, distro, ent, serial, port, ftp, dns, publicip, remotemysql,
                                  mysqlhost, mysqldb, mysqluser, mysqlpassword, mysqlport, appdb, appuser)

    logging.InstallLog.writeToFile('Installing LiteSpeed Web server,40')
    installer.installLiteSpeed()
    if ent == 0:
        installer.changePortTo80()
    logging.InstallLog.step('php')
    logging.InstallLog.writeToFile('Installing Optimized PHPs..,50')
    installer.installAllPHPVersions()
    if ent == 0:
        installer.fix_ols_configs()

    # Sieve filters the mail that Dovecot delivers. Without the mail server its
    # packages would install Dovecot on their own.
    if postfix is None or postfix == 'ON':
        logging.InstallLog.writeToFile('Installing Sieve for email filtering..,55')
        installer.installSieve()

    ## setupWebmail is called later, after Dovecot is installed (see install.py)

    logging.InstallLog.step('database')
    logging.InstallLog.writeToFile('Installing MySQL,60')
    installer.installMySQL(mysql)
    installer.changeMYSQLRootPassword()

    installer.startMariaDB()

    if remotemysql == 'OFF':
        if distro == ubuntu:
            installer.fixMariaDB()

    # Stop here if the database could not be prepared. Continuing produced an
    # installation that failed several steps later at `manage.py migrate`
    # against an application account that had never been created, with nothing
    # in the log about the administrative connection that actually failed.
    if mysqlUtilities.createDatabase(database_config["db_name"], database_config["db_user"],
                                     InstallCyberPanel.mysqlPassword,
                                     publicip, require_fresh=(appdb is not None)) != 1:
        logging.InstallLog.writeToFile(
            "[ERROR] Could not create the CyberPanel database or its "
            "application account. For a remote installation, check that the "
            "host, port, administrative user and password are correct and "
            "that this server is allowed to connect. Aborting.")
        os._exit(os.EX_SOFTWARE)

    logging.InstallLog.step('ftp', ftp is None or ftp == 'ON')
    if ftp is None:
        installer.installPureFTPD()
        installer.installPureFTPDConfigurations(mysql)
        installer.startPureFTPD()
    else:
        if ftp == 'ON':
            installer.installPureFTPD()
            installer.installPureFTPDConfigurations(mysql)
            installer.startPureFTPD()

    logging.InstallLog.step('dns', dns is None or dns == 'ON')
    if dns is None:
        installer.installPowerDNS()
        installer.installPowerDNSConfigurations(InstallCyberPanel.mysqlPassword, mysql)
        installer.startPowerDNS()
    else:
        if dns == 'ON':
            installer.installPowerDNS()
            installer.installPowerDNSConfigurations(InstallCyberPanel.mysqlPassword, mysql)
            installer.startPowerDNS()
