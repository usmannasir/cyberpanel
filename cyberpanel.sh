#!/bin/bash

#set -e -o pipefail
#set -x
#set -u

# Logging setup
LOG_DIR="/var/log/cyberpanel"
LOG_FILE="$LOG_DIR/cyberpanel_install_$(date +%Y%m%d_%H%M%S).log"
DEBUG_LOG_FILE="$LOG_DIR/cyberpanel_install_debug_$(date +%Y%m%d_%H%M%S).log"

# Create log directory if it doesn't exist
mkdir -p "$LOG_DIR" 2>/dev/null || {
    # If /var/log/cyberpanel cannot be created, use /tmp
    LOG_DIR="/tmp/cyberpanel_logs"
    mkdir -p "$LOG_DIR"
    LOG_FILE="$LOG_DIR/cyberpanel_install_$(date +%Y%m%d_%H%M%S).log"
    DEBUG_LOG_FILE="$LOG_DIR/cyberpanel_install_debug_$(date +%Y%m%d_%H%M%S).log"
}

# Logging functions
log_info() {
    local message="$1"
    local timestamp=$(date '+%Y-%m-%d %H:%M:%S')
    echo "[$timestamp] [INFO] $message" | tee -a "$LOG_FILE"
}

log_error() {
    local message="$1"
    local timestamp=$(date '+%Y-%m-%d %H:%M:%S')
    echo "[$timestamp] [ERROR] $message" | tee -a "$LOG_FILE" >&2
}

log_warning() {
    local message="$1"
    local timestamp=$(date '+%Y-%m-%d %H:%M:%S')
    echo "[$timestamp] [WARNING] $message" | tee -a "$LOG_FILE"
}

log_debug() {
    local message="$1"
    local timestamp=$(date '+%Y-%m-%d %H:%M:%S')
    echo "[$timestamp] [DEBUG] $message" >> "$DEBUG_LOG_FILE"
}

log_command() {
    local command="$1"
    local timestamp=$(date '+%Y-%m-%d %H:%M:%S')
    echo "[$timestamp] [COMMAND] Executing: $command" >> "$DEBUG_LOG_FILE"

    # Execute command and capture output
    local output
    local exit_code
    output=$($command 2>&1)
    exit_code=$?

    if [ $exit_code -eq 0 ]; then
        echo "[$timestamp] [COMMAND] Success: $command" >> "$DEBUG_LOG_FILE"
        [ -n "$output" ] && echo "[$timestamp] [OUTPUT] $output" >> "$DEBUG_LOG_FILE"
    else
        echo "[$timestamp] [COMMAND] Failed (exit code: $exit_code): $command" >> "$DEBUG_LOG_FILE"
        [ -n "$output" ] && echo "[$timestamp] [ERROR OUTPUT] $output" >> "$DEBUG_LOG_FILE"
    fi

    return $exit_code
}

log_function_start() {
    local function_name="$1"
    local timestamp=$(date '+%Y-%m-%d %H:%M:%S')
    echo "[$timestamp] [FUNCTION] Starting: $function_name" | tee -a "$LOG_FILE"
    echo "[$timestamp] [FUNCTION] Starting: $function_name with args: ${@:2}" >> "$DEBUG_LOG_FILE"
}

log_function_end() {
    local function_name="$1"
    local exit_code="${2:-0}"
    local timestamp=$(date '+%Y-%m-%d %H:%M:%S')
    if [ $exit_code -eq 0 ]; then
        echo "[$timestamp] [FUNCTION] Completed: $function_name" >> "$DEBUG_LOG_FILE"
    else
        echo "[$timestamp] [FUNCTION] Failed: $function_name (exit code: $exit_code)" | tee -a "$LOG_FILE"
    fi
}

# Installation status events
#
# A program that follows an installation (the install page on cyberpanel.net)
# reads this file instead of guessing from the terminal output. One line is
# appended per change:
#
#   <unix seconds> <run id> <step> <state> [<code>]
#
# A run starts with "install started <version>" and ends with "install complete"
# or "install failed <reason>". "panel ready" is added once the panel answers on
# its port. The steps, in order:
#
#   preflight repositories system_update python_env download_panel web_server
#   php database ftp dns email panel finishing hostname_ssl ready
#
# Their states are running, done, skipped, warning and failed. The Python
# installer closes "web_server" and adds the lines from "php" to "panel" to
# the same file (install/install_events.py). Only printf and tools that every
# minimal system has are used here: nothing else exists when the first lines
# are written.
Install_Events_File="/var/log/cyberpanel/install_events.log"
Install_Run_Active="No"
Install_Run_ID=""
Install_Fail_Code=""
# The step the script itself started last. The events file says more (it also
# has the steps of the Python installer) and is asked first; this is what is
# known when that file cannot be used.
Install_Current_Step=""
# "Yes" from the moment the panel is being installed. From then on the panel's
# service (lscpd) on this server is this run's to stop; before that a run that
# fails must not touch the service of a panel that is already there.
Panel_Installing="No"
# "Yes" once the panel's administrator was found to have the password of this
# installation. Only then is the panel's service enabled and started.
Panel_Password_Confirmed="No"
# "Yes" once the person installing was told why the panel is not running.
Panel_Held_Told="No"
# "Yes" once Start_Panel has enabled and started the panel's service.
Panel_Started="No"

Install_Event() {
# Install_Event <step> <state> [<code>]
[[ -n "$Install_Run_ID" ]] || return 0
{ printf '%s %s %s %s%s\n' "$(date +%s)" "$Install_Run_ID" "$1" "$2" "${3:+ $3}" >> "$Install_Events_File"; } 2>/dev/null
return 0
}

Install_Open_Step() {
# Prints the step of this run that is running, if there is one. Fails when the
# events file has nothing of this run, which is when it cannot be written.
[[ -n "$Install_Run_ID" ]] || return 1
awk -v run="$Install_Run_ID" '
  $2 == run { known = 1 }
  $2 == run && $4 == "running" { open = $3; next }
  $2 == run && $3 == open { open = "" }
  END { if (open != "") print open; exit (known ? 0 : 1) }
' "$Install_Events_File" 2>/dev/null
}

Install_Running_Step() {
# The step that is running: what the events file says, or, when the file
# cannot be used, the step this script started last.
Install_Open_Step || echo "$Install_Current_Step"
}

Install_Step() {
# Install_Step <step>: the step that was running is done, this one starts.
local open
open=$(Install_Open_Step)
if [[ -n "$open" ]]; then
  Install_Event "$open" done
fi
Install_Event "$1" running
Install_Current_Step="$1"
}

Install_Run_Start() {
# Install_Run_Start <version>: names this run and writes its first lines.
local run_id
run_id=$( { tr -d '-' < /proc/sys/kernel/random/uuid; } 2>/dev/null )
if [[ ! "$run_id" =~ ^[0-9a-f]{32}$ ]]; then
  run_id=$(head -c 16 /dev/urandom | od -An -tx1 | tr -d ' \n')
fi
Install_Run_Active="Yes"
if [[ "$run_id" =~ ^[0-9a-f]{32}$ ]]; then
  { ( umask 077; : >> "$Install_Events_File" ) && chmod 600 "$Install_Events_File"; } 2>/dev/null
  Install_Run_ID="$run_id"
  # install.py writes its steps under the same name.
  export CP_INSTALL_RUN_ID="$run_id"
fi
Install_Event install started "$1"
Install_Event preflight running
Install_Current_Step="preflight"
}

Install_Default_Reason() {
# The reason recorded when a step fails without naming one.
case "$1" in
  repositories|system_update) echo "package_manager" ;;
  python_env) echo "python_env" ;;
  download_panel) echo "download_failed" ;;
  web_server|php|database|ftp|dns|email|panel|finishing|hostname_ssl|ready) echo "panel_setup" ;;
  *) echo "internal" ;;
esac
}

Fail_Install() {
# Fail_Install [<reason> [<exit status>]]
# Stops the installation as failed. Without a reason, the step that was
# running decides it (Install_Default_Reason).
Install_Fail_Code="${1:-}"
exit "${2:-1}"
}

Leave_Install() {
# The person at the keyboard chose not to install. That is not an error.
Install_Fail_Code="cancelled"
exit 0
}

Install_On_Exit() {
# Runs whenever the script ends. A run that was started and did not reach
# "install complete" is recorded as failed and never ends with status 0,
# whatever the line that ended it looked like. Once this has begun, a signal
# no longer ends the script: a run that is being closed is closed, with the
# reason it ended for. What is done here is bounded (the panel is asked for
# 30 seconds at most).
local status=$? step reason panel_complete="No"
trap '' HUP INT TERM
if [[ "$Install_Run_Active" != "Yes" ]]; then
  return
fi
Install_Run_Active="No"
if [[ "$Panel_Installing" = "Yes" && "$Panel_Password_Confirmed" != "Yes" ]]; then
  # However the run ended: a panel whose administrator is not confirmed is
  # not left running and does not come up at the next boot.
  Hold_Panel
  if [[ "$Panel_Held_Told" != "Yes" ]]; then
    echo -e "\nThe panel is stopped and will not start by itself: the installation ended before the panel's administrator had a confirmed password.\n"
  fi
elif [[ "$Panel_Installing" = "Yes" && "$Panel_Started" != "Yes" ]]; then
  # The password was confirmed and the run ended before Start_Panel: the
  # panel is still as Hold_Panel left it when install.py had returned. It is
  # left so, a run that failed starts nothing, but the person installing is
  # told that the panel can be started and how.
  echo -e "\nThe panel is stopped and is not started when the server boots, because the installation ended before the panel was started."
  echo "Its administrator has the password of this installation. These two commands start the panel:"
  echo "systemctl enable lscpd"
  echo -e "systemctl start lscpd\n"
fi
step=$(Install_Running_Step)
reason="${Install_Fail_Code:-$(Install_Default_Reason "$step")}"
if [[ "$step" = "hostname_ssl" && "$Panel_Password_Confirmed" = "Yes" ]]; then
  # The panel was complete before this step, whatever became of the step,
  # and its administrator has the password of this installation.
  panel_complete="Yes"
fi
if [[ "$panel_complete" = "Yes" && "${Hostname_SSL_Result:-}" = "certificate_failed" ]]; then
  # The panel is installed and its website for the hostname exists; only the
  # certificate is missing. The exit status stays what it was, and the person
  # installing is told how to reach the panel.
  reason="hostname_ssl"
  echo -e "\nCyberPanel is installed, but a certificate for the hostname of this server could not be issued."
  echo "Visit: https://$Server_IP:8090"
  Panel_Account_Lines
  echo -e "The certificate can be issued later in the panel under SSL > Hostname SSL.\n"
  Install_Event hostname_ssl warning "$reason"
elif [[ -n "$step" ]]; then
  Install_Event "$step" failed "$reason"
fi
if [[ "$panel_complete" = "Yes" ]] && Panel_Answers 30; then
  Install_Event panel ready
fi
Install_Event install failed "$reason"
if [[ "$status" -eq 0 && "$reason" != "cancelled" ]]; then
  status=1
fi
exit "$status"
}
trap Install_On_Exit EXIT

Install_On_Signal() {
# Install_On_Signal <signal>: the run is ended from outside, by Ctrl-C, a
# closed terminal or a kill. Whatever step it was in, it is recorded as
# interrupted; nothing is said about a certificate and the panel is not
# asked. A panel whose administrator is not confirmed is held, as at any other
# end. The script then ends by the same signal, so that whoever started it
# sees the signal and not a status of the script's own.
local step
if [[ "$Install_Run_Active" = "Yes" ]]; then
  Install_Run_Active="No"
  if [[ "$Panel_Installing" = "Yes" && "$Panel_Password_Confirmed" != "Yes" ]]; then
    Hold_Panel
  fi
  step=$(Install_Running_Step)
  if [[ -n "$step" ]]; then
    Install_Event "$step" failed interrupted
  fi
  Install_Event install failed interrupted
fi
trap - EXIT "$1"
kill -s "$1" "$$"
# Only reached when the signal cannot end the script.
case "$1" in
  HUP) exit 129 ;;
  INT) exit 130 ;;
  *) exit 143 ;;
esac
}
trap 'Install_On_Signal HUP' HUP
trap 'Install_On_Signal INT' INT
trap 'Install_On_Signal TERM' TERM

# Initialize logging
log_info "CyberPanel installation started"
log_info "Log file: $LOG_FILE"
log_info "Debug log file: $DEBUG_LOG_FILE"

#CyberPanel installer script for CentOS 7, CentOS 8, CloudLinux 7, AlmaLinux 8, AlmaLinux 9, AlmaLinux 10, RockyLinux 8, Ubuntu 18.04, Ubuntu 20.04, Ubuntu 20.10, Ubuntu 22.04, Ubuntu 24.04, Ubuntu 24.04.3, Ubuntu 26.04, openEuler 20.03 and openEuler 22.03
#For whoever may edit this script, please follow:
#Please use Pre_Install_xxx() and Post_Install_xxx() if you want to something respectively before or after the panel installation
#and update below accordingly
#Please use variable/functions name as MySomething or My_Something, and please try not to use too-short abbreviation :)
#Please use On/Off,  True/False, Yes/No.

#workflow:
#Set_Default_Variables() --->  set some default variable for later use
#Check_Root()  ---> check for root
#Check_Server_IP()  ---> check for server IP and geolocation at country level
#Check_OS() ---> check system , support on CentOS 7/8, RockyLinux 8, AlmaLinux 8/9/10, Ubuntu 18/20/22/24, openEuler 20.03/22.03 and CloudLinux 7, 8 is untested.
#Check_Virtualization()  ---> check for virtualizaon , #LXC not supported# , some edit needed on OVZ
#Check_Panel() --->  check to make sure no other panel is installed
#Check_Process() ---> check no other process like Apache is running
#Check_Provider() ---> check the provider, certain provider like Alibaba or Tencent Cloud may need some special change
#Check_Argument() ---> parse argument and go to Argument_Mode() or Interactive_Mode() respectively
#Pre_Install_Setup_Repository() ---> setup/install repositories for CentOS and openEuler system.
#go to Pre_Install_Setup_CN_Repository() if server is within China.
#Pre_Install_Setup_Git_URL() --->  form up github URL , use Gitee for servers within China.
#Pre_Install_Required_Components() --->  update the system and install required softwares
#Pre_Install_Python_Environment() --->  create the virtual environment the installer runs in
#Pre_Install_Get_Panel_Source() --->  git clone the panel
#Pre_Install_System_Tweak() ---> set up SWAP and apply some system tweak depends on providers
#Main_Installation() --->  change some code within python files for CN servers and start to install
#Post_Install_Addon_Memcached() ---> Install Memcached extension and process
#Post_Install_Addon_Redis() ---> Install Redis extension and process
#Post_Install_Required_Components() --->  install some required softwares.
#Post_Install_PHP_Session_Setup() --->  set up PHP session
#Post_Install_PHP_TimezoneDB() ---> set up PHP timezoneDB
#Post_Install_Regenerate_Cert() ---> regenerate cert for :7080 and :8090 to avoid Chrome on macOS blocking.
#Post_Install_Regenerate_Webadmin_Console_Passwd() ---> regenerate the webadmin console password
#Post_Install_Setup_Watchdog() ---> set up watchdog script for webserver and MariaDB.
#Post_Install_Setup_Utility() --->  set up utility script for some handy features
#Post_Install_Fix_Firewalld_Boot_Order() ---> keep firewalld out of the boot path of cloud-init's network stage (runs right after Hold_Panel).
#Post_Install_Tweak() --->  some patches/fixes on certain systems
#Post_Install_Display_Final_Info() ---> display installation successful information.
#Check_Boot_Order() ---> called from Post_Install_Display_Final_Info: warn before reboot if the boot order can leave the server without network.


Sudo_Test=$(set)
#for SUDO check

Set_Default_Variables() {
log_function_start "Set_Default_Variables"

echo -e "Fetching latest data from CyberPanel server...\n"
echo -e "This may take few seconds..."
log_info "Fetching latest data from CyberPanel server"

Silent="Off"
Server_Edition="OLS"
Admin_Pass="1234567"

Memcached="Off"
Redis="Off"

Postfix_Switch="On"
PowerDNS_Switch="On"
PureFTPd_Switch="On"
Minimal_Install="Off"
Minimal_Components=()

Server_IP=""
Server_Country="Unknow"
Server_OS=""
Server_OS_Version=""
Server_Provider='Undefined'
# Interpreter the CyberPanel/CyberCP virtualenvs are built on. Setup_Python_Runtime
# overrides this to python3.12 on Ubuntu 26.04; every other OS keeps the default.
CyberPanel_Python="/usr/bin/python3"

Watchdog="On"
Redis_Hosting="No"

parse_panel_version() {
  local version_data="$1"
  Panel_Version=$(printf '%s' "$version_data" | sed -n 's/.*"version"[[:space:]]*:[[:space:]]*"\([0-9][0-9.]*\)".*/\1/p')
  Panel_Build=$(printf '%s' "$version_data" | sed -n 's/.*"build"[[:space:]]*:[[:space:]]*"\{0,1\}\([0-9][0-9]*\)"\{0,1\}.*/\1/p')
  [[ "$Panel_Version" =~ ^[0-9]+\.[0-9]+$ && "$Panel_Build" =~ ^[0-9]+$ ]]
}

Temp_Value=$(curl --silent --max-time 30 -4 https://cyberpanel.net/version.txt)
if parse_panel_version "$Temp_Value"; then
  Branch_Name="v${Panel_Version}.${Panel_Build}"
  echo -e  "\nBranch name fetched...$Branch_Name"
  log_info "Branch name fetched: $Branch_Name"
  Install_Run_Start "${Panel_Version}.${Panel_Build}"
else
  Install_Run_Start "unknown"
  echo -e "\nUnable to fetch Branch name..."
  echo -e "\nPlease try again in few moments, if this error still happens, please contact support"
  log_error "Unable to fetch branch name from version.txt"
  log_function_end "Set_Default_Variables" 1
  Fail_Install download_failed
fi

Base_Number="1.9.3"

Total_RAM=$(free -m | awk '/Mem:/ { print $2 }')

Remote_MySQL="Off"

Final_Flags=()

Git_User=""
Git_Content_URL=""
Git_Clone_URL=""

LSWS_Latest_URL="https://cyberpanel.sh/update.litespeedtech.com/ws/latest.php"
LSWS_Tmp=$(curl --silent --max-time 30 -4 "$LSWS_Latest_URL")
LSWS_Stable_Line=$(echo "$LSWS_Tmp" | grep "LSWS_STABLE")
LSWS_Stable_Version=$(expr "$LSWS_Stable_Line" : '.*LSWS_STABLE=\(.*\) BUILD .*')
#grab the LSWS latest stable version.

Enterprise_Flag=""
License_Key=""
Debug_Log2 "Starting installation..,1"

log_debug "Default variables set - Server Edition: $Server_Edition, Total RAM: $Total_RAM MB"
log_function_end "Set_Default_Variables"
}

# Helper Functions for Package Management
install_package() {
    local package_spec="$1"
    local -a packages
    read -r -a packages <<<"$package_spec"
    case "$Server_OS" in
        "CentOS"|"openEuler")
            if [[ "$Server_OS_Version" -ge 8 ]]; then
                dnf install -y "${packages[@]}"
            else
                yum install -y "${packages[@]}"
            fi
            ;;
        "Ubuntu")
            DEBIAN_FRONTEND=noninteractive apt install -y "${packages[@]}"
            ;;
    esac
}

# Helper Function for Service Management
manage_service() {
    local service="$1"
    local action="$2"
    systemctl "$action" "$service"
}

# Helper Function for Development Tools Installation
install_dev_tools() {
    case "$Server_OS" in
        "CentOS"|"openEuler")
            yum groupinstall "Development Tools" -y
            yum install autoconf automake zlib-devel openssl-devel expat-devel pcre-devel libmemcached-devel cyrus-sasl* -y
            ;;
        "Ubuntu")
            DEBIAN_FRONTEND=noninteractive apt install build-essential zlib1g-dev libexpat1-dev openssl libssl-dev libsasl2-dev libpcre3-dev git -y
            ;;
    esac
}

# The LiteSpeed PHP versions that are installed: an lsphpNN folder with its
# php program, printed as NN. A folder alone is not a version: extension
# packages make one without PHP itself.
installed_lsphp_versions() {
    local lsws_root="${LSWS_ROOT:-/usr/local/lsws}"
    local php_dir
    for php_dir in "$lsws_root"/lsphp[0-9][0-9] ; do
        [[ -x "$php_dir/bin/php" ]] && printf '%s\n' "${php_dir##*/lsphp}"
    done
    return 0
}

# Helper Function for PHP Package Installation
install_php_packages() {
    local php_extension="$1"
    case "$Server_OS" in
        "CentOS"|"openEuler")
            install_package "lsphp??-${php_extension} lsphp??-pecl-${php_extension}"
            ;;
        "Ubuntu")
            install_package "lsphp*-${php_extension}"
            ;;
    esac
}

# Helper Function for configuring memcached
configure_memcached() {
    if [[ "$Server_OS" = "CentOS" ]] || [[ "$Server_OS" = "openEuler" ]]; then
        sed -i 's|OPTIONS=""|OPTIONS="-l 127.0.0.1 -U 0"|g' /etc/sysconfig/memcached
    fi
}

