#!/bin/bash

#set -e -o pipefail
#set -x
#set -u

#CyberPanel installer script for CentOS 7, CentOS 8, CloudLinux 7, AlmaLinux 8, AlmaLinux 9, AlmaLinux 10, RockyLinux 8, Ubuntu 18.04, Ubuntu 20.04, Ubuntu 20.10, Ubuntu 22.04, Ubuntu 24.04, Ubuntu 24.04.3, Ubuntu 26.04, openEuler 20.03 and openEuler 22.03
#For whoever may edit this script, please follow:
#Please use Pre_Install_xxx() and Post_Install_xxx() if you want to something respectively before or after the panel installation
#and update below accordingly
#Please use variable/functions name as MySomething or My_Something, and please try not to use too-short abbreviation :)
#Please use On/Off,  True/False, Yes/No.

Sudo_Test=$(set)
#for SUDO check

# Automated root sessions such as console and guest-agent runs may not provide
# HOME. Git and Composer both require the root home during an upgrade.
export HOME=/root

Check_CSF_Migration() {
  [[ -e /etc/csf || -L /etc/csf ]] || return 0
  # Imunify360 puts its imunify_allow.conf there on every server; that file alone is not CSF.
  if [[ ! -L /etc/csf && "$(ls -A /etc/csf 2>/dev/null)" = "imunify_allow.conf" ]] &&
     ! ls -d /usr/local/csf /usr/sbin/csf /usr/sbin/lfd 2>/dev/null | grep -q .; then
    return 0
  fi
  local preserve=0 argument
  for argument in "$@"; do
    [[ "$argument" = "--preserve-csf" ]] && preserve=1
  done
  if [[ "$preserve" -ne 1 ]]; then
    echo "Upgrade stopped: CSF files were detected. Nothing was changed and CSF has not been removed. Without --preserve-csf an upgrade needs a reviewed manual firewall migration first. To upgrade and keep CSF, run this in a terminal as root: sh <(curl https://raw.githubusercontent.com/usmannasir/cyberpanel/stable/preUpgrade.sh || wget -O - https://raw.githubusercontent.com/usmannasir/cyberpanel/stable/preUpgrade.sh) --preserve-csf" >&2
    exit 1
  fi
  [[ "$EUID" -eq 0 ]] || { echo 'CSF preservation requires root.' >&2; exit 1; }
  export CYBERPANEL_CSF_STATE
  # Package hooks must report restart needs without restarting firewall daemons.
  export NEEDRESTART_MODE=l
  CYBERPANEL_CSF_STATE=$(mktemp -d /root/cyberpanel-csf-preserve.XXXXXXXX) || exit 1
  chmod 700 "$CYBERPANEL_CSF_STATE" || exit 1
  CSF_PRESERVATION_HELPER="$CYBERPANEL_CSF_STATE/cyberpanel_firewall_migration.py"
  # Bootstrap before package/service/source changes, using the official current
  # preservation contract. Older target branches without support still fail closed.
  curl -fsSL --retry 2 --connect-timeout 15 --max-time 90 \
    https://raw.githubusercontent.com/usmannasir/cyberpanel/stable/cyberpanel_firewall_migration.py \
    -o "$CSF_PRESERVATION_HELPER" || exit 1
  chmod 600 "$CSF_PRESERVATION_HELPER" || exit 1
  python3 "$CSF_PRESERVATION_HELPER" prepare "$CYBERPANEL_CSF_STATE" || exit 1
  echo "Preserving existing CSF policy and integration. Recovery files: $CYBERPANEL_CSF_STATE"
  trap CSF_Preservation_Exit EXIT
}

Check_CSF_Target_Support() {
  [[ -n "${CYBERPANEL_CSF_STATE:-}" ]] || return 0
  local target_helper="$CYBERPANEL_CSF_STATE/target-firewall-helper.py"
  curl -fsSL --retry 2 --connect-timeout 15 --max-time 90 \
    "https://raw.githubusercontent.com/usmannasir/cyberpanel/${Branch_Name}/cyberpanel_firewall_migration.py" \
    -o "$target_helper" || return 1
  if ! grep -qx 'CSF_PRESERVATION_VERSION = 1' "$target_helper"; then
    echo "Target $Branch_Name does not support CSF preservation; no upgrade package or source changes were made." >&2
    return 1
  fi
  python3 "$target_helper" verify "$CYBERPANEL_CSF_STATE"
}

Verify_CSF_Preservation() {
  [[ -n "${CYBERPANEL_CSF_STATE:-}" ]] || return 0
  python3 "$CSF_PRESERVATION_HELPER" verify "$CYBERPANEL_CSF_STATE"
}

CSF_Preservation_Exit() {
  local status=$?
  trap - EXIT
  Release_Unused_OLS_Holds
  if ! Verify_CSF_Preservation; then
    echo "CSF preservation verification failed. Review $CYBERPANEL_CSF_STATE from a console; no automatic firewall reset was performed." >&2
    status=1
  fi
  exit "$status"
}

