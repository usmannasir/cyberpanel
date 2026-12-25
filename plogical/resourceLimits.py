#!/usr/local/CyberCP/bin/python
"""
CyberPanel Resource Limits Manager
Handles resource limits using OpenLiteSpeed native cgroups v2 integration
"""

import os
import pwd
import re
import subprocess
import logging as log
import time
from pathlib import Path

# Django imports
import sys
sys.path.append('/usr/local/CyberCP')
import django
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "CyberCP.settings")
django.setup()

from plogical.CyberCPLogFileWriter import CyberCPLogFileWriter as logging


class ResourceLimitsManager:
    """
    Manages resource limits for websites using OpenLiteSpeed native cgroups v2 API
    This uses the lscgctl command to set per-user limits, which OLS enforces automatically
    """

    # Path to OLS cgroups control tool
    LSCGCTL_PATH = "/usr/local/lsws/lsns/bin/lscgctl"
    LSSETUP_PATH = "/usr/local/lsws/lsns/bin/lssetup"
    # Present on OpenLiteSpeed only; the same test the rest of the panel uses.
    OLS_BINARY_PATH = "/usr/local/lsws/bin/openlitespeed"
    OLS_CONF_PATH = "/usr/local/lsws/conf/httpd_config.conf"
    LSWS_CONF_PATH = "/usr/local/lsws/conf/httpd_config.xml"
    # Written by the web server once namespaces are allowed; lscgctl refuses to run without it.
    LSCNTR_PATH = "/usr/local/lsws/lsns/conf/lscntr.txt"

    # The web server reads "cgroups" as 0 = disabled, 1 = allowed but off for every
    # site that does not ask for it, 2 = on. Only 2 starts a site's processes inside
    # its account's slice, which is where the limits set below apply.
    CGROUPS_ON = 2
    # "namespace" uses the same three values. 1 isolates no site; 2 isolates every site.
    NAMESPACE_ALLOWED = 1

    # Where systemd keeps the limits set with "systemctl set-property".
    SYSTEMD_CONTROL_PATH = "/etc/systemd/system.control"
    MOUNTS_PATH = "/proc/mounts"

    # Swap an account may use on top of its memory limit. Without a swap limit the
    # kernel moves an account that passes its memory limit to swap instead of ending
    # its largest process. That swap traffic is held back by the account's own I/O
    # limit, so its processes stall for minutes and the whole server slows down.
    SWAP_LIMIT = "0"

    def __init__(self):
        """Initialize the resource limits manager"""
        self._initialized = False

    def _check_rhel8_cgroups_v2(self):
        """
        Check if RHEL 8 family needs manual cgroups v2 enablement

        RHEL 8, AlmaLinux 8, Rocky Linux 8, and CloudLinux 8 have cgroups v2
        backported to kernel 4.18 but it's disabled by default.

        Returns:
            bool: True if cgroups v2 is available or not RHEL 8, False if needs enablement
        """
        try:
            # Check if this is a RHEL 8 family system
            redhat_release_paths = ['/etc/redhat-release', '/etc/system-release']
            is_rhel8 = False
            os_name = "Unknown"

            for release_file in redhat_release_paths:
                if os.path.exists(release_file):
                    try:
                        with open(release_file, 'r') as f:
                            release_content = f.read().lower()
                            os_name = release_content.strip()

                            # Check for RHEL 8 family (RHEL, AlmaLinux, Rocky, CloudLinux, CentOS 8)
                            if ('release 8' in release_content or
                                'release 8.' in release_content):
                                if any(distro in release_content for distro in
                                      ['red hat', 'almalinux', 'rocky', 'cloudlinux', 'centos']):
                                    is_rhel8 = True
                                    break
                    except:
                        pass

            if not is_rhel8:
                # Not RHEL 8 family, no special handling needed
                return True

            # This is RHEL 8 family - check if cgroups v2 is actually enabled
            logging.writeToFile(f"Detected RHEL 8 family system: {os_name}")

            # Check if cgroups v2 is mounted (indicates it's enabled)
            try:
                result = subprocess.run(
                    ['mount'],
                    stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                    universal_newlines=True,
                    timeout=5
                )

                if 'cgroup2' in result.stdout:
                    logging.writeToFile("cgroups v2 is enabled on RHEL 8 family system")
                    return True
                else:
                    # cgroups v2 is not enabled - provide instructions
                    logging.writeToFile("=" * 80)
                    logging.writeToFile("RHEL 8 FAMILY: cgroups v2 MANUAL ENABLEMENT REQUIRED")
                    logging.writeToFile("=" * 80)
                    logging.writeToFile(f"System: {os_name}")
                    logging.writeToFile(f"Kernel: {os.uname().release}")
                    logging.writeToFile("")
                    logging.writeToFile("RHEL 8, AlmaLinux 8, Rocky Linux 8, and CloudLinux 8 have cgroups v2")
                    logging.writeToFile("backported but disabled by default. To enable, run these commands:")
                    logging.writeToFile("")
                    logging.writeToFile("1. Enable cgroups v2 in boot parameters:")
                    logging.writeToFile("   grubby --update-kernel=ALL --args='systemd.unified_cgroup_hierarchy=1'")
                    logging.writeToFile("")
                    logging.writeToFile("2. Reboot the system:")
                    logging.writeToFile("   reboot")
                    logging.writeToFile("")
                    logging.writeToFile("3. After reboot, verify cgroups v2 is enabled:")
                    logging.writeToFile("   mount | grep cgroup2")
                    logging.writeToFile("")
                    logging.writeToFile("4. Then create websites with resource limits")
                    logging.writeToFile("=" * 80)
                    return False

            except Exception as e:
                logging.writeToFile(f"Error checking cgroups v2 mount status: {str(e)}")
                return False

        except Exception as e:
            logging.writeToFile(f"Error checking RHEL 8 family status: {str(e)}")
            # If we can't detect, assume it's OK and let the normal checks proceed
            return True

    def _ensure_cgroups_enabled(self):
        """
        Ensure OpenLiteSpeed cgroups are enabled
        This performs automatic setup if needed

        Returns:
            bool: True if cgroups are enabled, False otherwise
        """
        if self._initialized:
            return True

        try:
            # Special check for RHEL 8 family systems
            if not self._check_rhel8_cgroups_v2():
                return False

            # Check kernel support first
            if not os.path.exists('/sys/fs/cgroup/cgroup.controllers'):
                logging.writeToFile("cgroups v2 not available on this system (requires kernel 5.2+)")
                logging.writeToFile("For RHEL 8 family, see instructions above to enable cgroups v2")
                return False

            if not os.path.exists(self.LSCGCTL_PATH) or not os.path.exists(self.LSSETUP_PATH):
                logging.writeToFile("LiteSpeed Containers tools (lscgctl, lssetup) not found, cannot set resource limits")
                return False

            if not os.path.exists(self.OLS_BINARY_PATH):
                # LiteSpeed Enterprise keeps its settings in httpd_config.xml. They are only read here.
                if not self._lsws_containers_ready():
                    return False
            elif not self._setup_ols_containers():
                return False

            self._initialized = True
            logging.writeToFile("OpenLiteSpeed cgroups support ready")
            return True

        except Exception as e:
            logging.writeToFile(f"Error ensuring cgroups enabled: {str(e)}")
            return False

    def _ols_setting(self, config, name):
        """
        Read the server-level cgroups or namespace setting from OpenLiteSpeed config text

        Returns:
            int or None: the value, None when the setting is absent
        """
        if name == 'cgroups':
            section = re.search(r'CGIRLimit\s*\{([^}]*)\}', config)
            if not section:
                return None
            match = re.search(r'^[ \t]*cgroups[ \t]+(\d+)[ \t]*$', section.group(1), re.MULTILINE)
        else:
            match = re.search(r'^namespace[ \t]+(\d+)[ \t]*$', config, re.MULTILINE)
        return int(match.group(1)) if match else None

    def _ols_config_with_limits_on(self, config):
        """
        Return OpenLiteSpeed config text with cgroups on and namespaces allowed

        A namespace setting of 1 or 2 is kept: 1 is all that is needed here, and 2 is
        an administrator's choice to isolate every site.

        Returns:
            str or None: the new text, None when there is no CGIRLimit section
        """
        section = re.search(r'CGIRLimit\s*\{[^}]*\}', config)
        if not section:
            return None

        old_section = section.group(0)
        line = '  cgroups                 %d' % self.CGROUPS_ON
        pattern = r'^[ \t]*cgroups[ \t]+\d+[ \t]*$'
        if re.search(pattern, old_section, re.MULTILINE):
            new_section = re.sub(pattern, line, old_section, flags=re.MULTILINE)
        else:
            body = old_section[:-1]
            if not body.endswith('\n'):
                body += '\n'
            new_section = body + line + '\n}'

        namespace = self._ols_setting(config, 'namespace')
        if namespace is None:
            new_section += '\nnamespace %d' % self.NAMESPACE_ALLOWED
        config = config.replace(old_section, new_section, 1)
        if namespace == 0:
            config = re.sub(r'^namespace[ \t]+0[ \t]*$', 'namespace %d' % self.NAMESPACE_ALLOWED,
                            config, count=1, flags=re.MULTILINE)
        return config

    def _setup_ols_containers(self):
        """
        Make OpenLiteSpeed start every site's processes inside its account's slice

        Needs cgroups on, namespaces allowed (no site is isolated by that), and the
        lscntr.txt file the server then writes, without which lscgctl refuses to run.

        Returns:
            bool: True if the server is set up, False otherwise
        """
        try:
            with open(self.OLS_CONF_PATH, 'r') as f:
                config = f.read()
        except OSError as e:
            logging.writeToFile(f"Cannot read OLS config {self.OLS_CONF_PATH}: {str(e)}")
            return False

        cgroups = self._ols_setting(config, 'cgroups')
        namespace = self._ols_setting(config, 'namespace')
        settings_ok = (cgroups == self.CGROUPS_ON
                       and namespace is not None and namespace >= self.NAMESPACE_ALLOWED)

        if settings_ok and os.path.exists(self.LSCNTR_PATH):
            return True

        if not settings_ok:
            new_config = self._ols_config_with_limits_on(config)
            if new_config is None:
                logging.writeToFile("CGIRLimit section not found in OLS config, cannot enable cgroups")
                return False

            logging.writeToFile(f"Enabling per-account limits in OpenLiteSpeed "
                                f"(cgroups was {cgroups}, namespace was {namespace})")
            try:
                backup_path = self.OLS_CONF_PATH + '.backup'
                with open(backup_path, 'w') as f:
                    f.write(config)
                os.chmod(backup_path, 0o600)
                with open(self.OLS_CONF_PATH, 'w') as f:
                    f.write(new_config)
            except OSError as e:
                logging.writeToFile(f"Cannot write OLS config {self.OLS_CONF_PATH}: {str(e)}")
                return False

        # lssetup turns on accounting and controller delegation. The settings above are
        # already what it asks for, so it neither edits the config nor restarts the server.
        # -n 1 -m 1: never isolate every site. -u: never replace the web server.
        try:
            result = subprocess.run(
                [self.LSSETUP_PATH, '-u', '-c', str(self.CGROUPS_ON),
                 '-n', str(self.NAMESPACE_ALLOWED), '-m', str(self.NAMESPACE_ALLOWED),
                 '-s', '/usr/local/lsws'],
                stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                universal_newlines=True,
                timeout=60
            )
            if result.returncode != 0:
                logging.writeToFile(f"lssetup reported: {result.stderr if result.stderr else result.stdout}")
        except (OSError, subprocess.SubprocessError) as e:
            logging.writeToFile(f"lssetup could not be run: {str(e)}")

        # The same restart the panel uses everywhere for OpenLiteSpeed: it keeps the
        # web server inside its own service.
        try:
            result = subprocess.run(
                ['systemctl', 'restart', 'lsws'],
                stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                universal_newlines=True,
                timeout=60
            )
        except (OSError, subprocess.SubprocessError) as e:
            logging.writeToFile(f"Failed to restart OpenLiteSpeed: {str(e)}")
            return False
        if result.returncode != 0:
            logging.writeToFile(f"Failed to restart OpenLiteSpeed: {result.stderr}")
            return False

        # The server writes lscntr.txt with its first status report after the restart.
        for _ in range(30):
            if os.path.exists(self.LSCNTR_PATH):
                # PHP that was already running stays outside its account's slice, and
                # so outside its limits, until it is started again. The web server
                # starts it again on the next request, as with "Restart PHP".
                try:
                    subprocess.run(['pkill', '-x', 'lsphp'],
                                   stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=20)
                except (OSError, subprocess.SubprocessError) as e:
                    logging.writeToFile(f"Running PHP was not restarted: {str(e)}")
                logging.writeToFile("OpenLiteSpeed is set up for per-account limits")
                return True
            time.sleep(1)

        logging.writeToFile(f"OpenLiteSpeed did not write {self.LSCNTR_PATH}; resource limits cannot be set")
        return False

    def _lsws_containers_ready(self):
        """
        Check that LiteSpeed Enterprise starts sites inside their account's slice

        Returns:
            bool: True if cgroups are on and lscgctl can run, False otherwise
        """
        try:
            with open(self.LSWS_CONF_PATH, 'r') as f:
                config = f.read()
        except OSError as e:
            logging.writeToFile(f"Cannot read LiteSpeed config {self.LSWS_CONF_PATH}: {str(e)}")
            return False

        match = re.search(r'<cgroups>\s*(\d+)\s*</cgroups>', config)
        cgroups = int(match.group(1)) if match else None
        if cgroups == self.CGROUPS_ON and os.path.exists(self.LSCNTR_PATH):
            return True

        logging.writeToFile(f"LiteSpeed Enterprise is not set up for per-account limits "
                            f"(cgroups is {cgroups} in {self.LSWS_CONF_PATH}). "
                            f"Set it up with {self.LSSETUP_PATH}.")
        return False

    def _write_limit_stalls_server(self):
        """
        Tell whether an account's write limit can hold up every other account here

        On kernels older than 5 (the 4.18 kernel of AlmaLinux 8 and its relatives),
        an account held back by its write limit keeps an ext3/ext4 journal waiting,
        and with it every other program that saves a file safely (database commits,
        mail delivery, package updates). Measured on kernel 4.18 with ext4: a 4 KB
        safe save took 5 to 18 seconds beside one such account, 0.01 seconds with
        no write limit. XFS on 4.18 and ext4 on kernels 5.14, 5.15 and 6.8 stayed
        under 0.7 seconds, so the write limit is kept there.

        Returns:
            bool: True if write limits must not be used on this server
        """
        try:
            if int(os.uname().release.split('.')[0]) >= 5:
                return False
            with open(self.MOUNTS_PATH, 'r') as f:
                return any(len(fields) > 2 and fields[2] in ('ext3', 'ext4')
                           for fields in (line.split() for line in f))
        except (OSError, ValueError, IndexError):
            return False

    def _lift_write_limits(self, username):
        """
        Remove the write limits lscgctl set on a Linux user's systemd slice

        lscgctl --io sets one figure for reading and for writing. The read limit stays.

        Returns:
            bool: True if no write limit is left, False otherwise
        """
        try:
            uid = pwd.getpwnam(username).pw_uid
        except KeyError:
            logging.writeToFile(f"Cannot lift write limits: Linux user {username} does not exist")
            return False

        unit = f'user-{uid}.slice'
        settings = []
        for name in ('50-IOWriteBandwidthMax.conf', '50-IOWriteIOPSMax.conf'):
            try:
                with open(os.path.join(self.SYSTEMD_CONTROL_PATH, unit + '.d', name), 'r') as f:
                    content = f.read()
            except (OSError, UnicodeDecodeError):
                continue
            for prop, device, value in re.findall(
                    r'^(IOWrite(?:Bandwidth|IOPS)Max)=(\S+)[ \t]+(\S+)[ \t]*$', content, re.MULTILINE):
                setting = f'{prop}={device} infinity'
                if value != 'infinity' and setting not in settings:
                    settings.append(setting)

        if not settings:
            return True

        try:
            result = subprocess.run(
                ['systemctl', 'set-property', unit] + settings,
                stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                universal_newlines=True,
                timeout=20
            )
        except (OSError, subprocess.SubprocessError) as e:
            logging.writeToFile(f"Error lifting write limits for {username}: {str(e)}")
            return False
        if result.returncode != 0:
            logging.writeToFile(f"Failed to lift write limits for {username}: "
                                f"{result.stderr if result.stderr else result.stdout}")
            return False
        return True

    def _set_swap_limit(self, username, value):
        """
        Set the swap limit of a Linux user's systemd slice (lscgctl has no option for it)

        Args:
            username (str): Linux username
            value (str): "0", a size such as "256M", or "infinity" for no limit

        Returns:
            bool: True if successful, False otherwise
        """
        try:
            uid = pwd.getpwnam(username).pw_uid
        except KeyError:
            logging.writeToFile(f"Cannot set swap limit: Linux user {username} does not exist")
            return False

        try:
            # The same systemd user slice that lscgctl writes the other limits to.
            cmd = ['systemctl', 'set-property', f'user-{uid}.slice', f'MemorySwapMax={value}']

            result = subprocess.run(
                cmd,
                stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                universal_newlines=True,
                timeout=10
            )

            if result.returncode == 0:
                return True

            error_msg = result.stderr if result.stderr else result.stdout
            logging.writeToFile(f"Failed to set swap limit for {username}: {error_msg}")
            return False

        except subprocess.TimeoutExpired:
            logging.writeToFile(f"Timeout setting swap limit for {username}")
            return False
        except Exception as e:
            logging.writeToFile(f"Error setting swap limit for {username}: {str(e)}")
            return False

    def set_user_limits(self, username, package):
        """
        Set resource limits for a Linux user using OpenLiteSpeed lscgctl

        Args:
            username (str): Linux username (e.g., website owner)
            package (Package): Package model instance with resource limits

        Returns:
            bool: True if successful, False otherwise
        """
        # Skip if limits not enforced
        if not package.enforceDiskLimits:
            logging.writeToFile(f"Resource limits not enforced for {username} (enforceDiskLimits=0)")
            return True

        # Ensure cgroups are enabled (auto-setup if needed)
        if not self._ensure_cgroups_enabled():
            logging.writeToFile(f"cgroups not available, skipping resource limits for {username}")
            return False

        try:
            # Convert package limits to lscgctl format
            # CPU: convert cores to percentage (1 core = 100%, 2 cores = 200%, etc.)
            cpu_percent = package.cpuCores * 100

            # Memory: convert MB to format with M suffix
            memory_limit = f"{package.memoryLimitMB}M"

            # Tasks: use procHardLimit as max tasks
            max_tasks = package.procHardLimit

            # I/O: convert MB/s to bytes/s (lscgctl expects bytes/sec)
            io_limit_bytes = package.ioLimitMBPS * 1024 * 1024

            # Build lscgctl command
            # Format: lscgctl set username --cpu 100 --mem 1024M --io 10485760 --tasks 500
            cmd = [
                self.LSCGCTL_PATH,
                'set',
                username,
                '--cpu', str(cpu_percent),
                '--mem', memory_limit,
                '--io', str(io_limit_bytes),
                '--tasks', str(max_tasks)
            ]

            # --io sets the same figure for reading and for writing; the write limit
            # is lifted again below on servers where it would stall other accounts.

            logging.writeToFile(f"Setting limits for user {username}: CPU={cpu_percent}%, MEM={memory_limit}, I/O={package.ioLimitMBPS}MB/s, TASKS={max_tasks}")

            result = subprocess.run(
                cmd,
                stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                universal_newlines=True,
                timeout=10
            )

            if result.returncode == 0:
                # A memory limit without a swap limit lets the account stall the server.
                if not self._set_swap_limit(username, self.SWAP_LIMIT):
                    logging.writeToFile(f"Resource limits set for {username}, but its swap limit could not be set")
                    return False

                if self._write_limit_stalls_server() and not self._lift_write_limits(username):
                    logging.writeToFile(f"Resource limits set for {username}, but its write limit could not be lifted")
                    return False

                logging.writeToFile(f"Successfully set resource limits for {username}")
                return True
            else:
                error_msg = result.stderr if result.stderr else result.stdout
                logging.writeToFile(f"Failed to set limits for {username}: {error_msg}")
                return False

        except subprocess.TimeoutExpired:
            logging.writeToFile(f"Timeout setting resource limits for {username}")
            return False
        except Exception as e:
            logging.writeToFile(f"Error setting resource limits for {username}: {str(e)}")
            return False

    def remove_user_limits(self, username):
        """
        Remove resource limits for a Linux user

        Args:
            username (str): Linux username

        Returns:
            bool: True if successful, False otherwise
        """
        if not os.path.exists(self.LSCGCTL_PATH):
            logging.writeToFile(f"lscgctl not available, skipping limit removal for {username}")
            return False

        try:
            # lscgctl does not know the swap limit, so lift it here (best effort).
            self._set_swap_limit(username, 'infinity')

            # Reset this user's limits while its Unix account still exists.
            cmd = [self.LSCGCTL_PATH, 'reset-user', username]

            logging.writeToFile(f"Removing resource limits for user {username}")

            result = subprocess.run(
                cmd,
                stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                universal_newlines=True,
                timeout=10
            )

            if result.returncode == 0:
                logging.writeToFile(f"Successfully removed resource limits for {username}")
                return True
            else:
                error_msg = result.stderr if result.stderr else result.stdout
                # Cleanup is best effort, but callers must be able to detect failure.
                logging.writeToFile(f"Note: Could not remove limits for {username}: {error_msg}")
                return False

        except subprocess.TimeoutExpired:
            logging.writeToFile(f"Timeout removing resource limits for {username}")
            return False
        except Exception as e:
            logging.writeToFile(f"Error removing resource limits for {username}: {str(e)}")
            return False

    def get_user_limits(self, username):
        """
        Get current resource limits for a Linux user

        Args:
            username (str): Linux username

        Returns:
            dict: Current limits or None
        """
        if not os.path.exists(self.LSCGCTL_PATH):
            return None

        try:
            # Use lscgctl to get limits
            # Format: lscgctl get username
            cmd = [self.LSCGCTL_PATH, 'get', username]

            result = subprocess.run(
                cmd,
                stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                universal_newlines=True,
                timeout=10
            )

            if result.returncode == 0:
                # Parse the output (format may vary)
                return {'output': result.stdout.strip()}
            else:
                return None

        except Exception as e:
            logging.writeToFile(f"Error getting resource limits for {username}: {str(e)}")
            return None

    def set_inode_limit(self, domain, username, inode_limit):
        """
        Set inode (file count) limit for a website using filesystem quotas

        Args:
            domain (str): Website domain name
            username (str): System username for the website
            inode_limit (int): Maximum number of files/directories

        Returns:
            bool: True if successful, False otherwise
        """
        try:
            # Check if quota tools are available
            result = subprocess.run(
                ['which', 'setquota'],
                stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                timeout=5
            )
            if result.returncode != 0:
                logging.writeToFile("setquota command not found, skipping inode limit")
                return False

            # Set inode quota using setquota
            # Format: setquota -u username 0 0 soft_inode hard_inode /
            result = subprocess.run(
                ['setquota', '-u', username, '0', '0',
                 str(inode_limit), str(inode_limit), '/'],
                check=True,
                stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                timeout=10
            )
            logging.writeToFile(f"Set inode limit for {domain} ({username}): {inode_limit}")
            return True
        except subprocess.TimeoutExpired:
            logging.writeToFile(f"Timeout setting inode limit for {domain}")
            return False
        except subprocess.CalledProcessError as e:
            logging.writeToFile(f"Failed to set inode limit: {e.stderr.decode() if e.stderr else str(e)}")
            return False
        except Exception as e:
            logging.writeToFile(f"Failed to set inode limit: {str(e)}")
            return False


    def check_cgroup_support(self):
        """
        Check if OpenLiteSpeed cgroups v2 support is available

        Returns:
            dict: Support status for various features
        """
        support = {
            'cgroups_v2': False,
            'lscgctl_available': False,
            'memory_controller': False,
            'cpu_controller': False,
            'io_controller': False,
            'quota_tools': False,
            'rhel8_family': False,
            'rhel8_needs_enablement': False,
            'os_name': 'Unknown'
        }

        try:
            # Check for RHEL 8 family
            redhat_release_paths = ['/etc/redhat-release', '/etc/system-release']
            for release_file in redhat_release_paths:
                if os.path.exists(release_file):
                    try:
                        with open(release_file, 'r') as f:
                            release_content = f.read()
                            support['os_name'] = release_content.strip()

                            # Check for RHEL 8 family
                            if ('release 8' in release_content.lower() or
                                'release 8.' in release_content.lower()):
                                if any(distro in release_content.lower() for distro in
                                      ['red hat', 'almalinux', 'rocky', 'cloudlinux', 'centos']):
                                    support['rhel8_family'] = True

                                    # Check if cgroups v2 is actually mounted
                                    result = subprocess.run(['mount'], stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                                          universal_newlines=True, timeout=5)
                                    if 'cgroup2' not in result.stdout:
                                        support['rhel8_needs_enablement'] = True
                                    break
                    except:
                        pass

            # Check cgroups v2
            if os.path.exists('/sys/fs/cgroup/cgroup.controllers'):
                support['cgroups_v2'] = True

                # Check controllers
                with open('/sys/fs/cgroup/cgroup.controllers', 'r') as f:
                    controllers = f.read().strip().split()
                    support['memory_controller'] = 'memory' in controllers
                    support['cpu_controller'] = 'cpu' in controllers
                    support['io_controller'] = 'io' in controllers

            # Check lscgctl tool
            support['lscgctl_available'] = os.path.exists(self.LSCGCTL_PATH)

            # Check quota tools
            result = subprocess.run(['which', 'setquota'], stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=5)
            support['quota_tools'] = result.returncode == 0

        except Exception as e:
            logging.writeToFile(f"Error checking cgroup support: {str(e)}")

        return support


# Singleton instance
resource_manager = ResourceLimitsManager()