# Helper Function for EPEL repository setup
setup_epel_repo() {
    case "$Server_OS_Version" in
        "7")
            rpm --import https://cyberpanel.sh/dl.fedoraproject.org/pub/epel/RPM-GPG-KEY-EPEL-7
            yum install -y https://dl.fedoraproject.org/pub/epel/epel-release-latest-7.noarch.rpm
            Check_Return "yum repo" "no_exit"
            ;;
        "8")
            rpm --import https://cyberpanel.sh/dl.fedoraproject.org/pub/epel/RPM-GPG-KEY-EPEL-8
            yum install -y https://cyberpanel.sh/dl.fedoraproject.org/pub/epel/epel-release-latest-8.noarch.rpm
            Check_Return "yum repo" "no_exit"
            ;;
        "9")
            yum install -y https://cyberpanel.sh/dl.fedoraproject.org/pub/epel/epel-release-latest-9.noarch.rpm
            Check_Return "yum repo" "no_exit"
            ;;
        "10")
            yum install -y https://dl.fedoraproject.org/pub/epel/epel-release-latest-10.noarch.rpm
            Check_Return "yum repo" "no_exit"
            ;;
    esac
}

# Helper Function for MariaDB repository setup
setup_mariadb_repo() {
    if [[ "$Server_OS_Version" = "7" ]]; then
        cat <<EOF >/etc/yum.repos.d/MariaDB.repo
# MariaDB 10.4 CentOS repository list - created 2021-08-06 02:01 UTC
# http://downloads.mariadb.org/mariadb/repositories/
[mariadb]
name = MariaDB
baseurl = http://yum.mariadb.org/10.4/centos7-amd64
gpgkey=https://yum.mariadb.org/RPM-GPG-KEY-MariaDB
gpgcheck=1
EOF
    elif [[ "$Server_OS_Version" = "8" ]]; then
        cat <<EOF >/etc/yum.repos.d/MariaDB.repo
# MariaDB 10.11 RHEL8 repository list
# http://downloads.mariadb.org/mariadb/repositories/
[mariadb]
name = MariaDB
baseurl = http://yum.mariadb.org/10.11/rhel8-amd64
module_hotfixes=1
gpgkey=https://yum.mariadb.org/RPM-GPG-KEY-MariaDB
gpgcheck=1
EOF
    elif [[ "$Server_OS_Version" = "9" ]] && uname -m | grep -q 'x86_64'; then
        cat <<EOF >/etc/yum.repos.d/MariaDB.repo
# MariaDB 10.11 CentOS repository list - created 2021-08-06 02:01 UTC
# http://downloads.mariadb.org/mariadb/repositories/
[mariadb]
name = MariaDB
baseurl = http://yum.mariadb.org/10.11/rhel9-amd64/
gpgkey=https://yum.mariadb.org/RPM-GPG-KEY-MariaDB
enabled=1
gpgcheck=1
EOF
    elif [[ "$Server_OS_Version" = "10" ]] && uname -m | grep -q 'x86_64'; then
        cat <<EOF >/etc/yum.repos.d/MariaDB.repo
# MariaDB 10.11 RHEL10 repository
# http://downloads.mariadb.org/mariadb/repositories/
[mariadb]
name = MariaDB
baseurl = https://yum.mariadb.org/10.11/rhel10-amd64/
gpgkey=https://yum.mariadb.org/RPM-GPG-KEY-MariaDB
enabled=1
gpgcheck=1
EOF
    fi
}

import_litespeed_gpg_key() {
  if [[ "$Server_OS_Version" != "10" ]]; then
    rpm --import https://cyberpanel.sh/rpms.litespeedtech.com/centos/RPM-GPG-KEY-litespeed
    return $?
  fi

  local key_url="https://rpms.litespeedtech.com/centos/RPM-GPG-KEY-litespeed2025"
  local key_sha256="cd0578a8febe98cb7d7d437a73419b8407ddd98cd848f2c9c7fdd288d768af01"
  local key_path="/etc/pki/rpm-gpg/RPM-GPG-KEY-litespeed"
  local key_tmp
  key_tmp=$(mktemp /tmp/litespeed-el10-key.XXXXXX) || return 1

  if ! curl --fail --location --silent --show-error --output "$key_tmp" "$key_url"; then
    rm -f "$key_tmp"
    return 1
  fi
  if ! printf '%s  %s\n' "$key_sha256" "$key_tmp" | sha256sum -c - >/dev/null; then
    rm -f "$key_tmp"
    return 1
  fi

  install -m 0644 "$key_tmp" "$key_path"
  rm -f "$key_tmp"
  rpmkeys --import "$key_path"
}

# Helper Function for PHP timezone configuration
configure_php_timezone() {
    local php_version="$1"
    local php_ini_path=$(find "$php_version" -name php.ini)

    # Common configuration
    "${php_version}/bin/phpize"
    ./configure --with-php-config="${php_version}/bin/php-config"
    make
    make install

    # OS-specific configuration
    if [[ "$Server_OS" = "CentOS" ]] || [[ "$Server_OS" = "openEuler" ]]; then
        if [[ ! -d "${php_version}/tmp" ]]; then
            mkdir "${php_version}/tmp"
        fi
        "${php_version}/bin/pecl" channel-update pecl.php.net
        "${php_version}/bin/pear" config-set temp_dir "${php_version}/tmp"
        echo "extension=timezonedb.so" > "${php_version}/etc/php.d/20-timezone.ini"
    else
        echo "extension=timezonedb.so" > "/usr/local/lsws/${php_version: 16:7}/etc/php/${php_version: 21:1}.${php_version: 22:1}/mods-available/20-timezone.ini"
    fi

    make clean
    sed -i 's|expose_php = On|expose_php = Off|g' "$php_ini_path"
    sed -i 's|mail.add_x_header = On|mail.add_x_header = Off|g' "$php_ini_path"
}

Debug_Log() {
echo -e "\n${1}=${2}\n" >> "/var/log/cyberpanel_debug_$(date +"%Y-%m-%d")_${Random_Log_Name}.log"
}