Set_Default_Variables() {

# Set to 1 when a required upgrade stage fails. A responding panel alone
# cannot establish that source, dependencies and runtime work completed.
UPGRADE_FAILED=0

# Clear old log files
echo -e "Clearing old log files..."
rm -f /var/log/cyberpanel_upgrade_debug.log
rm -f /var/log/installLogs.txt
rm -f /var/log/upgradeLogs.txt

# Initialize new debug log
echo -e "\n\n========================================" > /var/log/cyberpanel_upgrade_debug.log
echo -e "[$(date +"%Y-%m-%d %H:%M:%S")] Starting CyberPanel Upgrade Script" >> /var/log/cyberpanel_upgrade_debug.log
echo -e "[$(date +"%Y-%m-%d %H:%M:%S")] Old log files have been cleared" >> /var/log/cyberpanel_upgrade_debug.log
echo -e "========================================\n" >> /var/log/cyberpanel_upgrade_debug.log

export LC_CTYPE=en_US.UTF-8
echo -e "\nFetching latest data from CyberPanel server...\n"
echo -e "This may take few seconds..."

Server_Country="Unknown"
Server_OS=""
Server_OS_Version=""
Server_Provider='Undefined'

parse_panel_version() {
  local version_data="$1"
  Panel_Version=$(printf '%s' "$version_data" | sed -n 's/.*"version"[[:space:]]*:[[:space:]]*"\([0-9][0-9.]*\)".*/\1/p')
  Panel_Build=$(printf '%s' "$version_data" | sed -n 's/.*"build"[[:space:]]*:[[:space:]]*"\{0,1\}\([0-9][0-9]*\)"\{0,1\}.*/\1/p')
  [[ "$Panel_Version" =~ ^[0-9]+\.[0-9]+$ && "$Panel_Build" =~ ^[0-9]+$ ]]
}

Temp_Value=$(curl --silent --max-time 30 -4 https://cyberpanel.net/version.txt)
if ! parse_panel_version "$Temp_Value"; then
  echo -e "\nUnable to fetch a valid CyberPanel version."
  echo -e "\nPlease try again in a few moments."
  exit 1
fi

Branch_Name="v${Panel_Version}.${Panel_Build}"
Base_Number="1.9.3"

Git_User=""
Git_Content_URL=""
Git_Clone_URL=""

MySQL_Version=$(mysql -V | grep -P '\d+.\d+.\d+' -o)
MySQL_Password=$(cat /etc/cyberpanel/mysqlPassword)


LSWS_Latest_URL="https://cyberpanel.sh/update.litespeedtech.com/ws/latest.php"
LSWS_Tmp=$(curl --silent --max-time 30 -4 "$LSWS_Latest_URL")
LSWS_Stable_Line=$(echo "$LSWS_Tmp" | grep "LSWS_STABLE")
LSWS_Stable_Version=$(expr "$LSWS_Stable_Line" : '.*LSWS_STABLE=\(.*\) BUILD .*')
#grab the LSWS latest stable version.

Debug_Log2 "Starting Upgrade...1"

rm -rf /root/cyberpanel_upgrade_tmp
mkdir -p /root/cyberpanel_upgrade_tmp
cd /root/cyberpanel_upgrade_tmp || exit
}

Debug_Log() {
echo -e "\n${1}=${2}\n" >>  "/var/log/cyberpanel_debug_upgrade_$(date +"%Y-%m-%d")_${Random_Log_Name}.log"
}

Debug_Log2() {
echo -e "\n${1}" >> /var/log/upgradeLogs.txt
}

Check_Root() {
echo -e "\nChecking root privileges..."
  if echo "$Sudo_Test" | grep SUDO >/dev/null; then
    echo -e "\nYou are using SUDO, please run as root user...\n"
    echo -e "\nIf you don't have direct access to root user, please run \e[31msudo su -\e[39m command (do NOT miss the \e[31m-\e[39m at end or it will fail) and then run installation command again."
    exit
  fi

  if [[ $(id -u) != 0 ]] >/dev/null; then
    echo -e "\nYou must run as root user to install CyberPanel...\n"
    echo -e "or run the following command: (do NOT miss the quotes)"
    echo -e "\e[31msudo su -c \"sh <(curl https://cyberpanel.sh || wget -O - https://cyberpanel.sh)\"\e[39m"
    exit 1
  else
    echo -e "\nYou are running as root...\n"
  fi
}

# Releases before 3.0.8 added a mail TLS block to dovecot.conf for every new
# website, also when the website had no certificate yet. Dovecot cannot load
# that file again (the running daemon still has its older copy), so mail stops
# at its next restart. Removes only such blocks, exactly as CyberPanel wrote
# them, whose certificate or key file is missing; keeps a dated copy and puts
# the file back unchanged unless Dovecot then accepts it.
Repair_Dovecot_Missing_SNI() {
  local conf="${DOVECOT_CONF:-/etc/dovecot/dovecot.conf}" root="${DOVECOT_SNI_ROOT:-}"
  local backup repaired names
  [[ -f "$conf" && ! -L "$conf" ]] || return 1
  repaired=$(mktemp) || return 1
  names=$(mktemp) || { rm -f "$repaired"; return 1; }
  if ! awk -v root="$root" -v names="$names" '
    function missing(path) { return system("test -f \"" root path "\" && test -r \"" root path "\"") != 0 }
    function flush(   i) { for (i = 1; i <= n; i++) print held[i]; n = 0; name = "" }
    name == "" && $1 == "local_name" && NF == 3 && $3 == "{" && $2 ~ /^[A-Za-z0-9][A-Za-z0-9.-]*$/ {
      name = $2; n = 1; held[1] = $0; cert = key = ""; extra = 0; next
    }
    name != "" {
      held[++n] = $0; line = $0; gsub(/[ \t]/, "", line)
      live = "/etc/letsencrypt/live/" name
      if (line == "ssl_cert=<" live "/fullchain.pem" || line == "ssl_server_cert_file=" live "/fullchain.pem") cert = live "/fullchain.pem"
      else if (line == "ssl_key=<" live "/privkey.pem" || line == "ssl_server_key_file=" live "/privkey.pem") key = live "/privkey.pem"
      else if (line == "}") {
        if (!extra && n == 4 && cert != "" && key != "" && (missing(cert) || missing(key))) { print name > names; n = 0; name = "" }
        else flush()
      }
      else { extra = 1; if (n > 4) flush() }
      next
    }
    { print }
    END { flush() }' "$conf" > "$repaired" || [[ ! -s "$names" ]]; then
    rm -f "$repaired" "$names"; return 1
  fi
  backup="$conf.cyberpanel-$(date +%Y%m%d%H%M%S).before-tls-repair"
  if ! cp -p "$conf" "$backup"; then rm -f "$repaired" "$names"; return 1; fi
  # Rewrite in place: owner, mode and SELinux label of dovecot.conf stay as they are.
  cat "$repaired" > "$conf"
  if doveconf -c "$conf" -n -x >/dev/null 2>&1; then
    echo "Mail configuration repaired: removed the TLS settings of websites that have no certificate ($(sort -u "$names" | tr '\n' ' ' | sed 's/ $//')) from $conf; previous file kept as $backup."
    rm -f "$repaired" "$names"
    return 0
  fi
  cat "$backup" > "$conf"
  rm -f "$repaired" "$names" "$backup"
  return 1
}

# dpkg asks before it replaces a configuration file the administrator changed.
# Without a terminal that question fails the package after its maintainer script
# has stopped the service, and nothing starts it again. Every CyberPanel install
# on Ubuntu changes MariaDB's 50-server.cnf, so a waiting MariaDB update left the
# database, the panel and every database-driven website stopped. Every package
# command of this upgrade, the Python upgrader's included, therefore keeps
# changed configuration files, as the main package upgrade always did.
# Database packages that an earlier run left unconfigured that way are
# configured first, which starts the database again before the checks below
# need it. Any other unfinished package is configured by the upgrade's first
# package command, after its checks: OpenLiteSpeed's package scripts, for one,
# would restart it outside the upgrade's control.
Keep_Changed_Package_Config_Files() {
  command -v dpkg >/dev/null 2>&1 && command -v apt-get >/dev/null 2>&1 || return 0
  local config=/etc/cyberpanel/upgrade-apt.conf pending
  if [[ -z "${APT_CONFIG:-}" ]]; then
    printf '%s\n' '// Read only by the CyberPanel upgrade (APT_CONFIG): keep changed configuration files.' \
      'Dpkg::Options { "--force-confdef"; "--force-confold"; };' > "$config.new" &&
      mv -f "$config.new" "$config" && export APT_CONFIG="$config"
  fi
  # Status unpacked, half-configured or waiting for triggers.
  pending=$(dpkg-query -W -f='${db:Status-Abbrev} ${Package}\n' 2>/dev/null |
    awk '$1 ~ /^.[UFWt]/ && $2 ~ /^(mariadb-|mysql-|libmariadb|libmysqlclient|galera-)/ {print $2}')
  if [[ -n "$pending" ]]; then
    echo "Finishing database packages left unconfigured, keeping changed configuration files:" $pending
    DEBIAN_FRONTEND=noninteractive dpkg --force-confdef --force-confold --configure $pending < /dev/null ||
      echo "WARNING: dpkg could not configure them (another package job may be running); the database may still be stopped." >&2
  fi
  return 0
}

Check_Upgrade_Services() {
  UPGRADE_ACTIVE_SERVICES=()
  local service
  # Preserve the set of services the host was actually using; optional mail,
  # DNS and FTP installations must not become new upgrade requirements.
  for service in lscpd lshttpd lsws openlitespeed mariadb mysql mysqld postfix dovecot pdns powerdns pure-ftpd pure-ftpd-mysql; do
    if systemctl is-active --quiet "$service"; then
      UPGRADE_ACTIVE_SERVICES+=("$service")
      if [[ "$service" = "dovecot" ]]; then
        # A running Dovecot can still have invalid, not-yet-reloaded config.
        # Detect that before package work or upgrade restarts stop working mail.
        # The one known cause left by older releases is repaired first.
        if ! command -v doveconf >/dev/null 2>&1 ||
            { ! doveconf -n -x >/dev/null 2>&1 && ! Repair_Dovecot_Missing_SNI && ! doveconf -n -x >/dev/null; }; then
          echo 'Upgrade stopped: the running Dovecot configuration cannot be reloaded. Repair the reported configuration error before upgrading; mail has not been restarted.' >&2
          return 1
        fi
      fi
    elif [[ "$service" = "dovecot" ]] && systemctl is-failed --quiet dovecot &&
        command -v doveconf >/dev/null 2>&1 && ! doveconf -n -x >/dev/null 2>&1; then
      # Mail that already failed because of those blocks (older releases
      # restarted Dovecot right after writing them) starts again at the
      # upgrade's mail restarts. It does not become an upgrade requirement.
      Repair_Dovecot_Missing_SNI || true
    fi
  done
  return 0
}

Verify_Upgrade_Services() {
  local service failed=0
  for service in "${UPGRADE_ACTIVE_SERVICES[@]}"; do
    if ! systemctl is-active --quiet "$service"; then
      echo "ERROR: $service was running before the upgrade but is now unavailable. Check its service logs before treating this upgrade as complete." >&2
      failed=1
    fi
  done
  return "$failed"
}

Check_Server_IP() {
echo -e "Checking server location...\n"

Server_Country=$(curl --silent --max-time 10 -4 https://cyberpanel.sh/?country)
if [[ ${#Server_Country} != "2" ]] ; then
  Server_Country="Unknown"
fi

if [[ "$Debug" = "On" ]] ; then
  Debug_Log "Server_Country" "$Server_Country"
fi

if [[ "$*" = *"--mirror"* ]] ; then
  Server_Country="CN"
  echo -e "Forced to use mirror server due to --mirror argument...\n"
fi

if [[ "$Server_Country" = *"CN"* ]] ; then
  Server_Country="CN"
  echo -e "Setting up to use mirror server...\n"
fi
}

OLS_Pinned_Helper() {
  local target="$1" name="$2" pin="$3" url="$4"
  if cp "/usr/local/CyberCP/plogical/$name" "$target" 2>/dev/null &&
      printf '%s  %s\n' "$pin" "$target" | sha256sum --check --status; then
    return 0
  fi
  curl -fsSL --connect-timeout 5 --max-time 20 -H 'Accept: application/vnd.github.raw+json' "$url" -o "$target" &&
    printf '%s  %s\n' "$pin" "$target" | sha256sum --check --status
}

# An error that OpenLiteSpeed confines to one website (a PHP version that is no
# longer installed, a syntax error in that website's own file) was there before
# the upgrade and leaves the server running. Prints the errors that are not of
# that kind; plogical/olsStockClassifier.py holds the same rule for the upgrader.
OLS_Blocking_Errors() {
  local line
  local site='\[config:server:vhosts:vhost:[^]:[:space:]]+'
  local file='\[PlainConf\] \[virtualHostConfig:\] .* in (file )?/[^[:space:]:]+:[0-9]+[[:space:]]*$'
  local missing='Path for vhost config is invalid: /[^[:space:]]+[[:space:]]*$'
  # Braces that do not pair up by the end of a website's file: no line number,
  # and the bracket after [PlainConf] names the block left open, e.g. [context:/].
  local braces="\[PlainConf\] \[.*\] parseFile find '\{' and '\}' do not match in the end of file /[^[:space:],]+, rootTag virtualHostConfig\.?[[:space:]]*$"
  while IFS= read -r line; do
    if [[ "$line" == *'[FATAL]'* || "$line" == *'incompatible OpenLiteSpeed core ABI'* ]]; then
      printf '%s\n' "$line"
    elif [[ "$line" == *'[ERROR]'* ]] &&
         ! [[ "$line" =~ $site || "$line" =~ $file || "$line" =~ $missing || "$line" =~ $braces ]]; then
      printf '%s\n' "$line"
    fi
  done <<< "$1"
}

# Whether a native configuration test (status, output) must stop the upgrade.
# OpenLiteSpeed ends with 1 after warnings and with 2 after any error, a
# website's included: status 2 is accepted only with a website error behind it.
OLS_Validation_Refused() {
  [[ -n "$(OLS_Blocking_Errors "$2")" ]] && return 0
  [[ "$1" -le 1 ]] && return 1
  [[ "$1" -eq 2 && "$2" == *'[ERROR]'* ]] && return 1
  return 0
}

OLS_Custom_Config_Test() (
  local work pin blob
  pin=43e8eb91da6c6c24e5d70a434f7028c156293ee5e843cc57a974331a6e9582eb
  blob=8478aef232f726b192df8bc1a5364c6456adb760
  work=$(mktemp -d) || exit 78
  trap 'rm -rf -- "$work"' EXIT
  if ! OLS_Pinned_Helper "$work/olsNativeValidation.py" olsNativeValidation.py "$pin" \
       "https://api.github.com/repos/usmannasir/cyberpanel/git/blobs/$blob" &&
     ! OLS_Pinned_Helper "$work/olsNativeValidation.py" olsNativeValidation.py "$pin" \
       https://raw.githubusercontent.com/usmannasir/cyberpanel/stable/plogical/olsNativeValidation.py; then
    echo 'Cannot obtain the checksum-verified native OLS validation helper.' >&2
    exit 78
  fi
  python3 -IB "$work/olsNativeValidation.py" "$1"
)

OLS_Recovery_Hint() (
  local core="$1" status="$2" output="$3" work method file mode
  local wrapper=install-module-2.5.7-r9.sh
  local checksum=45390adf477eff7cc0ff1a9d03c98f7fe88b45758708aa0243196e855e1699e9
  if [[ "$output" == *'incompatible OpenLiteSpeed core ABI'* ]]; then
    method=stock_recovery_hint
    file=olsStockClassifier.py
    mode=--repair-stock-module
    wrapper=install-module-2.5.7-jammy-r1.sh
    checksum=ca12625c2b33cf9e70fb9c88c91e13fbe60ec77240f6ea8a5a48a8b27efb7481
  elif [[ "$output" == *'[PlainConf] [adminConfig:] Not support ['* ]]; then
    method=recovery_hint
    file=olsParserRecovery.py
    mode=--repair-webadmin-parser
  else
    return 0
  fi
  work=$(mktemp -d) || return 0
  trap 'rm -rf -- "$work"' EXIT
  OLS_Pinned_Helper "$work/olsParserRecovery.py" olsParserRecovery.py \
    26bf65c5744286f5dcc85fef1b1f59372ced87a004d9efd20ad5217d8b19ef4f \
    https://cyberpanel.net/ols-parser-classifier-2.5.7-r5.py || return 0
  if [[ "$file" == olsStockClassifier.py ]]; then
    OLS_Pinned_Helper "$work/$file" "$file" f7efa2ae9aed187deda899411734a0ca97a8e5bc1e92073b90cf534fee38caa6 \
      https://cyberpanel.net/ols-stock-classifier-2.5.7-jammy-r1.py || return 0
  fi
  printf '%s\n' "$output" | python3 -IB -c '
import os, runpy, sys
sys.path.insert(0, os.path.dirname(sys.argv[1]))
hint = runpy.run_path(sys.argv[1])[sys.argv[4]](sys.argv[2], int(sys.argv[3]), sys.stdin.read())
if hint:
    print("Download https://cyberpanel.net/%s and verify SHA256 %s." % tuple(sys.argv[5:7]))
    print("Then run bash %s %s and retry the upgrade." % (sys.argv[5], sys.argv[7]))
' "$work/$file" "$core" "$status" "$method" "$wrapper" "$checksum" "$mode"
)

# The checksum-verified OpenLiteSpeed state classifier
# (plogical/olsStockClassifier.py), written to the path given.
OLS_Classifier() {
  local pin=ea61449efcba1a63823f7c67bbb2d7e10f9e8d3eaf428f575bd02faa438c30dc
  local blob=a9fcc3f101792f5ee97e0c162880776e9136a363
  OLS_Pinned_Helper "$1" olsStockClassifier.py "$pin" \
      "https://api.github.com/repos/usmannasir/cyberpanel/git/blobs/$blob" ||
    OLS_Pinned_Helper "$1" olsStockClassifier.py "$pin" \
      https://raw.githubusercontent.com/usmannasir/cyberpanel/stable/plogical/olsStockClassifier.py
}

# A package update can replace only the core and leave the CyberPanel module,
# which then disables itself. The bundle transaction of this upgrade restores
# the core. Status 0: repairable; anything else: the reason is on stdout.
OLS_Split_State() (
  local core="$1" status="$2" output="$3" work
  work=$(mktemp -d) || exit 78
  trap 'rm -rf -- "$work"' EXIT
  if ! OLS_Pinned_Helper "$work/olsParserRecovery.py" olsParserRecovery.py \
       26bf65c5744286f5dcc85fef1b1f59372ced87a004d9efd20ad5217d8b19ef4f \
       https://cyberpanel.net/ols-parser-classifier-2.5.7-r5.py ||
     ! OLS_Classifier "$work/olsStockClassifier.py"; then
    echo 'Cannot obtain the checksum-verified OpenLiteSpeed state classifier. Check access to github.com and cyberpanel.net, then run the upgrade again.'
    exit 78
  fi
  printf '%s\n' "$output" | python3 -IB "$work/olsStockClassifier.py" --split-state "$core" "$status" /etc/os-release
)

# An earlier CyberPanel version declared the CyberPanel module on a server that
# never received it; the vendor core cannot load it. The upgrade installs the
# module where a CyberPanel build exists and otherwise removes the declaration.
# Status 0: that state; 3: not that state; anything else: the reason is on stdout.
OLS_Stale_Module_Stanza() (
  local core="$1" status="$2" output="$3" work
  work=$(mktemp -d) || exit 78
  trap 'rm -rf -- "$work"' EXIT
  if ! OLS_Classifier "$work/olsStockClassifier.py"; then
    echo 'Cannot obtain the checksum-verified OpenLiteSpeed state classifier. Check access to github.com, then run the upgrade again.'
    exit 78
  fi
  printf '%s\n' "$output" | python3 -IB "$work/olsStockClassifier.py" --stale-module-stanza "$core" "$status"
)

# Holds set while a vendor core is installed are kept only when the CyberPanel
# bundle was restored: a server left on vendor OpenLiteSpeed keeps its updates.
Release_Unused_OLS_Holds() {
  [[ "${#OLS_SPLIT_HOLDS[@]}" -gt 0 ]] || return 0
  if ! grep -aFq 'cyberpanel_lsi_api_abi_v1' /usr/local/lsws/bin/openlitespeed 2>/dev/null; then
    apt-mark unhold "${OLS_SPLIT_HOLDS[@]}" >/dev/null 2>&1
  fi
  OLS_SPLIT_HOLDS=()
}

OLS_Hold_Exit() {
  local status=$?
  trap - EXIT
  Release_Unused_OLS_Holds
  exit "$status"
}

Protect_Custom_OLS_RPM_Packages() {
  local target owner owners status package
  OLS_RPM_EXCLUDES=()
  local names=()
  for target in "$1" "$2" "$3"; do
    if [[ "$target" != "$1" && ! -e "$target" && ! -L "$target" ]]; then
      continue
    fi
    owners=$(LC_ALL=C rpm -q --queryformat '%{NAME}\n' --file "$target" 2>&1)
    status=$?
    if [[ "$status" -eq 1 && "$target" != "$1" && "$owners" == "file $target is not owned by any package" ]]; then
      continue  # The CyberPanel module is normally installed by the overlay.
    fi
    if [[ "$status" -ne 0 || -z "$owners" ]]; then
      echo "Cannot determine RPM ownership for $target. Stopping before package work." >&2
      return 1
    fi
    while IFS= read -r owner; do
      case "$owner" in
        openlitespeed) ;;
        ols-modsecurity)
          if [[ "$target" != "$3" ]]; then
            echo "Unexpected ModSecurity RPM ownership for $target. Stopping before package work." >&2
            return 1
          fi ;;
        *) echo "Unexpected RPM owner for $target. Stopping before package work." >&2; return 1 ;;
      esac
      if [[ ! " ${names[*]} " == *" $owner "* ]]; then
        names+=("$owner")
      fi
    done <<< "$owners"
  done
  for package in "${names[@]}"; do
    OLS_RPM_EXCLUDES+=("--exclude=$package")
  done
}

Protect_Custom_OLS_From_Packages() {
  # Native validation must precede repository setup. Preserve the Ubuntu APT
  # hold and exclude only verified RPM owners during this CyberPanel upgrade.
  local distro_id family core module validation validation_status held package package_status query_status
  local custom_core=0 legacy_core=0 core_digest module_digest
  local split_core=0 split_reason split_status policy_vendor_core=0 blocking stale_reason stale_status
  OLS_RPM_EXCLUDES=()
  OLS_SPLIT_HOLDS=()
  local packages=(openlitespeed)
  distro_id=$(. /etc/os-release; printf '%s' "$ID")
  case "${distro_id,,}" in
    ubuntu) family=apt ;;
    almalinux|rhel|centos|rocky|cloudlinux|ol|openeuler) family=rpm ;;
    *) return 0 ;;
  esac
  core=/usr/local/lsws/bin/openlitespeed
  module=/usr/local/lsws/modules/cyberpanel_ols.so
  # A stock-recovery policy must never be handed to an older core that
  # ignores it and silently activates AutoSSL before the Python upgrader runs.
  if [[ -e /usr/local/lsws/.cyberpanel-stock-recovery-policy || -L /usr/local/lsws/.cyberpanel-stock-recovery-policy ]]; then
    if [[ "$distro_id" != ubuntu || "$(. /etc/os-release; printf '%s' "$VERSION_ID")" != 22.04 ]]; then
      echo 'ERROR: The stock recovery policy requires the verified Jammy core; no package changes attempted.'
      return 1
    fi
    if [[ ! -f "$core" || -L "$core" ]]; then
      echo 'ERROR: The stock recovery policy requires a regular verified core; no package changes attempted.'
      return 1
    fi
    core_digest=$(sha256sum -- "$core") || return 1
    # The three policy-aware Jammy cores: 2.5.7-jammy-r1, 2.5.7-jammy-pq and 2.5.8-jammy.
    if [[ "${core_digest%% *}" != 863687f29a529d379224fe32115d9326028038dd2d38e5aac26ddb4bc5a3bf55 &&
          "${core_digest%% *}" != 3cf1fa648c024f472e0c646544794a9d1b34dc44c7ed56697c1a4bd33ff7fa36 &&
          "${core_digest%% *}" != 348fe4e7f962556270eece2e7e4657e8dbb2608e729f814d2a28087788ad019d ]]; then
      # A vendor core that a package update put beside the policy is replaced
      # by the policy-aware core below; any other core is refused here.
      if grep -aFq 'cyberpanel_lsi_api_abi_v1' "$core"; then
        echo 'ERROR: The installed OLS core cannot enforce the stock recovery policy; no package changes attempted.'
        return 1
      fi
      policy_vendor_core=1
    fi
  fi
  [[ -f "$core" ]] || return 0
  # The Ubuntu 2.5.0 / 2.7.3 release predates the ABI marker. Verify both
  # release files before treating it as a custom installation.
  if grep -aFq 'cyberpanel_lsi_api_abi_v1' "$core"; then
    custom_core=1
  elif [[ "$family" == apt ]]; then
    core_digest=$(sha256sum -- "$core") || return 1
    if [[ "${core_digest%% *}" == 2a836d4bf17fe5152d15dd60fd3817c1d3c294b48b35f12b776fa2efb7771422 ]]; then
      module_digest=$(sha256sum -- "$module" 2>/dev/null) || module_digest=
      if [[ "${module_digest%% *}" != f1c1ab881625fa6fe6545e45283220e86245a1e3c96e29c4d86af9ab15fd6c2b ]]; then
        echo 'ERROR: Incomplete legacy CyberPanel OLS bundle; no package changes attempted.'
        return 1
      fi
      legacy_core=1
      custom_core=1
    fi
  fi
  # A module filename alone must never pin a stock/unsupported installation.
  if [[ "$custom_core" == 0 ]] && ! grep -aFq 'cyberpanel_lsi_api_abi_v1' "$module" 2>/dev/null; then
    if [[ "$policy_vendor_core" == 1 ]]; then
      echo 'ERROR: The installed OLS core cannot enforce the stock recovery policy; no package changes attempted.'
      return 1
    fi
    # The upgrader makes this same check after the package and Python work.
    # A configuration it will refuse is refused here, before anything changes.
    validation=$(LSWS_HOME="${core%/bin/*}/" timeout 30 "$core" -t 2>&1)
    validation_status=$?
    if OLS_Validation_Refused "$validation_status" "$validation"; then
      if [[ "$validation" == *'Failed to load module [cyberpanel_ols]'* ]]; then
        stale_reason=$(OLS_Stale_Module_Stanza "$core" "$validation_status" "$validation")
        stale_status=$?
        if [[ "$stale_status" -eq 0 ]]; then
          echo 'An earlier CyberPanel version declared the CyberPanel OpenLiteSpeed module on this server, but the module was never installed. This upgrade installs it where a CyberPanel OpenLiteSpeed build exists for this system, and otherwise removes the declaration.'
          return 0
        fi
        [[ "$stale_status" -eq 3 || -z "$stale_reason" ]] || printf '%s\n' "$stale_reason"
      fi
      blocking=$(OLS_Blocking_Errors "$validation")
      echo 'ERROR: OpenLiteSpeed configuration failed validation; no package changes attempted. Correct the errors below and run the upgrade again.'
      blocking=${blocking:-$validation}
      printf '%s\n' "${blocking: ${#blocking} > 2000 ? -2000 : 0}"
      OLS_Recovery_Hint "$core" "$validation_status" "$validation"
      return 1
    fi
    return 0
  fi
  if [[ "$custom_core" == 0 ]]; then
    validation=$(timeout 30 "$core" -t 2>&1)
    validation_status=$?
    if [[ "$validation" == *'incompatible OpenLiteSpeed core ABI'* ]]; then
      # A package update replaced only the core. Stop here only for faults the
      # vendor core did not cause; the bundle transaction restores the rest.
      split_reason=$(OLS_Split_State "$core" "$validation_status" "$validation")
      split_status=$?
      if [[ "$split_status" -ne 0 ]]; then
        echo 'ERROR: A vendor OpenLiteSpeed core is installed beside the CyberPanel module and this upgrade cannot restore the CyberPanel bundle; no package changes attempted. Do not restart OLS or remove security configuration to bypass this check.'
        printf '%s\n' "${split_reason:-$validation}"
        return 1
      fi
      echo 'A vendor OpenLiteSpeed core is installed beside the CyberPanel module. This upgrade restores the CyberPanel OpenLiteSpeed bundle.'
      split_core=1
    elif OLS_Validation_Refused "$validation_status" "$validation"; then
      echo 'ERROR: Stock OLS with an existing CyberPanel module failed validation; no package changes attempted. Preserve logs and recover the verified paired bundle before retrying; do not restart OLS or remove security configuration to bypass this check.'
      blocking=$(OLS_Blocking_Errors "$validation")
      blocking=${blocking:-$validation}
      printf '%s\n' "${blocking: ${#blocking} > 2000 ? -2000 : 0}"
      OLS_Recovery_Hint "$core" "$validation_status" "$validation"
      return 1
    elif [[ "$policy_vendor_core" == 1 ]]; then
      echo 'ERROR: The installed OLS core cannot enforce the stock recovery policy; no package changes attempted.'
      return 1
    else
      return 0
    fi
  fi
  if [[ "$split_core" == 0 ]]; then
    if [[ ! -x "$core" ]] || { [[ "$legacy_core" == 0 ]] && ! grep -aFq 'cyberpanel_lsi_api_abi_v1' "$module"; }; then
      echo 'ERROR: Incomplete custom OLS bundle; no package changes attempted.'
      return 1
    fi
    validation=$(OLS_Custom_Config_Test "$core" 2>&1)
    validation_status=$?
    if OLS_Validation_Refused "$validation_status" "$validation"; then
      echo 'ERROR: Custom OLS configuration failed validation; no package changes attempted.'
      blocking=$(OLS_Blocking_Errors "$validation")
      blocking=${blocking:-$validation}
      printf '%s\n' "${blocking: ${#blocking} > 2000 ? -2000 : 0}"
      OLS_Recovery_Hint "$core" "$validation_status" "$validation"
      return 1
    fi
  fi
  if [[ "$family" == rpm ]]; then
    Protect_Custom_OLS_RPM_Packages "$core" "$module" /usr/local/lsws/modules/mod_security.so
    return $?
  fi
  case "$(dpkg-query -W -f='${Status}' openlitespeed 2>/dev/null)" in
    'install ok installed'|'hold ok installed') ;;
    *) echo 'ERROR: Cannot verify the custom OLS package owner; no package changes attempted.'; return 1 ;;
  esac
  # ols-modsecurity independently owns modules/mod_security.so. Holding only
  # the core package leaves a validated custom WAF vulnerable to replacement.
  package_status=$(dpkg-query -W -f='${Status}' ols-modsecurity 2>/dev/null)
  query_status=$?
  case "$query_status:$package_status" in
    '0:install ok installed'|'0:hold ok installed') packages+=(ols-modsecurity) ;;
    '1:'|'0:unknown ok not-installed'|'0:deinstall ok config-files'|'0:purge ok not-installed') ;;
    *) echo 'ERROR: Cannot verify the OLS ModSecurity package state; no package changes attempted.'; return 1 ;;
  esac
  held=$(apt-mark showhold) || return 1
  for package in "${packages[@]}"; do
    if ! grep -Fxq "$package" <<< "$held"; then
      if ! apt-mark hold "$package"; then
        echo "ERROR: Could not protect the custom OLS package $package; no package changes attempted."
        return 1
      fi
      if [[ "$split_core" == 1 ]]; then
        OLS_SPLIT_HOLDS+=("$package")
        [[ -n "$(trap -p EXIT)" ]] || trap OLS_Hold_Exit EXIT
      fi
    fi
  done
  held=$(apt-mark showhold) || return 1
  for package in "${packages[@]}"; do
    if ! grep -Fxq "$package" <<< "$held"; then
      echo "ERROR: Custom OLS package hold was not retained for $package; no package changes attempted."
      return 1
    fi
  done
}