Debug_Log2() {
if [[ -z "${Server_IP:-}" ]]; then
  # Only the address is wanted here. Check_Server_IP stops the installation
  # for a missing one where the person installing can read why.
  Server_IP=$(curl --silent --max-time 30 -4 https://cyberpanel.sh/?ip)
  [[ $Server_IP =~ ^[0-9]+\.[0-9]+\.[0-9]+\.[0-9]+$ ]] || Server_IP=""
fi
echo -e "\n${1}" >> /var/log/installLogs.txt
curl --max-time 20 -d '{"ipAddress": "'"$Server_IP"'", "InstallCyberPanelStatus": "'"$1"'"}' -H "Content-Type: application/json" -X POST https://cloud.cyberpanel.net/servers/RecvData  >/dev/null 2>&1
}

Validate_Remote_MySQL() {
  if [[ "$Remote_MySQL" != "On" ]] ; then
    return 0
  fi

  local -a Missing_Fields=()
  [[ -z "$MySQL_Host" ]] && Missing_Fields+=(host)
  [[ -z "$MySQL_DB" ]] && Missing_Fields+=(database)
  [[ -z "$MySQL_User" ]] && Missing_Fields+=(user)
  [[ -z "$MySQL_Password" ]] && Missing_Fields+=(password)
  [[ -z "$MySQL_Port" ]] && Missing_Fields+=(port)

  if [[ ${#Missing_Fields[@]} -gt 0 ]] ; then
    echo -e "\nERROR: Remote MySQL requires: ${Missing_Fields[*]}.\n" >&2
    log_error "Remote MySQL configuration is missing required fields: ${Missing_Fields[*]}"
    return 1
  fi

  if [[ "$MySQL_Host" == *:* ]] ; then
    if [[ ! "$MySQL_Host" =~ ^\[?[0-9A-Fa-f:]+\]?$ ]] ; then
      echo -e "\nERROR: Remote MySQL host must be a DNS name or IP address.\n" >&2
      log_error "Remote MySQL host contains invalid characters"
      return 1
    fi
  elif [[ ! "$MySQL_Host" =~ ^[A-Za-z0-9_.-]+$ ]] ; then
    echo -e "\nERROR: Remote MySQL host must be a DNS name or IP address.\n" >&2
    log_error "Remote MySQL host contains invalid characters"
    return 1
  fi

  if [[ ! "$MySQL_Port" =~ ^[0-9]{1,5}$ ]] \
    || (( 10#$MySQL_Port < 1 || 10#$MySQL_Port > 65535 )); then
    echo -e "\nERROR: Remote MySQL port must be between 1 and 65535.\n" >&2
    log_error "Remote MySQL port is outside the valid TCP range"
    return 1
  fi

  return 0
}

# What is wrong with a value, in the words shown for it; nothing when the value
# can be used. Check_Usage asks before anything on the server is touched, the
# functions that take the values from the command line or from an answer ask
# again where they use them.

Branch_Problem() {
# A version for -b or the version question: X.Y.Z, above 1.9.3.
if [[ "$1" != *.*.* ]]; then
  echo "Please input a valid format version number."
elif [[ $(awk -v num1="${Base_Number:-1.9.3}" -v num2="${1//[[:space:]]/}" 'BEGIN { print (num1 < num2 ? "<" : ">=") }') != "<" ]]; then
  echo "You must use version number higher than 1.9.4"
fi
}

License_Problem() {
# A LiteSpeed Enterprise serial number, XXXX-XXXX-XXXX-XXXX, or "trial".
if [[ "${1,,}" = "trial" ]]; then
  return 0
fi
if [[ ${#1} != "19" ]] || ! echo "$1" | grep -q "^....-....-....-....$"; then
  echo -e "License key seems incorrect, please verify\n\nIf you are copying/pasting, please make sure you didn't paste blank space..."
fi
}

Password_Problem() {
# A value of -p: nothing, d, r or random, or a password of 8 characters or more.
if [[ -n "$1" && "$1" != "d" && "$1" != "r" && "$1" != "random" && ${#1} -lt 8 ]]; then
  echo "Password length less than 8 digital, please choose a more complicated password."
fi
}

Branch_Check() {
local problem
problem=$(Branch_Problem "$1")
if [[ -n "$problem" ]]; then
  echo -e "\n$problem"
  Fail_Install invalid_input 2
fi
Branch_Name="v${1//[[:space:]]/}"
echo -e "\nSet branch name to $Branch_Name..."
}

License_Check() {
local problem
License_Key="$1"
echo -e "\nChecking LiteSpeed Enterprise license key..."
problem=$(License_Problem "$License_Key")
if [[ -n "$problem" ]]; then
  echo -e "\n$problem\n"
  Fail_Install invalid_input 2
elif [[ ${License_Key,,} = "trial" ]] ; then
  echo -e "\nTrial license set..."
  License_Key="Trial"
else
  echo -e "\nLicense key set...\n"
fi
}

Check_Return() {
  #check previous command result , 0 = ok ,  non-0 = something wrong.
# shellcheck disable=SC2181
local exit_code=$?
if [[ $exit_code != "0" ]]; then
  log_error "Previous command failed with exit code: $exit_code"
  if [[ -n "$1" ]] ; then
    echo -e "\n\n\n$1"
  fi
  echo -e  "above command failed..."
  Debug_Log2 "command failed, exiting. For more information read /var/log/installLogs.txt [404]"
  if [[ "$2" = "no_exit" ]] ; then
    echo -e"\nRetrying..."
  else
    Fail_Install
  fi
fi
}
# check command success or not

Retry_Command() {
# shellcheck disable=SC2034
local command="$1"
log_debug "Starting retry command: $command"
for i in {1..50};
do
  if [[ "$i" = "50" ]] ; then
    echo "command $1 failed for 50 times, exit..."
    log_error "Command failed after 50 retries: $1"
    # A failed installation like any other: status 1, the reason of the step
    # it happened in. Status 2 is for a command line that cannot be used.
    Fail_Install
  else
    if [[ "$1" =~ (^|[[:space:]])(apt|apt-get|add-apt-repository)[[:space:]] ]]; then
      Wait_For_Package_Locks
    fi
    eval "$1"  && break || {
      echo -e "\n$1 has failed for $i times\nWait and try again...\n"
      log_warning "Command failed, retry $i/50: $1"
      # Exponential backoff: 1s, 2s, 4s, 8s, then cap at 10s
      if [[ $i -le 4 ]]; then
        sleep $((2**($i-1)))
      else
        sleep 10
      fi
    }
  fi
done
}

# apt and apt-get give up at once while another apt process holds a package
# lock (the daily apt update and unattended upgrades start on a new server at
# any moment), and apt's DPkg::Lock::Timeout covers only the dpkg frontend lock.
# Every apt of this script, and every apt-get and add-apt-repository run through
# Retry_Command, first waits until no other process holds one. The kernel is
# asked who holds a lock (F_GETLK); no lock is taken. The whole installation
# waits at most 30 minutes in all: the seconds waited so far are kept in
# CP_PACKAGE_LOCK_WAITED, which install.py adds to as well
# (install_utils.wait_for_package_locks does the same for the Python installer).
Wait_For_Package_Locks() {
command -v python3 >/dev/null 2>&1 || return 0
local waited
waited=$(python3 -I - "${CP_PACKAGE_LOCK_WAITED:-0}" <<'WAIT'
import fcntl, os, struct, sys, time
LOCKS = ('/var/lib/dpkg/lock-frontend', '/var/lib/dpkg/lock',
         '/var/lib/apt/lists/lock', '/var/cache/apt/archives/lock')
FLOCK = 'hhqqi4x'
WAIT_SECONDS = 1800
def holder(path):
    try:
        fd = os.open(path, os.O_RDONLY)
    except OSError:
        return None
    try:
        kind, _, _, _, pid = struct.unpack(FLOCK, fcntl.fcntl(
            fd, fcntl.F_GETLK, struct.pack(FLOCK, fcntl.F_WRLCK, os.SEEK_SET, 0, 0, 0)))
        return None if kind == fcntl.F_UNLCK else pid
    except Exception:
        return None
    finally:
        os.close(fd)
def busy():
    held = []
    for path in LOCKS:
        pid = holder(path)
        if pid is None:
            continue
        try:
            with open('/proc/%d/comm' % pid) as f:
                name = f.read().strip()
        except (OSError, ValueError):
            name = 'unknown'
        held.append('%s (process %d, %s)' % (path, pid, name))
    return held
try:
    waited = max(0.0, float(sys.argv[1]))
except (IndexError, ValueError):
    waited = 0.0
started = time.monotonic()
said = None
while True:
    held = busy()
    if not held:
        if said is not None:
            sys.stderr.write('The other package manager has finished; continuing.\n')
        break
    now = time.monotonic()
    if waited + now - started >= WAIT_SECONDS:
        sys.stderr.write('Another package manager still holds %s, and this installation has already waited '
                         '30 minutes for package locks; trying anyway.\n' % '; '.join(held))
        break
    if said is None or now - said >= 60:
        sys.stderr.write('Waiting for another package manager to finish: it holds %s. The daily apt update or '
                         'unattended upgrades do this on a new server; this installation waits up to 30 minutes '
                         'in all.\n' % '; '.join(held))
        said = now
    time.sleep(5)
print('%.0f' % (waited + time.monotonic() - started))
WAIT
)
[[ -n "$waited" ]] && export CP_PACKAGE_LOCK_WAITED="$waited"
return 0
}

apt() { Wait_For_Package_Locks; command apt "$@"; }

Check_Root() {
log_function_start "Check_Root"
echo -e "\nChecking root privileges..."
log_info "Checking root privileges"
  if echo "$Sudo_Test" | grep SUDO >/dev/null; then
    echo -e "\nYou are using SUDO , please run as root user...\n"
    echo -e "\nIf you don't have direct access to root user, please run \e[31msudo su -\e[39m command (do NOT miss the \e[31m-\e[39m at end or it will fail) and then run installation command again."
    log_error "Not running as root user - SUDO detected"
    log_function_end "Check_Root" 1
    Fail_Install not_root
  fi

  if [[ $(id -u) != 0 ]] >/dev/null; then
    echo -e "\nYou must run on root user to install CyberPanel...\n"
    echo -e "or run following command: (do NOT miss the quotes)"
    echo -e "\e[31msudo su -c \"sh <(curl https://cyberpanel.sh || wget -O - https://cyberpanel.sh)\"\e[39m"
    log_error "Not running as root user - UID is not 0"
    log_function_end "Check_Root" 1
    Fail_Install not_root
  else
    echo -e "\nYou are runing as root...\n"
    log_info "Root user verified"
  fi
  log_function_end "Check_Root"
}

Check_Server_IP() {
log_function_start "Check_Server_IP"
log_debug "Fetching server IP address"
Server_IP=$(curl --silent --max-time 30 -4 https://cyberpanel.sh/?ip)
  if [[ $Server_IP =~ ^[0-9]+\.[0-9]+\.[0-9]+\.[0-9]+$ ]]; then
    echo -e "Valid IP detected..."
    log_info "Valid server IP detected: $Server_IP"
  else
    echo -e "Can not detect IP, exit..."
    Debug_Log2 "Can not detect IP. [404]"
    log_error "Failed to detect valid server IP address"
    log_function_end "Check_Server_IP" 1
    Fail_Install no_public_ip
  fi

echo -e "\nChecking server location...\n"

if [[ "$Server_Country" != "CN" ]] ; then
  Server_Country=$(curl --silent --max-time 10 -4 https://cyberpanel.sh/?country)
  if [[ ${#Server_Country} != "2" ]] ; then
   Server_Country="Unknow"
  fi
fi
#to avoid repeated check_ip called by debug_log2 to break force mirror for CN servers.

if [[ "$Debug" = "On" ]] ; then
  Debug_Log "Server_IP" "$Server_IP"
  Debug_Log "Server_Country" "$Server_Country"
fi

if [[ "$*" = *"--mirror"* ]] ; then
  Server_Country="CN"
  echo -e "Force to use mirror server due to --mirror argument...\n"
fi

if [[ "$Server_Country" = *"CN"* ]] ; then
  Server_Country="CN"
  echo -e "Setting up to use mirror server...\n"
  log_info "Server country set to CN - will use mirror servers"
fi
log_debug "Server location: $Server_Country, IP: $Server_IP"
log_function_end "Check_Server_IP"
}

Check_OS() {
log_function_start "Check_OS"
if [[ ! -f /etc/os-release ]] ; then
  log_error "Unable to detect the operating system - /etc/os-release not found"
  echo -e "Unable to detect the operating system...\n"
  log_function_end "Check_OS" 1
  Fail_Install unsupported_os
fi

# Reference: https://unix.stackexchange.com/questions/116539/how-to-detect-the-desktop-environment-in-a-bash-script
if [ -z "$XDG_CURRENT_DESKTOP" ]; then
    echo -e "Desktop OS not detected. Proceeding\n"
else
    echo "$XDG_CURRENT_DESKTOP defined appears to be a desktop OS. Bailing as CyberPanel is incompatible."
    echo -e "\nCyberPanel is supported on server OS types only. Such as Ubuntu 18.04 x86_64, Ubuntu 20.04 x86_64, Ubuntu 20.10 x86_64, Ubuntu 22.04 x86_64, Ubuntu 24.04 x86_64, Ubuntu 24.04.3 x86_64, Ubuntu 26.04 x86_64, CentOS 8.x, AlmaLinux 8.x, AlmaLinux 9.x, AlmaLinux 10.x and CloudLinux 7.x...\n"
    Fail_Install unsupported_os
fi

if ! uname -m | grep -qE 'x86_64|aarch64' ; then
  echo -e "x86_64 or ARM system is required...\n"
  Fail_Install unsupported_os
fi

if grep -q -E "CentOS Linux 7|CentOS Linux 8|CentOS Stream" /etc/os-release ; then
  Server_OS="CentOS"
elif grep -q "Red Hat Enterprise Linux" /etc/os-release ; then
  Server_OS="RedHat"
elif grep -q "AlmaLinux-8" /etc/os-release ; then
  Server_OS="AlmaLinux"
elif grep -q "AlmaLinux-9" /etc/os-release ; then
  Server_OS="AlmaLinux"
elif grep -q "AlmaLinux-10" /etc/os-release ; then
  Server_OS="AlmaLinux"
elif grep -q -E "CloudLinux 7|CloudLinux 8" /etc/os-release ; then
  Server_OS="CloudLinux"
elif grep -q -E "Rocky Linux" /etc/os-release ; then
  Server_OS="RockyLinux"
elif grep -q -E "Ubuntu 18.04|Ubuntu 20.04|Ubuntu 20.10|Ubuntu 22.04|Ubuntu 24.04|Ubuntu 26.04" /etc/os-release ; then
  Server_OS="Ubuntu"
elif grep -q -E "openEuler 20.03|openEuler 22.03" /etc/os-release ; then
  Server_OS="openEuler"
else
  echo -e "Unable to detect your system..."
  echo -e "\nCyberPanel is supported on x86_64 based Ubuntu 18.04, Ubuntu 20.04, Ubuntu 20.10, Ubuntu 22.04, Ubuntu 24.04, Ubuntu 24.04.3, Ubuntu 26.04, CentOS 7, CentOS 8, CentOS 9, RHEL 8, RHEL 9, AlmaLinux 8, AlmaLinux 9, AlmaLinux 10, RockyLinux 8, CloudLinux 7, CloudLinux 8, openEuler 20.03, openEuler 22.03...\n"
  Debug_Log2 "CyberPanel is supported on x86_64 based Ubuntu 18.04, Ubuntu 20.04, Ubuntu 20.10, Ubuntu 22.04, Ubuntu 24.04, Ubuntu 24.04.3, Ubuntu 26.04, CentOS 7, CentOS 8, CentOS 9, RHEL 8, RHEL 9, AlmaLinux 8, AlmaLinux 9, AlmaLinux 10, RockyLinux 8, CloudLinux 7, CloudLinux 8, openEuler 20.03, openEuler 22.03... [404]"
  Fail_Install unsupported_os
fi

Server_OS_Version=$(grep VERSION_ID /etc/os-release | awk -F[=,] '{print $2}' | tr -d \" | head -c2 | tr -d . )
#to make 20.04 display as 20, etc.

echo -e "System: $Server_OS $Server_OS_Version detected...\n"
log_info "Operating system detected: $Server_OS $Server_OS_Version"

if [[ $Server_OS = "CloudLinux" ]] || [[ "$Server_OS" = "AlmaLinux" ]] || [[ "$Server_OS" = "RockyLinux" ]] || [[ "$Server_OS" = "RedHat" ]] ; then
  Server_OS="CentOS"
  #CloudLinux gives version id like 7.8, 7.9, so cut it to show first number only
  #treat CloudLinux, Rocky and Alma as CentOS
fi

if [[ "$Debug" = "On" ]] ; then
  Debug_Log "Server_OS" "$Server_OS $Server_OS_Version"
fi

log_function_end "Check_OS"
}

Check_Virtualization() {
log_function_start "Check_Virtualization"
echo -e "Checking virtualization type..."
log_info "Checking virtualization type"
#if hostnamectl | grep -q "Virtualization: lxc"; then
#  echo -e "\nLXC detected..."
#  echo -e "CyberPanel does not support LXC"
#  echo -e "Exiting..."
#  Debug_Log2 "CyberPanel does not support LXC.. [404]"
#  exit
#fi
#remove per https://github.com/usmannasir/cyberpanel/issues/589

if hostnamectl | grep -q "Virtualization: openvz"; then
  echo -e "OpenVZ detected...\n"
  log_info "OpenVZ virtualization detected - applying specific configurations"

  if [[ ! -d /etc/systemd/system/pure-ftpd.service.d ]]; then
    mkdir /etc/systemd/system/pure-ftpd.service.d
    echo "[Service]
PIDFile=/run/pure-ftpd.pid" >/etc/systemd/system/pure-ftpd.service.d/override.conf
    echo -e "PureFTPd service file modified for OpenVZ..."
  fi

  if [[ ! -d /etc/systemd/system/lshttpd.service.d ]]; then
    mkdir /etc/systemd/system/lshttpd.service.d
    echo "[Service]
PIDFile=/tmp/lshttpd/lshttpd.pid" >/etc/systemd/system/lshttpd.service.d/override.conf
    echo -e "LiteSPeed service file modified for OpenVZ..."
  fi

  if [[ ! -d /etc/systemd/system/spamassassin.service.d ]]; then
    mkdir /etc/systemd/system/spamassassin.service.d
    echo "[Service]
PIDFile=/run/spamassassin.pid" >/etc/systemd/system/spamassassin.service.d/override.conf
    echo -e "SpamAssassin service file modified for OpenVZ..."
  fi
fi

if [[ "$Debug" = "On" ]] ; then
  Debug_Log "Server_Virtualization" "$(hostnamectl | grep "Virtualization")"
fi
}

Check_Panel() {
log_function_start "Check_Panel"
log_info "Checking for existing control panels"
if [[ -d /usr/local/cpanel ]]; then
  echo -e "\ncPanel detected...\n"
  Debug_Log2 "cPanel detected...exit... [404]"
  Fail_Install other_panel
elif [[ -d /usr/local/directadmin ]]; then
  echo -e "\nDirectAdmin detected...\n"
  Debug_Log2 "DirectAdmin detected...exit... [404]"
  Fail_Install other_panel
elif [[ -d /etc/httpd/conf/plesk.conf.d/ ]] || [[ -d /etc/apache2/plesk.conf.d/ ]]; then
  echo -e "\nPlesk detected...\n"
  Debug_Log2 "Plesk detected...exit... [404]"
  Fail_Install other_panel
elif [[ -d /usr/local/panel/ ]]; then
  echo -e "\nOpenPanel detected...\n"
  Debug_Log2 "OpenPanel detected...exit... [404]"
  Fail_Install other_panel
fi

# Found here, before any service is stopped or any package is touched.
if [[ -d /usr/local/CyberCP ]] ; then
  echo -e "\n CyberPanel already installed, exiting..."
  Debug_Log2 "CyberPanel already installed, exiting... [404]"
  Fail_Install already_installed
fi
}

Check_Process() {
    log_function_start "Check_Process"
    log_info "Checking for conflicting processes"
    local services=("httpd" "apache2" "named" "exim")

    for service in "${services[@]}"; do
        if systemctl is-active --quiet "$service"; then
            manage_service "$service" "stop"
            manage_service "$service" "disable"
            manage_service "$service" "mask"
            echo -e "\n$service process detected, disabling...\n"
            log_warning "$service process detected and disabled"
        fi
    done
    log_function_end "Check_Process"
}

Check_Provider() {
log_function_start "Check_Provider"
log_info "Detecting server provider"
if hash dmidecode >/dev/null 2>&1; then
  if [[ "$(dmidecode -s bios-vendor)" = "Google" ]]; then
    Server_Provider="Google Cloud Platform"
  elif [[ "$(dmidecode -s bios-vendor)" = "DigitalOcean" ]]; then
    Server_Provider="Digital Ocean"
  elif [[ "$(dmidecode -s system-product-name | cut -c 1-7)" = "Alibaba" ]]; then
    Server_Provider="Alibaba Cloud"
  elif [[ "$(dmidecode -s system-manufacturer)" = "Microsoft Corporation" ]]; then
    Server_Provider="Microsoft Azure"
  elif [[ -d /usr/local/qcloud ]]; then
    Server_Provider="Tencent Cloud"
  else
    Server_Provider="Undefined"
  fi
else
  Server_Provider='Undefined'
fi

if [[ -f /sys/devices/virtual/dmi/id/product_uuid ]]; then
  if [[ "$(cut -c 1-3 /sys/devices/virtual/dmi/id/product_uuid)" = 'EC2' ]] && [[ -d /home/ubuntu ]]; then
    Server_Provider='Amazon Web Service'
  fi
fi

if [[ "$Debug" = "On" ]] ; then
  Debug_Log "Server_Provider" "$Server_Provider"
fi
}

Show_Help() {
echo -e "\nCyberPanel Installer Script Help\n"
echo -e "\nUsage: sh <(curl cyberpanel.sh) --argument"
echo -e "\n\e[31m-v\e[39m or \e[31m--version\e[39m : choose to install CyberPanel OpenLiteSpeed or CyberPanel Enterprise, available options are \e[31mols\e[39m , \e[31mTRIAL\e[39m and \e[31mSERIAL_NUMBER\e[39m, default ols"
echo -e "Please be aware, this serial number must be obtained from LiteSpeed Store."
echo -e "And if this serial number has been used before, it must be released/migrated in Store first, otherwise it will fail to start."
echo -e "\n\e[31m-a\e[39m or \e[31m--addons\e[39m : install addons: memcached, redis, PHP extension for memcached and redis"
echo -e "\n\e[31m-p\e[39m or \e[31m--password\e[39m : set password of new installation, empty for default 1234567, [r] or [random] for randomly generated 16 digital password, any other value besides [d] and [r(andom)] will be accept as password, default use 1234567."
echo -e "e.g. \e[31m-p r\e[39m will generate a random password"
echo -e "     \e[31m-p 123456789\e[39m will set password to 123456789"
echo -e "\nTo keep the password off the command line, put it in a file that only root can read and name the file in \e[31mCP_ADMIN_PASSWORD_FILE\e[39m"
echo -e "e.g. \e[31mCP_ADMIN_PASSWORD_FILE=/root/panel-password\e[39m ./cyberpanel.sh -v ols"
echo -e "\n\e[31m-m\e[39m or \e[31m--minimal\e[39m : set to minimal mode which will not install PowerDNS, Pure-FTPd and Postfix"
echo -e "\n\e[31m-m postfix/pureftpd/powerdns\e[39m will do minimal install also with compoenent given"
echo -e "e.g.  \e[31m-m postfix\e[39m will do minimal install also with Postfix, and without PowerDNS and Pure-FTPd"
echo -e "      \e[31m-m powerdns\e[39m will do minimal install also with PowerDNS"
echo -e "      \e[31m-m postfix\e[39m powerdns will do minimal install also with Postfix and PowerDNS"
echo -e "The names count wherever they stand on the command line, also before \e[31m-m\e[39m, and may be joined: \e[31mpostfix,powerdns\e[39m"
echo -e "\n\e[31m-b\e[39m or \e[31m--branch\e[39m : install with given branch/version , must be higher than 1.9.4"
echo -e "e.g.  \e[31m-b 2.0.2\e[39m will install 2.0.2 version"
echo -e "\n\e[31m--mirror\e[39m : this argument force to use mirror server for majority of repositories, only suggest to use for servers within China"
echo -e "\nTo stop an installation, press Ctrl-C in the terminal it runs in. From elsewhere, send the signal to the process group of the installer:"
echo -e "a signal sent to the script alone takes effect only when the command that is running has ended."
echo -e "\nExample:"
echo -e "\nsh <(curl cyberpanel.sh) -v ols -p r or ./cyberpanel.sh --version ols --password random"
echo -e "\nThis will install CyberPanel OpenLiteSpeed and randomly generate the password."
echo -e "\nsh <(curl cyberpanel.sh) -v LICENSE_KEY -a -p my_pass_word"
echo -e "\nThis will install LiteSpeed Enterise , replace LICENSE_KEY to actual license key and set password to my_pass_word\n"
}

Mask_Arguments() {
# Fills Logged_Arguments with the command line as it may be written to a log:
# the value that follows -p or --password is replaced.
local argument hide="No"
Logged_Arguments=()
for argument in "$@"; do
  if [[ "$hide" = "Yes" ]]; then
    Logged_Arguments+=("*****")
    hide="No"
    continue
  fi
  Logged_Arguments+=("$argument")
  if [[ "$argument" = "-p" || "$argument" = "--password" ]]; then
    hide="Yes"
  fi
done
}

Read_Admin_Password_File() {
# CP_ADMIN_PASSWORD_FILE names a file that only root can read, with the admin
# password on its first line. A password given this way takes the place of -p
# and is never shown or logged, and it is no part of this script's command
# line. A panel tree whose adminPass.py can read a file is given the file;
# with a tree up to 3.0.12 the password is on the command line of adminPass.py
# for that one call (Set_Admin_Password). Read before anything on
# the server is changed, and before the command line is checked, which then
# knows that a value of -p is not used. What is wrong with the file is kept in
# Admin_Pass_File_Problem and said after a request for help was answered.
local opened="No" details="" owner mode kind first_line="" problem=""
Admin_Pass_From_File=""
Admin_Pass_File_Problem=""
if [[ -z "${CP_ADMIN_PASSWORD_FILE:-}" ]]; then
  return 0
fi
# By the name first, and only to refuse: what is not there, cannot be read or
# is no regular file is never opened. Opening a pipe would wait for a writer,
# and a device has no end.
if [[ ! -r "$CP_ADMIN_PASSWORD_FILE" ]]; then
  Admin_Pass_File_Problem="The file named in CP_ADMIN_PASSWORD_FILE cannot be read."
  return 1
fi
if [[ ! -f "$CP_ADMIN_PASSWORD_FILE" ]]; then
  Admin_Pass_File_Problem="CP_ADMIN_PASSWORD_FILE does not name a regular file."
  return 1
fi
# Then the file is opened once. What is judged is the opened file, whatever
# the name leads to a moment later, and nothing is read before its kind, owner
# and mode were found right. The password is read from the same opened file,
# and no more of a line than a password can be long plus one character and a
# carriage return: a line without an end is not read whole.
{
  opened="Yes"
  details=$(stat -L -c '%u %a %F' /dev/stdin)
  read -r owner mode kind <<<"$details"
  if [[ "$kind" != regular* ]]; then
    problem="CP_ADMIN_PASSWORD_FILE does not name a regular file."
  elif [[ "$owner" != "0" || ! "$mode" =~ ^[0-7]+$ ]] || (( (8#$mode & 8#77) != 0 )); then
    problem="The file named in CP_ADMIN_PASSWORD_FILE must belong to root and be readable by root only (chmod 600)."
  else
    IFS= read -r -n 1026 first_line
  fi
} 2>/dev/null < "$CP_ADMIN_PASSWORD_FILE"
if [[ "$opened" != "Yes" ]]; then
  Admin_Pass_File_Problem="The file named in CP_ADMIN_PASSWORD_FILE cannot be read."
  return 1
fi
if [[ -n "$problem" ]]; then
  Admin_Pass_File_Problem="$problem"
  return 1
fi
# A file written on Windows ends its lines with a carriage return as well.
first_line=${first_line%$'\r'}
if [[ ${#first_line} -gt 1024 ]]; then
  Admin_Pass_File_Problem="The password in the file named in CP_ADMIN_PASSWORD_FILE has more than 1024 characters."
  return 1
fi
if [[ ${#first_line} -lt 8 ]]; then
  Admin_Pass_File_Problem="The password in the file named in CP_ADMIN_PASSWORD_FILE has less than 8 characters."
  return 1
fi
Admin_Pass_From_File="$first_line"
return 0
}

Use_Admin_Password_File() {
# The password from the file wins over what -p or the questions set, and the
# closing summary does not print it.
if [[ -n "$Admin_Pass_From_File" ]]; then
  Admin_Pass="$Admin_Pass_From_File"
  Custom_Pass="True"
fi
}

Named_Components() {
# Prints the components that an argument names (POSTFIX, POWERDNS, PUREFTPD),
# one per line, and fails for anything else. An argument may hold several
# names, separated by ",", "/" or blanks; a separator with no name beside it
# names nothing. Names are whole words, in either case: "nopostfix",
# "postfix=on" and "--postfix" are not names.
local name allowed='^[A-Za-z,/ ]+$'
local -a names found=()
[[ "${1:-}" =~ $allowed ]] || return 1
IFS=',/ ' read -r -a names <<<"${1^^}"
for name in "${names[@]}"; do
  case "$name" in
    "") ;;
    POSTFIX | POWERDNS | PUREFTPD) found+=("$name") ;;
    *) return 1 ;;
  esac
done
[[ ${#found[@]} -gt 0 ]] || return 1
printf '%s\n' "${found[@]}"
}

Check_Usage() {
# Answers from the arguments alone, before the server is looked at or anything
# on it is changed: a request for help ends here with status 0, a command line
# that cannot be understood, or that holds a value that cannot be used, with
# status 2. Neither starts an installation, so neither is recorded as one. The
# options are those of Check_Argument, and their values are passed over as it
# passes over them. A request for help is answered wherever it stands, also
# after a value that cannot be used: such a value ends the check only once all
# arguments were looked at. Of -p and -b the first value that cannot be used
# is the one that is named; of -v the last value counts, as it does in
# Check_Argument.
local problem="" license_problem=""
if [[ "${1:-}" = "help" ]]; then
  Show_Help
  exit 0
elif [[ "${1:-}" = "default" ]]; then
  return 0
fi
while [[ -n "${1:-}" ]]; do
  case $1 in
  -h | --help)
    Show_Help
    exit 0
  ;;
  -v | --version)
    shift
    if [[ "${1:-}" = "" ]]; then
      Show_Help
      exit 2
    fi
    license_problem=""
    if [[ "${1^^}" != "OLS" ]]; then
      license_problem=$(License_Problem "$1")
    fi
  ;;
  -p | --password)
    shift
    # Not looked at when the password comes from a file: it is not used then.
    if [[ -z "$Admin_Pass_From_File" && -z "$problem" ]]; then
      problem=$(Password_Problem "${1:-}")
    fi
  ;;
  -b | --branch)
    shift
    if [[ -z "$problem" ]]; then
      problem=$(Branch_Problem "${1:-}")
    fi
  ;;
  -m | --minimal | -a | --addons | --debug | --mirror)
  ;;
  *)
    if ! Named_Components "$1" >/dev/null ; then
      echo -e "\nUnknown argument...\n"
      Show_Help
      exit 2
    fi
  ;;
  esac
  shift
done
problem="${problem:-$license_problem}"
if [[ -n "$problem" ]]; then
  echo -e "\n$problem\n"
  exit 2
fi
}

Check_Argument() {
log_function_start "Check_Argument" "${Logged_Arguments[@]}"
if  [[ "$#" = "0" ]] || [[ "$#" = "1" && "$1" = "--debug" ]] || [[ "$#" = "1" && "$1" = "--mirror" ]]; then
  echo -e "\nInitialized...\n"
else
  if [[ $1 = "help" ]]; then
    Show_Help
    Leave_Install
  elif [[ $1 = "default" ]]; then
    echo -e "\nThis will start default installation...\n"
    Silent="On"
    Postfix_Switch="On"
    PowerDNS_Switch="On"
    PureFTPd_Switch="On"
    Server_Edition="OLS"
    Admin_Pass="1234567"
    Memcached="On"
    Redis="On"
  else
    while [[ -n "${1}" ]]; do
      case $1 in
      -v | --version)
      shift
      if [[ "${1}" = "" ]]; then
        Show_Help
        Fail_Install invalid_input 2
      elif [[ "${1^^}" = "OLS" ]] ; then
        Server_Edition="OLS"
        # The last -v counts. A serial number of an earlier one is dropped:
        # left behind, it would be handed to install.py as an argument of
        # its own, which install.py refuses after everything before it ran.
        License_Key=""
        Silent="On"
        echo -e "\nSet to use OpenLiteSpeed..."
      else
        Server_Edition="Enterprise"
        License_Key="${1}"
        Silent="On"
        echo -e "\nSet to use LiteSpeed Enterprise..."
        echo -e "\nSet to use license key ${1}..."
      fi
      ;;
      -p | --password)
      shift
      if [[ -n "$Admin_Pass_From_File" ]]; then
        # The value is neither used nor looked at.
        echo -e "\nThe password option is not used: the admin password is read from the file named in CP_ADMIN_PASSWORD_FILE..."
      else
        if [[ ${1} = "" ]]; then
          Admin_Pass="1234567"
        elif [[ ${1} = "r" ]] || [[ $1 = "random" ]]; then
          Admin_Pass=$(
          head /dev/urandom | tr -dc A-Za-z0-9 | head -c 16
          echo ''
          )
        elif [[ ${1} = "d" ]]; then
          Admin_Pass="1234567"
        else
          if [[ -n "$(Password_Problem "$1")" ]]; then
            echo -e "\n$(Password_Problem "$1")\n"
            Fail_Install invalid_input 2
          fi
          Admin_Pass="${1}"
        fi
        echo -e "\nSet to use password ${1}..."
      fi
      ;;
      -b | --branch)
      shift
        Branch_Check "${1}"
      ;;
      -m | --minimal)
        Minimal_Install="On"
        echo -e "\nSet to use minimal installation..."
      ;;
      -a | --addons)
        Memcached="On"
        Redis="On"
        echo -e "\nEnable Addons..."
      ;;
      -h | --help)
        Show_Help
        Leave_Install
      ;;
      --debug)
        echo -e "\nEnable Debug log...\n"
      ;;
      --mirror)
        echo -e "\nForce to use mirror server...\n"
      ;;
      *)
        if Component_Names=$(Named_Components "$1") ; then
          Minimal_Components+=($Component_Names)
        else
          echo -e "\nUnknown argument...\n"
          Show_Help
          Fail_Install invalid_input 2
        fi
      ;;
    esac
    shift
    done

    if [[ "$Minimal_Install" = "On" ]] ; then
      # A minimal installation has none of the three, except the named ones.
      Postfix_Switch="Off"
      PowerDNS_Switch="Off"
      PureFTPd_Switch="Off"
      for Component_Name in "${Minimal_Components[@]}" ; do
        case "$Component_Name" in
          POSTFIX)
            Postfix_Switch="On"
            echo -e "\nEnable Postfix..."
          ;;
          PUREFTPD)
            PureFTPd_Switch="On"
            echo -e "\nEnable PureFTPd..."
          ;;
          POWERDNS)
            PowerDNS_Switch="On"
            echo -e "\nEnable PowerDNS..."
          ;;
        esac
      done
    fi
  fi
fi

if [[ "$Debug" = "On" ]] ; then
  Debug_Log "Arguments" "${@}"
fi

Debug_Log2 "Initialization completed..,2"
}

Argument_Mode() {
if [[ "${Server_Edition^^}" = "OLS" ]] ; then
  Server_Edition="OLS"
  echo -e "\nSet to OpenLiteSpeed..."
else
  License_Check "$License_Key"
fi

if [[ -n "$Admin_Pass_From_File" ]]; then
  echo -e "\nAdmin password is read from the file named in CP_ADMIN_PASSWORD_FILE"
elif [[ $Admin_Pass = "d" ]]; then
  Admin_Pass="1234567"
  echo -e "\nSet to default password..."
  echo -e "\nAdmin password will be set to \e[31m$Admin_Pass\e[39m\n"
elif [[ $Admin_Pass = "r" ]]; then
  Admin_Pass=$(
  head /dev/urandom | tr -dc A-Za-z0-9 | head -c 16
  echo ''
  )
  echo -e "\nSet to random-generated password..."
  echo -e "\nAdmin password will be set to \e[31m$Admin_Pass\e[39m"
else
  echo -e "\nAdmin password will be set to \e[31m$Admin_Pass\e[39m"
fi
}

Interactive_Mode() {
echo -e "		CyberPanel Installer v$Panel_Version.$Panel_Build

1. Install CyberPanel.

2. Exit.

"
read -r -p "  Please enter the number[1-2]: " Input_Number
echo ""
case "$Input_Number" in
  1)
  Interactive_Mode_Set_Parameter
  ;;
  2)
  Leave_Install
  ;;
  *)
  echo -e "  Please enter the right number [1-2]\n"
  Fail_Install invalid_input
  ;;
esac
}


Interactive_Mode_Set_Parameter() {
echo -e "		CyberPanel Installer v$Panel_Version.$Panel_Build

RAM check : $(free -m | awk 'NR==2{printf "%s/%sMB (%.2f%%)\n", $3,$2,$3*100/$2 }')

Disk check : $(df -h | awk '$NF=="/"{printf "%d/%dGB (%s)\n", $3,$2,$5}') (Minimal \e[31m10GB\e[39m free space)

1. Install CyberPanel with \e[31mOpenLiteSpeed\e[39m.

2. Install Cyberpanel with \e[31mLiteSpeed Enterprise\e[39m.

3. Exit.

"
read -r -p "  Please enter the number[1-3]: " Input_Number
echo ""
case "$Input_Number" in
  1)
  Server_Edition="OLS"
  ;;
  2)
  Interactive_Mode_License_Input
  ;;
  3)
  Leave_Install
  ;;
  *)
  echo -e "  Please enter the right number [1-3]\n"
  Fail_Install invalid_input
  ;;
esac

echo -e "\nInstall Full service for CyberPanel? This will include PowerDNS, Postfix and Pure-FTPd."
echo -e ""
printf "%s" "Full installation [Y/n]: "
read -r Tmp_Input
if [[ $(expr "x$Tmp_Input" : 'x[Yy]') -gt 1 ]] || [[ $Tmp_Input = "" ]]; then
  echo -e "\nFull installation selected..."
  Postfix_Switch="On"
  PowerDNS_Switch="On"
  PureFTPd_Switch="On"
else
  echo -e ""
  printf "%s" "Install Postfix? [Y/n]: "
  read -r Tmp_Input
    if [[ $Tmp_Input =~ ^(no|n|N) ]]; then
      Postfix_Switch="Off"
    else
      Postfix_Switch="On"
    fi
  echo -e ""
  printf "%s" "Install PowerDNS? [Y/n]: "
  read -r Tmp_Input
    if [[ $Tmp_Input =~ ^(no|n|N) ]]; then
      PowerDNS_Switch="Off"
    else
      PowerDNS_Switch="On"
    fi
  echo -e ""
  printf "%s" "Install PureFTPd? [Y/n]: "
  read -r Tmp_Input
    if [[ $Tmp_Input =~ ^(no|n|N) ]]; then
      PureFTPd_Switch="Off"
    else
      PureFTPd_Switch="On"
    fi
fi

  ### Ask if you want to set up this CyberPanel with remote MySQL

echo -e "\nDo you want to setup Remote MySQL? (This will skip installation of local MySQL)"
echo -e ""
printf "%s" "(Default = No) Remote MySQL [y/N]: "
read -r Tmp_Input
if [[ $(expr "x$Tmp_Input" : 'x[Yy]') -gt 1 ]]; then
  echo -e "\nRemote MySQL selected..."
  Remote_MySQL="On"

  echo -e ""
  printf "%s" "Remote MySQL Hostname: "
  read -r MySQL_Host

  echo -e ""
  printf "%s" "Remote MySQL Database that contains meta information regarding MYSQL. (usually mysql): "
  read -r MySQL_DB

  echo -e ""
  printf "%s" "Remote MySQL Username:  "
  read -r MySQL_User

  echo -e ""
  printf "%s" "Remote MySQL Password:  "
  read -r -s -p "Password: " MySQL_Password

  echo -e ""
  printf "%s" "Remote MySQL Port:  "
  read -r MySQL_Port
else
  echo -e "\nLocal MySQL selected..."
fi

echo -e "\nPress \e[31mEnter\e[39m key to continue with latest version or Enter specific version such as: \e[31m1.9.4\e[39m , \e[31m2.0.1\e[39m , \e[31m2.0.2\e[39m ...etc"
printf "%s" ""
read -r Tmp_Input

if [[ $Tmp_Input = "" ]]; then
  echo -e "Branch name set to $Branch_Name"
else
  Branch_Check "$Tmp_Input"
fi

echo -e "\nPlease choose to use default admin password \e[31m1234567\e[39m, randomly generate one \e[31m(recommended)\e[39m or specify the admin password?"
printf "%s" "Choose [d]fault, [r]andom or [s]et password: [d/r/s] "
Tmp_Input="r"

if [[ $Tmp_Input =~ ^(d|D| ) ]] || [[ -z $Tmp_Input ]]; then
  Admin_Pass="1234567"
  echo -e "\nAdmin password will be set to $Admin_Pass\n"
elif [[ $Tmp_Input =~ ^(r|R) ]]; then
  Admin_Pass=$(
    head /dev/urandom | tr -dc A-Za-z0-9 | head -c 16
    echo ''
    )
  echo -e "\nAdmin password will be provided once installation is completed...\n"
elif [[ $Tmp_Input =~ ^(s|S) ]]; then
  Custom_Pass="True"
  echo -e "\nPlease enter your password:"
  printf "%s" ""
  read -r -s -p "Password: " Tmp_Input
  if [[ -z "$Tmp_Input" ]]; then
    echo -e "\nPlease do not use empty string...\n"
    Fail_Install invalid_input
  fi
  if [[ ${#Tmp_Input} -lt 8 ]]; then
    echo -e "\nPassword length less than 8 digital, please choose a more complicated password.\n"
    Fail_Install invalid_input
  fi
  Tmp_Input1=$Tmp_Input
  read -r -s -p "Confirm Password:" Tmp_Input
  if [[ -z "$Tmp_Input" ]]; then
    echo -e "\nPlease do not use empty string...\n"
    Fail_Install invalid_input
  fi
  if [[ "$Tmp_Input" = "$Tmp_Input1" ]]; then
    Admin_Pass=$Tmp_Input
  else
    echo -e "\nRepeated password didn't match , please check...\n"
    Fail_Install invalid_input
  fi
else
  Admin_Pass="1234567"
  echo -e "\nAdmin password will be set to $Admin_Pass\n"
fi

echo -e "\nDo you wish to install Memcached process and its PHP extension?"
printf "%s" "Please select [Y/n]: "
read -r Tmp_Input
if [[ $Tmp_Input =~ ^(no|n|N) ]]; then
  Memcached="Off"
else
  Memcached="On"
  echo -e "\nInstall Memcached process and its PHP extension set to Yes...\n"
fi

echo -e "\nDo you wish to install Redis process and its PHP extension?"
printf "%s" "Please select [Y/n]: "
read -r Tmp_Input
if [[ $Tmp_Input =~ ^(no|n|N) ]]; then
  Redis="Off"
else
  Redis="On"
  echo -e "\nInstall Redis process and its PHP extension set to Yes...\n"
fi

echo -e "\nWould you like to set up a WatchDog \e[31m(beta)\e[39m for Web service and Database service ?"
echo -e "The watchdog script will be automatically started up after installation and server reboot"
echo -e "If you want to kill the watchdog , run \e[31mwatchdog kill\e[39m"
echo -e "Please type Yes or no (with capital \e[31mY\e[39m, default Yes): "
read -r Tmp_Input
if [[ $Tmp_Input = "Yes" ]] || [[ $Tmp_Input = "" ]]; then
  Watchdog="On"
  echo -e "\nInstall Watchdog set to Yes...\n"
else
  Watchdog="Off"
fi
}

Interactive_Mode_License_Input() {
Server_Edition="Enterprise"
echo -e "\nPlease note that your server has \e[31m$Total_RAM MB\e[39m RAM"
echo -e "REMINDER: The \e[31mFree Start\e[39m license requires \e[31m2GB or less\e[39m of RAM and the \e[31mSite Owner\e[39m and \e[31mWeb Host Lite\e[39m licenses require \e[31m8GB or less\e[39m.\n"
echo -e "If you do not have any license, you can also use trial license (if server has not used trial license before), type \e[31mTRIAL\e[39m\n"

printf "%s" "Please input your serial number for LiteSpeed WebServer Enterprise: "
read -r License_Key
if [[ -z "$License_Key" ]]; then
  echo -e "\nPlease provide license key\n"
  Fail_Install invalid_input
fi

echo -e "The serial number you input is: \e[31m$License_Key\e[39m\n"
printf "%s" "Please verify it is correct. [y/N]: "
read -r Tmp_Input
if [[ -z "$Tmp_Input" ]]; then
  echo -e "\nPlease type \e[31my\e[39m\n"
  Fail_Install invalid_input
fi

License_Check "$License_Key"

#echo -e "\nWould you like use Redis Mass Hosting?"
#echo -e "Please type Yes or No (with capital \e[31mY\e[39m, default No):"
#read -r Redis_Hosting

#if [[ "$Redis_Hosting" = "Yes" ]]; then
#  echo -e "\nRedis Mass Hosting is set to Yes...\n"
#fi
#  hide it for now
}

Pre_Install_Setup_Repository() {
log_function_start "Pre_Install_Setup_Repository"
log_info "Setting up package repositories for $Server_OS $Server_OS_Version"
if [[ $Server_OS = "CentOS" ]] ; then
  log_debug "Importing LiteSpeed GPG key"
  if ! import_litespeed_gpg_key; then
    log_error "Unable to import the verified LiteSpeed signing key"
    Fail_Install package_manager
  fi
  #import the LiteSpeed GPG key

  yum clean all
  yum autoremove -y epel-release
  rm -f /etc/yum.repos.d/epel.repo
  rm -f /etc/yum.repos.d/epel.repo.rpmsave

  # Setup EPEL repository based on version
  setup_epel_repo

  # Setup MariaDB repository
  setup_mariadb_repo

  if [[ "$Server_OS_Version" = "9" ]] || [[ "$Server_OS_Version" = "10" ]]; then
    # Check if architecture is aarch64
    if uname -m | grep -q 'aarch64' ; then
      # Run the following commands if architecture is aarch64
      /usr/bin/crb enable
      curl -sS https://downloads.mariadb.com/MariaDB/mariadb_repo_setup | sudo bash
      dnf install libxcrypt-compat -y
    fi

    # check if OS is AlmaLinux
    if grep -q -E "AlmaLinux|Rocky Linux" /etc/os-release ; then
      # check and install dnf-plugins-core if not installed
      rpm -q dnf-plugins-core > /dev/null 2>&1 || dnf install -y dnf-plugins-core
      # enable codeready-builder repo for AlmaLinux
      dnf config-manager --set-enabled crb > /dev/null 2>&1
    else
      # enable codeready-builder repo for Other RHEL Based OS
      dnf config-manager --set-enabled crb
    fi

    if [[ "$Server_OS_Version" = "10" ]]; then
      yum install -y https://rpms.remirepo.net/enterprise/remi-release-10.rpm
        Check_Return "yum repo" "no_exit"
    else
      yum install -y https://rpms.remirepo.net/enterprise/remi-release-9.rpm
        Check_Return "yum repo" "no_exit"
    fi
  fi

  if [[ "$Server_OS_Version" = "8" ]]; then
    rpm --import https://cyberpanel.sh/www.centos.org/keys/RPM-GPG-KEY-CentOS-Official

    sed -i 's/mirrorlist/#mirrorlist/g' /etc/yum.repos.d/CentOS-* > /dev/null 2>&1
    sed -i 's|#baseurl=http://mirror.centos.org|baseurl=http://vault.centos.org|g' /etc/yum.repos.d/CentOS-* > /dev/null 2>&1
    # ref: https://stackoverflow.com/questions/70926799/centos-through-vm-no-urls-in-mirrorlist

    dnf config-manager --set-enabled PowerTools > /dev/null 2>&1
    dnf config-manager --set-enabled powertools > /dev/null 2>&1


#    cat <<EOF >/etc/yum.repos.d/CentOS-PowerTools-CyberPanel.repo
#[powertools-for-cyberpanel]
#name=CentOS Linux \$releasever - PowerTools
#mirrorlist=http://mirrorlist.centos.org/?release=\$releasever&arch=\$basearch&repo=PowerTools&infra=\$infra
#baseurl=http://mirror.centos.org/\$contentdir/\$releasever/PowerTools/\$basearch/os/
#gpgcheck=1
#enabled=1
#gpgkey=file:///etc/pki/rpm-gpg/RPM-GPG-KEY-centosofficial
#EOF
  fi

  if [[ "$Server_OS_Version" = "7" ]]; then
    rpm --import https://cyberpanel.sh/dl.fedoraproject.org/pub/epel/RPM-GPG-KEY-EPEL-7
    yum install -y https://dl.fedoraproject.org/pub/epel/epel-release-latest-7.noarch.rpm
      Check_Return "yum repo" "no_exit"

    yum install -y yum-plugin-copr
      Check_Return "yum repo" "no_exit"
    yum copr enable -y copart/restic
      Check_Return "yum repo" "no_exit"
    yum install -y yum-plugin-priorities
      Check_Return "yum repo" "no_exit"
    curl -o /etc/yum.repos.d/powerdns-auth-43.repo https://cyberpanel.sh/repo.powerdns.com/repo-files/centos-auth-43.repo
      Check_Return "yum repo" "no_exit"

    cat <<EOF >/etc/yum.repos.d/MariaDB.repo
# MariaDB 10.4 CentOS repository list - created 2021-08-06 02:01 UTC
# http://downloads.mariadb.org/mariadb/repositories/
[mariadb]
name = MariaDB
baseurl = http://yum.mariadb.org/10.4/centos7-amd64
gpgkey=https://yum.mariadb.org/RPM-GPG-KEY-MariaDB
gpgcheck=1
EOF

    yum install --nogpg -y https://cyberpanel.sh/mirror.ghettoforge.net/distributions/gf/gf-release-latest.gf.el7.noarch.rpm
      Check_Return "yum repo" "no_exit"

    rpm -ivh https://cyberpanel.sh/repo.iotti.biz/CentOS/7/noarch/lux-release-7-1.noarch.rpm
      Check_Return "yum repo" "no_exit"

    rpm -ivh https://cyberpanel.sh/repo.ius.io/ius-release-el7.rpm
      Check_Return "yum repo" "no_exit"
  fi
fi

if [[ $Server_OS = "openEuler" ]]; then
  log_debug "Importing LiteSpeed GPG key"
  rpm --import https://cyberpanel.sh/rpms.litespeedtech.com/centos/RPM-GPG-KEY-litespeed
  #import the LiteSpeed GPG key
  yum clean all
  sed -i "s|gpgcheck=1|gpgcheck=0|g" /etc/yum.repos.d/openEuler.repo
  sed -i "s|repo.openeuler.org|mirror.efaith.com.hk/openeuler|g" /etc/yum.repos.d/openEuler.repo

  if [[ "$Server_OS_Version" = "20" ]]; then
    dnf install --nogpg -y https://repo.yaro.ee/yaro-release-20.03LTS-latest.oe1.noarch.rpm
      Check_Return "yum repo" "no_exit"
  fi

  if [[ "$Server_OS_Version" = "22" ]]; then
    dnf install --nogpg -y https://repo.yaro.ee/yaro-release-22.03LTS-latest.oe2203.noarch.rpm
      Check_Return "yum repo" "no_exit"
  fi
fi

Debug_Log2 "Setting up repositories...,1"

if [[ "$Server_Country" = "CN" ]] ; then
  Pre_Install_Setup_CN_Repository
  Debug_Log2 "Setting up repositories for CN server...,1"
fi

if [[ "$Server_Country" = "CN" ]] || [[ "$Server_Provider" = "Alibaba Cloud" ]] || [[ "$Server_Provider" = "Tencent Cloud" ]]; then
  Setup_Pip
fi

}

Setup_Pip() {

rm -rf /root/.pip
mkdir -p /root/.pip
cat <<EOF >/root/.pip/pip.conf
[global]
index-url=https://cyberpanel.sh/pip-repo/pypi/simple/
EOF
#default to self-host pip for CN

if [[ "$Server_Provider" = "Alibaba Cloud" ]] ; then
sed -i 's|https://cyberpanel.sh/pip-repo/pypi/simple/|http://mirrors.cloud.aliyuncs.com/pypi/simple/|g' /root/.pip/pip.conf
echo "trusted-host = mirrors.cloud.aliyuncs.com" >> /root/.pip/pip.conf
fi

if [[ "$Server_Provider" = "Tencent Cloud" ]] ; then
sed -i 's|https://cyberpanel.sh/pip-repo/pypi/simple/|https://mirrors.cloud.tencent.com/pypi/simple/|g' /root/.pip/pip.conf
fi
#set Alibaba and Tencent to their private mirror


Debug_Log2 "Setting up PIP repo...,3"
#set up pip for Alibaba, Tencent worldwide and Chinese server

if [[ "$Debug" = "On" ]] ; then
  Debug_Log "Pip Source" "$(grep "index-url" /root/.pip/pip.conf)"
fi
}

Pre_Install_Setup_CN_Repository() {
if [[ "$Server_OS" = "CentOS" ]] && [[ "$Server_OS_Version" = "7" ]]; then

  sed -i 's|http://yum.mariadb.org|https://cyberpanel.sh/yum.mariadb.org|g' /etc/yum.repos.d/MariaDB.repo
  sed -i 's|https://yum.mariadb.org/RPM-GPG-KEY-MariaDB|https://cyberpanel.sh/yum.mariadb.org/RPM-GPG-KEY-MariaDB|g' /etc/yum.repos.d/MariaDB.repo
  # use MariaDB Mirror

  sed -i 's|https://download.copr.fedorainfracloud.org|https://cyberpanel.sh/download.copr.fedorainfracloud.org|g' /etc/yum.repos.d/_copr_copart-restic.repo

  sed -i 's|http://repo.iotti.biz|https://cyberpanel.sh/repo.iotti.biz|g' /etc/yum.repos.d/frank.repo

  sed -i "s|mirrorlist=http://mirrorlist.ghettoforge.org/el/7/gf/\$basearch/mirrorlist|baseurl=https://cyberpanel.sh/mirror.ghettoforge.net/distributions/gf/el/7/gf/x86_64/|g" /etc/yum.repos.d/gf.repo
  sed -i "s|mirrorlist=http://mirrorlist.ghettoforge.org/el/7/plus/\$basearch/mirrorlist|baseurl=https://cyberpanel.sh/mirror.ghettoforge.net/distributions/gf/el/7/plus/x86_64/|g" /etc/yum.repos.d/gf.repo

  sed -i 's|https://repo.ius.io|https://cyberpanel.sh/repo.ius.io|g' /etc/yum.repos.d/ius.repo

  sed -i 's|http://repo.iotti.biz|https://cyberpanel.sh/repo.iotti.biz|g' /etc/yum.repos.d/lux.repo

  sed -i 's|http://repo.powerdns.com|https://cyberpanel.sh/repo.powerdns.com|g' /etc/yum.repos.d/powerdns-auth-43.repo
  sed -i 's|https://repo.powerdns.com|https://cyberpanel.sh/repo.powerdns.com|g' /etc/yum.repos.d/powerdns-auth-43.repo
fi
#  sed -i 's|http://mirrors.tencentyun.com/ubuntu/|https://cyberpanel.sh/us.archive.ubuntu.com/ubuntu/|g' /etc/apt/sources.list

Debug_Log2 "Setting up repositories for CN server...,1"
}

Download_Requirement() {
for i in {1..50} ;
  do
  if [[ "$Server_OS_Version" = "22" ]] || [[ "$Server_OS_Version" = "24" ]] || [[ "$Server_OS_Version" = "26" ]] || [[ "$Server_OS_Version" = "9" ]] || [[ "$Server_OS_Version" = "10" ]]; then
   wget -O /usr/local/requirments.txt "${Git_Content_URL}/${Branch_Name}/requirments.txt"
  else
   wget -O /usr/local/requirments.txt "${Git_Content_URL}/${Branch_Name}/requirments-old.txt"
  fi

  if grep -q "Django==" /usr/local/requirments.txt ; then
    break
  else
    echo -e "\n Requirement list has failed to download for $i times..."
    echo -e "Wait for 5 seconds and try again...\n"
    sleep 5
  fi
done
#special made function for Gitee.com , for whatever reason , sometimes it fails to download this file
}

# Resolve the interpreter the CyberPanel/CyberCP virtualenvs are built on.
#
# Ubuntu 26.04 ships Python 3.14, which Django 4.2.14 does not support (4.2 tops out
# at 3.12). Install 3.12 from the deadsnakes PPA and build the venvs on that instead.
# The system python3.14 is deliberately left alone - it stays the OS default for
# Ubuntu's own tooling, and only CyberPanel's venvs point at 3.12.
Setup_Python_Runtime() {
  CyberPanel_Python="/usr/bin/python3"

  if [[ "$Server_OS" = "Ubuntu" ]] && [[ "$Server_OS_Version" = "26" ]] ; then
    echo -e "Ubuntu 26.04 detected - installing Python 3.12 for the CyberPanel virtualenv..."
    Retry_Command "DEBIAN_FRONTEND=noninteractive apt-get install -y software-properties-common"
    Retry_Command "add-apt-repository -y ppa:deadsnakes/ppa"
    Retry_Command "DEBIAN_FRONTEND=noninteractive apt-get update"
    Retry_Command "DEBIAN_FRONTEND=noninteractive apt-get install -y python3.12 python3.12-venv python3.12-dev"

    if [[ -x /usr/bin/python3.12 ]] ; then
      CyberPanel_Python="/usr/bin/python3.12"
      echo -e "Using $CyberPanel_Python for the CyberPanel virtualenv"
    else
      echo -e "\nERROR: Python 3.12 is required on Ubuntu 26.04 but could not be installed."
      echo -e "CyberPanel cannot run on the system Python 3.14 with Django 4.2.\n"
      Debug_Log2 "Python 3.12 install failed on Ubuntu 26.04 [404]"
      exit 1
    fi
  fi
}

Pre_Install_Required_Components() {
log_function_start "Pre_Install_Required_Components"
Debug_Log2 "Installing necessary components..,3"
log_info "Installing required system components and dependencies"

if [[ "$Server_OS" = "CentOS" ]] || [[ "$Server_OS" = "openEuler" ]] ; then
  # System-wide update - consider making this optional for faster installs
  # Could add a --skip-system-update flag to bypass this
  yum update -y
  if [[ "$Server_OS_Version" = "7" ]] ; then
    yum install -y wget strace net-tools curl which bc telnet htop libevent-devel gcc libattr-devel xz-devel gpgme-devel curl-devel git socat openssl-devel MariaDB-shared mariadb-devel yum-utils python36u python36u-pip python36u-devel zip unzip bind-utils
      Check_Return
    yum -y groupinstall development
      Check_Return
  elif [[ "$Server_OS_Version" = "8" ]] ; then
    dnf install -y libnsl zip wget strace net-tools curl which bc telnet htop libevent-devel gcc libattr-devel xz-devel mariadb-devel curl-devel git platform-python-devel tar socat python3 zip unzip bind-utils gpgme-devel
      Check_Return
  elif [[ "$Server_OS_Version" = "9" ]] || [[ "$Server_OS_Version" = "10" ]] ; then

    #!/bin/bash


    dnf install -y libnsl zip wget strace net-tools curl which bc telnet htop libevent-devel gcc libattr-devel xz-devel MariaDB-server MariaDB-client MariaDB-devel curl-devel git platform-python-devel tar socat python3 zip unzip bind-utils gpgme-devel openssl-devel
      Check_Return
  elif [[ "$Server_OS_Version" = "20" ]] || [[ "$Server_OS_Version" = "22" ]] || [[ "$Server_OS_Version" = "24" ]] ; then
    dnf install -y libnsl zip wget strace net-tools curl which bc telnet htop libevent-devel gcc libattr-devel xz-devel mariadb-devel curl-devel git python3-devel tar socat python3 zip unzip bind-utils gpgme-devel
      Check_Return
  fi
  ln -s /usr/bin/pip3 /usr/bin/pip
else
  # Update package lists (required for installations)
  apt update -y
  # System-wide upgrade - consider making this optional for faster installs
  # Could add a --skip-system-upgrade flag to bypass this
  DEBIAN_FRONTEND=noninteractive apt upgrade -y -o Dpkg::Options::="--force-confdef" -o Dpkg::Options::="--force-confold"
	if [[ "$Server_Provider" = "Alibaba Cloud" ]] ; then
    apt install -y --allow-downgrades libgnutls30=3.6.13-2ubuntu1.3
  fi

  if [[ "$Server_OS_Version" = "22" ]] || [[ "$Server_OS_Version" = "24" ]] || [[ "$Server_OS_Version" = "26" ]] ; then
    DEBIAN_FRONTEND=noninteractive apt install -y dnsutils net-tools htop telnet libcurl4-gnutls-dev libgnutls28-dev libgcrypt20-dev libattr1 libattr1-dev liblzma-dev libgpgme-dev libcurl4-gnutls-dev libssl-dev nghttp2 libnghttp2-dev idn2 libidn2-dev libidn2-0-dev librtmp-dev libpsl-dev nettle-dev libgnutls28-dev libldap2-dev libgssapi-krb5-2 libk5crypto3 libkrb5-dev libcomerr2 libldap2-dev virtualenv git socat vim unzip zip libmariadb-dev-compat libmariadb-dev
     Check_Return
  else
    DEBIAN_FRONTEND=noninteractive apt install -y dnsutils net-tools htop telnet libcurl4-gnutls-dev libgnutls28-dev libgcrypt20-dev libattr1 libattr1-dev liblzma-dev libgpgme-dev libmariadbclient-dev libcurl4-gnutls-dev libssl-dev nghttp2 libnghttp2-dev idn2 libidn2-dev libidn2-0-dev librtmp-dev libpsl-dev nettle-dev libgnutls28-dev libldap2-dev libgssapi-krb5-2 libk5crypto3 libkrb5-dev libcomerr2 libldap2-dev virtualenv git socat vim unzip zip
     Check_Return
  fi

  Ping_Package="inetutils-ping"
  if [[ "$Server_OS_Version" = "26" ]] ; then
    Ping_Package="iputils-ping"
  fi

  DEBIAN_FRONTEND=noninteractive apt install -y python3-pip build-essential libssl-dev libffi-dev python3-dev python3-venv cron "$Ping_Package"
    Check_Return

  ln -s /usr/bin/pip3 /usr/bin/pip3.6
  ln -s /usr/bin/pip3.6 /usr/bin/pip
# Oracle Ubuntu ARM misses ping and cron

  DEBIAN_FRONTEND=noninteractive apt install -y locales
  locale-gen "en_US.UTF-8"
  update-locale LC_ALL="en_US.UTF-8"
fi
}

Pre_Install_Python_Environment() {
Debug_Log2 "Installing required virtual environment,3"

export LC_CTYPE=en_US.UTF-8
export LC_ALL=en_US.UTF-8
#need to set lang to address some pip module installation issue.

Setup_Python_Runtime

# Install virtualenv - handle Ubuntu 24.04's externally-managed-environment policy
if [[ "$Server_OS" = "Ubuntu" ]]; then
  if [[ "$Server_OS_Version" = "24" ]] || [[ "$Server_OS_Version" = "26" ]]; then
    # Ubuntu 24.04/26.04 have python3-venv available, no need to install virtualenv
    echo -e "Ubuntu 24.04/26.04 detected - using built-in python3-venv"
  else
    # For older Ubuntu versions, install virtualenv via apt
    Retry_Command "DEBIAN_FRONTEND=noninteractive apt-get update"
    Retry_Command "DEBIAN_FRONTEND=noninteractive apt-get install -y python3-virtualenv"
  fi
else
  # For non-Ubuntu systems, use pip (may need --break-system-packages on newer systems)
  Retry_Command "pip install --default-timeout=3600 virtualenv"
fi

Download_Requirement

echo -e "Creating CyberPanel virtual environment..."

# First ensure the directory exists
mkdir -p /usr/local/CyberPanel

if [[ "$Server_OS" = "Ubuntu" ]] && ([[ "$Server_OS_Version" = "22" ]] || [[ "$Server_OS_Version" = "24" ]] || [[ "$Server_OS_Version" = "26" ]]) ; then
  echo -e "Ubuntu 22.04/24.04/26.04 detected, using $CyberPanel_Python -m venv..."
  if "$CyberPanel_Python" -m venv /usr/local/CyberPanel 2>&1; then
    echo -e "Virtual environment created successfully"
  else
    echo -e "$CyberPanel_Python -m venv failed, trying virtualenv..."
    # For Ubuntu 24.04/26.04, python3-venv should work, but if not, try apt install
    if [[ "$Server_OS_Version" = "24" ]] || [[ "$Server_OS_Version" = "26" ]]; then
      Retry_Command "DEBIAN_FRONTEND=noninteractive apt-get install -y python3-venv"
    else
      # For Ubuntu 22.04, install virtualenv via apt
      Retry_Command "DEBIAN_FRONTEND=noninteractive apt-get install -y python3-virtualenv"
    fi
    "$CyberPanel_Python" -m virtualenv -p "$CyberPanel_Python" /usr/local/CyberPanel
  fi
else
  /usr/bin/python3 -m virtualenv -p /usr/bin/python3 /usr/local/CyberPanel
fi

# Verify virtual environment was created
if [[ ! -f /usr/local/CyberPanel/bin/activate ]]; then
  echo -e "ERROR: Virtual environment creation failed!"
  exit 1
fi

if [ "$Server_OS" = "Ubuntu" ]; then
  # shellcheck disable=SC1091
  . /usr/local/CyberPanel/bin/activate
else
  # shellcheck disable=SC1091
  source /usr/local/CyberPanel/bin/activate
fi

Debug_Log2 "Installing requirments..,3"

Retry_Command "pip install --default-timeout=3600 -r /usr/local/requirments.txt"
  Check_Return "requirments" "no_exit"
}

Pre_Install_Get_Panel_Source() {
rm -rf cyberpanel
echo -e "\nFetching files from ${Git_Clone_URL}...\n"

Debug_Log2 "Getting CyberPanel code..,4"

Retry_Command "git clone ${Git_Clone_URL}"
  Check_Return "git clone ${Git_Clone_URL}"

echo -e "\nCyberPanel source code downloaded...\n"

cd cyberpanel || exit
git checkout "$Branch_Name"
  Check_Return "git checkout"
cd - || exit
cp -r cyberpanel /usr/local/cyberpanel
cd cyberpanel/install || exit

Debug_Log2 "Necessary components installed..,5"
}

Pre_Install_System_Tweak() {
log_function_start "Pre_Install_System_Tweak"
Debug_Log2 "Setting up system tweak...,20"
log_info "Applying system tweaks and optimizations"
Line_Number=$(grep -n "127.0.0.1" /etc/hosts | cut -d: -f 1)
My_Hostname=$(hostname)

if [[ -n $Line_Number ]]; then
  for Line_Number2 in $Line_Number ; do
    String=$(sed "${Line_Number2}q;d" /etc/hosts)
    if [[ $String != *"$My_Hostname"* ]]; then
      New_String="$String $My_Hostname"
      sed -i "${Line_Number2}s/.*/${New_String}/" /etc/hosts
    fi
  done
else
  echo "127.0.0.1 $My_Hostname " >>/etc/hosts
fi
  #this should address on "sudo: unable to resolve host ..." on Ubuntu , it's not issue but annoying.

if [[ "$Server_OS" = "CentOS" ]] ; then
  setenforce 0 || true
  sed -i 's/SELINUX=enforcing/SELINUX=permissive/g' /etc/selinux/config
  #disable SELinux

    if [[ "$Server_OS_Version" = "7" ]] ; then
    :
    fi
    #CentOS 7 specific change
    if [[ "$Server_OS_Version" = "8" ]] ; then
	      if grep -q -E "Rocky Linux" /etc/os-release ; then
        if [[ "$Server_Country" = "CN" ]] ; then
          sed -i 's|rpm -Uvh http://rpms.litespeedtech.com/centos/litespeed-repo-1.1-1.el8.noarch.rpm|curl -o /etc/yum.repos.d/litespeed.repo https://cyberpanel.sh/litespeed/litespeed_cn.repo|g' install.py
        else
          sed -i 's|rpm -Uvh http://rpms.litespeedtech.com/centos/litespeed-repo-1.1-1.el8.noarch.rpm|curl -o /etc/yum.repos.d/litespeed.repo https://cyberpanel.sh/litespeed/litespeed.repo|g' install.py
        fi
      fi
    fi
    #CentOS 8 specific change

elif  [[ "$Server_OS" = "Ubuntu" ]] ; then
    if [[ "$Server_OS_Version" = "20" ]] ; then
    sed -i 's|ce-2.3-latest/ubuntu/bionic bionic main|ce-2.3-latest/ubuntu/focal focal main|g' install.py
    fi
    #Ubuntu 20 specific change.

    if [[ "$Server_OS_Version" = "18" ]] ; then
    :
    fi
    #Ubuntu 18 specific change.
fi

if ! grep -q "pid_max" /etc/rc.local 2>/dev/null ; then
  if [[ $Server_OS = "CentOS" ]] || [[ $Server_OS = "openEuler" ]] ; then
    echo "echo 1000000 > /proc/sys/kernel/pid_max
    echo 1 > /sys/kernel/mm/ksm/run" >>/etc/rc.d/rc.local
    chmod +x /etc/rc.d/rc.local
  else
    if [[ -f /etc/rc.local ]] ; then
      echo -e "#!/bin/bash\n$(cat /etc/rc.local)" > /etc/rc.local
    else
      echo "#!/bin/bash" > /etc/rc.local
    fi
    echo "echo 1000000 > /proc/sys/kernel/pid_max
    echo 1 > /sys/kernel/mm/ksm/run" >>/etc/rc.local
    chmod +x /etc/rc.local
    systemctl enable rc-local  >/dev/null 2>&1
    systemctl start rc-local  >/dev/null 2>&1
  fi
	if grep -q "nf_conntrack_max" /etc/sysctl.conf ; then
    sysctl -w net.netfilter.nf_conntrack_max=2097152 > /dev/null
    sysctl -w net.nf_conntrack_max=2097152 > /dev/null
    echo "net.netfilter.nf_conntrack_max=2097152" >> /etc/sysctl.conf
    echo "net.nf_conntrack_max=2097152" >> /etc/sysctl.conf
  fi
    echo "fs.file-max = 65535" >>/etc/sysctl.conf
    sysctl -p >/dev/null
    echo "*                soft    nofile          65535
  *                hard    nofile          65535
  root             soft    nofile          65535
  root             hard    nofile          65535
  *                soft    nproc           65535
  *                hard    nproc           65535
  root             soft    nproc           65535
  root             hard    nproc           65535" >>/etc/security/limits.conf
  fi
  #sed -i 's|#DefaultLimitNOFILE=|DefaultLimitNOFILE=65535|g' /etc/systemd/system.conf
  #raise the file limit for systemd process

  Total_SWAP=$(free -m | awk '/^Swap:/ { print $2 }')
  Set_SWAP=$((Total_RAM - Total_SWAP))
  SWAP_File=/cyberpanel.swap

  if [ ! -f $SWAP_File ]; then
    if [[ $Total_SWAP -gt $Total_RAM ]] || [[ $Total_SWAP -eq $Total_RAM ]]; then
      echo -e "Check SWAP...\n"
    else
      if [[ $Set_SWAP -gt "2049" ]]; then
        #limit it to 2GB as max size
        Set_SWAP="2048"
      fi
      fallocate --length ${Set_SWAP}MiB $SWAP_File
      chmod 600 $SWAP_File
      mkswap $SWAP_File
      swapon $SWAP_File
      echo -e "${SWAP_File} swap swap sw 0 0" | sudo tee -a /etc/fstab
      sysctl vm.swappiness=10
      echo -e "vm.swappiness = 10" >> /etc/sysctl.conf
      echo -e "\nSWAP set...\n"
    fi
  fi

  if [[ "$Server_Provider" = "Tencent Cloud" ]] ; then
    echo "$(host mirrors.tencentyun.com | awk '{print $4}') mirrors.tencentyun.com " >> /etc/hosts
  fi
  if [[ "$Server_Provider" = "Alibaba Cloud" ]] ; then
    echo "$(host mirrors.cloud.aliyuncs.com | awk '{print $4}') mirrors.cloud.aliyuncs.com " >> /etc/hosts
  fi
  if [[ "$Server_OS" = "Ubuntu" ]] && [[ "$Server_OS_Version" = "26" ]] ; then
    # Keep resolved's upstream resolver and Netplan readiness integration, but
    # free port 53 so PowerDNS can bind on every interface.
    if [[ "$Server_Provider" = "Tencent Cloud" ]] ; then
      DNS_Resolvers="183.60.83.19 183.60.82.98"
    elif [[ "$Server_Provider" = "Alibaba Cloud" ]] ; then
      DNS_Resolvers="100.100.2.136 100.100.2.138"
    else
      DNS_Resolvers="1.1.1.1 8.8.8.8"
    fi
    rm -f /etc/systemd/resolved.conf.d/cyberpanel.conf
    cat > /etc/systemd/resolved.conf <<EOF
[Resolve]
DNS=$DNS_Resolvers
FallbackDNS=$DNS_Resolvers
DNSStubListener=no
EOF
    chmod 0644 /etc/systemd/resolved.conf
    systemctl unmask systemd-resolved.service systemd-resolved-monitor.socket systemd-resolved-varlink.socket >/dev/null 2>&1
    systemctl daemon-reload
    systemctl enable --now systemd-resolved.service >/dev/null 2>&1
    ln -sfn /run/systemd/resolve/resolv.conf /etc/resolv.conf
    systemctl restart systemd-networkd systemd-resolved >/dev/null 2>&1
  else
    # Keep the established resolver replacement path unchanged on older systems.
    if grep -i -q "systemd-resolve" /etc/resolv.conf ; then
      systemctl stop systemd-resolved  >/dev/null 2>&1
      systemctl disable systemd-resolved  >/dev/null 2>&1
      systemctl mask systemd-resolved  >/dev/null 2>&1
    fi

    cp /etc/resolv.conf /etc/resolv.conf_bak
    rm -f /etc/resolv.conf

    if [[ "$Server_Provider" = "Tencent Cloud" ]] ; then
      echo -e "nameserver 183.60.83.19" > /etc/resolv.conf
      echo -e "nameserver 183.60.82.98" >> /etc/resolv.conf
    elif [[ "$Server_Provider" = "Alibaba Cloud" ]] ; then
      echo -e "nameserver 100.100.2.136" > /etc/resolv.conf
      echo -e "nameserver 100.100.2.138" >> /etc/resolv.conf
    else
      echo -e "nameserver 1.1.1.1" > /etc/resolv.conf
      echo -e "nameserver 8.8.8.8" >> /etc/resolv.conf
    fi
    chmod 0644 /etc/resolv.conf

    systemctl restart systemd-networkd >/dev/null 2>&1
  fi

  # A reachable IP only proves that routing is ready. Package installation also
  # needs the replacement resolver to answer, which can lag behind networkd.
  DNS_Ready="No"
  for j in {1..20}; do
    sleep 0.5
    if getent ahostsv4 cyberpanel.sh >/dev/null 2>&1 || nslookup cyberpanel.sh >/dev/null 2>&1; then
      DNS_Ready="Yes"
      break
    fi
  done

  if [[ "$DNS_Ready" = "Yes" ]]; then
    echo -e "\nSuccessfully set up nameservers..\n"
    echo -e "\nThe network is up.. :)\n"
    echo -e "\nContinue installation..\n"
  elif [[ "$Server_OS" = "Ubuntu" ]] && [[ "$Server_OS_Version" = "26" ]] ; then
    echo -e "\nWaiting for systemd-resolved to establish DNS..\n"
  else
    echo -e "\nThe network is down.. :(\n"
    rm -f /etc/resolv.conf
    mv /etc/resolv.conf_bak /etc/resolv.conf
    systemctl restart systemd-networkd >/dev/null 2>&1
    echo -e "\nReturns the nameservers settings to default..\n"
    echo -e "\nContinue installation..\n"
    sleep 1
  fi

  if [[ "$Server_OS" = "Ubuntu" ]] && [[ "$Server_OS_Version" = "26" ]] ; then
    # Require stable package indexes before the Python installer starts.
    cat > /etc/apt/apt.conf.d/80-cyberpanel-retries <<EOF
Acquire::Retries "5";
EOF
    Retry_Command "DEBIAN_FRONTEND=noninteractive apt-get update -y -o APT::Update::Error-Mode=any"
  fi

cp /etc/resolv.conf /etc/resolv.conf-tmp

# Find the line containing nameserver 8.8.8.8 pattern
Line1="$(grep -n "f.write('nameserver 8.8.8.8')" installCyberPanel.py | head -n 1 | cut -d: -f1)"

# Only modify the file if the pattern was found
if [[ -n "$Line1" ]] && [[ "$Line1" =~ ^[0-9]+$ ]]; then
    sed -i "${Line1}i\ \ \ \ \ \ \ \ \ \ \ \ \ \ \ \ subprocess.call\(command, shell=True)" installCyberPanel.py
    sed -i "${Line1}i\ \ \ \ \ \ \ \ \ \ \ \ \ \ \ \ command = 'cat /etc/resolv.conf-tmp > /etc/resolv.conf'" installCyberPanel.py
else
    echo "Warning: Could not find 'nameserver 8.8.8.8' pattern in installCyberPanel.py - skipping resolv.conf modification"
fi

log_debug "System tweaks completed - SWAP, limits, and DNS configured"
log_function_end "Pre_Install_System_Tweak"
}

License_Validation() {
log_function_start "License_Validation"
Debug_Log2 "Validating LiteSpeed license...,40"
log_info "Validating LiteSpeed Enterprise license"
Current_Dir=$(pwd)

if [ -f /root/cyberpanel-tmp ]; then
  rm -rf /root/cyberpanel-tmp
fi

mkdir /root/cyberpanel-tmp
cd /root/cyberpanel-tmp || exit

Retry_Command "wget https://cyberpanel.sh/www.litespeedtech.com/packages/${LSWS_Stable_Version:0:1}.0/lsws-$LSWS_Stable_Version-ent-x86_64-linux.tar.gz"
tar xzvf "lsws-$LSWS_Stable_Version-ent-x86_64-linux.tar.gz" >/dev/null
cd "/root/cyberpanel-tmp/lsws-$LSWS_Stable_Version/conf"  || exit
if [[ "$License_Key" = "Trial" ]]; then
  Retry_Command "wget -q https://cyberpanel.sh/license.litespeedtech.com/reseller/trial.key"
  # Update the serial number handling to use trial key
  sed -i "s|writeSerial = open('lsws-[0-9.]\+/serial.no', 'w')|command = 'wget -q --output-document=./lsws-$LSWS_Stable_Version/trial.key https://cyberpanel.sh/license.litespeedtech.com/reseller/trial.key'|g" "$Current_Dir/installCyberPanel.py"
  sed -i 's|writeSerial.writelines(self.serial)|subprocess.call(command, shell=True)|g' "$Current_Dir/installCyberPanel.py"
  sed -i 's|writeSerial.close()||g' "$Current_Dir/installCyberPanel.py"
else
  echo "$License_Key" > serial.no
fi

cd "/root/cyberpanel-tmp/lsws-$LSWS_Stable_Version/bin"  || exit

if [[ "$License_Key" = "Trial" ]]; then
  License_Key="1111-2222-3333-4444"
else
  ./lshttpd -r
fi

if ./lshttpd -V |& grep "ERROR" || ./lshttpd -V |& grep "expire in 0 days" ; then
  echo -e "\n\nThere appears to be an issue with license , please check above result..."
  Debug_Log2 "There appears to be an issue with LiteSpeed License, make sure you are using correct serial key. [404]"
  log_error "LiteSpeed license validation failed"
  log_function_end "License_Validation" 1
  Fail_Install license_invalid
fi

echo -e "\nLicense seems valid..."
log_info "LiteSpeed license validated successfully"
cd "$Current_Dir" || exit
rm -rf /root/cyberpanel-tmp
  #clean up the temp files
log_function_end "License_Validation"
}

Pre_Install_CN_Replacement() {
if [[ "$Server_OS" = "Ubuntu" ]] ; then
  sed -i 's|wget http://rpms.litespeedtech.com/debian/|wget https://cyberpanel.sh/litespeed/|g' install.py
  sed -i 's|https://repo.dovecot.org/|https://cyberpanel.sh/repo.dovecot.org/|g' install.py
fi
  #replace litespeed repo on ubuntu 18/20

if [[ "$Server_OS" = "CentOS" ]] ; then
  sed -i 's|rpm -ivh http://rpms.litespeedtech.com/centos/litespeed-repo-1.2-1.el7.noarch.rpm|curl -o /etc/yum.repos.d/litespeed.repo https://cyberpanel.sh/litespeed/litespeed_cn.repo|g' install.py
  sed -i 's|rpm -Uvh http://rpms.litespeedtech.com/centos/litespeed-repo-1.1-1.el8.noarch.rpm|curl -o /etc/yum.repos.d/litespeed.repo https://cyberpanel.sh/litespeed/litespeed_cn.repo|g' install.py
  sed -i 's|https://mirror.ghettoforge.org/distributions|https://cyberpanel.sh/mirror.ghettoforge.net/distributions|g' install.py

  if [[ "$Server_OS_Version" = "8" ]] ; then
  sed -i 's|dnf --nogpg install -y https://mirror.ghettoforge.org/distributions/gf/gf-release-latest.gf.el8.noarch.rpm|echo gf8|g' install.py
  sed -i 's|dnf --nogpg install -y https://cyberpanel.sh/mirror.ghettoforge.net/distributions/gf/gf-release-latest.gf.el8.noarch.rpm|echo gf8|g' install.py

  Retry_Command "dnf --nogpg install -y https://cyberpanel.sh/mirror.ghettoforge.net/distributions/gf/gf-release-latest.gf.el8.noarch.rpm"
  sed -i "s|mirrorlist=http://mirrorlist.ghettoforge.org/el/8/gf/\$basearch/mirrorlist|baseurl=https://cyberpanel.sh/mirror.ghettoforge.net/distributions/gf/el/8/gf/x86_64/|g" /etc/yum.repos.d/gf.repo
  sed -i "s|mirrorlist=http://mirrorlist.ghettoforge.org/el/8/plus/\$basearch/mirrorlist|baseurl=https://cyberpanel.sh/mirror.ghettoforge.net/distributions/gf/el/8/plus/x86_64/|g" /etc/yum.repos.d/gf.repo
  #get this set up beforehand.
  fi

  if [[ "$Server_OS_Version" = "9" ]] || [[ "$Server_OS_Version" = "10" ]] ; then
    sed -i 's|rpm -Uvh http://rpms.litespeedtech.com/centos/litespeed-repo-1.1-1.el8.noarch.rpm|curl -o /etc/yum.repos.d/litespeed.repo https://rpms.litespeedtech.com/centos/litespeed.repo|g' install.py
    sed -i "s|mirrorlist=http://mirrorlist.ghettoforge.org/el/8/gf/\$basearch/mirrorlist|baseurl=https://cyberpanel.sh/mirror.ghettoforge.net/distributions/gf/el/9/gf/x86_64/|g" /etc/yum.repos.d/gf.repo
    sed -i "s|mirrorlist=http://mirrorlist.ghettoforge.org/el/8/plus/\$basearch/mirrorlist|baseurl=https://cyberpanel.sh/mirror.ghettoforge.net/distributions/gf/el/9/plus/x86_64/|g" /etc/yum.repos.d/gf.repo
  fi
fi

sed -i "s|https://www.litespeedtech.com/|https://cyberpanel.sh/www.litespeedtech.com/|g" installCyberPanel.py
sed -i 's|composer.sh|composer_cn.sh|g' install.py
sed -i 's|./composer_cn.sh|COMPOSER_ALLOW_SUPERUSER=1 ./composer_cn.sh|g' install.py
sed -i 's|http://www.litespeedtech.com|https://cyberpanel.sh/www.litespeedtech.com|g' install.py
sed -i "s|rep.cyberpanel.net|cyberpanel.sh/rep.cyberpanel.net|g" installCyberPanel.py
sed -i "s|rep.cyberpanel.net|cyberpanel.sh/rep.cyberpanel.net|g" install.py


Debug_Log2 "Setting up URLs for CN server...,1"


sed -i 's|wget -O -  https://get.acme.sh \| sh|echo acme|g' install.py
sed -i 's|/root/.acme.sh/acme.sh --upgrade --auto-upgrade|echo acme2|g' install.py

Current_Dir=$(pwd)
Retry_Command "git clone https://gitee.com/neilpang/acme.sh.git"
cd acme.sh || exit
./acme.sh --install
cd "$Current_Dir" || exit
rm -rf acme.sh

# shellcheck disable=SC2016
sed -i 's|$PROJECT/archive/$BRANCH.tar.gz|https://cyberpanel.sh/codeload.github.com/acmesh-official/acme.sh/tar.gz/master|g' /root/.acme.sh/acme.sh

Retry_Command "/root/.acme.sh/acme.sh --upgrade --auto-upgrade"
#install acme and upgrade it beforehand, to prevent gitee fail
}

Main_Installation() {
log_function_start "Main_Installation"
Debug_Log2 "Starting main installation..,30"
log_info "Starting main CyberPanel installation"

if [[ $Server_Edition = "Enterprise" ]] ; then
  echo -e "\nValidating the license..."
  echo -e "\nThis may take a minute..."
  echo -e "\nPlease be patient...\n"

  License_Validation

  sed -i "s|lsws-5.4.2|lsws-$LSWS_Stable_Version|g" installCyberPanel.py
  sed -i "s|lsws-5.3.5|lsws-$LSWS_Stable_Version|g" installCyberPanel.py
  sed -i "s|lsws-6.0|lsws-$LSWS_Stable_Version|g" installCyberPanel.py
  #this sed must be done after license validation

  Enterprise_Flag="--ent ent --serial "
fi

sed -i 's|git clone https://github.com/usmannasir/cyberpanel|echo downloaded|g' install.py
sed -i 's|mirror.cyberpanel.net|cyberpanel.sh|g' install.py


if [[ $Server_Country = "CN" ]] ; then
  Pre_Install_CN_Replacement
else
  sed -i 's|wget -O -  https://get.acme.sh \| sh|echo acme|g' install.py
  sed -i 's|/root/.acme.sh/acme.sh --upgrade --auto-upgrade|echo acme2|g' install.py

  Current_Dir=$(pwd)
  Retry_Command "git clone https://github.com/acmesh-official/acme.sh.git"
  cd acme.sh || exit
  ./acme.sh --install
  cd "$Current_Dir" || exit
  rm -rf acme.sh

  Retry_Command "/root/.acme.sh/acme.sh --upgrade --auto-upgrade"
  #install acme and upgrade it beforehand, to prevent gitee fail
fi
  #install acme.sh before main installation for issues #705 #707 #708 #709

echo -e "Preparing...\n"

Final_Flags=()
# Optional fresh-install identities; defaults retain the historical behavior.
# Python validates both names before its first installation mutation.
if [[ -n "${CP_INSTALL_APP_DB:-}" || -n "${CP_INSTALL_APP_USER:-}" ]]; then
  Final_Flags+=(--appdb "${CP_INSTALL_APP_DB:-}")
  Final_Flags+=(--appuser "${CP_INSTALL_APP_USER:-}")
fi
Final_Flags+=("$Server_IP")
Final_Flags+=(${Enterprise_Flag:+$Enterprise_Flag})
Final_Flags+=(${License_Key:+$License_Key})
Final_Flags+=(--postfix "${Postfix_Switch^^}")
Final_Flags+=(--powerdns "${PowerDNS_Switch^^}")
Final_Flags+=(--ftp "${PureFTPd_Switch^^}")

if [[ "$Redis_Hosting" = "Yes" ]] ; then
  Final_Flags+=(--redis enable)
fi

if [[ "$Remote_MySQL" = "On" ]] ; then
  Final_Flags+=(--remotemysql "${Remote_MySQL^^}")
  Final_Flags+=(--mysqlhost "$MySQL_Host")
  Final_Flags+=(--mysqldb "$MySQL_DB")
  Final_Flags+=(--mysqluser "$MySQL_User")
  Final_Flags+=(--mysqlport "$MySQL_Port")
else
  Final_Flags+=(--remotemysql "${Remote_MySQL^^}")
fi
  #form up the final agurment for install.py
if [[ "$Debug" = "On" ]] ; then
  Debug_Log "Final_Flags" "${Final_Flags[@]}"
fi

# CP_PANEL_ENABLED_BY_SCRIPT=1: install.py leaves the panel's service as it
# is, not enabled. This script enables and starts it in Start_Panel, once the
# panel has confirmed its administrator's password; enabled by install.py, a
# power loss or a killed install before that would bring a panel without an
# administrator up at the next boot.
if [[ "$Remote_MySQL" = "On" ]] ; then
  CP_INSTALL_MYSQL_PASSWORD="$MySQL_Password" CP_PANEL_ENABLED_BY_SCRIPT=1 \
    /usr/local/CyberPanel/bin/python install.py "${Final_Flags[@]}"
  Install_Status=$?
  unset MySQL_Password
else
  CP_PANEL_ENABLED_BY_SCRIPT=1 /usr/local/CyberPanel/bin/python install.py "${Final_Flags[@]}"
  Install_Status=$?
fi

if [[ "$Install_Status" -ne 0 ]]; then
  echo "CyberPanel installation failed (exit $Install_Status). Check /var/log/installLogs.txt for details."
  exit "$Install_Status"
fi

if grep "CyberPanel installation successfully completed" /var/log/installLogs.txt >/dev/null; then
  echo -e "\nCyberPanel installation sucessfully completed...\n"
  Debug_Log2 "Main installation completed...,70"
else
  echo -e "Oops, something went wrong..."
  Debug_Log2 "Oops, something went wrong... [404]"
  exit 1
fi
}

Post_Install_Addon_Mecached_LSMCD() {
  install_dev_tools

  wget -O lsmcd-master.zip https://cyberpanel.sh/codeload.github.com/litespeedtech/lsmcd/zip/master
  unzip lsmcd-master.zip
  Current_Dir=$(pwd)
  cd "$Current_Dir/lsmcd-master"  || exit
  ./fixtimestamp.sh
  ./configure CFLAGS=" -O3" CXXFLAGS=" -O3"
  make
  make install
  cd "$Current_Dir"  || exit

  manage_service "lsmcd" "enable"
  manage_service "lsmcd" "start"
  log_info "LSMCD installation completed"
  log_function_end "Post_Install_Addon_Mecached_LSMCD"
}

Post_Install_Addon_Memcached() {
  log_function_start "Post_Install_Addon_Memcached"
  log_info "Installing Memcached and PHP extension"
  install_php_packages "memcached"

  local lsmcd_supported="true"
  if [[ "$Server_OS" = "Ubuntu" ]] && ! apt-cache policy libpcre3-dev 2>/dev/null | grep -q 'Candidate: [^(]'; then
    lsmcd_supported="false"
  fi

  if [[ $Total_RAM -ge 2048 && "$lsmcd_supported" = "true" ]]; then
    Post_Install_Addon_Mecached_LSMCD
  else
    install_package "memcached"
    configure_memcached
    manage_service "memcached" "enable"
    manage_service "memcached" "start"
  fi

  if pgrep "lsmcd" ; then
    echo -e "\n\nLiteSpeed Memcached installed and running..."
  fi

  if pgrep "memcached" ; then
    echo -e "\n\nMemcached installed and running..."
  fi
}

Post_Install_Addon_Redis() {
  log_function_start "Post_Install_Addon_Redis"
  log_info "Installing Redis server and PHP extension"
  # Install PHP Redis extension
  install_php_packages "redis"

  # Install Redis server
  if [[ "$Server_OS" = "CentOS" ]]; then
    if [[ "$Server_OS_Version" = "8" || "$Server_OS_Version" = "9" || "$Server_OS_Version" = "10" ]]; then
      install_package "redis"
    else
      yum -y install http://rpms.remirepo.net/enterprise/remi-release-7.rpm
      yum-config-manager --disable remi
      yum-config-manager --disable remi-safe
      yum -y --enablerepo=remi install redis
    fi
  elif [[ "$Server_OS" = "Ubuntu" ]]; then
    install_package "redis"
  elif [[ "$Server_OS" = "openEuler" ]]; then
    install_package "redis6"
  fi

  # Configure Redis for IPv6
  if ifconfig -a | grep inet6; then
    echo -e "\nIPv6 detected...\n"
  else
    sed -i 's|bind 127.0.0.1 ::1|bind 127.0.0.1|g' /etc/redis/redis.conf
    echo -e "\n no IPv6 detected..."
  fi

  # Start Redis service
  if [[ $Server_OS = "Ubuntu" ]]; then
    manage_service "redis-server" "stop"
    rm -f /var/run/redis/redis-server.pid
    manage_service "redis-server" "enable"
    manage_service "redis-server" "start"
  else
    manage_service "redis" "enable"
    manage_service "redis" "start"
  fi

  if pgrep "redis" ; then
    echo -e "\n\nRedis installed and running..."
    touch /home/cyberpanel/redis
  fi
}

Post_Install_PHP_Session_Setup() {
log_function_start "Post_Install_PHP_Session_Setup"
echo -e "\nSetting up PHP session storage path...\n"
log_info "Setting up PHP session storage configuration"
#wget -O /root/php_session_script.sh "${Git_Content_URL}/stable/CPScripts/setup_php_sessions.sh"
chmod +x /usr/local/CyberCP/CPScripts/setup_php_sessions.sh
bash /usr/local/CyberCP/CPScripts/setup_php_sessions.sh
#rm -f /root/php_session_script.sh
Debug_Log2 "Setting up PHP session conf...,90"
}

Post_Install_PHP_TimezoneDB() {
log_function_start "Post_Install_PHP_TimezoneDB"
log_info "Installing PHP TimezoneDB extension"
Current_Dir="$(pwd)"
rm -f /usr/local/lsws/cyberpanel-tmp
mkdir /usr/local/lsws/cyberpanel-tmp
cd /usr/local/lsws/cyberpanel-tmp || exit
wget -O timezonedb.tgz https://cyberpanel.sh/pecl.php.net/get/timezonedb
tar xzvf timezonedb.tgz
cd timezonedb-*  || exit

# Install required packages for building PHP extensions
if [[ "$Server_OS" = "Ubuntu" ]] ; then
  install_package "libmagickwand-dev pkg-config build-essential lsphp*-dev"
else
  install_package "make gcc glibc-devel libmemcached-devel zlib-devel"
  # Only for the PHP versions installed above. A wildcard such as
  # lsphp??-devel names every version in the repository: on AlmaLinux 10 it
  # brought lsphp86-devel and lsphp86-mysqlnd without PHP 8.6 itself.
  for PHP_Version in $(installed_lsphp_versions) ; do
    install_package "lsphp${PHP_Version}-mysqlnd lsphp${PHP_Version}-devel"
  done
  yum remove -y lsphp??-mysql
fi

# Configure timezone extension for each PHP version
for PHP_Version in /usr/local/lsws/lsphp?? ; do
    configure_php_timezone "$PHP_Version"
done

rm -rf /usr/local/lsws/cyberpanel-tmp
cd "$Current_Dir" || exit
Debug_Log2 "Installing timezoneDB...,95"
}

Post_Install_Regenerate_Webadmin_Console_Passwd() {
log_function_start "Post_Install_Regenerate_Webadmin_Console_Passwd"
log_info "Regenerating WebAdmin console password"
if [[ "$Server_Edition" = "OLS" ]]; then
  PHP_Command="admin_php"
else
  PHP_Command="admin_php5"
fi

Webadmin_Pass=$(
  head /dev/urandom | tr -dc A-Za-z0-9 | head -c 16
  echo ''
  )

Encrypt_string=$(/usr/local/lsws/admin/fcgi-bin/${PHP_Command} /usr/local/lsws/admin/misc/htpasswd.php "${Webadmin_Pass}")
echo "" >/usr/local/lsws/admin/conf/htpasswd
echo "admin:$Encrypt_string" > /usr/local/lsws/admin/conf/htpasswd
chown lsadm:lsadm /usr/local/lsws/admin/conf/htpasswd
chmod 600 /usr/local/lsws/admin/conf/htpasswd
echo "${Webadmin_Pass}" >/etc/cyberpanel/webadmin_passwd
chmod 600 /etc/cyberpanel/webadmin_passwd
log_info "WebAdmin console password regenerated"
log_function_end "Post_Install_Regenerate_Webadmin_Console_Passwd"
}

Post_Install_Setup_Watchdog() {
log_function_start "Post_Install_Setup_Watchdog"
if [[ "$Watchdog" = "On" ]]; then
  log_info "Setting up watchdog monitoring service"
  wget -O /etc/cyberpanel/watchdog.sh "${Git_Content_URL}/stable/CPScripts/watchdog.sh"
  chmod 700 /etc/cyberpanel/watchdog.sh
  ln -s /etc/cyberpanel/watchdog.sh /usr/local/bin/watchdog
  #shellcheck disable=SC2009
  pid=$(ps aux | grep "watchdog lsws" | grep -v grep | awk '{print $2}')
  if [[ $pid = "" ]]; then
    nohup watchdog lsws >/dev/null 2>&1 &
  fi
  echo -e "Checking MariaDB ..."
  #shellcheck disable=SC2009
  pid=$(ps aux | grep "watchdog mariadb" | grep -v grep | awk '{print $2}')
  if [[ $pid = "" ]]; then
    nohup watchdog mariadb >/dev/null 2>&1 &
  fi

  if [[ "$Server_OS" = "CentOS" ]] || [[ "$Server_OS" = "openEuler" ]]; then
    echo "nohup watchdog lsws > /dev/null 2>&1 &
nohup watchdog mariadb > /dev/null 2>&1 &" >>/etc/rc.d/rc.local
  else
    echo "nohup watchdog lsws > /dev/null 2>&1 &
nohup watchdog mariadb > /dev/null 2>&1 &" >>/etc/rc.local
  fi
  echo -e "\nSetting up WatchDog..."
fi
}

Post_Install_Setup_Utility() {
if [[ ! -f /usr/bin/cyberpanel_utility ]]; then
  wget -q -O /usr/bin/cyberpanel_utility https://cyberpanel.sh/misc/cyberpanel_utility.sh
  chmod 700 /usr/bin/cyberpanel_utility
fi
}

Panel_Answers() {
# Panel_Answers [<seconds>]: true once the panel answers on its port with
# anything but an error (a working panel answers 200 with its sign-in page).
# It is asked again every two seconds until <seconds> (180) have passed. One
# request may take 15 seconds, which the first page of a small server can
# need, and no more than the time that is left. The request is to this
# server itself, so a proxy named in the environment is not used.
local limit=${1:-180} started=$SECONDS left
while :; do
  left=$(( limit - (SECONDS - started) ))
  if (( left <= 0 )); then
    return 1
  fi
  if curl --silent --fail --insecure --noproxy '*' --max-time $(( left < 15 ? left : 15 )) --output /dev/null https://127.0.0.1:8090/ ; then
    return 0
  fi
  sleep 2
done
}

Panel_Account_Lines() {
# Who signs in to the panel and where the password is. The password itself is
# not printed.
echo "Panel username: admin"
echo "Panel password: stored in /etc/cyberpanel/adminPass"
}

Install_Run_Finish() {
# The last step: the installation is complete once the panel answers.
local open
if [[ "${Hostname_SSL_Result:-}" = "skipped" ]]; then
  Install_Event hostname_ssl skipped
fi
Install_Step ready
if [[ "$Panel_Password_Confirmed" != "Yes" ]]; then
  # Post_Install_Tweak confirms the password or ends the run. This is the
  # guard for a change that would let a run come here without it.
  log_error "The run reached its end without a confirmed admin password"
  Fail_Install panel_setup
fi
if ! Panel_Starts_At_Boot; then
  echo -e "\nCyberPanel was installed and its administrator has the password of this installation,"
  echo "but the panel's service could not be set to start when the server boots."
  echo -e "Set it with: systemctl enable lscpd\n"
  log_error "The panel's service could not be enabled"
  Fail_Install panel_setup
fi
echo -e "\nWaiting for the panel to answer on port 8090 (3 minutes at most)..."
if ! Panel_Answers; then
  echo -e "\nCyberPanel was installed, but the panel did not answer on port 8090 within 3 minutes."
  echo "Check it with: systemctl status lscpd"
  Panel_Account_Lines
  echo ""
  log_error "The panel does not answer on port 8090"
  Fail_Install panel_setup
fi
Install_Event panel ready
open=$(Install_Open_Step)
if [[ -n "$open" ]]; then
  Install_Event "$open" done
fi
Install_Event install complete
Install_Run_Active="No"
Install_Current_Step=""
}

Post_Install_Display_Final_Info() {
log_function_start "Post_Install_Display_Final_Info"
log_info "Preparing final installation information"
Install_Run_Finish
Elapsed_Time="$((Time_Count / 3600)) hrs $(((SECONDS / 60) % 60)) min $((Time_Count % 60)) sec"
echo "###################################################################"
echo "                CyberPanel Successfully Installed                  "
echo "                                                                   "
echo "                Current Disk usage : $(df -h | awk '$NF=="/"{printf "%d/%dGB (%s)\n", $3,$2,$5}')                        "
echo "                                                                   "
echo "                Current RAM  usage : $(free -m | awk 'NR==2{printf "%s/%sMB (%.2f%%)\n", $3,$2,$3*100/$2 }')                         "
echo "                                                                   "
echo "                Installation time  : $Elapsed_Time                 "
echo "                                                                   "
echo "                Visit: https://$Server_IP:8090                     "
echo "                Panel username: admin                              "
if [[ "$Custom_Pass" = "True" ]]; then
echo "                Panel password: *****                              "
else
echo "                Panel password: $Admin_Pass                        "
fi
#echo "                Visit: https://$Server_IP:7080                     "
#echo "                WebAdmin console username: admin                   "
#echo "                WebAdmin console password: $Webadmin_Pass          "
#echo "                                                                   "
echo "                                                                   "
echo -e "             Run \e[31mcyberpanel help\e[39m to get FAQ info"
echo -e "             Run \e[31mcyberpanel upgrade\e[39m to upgrade it to latest version."
echo -e "             Run \e[31mcyberpanel utility\e[39m to access some handy tools ."
echo "                                                                   "
echo "              Website : https://www.cyberpanel.net                 "
echo "              Forums  : https://forums.cyberpanel.net              "
echo "              Wikipage: https://cyberpanel.net/KnowledgeBase/                "
echo "              Docs    : https://cyberpanel.net/docs/               "
echo "                                                                   "
echo -e "            Enjoy your accelerated Internet by                  "
echo -e "                CyberPanel & $Word 				                     "
echo "###################################################################"

if [[ "$Server_Provider" != "Undefined" ]]; then
  echo -e "\033[0;32m$Server_Provider\033[39m detected..."
  echo -e "This provider has a \e[31mnetwork-level firewall\033[39m"
else
  echo -e "If your provider has a \e[31mnetwork-level firewall\033[39m"
fi
echo -e "Please make sure you have opened following port for both in/out:"
echo -e "\033[0;32mTCP: 8090\033[39m for CyberPanel"
echo -e "\033[0;32mTCP: 80\033[39m, \033[0;32mTCP: 443\033[39m and \033[0;32mUDP: 443\033[39m for webserver"
echo -e "\033[0;32mTCP: 21\033[39m and \033[0;32mTCP: 40110-40210\033[39m for FTP"
echo -e "\033[0;32mTCP: 25\033[39m, \033[0;32mTCP: 587\033[39m, \033[0;32mTCP: 465\033[39m, \033[0;32mTCP: 110\033[39m, \033[0;32mTCP: 143\033[39m and \033[0;32mTCP: 993\033[39m for mail service"
echo -e "\033[0;32mTCP: 53\033[39m and \033[0;32mUDP: 53\033[39m for DNS service"

Check_Boot_Order

# stdin from /dev/null: timeout runs telnet in a background process group, so a
# telnet reading the terminal is stopped (SIGTTIN); uutils timeout (Ubuntu 26.04)
# never wakes it and the installer hangs here forever.
if ! timeout 3 telnet mx.zoho.com 25 </dev/null | grep "Escape" >/dev/null 2>&1; then
  echo -e "Your provider seems \e[31mblocked\033[39m port 25 , E-mail sending may \e[31mnot\033[39m work properly."
fi

Debug_Log2 "Completed [200]"

if [[ "$Silent" != "On" ]]; then
  printf "%s" "Would you like to restart your server now? [y/N]: "
  read -r Tmp_Input

  if [[ "${Tmp_Input^^}" = *Y* ]] ; then
    reboot
  fi
fi

}


Post_Install_Regenerate_Cert() {
log_function_start "Post_Install_Regenerate_Cert"
log_info "Regenerating SSL certificates for control panel"
local cert_conf
cert_conf=$(mktemp /tmp/cyberpanel-cert-conf.XXXXXX)
cat <<EOF >"$cert_conf"
[req]
prompt=no
distinguished_name=cyberpanel
[cyberpanel]
commonName = www.example.com
countryName = CP
localityName = CyberPanel
organizationName = CyberPanel
organizationalUnitName = CyberPanel
stateOrProvinceName = CP
emailAddress = mail@example.com
name = CyberPanel
surname = CyberPanel
givenName = CyberPanel
initials = CP
dnQualifier = CyberPanel
[server_exts]
extendedKeyUsage = 1.3.6.1.5.5.7.3.1
EOF
openssl req -x509 -config "$cert_conf" -extensions 'server_exts' -nodes -days 820 -newkey rsa:2048 -keyout /usr/local/lscp/conf/key.pem -out /usr/local/lscp/conf/cert.pem

if [[ "$Server_Edition" = "OLS" ]]; then
  Key_Path="/usr/local/lsws/admin/conf/webadmin.key"
  Cert_Path="/usr/local/lsws/admin/conf/webadmin.crt"
else
  Key_Path="/usr/local/lsws/admin/conf/cert/admin.key"
  Cert_Path="/usr/local/lsws/admin/conf/cert/admin.crt"
fi
openssl req -x509 -config "$cert_conf" -extensions 'server_exts' -nodes -days 820 -newkey rsa:2048 -keyout "$Key_Path" -out "$Cert_Path"
rm -f "$cert_conf"
}

# install.py enables the Web Terminal unit without starting it: the unit runs
# /usr/local/CyberCP/bin/python, which Post_Install_Required_Components creates,
# with the panel key pair, which Post_Install_Regenerate_Cert has just replaced.
# The helper starts the unit only if it is still enabled and that interpreter exists.
Post_Install_Start_Web_Terminal() {
log_function_start "Post_Install_Start_Web_Terminal"
if ! timeout 120 /usr/local/CyberPanel/bin/python /usr/local/CyberCP/plogical/terminalService.py start-installed; then
  log_warning "Web Terminal service could not be started; check: systemctl status fastapi_ssh_server"
fi
}

# When lscpd sets PYTHONHOME=/usr, lswsgi loads Django from system Python—not the CyberCP venv.
# Mirror requirements into system site-packages. See https://peps.python.org/pep-0668/
Install_CyberCP_Runtime_Python_Requirements() {
  local req_hint="${1:-}"
  _cprt_log() {
    echo -e "$1"
    if touch /var/log/installLogs.txt 2>/dev/null; then
      echo -e "$1" >> /var/log/installLogs.txt
    fi
  }

  local py_cmd=""
  command -v python3 >/dev/null 2>&1 && py_cmd="$(command -v python3)"
  [[ -z "$py_cmd" && -x /usr/bin/python3 ]] && py_cmd=/usr/bin/python3
  if [[ -z "$py_cmd" ]]; then
    for p in /usr/bin/python3.12 /usr/bin/python3.11 /usr/bin/python3.10; do
      [[ -x "$p" ]] && py_cmd="$p" && break
    done
  fi
  if [[ -z "$py_cmd" ]]; then
    _cprt_log "Runtime pip: no python3; skipping system install."
    return 0
  fi

  if ! "$py_cmd" -m pip --version >/dev/null 2>&1; then
    _cprt_log "Runtime pip: ensurepip for missing pip module..."
    "$py_cmd" -m ensurepip --upgrade >/dev/null 2>&1 || true
  fi

  local req_file=""
  if [[ -n "$req_hint" && -f "$req_hint" ]] && grep -q "Django==" "$req_hint" 2>/dev/null; then
    req_file="$req_hint"
  elif [[ -f /etc/cyberpanel/cyberpanel-requirments-runtime.txt ]] && grep -q "Django==" /etc/cyberpanel/cyberpanel-requirments-runtime.txt 2>/dev/null; then
    req_file="/etc/cyberpanel/cyberpanel-requirments-runtime.txt"
  elif [[ -f /usr/local/requirments.txt ]] && grep -q "Django==" /usr/local/requirments.txt 2>/dev/null; then
    req_file="/usr/local/requirments.txt"
  else
    local td="/tmp/cyberpanel-req-inst.$$"
    mkdir -p "$td" 2>/dev/null || td="/tmp"
    if [[ -n "${Git_Content_URL:-}" && -n "${Branch_Name:-}" ]]; then
      wget -q -O "$td/r.txt" "${Git_Content_URL}/${Branch_Name}/requirments.txt" 2>/dev/null && grep -q "Django==" "$td/r.txt" 2>/dev/null && req_file="$td/r.txt"
      [[ -z "$req_file" ]] && wget -q -O "$td/r.txt" "${Git_Content_URL}/${Branch_Name}/requirments-old.txt" 2>/dev/null && grep -q "Django==" "$td/r.txt" 2>/dev/null && req_file="$td/r.txt"
    fi
    [[ -z "$req_file" ]] && wget -q -O "$td/s.txt" "https://raw.githubusercontent.com/usmannasir/cyberpanel/stable/requirments.txt" 2>/dev/null \
      && grep -q "Django==" "$td/s.txt" 2>/dev/null && req_file="$td/s.txt"
  fi
  if [[ -z "$req_file" || ! -f "$req_file" ]]; then
    _cprt_log "Runtime pip: no usable requirements file; skipping."
    return 0
  fi
  _cprt_log "Runtime pip: using $py_cmd and $req_file"

  local -a PIP_EXTRA=()
  if compgen -G "/usr/lib/python3.*/EXTERNALLY-MANAGED" >/dev/null 2>&1 \
    || compgen -G "/usr/lib64/python3.*/EXTERNALLY-MANAGED" >/dev/null 2>&1; then
    PIP_EXTRA+=(--break-system-packages)
  fi

  env PIP_DISABLE_PIP_VERSION_CHECK=1 "$py_cmd" -m pip install --upgrade pip setuptools wheel packaging "${PIP_EXTRA[@]}" || true
  env PIP_DISABLE_PIP_VERSION_CHECK=1 "$py_cmd" -m pip install --default-timeout=3600 --ignore-installed "${PIP_EXTRA[@]}" -r "$req_file"
  local rt=$?

  if [[ $rt -ne 0 ]]; then
    _cprt_log "Runtime pip: retry with PIP_BREAK_SYSTEM_PACKAGES=1..."
    env PIP_DISABLE_PIP_VERSION_CHECK=1 PIP_BREAK_SYSTEM_PACKAGES=1 "$py_cmd" -m pip install --default-timeout=3600 --ignore-installed --break-system-packages -r "$req_file"
    rt=$?
  fi
  if [[ $rt -ne 0 ]]; then
    _cprt_log "ERROR: system pip failed ($rt). Run: $py_cmd -m pip install -r $req_file --break-system-packages"
    return 0
  fi

  if env PYTHONHOME=/usr PYTHONPATH= "$py_cmd" -c "import django, docker" 2>/dev/null; then
    _cprt_log "Runtime pip: verify OK (django, docker)."
  else
    _cprt_log "WARNING: django/docker not importable under PYTHONHOME=/usr."
  fi
}

Post_Install_Required_Components() {
Debug_Log2 "Finalization..,80"

echo -e "Creating CyberCP virtual environment..."

# First ensure the directory exists
mkdir -p /usr/local/CyberCP

if [[ "$Server_OS" = "Ubuntu" ]] && ([[ "$Server_OS_Version" = "22" ]] || [[ "$Server_OS_Version" = "24" ]] || [[ "$Server_OS_Version" = "26" ]]) ; then
  echo -e "Ubuntu 22.04/24.04/26.04 detected, using $CyberPanel_Python -m venv..."
  if "$CyberPanel_Python" -m venv /usr/local/CyberCP 2>&1; then
    echo -e "Virtual environment created successfully"
  else
    echo -e "$CyberPanel_Python -m venv failed, trying virtualenv..."
    # Ensure virtualenv is properly installed
    pip3 install --upgrade virtualenv
    "$CyberPanel_Python" -m virtualenv -p "$CyberPanel_Python" /usr/local/CyberCP
  fi
elif [[ "$Server_OS" = "CentOS" ]] && ([[ "$Server_OS_Version" = "9" ]] || [[ "$Server_OS_Version" = "10" ]]) ; then
  echo -e "AlmaLinux/Rocky Linux 9/10 detected, using python3 -m venv..."
  if python3 -m venv /usr/local/CyberCP 2>&1; then
    echo -e "Virtual environment created successfully"
  else
    echo -e "python3 -m venv failed, trying virtualenv..."
    # Ensure virtualenv is properly installed
    pip3 install --upgrade virtualenv
    # Find the correct python3 path
    PYTHON_PATH=$(which python3 2>/dev/null || which python3.9 2>/dev/null || echo "/usr/bin/python3")
    "$PYTHON_PATH" -m virtualenv -p "$PYTHON_PATH" /usr/local/CyberCP
  fi
else
  /usr/bin/python3 -m virtualenv -p /usr/bin/python3 /usr/local/CyberCP
fi

# Verify virtual environment was created
if [[ ! -f /usr/local/CyberCP/bin/activate ]]; then
  echo -e "ERROR: Virtual environment creation failed!"
  exit 1
fi

if [[ "$Server_OS" = "Ubuntu" ]] && [[ "$Server_OS_Version" = "20" ]] ; then
  # shellcheck disable=SC1091
  . /usr/local/CyberCP/bin/activate
   Check_Return
else
  # shellcheck disable=SC1091
  source /usr/local/CyberCP/bin/activate
   Check_Return

fi

Retry_Command "pip install --default-timeout=3600 -r /usr/local/requirments.txt"
 Check_Return "requirments.txt" "no_exit"

# Verify Django installation
echo -e "Verifying Django installation..."
if ! /usr/local/CyberCP/bin/python -c "import django" 2>/dev/null; then
  echo -e "WARNING: Django not found, reinstalling requirements..."
  pip install --upgrade pip setuptools wheel packaging
  pip install --default-timeout=3600 --ignore-installed -r /usr/local/requirments.txt
else
  echo -e "Django is properly installed"
fi

mkdir -p /etc/cyberpanel
if [[ -f /usr/local/requirments.txt ]]; then
  cp -f /usr/local/requirments.txt /etc/cyberpanel/cyberpanel-requirments-runtime.txt
fi

if [[ "$Server_OS" = "Ubuntu" ]] && [[ "$Server_OS_Version" = "26" ]] ; then
  # 26.04's system Python is 3.14, which Django 4.2 does not support. The venv was
  # built on the deadsnakes 3.12 (see Setup_Python_Runtime). lswsgi embeds Python
  # with PYTHONHOME set to this venv, so it needs both the 3.12 interpreter and
  # standard library in the venv rather than the system 3.14 runtime.
  cp "$CyberPanel_Python" /usr/local/CyberCP/bin/python3
  if [[ -d /usr/lib/python3.12 ]] ; then
    cp -a /usr/lib/python3.12/. /usr/local/CyberCP/lib/python3.12/
  else
    echo -e "\nERROR: Python 3.12 standard library is missing on Ubuntu 26.04.\n"
    exit 1
  fi

  # lswsgi starts as the cyberpanel account. Keep the venv readable even when
  # the installer itself was launched with a restrictive umask.
  chmod 0644 /usr/local/CyberCP/pyvenv.cfg
  chmod -R a+rX /usr/local/CyberCP/lib /usr/local/CyberCP/lib64 2>/dev/null || true
elif [[ "$Server_OS" = "Ubuntu" ]] && ([[ "$Server_OS_Version" = "22" ]] || [[ "$Server_OS_Version" = "24" ]]) ; then
  # Ubuntu 24.04 ships with Python 3.12, but using 3.10 for compatibility with CyberPanel
  cp /usr/bin/python3.10 /usr/local/CyberCP/bin/python3
  # lswsgi reads this configuration as the cyberpanel user, and website users
  # run the panel's helper scripts (their cron jobs, for example) with the same
  # interpreter. Python creates the file as root, so set its group and mode
  # explicitly under a restrictive umask. It holds no secret.
  if ! chown root:cyberpanel /usr/local/CyberCP/pyvenv.cfg ||
     ! chmod 0644 /usr/local/CyberCP/pyvenv.cfg; then
    echo "ERROR: Cannot make the CyberCP virtual environment configuration readable by lswsgi." >&2
    exit 1
  fi
else
  if [[ "$Server_OS_Version" = "9" ]] || [[ "$Server_OS_Version" = "10" ]] || [[ "$Server_OS_Version" = "8" ]] || [[ "$Server_OS_Version" = "20" ]] || [[ "$Server_OS_Version" = "24" ]]; then
    echo "PYTHONHOME=/usr" > /usr/local/lscp/conf/pythonenv.conf
    Install_CyberCP_Runtime_Python_Requirements "/etc/cyberpanel/cyberpanel-requirments-runtime.txt"
  else
    # Uncomment and use the following lines if necessary for other OS versions
    # rsync -av --ignore-existing /usr/lib64/python3.9/ /usr/local/CyberCP/lib64/python3.9/
    # Check_Return
    :
  fi
fi

if [[ -f /usr/local/lscp/conf/pythonenv.conf ]] && grep -q '^PYTHONHOME=/usr' /usr/local/lscp/conf/pythonenv.conf 2>/dev/null; then
  if ! env PYTHONHOME=/usr PYTHONPATH= "$(command -v python3 2>/dev/null || echo /usr/bin/python3)" -c "import django" 2>/dev/null; then
    Install_CyberCP_Runtime_Python_Requirements "/etc/cyberpanel/cyberpanel-requirments-runtime.txt"
  fi
fi


chown -R cyberpanel:cyberpanel /usr/local/CyberCP/lib
chown -R cyberpanel:cyberpanel /usr/local/CyberCP/lib64 || true
}

Pre_Install_Setup_Git_URL() {
if [[ $Server_Country != "CN" ]] ; then
  Git_User="usmannasir"
  Git_Content_URL="https://raw.githubusercontent.com/${Git_User}/cyberpanel"
  Git_Clone_URL="https://github.com/${Git_User}/cyberpanel.git"
else
  Git_User="qtwrk"
  Git_Content_URL="https://gitee.com/${Git_User}/cyberpanel/raw"
  Git_Clone_URL="https://gitee.com/${Git_User}/cyberpanel.git"
fi

if [[ "$Debug" = "On" ]] ; then
  Debug_Log "Git_URL" "$Git_Content_URL"
fi
}

Configure_Default_PHP_CLI() {
local lsws_root="${LSWS_ROOT:-/usr/local/lsws}"
local php_cli_link="${PHP_CLI_LINK:-/usr/bin/php}"
local php_cli_candidate

# Keep PHP 8.0 as the first choice where it is already installed so existing
# distributions retain their current CLI default. Newer distributions no
# longer package it, so fall back to the PHP versions installed by CyberPanel.
for php_cli_candidate in \
  "$lsws_root/lsphp80/bin/php" \
  "$lsws_root/lsphp83/bin/php" \
  "$lsws_root/lsphp82/bin/php" \
  "$lsws_root/lsphp84/bin/php" \
  "$lsws_root/lsphp85/bin/php" \
  "$lsws_root/lsphp81/bin/php" \
  "$lsws_root/lsphp74/bin/php"
do
  if [[ -x "$php_cli_candidate" ]]; then
    rm -f "$php_cli_link"
    ln -s "$php_cli_candidate" "$php_cli_link"
    log_info "PHP CLI linked to $php_cli_candidate"
    return 0
  fi
done

log_error "No usable LiteSpeed PHP CLI binary was found"
return 1
}

CyberPanel_CLI_Succeeded() {
# CLI failures can exit zero, and legacy TLS failures can report success=1
# with a nonempty error. Require the complete actual printStatus contract.
python3 -c '
import json, sys
data = sys.stdin.read(1048577)
statuses = []
if len(data) <= 1048576:
    for line in data.splitlines():
        try:
            status = json.loads(line)
        except ValueError:
            continue
        if isinstance(status, dict) and "success" in status:
            statuses.append(status)
ok = (len(statuses) == 1 and type(statuses[0]["success"]) is int
      and statuses[0]["success"] == 1 and statuses[0].get("errorMessage") == "None")
sys.exit(0 if ok else 1)
'
}

Setup_Hostname_SSL() {
local hostname_value php_version php_suffix create_result ssl_result
local lsws_root="${LSWS_ROOT:-/usr/local/lsws}"
# How far this got, for the status events: skipped (the hostname does not
# resolve, nothing was tried), failed, certificate_failed (the website exists
# and the request for the certificate has failed) or issued.
Hostname_SSL_Result="skipped"
hostname_value=$(hostname --fqdn) || return 0
if [[ -z "$hostname_value" || -z "$(dig @1.1.1.1 +short "$hostname_value")" ]]; then
  return 0
fi
Hostname_SSL_Result="failed"

# Prefer the supported PHP 8.3 runtime for a new hostname website. Require
# its LSAPI executable; a CLI-only package cannot serve the website.
for php_version in 8.3 8.2 8.4 8.5 8.1 8.0 7.4; do
  php_suffix=${php_version/./}
  if [[ -f "$lsws_root/lsphp$php_suffix/bin/lsphp" && -x "$lsws_root/lsphp$php_suffix/bin/lsphp" ]]; then
    echo "$hostname_value resolves to valid IP. Setting up hostname SSL"
    if ! create_result=$(cyberpanel createWebsite --package Default --owner admin --domainName "$hostname_value" --email root@localhost --php "$php_version"); then
      log_error "Hostname website creation command failed; skipping hostname SSL"
      return 1
    fi
    if ! printf '%s' "$create_result" | CyberPanel_CLI_Succeeded; then
      log_error "Hostname website creation did not report success; skipping hostname SSL"
      return 1
    fi
    if ! ssl_result=$(cyberpanel hostNameSSL --domainName "$hostname_value"); then
      Hostname_SSL_Result="certificate_failed"
      log_error "Hostname SSL command failed"
      return 1
    fi
    if ! printf '%s' "$ssl_result" | CyberPanel_CLI_Succeeded; then
      Hostname_SSL_Result="certificate_failed"
      log_error "Hostname SSL did not report success"
      return 1
    fi
    Hostname_SSL_Result="issued"
    return 0
  fi
done

log_error "No installed executable LiteSpeed PHP runtime is available for the hostname website"
return 1
}

Set_Admin_Password() {
# Stores the admin password where root can read it and gives it to the panel.
# The panel tree is the version that was asked for (version.txt, -b), which can
# be older than this script. Its adminPass.py reads the password from the file
# when it knows how to, so that the password is not part of a command line
# other accounts on the server can see; an older one (up to 3.0.12) gets it
# the only way it takes it, on its command line for that one call, as
# --password=<password>: written as two arguments, a password that begins
# with "-" would be taken for an option and refused. The status is that of
# adminPass.py.
( umask 077; printf '%s\n' "$Admin_Pass" > /etc/cyberpanel/adminPass )
chmod 600 /etc/cyberpanel/adminPass
if grep -q -- '--password-file' /usr/local/CyberCP/plogical/adminPass.py 2>/dev/null; then
  /usr/local/CyberPanel/bin/python /usr/local/CyberCP/plogical/adminPass.py --password-file /etc/cyberpanel/adminPass
else
  /usr/local/CyberPanel/bin/python /usr/local/CyberCP/plogical/adminPass.py --password="$Admin_Pass"
fi
}

Admin_Password_Is_Set() {
# Asks the panel whether its administrator "admin" has the password that is
# the first line of /etc/cyberpanel/adminPass. The status says what was found:
#   0   "admin" has that password
#   10  the panel has no administrator "admin" (it would create one with a
#       well-known password on the first request it gets)
#   11  "admin" has another password
#   12  the check could not run; one line on the error output says why
# Any other status is a check that could not run as well. The interpreter is
# the one that has just run the tree's adminPass.py, with the same imports,
# and the password is read from the file. A database that was restarted a
# moment ago may not answer the first question: the question is put five
# times, three seconds apart.
( cd /usr/local/CyberCP && /usr/local/CyberPanel/bin/python - <<'VERIFY'
import os
import sys
import time


def could_not_run(error):
    reason = ' '.join(str(error).split())
    sys.stderr.write('The check could not run: %s: %s\n' % (type(error).__name__, reason))
    sys.exit(12)


try:
    with open('/etc/cyberpanel/adminPass', encoding='utf-8') as source:
        password = source.readline().rstrip('\r\n')
    if not password:
        raise ValueError('no password is stored in /etc/cyberpanel/adminPass')
    sys.path.append('/usr/local/CyberCP')
    os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'CyberCP.settings')
    import django
    django.setup()
    from django.db import connection
    from loginSystem.models import Administrator
    from plogical import hashPassword
except Exception as error:
    could_not_run(error)

for attempt in range(5):
    try:
        admin = Administrator.objects.filter(userName='admin').first()
        break
    except Exception as error:
        failure = error
        try:
            connection.close()
        except Exception:
            pass
        if attempt == 4:
            could_not_run(failure)
        time.sleep(3)

if admin is None:
    sys.exit(10)
sys.exit(0 if hashPassword.check_password(admin.password, password) else 11)
VERIFY
)
}

Hold_Panel() {
# The panel is not running and is not started when the server boots. A panel
# that has no administrator creates "admin" with a well-known password on the
# first request it gets, and anyone can send that request; so the panel's
# service is enabled and started only by Start_Panel, for a confirmed
# password. Two commands: the "--now" of disable is newer than the systemd of
# CentOS 7.
systemctl disable lscpd >/dev/null 2>&1
systemctl stop lscpd >/dev/null 2>&1
return 0
}

Start_Panel() {
# Starts the panel and makes it start when the server boots. Nothing is done
# for a panel whose administrator does not have a confirmed password.
if [[ "$Panel_Password_Confirmed" != "Yes" ]]; then
  return 1
fi
systemctl enable lscpd >/dev/null 2>&1
systemctl restart lscpd >/dev/null 2>&1
Panel_Started="Yes"
return 0
}

Panel_Starts_At_Boot() {
# True when the panel's service is enabled, so that the panel comes up again
# when the server boots. Start_Panel enabled it without looking at the
# result; when it is not enabled it is enabled once more and asked again.
# Only called for a run whose administrator's password was confirmed.
systemctl is-enabled lscpd >/dev/null 2>&1 && return 0
systemctl enable lscpd >/dev/null 2>&1
systemctl is-enabled lscpd >/dev/null 2>&1
}

Panel_Held_Notice() {
# Said where the run ends because of the admin password. The panel has been
# held since install.py returned, and Install_On_Exit holds it again.
echo "The panel is stopped and is not started when the server boots, because it could be signed in to with a password that is not yours."
echo -e "Once the cause is removed, this sets a password, starts the panel and makes it start at boot: adminPass 'a new password'\n"
Panel_Held_Told="Yes"
}

Post_Install_Fix_Firewalld_Boot_Order() {
log_function_start "Post_Install_Fix_Firewalld_Boot_Order"
# firewalld.service is ordered Before=/Wants= network-pre.target, while
# cloud-init-network.service (Before=sysinit.target) waits for the network
# online at runtime. systemd-networkd starts After=network-pre.target, so the
# boot deadlocks and the server has no network. Ordering dependencies cannot
# be cleared by a drop-in, so a full copy of the unit without those two lines
# is installed in /etc/systemd/system. It is a snapshot: later package changes
# to the unit are shadowed by it. Undo with:
#   rm /etc/systemd/system/firewalld.service && systemctl daemon-reload
local override="/etc/systemd/system/firewalld.service"
local stock=""
local ci_before=""
local candidate

if [[ -e "$override" ]]; then
  log_info "$override already exists, skipping firewalld boot order fix"
  log_function_end "Post_Install_Fix_Firewalld_Boot_Order"
  return 0
fi

for candidate in /usr/lib/systemd/system/firewalld.service /lib/systemd/system/firewalld.service; do
  if [[ -f "$candidate" ]]; then
    stock="$candidate"
    break
  fi
done
if [[ -z "$stock" ]]; then
  log_info "Packaged firewalld.service not found, skipping firewalld boot order fix"
  log_function_end "Post_Install_Fix_Firewalld_Boot_Order"
  return 0
fi

ci_before="$(systemctl show -p Before --value cloud-init-network.service 2>/dev/null)"
if [[ " $ci_before " != *" sysinit.target "* ]]; then
  log_info "cloud-init-network.service is not ordered before sysinit.target, skipping firewalld boot order fix"
  log_function_end "Post_Install_Fix_Firewalld_Boot_Order"
  return 0
fi

if ! grep -qxE '(Before|Wants)=network-pre\.target' "$stock"; then
  log_info "firewalld.service is not ordered around network-pre.target, skipping firewalld boot order fix"
  log_function_end "Post_Install_Fix_Firewalld_Boot_Order"
  return 0
fi

# grep -v exits 1 when it prints nothing and 2 on a read error; a unit without
# ExecStart= means the copy is truncated, and a truncated unit must never be
# put in place (an empty one would mask firewalld).
if ! {
  echo "# CyberPanel: copy of $stock without Before=/Wants=network-pre.target, to avoid a boot deadlock with cloud-init-network.service (Before=sysinit.target) that leaves the server without network. Undo: rm this file && systemctl daemon-reload"
  grep -vxE '(Before|Wants)=network-pre\.target' "$stock"
  [[ $? -le 1 ]]
} 2>/dev/null >"$override.tmp" ||
   ! grep -q '^ExecStart=' "$override.tmp" 2>/dev/null ||
   ! mv "$override.tmp" "$override" 2>/dev/null; then
  rm -f "$override.tmp"
  log_warning "Could not write $override, firewalld boot order fix not applied"
  log_function_end "Post_Install_Fix_Firewalld_Boot_Order"
  return 0
fi

sync
systemctl daemon-reload >/dev/null 2>&1
log_info "Installed $override (copy of $stock without Before=/Wants=network-pre.target) to avoid a boot deadlock with cloud-init"
log_function_end "Post_Install_Fix_Firewalld_Boot_Order"
return 0
}

Check_Boot_Order() {
log_function_start "Check_Boot_Order"
# Pure check before the reboot prompt: never changes the system, never fails
# the install.
local warned="No"
local ci_before=""
local fw_before=""
local cycle_lines=""

if ! command -v systemctl >/dev/null 2>&1; then
  log_function_end "Check_Boot_Order"
  return 0
fi

if systemctl is-enabled firewalld >/dev/null 2>&1; then
  ci_before="$(systemctl show -p Before --value cloud-init-network.service 2>/dev/null)"
  fw_before="$(systemctl show -p Before --value firewalld.service 2>/dev/null)"
  if [[ " $ci_before " == *" sysinit.target "* && " $fw_before " == *" network-pre.target "* ]]; then
    echo -e "\n\e[31mWARNING: firewalld is ordered before network-pre.target, while cloud-init's network stage runs before sysinit.target.\033[39m"
    echo -e "\e[31mThe server will likely have NO network after reboot.\033[39m"
    echo "Suggested fix: create /etc/systemd/system/firewalld.service as a copy of the packaged unit without the Before=network-pre.target and Wants=network-pre.target lines, then run: systemctl daemon-reload"
    log_warning "firewalld is ordered before network-pre.target while cloud-init-network.service runs before sysinit.target; the server will likely have no network after reboot"
    warned="Yes"
  fi
fi

if command -v systemd-analyze >/dev/null 2>&1; then
  echo "Checking boot order..."
  cycle_lines="$(timeout 60 systemd-analyze verify --man=no default.target </dev/null 2>&1 | grep -iE 'ordering cycle|to break ordering cycle|deleted to break' | head -n 20)"
  if [[ -n "$cycle_lines" ]]; then
    echo -e "\n\e[31msystemd reports an ordering cycle in the boot transaction; check before rebooting:\033[39m"
    echo "$cycle_lines"
    log_warning "systemd reports an ordering cycle in the boot transaction"
    warned="Yes"
  fi
fi

if [[ "$warned" = "Yes" ]]; then
  echo -e "\e[31mDo NOT reboot until this is resolved, or make sure you have out-of-band console access (your provider's recovery/VNC console).\033[39m\n"
fi
log_function_end "Check_Boot_Order"
return 0
}

Post_Install_Tweak() {
log_function_start "Post_Install_Tweak"
log_info "Applying post-installation tweaks and configurations"
if [[ -d /etc/pure-ftpd/conf ]]; then
  echo "yes" >/etc/pure-ftpd/conf/ChrootEveryone
  systemctl restart pure-ftpd-mysql
fi

if [[ -f /etc/pure-ftpd/pure-ftpd.conf ]]; then
  sed -i 's|NoAnonymous                 no|NoAnonymous                 yes|g' /etc/pure-ftpd/pure-ftpd.conf
fi

sed -i "s|lsws-5.3.8|lsws-$LSWS_Stable_Version|g" /usr/local/CyberCP/serverStatus/serverStatusUtil.py
sed -i "s|lsws-5.4.2|lsws-$LSWS_Stable_Version|g" /usr/local/CyberCP/serverStatus/serverStatusUtil.py
sed -i "s|lsws-5.3.5|lsws-$LSWS_Stable_Version|g" /usr/local/CyberCP/serverStatus/serverStatusUtil.py


if [[ ! -f /usr/bin/cyberpanel_utility ]]; then
  wget -q -O /usr/bin/cyberpanel_utility https://cyberpanel.sh/misc/cyberpanel_utility.sh
  chmod 700 /usr/bin/cyberpanel_utility
fi

rm -rf /etc/profile.d/cyberpanel*
curl --silent -o /etc/profile.d/cyberpanel.sh https://cyberpanel.sh/?banner 2>/dev/null
chmod 700 /etc/profile.d/cyberpanel.sh
mkdir -p /etc/opendkim

# The command that sets a new admin password later. Only a password the panel
# took is stored, and only then is the panel started and made to start at boot.
cat > /usr/bin/adminPass <<'ADMINPASS'
if /usr/local/CyberPanel/bin/python /usr/local/CyberCP/plogical/adminPass.py --password "$@"; then
  ( umask 077; printf '%s\n' "$*" > /etc/cyberpanel/adminPass )
  systemctl enable lscpd >/dev/null 2>&1
  systemctl restart lscpd
else
  echo "The password was not set, and the panel was left as it was."
  exit 1
fi
ADMINPASS
chmod 700 /usr/bin/adminPass

if ! Set_Admin_Password; then
  echo -e "\nThe admin password could not be set in the panel, so the installation is not complete."
  Panel_Held_Notice
  log_error "The admin password could not be set in the panel"
  Fail_Install panel_setup
fi
Admin_Password_Is_Set
case $? in
  0) Panel_Password_Confirmed="Yes" ;;
  10 | 11)
    echo -e "\nCyberPanel was installed, but its administrator does not have the password of this installation."
    Panel_Held_Notice
    log_error "The panel's administrator does not have the password of this installation"
    Fail_Install panel_setup
    ;;
  *)
    echo -e "\nCyberPanel was installed, but it could not be checked that its administrator has the password of this installation."
    Panel_Held_Notice
    log_error "It could not be checked that the panel's administrator has the password of this installation"
    Fail_Install panel_setup
    ;;
esac

Configure_Default_PHP_CLI || return 1

if [[ "$Server_OS" = "CentOS" ]] ; then
#all centos 7/8 post change goes here

  sed -i 's|error_reporting = E_ALL \&amp; ~E_DEPRECATED \&amp; ~E_STRICT|error_reporting = E_ALL \& ~E_DEPRECATED \& ~E_STRICT|g' /usr/local/lsws/{lsphp72,lsphp73}/etc/php.ini
#fix php.ini &amp; issue
  sed -i 's|/usr/local/lsws/bin/lswsctrl restart|systemctl restart lsws|g' /var/spool/cron/root

  if [[ "$Server_OS_Version" = "7" ]] ; then
  #all centos 7 specific post change goes here
    if ! yum list installed lsphp74-devel ; then
      yum install -y lsphp74-devel
    fi
    if [[ ! -f /usr/local/lsws/lsphp74/lib64/php/modules/zip.so ]] ; then
      if yum list installed libzip-devel >/dev/null 2>&1 ; then
        yum remove -y libzip-devel
      fi
      yum install -y https://cyberpanel.sh/misc/libzip-0.11.2-6.el7.psychotic.x86_64.rpm
      yum install -y https://cyberpanel.sh/misc/libzip-devel-0.11.2-6.el7.psychotic.x86_64.rpm
      yum install lsphp74-devel
      if [[ ! -d /usr/local/lsws/lsphp74/tmp ]]; then
        mkdir /usr/local/lsws/lsphp74/tmp
      fi
      /usr/local/lsws/lsphp74/bin/pecl channel-update pecl.php.net
      /usr/local/lsws/lsphp74/bin/pear config-set temp_dir /usr/local/lsws/lsphp74/tmp
      if /usr/local/lsws/lsphp74/bin/pecl install zip ; then
        echo "extension=zip.so" >/usr/local/lsws/lsphp74/etc/php.d/20-zip.ini
        chmod 755 /usr/local/lsws/lsphp74/lib64/php/modules/zip.so
      else
        echo -e "\nlsphp74-zip compilation failed..."
      fi
    #fix compile lsphp74-zip on centos 7
    fi
  fi

  if [[ "$Server_OS_Version" = "8" ]] ; then
  #all centos 8 specific post change goes here
  :
  fi

elif [[ "$Server_OS" = "Ubuntu" ]] ; then
#all ubuntu 18/20 post change goes here
  sed -i 's|/usr/local/lsws/bin/lswsctrl restart|systemctl restart lsws|g' /var/spool/cron/crontabs/root
  if [[ ! -f /usr/sbin/ipset ]] ; then
    ln -s /sbin/ipset /usr/sbin/ipset
  fi

  if [[ "$Server_OS_Version" = "18" ]] ; then
    #all ubuntu 18 specific post change goes here
    :
  fi

  if [[ "$Server_OS_Version" = "20" ]] ; then
    #all ubuntu 20 specific post change goes here
    :
  fi

elif [[ "$Server_OS" = "openEuler" ]] ; then
  sed -i 's|error_reporting = E_ALL \&amp; ~E_DEPRECATED \&amp; ~E_STRICT|error_reporting = E_ALL \& ~E_DEPRECATED \& ~E_STRICT|g' /usr/local/lsws/{lsphp72,lsphp73}/etc/php.ini
  #fix php.ini &amp; issue
  sed -i 's|/usr/local/lsws/bin/lswsctrl restart|systemctl restart lsws|g' /var/spool/cron/root
fi

if [[ "$Server_Edition" = "OLS" ]]; then
  Word="OpenLiteSpeed"
else
  Word="LiteSpeed Enterprise"
  sed -i 's|Include /usr/local/lsws/conf/rules.conf||g' /usr/local/lsws/conf/modsec.conf
fi

Start_Panel
/usr/local/lsws/bin/lswsctrl stop >/dev/null 2>&1
systemctl stop lsws >/dev/null 2>&1
systemctl start lsws >/dev/null 2>&1
echo -e "\nFinalizing...\n"
echo -e "Cleaning up...\n"
log_info "Cleaning up temporary installation files"
rm -rf /root/cyberpanel

if [[ "$Server_Country" = "CN" ]] ; then
Post_Install_CN_Replacement
fi

Install_Step hostname_ssl

# If valid hostname is set that resolves externally we can issue an ssl. This will create the hostname as a website so we can issue the SSL and do our first login without SSL warnings or exceptions needed.
Setup_Hostname_SSL || return 1


}

Post_Install_CN_Replacement() {
sed -i 's|wp core download|wp core download https://cyberpanel.sh/wordpress.org/latest.tar.gz|g' /usr/local/CyberCP/plogical/applicationInstaller.py
sed -i 's|https://raw.githubusercontent.com/|https://cyberpanel.sh/raw.githubusercontent.com/|g' /usr/local/CyberCP/plogical/applicationInstaller.py
sed -i 's|wp plugin install litespeed-cache|wp plugin install  https://cyberpanel.sh/downloads.wordpress.org/plugin/litespeed-cache.zip|g' /usr/local/CyberCP/plogical/applicationInstaller.py

sed -i 's|https://www.litespeedtech.com/|https://cyberpanel.sh/www.litespeedtech.com/|g' /usr/local/CyberCP/serverStatus/serverStatusUtil.py
sed -i 's|http://license.litespeedtech.com/|https://cyberpanel.sh/license.litespeedtech.com/|g' /usr/local/CyberCP/serverStatus/serverStatusUtil.py
}

Read_Admin_Password_File

Check_Usage "$@"

if [[ -n "$Admin_Pass_File_Problem" ]]; then
  echo -e "\n$Admin_Pass_File_Problem\n" >&2
  exit 2
fi

Mask_Arguments "$@"

echo -e "\nInitializing...\n"
log_info "============================================="
log_info "CyberPanel installation script started"
log_info "Script version: $Panel_Version.$Panel_Build"
log_info "Script arguments: ${Logged_Arguments[*]}"
log_info "============================================="

if [[ "$*" = *"--debug"* ]] ; then
  Debug="On"
  find /var/log -name 'cyberpanel_debug_*' -exec rm {} +
  Random_Log_Name=$(head /dev/urandom | tr -dc A-Za-z0-9 | head -c 5)
  echo -e "$(date)" > "/var/log/cyberpanel_debug_$(date +"%Y-%m-%d")_${Random_Log_Name}.log"
  chmod 600 "/var/log/cyberpanel_debug_$(date +"%Y-%m-%d")_${Random_Log_Name}.log"
fi

Set_Default_Variables

Check_Root

Check_Server_IP "$@"

Check_OS

Check_Virtualization

Check_Panel

Check_Process

Check_Provider

Check_Argument "$@"

if [[ $Silent = "On" ]]; then
  Argument_Mode
else
  Interactive_Mode
fi

Use_Admin_Password_File

# Answers that cannot be used are the only reason for a failure here.
Install_Fail_Code="invalid_input"
Validate_Remote_MySQL || exit 1
Install_Fail_Code=""

Time_Count="0"

Install_Step repositories

Pre_Install_Setup_Repository

Pre_Install_Setup_Git_URL

Install_Step system_update

Pre_Install_Required_Components

Install_Step python_env

Pre_Install_Python_Environment

Install_Step download_panel

Pre_Install_Get_Panel_Source

Pre_Install_System_Tweak

Install_Step web_server

Panel_Installing="Yes"
Main_Installation
#Python install in here. It closes web_server and writes the steps up to panel.

# A tree up to 3.0.13 enables the panel's service in install.py whatever it is
# told, and an older one may have started it.
Hold_Panel

# install.py has installed and enabled firewalld; fix its boot order before any
# later step can end the run, as a reboot after a failed run must still have network.
Post_Install_Fix_Firewalld_Boot_Order

Install_Step finishing

if [[ "$Memcached" = "On" ]] ; then
  Post_Install_Addon_Memcached
fi

if [[ "$Redis" = "On" ]] ; then
  Post_Install_Addon_Redis
fi

Post_Install_Required_Components

Post_Install_PHP_Session_Setup

Post_Install_PHP_TimezoneDB

Post_Install_Regenerate_Cert

Post_Install_Start_Web_Terminal

Post_Install_Regenerate_Webadmin_Console_Passwd

Post_Install_Setup_Watchdog

Post_Install_Setup_Utility

Post_Install_Tweak || exit 1

Post_Install_Display_Final_Info