Check_OS() {
if [[ ! -f /etc/os-release ]] ; then
  echo -e "Unable to detect the Operating System...\n"
  exit
fi

if ! uname -m | grep -qE 'x86_64|aarch64' ; then
  echo -e "x86_64 or ARM system is required...\n"
  exit
fi

if grep -q -E "CentOS Linux 7|CentOS Linux 8|CentOS Stream" /etc/os-release ; then
  Server_OS="CentOS"
elif grep -q "Red Hat Enterprise Linux" /etc/os-release ; then
  Server_OS="RedHat"
elif grep -q -E "CloudLinux 7|CloudLinux 8|CloudLinux 9" /etc/os-release ; then
  Server_OS="CloudLinux"
elif grep -q -E "Rocky Linux" /etc/os-release ; then
  Server_OS="RockyLinux"
elif grep -q -E "AlmaLinux-8|AlmaLinux-9|AlmaLinux-10" /etc/os-release ; then
  Server_OS="AlmaLinux"
elif grep -q -E "Ubuntu 18.04|Ubuntu 20.04|Ubuntu 20.10|Ubuntu 22.04|Ubuntu 24.04|Ubuntu 26.04" /etc/os-release ; then
  Server_OS="Ubuntu"
elif grep -q -E "openEuler 20.03|openEuler 22.03" /etc/os-release ; then
  Server_OS="openEuler"
else
  echo -e "Unable to detect your system..."
  echo -e "\nCyberPanel is supported on x86_64 based Ubuntu 18.04, Ubuntu 20.04, Ubuntu 20.10, Ubuntu 22.04, Ubuntu 24.04, Ubuntu 24.04.3, Ubuntu 26.04, CentOS 7, CentOS 8, AlmaLinux 8, AlmaLinux 9, AlmaLinux 10, RockyLinux 8, CloudLinux 7, CloudLinux 8, CloudLinux 9, openEuler 20.03, openEuler 22.03...\n"
  Debug_Log2 "CyberPanel is supported on x86_64 based Ubuntu 18.04, Ubuntu 20.04, Ubuntu 20.10, Ubuntu 22.04, Ubuntu 24.04, Ubuntu 24.04.3, Ubuntu 26.04, CentOS 7, CentOS 8, AlmaLinux 8, AlmaLinux 9, AlmaLinux 10, RockyLinux 8, CloudLinux 7, CloudLinux 8, CloudLinux 9, openEuler 20.03, openEuler 22.03... [404]"
  exit
fi

Server_OS_Version=$(grep VERSION_ID /etc/os-release | awk -F[=,] '{print $2}' | tr -d \" | head -c2 | tr -d . )
#to make 20.04 display as 20, etc.

echo -e "System: $Server_OS $Server_OS_Version detected...\n"

# Interpreter the CyberPanel/CyberCP virtualenvs are built on.
#
# Ubuntu 26.04 ships Python 3.14, which Django 4.2.14 does not support (4.2 tops out
# at 3.12). Build the venvs on the deadsnakes 3.12 instead and leave the system
# python3.14 alone for Ubuntu's own tooling. Every other OS keeps /usr/bin/python3.
CyberPanel_Python="/usr/bin/python3"

if [[ "$Server_OS" = "Ubuntu" ]] && [[ "$Server_OS_Version" = "26" ]] ; then
  if [[ ! -x /usr/bin/python3.12 ]] ; then
    echo -e "Ubuntu 26.04 detected - installing Python 3.12 for the CyberPanel virtualenv..."
    # This runs before the main apt update, so refresh the lists first or
    # software-properties-common can fail to resolve on a stale index.
    DEBIAN_FRONTEND=noninteractive apt-get update
    DEBIAN_FRONTEND=noninteractive apt-get install -y software-properties-common
    add-apt-repository -y ppa:deadsnakes/ppa
    DEBIAN_FRONTEND=noninteractive apt-get update
    DEBIAN_FRONTEND=noninteractive apt-get install -y python3.12 python3.12-venv python3.12-dev
  fi
  if [[ -x /usr/bin/python3.12 ]] ; then
    CyberPanel_Python="/usr/bin/python3.12"
  else
    echo -e "\nERROR: Python 3.12 is required on Ubuntu 26.04 but could not be installed."
    echo -e "CyberPanel cannot run on the system Python 3.14 with Django 4.2.\n"
    Debug_Log2 "Python 3.12 install failed on Ubuntu 26.04 [404]"
    exit 1
  fi
fi

if [[ $Server_OS = "CloudLinux" ]] || [[ "$Server_OS" = "AlmaLinux" ]] || [[ "$Server_OS" = "RockyLinux" ]] || [[ "$Server_OS" = "RedHat" ]]; then
  Server_OS="CentOS"
  #CloudLinux gives version id like 7.8, 7.9, so cut it to show first number only
  #treat CloudLinux, Rocky and Alma as CentOS
fi

if [[ "$Debug" = "On" ]] ; then
  Debug_Log "Server_OS" "$Server_OS $Server_OS_Version"
fi

}

Check_Provider() {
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

Branch_Check() {
if [[ "$1" = *.*.* ]]; then
  #check input if it's valid format as X.Y.Z
  Output=$(awk -v num1="$Base_Number" -v num2="${1//[[:space:]]/}" '
  BEGIN {
    print "num1", (num1 < num2 ? "<" : ">="), "num2"
  }
  ')
  if [[ $Output = *">="* ]]; then
    echo -e "\nYou must use version number higher than 1.9.4"
    exit
  else
    Branch_Name="v${1//[[:space:]]/}"
    echo -e "\nSet branch name to $Branch_Name...\n"
  fi
else
  echo -e "\nPlease input a valid format version number."
  exit
fi
}

Check_Return() {
  #check previous command result , 0 = ok ,  non-0 = something wrong.
# shellcheck disable=SC2181
local LAST_EXIT_CODE=$?
if [[ $LAST_EXIT_CODE != "0" ]]; then
  echo -e "[$(date +"%Y-%m-%d %H:%M:%S")] ERROR: Command failed with exit code: $LAST_EXIT_CODE" | tee -a /var/log/cyberpanel_upgrade_debug.log
  if [[ -n "$1" ]] ; then
    echo -e "\n\n\n$1"
    echo -e "[$(date +"%Y-%m-%d %H:%M:%S")] Error message: $1" | tee -a /var/log/cyberpanel_upgrade_debug.log
  fi
  echo -e  "above command failed..."
  Debug_Log2 "command failed. For more information read /var/log/installLogs.txt [404]"
  
  # Check if this is a critical error that should stop the upgrade
  if [[ "$2" = "no_exit" ]] || [[ "$3" = "continue" ]]; then
    echo -e "[$(date +"%Y-%m-%d %H:%M:%S")] Continuing despite error..." | tee -a /var/log/cyberpanel_upgrade_debug.log
  else
    # Only exit for critical errors
    if [[ "$1" == *"Virtualenv creation failed"* ]] || [[ "$1" == *"Python upgrade.py"* ]]; then
      echo -e "[$(date +"%Y-%m-%d %H:%M:%S")] FATAL: Critical error, exiting" | tee -a /var/log/cyberpanel_upgrade_debug.log
      exit $LAST_EXIT_CODE
    else
      echo -e "[$(date +"%Y-%m-%d %H:%M:%S")] Non-critical error, continuing..." | tee -a /var/log/cyberpanel_upgrade_debug.log
    fi
  fi
else
  echo -e "[$(date +"%Y-%m-%d %H:%M:%S")] Command succeeded" | tee -a /var/log/cyberpanel_upgrade_debug.log
fi
}
# check command success or not

Existing_Certificate_Pair_Valid() {
  local cert_path="$1" key_path="$2" certificate_key private_key
  [[ -f "$cert_path" && -s "$cert_path" && -f "$key_path" && -s "$key_path" ]] || return 1
  openssl x509 -in "$cert_path" -noout -checkend 0 >/dev/null 2>&1 || return 1
  certificate_key=$(openssl x509 -in "$cert_path" -pubkey -noout 2>/dev/null) || return 1
  private_key=$(openssl pkey -in "$key_path" -pubout -passin pass: 2>/dev/null) || return 1
  [[ -n "$certificate_key" && "$certificate_key" == "$private_key" ]]
}

Regenerate_Cert() {
  local key_path cert_path
  case "$1" in
    8090)
      key_path="/usr/local/lscp/conf/key.pem"
      cert_path="/usr/local/lscp/conf/cert.pem"
      ;;
    7080)
      if [[ -f /usr/local/lsws/admin/conf/webadmin.key ]]; then
        key_path="/usr/local/lsws/admin/conf/webadmin.key"
        cert_path="/usr/local/lsws/admin/conf/webadmin.crt"
      else
        key_path="/usr/local/lsws/admin/conf/cert/admin.key"
        cert_path="/usr/local/lsws/admin/conf/cert/admin.crt"
      fi
      ;;
    *) return 1 ;;
  esac
  # Installer defaults keep mail@example.com in their subject. That identifies
  # their origin, not a broken pair; an upgrade must retain a usable TLS identity.
  if Existing_Certificate_Pair_Valid "$cert_path" "$key_path"; then
    echo "Preserving the existing certificate and private key for port $1."
    return 0
  fi
  cat <<EOF >/usr/local/CyberCP/cert_conf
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
  openssl req -x509 -config /usr/local/CyberCP/cert_conf -extensions 'server_exts' -nodes -days 820 -newkey rsa:2048 -keyout "$key_path" -out "$cert_path"
  local result=$?
  rm -f /usr/local/CyberCP/cert_conf
  return "$result"
}

Retry_Command() {
# shellcheck disable=SC2034
for i in {1..50};
do
  eval "$1"  && break || echo -e "\n$1 has failed for $i times\nWait for 3 seconds and try again...\n"; sleep 3;
done
}

Check_Argument() {
if [[ "$*" = *"--branch "* ]] || [[ "$*" = *"-b "* ]]; then
  Branch_Name=$(echo "$*" | sed -e "s/--branch //" -e "s/--mirror//" -e "s/--preserve-csf//" -e "s/-b //")
  Branch_Check "$Branch_Name"
fi
}

Pre_Upgrade_Setup_Git_URL() {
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

Pre_Upgrade_CentOS7_MySQL() {
if [[ "$MySQL_Version" = "10.1" ]]; then
  cp /etc/my.cnf /etc/my.cnf.bak
  mkdir /etc/cnfbackup
  cp -R /etc/my.cnf.d/ /etc/cnfbackup/

  yum remove MariaDB-server MariaDB-client galera -y
  yum --enablerepo=mariadb -y install MariaDB-server MariaDB-client galera

  cp -f /etc/my.cnf.bak /etc/my.cnf
  rm -rf /etc/my.cnf.d/
  mv /etc/cnfbackup/my.cnf.d /etc/

  systemctl enable mysql
  systemctl start mysql

  mysql_upgrade -uroot -p"$MySQL_Password"

fi

mysql -uroot -p"$MySQL_Password" -e "GRANT ALL PRIVILEGES ON *.* TO 'root'@'localhost' IDENTIFIED BY '$MySQL_Password';flush privileges"
}

# remi-release requires epel-release, so the removal of epel-release below
# removed the Remi repository too, at every upgrade, and LiteSpeed's PHP
# packages need libraries that only Remi provides (lsphp8x-intl on EL9 needs
# libicu78). The Remi release package is installed again once EPEL is back:
# always on 9 and 10, where the installer sets Remi up, elsewhere when it was
# there. On 9 and 10 it is also installed before the system update, so that a
# server that lost it in an earlier upgrade can update at all.
Remember_Remi_Release() {
Remi_Release_Was_Installed=0
if rpm -q remi-release >/dev/null 2>&1 ; then
  Remi_Release_Was_Installed=1
fi
}

Restore_Remi_Release() {
if [[ "$Server_OS_Version" != "9" ]] && [[ "$Server_OS_Version" != "10" ]] && \
   [[ "${Remi_Release_Was_Installed:-0}" != "1" ]] ; then
  return 0
fi
rpm -q remi-release >/dev/null 2>&1 && return 0
local release="https://rpms.remirepo.net/enterprise/remi-release-${Server_OS_Version}.rpm"
if yum install -y "$release" ; then
  echo -e "[$(date +"%Y-%m-%d %H:%M:%S")] Remi repository installed again after EPEL" | tee -a /var/log/cyberpanel_upgrade_debug.log
else
  echo -e "[$(date +"%Y-%m-%d %H:%M:%S")] WARNING: the Remi repository was removed with EPEL and could not be installed again; run: yum install -y $release" | tee -a /var/log/cyberpanel_upgrade_debug.log
fi
}

# Packages the administrator keeps from LiteSpeed's updates (exclude= or
# excludepkgs= in litespeed.repo, for example their own PHP builds). The
# upgrade replaces that file below; the kept packages go into the new one,
# which has no exclude lines of its own.
Remember_Kept_LiteSpeed_Packages() {
Kept_LiteSpeed_Packages=""
[[ -f /etc/yum.repos.d/litespeed.repo ]] || return 0
Kept_LiteSpeed_Packages=$(sed -n -E 's/^[[:space:]]*(exclude|excludepkgs)[[:space:]]*=[[:space:]]*//p' /etc/yum.repos.d/litespeed.repo | tr ',[:space:]' '\n' | sed '/^$/d' | sort -u | tr '\n' ' ')
Kept_LiteSpeed_Packages=${Kept_LiteSpeed_Packages% }
}

Restore_Kept_LiteSpeed_Packages() {
[[ -n "${Kept_LiteSpeed_Packages:-}" && -f /etc/yum.repos.d/litespeed.repo ]] || return 0
if grep -q -E '^[[:space:]]*(exclude|excludepkgs)[[:space:]]*=' /etc/yum.repos.d/litespeed.repo ; then
  echo -e "[$(date +"%Y-%m-%d %H:%M:%S")] WARNING: the new litespeed.repo has exclude lines of its own; add these packages kept before to them: $Kept_LiteSpeed_Packages" | tee -a /var/log/cyberpanel_upgrade_debug.log
  return 0
fi
sed -i -E "/^\[[^]]+\][[:space:]]*$/a excludepkgs=$Kept_LiteSpeed_Packages" /etc/yum.repos.d/litespeed.repo
echo -e "[$(date +"%Y-%m-%d %H:%M:%S")] Packages kept from LiteSpeed updates stay excluded in litespeed.repo: $Kept_LiteSpeed_Packages" | tee -a /var/log/cyberpanel_upgrade_debug.log
}

# A PHP version (lsphpNN) with a kept package is left out of the system update
# as a whole: its other packages need the kept one's newer release, so dnf
# cannot update them, and with best=True that stops the whole update.
Kept_PHP_Version_Excludes() {
Kept_PHP_Excludes=()
local names branch
names=$( { printf '%s\n' "${Kept_LiteSpeed_Packages:-}"; sed -n -E 's/^[[:space:]]*(exclude|excludepkgs)[[:space:]]*=[[:space:]]*//p' /etc/dnf/dnf.conf /etc/yum.conf 2>/dev/null; } | tr ',[:space:]' '\n')
for branch in $(grep -o -E '^lsphp[0-9]{2}' <<< "$names" | sort -u) ; do
  Kept_PHP_Excludes+=("--exclude=$branch" "--exclude=$branch-*")
  echo -e "[$(date +"%Y-%m-%d %H:%M:%S")] PHP $branch left as it is: a package of it is kept from updates on this server" | tee -a /var/log/cyberpanel_upgrade_debug.log
done
}

Pre_Upgrade_Setup_Repository() {
echo -e "[$(date +"%Y-%m-%d %H:%M:%S")] Pre_Upgrade_Setup_Repository started for OS: $Server_OS" | tee -a /var/log/cyberpanel_upgrade_debug.log

if [[ "$Server_OS" = "CentOS" ]] ; then
  echo -e "[$(date +"%Y-%m-%d %H:%M:%S")] Setting up CentOS repositories..." | tee -a /var/log/cyberpanel_upgrade_debug.log
  rm -f /etc/yum.repos.d/CyberPanel.repo
  Remember_Kept_LiteSpeed_Packages
  rm -f /etc/yum.repos.d/litespeed.repo
  if [[ "$Server_Country" = "CN" ]] ; then
    curl -o /etc/yum.repos.d/litespeed.repo https://cyberpanel.sh/litespeed/litespeed_cn.repo
  else
    curl -o /etc/yum.repos.d/litespeed.repo https://cyberpanel.sh/litespeed/litespeed.repo
  fi
  Restore_Kept_LiteSpeed_Packages
  yum clean all
  Remember_Remi_Release
  # Before the update: a 9 or 10 server whose Remi an earlier upgrade removed
  # cannot update LiteSpeed's PHP packages without it, and the upgrade would
  # end here.
  Restore_Remi_Release
  Kept_PHP_Version_Excludes
  if [[ -z "${CYBERPANEL_CSF_STATE:-}" ]]; then yum update -y "${OLS_RPM_EXCLUDES[@]}" "${Kept_PHP_Excludes[@]}" || return 1; fi
  yum autoremove epel-release -y
  rm -f /etc/yum.repos.d/epel.repo
  rm -f /etc/yum.repos.d/epel.repo.rpmsave
  yum autoremove epel-release -y
#all pre-upgrade operation for CentOS both 7/8

  if [[ "$Server_OS_Version" = "7" ]] ; then
    yum install epel-release -y
    Restore_Remi_Release
    yum -y install yum-utils
    yum -y groupinstall development
    rm -f /etc/yum.repos.d/dovecot.repo
    rm -f /etc/yum.repos.d/frank.repo
    rm -f /etc/yum.repos.d/ius-archive.repo
    rm -f /etc/yum.repos.d/ius.repo
    rm -f /etc/yum.repos.d/ius-testing.repo
    #rm -f /etc/yum.repos.d/lux.repo
    rm -f /etc/yum.repos.d/powerdns-auth-*

    rm -f /etc/yum.repos.d/MariaDB.repo
    rm -f /etc/yum.repos.d/MariaDB.repo.rpmsave

    yum erase gf-* -y

    rm -f /etc/yum.repos.d/gf.repo
    rm -f /etc/yum.repos.d/gf.repo.rpmsave

    rm -f /etc/yum.repos.d/copart-restic-epel-7.repo.repo
    rm -f /etc/yum.repos.d/copart-restic-epel-7.repo.rpmsave

    rm -f /etc/yum.repos.d/ius-archive.repo
    rm -f /etc/yum.repos.d/ius.repo
    rm -f /etc/yum.repos.d/ius-testing.repo

    yum clean all

    curl -o /etc/yum.repos.d/powerdns-auth-43.repo https://cyberpanel.sh/repo.powerdns.com/repo-files/centos-auth-43.repo
      Check_Return "yum repo" "no_exit"

    cat << EOF > /etc/yum.repos.d/MariaDB.repo
# MariaDB 10.4 CentOS repository list - created 2021-08-06 02:01 UTC
# http://downloads.mariadb.org/mariadb/repositories/
[mariadb]
name = MariaDB
baseurl = http://yum.mariadb.org/10.4/centos7-amd64
gpgkey=https://yum.mariadb.org/RPM-GPG-KEY-MariaDB
gpgcheck=1
EOF

    yum install yum-plugin-copr -y
    yum copr enable copart/restic -y
    rpm -ivh https://cyberpanel.sh/repo.ius.io/ius-release-el7.rpm

    if [[ "$Server_Country" = "CN" ]] ; then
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
    yum install yum-plugin-priorities -y

    if [[ -z "${CYBERPANEL_CSF_STATE:-}" ]]; then yum update -y "${OLS_RPM_EXCLUDES[@]}" "${Kept_PHP_Excludes[@]}" || return 1; fi

    yum install -y wget strace htop net-tools telnet curl which bc telnet htop libevent-devel gcc libattr-devel xz-devel gpgme-devel curl-devel git socat openssl-devel MariaDB-shared mariadb-devel python36u python36u-pip python36u-devel bind-utils

    Pre_Upgrade_CentOS7_MySQL

    #all pre-upgrade operation for CentOS 7
  elif [[ "$Server_OS_Version" = "8" ]] ; then
#    cat <<EOF >/etc/yum.repos.d/CentOS-PowerTools-CyberPanel.repo
#[powertools-for-cyberpanel]
#name=CentOS Linux \$releasever - PowerTools
#mirrorlist=http://mirrorlist.centos.org/?release=\$releasever&arch=\$basearch&repo=PowerTools&infra=\$infra
#baseurl=http://mirror.centos.org/\$contentdir/\$releasever/PowerTools/\$basearch/os/
#gpgcheck=1
#enabled=1
#gpgkey=file:///etc/pki/rpm-gpg/RPM-GPG-KEY-centosofficial
#EOF
  rm -f /etc/yum.repos.d/CentOS-PowerTools-CyberPanel.repo

  if [[ "$Server_Country" = "CN" ]] ; then
    dnf --nogpg install -y https://cyberpanel.sh/mirror.ghettoforge.net/distributions/gf/gf-release-latest.gf.el8.noarch.rpm
  else
    dnf --nogpg install -y https://mirror.ghettoforge.net/distributions/gf/gf-release-latest.gf.el8.noarch.rpm
  fi

  dnf install epel-release -y
  Restore_Remi_Release

  dnf install -y wget strace htop net-tools telnet curl which bc telnet htop libevent-devel gcc libattr-devel xz-devel mariadb-connector-c-devel curl-devel git platform-python-devel tar socat bind-utils
  dnf install gpgme-devel -y
  dnf install python3 -y

  elif [[ "$Server_OS_Version" = "9" ]] || [[ "$Server_OS_Version" = "10" ]] ; then
  rm -f /etc/yum.repos.d/CentOS-PowerTools-CyberPanel.repo

  if [[ "$Server_Country" = "CN" ]] ; then
    dnf --nogpg install -y https://cyberpanel.sh/mirror.ghettoforge.net/distributions/gf/gf-release-latest.gf.el9.noarch.rpm
  else
    dnf --nogpg install -y https://mirror.ghettoforge.net/distributions/gf/gf-release-latest.gf.el9.noarch.rpm
  fi

  dnf install epel-release -y
  Restore_Remi_Release

  dnf install -y wget strace htop net-tools telnet curl which bc telnet htop libevent-devel gcc libattr-devel xz-devel mariadb-connector-c-devel curl-devel git platform-python-devel tar socat bind-utils
  dnf install gpgme-devel -y
  dnf install python3 -y
  fi
elif [[ "$Server_OS" = "Ubuntu" ]] ; then
  echo -e "[$(date +"%Y-%m-%d %H:%M:%S")] Setting up Ubuntu repositories..." | tee -a /var/log/cyberpanel_upgrade_debug.log
  
  # Ensure nobody group exists (required for various operations)
  if ! getent group nobody > /dev/null 2>&1 ; then
    echo -e "[$(date +"%Y-%m-%d %H:%M:%S")] Creating 'nobody' group..." | tee -a /var/log/cyberpanel_upgrade_debug.log
    groupadd nobody
  fi

  apt update -y
  export DEBIAN_FRONTEND=noninteractive
  if [[ -z "${CYBERPANEL_CSF_STATE:-}" ]]; then
    apt-get -o Dpkg::Options::="--force-confold" upgrade -y
  fi

  if [[ "$Server_OS_Version" = "22" ]] || [[ "$Server_OS_Version" = "24" ]] || [[ "$Server_OS_Version" = "26" ]] ; then
    echo -e "[$(date +"%Y-%m-%d %H:%M:%S")] Installing Ubuntu ${Server_OS_Version}.04 specific packages..." | tee -a /var/log/cyberpanel_upgrade_debug.log
    # Install Python development packages required for virtualenv on Ubuntu 22.04/24.04/26.04
    DEBIAN_FRONTEND=noninteractive apt install -y python3-dev python3-venv python3-pip python3-setuptools python3-wheel
    DEBIAN_FRONTEND=noninteractive apt install -y dnsutils net-tools htop telnet libcurl4-gnutls-dev libgnutls28-dev libgcrypt20-dev libattr1 libattr1-dev liblzma-dev libgpgme-dev libcurl4-gnutls-dev libssl-dev nghttp2 libnghttp2-dev idn2 libidn2-dev libidn2-0-dev librtmp-dev libpsl-dev nettle-dev libgnutls28-dev libldap2-dev libgssapi-krb5-2 libk5crypto3 libkrb5-dev libcomerr2 libldap2-dev virtualenv git socat vim unzip zip libmariadb-dev-compat libmariadb-dev

  else
    DEBIAN_FRONTEND=noninteractive apt install -y htop telnet libcurl4-gnutls-dev libgnutls28-dev libgcrypt20-dev libattr1 libattr1-dev liblzma-dev libgpgme-dev libmariadbclient-dev libcurl4-gnutls-dev libssl-dev nghttp2 libnghttp2-dev idn2 libidn2-dev libidn2-0-dev librtmp-dev libpsl-dev nettle-dev libgnutls28-dev libldap2-dev libgssapi-krb5-2 libk5crypto3 libkrb5-dev libcomerr2 libldap2-dev virtualenv git dnsutils
  fi
  DEBIAN_FRONTEND=noninteractive apt install -y python3-pip
  DEBIAN_FRONTEND=noninteractive apt install -y build-essential libssl-dev libffi-dev python3-dev
  DEBIAN_FRONTEND=noninteractive apt install -y python3-venv

  ### fix for pip issue on ubuntu 22 and 24

  apt-get remove --purge virtualenv -y
  # Handle the externally-managed-environment policy (PEP 668) on Ubuntu 24.04+
  if [[ "$Server_OS_Version" = "24" ]] || [[ "$Server_OS_Version" = "26" ]]; then
    echo -e "Ubuntu ${Server_OS_Version}.04 detected - using apt for virtualenv installation"
    DEBIAN_FRONTEND=noninteractive apt-get install -y python3-virtualenv
  else
    pip uninstall -y virtualenv 2>/dev/null || true
    rm -rf /usr/lib/python3/dist-packages/virtualenv*
    pip3 install --upgrade virtualenv
  fi


  if [[ "$Server_OS_Version" = "18" ]] ; then
    :
#all pre-upgrade operation for Ubuntu 18
  elif [[ "$Server_OS_Version" = "20" ]] ; then
#    if ! grep -q "focal" /etc/apt/sources.list.d/dovecot.list ; then
#      sed -i 's|ce-2.3-latest/ubuntu/bionic bionic main|ce-2.3-latest/ubuntu/focal focal main|g' /etc/apt/sources.list.d/dovecot.list
#      rm -rf /etc/dovecot-backup
#      cp -r /etc/dovecot /etc/dovecot-backup
#      apt update
#      DEBIAN_FRONTEND=noninteractive apt -o Dpkg::Options::="--force-confdef" -o Dpkg::Options::="--force-confold" remove -y dovecot-mysql dovecot-pop3d dovecot-imapd
#      DEBIAN_FRONTEND=noninteractive apt -o Dpkg::Options::="--force-confdef" -o Dpkg::Options::="--force-confold" install -y dovecot-mysql dovecot-pop3d dovecot-imapd
#      systemctl restart dovecot
#    fi
    #fix ubuntu 20 webmail login issue

    rm -f /etc/apt/sources.list.d/dovecot.list
    apt update
    if [[ -z "${CYBERPANEL_CSF_STATE:-}" ]]; then
      DEBIAN_FRONTEND=noninteractive DEBIAN_PRIORITY=critical apt -o Dpkg::Options::="--force-confdef" -o Dpkg::Options::="--force-confold" upgrade -y
    fi
  fi
#all pre-upgrade operation for Ubuntu 20
fi
if [[ "$Server_OS" = "openEuler" ]] ; then
  rm -f /etc/yum.repos.d/CyberPanel.repo
  rm -f /etc/yum.repos.d/litespeed.repo

  yum clean all
  if [[ -z "${CYBERPANEL_CSF_STATE:-}" ]]; then yum update -y "${OLS_RPM_EXCLUDES[@]}" || return 1; fi

  dnf install -y wget strace htop net-tools telnet curl which bc telnet htop libevent-devel gcc libattr-devel xz-devel mariadb-devel curl-devel git python3-devel tar socat bind-utils
  dnf install gpgme-devel -y
  dnf install python3 -y
fi
#all pre-upgrade operation for openEuler
}

Run_Upgrade_Command() {
  "$@" 2>&1 | tee -a /var/log/cyberpanel_upgrade_debug.log
  local -a command_status=("${PIPESTATUS[@]}")
  if [[ "${command_status[0]}" -ne 0 ]]; then
    return "${command_status[0]}"
  fi
  [[ "${command_status[1]}" -eq 0 ]]
}

# The setuptools requirement a requirements file states, else plain setuptools.
# requirments-old.txt says setuptools<81: its Google client libraries import
# pkg_resources, which setuptools 81 removed, and on Python 3.9 and later pip
# would otherwise upgrade to 82 before the requirements are installed (every
# panel page then answers 500; a later --ignore-installed of the pin leaves two
# copies). A line with an environment marker is not read.
Requirements_Setuptools() {
  local spec=''
  [[ -r "$1" ]] && spec=$(sed -n -E 's/^[[:space:]]*(setuptools[[:space:]]*[<>=!~][^#;]*[^#;[:space:]])[[:space:]]*(#.*)?$/\1/p' "$1" | head -n 1)
  printf '%s\n' "${spec:-setuptools}"
}

Install_Panel_Runtime_Requirements() {
  local runtime_python="$1"
  local requirements_file="$2"
  local attempt install_option

  if [[ ! -x "$runtime_python" || ! -s "$requirements_file" ]] \
      || ! grep -q '^Django==' "$requirements_file"; then
    echo 'Panel runtime interpreter or requirements are unavailable.' >&2
    return 1
  fi
  if ! Run_Upgrade_Command env -u PYTHONHOME -u PYTHONPATH "$runtime_python" -m pip install --upgrade pip "$(Requirements_Setuptools "$requirements_file")" wheel packaging; then
    return 1
  fi
  # Earlier upgrades installed with --ignore-installed, which leaves the old copy
  # of a package (its metadata and files) beside the new one; pip and the panel's
  # requirements check may then read the old copy. Leave one copy of each. The
  # module is the release's that upgrade.py just put in place; an older tree's
  # copy has no such command and would exit 0 without doing anything.
  local runtime_module=/usr/local/CyberCP/plogical/panelRuntime.py
  if ! grep -q "'remove-duplicates'" "$runtime_module" 2>/dev/null; then
    echo "WARNING: $runtime_module cannot reduce packages installed more than once to one copy; the requirements are installed over them." | tee -a /var/log/cyberpanel_upgrade_debug.log
  elif ! Run_Upgrade_Command env -u PYTHONHOME -u PYTHONPATH "$runtime_python" -I "$runtime_module" remove-duplicates "$requirements_file"; then
    echo 'WARNING: Packages installed more than once could not be reduced to one copy; the requirements are installed over them.' | tee -a /var/log/cyberpanel_upgrade_debug.log
  fi
  for attempt in 1 2; do
    # --force-reinstall repairs damaged files as --ignore-installed did, but
    # removes the installed copy first; the second attempt keeps the old way.
    install_option=--force-reinstall
    [[ "$attempt" -eq 2 ]] && install_option=--ignore-installed
    if Run_Upgrade_Command env -u PYTHONHOME -u PYTHONPATH "$runtime_python" -m pip install --default-timeout=3600 "$install_option" -r "$requirements_file" \
        && Validate_Python_Requirements "$runtime_python" "$requirements_file" \
        && Run_Upgrade_Command env -u PYTHONHOME -u PYTHONPATH "$runtime_python" -c 'import django, docker, CloudFlare'; then
      return 0
    fi
    echo "Panel runtime requirements attempt $attempt failed." >&2
  done
  return 1
}

# Keep the complete interpreter/dependency set together: preserving only lswsgi
# is unsafe when it was built against a different Python version.
Backup_Panel_Runtime() {
  local runtime_root="$1" backup_directory="$2" component
  for component in bin lib lib64 pyvenv.cfg; do
    if [[ -e "$runtime_root/$component" || -L "$runtime_root/$component" ]]; then
      cp -a "$runtime_root/$component" "$backup_directory/" || return 1
    fi
  done
}

Restore_Panel_Runtime() {
  local runtime_root="$1" backup_directory="$2" component
  [[ -d "$backup_directory" ]] || return 1
  for component in bin lib lib64 pyvenv.cfg; do
    rm -rf "$runtime_root/$component" || return 1
    if [[ -e "$backup_directory/$component" || -L "$backup_directory/$component" ]]; then
      cp -a "$backup_directory/$component" "$runtime_root/" || return 1
    fi
  done
}

Build_Panel_LSWSGI() {
  local runtime_python="$1"
  local destination="$2"
  local build_directory
  local build_status
  local staged_binary="${destination}.upgrade.$$"

  [[ -x "$runtime_python" ]] || return 1
  build_directory=$(mktemp -d /tmp/cyberpanel-lswsgi.XXXXXX) || return 1
  (
    cd "$build_directory" || exit 1
    # The release brings the source, checks it and makes its changes to it.
    # Releases before that (this script can install them) download it here.
    if [[ -f /usr/local/CyberCP/install/panel_worker_source.py ]]; then
      Run_Upgrade_Command env -u PYTHONHOME -u PYTHONPATH "$runtime_python" -I \
        /usr/local/CyberCP/install/panel_worker_source.py "$build_directory" || exit 1
      cd wsgi-lsapi-2.1 || exit 1
    else
      Run_Upgrade_Command wget -q -O wsgi-lsapi-2.1.tgz https://www.litespeedtech.com/packages/lsapi/wsgi-lsapi-2.1.tgz || exit 1
      echo "7ae498cea2989e56be0c298fd9ed9edeed6a2afbc4cdadb04f28c252da2f0cb9  wsgi-lsapi-2.1.tgz" | sha256sum -c --quiet - || exit 1
      Run_Upgrade_Command tar xf wsgi-lsapi-2.1.tgz || exit 1
      cd wsgi-lsapi-2.1 || exit 1
      env -u PYTHONHOME -u PYTHONPATH "$runtime_python" -I /usr/local/CyberCP/install/lswsgi_idle_lock.py main.c \
        || echo 'WARNING: lswsgi is built without the idle lock change.' | tee -a /var/log/cyberpanel_upgrade_debug.log
    fi
    Run_Upgrade_Command env -u PYTHONHOME -u PYTHONPATH "$runtime_python" ./configure.py || exit 1
    Run_Upgrade_Command make || exit 1
    [[ -s lswsgi && -x lswsgi ]] || exit 1
    # A failed download/build must not remove an existing destination binary.
    install -m 755 lswsgi "$staged_binary" || exit 1
    mv -f "$staged_binary" "$destination" || exit 1
  )
  build_status=$?
  rm -f "$staged_binary"
  rm -rf "$build_directory"
  return "$build_status"
}

# The release's requirements file for this system (plogical/panelRuntime.py
# requirements_name chooses the same for upgrades started from the panel).
Release_Requirements_Name() {
  if [[ "$Server_OS_Version" = "22" || "$Server_OS_Version" = "24" || "$Server_OS_Version" = "26" \
      || "$Server_OS_Version" = "9" || "$Server_OS_Version" = "10" ]]; then
    echo requirments.txt
  else
    echo requirments-old.txt
  fi
}

# Django 5.2, which requirments.txt installs on Python 3.10 and later, refuses
# MariaDB before 10.5 and MySQL before 8.0.11 when it connects, so the upgraded
# panel would not start. Stop before anything changes; the server keeps its
# current release. A server that keeps its Django is not checked. For one that
# would get Django 5.2, a database server whose version cannot be read stops the
# upgrade too. plogical/upgrade.py (checkDatabaseServerForDjango) does the same
# for upgrades started from the panel.
Check_Database_For_Django() {
  local runtime_python="${CyberPanel_Python:-/usr/bin/python3}"
  local python_version interpreter answer='' status=3 check
  [[ "$(Release_Requirements_Name)" = requirments.txt ]] || return 0
  python_version=$(env -u PYTHONHOME -u PYTHONPATH "$runtime_python" -c 'import sys; print(sys.version_info[0] * 1000 + sys.version_info[1])' 2>/dev/null)
  if [[ ! "$python_version" =~ ^[0-9]+$ ]]; then
    echo "Upgrade stopped before any change: $runtime_python did not report its version, so the Django this upgrade installs is not known." >&2
    return 1
  fi
  (( python_version >= 3010 )) || return 0
  # Exit 0: accepted, 1: too old, 2: version not readable, 3: no MySQLdb in this interpreter.
  check=$(cat <<'PYTHON'
import json, re, sys
try:
    import MySQLdb
except Exception:
    sys.exit(3)
needs = {'MariaDB': (10, 5), 'MySQL': (8, 0, 11)}
try:
    with open('/etc/cyberpanel/mysqlPassword') as source:
        data = source.read()
    try:
        admin = json.loads(data)
    except ValueError:
        admin = None
    if isinstance(admin, dict):
        options = {'host': admin['mysqlhost'], 'port': int(admin.get('mysqlport') or 3306),
                   'user': admin['mysqluser'], 'passwd': admin['mysqlpassword']}
    else:
        options = {'user': 'root', 'passwd': data.split('\n', 1)[0]}
    connection = MySQLdb.connect(connect_timeout=15, **options)
    try:
        cursor = connection.cursor()
        cursor.execute('SELECT VERSION()')
        text = str(cursor.fetchone()[0])
    finally:
        connection.close()
    found = re.match(r'\s*(\d+)\.(\d+)\.(\d+)', text)
    if not found:
        raise ValueError('unrecognised version %r' % text[:60])
except Exception as error:
    print(str(error).splitlines()[0][:200] if str(error) else type(error).__name__)
    sys.exit(2)
name = 'MariaDB' if 'mariadb' in text.lower() else 'MySQL'
have = tuple(int(part) for part in found.groups())
print('%s %s' % (name, '.'.join(str(part) for part in have)))
sys.exit(0 if have >= needs[name] else 1)
PYTHON
)
  for interpreter in /usr/local/CyberCP/bin/python /usr/local/CyberPanel/bin/python "$runtime_python"; do
    [[ -x "$interpreter" ]] || continue
    answer=$(env -u PYTHONHOME -u PYTHONPATH "$interpreter" -c "$check" 2>&1)
    status=$?
    [[ "$status" -eq 3 ]] || break
  done
  case "$status" in
    0)
      echo "Database server $answer accepted by the Django of this release."
      return 0 ;;
    1)
      echo "Upgrade stopped before any change: this CyberPanel release moves the panel to Django 5.2, which needs MariaDB 10.5 or MySQL 8.0.11 or later. The panel database server runs $answer. Upgrade the database server first, then run this upgrade again. The server keeps its current CyberPanel version." >&2 ;;
    3)
      echo "Upgrade stopped before any change: this CyberPanel release moves the panel to Django 5.2, which needs MariaDB 10.5 or MySQL 8.0.11 or later, and no Python with the MySQL client module was found to read the version of the panel database server. The server keeps its current CyberPanel version." >&2 ;;
    *)
      echo "Upgrade stopped before any change: this CyberPanel release moves the panel to Django 5.2, which needs MariaDB 10.5 or MySQL 8.0.11 or later, and the version of the panel database server could not be read (${answer:-no answer}). Make sure the database server is running and reachable with the account in /etc/cyberpanel/mysqlPassword, then run this upgrade again. The server keeps its current CyberPanel version." >&2 ;;
  esac
  return 1
}

Download_Requirement() {
  local requirements_file="${1:-/usr/local/requirments.txt}"
  local temporary_requirements
  local requirements_name
  local attempt

  requirements_name=$(Release_Requirements_Name)
  temporary_requirements=$(mktemp "${requirements_file}.download.XXXXXX") || return 1
  for attempt in {1..50}; do
    if Run_Upgrade_Command wget -O "$temporary_requirements" "${Git_Content_URL}/${Branch_Name}/${requirements_name}" \
        && grep -q '^Django==' "$temporary_requirements"; then
      if mv -f "$temporary_requirements" "$requirements_file"; then
        return 0
      fi
      break
    fi
    echo "Requirements download failed (attempt $attempt/50)." >&2
    if [[ "$attempt" -lt 50 ]]; then
      sleep 30
    fi
  done
  rm -f "$temporary_requirements"
  echo 'Unable to download valid requirements for the selected release.' >&2
  return 1
}

# Print the Django version a requirements file pins for one interpreter. A pin
# may carry a python_version marker (Django 5.2 needs Python 3.10, so
# requirments.txt pins another release for Python 3.9); the first pin whose
# marker holds for that interpreter applies, as for pip. A marker of another
# kind prints nothing, so the check fails instead of guessing.
Required_Django_Version() {
  local runtime_python="$1"
  local requirements_file="$2"
  local line marker operator wanted limit have=''
  local pin='^Django==([^[:space:];]+)[[:space:]]*(;(.*))?$'
  local condition='^[[:space:]]*python_version[[:space:]]*(<=|>=|==|!=|<|>)[[:space:]]*["'"'"']([0-9]+)\.([0-9]+)["'"'"'][[:space:]]*$'

  while IFS= read -r line || [[ -n "$line" ]]; do
    line="${line%%#*}"
    line="${line%"${line##*[![:space:]]}"}"
    [[ "$line" =~ $pin ]] || continue
    wanted="${BASH_REMATCH[1]}"
    marker="${BASH_REMATCH[3]}"
    if [[ -n "${marker//[[:space:]]/}" ]]; then
      [[ "$marker" =~ $condition ]] || return 1
      operator="${BASH_REMATCH[1]}"
      limit=$(( 10#${BASH_REMATCH[2]} * 1000 + 10#${BASH_REMATCH[3]} ))
      if [[ -z "$have" ]]; then
        have=$(env -u PYTHONHOME -u PYTHONPATH "$runtime_python" -c 'import sys; print(sys.version_info[0] * 1000 + sys.version_info[1])' 2>/dev/null) || return 1
        [[ "$have" =~ ^[0-9]+$ ]] || return 1
      fi
      case "$operator" in
        '<') (( have < limit )) ;;
        '<=') (( have <= limit )) ;;
        '>') (( have > limit )) ;;
        '>=') (( have >= limit )) ;;
        '==') (( have == limit )) ;;
        '!=') (( have != limit )) ;;
      esac || continue
    fi
    printf '%s\n' "$wanted"
    return 0
  done < "$requirements_file"
  return 1
}

Validate_Python_Requirements() {
  local runtime_python="$1"
  local requirements_file="$2"
  local expected_django
  local actual_django

  expected_django=$(Required_Django_Version "$runtime_python" "$requirements_file")
  if [[ -z "$expected_django" ]]; then
    echo -e "[$(date +"%Y-%m-%d %H:%M:%S")] ERROR: No pinned Django version found in $requirements_file" | tee -a /var/log/cyberpanel_upgrade_debug.log
    return 1
  fi

  if ! actual_django=$(
    env -u PYTHONHOME -u PYTHONPATH "$runtime_python" -c 'import django; print(django.get_version())' 2>/dev/null
  ); then
    echo "ERROR: Django verification failed in $runtime_python" >&2
    return 1
  fi
  if [[ "$actual_django" != "$expected_django" ]]; then
    echo -e "[$(date +"%Y-%m-%d %H:%M:%S")] ERROR: $runtime_python loaded Django ${actual_django:-unavailable}; expected $expected_django" | tee -a /var/log/cyberpanel_upgrade_debug.log
    return 1
  fi

  echo -e "[$(date +"%Y-%m-%d %H:%M:%S")] Verified Django $actual_django in $runtime_python" | tee -a /var/log/cyberpanel_upgrade_debug.log
  return 0
}

# lswsgi/lscpd loads Django with PYTHONHOME=/usr on several OS versions. Packages installed only into
# /usr/local/CyberCP (venv) are invisible to that runtime; mirror the requirements into system Python.
# See PEP 668 (https://peps.python.org/pep-0668/) — Debian/Ubuntu and others ship EXTERNALLY-MANAGED;
# pip needs --break-system-packages or PIP_BREAK_SYSTEM_PACKAGES=1 for intentional system-wide installs.
Repair_Pip_Filelock_Compatibility() {
  local runtime_python="$1"
  shift
  # An earlier upgrade may have overlaid filelock 4 on the distribution's
  # virtualenv, which requires 3.x. --ignore-installed leaves stale 4.x metadata,
  # so repair pip-owned overlays with an ordinary downgrade before installing
  # the constrained requirements. Never uninstall an OS-owned filelock.
  if env -u PYTHONHOME -u PYTHONPATH "$runtime_python" -c '
import sys
from importlib.metadata import distribution
package = distribution("filelock")
pip_owned = (package.read_text("INSTALLER") or "").strip() == "pip"
sys.exit(0 if pip_owned and int(package.version.split(".")[0]) >= 4 else 1)
' >/dev/null 2>&1; then
    Run_Upgrade_Command env -u PYTHONHOME -u PYTHONPATH PIP_DISABLE_PIP_VERSION_CHECK=1 "$runtime_python" -m pip install --upgrade --no-deps "filelock<4" "$@" || return 1
  fi
  return 0
}

Install_CyberCP_Runtime_Python_Requirements() {
  local requirements_file="${1:-/etc/cyberpanel/cyberpanel-requirments-runtime.txt}"
  # Check_OS selects Python 3.12 on Ubuntu 26. Never select an activated
  # upgrade-tool virtualenv through PATH for the system LSCPD runtime.
  local runtime_python="${CyberPanel_Python:-/usr/bin/python3}"
  local install_status
  local externally_managed=0
  local -a pip_extra=()

  if [[ ! -x "$runtime_python" || ! -s "$requirements_file" ]] \
      || ! grep -q '^Django==' "$requirements_file"; then
    echo 'System runtime interpreter or release requirements are unavailable.' >&2
    return 1
  fi
  if ! env -u PYTHONHOME -u PYTHONPATH "$runtime_python" -m pip --version >/dev/null 2>&1; then
    Run_Upgrade_Command env -u PYTHONHOME -u PYTHONPATH "$runtime_python" -m ensurepip --upgrade || return 1
  fi
  if ! env -u PYTHONHOME -u PYTHONPATH "$runtime_python" -m pip --version >/dev/null 2>&1; then
    echo 'The selected system runtime has no usable pip module.' >&2
    return 1
  fi
  if compgen -G '/usr/lib/python3.*/EXTERNALLY-MANAGED' >/dev/null 2>&1 \
      || compgen -G '/usr/lib64/python3.*/EXTERNALLY-MANAGED' >/dev/null 2>&1; then
    externally_managed=1
    pip_extra+=(--break-system-packages)
  fi
  if [[ "$externally_managed" -eq 1 ]]; then
    # pip belongs to the OS package manager on Debian/Ubuntu. Trying to upgrade
    # it makes pip uninstall the distro package and fails because it has no
    # pip RECORD file. Leave that pip in place and overlay only our runtime
    # build dependencies without uninstalling distro-owned files.
    Run_Upgrade_Command env -u PYTHONHOME -u PYTHONPATH PIP_DISABLE_PIP_VERSION_CHECK=1 "$runtime_python" -m pip install --upgrade --ignore-installed "$(Requirements_Setuptools "$requirements_file")" wheel packaging "${pip_extra[@]}" || return 1
  else
    Run_Upgrade_Command env -u PYTHONHOME -u PYTHONPATH PIP_DISABLE_PIP_VERSION_CHECK=1 "$runtime_python" -m pip install --upgrade pip "$(Requirements_Setuptools "$requirements_file")" wheel packaging || return 1
  fi
  Repair_Pip_Filelock_Compatibility "$runtime_python" "${pip_extra[@]}" || return 1
  Run_Upgrade_Command env -u PYTHONHOME -u PYTHONPATH PIP_DISABLE_PIP_VERSION_CHECK=1 "$runtime_python" -m pip install --default-timeout=3600 --ignore-installed "${pip_extra[@]}" -r "$requirements_file"
  install_status=$?
  if [[ "$install_status" -ne 0 ]]; then
    Run_Upgrade_Command env -u PYTHONHOME -u PYTHONPATH PIP_DISABLE_PIP_VERSION_CHECK=1 PIP_BREAK_SYSTEM_PACKAGES=1 "$runtime_python" -m pip install --default-timeout=3600 --ignore-installed --break-system-packages -r "$requirements_file"
    install_status=$?
  fi
  if [[ "$install_status" -ne 0 ]]; then
    echo "System runtime requirements installation failed with exit $install_status." >&2
    return "$install_status"
  fi
  Validate_Python_Requirements "$runtime_python" "$requirements_file" || return 1
  if ! Run_Upgrade_Command env PYTHONHOME=/usr PYTHONPATH= "$runtime_python" -c 'import django, docker, CloudFlare'; then
    echo 'Required modules cannot be imported in the system LSCPD runtime.' >&2
    return 1
  fi
  return 0
}

Configure_LSCPD_Python_Environment() {
  local environment_file="${LSCPD_PYTHON_ENV_FILE:-/usr/local/lscp/conf/pythonenv.conf}"
  local runtime_root="${CYBERCP_RUNTIME_ROOT:-/usr/local/CyberCP}"
  local runtime_site=""

  if [[ "${Server_OS:-}" = "Ubuntu" ]] && [[ "${Server_OS_Version:-}" = "24" ]] \
    && [[ -x "$runtime_root/bin/python" ]]; then
    runtime_site="$("$runtime_root/bin/python" -c 'import site; print(site.getsitepackages()[0])' 2>/dev/null || true)"
    if [[ "$runtime_site" = "$runtime_root"/lib/python*/site-packages ]] && [[ -d "$runtime_site" ]]; then
      printf 'PYTHONHOME=/usr\nPYTHONPATH=.:%s:%s\n' "$runtime_root" "$runtime_site" > "$environment_file"
      return 0
    fi
  fi

  printf 'PYTHONHOME=/usr\n' > "$environment_file"
}



Pre_Upgrade_Required_Components() {

# Check if CyberCP directory exists but is incomplete/damaged
echo -e "[$(date +"%Y-%m-%d %H:%M:%S")] Checking CyberCP directory integrity..." | tee -a /var/log/cyberpanel_upgrade_debug.log

# Define essential CyberCP components
# NOTE: only list directories that actually exist in the repo. There is no
# top-level "manage" directory (the real ones are managePHP/manageSSL/
# manageServices and the manage.py file), so listing it flagged every healthy
# install as damaged and triggered an unnecessary — sometimes destructive —
# recovery re-clone (#1720).
CYBERCP_ESSENTIAL_DIRS=(
    "/usr/local/CyberCP/CyberCP"
    "/usr/local/CyberCP/plogical"
    "/usr/local/CyberCP/websiteFunctions"
)

CYBERCP_MISSING=0
for dir in "${CYBERCP_ESSENTIAL_DIRS[@]}"; do
    if [ ! -d "$dir" ]; then
        echo -e "[$(date +"%Y-%m-%d %H:%M:%S")] WARNING: Essential directory missing: $dir" | tee -a /var/log/cyberpanel_upgrade_debug.log
        CYBERCP_MISSING=1
    fi
done

# If essential directories are missing, perform recovery
if [ $CYBERCP_MISSING -eq 1 ]; then
    echo -e "[$(date +"%Y-%m-%d %H:%M:%S")] RECOVERY: CyberCP installation appears damaged or incomplete. Initiating recovery..." | tee -a /var/log/cyberpanel_upgrade_debug.log
    
    # Backup any remaining configuration files if they exist
    if [ -f "/usr/local/CyberCP/CyberCP/settings.py" ]; then
        echo -e "[$(date +"%Y-%m-%d %H:%M:%S")] Backing up existing settings.py..." | tee -a /var/log/cyberpanel_upgrade_debug.log
        cp /usr/local/CyberCP/CyberCP/settings.py /tmp/cyberpanel_settings_backup.py
    fi
    
    # Clone fresh CyberPanel repository
    echo -e "[$(date +"%Y-%m-%d %H:%M:%S")] Cloning fresh CyberPanel repository for recovery..." | tee -a /var/log/cyberpanel_upgrade_debug.log
    cd /usr/local
    rm -rf CyberCP_recovery_tmp
    
    if git clone https://github.com/usmannasir/cyberpanel CyberCP_recovery_tmp; then
        echo -e "[$(date +"%Y-%m-%d %H:%M:%S")] Repository cloned successfully for recovery" | tee -a /var/log/cyberpanel_upgrade_debug.log
        
        # Checkout the appropriate branch
        cd CyberCP_recovery_tmp
        git checkout "$Branch_Name" 2>/dev/null || git checkout stable
        
        # Copy missing components while preserving existing configurations
        for dir in "${CYBERCP_ESSENTIAL_DIRS[@]}"; do
            if [ ! -d "$dir" ]; then
                # Extract relative path after /usr/local/CyberCP/
                relative_path=${dir#/usr/local/CyberCP/}
                if [ -d "/usr/local/CyberCP_recovery_tmp/$relative_path" ]; then
                    echo -e "[$(date +"%Y-%m-%d %H:%M:%S")] Restoring missing directory: $dir" | tee -a /var/log/cyberpanel_upgrade_debug.log
                    mkdir -p "$(dirname "$dir")"
                    cp -r "/usr/local/CyberCP_recovery_tmp/$relative_path" "$dir"
                fi
            fi
        done
        
        # Restore settings.py if it was backed up
        if [ -f "/tmp/cyberpanel_settings_backup.py" ]; then
            echo -e "[$(date +"%Y-%m-%d %H:%M:%S")] Restoring backed up settings.py..." | tee -a /var/log/cyberpanel_upgrade_debug.log
            cp /tmp/cyberpanel_settings_backup.py /usr/local/CyberCP/CyberCP/settings.py
        fi
        
        # Clean up temporary clone
        rm -rf /usr/local/CyberCP_recovery_tmp
        
        echo -e "[$(date +"%Y-%m-%d %H:%M:%S")] Recovery completed. CyberCP structure restored." | tee -a /var/log/cyberpanel_upgrade_debug.log
    else
        echo -e "[$(date +"%Y-%m-%d %H:%M:%S")] ERROR: Failed to clone repository for recovery" | tee -a /var/log/cyberpanel_upgrade_debug.log
        echo -e "[$(date +"%Y-%m-%d %H:%M:%S")] Please run full installation instead of upgrade" | tee -a /var/log/cyberpanel_upgrade_debug.log
        exit 1
    fi
    
    cd /root/cyberpanel_upgrade_tmp || cd /root
fi

if [ "$Server_OS" = "Ubuntu" ]; then
  echo -e "[$(date +"%Y-%m-%d %H:%M:%S")] Preparing Ubuntu environment for virtualenv..." | tee -a /var/log/cyberpanel_upgrade_debug.log
  rm -rf /usr/local/CyberPanel
  
  # For Ubuntu 22.04 and 24.04, handle virtualenv installation properly
  if [[ "$Server_OS_Version" = "22" ]] || [[ "$Server_OS_Version" = "24" ]] || [[ "$Server_OS_Version" = "26" ]]; then
    if [[ "$Server_OS_Version" = "24" ]] || [[ "$Server_OS_Version" = "26" ]]; then
      echo -e "[$(date +"%Y-%m-%d %H:%M:%S")] Ubuntu ${Server_OS_Version}.04: Using apt for virtualenv installation (externally-managed-environment policy)..." | tee -a /var/log/cyberpanel_upgrade_debug.log
      # Ubuntu 24.04+ has externally-managed-environment, use apt
      DEBIAN_FRONTEND=noninteractive apt-get install -y python3-virtualenv python3-venv
    else
      echo -e "[$(date +"%Y-%m-%d %H:%M:%S")] Ubuntu 22.04: Installing/upgrading virtualenv with proper dependencies..." | tee -a /var/log/cyberpanel_upgrade_debug.log
      # Remove system virtualenv if it exists to avoid conflicts
      apt remove -y python3-virtualenv 2>/dev/null || true
      # Install latest virtualenv via pip
      pip3 install --upgrade pip setuptools wheel
      pip3 install --upgrade virtualenv
    fi
  else
    pip3 install --upgrade virtualenv
  fi
else
  rm -rf /usr/local/CyberPanel
  if [ -e /usr/bin/pip3 ]; then
    PIP3="/usr/bin/pip3"
  else
    PIP3="pip3.6"
  fi
  $PIP3 install --default-timeout=3600 virtualenv
  Check_Return
fi

if [[ -f /usr/local/CyberPanel/bin/python2 ]]; then
  echo -e "\nPython 2 dectected, doing re-setup...\n"
  rm -rf /usr/local/CyberPanel/bin
  if [[ "$Server_OS" = "Ubuntu" ]] && ([[ "$Server_OS_Version" = "22" ]] || [[ "$Server_OS_Version" = "24" ]] || [[ "$Server_OS_Version" = "26" ]]); then
    echo -e "[$(date +"%Y-%m-%d %H:%M:%S")] Ubuntu $Server_OS_Version detected, using $CyberPanel_Python -m venv..." | tee -a /var/log/cyberpanel_upgrade_debug.log
    "$CyberPanel_Python" -m venv /usr/local/CyberPanel
  elif [[ "$Server_OS" = "CentOS" ]] && ([[ "$Server_OS_Version" = "9" ]] || [[ "$Server_OS_Version" = "10" ]]); then
    PYTHON_PATH=$(which python3 2>/dev/null || which python3.9 2>/dev/null || echo "/usr/bin/python3")
    virtualenv -p "$PYTHON_PATH" /usr/local/CyberPanel
  else
    virtualenv -p /usr/bin/python3 --system-site-packages /usr/local/CyberPanel
  fi
  Check_Return
elif [[ -d /usr/local/CyberPanel/bin/ ]]; then
  echo -e "\nNo need to re-setup virtualenv at /usr/local/CyberPanel...\n"
else
  #!/bin/bash

echo -e "\nNothing found, need fresh setup...\n"

# Attempt to create a virtual environment
if [[ "$Server_OS" = "Ubuntu" ]] && ([[ "$Server_OS_Version" = "22" ]] || [[ "$Server_OS_Version" = "24" ]] || [[ "$Server_OS_Version" = "26" ]]); then
  echo -e "[$(date +"%Y-%m-%d %H:%M:%S")] Ubuntu $Server_OS_Version detected, using $CyberPanel_Python -m venv..." | tee -a /var/log/cyberpanel_upgrade_debug.log
  "$CyberPanel_Python" -m venv /usr/local/CyberPanel
elif [[ "$Server_OS" = "CentOS" ]] && ([[ "$Server_OS_Version" = "9" ]] || [[ "$Server_OS_Version" = "10" ]]); then
  PYTHON_PATH=$(which python3 2>/dev/null || which python3.9 2>/dev/null || echo "/usr/bin/python3")
  virtualenv -p "$PYTHON_PATH" /usr/local/CyberPanel
else
  virtualenv -p /usr/bin/python3 --system-site-packages /usr/local/CyberPanel
fi

# Check if the virtualenv command failed
if [ $? -ne 0 ]; then
    echo "virtualenv command failed."

    # Check if the operating system is AlmaLinux
    if grep -q "AlmaLinux" /etc/os-release; then
        echo "Operating system is AlmaLinux."

        # Check if the 'packaging' module is installed via RPM
        if rpm -q python3-packaging >/dev/null 2>&1; then
            echo "'packaging' module installed via RPM. Proceeding with uninstallation."

            # Uninstall the 'packaging' module using RPM
            sudo dnf remove python3-packaging -y

            # Check if uninstallation was successful
            if [ $? -eq 0 ]; then
                echo "Successfully uninstalled 'packaging' module."

                # Install and upgrade 'packaging' using pip
                pip install --upgrade packaging

                # Verify the installation
                if [ $? -eq 0 ]; then
                    echo "'packaging' module reinstalled and upgraded successfully."
                    if [[ "$Server_OS" = "Ubuntu" ]] && ([[ "$Server_OS_Version" = "22" ]] || [[ "$Server_OS_Version" = "24" ]] || [[ "$Server_OS_Version" = "26" ]]); then
                        echo -e "[$(date +"%Y-%m-%d %H:%M:%S")] Ubuntu $Server_OS_Version detected, using $CyberPanel_Python -m venv..." | tee -a /var/log/cyberpanel_upgrade_debug.log
                        "$CyberPanel_Python" -m venv /usr/local/CyberPanel
                    elif [[ "$Server_OS" = "CentOS" ]] && ([[ "$Server_OS_Version" = "9" ]] || [[ "$Server_OS_Version" = "10" ]]); then
                        PYTHON_PATH=$(which python3 2>/dev/null || which python3.9 2>/dev/null || echo "/usr/bin/python3")
                        virtualenv -p "$PYTHON_PATH" /usr/local/CyberPanel
                    else
                        virtualenv -p /usr/bin/python3 --system-site-packages /usr/local/CyberPanel
                    fi
                else
                    echo "Failed to install 'packaging' module using pip."
                fi
            else
                echo "Failed to uninstall 'packaging' module using RPM."
            fi
        else
            echo "'packaging' module is not installed via RPM. No action taken."
        fi
    else
        echo "Operating system is not AlmaLinux. No action taken."
    fi
else
    echo "virtualenv command executed successfully."
fi
fi

# shellcheck disable=SC1091
. /usr/local/CyberPanel/bin/activate
# The requirements first: they say which setuptools the environment may have.
Download_Requirement || exit 1

if ! /usr/local/CyberPanel/bin/python -m pip install --upgrade pip "$(Requirements_Setuptools /usr/local/requirments.txt)" wheel packaging; then
  echo -e "[$(date +"%Y-%m-%d %H:%M:%S")] FATAL: Unable to prepare the CyberPanel upgrade environment" | tee -a /var/log/cyberpanel_upgrade_debug.log
  exit 1
fi

if ! /usr/local/CyberPanel/bin/python -m pip install --default-timeout=3600 --ignore-installed -r /usr/local/requirments.txt; then
  echo -e "[$(date +"%Y-%m-%d %H:%M:%S")] FATAL: Unable to install CyberPanel upgrade requirements" | tee -a /var/log/cyberpanel_upgrade_debug.log
  exit 1
fi

if ! Validate_Python_Requirements /usr/local/CyberPanel/bin/python /usr/local/requirments.txt; then
  echo -e "[$(date +"%Y-%m-%d %H:%M:%S")] FATAL: CyberPanel upgrade environment failed validation" | tee -a /var/log/cyberpanel_upgrade_debug.log
  exit 1
fi

#virtualenv -p /usr/bin/python3 --system-site-packages /usr/local/CyberPanel
#  Check_Return

# raw.githubusercontent.com intermittently answers HTTP 429; running an error
# page through Python later fails in confusing ways, so validate every staged
# source file before use.
Download_Upgrade_Source() {
  local Source_Path="$1"
  local Destination="$2"
  local Expected_Pattern="$3"

  for i in {1..3}; do
    rm -f "$Destination"
    wget -q -O "$Destination" "${Git_Content_URL}/${Branch_Name}/${Source_Path}"
    if grep -q -- "$Expected_Pattern" "$Destination" 2>/dev/null ; then
      return 0
    fi
    echo -e "[$(date +"%Y-%m-%d %H:%M:%S")] ${Destination} download failed or returned invalid content (attempt $i/3), GitHub may be rate limiting (HTTP 429). Retrying in 15 seconds..." | tee -a /var/log/cyberpanel_upgrade_debug.log
    sleep 15
  done

  echo -e "\nFailed to download ${Destination} from ${Git_Content_URL}/${Branch_Name}/${Source_Path}"
  echo -e "This is usually a temporary GitHub rate limit (HTTP 429 Too Many Requests). Please retry the upgrade later.\n"
  return 1
}

Download_Upgrade_Source "plogical/upgrade.py" "upgrade.py" "^import " || exit 1
Download_Upgrade_Source "cyberpanel_version.py" "cyberpanel_version.py" "^VERSION" || exit 1
if grep -q '^from cyberpanel_firewall_migration import ' upgrade.py; then
  Download_Upgrade_Source "cyberpanel_firewall_migration.py" "cyberpanel_firewall_migration.py" "^CSF_UPGRADE_MESSAGE" || exit 1
fi
if grep -q '^from lscpd_binary import ' upgrade.py; then
  Download_Upgrade_Source "lscpd_binary.py" "lscpd_binary.py" "^def select_lscpd_binary(" || exit 1
fi
if grep -q '^def load_ols_security_assets(' upgrade.py; then
  Download_Upgrade_Source "plogical/olsSecurityAssets.py" "olsSecurityAssets.py" "^class SecurityAssetsTransaction" || exit 1
fi

if grep -q 'olsParserRecovery.py' upgrade.py; then
  Download_Upgrade_Source "plogical/olsParserRecovery.py" "olsParserRecovery.py" "^def require_known_failure(" || exit 1
fi
if grep -q 'olsServiceControl.py' upgrade.py; then
  Download_Upgrade_Source "plogical/olsServiceControl.py" "olsServiceControl.py" "^class OLSService:" || exit 1
  if grep -q 'olsWatchdog.py' olsServiceControl.py; then
    Download_Upgrade_Source "plogical/olsWatchdog.py" "olsWatchdog.py" "^def prepare_watchdog(" || exit 1
    Download_Upgrade_Source "CPScripts/watchdog.sh" "watchdog.sh" "^#!/bin/bash" || exit 1
  fi
fi
if grep -q 'olsNativeValidation.py' upgrade.py; then
  Download_Upgrade_Source "plogical/olsNativeValidation.py" "olsNativeValidation.py" "^def validate(" || exit 1
fi
if grep -q 'olsStockClassifier.py' upgrade.py; then
  Download_Upgrade_Source "plogical/olsStockClassifier.py" "olsStockClassifier.py" "^def stock_recovery_hint(" || exit 1
fi
if grep -q 'olsSwapRepair.py' upgrade.py; then
  Download_Upgrade_Source "plogical/olsSwapRepair.py" "olsSwapRepair.py" "^def repair(" || exit 1
fi

if [[ "$Server_Country" = "CN" ]] ; then
  sed -i 's|git clone https://github.com/usmannasir/cyberpanel|echo git cloned|g' upgrade.py

  Retry_Command "git clone ${Git_Clone_URL}"
    Check_Return "git clone ${Git_Clone_URL}"

  # shellcheck disable=SC2086
  sed -i 's|https://raw.githubusercontent.com/usmannasir/cyberpanel/stable/install/litespeed/httpd_config.xml|'${Git_Content_URL}/${Branch_Name}'//install/litespeed/httpd_config.xml|g' upgrade.py
  sed -i 's|https://cyberpanel.sh/composer.sh|https://gitee.com/qtwrk/cyberpanel/raw/stable/install/composer_cn.sh|g' upgrade.py
fi

}

Pre_Upgrade_Setup_Git_URL() {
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

Pre_Upgrade_Branch_Input() {
  echo -e "\nPress the Enter key to continue with latest version, or enter specific version such as: \e[31m1.9.4\e[39m , \e[31m1.9.5\e[39m ...etc"
  echo -e "\nIf nothing is input in 10 seconds, script will proceed with the latest stable version. "
  echo -e "\nPlease press the Enter key or specify a version number, or wait for 10 seconds: "
  printf "%s" ""
  read -r -t 10 Tmp_Input
  if [[ $Tmp_Input = "" ]]; then
    echo -e "Branch name set to $Branch_Name"
  else
    Branch_Check "$Tmp_Input"
  fi
}

Main_Upgrade() {
echo -e "\n[$(date +"%Y-%m-%d %H:%M:%S")] Starting Main_Upgrade function..." | tee -a /var/log/cyberpanel_upgrade_debug.log
echo -e "[$(date +"%Y-%m-%d %H:%M:%S")] Running: /usr/local/CyberPanel/bin/python upgrade.py $Branch_Name" | tee -a /var/log/cyberpanel_upgrade_debug.log

# Stream progress immediately; command substitution hid the entire upgrade
# until Python exited and made a working upgrade look stuck at this point.
local upgrade_output_file
local upgrade_status
if ! upgrade_output_file=$(mktemp /tmp/cyberpanel-upgrade-output.XXXXXX); then
    echo 'ERROR: Unable to create the upgrade output file.' >&2
    UPGRADE_FAILED=1
    return 1
fi
local started_upgrade=0
if /usr/local/CyberPanel/bin/python -c 'import django, MySQLdb'; then
    started_upgrade=1
    /usr/local/CyberPanel/bin/python -u upgrade.py "$Branch_Name" 2>&1 | tee -a /var/log/cyberpanel_upgrade_debug.log "$upgrade_output_file"
    upgrade_status=("${PIPESTATUS[@]}")
    RETURN_CODE=${upgrade_status[0]}
    if [[ "$RETURN_CODE" -eq 0 && "${upgrade_status[1]}" -ne 0 ]]; then
        RETURN_CODE=${upgrade_status[1]}
    fi
else
    RETURN_CODE=1
fi
rm -f "$upgrade_output_file"

echo -e "[$(date +"%Y-%m-%d %H:%M:%S")] Python upgrade.py returned code: $RETURN_CODE" | tee -a /var/log/cyberpanel_upgrade_debug.log

# An OLS preflight/transaction refusal cannot be repaired by switching Python.
# Exit before the fallback and all post-upgrade service changes.
if [[ "$RETURN_CODE" -eq 78 ]]; then
    echo "Upgrade stopped at the OpenLiteSpeed check. See the diagnostic above." >&2
    exit 78
fi
if [[ "$started_upgrade" -eq 1 && "$RETURN_CODE" -ne 0 ]]; then
    echo "The upgrade process failed. Review the log before retrying. Further service changes were stopped." >&2
    exit "$RETURN_CODE"
fi

# Check if the command was successful (return code 0)
if [ $RETURN_CODE -eq 0 ]; then
    echo "Upgrade successful."
    echo -e "[$(date +"%Y-%m-%d %H:%M:%S")] First upgrade attempt successful" | tee -a /var/log/cyberpanel_upgrade_debug.log
else
    echo -e "[$(date +"%Y-%m-%d %H:%M:%S")] The primary Python could not load the upgrade dependencies. Starting isolated fallback..." | tee -a /var/log/cyberpanel_upgrade_debug.log


  rm -rf /usr/local/CyberPanelTemp
  
  echo -e "[$(date +"%Y-%m-%d %H:%M:%S")] Creating temporary virtual environment for fallback upgrade..." | tee -a /var/log/cyberpanel_upgrade_debug.log
  
  # Keep fallback dependencies isolated from incompatible system Python packages.
  if "$CyberPanel_Python" -m venv /usr/local/CyberPanelTemp 2>/dev/null; then
    echo -e "[$(date +"%Y-%m-%d %H:%M:%S")] Temporary virtualenv created with $CyberPanel_Python -m venv" | tee -a /var/log/cyberpanel_upgrade_debug.log
  else
    # Fallback to virtualenv command
    echo -e "[$(date +"%Y-%m-%d %H:%M:%S")] Trying virtualenv command for temporary environment..." | tee -a /var/log/cyberpanel_upgrade_debug.log
    virtualenv -p "$CyberPanel_Python" /usr/local/CyberPanelTemp 2>&1 | tee -a /var/log/cyberpanel_upgrade_debug.log
  fi

FALLBACK_CODE=1
if [[ ! -x /usr/local/CyberPanelTemp/bin/python ]]; then
  echo -e "[$(date +"%Y-%m-%d %H:%M:%S")] ERROR: Unable to create the isolated fallback environment" | tee -a /var/log/cyberpanel_upgrade_debug.log
else
  if Download_Requirement && /usr/local/CyberPanelTemp/bin/python -m pip install --default-timeout=3600 --ignore-installed -r /usr/local/requirments.txt \
      && Validate_Python_Requirements /usr/local/CyberPanelTemp/bin/python /usr/local/requirments.txt; then
    echo -e "[$(date +"%Y-%m-%d %H:%M:%S")] Running fallback: /usr/local/CyberPanelTemp/bin/python upgrade.py $Branch_Name" | tee -a /var/log/cyberpanel_upgrade_debug.log
    /usr/local/CyberPanelTemp/bin/python -u upgrade.py "$Branch_Name" 2>&1 | tee -a /var/log/cyberpanel_upgrade_debug.log
    # Preserve failures from both the upgrader and its log writer.
    upgrade_status=("${PIPESTATUS[@]}")
    FALLBACK_CODE=${upgrade_status[0]}
    if [[ "$FALLBACK_CODE" -eq 0 && "${upgrade_status[1]}" -ne 0 ]]; then
      FALLBACK_CODE=${upgrade_status[1]}
    fi
  else
    echo -e "[$(date +"%Y-%m-%d %H:%M:%S")] ERROR: Fallback requirements could not be installed and validated" | tee -a /var/log/cyberpanel_upgrade_debug.log
  fi
fi

echo -e "[$(date +"%Y-%m-%d %H:%M:%S")] Fallback upgrade returned code: $FALLBACK_CODE" | tee -a /var/log/cyberpanel_upgrade_debug.log
if [ "$FALLBACK_CODE" -ne 0 ]; then
  UPGRADE_FAILED=1
  echo -e "[$(date +"%Y-%m-%d %H:%M:%S")] ERROR: Fallback upgrade.py also failed with code $FALLBACK_CODE" | tee -a /var/log/cyberpanel_upgrade_debug.log
fi

echo -e "[$(date +"%Y-%m-%d %H:%M:%S")] Removing temporary environment..." | tee -a /var/log/cyberpanel_upgrade_debug.log
rm -rf /usr/local/CyberPanelTemp

fi
if [[ "$UPGRADE_FAILED" -ne 0 ]]; then
    exit 1
fi

echo -e "\n[$(date +"%Y-%m-%d %H:%M:%S")] Starting post-upgrade cleanup..." | tee -a /var/log/cyberpanel_upgrade_debug.log

# Check if we need to recreate due to Python 2
NEEDS_RECREATE=0
if [[ -f /usr/local/CyberCP/bin/python2 ]]; then
  echo -e "[$(date +"%Y-%m-%d %H:%M:%S")] Found Python 2 in CyberCP, will recreate with Python 3..." | tee -a /var/log/cyberpanel_upgrade_debug.log
  NEEDS_RECREATE=1
fi

# Snapshot before cleanup; network/package/compiler failures must not destroy
# the previously installed panel runtime. Abort before deleting anything if the
# snapshot cannot be completed (for example, when the disk is full).
local runtime_backup runtime_failed=0
runtime_backup=$(mktemp -d /usr/local/CyberCP/.runtime-backup.XXXXXX) || return 1
if ! Backup_Panel_Runtime /usr/local/CyberCP "$runtime_backup"; then
  rm -rf "$runtime_backup"
  echo 'ERROR: Cannot preserve the existing panel runtime; rebuild aborted.' >&2
  return 1
fi

# Preserve an existing Python 3 environment. A missing or broken interpreter
# still requires recreation; the snapshot above protects both paths on failure.
if [[ $NEEDS_RECREATE -eq 1 ]] || [[ ! -x /usr/local/CyberCP/bin/python ]] \
    || ! env -u PYTHONHOME -u PYTHONPATH /usr/local/CyberCP/bin/python -c 'import sys; sys.exit(sys.version_info[0] != 3)' 2>/dev/null; then
  echo -e "[$(date +"%Y-%m-%d %H:%M:%S")] Removing old CyberCP virtual environment directories..." | tee -a /var/log/cyberpanel_upgrade_debug.log
  rm -rf /usr/local/CyberCP/bin
  rm -rf /usr/local/CyberCP/lib
  rm -rf /usr/local/CyberCP/lib64
  rm -rf /usr/local/CyberCP/pyvenv.cfg
  echo -e "[$(date +"%Y-%m-%d %H:%M:%S")] Creating/recreating CyberCP virtual environment with Python 3..." | tee -a /var/log/cyberpanel_upgrade_debug.log
  
  # First ensure the directory exists
  mkdir -p /usr/local/CyberCP
  
  # For Ubuntu 22.04+, we need to handle virtualenv differently
  VENV_SUCCESS=0
  
  # First try using python3 -m venv (more reliable on Ubuntu 22.04)
  echo -e "[$(date +"%Y-%m-%d %H:%M:%S")] Attempting to create virtual environment using python3 -m venv..." | tee -a /var/log/cyberpanel_upgrade_debug.log
  # Keep the panel runtime isolated. Inheriting distribution packages can make
  # pip complete successfully while Python imports an older or partially
  # replaced Django dependency from /usr/lib, causing verification to fail.
  virtualenv_output=$("$CyberPanel_Python" -m venv /usr/local/CyberCP 2>&1)
  VENV_CODE=$?
  echo "$virtualenv_output" | tee -a /var/log/cyberpanel_upgrade_debug.log
  
  if [[ $VENV_CODE -eq 0 ]] && [[ -f /usr/local/CyberCP/bin/activate ]]; then
    echo -e "[$(date +"%Y-%m-%d %H:%M:%S")] Virtual environment created successfully using python3 -m venv" | tee -a /var/log/cyberpanel_upgrade_debug.log
    VENV_SUCCESS=1
  else
    # If that fails, try virtualenv command
    echo -e "[$(date +"%Y-%m-%d %H:%M:%S")] python3 -m venv failed, trying virtualenv command..." | tee -a /var/log/cyberpanel_upgrade_debug.log
    
    # On Ubuntu 22.04, we need to ensure proper virtualenv installation
    if [[ "$Server_OS" = "Ubuntu" ]] && [[ "$Server_OS_Version" = "22" ]]; then
      echo -e "[$(date +"%Y-%m-%d %H:%M:%S")] Ubuntu 22.04 detected, ensuring virtualenv is properly installed..." | tee -a /var/log/cyberpanel_upgrade_debug.log
      pip3 install --upgrade virtualenv 2>&1 | tee -a /var/log/cyberpanel_upgrade_debug.log
    elif [[ "$Server_OS" = "CentOS" ]] && ([[ "$Server_OS_Version" = "9" ]] || [[ "$Server_OS_Version" = "10" ]]); then
      echo -e "[$(date +"%Y-%m-%d %H:%M:%S")] AlmaLinux/Rocky Linux 9/10 detected, ensuring virtualenv is properly installed..." | tee -a /var/log/cyberpanel_upgrade_debug.log
      pip3 install --upgrade virtualenv 2>&1 | tee -a /var/log/cyberpanel_upgrade_debug.log
    fi
    
    # Find the correct python3 path
    if [[ "$Server_OS" = "CentOS" ]] && ([[ "$Server_OS_Version" = "9" ]] || [[ "$Server_OS_Version" = "10" ]]); then
      PYTHON_PATH=$(which python3 2>/dev/null || which python3.9 2>/dev/null || echo "/usr/bin/python3")
      echo -e "[$(date +"%Y-%m-%d %H:%M:%S")] Using Python path: $PYTHON_PATH" | tee -a /var/log/cyberpanel_upgrade_debug.log
      virtualenv_output=$(virtualenv -p "$PYTHON_PATH" /usr/local/CyberCP 2>&1)
    else
      virtualenv_output=$(virtualenv -p "$CyberPanel_Python" /usr/local/CyberCP 2>&1)
    fi
    VENV_CODE=$?
    echo "$virtualenv_output" | tee -a /var/log/cyberpanel_upgrade_debug.log
    
    # Check if TypeError occurred (common on Ubuntu 22.04)
    if echo "$virtualenv_output" | grep -q "TypeError"; then
      echo -e "[$(date +"%Y-%m-%d %H:%M:%S")] WARNING: TypeError detected, attempting workaround..." | tee -a /var/log/cyberpanel_upgrade_debug.log
      
      # Try alternative method using explicit system-site-packages
      virtualenv_output=$(virtualenv --python=/usr/bin/python3 --system-site-packages /usr/local/CyberCP 2>&1)
      VENV_CODE=$?
      echo "$virtualenv_output" | tee -a /var/log/cyberpanel_upgrade_debug.log
    fi
    
    if [[ "$VENV_CODE" -eq 0 && -f /usr/local/CyberCP/bin/activate ]]; then
      echo -e "[$(date +"%Y-%m-%d %H:%M:%S")] Virtual environment created successfully" | tee -a /var/log/cyberpanel_upgrade_debug.log
      VENV_SUCCESS=1
      VENV_CODE=0
    fi
  fi
  
  if [[ $VENV_SUCCESS -eq 0 ]]; then
    VENV_CODE=1
  fi
  
  echo -e "[$(date +"%Y-%m-%d %H:%M:%S")] Virtualenv creation returned code: $VENV_CODE" | tee -a /var/log/cyberpanel_upgrade_debug.log
  
  if [[ $VENV_CODE -ne 0 ]]; then
    echo -e "[$(date +"%Y-%m-%d %H:%M:%S")] FATAL: Virtualenv creation failed with code $VENV_CODE" | tee -a /var/log/cyberpanel_upgrade_debug.log
    echo -e "Virtualenv creation failed. Please check the logs at /var/log/cyberpanel_upgrade_debug.log"
    if Restore_Panel_Runtime /usr/local/CyberCP "$runtime_backup"; then
      rm -rf "$runtime_backup"
    else
      echo "ERROR: Runtime restore failed; backup retained at $runtime_backup" >&2
    fi
    return "$VENV_CODE"
  fi
else
  echo -e "[$(date +"%Y-%m-%d %H:%M:%S")] CyberCP virtualenv already exists, skipping recreation" | tee -a /var/log/cyberpanel_upgrade_debug.log
  echo -e "\nNo need to re-setup virtualenv at /usr/local/CyberCP...\n"
fi

echo -e "[$(date +"%Y-%m-%d %H:%M:%S")] Removing old requirements file..." | tee -a /var/log/cyberpanel_upgrade_debug.log
rm -f /usr/local/requirments.txt

echo -e "[$(date +"%Y-%m-%d %H:%M:%S")] Downloading and installing panel runtime requirements..." | tee -a /var/log/cyberpanel_upgrade_debug.log
if ! Download_Requirement \
    || ! Install_Panel_Runtime_Requirements /usr/local/CyberCP/bin/python /usr/local/requirments.txt; then
  UPGRADE_FAILED=1
  runtime_failed=1
  echo 'ERROR: Panel runtime requirements could not be installed and verified.' | tee -a /var/log/cyberpanel_upgrade_debug.log
fi

# Keep the existing repair sequence available even after an earlier stage
# failed, but never convert its failure to an upgrade-success result.
if ! Build_Panel_LSWSGI /usr/local/CyberCP/bin/python /usr/local/CyberCP/bin/lswsgi; then
  UPGRADE_FAILED=1
  runtime_failed=1
  echo 'ERROR: Panel WSGI build or installation failed.' | tee -a /var/log/cyberpanel_upgrade_debug.log
fi

if ! Validate_Python_Requirements /usr/local/CyberCP/bin/python /usr/local/requirments.txt \
    || ! env -u PYTHONHOME -u PYTHONPATH /usr/local/CyberCP/bin/python -c 'import django, docker, CloudFlare' 2>/dev/null \
    || [[ ! -x /usr/local/CyberCP/bin/lswsgi || ! -s /usr/local/CyberCP/bin/lswsgi ]]; then
  UPGRADE_FAILED=1
  runtime_failed=1
  echo 'ERROR: Final panel runtime verification failed.' | tee -a /var/log/cyberpanel_upgrade_debug.log
fi
if [[ "$runtime_failed" -ne 0 ]]; then
  if Restore_Panel_Runtime /usr/local/CyberCP "$runtime_backup"; then
    rm -rf "$runtime_backup"
    echo 'Previous panel runtime restored after a failed rebuild.'
  else
    echo "ERROR: Runtime restore failed; backup retained at $runtime_backup" >&2
  fi
else
  rm -rf "$runtime_backup"
fi
[[ "$UPGRADE_FAILED" -eq 0 ]]
}

Post_Upgrade_System_Tweak() {
  if [[ "$Server_OS" = "CentOS" ]] ; then

  #for cenots 7/8
    if [[ "$Server_OS_Version" = "7" ]] ; then
      sed -i 's|error_reporting = E_ALL \&amp; ~E_DEPRECATED \&amp; ~E_STRICT|error_reporting = E_ALL \& ~E_DEPRECATED \& ~E_STRICT|g' /usr/local/lsws/{lsphp72,lsphp73}/etc/php.ini
    #fix php.ini &amp; issue
      if [[ -x /usr/local/lsws/lsphp74/bin/php ]] ; then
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
        #fix old legacy lsphp74-zip issue on centos 7
        fi
      fi


    #for centos 7
    elif [[ "$Server_OS_Version" = "8" ]] ; then
    :
    #for centos 8
    fi
  fi

  if [[ "$Server_OS" = "Ubuntu" ]] ; then

  if [[ -x /usr/local/lsws/lsphp74/bin/php ]] \
     && apt-cache show lsphp74-dev >/dev/null 2>&1 \
     && ! dpkg-query -W -f='${db:Status-Status}' lsphp74-dev 2>/dev/null | grep -qx installed ; then
    DEBIAN_FRONTEND=noninteractive apt-get install -y lsphp74-dev
  fi

    if [[ ! -f /usr/sbin/ipset ]] ; then
    ln -s /sbin/ipset /usr/sbin/ipset
    fi

  #for ubuntu 18/20
    if [[ "$Server_OS_Version" = "18" ]] ; then
    :
    #for ubuntu 18
    elif [[ "$Server_OS_Version" = "20" ]] ; then
    :
    #for ubuntu 20
    fi
  fi

sed -i "s|lsws-5.3.8|lsws-$LSWS_Stable_Version|g" /usr/local/CyberCP/serverStatus/serverStatusUtil.py
sed -i "s|lsws-5.4.2|lsws-$LSWS_Stable_Version|g" /usr/local/CyberCP/serverStatus/serverStatusUtil.py
sed -i "s|lsws-5.3.5|lsws-$LSWS_Stable_Version|g" /usr/local/CyberCP/serverStatus/serverStatusUtil.py

if [[ "$Server_Country" = "CN" ]] ; then
  sed -i 's|https://www.litespeedtech.com/|https://cyberpanel.sh/www.litespeedtech.com/|g' /usr/local/CyberCP/serverStatus/serverStatusUtil.py
  sed -i 's|http://license.litespeedtech.com/|https://cyberpanel.sh/license.litespeedtech.com/|g' /usr/local/CyberCP/serverStatus/serverStatusUtil.py
fi

sed -i 's|python2|python|g' /usr/bin/adminPass
chmod 700 /usr/bin/adminPass

# Point /usr/bin/php at an lsphp that is actually installed, preferring the
# default CLI version (8.3, matching upgrade.py/install.py) and falling back to
# whatever is present. This block runs after upgrade.py and previously hardcoded
# lsphp74 unconditionally, so on servers without PHP 7.4 it replaced a working
# symlink with a broken one and `php -v` failed with "command not found". (#1727)
rm -f /usr/bin/php
for _php_ver in 83 84 85 82 81 80 74; do
  if [ -x "/usr/local/lsws/lsphp${_php_ver}/bin/php" ]; then
    ln -s "/usr/local/lsws/lsphp${_php_ver}/bin/php" /usr/bin/php
    break
  fi
done

if [[ -f /etc/cyberpanel/webadmin_passwd ]]; then
  chmod 600 /etc/cyberpanel/webadmin_passwd
fi

chown lsadm:lsadm /usr/local/lsws/admin/conf/htpasswd
chmod 600 /usr/local/lsws/admin/conf/htpasswd

if [[ -f /etc/pure-ftpd/pure-ftpd.conf ]]; then
  sed -i 's|NoAnonymous                 no|NoAnonymous                 yes|g' /etc/pure-ftpd/pure-ftpd.conf
fi

Tmp_Output=$(timeout 3 openssl s_client -connect 127.0.0.1:8090 2>/dev/null)
if echo "$Tmp_Output" | grep -q "mail@example.com" ; then
  # it is using default installer generated cert
  Regenerate_Cert 8090
fi


Tmp_Output=$(timeout 3 openssl s_client -connect 127.0.0.1:7080 2>/dev/null)
if echo "$Tmp_Output" | grep -q "mail@example.com" ; then
  Regenerate_Cert 7080
fi

if [[ ! -f /usr/bin/cyberpanel_utility ]]; then
  wget -q -O /usr/bin/cyberpanel_utility https://cyberpanel.sh/misc/cyberpanel_utility.sh
  chmod 700 /usr/bin/cyberpanel_utility
fi

# The OLS transaction preserves the existing watch policy. Replacing or
# stopping all CyberPanel watchdog processes here would also affect unrelated services.


rm -f /usr/local/composer.sh
# Keep a copy for system-Python install (lswsgi uses PYTHONHOME=/usr on many platforms); remove original after use below.
mkdir -p /etc/cyberpanel
local runtime_requirements_ready=0
if [[ -s /usr/local/requirments.txt ]] && grep -q '^Django==' /usr/local/requirments.txt \
    && cp -f /usr/local/requirments.txt /etc/cyberpanel/cyberpanel-requirments-runtime.txt; then
  runtime_requirements_ready=1
else
  UPGRADE_FAILED=1
  echo 'ERROR: Current release requirements could not be preserved for the system runtime.' | tee -a /var/log/cyberpanel_upgrade_debug.log
fi
rm -f /usr/local/requirments.txt

# Root's scheduled jobs and the web terminal load the panel's Python packages too,
# so they belong to root and no other account may change them.
chown -hR root:root /usr/local/CyberCP/lib /usr/local/CyberCP/lib64 2>/dev/null || true
chmod -R go-w /usr/local/CyberCP/lib 2>/dev/null || true

# Fix missing lsphp binary in /usr/local/lscp/fcgi-bin/ after upgrade
echo -e "[$(date +"%Y-%m-%d %H:%M:%S")] Checking and restoring lsphp binary if missing..." | tee -a /var/log/cyberpanel_upgrade_debug.log
if [[ ! -f /usr/local/lscp/fcgi-bin/lsphp ]] || [[ ! -s /usr/local/lscp/fcgi-bin/lsphp ]]; then
    echo -e "[$(date +"%Y-%m-%d %H:%M:%S")] lsphp binary missing or empty, attempting to restore..." | tee -a /var/log/cyberpanel_upgrade_debug.log

    # Ensure fcgi-bin directory exists
    mkdir -p /usr/local/lscp/fcgi-bin

    # Find the latest available PHP version and use it
    PHP_RESTORED=0
    
    # Try to find the latest lsphp version (check from newest to oldest)
    for PHP_VER in 83 82 81 80 74 73 72; do
        if [[ -f /usr/local/lsws/lsphp${PHP_VER}/bin/lsphp ]]; then
            # Try to create symlink first (preferred)
            if ln -sf /usr/local/lsws/lsphp${PHP_VER}/bin/lsphp /usr/local/lscp/fcgi-bin/lsphp 2>/dev/null; then
                echo -e "[$(date +"%Y-%m-%d %H:%M:%S")] lsphp symlink created from lsphp${PHP_VER}" | tee -a /var/log/cyberpanel_upgrade_debug.log
            else
                # If symlink fails, copy the file
                cp -f /usr/local/lsws/lsphp${PHP_VER}/bin/lsphp /usr/local/lscp/fcgi-bin/lsphp
                echo -e "[$(date +"%Y-%m-%d %H:%M:%S")] lsphp binary copied from lsphp${PHP_VER}" | tee -a /var/log/cyberpanel_upgrade_debug.log
            fi
            chown root:root /usr/local/lscp/fcgi-bin/lsphp
            chmod 755 /usr/local/lscp/fcgi-bin/lsphp
            PHP_RESTORED=1
            break
        fi
    done

    # If no lsphp version found, try php binary as fallback
    if [[ $PHP_RESTORED -eq 0 ]]; then
        for PHP_VER in 83 82 81 80 74 73 72; do
            if [[ -f /usr/local/lsws/lsphp${PHP_VER}/bin/php ]]; then
                # Try to create symlink first (preferred)
                if ln -sf /usr/local/lsws/lsphp${PHP_VER}/bin/php /usr/local/lscp/fcgi-bin/lsphp 2>/dev/null; then
                    echo -e "[$(date +"%Y-%m-%d %H:%M:%S")] lsphp symlink created from php${PHP_VER} (lsphp fallback)" | tee -a /var/log/cyberpanel_upgrade_debug.log
                else
                    # If symlink fails, copy the file
                    cp -f /usr/local/lsws/lsphp${PHP_VER}/bin/php /usr/local/lscp/fcgi-bin/lsphp
                    echo -e "[$(date +"%Y-%m-%d %H:%M:%S")] lsphp binary copied from php${PHP_VER} (lsphp fallback)" | tee -a /var/log/cyberpanel_upgrade_debug.log
                fi
                chown root:root /usr/local/lscp/fcgi-bin/lsphp
                chmod 755 /usr/local/lscp/fcgi-bin/lsphp
                PHP_RESTORED=1
                break
            fi
        done
    fi
    
    # If no lsphp version found, try admin_php5 as fallback
    if [[ $PHP_RESTORED -eq 0 ]]; then
        if [[ -f /usr/local/lscp/admin/fcgi-bin/admin_php5 ]]; then
            cp -f /usr/local/lscp/admin/fcgi-bin/admin_php5 /usr/local/lscp/fcgi-bin/lsphp
            chown root:root /usr/local/lscp/fcgi-bin/lsphp
            chmod 755 /usr/local/lscp/fcgi-bin/lsphp
            echo -e "[$(date +"%Y-%m-%d %H:%M:%S")] lsphp binary restored from admin_php5 (fallback)" | tee -a /var/log/cyberpanel_upgrade_debug.log
        elif [[ -f /usr/local/lscp/admin/fcgi-bin/admin_php ]]; then
            cp -f /usr/local/lscp/admin/fcgi-bin/admin_php /usr/local/lscp/fcgi-bin/lsphp
            chown root:root /usr/local/lscp/fcgi-bin/lsphp
            chmod 755 /usr/local/lscp/fcgi-bin/lsphp
            echo -e "[$(date +"%Y-%m-%d %H:%M:%S")] lsphp binary restored from admin_php (fallback)" | tee -a /var/log/cyberpanel_upgrade_debug.log
        elif [[ -f /usr/local/lsws/admin/fcgi-bin/admin_php5 ]]; then
            cp -f /usr/local/lsws/admin/fcgi-bin/admin_php5 /usr/local/lscp/fcgi-bin/lsphp
            chown root:root /usr/local/lscp/fcgi-bin/lsphp
            chmod 755 /usr/local/lscp/fcgi-bin/lsphp
            echo -e "[$(date +"%Y-%m-%d %H:%M:%S")] lsphp binary restored from lsws admin_php5 (fallback)" | tee -a /var/log/cyberpanel_upgrade_debug.log
        else
            echo -e "[$(date +"%Y-%m-%d %H:%M:%S")] ERROR: Could not find any PHP binary to restore lsphp" | tee -a /var/log/cyberpanel_upgrade_debug.log
        fi
    fi
    
    # Create symlinks if they don't exist
    if [[ -f /usr/local/lscp/fcgi-bin/lsphp ]]; then
        if [[ ! -f /usr/local/lscp/fcgi-bin/lsphp4 ]]; then
            ln -sf ./lsphp /usr/local/lscp/fcgi-bin/lsphp4
        fi
        if [[ ! -f /usr/local/lscp/fcgi-bin/lsphp5 ]]; then
            ln -sf ./lsphp /usr/local/lscp/fcgi-bin/lsphp5
        fi
    fi
fi

# Fix missing lscpd binary in /usr/local/lscp/bin/ after upgrade
echo -e "[$(date +"%Y-%m-%d %H:%M:%S")] Checking and restoring lscpd binary if missing..." | tee -a /var/log/cyberpanel_upgrade_debug.log
if [[ ! -f /usr/local/lscp/bin/lscpd ]] || [[ ! -s /usr/local/lscp/bin/lscpd ]]; then
    echo -e "[$(date +"%Y-%m-%d %H:%M:%S")] lscpd binary missing or empty, attempting to restore..." | tee -a /var/log/cyberpanel_upgrade_debug.log

    # Ensure lscp bin directory exists
    mkdir -p /usr/local/lscp/bin

    # Select the correct lscpd binary based on OS and version
    lscpd_selection='lscpd-0.3.1'

    # Check if this is an ARM system
    if uname -a | grep -q 'aarch64'; then
        lscpd_selection='lscpd.aarch64'
    else
        # For x86_64 systems, check Ubuntu version
        if [[ "$Server_OS" = "Ubuntu" ]] && [[ -f /etc/lsb-release ]]; then
            ubuntu_version=$(grep 'DISTRIB_RELEASE' /etc/lsb-release | cut -d'=' -f2 | cut -d'.' -f1)
            if [[ "$ubuntu_version" = "22" ]] || [[ "$ubuntu_version" = "24" ]]; then
                lscpd_selection='lscpd.0.4.0'
            fi
        fi
    fi

    echo -e "[$(date +"%Y-%m-%d %H:%M:%S")] Selected lscpd binary: $lscpd_selection" | tee -a /var/log/cyberpanel_upgrade_debug.log

    # Copy the selected binary from CyberCP to lscp bin
    if [[ -f /usr/local/CyberCP/${lscpd_selection} ]]; then
        cp -f /usr/local/CyberCP/${lscpd_selection} /usr/local/lscp/bin/${lscpd_selection}
        rm -f /usr/local/lscp/bin/lscpd
        mv /usr/local/lscp/bin/${lscpd_selection} /usr/local/lscp/bin/lscpd
        chmod 755 /usr/local/lscp/bin/lscpd
        chown root:root /usr/local/lscp/bin/lscpd
        echo -e "[$(date +"%Y-%m-%d %H:%M:%S")] lscpd binary restored successfully from ${lscpd_selection}" | tee -a /var/log/cyberpanel_upgrade_debug.log
    else
        echo -e "[$(date +"%Y-%m-%d %H:%M:%S")] ERROR: Could not find lscpd source binary ${lscpd_selection} in /usr/local/CyberCP/" | tee -a /var/log/cyberpanel_upgrade_debug.log
    fi
else
    echo -e "[$(date +"%Y-%m-%d %H:%M:%S")] lscpd binary exists and is valid" | tee -a /var/log/cyberpanel_upgrade_debug.log
fi

if [[ "$Server_OS_Version" = "9" ]] || [[ "$Server_OS_Version" = "10" ]] || [[ "$Server_OS_Version" = "18" ]] || [[ "$Server_OS_Version" = "8" ]] || [[ "$Server_OS_Version" = "20" ]] || [[ "$Server_OS_Version" = "24" ]]; then
    if ! Configure_LSCPD_Python_Environment; then
      UPGRADE_FAILED=1
    fi
    if [[ "$runtime_requirements_ready" -ne 1 ]] \
        || ! Install_CyberCP_Runtime_Python_Requirements "/etc/cyberpanel/cyberpanel-requirments-runtime.txt"; then
      UPGRADE_FAILED=1
      echo 'ERROR: Required system runtime preparation failed.' | tee -a /var/log/cyberpanel_upgrade_debug.log
    fi
  else
    # Uncomment and use the following lines if necessary for other OS versions
    # rsync -av --ignore-existing /usr/lib64/python3.9/ /usr/local/CyberCP/lib64/python3.9/
    # Check_Return
    :
fi

# Any host with pythonenv.conf already pointing at system Python (incl. Ubuntu 22, openEuler, manual edits)
# must have packages in system site-packages; cover partial failures and OS branches that skip the block above.
if [[ -f /usr/local/lscp/conf/pythonenv.conf ]] && grep -q '^PYTHONHOME=/usr' /usr/local/lscp/conf/pythonenv.conf 2>/dev/null; then
  if [[ "$runtime_requirements_ready" -ne 1 ]]; then
    UPGRADE_FAILED=1
  elif ! Validate_Python_Requirements "${CyberPanel_Python:-/usr/bin/python3}" "/etc/cyberpanel/cyberpanel-requirments-runtime.txt" \
      || ! env PYTHONHOME=/usr PYTHONPATH= "${CyberPanel_Python:-/usr/bin/python3}" -c "import django, docker, CloudFlare" 2>/dev/null; then
    if ! Install_CyberCP_Runtime_Python_Requirements "/etc/cyberpanel/cyberpanel-requirments-runtime.txt"; then
      UPGRADE_FAILED=1
      echo 'ERROR: Required system runtime preparation failed.' | tee -a /var/log/cyberpanel_upgrade_debug.log
    fi
  fi
fi

# Keep private data from retired webmail clients protected when an older server
# still has it. Do not create or configure those paths on current installs.
if id -u lscpd >/dev/null 2>&1; then
    for legacy_data_path in \
        /usr/local/lscp/cyberpanel/snappymail/data \
        /usr/local/lscp/cyberpanel/rainloop/data; do
        if [[ -d "$legacy_data_path" ]]; then
            chown -R lscpd:lscpd "$legacy_data_path"
            find "$legacy_data_path" -type d -exec chmod 700 {} \;
            find "$legacy_data_path" -type f -exec chmod 600 {} \;
        fi
    done
fi

systemctl restart lscpd

}

Post_Install_Display_Final_Info() {

Panel_Port=$(cat /usr/local/lscp/conf/bind.conf)
if [[ $Panel_Port = "" ]] ; then
  Panel_Port="8090"
fi

# A responding panel cannot prove the upgrade completed. upgrade.py refreshes
# source files before later migrations and service work, so a failed run can
# leave a mixture of old and new state even though the panel is online again.
if [[ "${UPGRADE_FAILED:-0}" -ne 0 ]] ; then
  echo "###################################################################"
  echo "                CyberPanel UPGRADE FAILED                          "
  echo "###################################################################"
  echo -e "\nA required upgrade stage did not complete. Source files, dependencies or database state may be partially updated."
  echo -e "Do not treat this run as a completed upgrade. Check /var/log/cyberpanel_upgrade_debug.log, correct the failure, then re-run the upgrade.\n"
  rm -rf /root/cyberpanel_upgrade_tmp
  exit 1
fi

# LSCPD can accept connections before its Python application finishes starting.
# Bound both each request and the retry count; persistent failures still fail.
local panel_attempt
Panel_HTTP_Code="000"
for panel_attempt in {1..10}; do
  if Panel_HTTP_Code=$(curl -k -L -s --connect-timeout 2 --max-time 5 -o /dev/null -w "%{http_code}" "https://127.0.0.1:${Panel_Port#*:}/") &&
      [[ "$Panel_HTTP_Code" =~ ^(200|302|401|403)$ ]]; then
    break
  fi
  Panel_HTTP_Code="000"
  if [[ "$panel_attempt" -lt 10 ]]; then
    sleep 2
  fi
done

if [[ "$Panel_HTTP_Code" =~ ^(200|302|401|403)$ ]] ; then
  echo "###################################################################"
  echo "                CyberPanel Upgraded                                "
  echo "###################################################################"
else
  echo -e "\nPanel verification failed after the upgrade. Check the upgrade log.\n"
  rm -rf /root/cyberpanel_upgrade_tmp
  return 1
fi
rm -rf /root/cyberpanel_upgrade_tmp
}

Restart_Web_Terminal() {
if [[ -x /usr/local/CyberCP/bin/python ]] && \
   [[ -f /etc/systemd/system/fastapi_ssh_server.service ]]; then
  if systemctl is-active --quiet fastapi_ssh_server; then
    systemctl daemon-reload
    systemctl reset-failed fastapi_ssh_server >/dev/null 2>&1 || true
    if systemctl restart fastapi_ssh_server; then
      echo -e "[$(date +"%Y-%m-%d %H:%M:%S")] Web Terminal restarted after virtualenv rebuild" | tee -a /var/log/cyberpanel_upgrade_debug.log
    else
      echo -e "[$(date +"%Y-%m-%d %H:%M:%S")] WARNING: Web Terminal could not be restarted" | tee -a /var/log/cyberpanel_upgrade_debug.log
    fi
  elif [[ -f /usr/local/CyberCP/plogical/terminalService.py ]]; then
    # Not running: an enabled unit left in failed state (its interpreter was
    # missing when it was started) is started again; a stopped, disabled or
    # masked unit is left as the administrator set it.
    env -u PYTHONHOME -u PYTHONPATH /usr/local/CyberCP/bin/python \
      /usr/local/CyberCP/plogical/terminalService.py repair 2>&1 | tee -a /var/log/cyberpanel_upgrade_debug.log
  fi
fi
}

if [[ ! -d /etc/cyberpanel ]] ; then
  echo -e "\n\nCan not detect CyberCP..."
  exit
fi

Check_CSF_Migration "$@"

if [[ "$*" = *"--debug"* ]] ; then
  Debug="On"
  Random_Log_Name=$(head /dev/urandom | tr -dc A-Za-z0-9 | head -c 5)
  find /var/log -name 'cyberpanel_debug_upgrade_*' -exec rm {} +
  echo -e "$(date)" > "/var/log/cyberpanel_debug_upgrade_$(date +"%Y-%m-%d")_${Random_Log_Name}.log"
  chmod 600 "/var/log/cyberpanel_debug_upgrade_$(date +"%Y-%m-%d")_${Random_Log_Name}.log"
fi

Check_Root

Keep_Changed_Package_Config_Files

Check_Upgrade_Services || exit 1

Set_Default_Variables

Check_Server_IP "$@"

Protect_Custom_OLS_From_Packages || exit 1

Check_OS

# Before any repository, package, Python or panel change (the exit trap releases
# the OpenLiteSpeed holds set just above).
Check_Database_For_Django || exit 69

Check_Provider

Check_Argument "$@"

if [[ "$*" != *"--branch "* ]] && [[ "$*" != *"-b "* ]] ; then
  Pre_Upgrade_Branch_Input
fi

Check_CSF_Target_Support || exit 1

Pre_Upgrade_Setup_Repository || exit 1

Pre_Upgrade_Setup_Git_URL

Pre_Upgrade_Required_Components

if ! Main_Upgrade; then
  UPGRADE_FAILED=1
fi

if ! Post_Upgrade_System_Tweak; then
  UPGRADE_FAILED=1
fi

Restart_Web_Terminal

if ! Verify_Upgrade_Services; then
  UPGRADE_FAILED=1
fi

if ! Verify_CSF_Preservation; then
  UPGRADE_FAILED=1
fi
trap - EXIT
Release_Unused_OLS_Holds

Post_Install_Display_Final_Info
