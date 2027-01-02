# Changelog

All notable changes to CyberPanel are documented here. The canonical,
continuously updated changelog also lives at
https://cyberpanel.net/KnowledgeBase/home/change-logs/

## v3.0.22 (build 22) — 2026-12-04

The panel moves to Django 5.2 LTS. Upgrades check the database server before
changing anything and leave one copy of each Python package in the panel.

### Django
- Django 5.2.20 LTS on servers whose panel Python is 3.10 or newer: Ubuntu
  22.04, 24.04 and 26.04 and AlmaLinux 10. Earlier builds ran Django 4.2.14;
  Django 4.2 LTS left upstream support in April 2026, 5.2 LTS is supported
  until April 2028.
- AlmaLinux 9 (panel Python 3.9, which Django 5.2 does not support): Django
  4.2.30, the last 4.2 release. Moving these servers to 5.2 needs a newer
  Python for the panel and is left for a later release.
- AlmaLinux 8, Ubuntu 20.04 and 18.04 and CentOS 7 keep Django 3.1.3
  (`requirments-old.txt`, unchanged).
- The requirements file selects the version with a pip environment marker,
  and the upgrade command reads the pin that applies to the panel's Python.
- No new database migrations. The settings name the automatic primary-key
  type, so Django 5.2 does not propose any, and keep `USE_L10N` only for
  Django 3.1 (5.0 removed it).

### Upgrade
- Django 5.2 cannot use MariaDB older than 10.5 or MySQL older than 8.0.11.
  When the upgrade would install Django 5.2 on such a server, the upgrade
  command, the panel page and automatic updates now stop before any change
  with exit code 69 and the message "Upgrade stopped before any change: this
  CyberPanel release moves the panel to Django 5.2, which needs MariaDB 10.5
  or MySQL 8.0.11 or later. The panel database server runs ...". The server
  keeps its current version; upgrade the database server, then run the
  upgrade again. The upgrade also stops when the version of the database
  server cannot be read. Servers that keep Django 4.2 or 3.1 are not checked.
- Earlier upgrades installed the panel's packages with `--ignore-installed`,
  which could leave the record of an old copy beside the new one (for example
  Django 4.2.14 beside 5.2.20). The package tools and the requirements check
  could then read one version while the panel loaded the other. The upgrade
  now keeps one copy of each package: it first builds a wheel of every
  duplicated package and checks that each one is there, then removes the
  copies and installs a single one from those wheels. If a wheel cannot be
  built, nothing is removed and the upgrade stops.
- The upgrade command and the panel page end with a check that the panel's
  Python loads the Django version this release pins, and the upgrade log
  names the copies it replaced, for example "Python requirements of this
  release (requirments.txt): installed; one copy left of: django; the panel's
  Python loads Django 5.2.20, the version this release pins".

### Tests
- New: `plogical/test_database_version_gate.py` (16 tests),
  `plogical/test_panel_runtime.py` (29); `install/test_upgrade_runtime_requirements.py`
  covers duplicate removal and the build-21 helper that lacks it (40).

### When the changes apply
- New installs get the new Django at once. Servers on build 21 or older get
  it with the upgrade command, from Version Management, or through automatic
  updates once the signed release file names build 22.
- Before upgrading, check the database server's version with `mysql -V`:
  the systems that move to Django 5.2 need MariaDB 10.5 or MySQL 8.0.11 or
  later. Take a snapshot first, as for any upgrade.

### Added later in build 22 (2026-12-06)
- Webmail: a mailbox user can change their own password. After signing in at
  `/webmail/login` with the mailbox's address and password, Settings has a
  "Change password" form: the current password, and the new one twice.
  - Only the mailbox that signed in can be changed. The current password is
    checked against the stored one on every attempt; five wrong attempts
    lock the form for that mailbox for 15 minutes. Each wrong attempt is
    written to the panel's log with the mailbox's address, never a password.
  - The new password needs at least 8 characters, 72 at most, from the
    English keyboard (letters, digits, spaces, symbols): the characters every
    mail app can sign in with.
  - The browser that made the change stays signed in. Every other browser
    that signed in to webmail with the mailbox's password is signed out, also
    when the password is changed in the panel (Email > Change Password) or
    with `cyberpanel changeEmailPassword`; a webmail page still open there
    goes to the sign-in page, unless a message is being written on it: that
    page stays, says that the sign-in has ended, and works again once the
    mailbox is signed in to in another tab. Mail apps on phones and computers
    need the new password.
  - A panel user who opens a mailbox from the panel does not get the form
    (the panel's own Email > Change Password page is for that) and is not
    signed out by a change.
  - A browser signed in to webmail with a mailbox's password works with that
    mailbox only, also when the same browser is signed in to the panel.
  - A webmail page shows one mailbox and says so with every call. A call
    for a mailbox the browser is not signed in to now (a page left open from
    an earlier sign-in), or one the panel user does not manage, is refused
    and the page asks for the sign-in. It was answered from, saved to and
    sent as the mailbox signed in or picked at that moment.
  - A panel user's webmail no longer goes on with the mailbox another panel
    user of the same browser had open before, or with one that is no longer
    theirs: the first call for it is refused and the page opens on a mailbox
    of their own.
  - After this upgrade, mailbox users who were signed in to webmail are asked
    to sign in once more.
- The stored form of a mailbox password now comes from one function
  (`mailServer/mailboxPassword.py`) for creating a mailbox, the panel's
  Change Password page, the command line and webmail. The form itself is
  unchanged (`{CRYPT}` with bcrypt).
- New tests: `mailServer/test_mailbox_password.py` (15),
  `webmail/test_password_change.py` (121), `webmail/test_password_change_ui.js` (31).
- The Roundcube add-on has no password change; use the built-in webmail or
  the panel.

### Fixed later in build 22 (2026-12-06)
- An upgrade no longer stops with exit code 78 and "Custom OLS overlay
  aborted: An unmanaged OLS process is also running" on a server where
  OpenLiteSpeed was started with `lswsctrl start` from a terminal (for
  example after an earlier upgrade had left it stopped) and has been
  restarted gracefully since: by the panel's own job after an `.htaccess`
  change, or with `lswsctrl restart`. Started that way OpenLiteSpeed runs
  outside its service's control group; each graceful restart leaves the old
  main process and its busy workers there until their connections end, and
  the upgrade took those for processes that do not belong to the server. It
  now recognises them as it already did inside the service: it waits 60
  seconds for them and then ends them. Reproduced on Ubuntu 22.04 upgrading
  from 3.0.16 with one slow download open across a restart.
- When processes of the OpenLiteSpeed binary really belong neither to the
  running server nor to an earlier generation of it, the refusal now names
  them (PID, parent, command line, control group), the running main process
  and the command that ends them, instead of the bare sentence.
- Upgrading a server that runs CSF and keeping CSF (`--preserve-csf`) now
  works for a CSF that was installed with the panel's own "Install CSF":
  - `--preserve-csf` added at the end of the ordinary one-line upgrade
    command is handed on to the upgrader. It was dropped, so the upgrade
    stopped with the same "CSF files were detected" notice that asks for the
    option. The notice now gives the whole command.
  - The two links that "Install CSF" makes from CSF's web interface to the
    panel's certificate (`/etc/csf/ui/server.crt` and `server.key`) are
    accepted. They stopped every such upgrade at once with "CSF link target
    is outside the recovery snapshot".
  - Blocks that LFD adds or drops by itself during the upgrade (an address
    blocked after failed sign-ins, its own lines in `csf.deny`) no longer
    stop it with "Firewall policy changed during the upgrade". Every other
    rule, chain, policy, set definition and CSF file is compared as before,
    and so is every `csf.deny` entry that LFD did not write.
  - The panel's hourly job giving the plugin's list entry
    (`/home/cyberpanel/plugins/configservercsf`) to the `cyberpanel` user no
    longer stops it with "CSF configuration or executable files changed".
  - On Ubuntu, a ufw that CyberPanel's installer removed no longer stops it
    with "CSF preservation does not support an active competing firewall:
    ufw.service". The unit of a removed or switched-off ufw reads "active"
    until the server is next restarted; ufw now counts only when it is
    installed and switched on.
  Reproduced and checked with CSF 15.10 installed from the panel: on
  AlmaLinux 8 upgrading from 3.0.7, and on Ubuntu 22.04. See
  `docs/CSF_PRESERVATION.md`.

### Fixed later in build 22 (2026-12-09)
- On Ubuntu 24.04, an upgrade no longer takes MariaDB down when a MariaDB
  update is waiting in its repository. The update asked whether to replace
  `/etc/mysql/mariadb.conf.d/50-server.cnf`, which every CyberPanel install
  changes. In a terminal the upgrade command waited at that question; run
  without a terminal (for example detached with `nohup`) the question failed
  ("end of file on stdin at conffile prompt"), the panel and every website
  that uses a database were down until something started MariaDB again, and
  the package stayed half-installed. Every package command of the upgrade
  now keeps changed configuration files. On a server an earlier upgrade left
  that way, running the upgrade command again configures the waiting
  database packages first, keeping that file.
- An upgrade no longer stops with exit code 78 and "Custom OLS overlay
  aborted: An unmanaged OLS process is also running ... openlitespeed
  (lscgid)" whose parent is `lsphp` (or "A different or deleted LiteSpeed
  process is active"), on a server that uses OpenLiteSpeed's namespace
  isolation (`namespace` in `httpd_config.conf`) while its PHP sites are in
  use. OpenLiteSpeed leaves a small helper beside each PHP process it starts
  that way; the helpers serve no connection, stay with their PHP process
  across OpenLiteSpeed restarts and end with it. They are no longer counted
  as processes of the server; one met in the moment its PHP process ends is
  looked at again, for up to five seconds, before it counts.
  The first reproduced on Ubuntu 24.04; the second on Ubuntu 24.04 and 22.04
  with OpenLiteSpeed's namespace isolation on, as set on our own shared
  hosting servers.
- An upgrade no longer stops with exit code 1, the panel stopped, on a
  server whose administrator keeps a PHP version from updates: a package
  hold (`apt-mark hold lsphp81`; apt-get said "Held packages were changed
  and -y was used without --allow-change-held-packages") or a dnf
  `exclude=`/`excludepkgs=` setting (dnf could not update that version's
  other packages). The upgrade now leaves such a PHP version as it is, all
  its packages, and names it in its output ("PHP lsphp81 left as it is:
  ... kept from updates on this server"); the other PHP versions are
  updated as before.
- On AlmaLinux, Rocky Linux and other EL servers, the upgrade command no
  longer drops the `exclude=`/`excludepkgs=` lines of
  `/etc/yum.repos.d/litespeed.repo` when it replaces that file, and no
  longer updates the packages they kept (for example a server's own PHP
  builds) to LiteSpeed's. The kept packages go into the new file, and the
  system update leaves their PHP versions as they are.
  Reproduced on Ubuntu 22.04 (hold) and AlmaLinux 8 (exclude).
- On AlmaLinux 8, Rocky Linux 8, CloudLinux 8 and Ubuntu 20.04, an upgrade
  no longer installs setuptools 82 into a panel that runs on Python 3.9 or
  later (for example one rebuilt with AlmaLinux's `python39`). The Django
  3.1 requirements of these systems include Google client libraries that
  need `pkg_resources`, which setuptools 81 removed: the upgrade ended with
  "Panel verification failed after the upgrade" (exit code 1) and every
  panel page answered with error 500 (`No module named 'pkg_resources'`).
  The upgrade now keeps setuptools below 81 there. On a server an earlier
  upgrade left that way, running the upgrade command again puts setuptools
  80 back and the panel answers again.
  Reproduced on AlmaLinux 8 with the panel on Python 3.9.

### Added later in build 22 (2026-12-10)
- Post-quantum key exchange for websites: OpenLiteSpeed now offers
  X25519MLKEM768 (ML-KEM) for HTTPS over TLS 1.3, HTTP/2 and HTTP/3 on
  Ubuntu 24.04 and 26.04 and on AlmaLinux, Rocky Linux and CloudLinux 8, 9
  and 10. Clients that offer it (for example OpenSSL 3.5 and later) now
  agree on it; other clients keep X25519 or P-256 as before. Earlier cores
  refused a client that offered only post-quantum key exchange ("handshake
  failure"). The core is the same OpenLiteSpeed 2.5.7 sources rebuilt
  against a newer BoringSSL (8b43ff0f); the CyberPanel module 2.7.7 and
  ModSecurity are unchanged. Fresh installs get it, and existing servers
  on the next upgrade (command, Version Management page or automatic
  updates). Ubuntu 22.04 keeps its current core for now. Source:
  https://cyberpanel.net/openlitespeed-2.5.7-pq-source.tar.gz

### Added later in build 22 (2026-12-11)
- Post-quantum key exchange on Ubuntu 22.04: OpenLiteSpeed there now offers
  X25519MLKEM768 (ML-KEM) for HTTPS over TLS 1.3, HTTP/2 and HTTP/3, as on
  the other systems since 2026-12-10. Clients that offer it now agree on it;
  other clients keep X25519 or P-256 as before. The core is the same Ubuntu
  22.04 OpenLiteSpeed 2.5.7 sources rebuilt against BoringSSL 8b43ff0f
  (2.5.7-jammy-pq); the CyberPanel module 2.7.7 and ModSecurity are
  unchanged. Servers that recovered from a vendor OpenLiteSpeed package
  update keep their recovery policy (native AutoSSL stays off), and a
  rollback can still return to the previous Ubuntu 22.04 core. Fresh
  installs get it, and existing servers on the next upgrade (command,
  Version Management page or automatic updates). Source:
  https://cyberpanel.net/openlitespeed-2.5.7-pq-source.tar.gz

### Fixed later in build 22 (2026-12-14)
- Scheduled backups to an SFTP destination, One-Click Backups included, no
  longer delete backups that should be kept. With retention left at 0, which
  the page describes as unlimited and which is the default, every run
  removed all backup files older than one day; after a few failed nights no
  backup was left on the destination. Retention 0 now removes nothing. With
  a retention of N days, files older than N days are removed from the
  schedule's own dated folders, and the newest backup of every website is
  always kept, whatever its age, so each website's last backup survives
  any number of failed nights.
  The clean-up looked only in `cpbackups`; it now works in the path of the
  job's destination, and leaves everything there that is not a dated backup
  folder alone.
- The same clean-up ran while the folder for the new backups was being
  created and could remove it again; the archives of that night were then
  written on top of each other into one file named like the date
  (`12.13.2026_01-00-05`). The clean-up now finishes before the folder is
  made, never touches the folder of the running job, and the job checks
  that the folder exists before it uploads.
- A destination that prints a notice when a command runs (a login banner or
  a warning, with exit status 0) no longer ends the backup job with "Error
  while creating directory on remote server". On destinations that accept
  SFTP only, a backup path that starts with `/` is now created where it
  says, not under the account's home folder.
- A backup job with no websites selected, and "all sites" not turned on, no
  longer connects, creates an empty folder and ends without a word every
  night. The job's log now shows the error "No websites are selected for
  this backup job", the administrator gets the failure email, and for a
  One-Click Backup plan the failure notice is sent. A new schedule created
  for a One-Click Backup destination starts with all sites turned on;
  existing schedules are not changed.
- Every archive was uploaded twice, and a failed upload went unnoticed. The
  upload now goes by the real result of `scp`: the SFTP transfer is used
  only when `scp` failed (its error is written to the log) or the
  destination accepts SFTP only, and a connection that dropped while the
  archive was built is opened again first. When an upload fails, the job's
  log and the failure email say why, and the local archive is removed;
  these used to pile up in `/home/<domain>/backup` until the disk was full.
  The connection to the destination is kept alive during long backups and
  closed when the job ends. A run that uploads nothing removes its empty
  dated folder from the destination again.
- A backup that cannot start because the server has less free disk space
  than the website uses now says so: "Not enough free disk space to create
  this backup: ... MB free, the website uses ... MB". The reason was never
  written, so the Create Backup page showed no reason and a scheduled job
  logged only "Backup failed". The log of a scheduled job and its failure
  email now carry the reason of a failed backup in general.
- One backup job that fails early no longer stops the jobs after it: an
  unreadable backup key (`/root/.ssh/cyberpanel`) or a missing
  administrator email address ended the whole run. The job now gets an
  error in its log and the next job starts.
- The failure notice for One-Click Backups ("Backup Failed for ...") was
  never sent: the check that looks for each website's archive after the job
  stopped at its first log line. It now runs, and sends one notice per job
  run that names every website without a backup, instead of one per
  website. A website counts as backed up when its own archive
  (`backup-<domain>-<date>.tar.gz`) was uploaded in this run and is in this
  run's folder. The notice gives the reason for each website as far as
  the job knows it, for example not enough free disk space or why the
  transfer failed.
- Manage Git, "Attach Existing Repo": with "Override Data" ticked, the
  folder was deleted first and the repository cloned afterwards, so a
  wrong repository name, a missing deploy key or an unreachable host left
  the website with an empty folder, and the page still reported success.
  The repository is now cloned beside the folder first. Only when the clone
  worked is the existing folder renamed to
  `<folder>.pre-git-<date>-<time>` (it is never deleted) and the clone put
  in its place; the page says where the previous content was kept, and
  when the clone fails the folder is left as it is and the page shows
  git's error. The option, now labelled "Replace existing folder content",
  asks for confirmation, and is refused for anything but a website's own
  folder (`public_html` or a child domain's folder): the site's home
  folder, mail storage and database folders can no longer be replaced.
  Without the option a failed clone is now reported as a failure too.

### Fixed later in build 22 (2026-12-15)
- WordPress Manager, "WP Cron" (Disable built-in WordPress cron): the tick
  box did nothing. Ticking it answered "Invalid setting type" and changed
  nothing in `wp-config.php`, and the page never showed the box as ticked,
  even on a site whose built-in cron was already turned off. Ticking the
  box now writes `define( 'DISABLE_WP_CRON', true );` to the site's
  `wp-config.php` and unticking it writes `false`, and the page shows the
  site's real state, however the line is spaced or quoted. The box only
  sets this constant. A site with the built-in cron turned off needs a
  system cron job that calls `wp-cron.php`, or its scheduled tasks stop.

### Changed later in build 22 (2026-12-17)
- Links that open our website from the panel now go straight to
  `https://cyberpanel.net` instead of the older
  `https://platform.cyberpersons.com` address: "Connect", the Roundcube and
  Multi-Server order pages, the mail test on the Create Email page, "Upgrade
  Plan" in Email Delivery, and the support address in the notice about a
  failed backup. "Upgrade Plan" opened a page that did not exist.
- Nothing has to be changed on your server. The older address keeps
  working, and the addresses the server itself calls (licences, email
  delivery, backups) are the same as before, so firewall rules stay as they
  are.

### Removed later in build 22 (2026-12-17)
- CyberEdge, our page delivery service, was closed on 8 December 2026, so
  the panel no longer offers it. The "Get CyberEdge" box at the top of the
  panel, the CyberEdge buttons in the website and WordPress lists, and the
  CyberEdge section on a WordPress site's page are gone.
- New WordPress sites come with the LiteSpeed Cache plugin again, as they
  did before September. The CyberEdge Cache plugin they received in between
  does not cache pages without the closed service.
- The "LSCache" switch is back on a WordPress site's page. Switching it on
  also installs the plugin when the site does not have it, so that is all
  you need to do for a site created since September.
- The update does not change your existing websites. If one of them still has
  the CyberEdge Cache plugin, you can delete it in WordPress under "Plugins".

### Fixed later in build 22 (2026-12-18)
- On a server that cannot reach our licence service, for example because of a
  network problem at the provider, a website's own page and the "One-Click
  Backups" page took more than two minutes to open. They now open within
  seconds.
- On such a server, restoring a website from a backup stopped with an error,
  and the restored website did not work because its files belonged to the
  wrong user. A restore no longer needs the licence service, except for a
  website that ran on Apache, which needs the paid add-on. Such a restore now
  reports the problem within seconds.
- Websites could stop answering on a server that has a licence for the paid
  web server features and cannot reach our licence service: every visit
  waited for the licence check, for a minute or longer, and a restart of
  OpenLiteSpeed helped for a few seconds only. Servers without such a licence
  were not affected. The CyberPanel module for OpenLiteSpeed (now 2.7.8)
  checks the licence in the background, and a visit never waits for it. The
  update installs the new module and restarts OpenLiteSpeed once, as every
  update does.
- While the licence service cannot be reached, the paid `.htaccess` features
  of a licensed server, access rules and password protection of folders
  included, now stay on for up to seven days after the last successful check.
  Before, they went off after one day.
- Brute-force protection with the `throttle` action answers a throttled
  login attempt at once with status 429 and a `Retry-After` time. Before,
  OpenLiteSpeed waited 2 to 15 seconds first, and other visitors served by
  the same process waited with it.
- On Ubuntu 22.04 the upgrade stopped with "Reviewed controller requires the
  exact recovered Jammy bundle" (code 78), every time, on a server that runs
  the standard OpenLiteSpeed package beside the CyberPanel module and whose
  OpenLiteSpeed control script was changed to wait for a clean stop. The
  stopped upgrade changed nothing on the server. The upgrade now restores
  the CyberPanel build of OpenLiteSpeed on such a server by itself and
  completes; no manual step is needed.
- Security: the CyberPanel build of OpenLiteSpeed is now 2.5.8. It brings
  the security fixes of the upstream OpenLiteSpeed 1.9.5 release for HTTP/2,
  HTTP/3 and PHP (LSAPI) handling, and version 4.12.1 of the HTTP/3 library,
  which closes five upstream advisories. All supported systems get it. The
  update installs it together with the module and ModSecurity as one checked
  set, keeps the previous files and restarts OpenLiteSpeed once, as every
  update does.
- Security: ModSecurity is now 3.0.18, the upstream release of 14 December
  2026, which fixes 18 security advisories. In our tests no request that
  passed with 3.0.17 was blocked with 3.0.18, with the panel's default rule
  and with the OWASP rules. A website with hand-written rules can behave
  differently where the upstream release changed how a rule is evaluated.
- With OpenLiteSpeed 2.5.8 the PHP socket of a website is created under
  `/usr/local/lsws/extapp-sock/` instead of `/tmp/lshttpd/`. Websites and
  their configuration files are not changed by this.
- On AlmaLinux 8, 9 and 10, uploads and other large requests failed about
  two times in three with status 500 ("Failed to obtain or reinitialize
  VMemBuf" in the OpenLiteSpeed error log) on servers set up with the
  LiteSpeed package 1.9.6: that package left the upload swap folders under
  `/tmp/lshttpd/swap` to an account that OpenLiteSpeed does not run as. The
  installer and every upgrade now give these folders back to the right
  account.
- On AlmaLinux 8, installing ModSecurity from the panel failed and could
  leave the websites of the server unreachable. It installs now.
- Installing the Comodo rules while their download fails no longer removes
  Comodo rules that are already installed; the panel says that the download
  failed and that nothing on the server was changed. The download source of
  these rules is not available at present, so a new installation of them
  fails. The OWASP rules are not affected.

### Fixed later in build 22 (2026-12-22)
- Backups: connecting a Google Drive account failed on servers whose panel
  runs Python 3.6 (AlmaLinux 8 and CloudLinux 8). The setup page ended with
  "Google Drive setup could not be completed" and nothing was saved. Google
  Drive setup works there again, for backups and as a destination for
  incremental backups. Saving a Google Drive destination for incremental
  backups failed with the same message on servers first installed in 2020
  or 2021; that works again too.
- FTP: FTP over TLS now serves the certificate of the server's hostname
  instead of a self-signed one, so FTP programs no longer warn about an
  untrusted certificate on a server whose hostname has a valid certificate.
  The panel keeps this copy renewed together with the hostname certificate.
  The update sets it up on existing servers and restarts the FTP server
  once when it does. A server without a hostname certificate, and an FTP
  certificate you installed yourself, are left as they are.

### Fixed later in build 22 (2026-12-23)
- FTP: "Reset FTP" no longer locks every FTP account out on AlmaLinux 9
  and 10. After a reset the FTP server refused all logins with "530 Login
  authentication failed" although the passwords were right: the reset told
  the FTP server to expect passwords in a form these systems do not store.
  The update corrects that setting where it is wrong and restarts the FTP
  server once when it does. If logins are still refused on a server that
  was upgraded after the reset, run "systemctl restart pure-ftpd" once.
  FTP accounts and passwords are not changed.
- FTP: on servers made from some hosting companies' images, FTP over TLS
  served the image's self-signed placeholder certificate, even when the
  server's hostname had a valid certificate. A placeholder is no longer
  used, and the update gives the FTP server the valid certificate of the
  server's hostname. An FTP certificate you installed yourself is left as
  it is.
- Imunify: an upgrade no longer replaces Imunify360 with ImunifyAV on a
  server where Imunify360 was installed over ImunifyAV, and it no longer
  overwrites an Imunify integration.conf you changed yourself. Servers with
  ImunifyAV are upgraded as before. An upgrade does not bring back an
  Imunify360 that an earlier upgrade removed; install it again with your
  licence key.
- Upgrade: a server with Imunify360 is no longer refused with the message
  about CSF when /etc/csf holds nothing but Imunify360's own file.
- Upgrade: a server is no longer refused with "An unrecognized systemd
  service owns the OLS master: run-....service". That happened when the web
  server had once been started by a command that a tool ran through
  systemd-run, as some remote consoles and management tools do: the web
  server then stayed in that temporary service, also after "systemctl
  restart lsws". The upgrade now sees that such a service does not manage
  the web server and goes on. Where the web server's own service (lsws) is
  active, the upgrade stops and starts the web server through it and leaves
  it there. A web server inside an installed service of another name is
  refused as before; the message now says how to move it back.
- Upgrade: a web server watchdog ("watchdog lsws") that runs as a systemd
  service of its own, or that cron started, no longer stops the upgrade
  with "Cannot verify the CyberPanel OLS watchdog". The upgrade replaces
  the old watchdog script as before and lets the service start the new
  one, so the watchdog stays in its service. A watchdog service that also
  runs other commands or other programs is still refused; the message now
  names the service and says what to do. The websites are not away for
  longer than in any other upgrade.

### Changed later in build 22 (2026-12-25)
- Appearance: the panel's default color scheme is now Ocean Blue, to match
  the new look of cyberpanel.net. Evergreen, the previous default, is still
  there: choose it with the palette button in the top bar ("Color scheme").
  A scheme you picked yourself is kept. The logo and the browser tab icon
  are now navy and blue, and page titles use the Manrope typeface.

### Fixed later in build 22 (2026-12-25)
- Resource limits: the memory, CPU, process and disk limits of a package
  with "Enforce limits" did not hold websites back on OpenLiteSpeed. On
  servers set up by earlier releases the panel saved each account's limits
  and the log said "cgroups already enabled", but the web server went on
  starting every website's PHP outside its account, so nothing was limited.
  On servers installed with recent releases the limits were not saved at
  all: the log said "cgroups not available, skipping resource limits" and
  asked for a manual command that could not work. The panel now sets the
  web server up correctly the first time a website is created with such a
  package. It restarts the web server and PHP once when it does; from then
  on every website's PHP runs inside its own account. Websites whose limits
  were saved earlier are held to them from that moment. Websites that were
  created while the limits could not be saved still have none. Setting the
  web server up does not put websites in separate file-system namespaces; a
  server where that is switched on keeps it.
- Resource limits: on LiteSpeed Enterprise the panel read the settings file
  of OpenLiteSpeed and skipped the limits with "CGIRLimit section not found
  in OLS config". It now reads LiteSpeed Enterprise's own settings, and
  where LiteSpeed Containers are switched on there, a website created with
  an "Enforce limits" package gets its limits. The panel does not change
  LiteSpeed Enterprise's settings.
- Resource limits: an account with a memory limit now also gets a swap
  limit of zero. Without it, an account that passed its memory limit was
  moved to swap instead of having its largest process ended. That swap
  traffic was held back by the account's own disk limit: its processes
  hung for minutes, could not be stopped, and the whole server slowed down.
  New websites get the swap limit with their other limits, and the update
  sets it for every account that already has a memory limit. An account
  whose swap limit you set yourself is left as it is.
- Resource limits: on kernels older than 5 (AlmaLinux 8, Rocky Linux 8 and
  CloudLinux 8) with an ext3 or ext4 file system, a website that reached
  its disk write limit held up every other program on the server that
  saves files safely, such as the database and mail delivery: a save that
  takes 0.01 seconds took 5 to 18 seconds. On these servers the panel no
  longer sets a write limit, and the update removes the write limits that
  accounts already have. Read limits stay. Servers with a newer kernel, or
  with XFS, keep their write limits; there a write limit costs other
  programs a few tenths of a second at most and protects them from a
  website that writes without pause.

### Fixed later in build 22 (2026-12-27)
- Security: a user who was given the "Schedule Backup" permission in a
  custom role could see, change and delete the backup schedules of other
  accounts on the same server, and add any website on the server to a
  schedule, because a schedule was not tied to the account that owns the
  websites in it. A scheduled backup runs as the system administrator, so
  this let one customer have another customer's websites backed up. Backup
  schedules now belong to the account whose websites they hold: a user who
  is not an administrator sees and manages only schedules whose websites
  they own, and can add only their own websites. Administrators are
  unchanged, and schedules made before this update keep running. The panel
  also accepts only its own configured backup destinations, a known
  frequency and a whole-number retention for a schedule. Reported by
  Shalitha Madhuwantha (shalitha.me).
- Security, Backup V2: a user whose role does not include "Create Backup"
  could still back up, restore, schedule and delete the V2 backups of their
  own websites by sending the pages' requests directly, although the pages
  themselves were closed to them. Every Backup V2 request now asks for the
  same permission as the pages, and looks a website's schedule and storage
  settings up under the name the website is stored with.
- Security, Backup V2: every backup put a copy of the panel account that
  owns the website into the website's backup storage, including that
  account's password hash, API token and two-factor secret. The website's
  own system account, and anyone who can read the backup storage, could
  read them. New backups hold only the account's user name, name, e-mail
  address, role, owner and state. A restore never used the rest, so
  backups made before this update restore as before. Backups made before
  this update still hold the old copy: if other people can reach a
  website's files or its backup storage, give the panel account that owns
  the website a new password, and a new API token and two-factor secret if
  it uses them.
- Security, Backup V2: while making a backup, the panel changed who owns
  the backup's settings file with administrator rights, and in scheduled
  backups also wrote the file with them, inside a folder that is left to
  the website's own system account after each backup. That account could
  have misused this to reach files outside its own folders. The file is
  now written by the website's own account, and the panel no longer writes
  files or changes their owner inside that folder with administrator
  rights.
- Security, Backup V2: in scheduled backups, the command that prepares a
  website's backup storage ran with administrator rights instead of as the
  website's own account for websites with certain names. It now always
  runs as the website's own account.
- Security, Backup V2: the restore page put what a backup storage says
  about its snapshots into the page without treating it as plain text. The
  storage belongs to the website's own account, so its content could change
  what the page did for an administrator who opened it. The panel now
  passes on only the snapshots' identifiers, times and restorable paths,
  and the page shows them as plain text.
- Security, Backup V2: a restore re-creates the website's DNS records and
  mailboxes from the settings file inside the backup. It now takes only
  DNS records that lie in the website's own domain and mailboxes of that
  domain with ordinary names, and skips any other DNS record or mailbox
  named in the file.
- Backup V2: the restore page lists a website's snapshots again on servers
  with a current version of the backup program (rustic). Current rustic
  versions describe their snapshots in a different layout, which the page
  could not read, so there was nothing to choose a restore from.
- Security, Backup V2: the two backup programs (rustic and rclone) were
  installed in whatever version was newest on that day, and the downloaded
  files were not checked. The panel now installs one fixed version of each
  (rustic 0.12.0 and rclone 1.76.1, for x86_64 and aarch64) from the
  projects' own release sites. A download is used only when it has the
  size and the SHA-256 checksum that the project published for that
  release, and when the program in it starts on the server and names that
  version. A download that fails or is refused leaves the programs on the
  server as they were. A backup that stops at its first checks, because a
  missing backup program could not be installed or because the server has
  too little free disk space, now ends as failed and gives that reason;
  before, such a backup never reached an end on the page. A program that is
  already installed and starts is
  left as it is, whatever its version: the update replaces no backup
  program, and existing backups go on being read and written by the
  program the server already has. Earlier versions left the rustic program
  file with the owner that its release archive names instead of root; at
  the next Backup V2 job after the update the panel gives an installed
  rustic or rclone file that is not root's to root, without changing the
  program.
  `/usr/local/CyberCP/bin/python /usr/local/CyberCP/plogical/backupV2Programs.py status`
  shows what is installed, and the same command with `install --replace`
  in place of `status`, run as root, puts the fixed versions in place.
- Backup V2: a restore added one more SOA record to the website's DNS
  zone whenever the zone had changed since the backup was made, because
  the SOA record in the backup then carries another serial number than the
  zone's own. A restore now leaves the zone with one SOA record:
  the zone keeps its own, and the one in the backup is taken only when the
  zone has none. Extra SOA records that earlier restores left in a
  website's zone are removed by the next Backup V2 restore of that
  website; the one with the highest serial stays. The update itself
  changes no zone.
- Backup V2: a restore started from the restore page was reported as
  completed also when the backup program had failed, for example because
  the backup storage could not be reached or the chosen folder was not in
  the snapshot. When it restores files and when it reads the settings file
  of the snapshot, the panel now learns how the backup program ended,
  reports a failed restore as failed and gives the reason the backup
  program printed (for storage reached through rclone also the last error
  rclone reported). A restore no longer goes on when the
  settings file of its snapshot could not be read; before, a settings file
  that an earlier restore had left in the website's folder was used in its
  place. A path whose restore command is too long for the panel to learn
  its result is not restored, and the page says so. A failed restore does
  not start the clean-up that removes the snapshots of a failed backup.
- Backup V2: a backup that was cut off before it finished, for example because
  the panel was restarted or the server rebooted while it ran, left its parts
  in the website's backup storage. On servers whose rustic is 0.11.3, 0.11.4
  or 0.12.0 (the status command above shows the version), every later backup
  of that website to that storage then kept the database of the cut-off backup
  in place of the present one and was still reported as completed. When the
  cut-off backup had got as far as the emails, a later backup with emails kept
  the old emails of a small mailbox, and failed with "Failed to create backup
  for emails" for a larger one. The website's files and the settings file were
  stored correctly. The panel now has rustic read the database and the emails
  in full for every backup. Only websites with such a cut-off backup are
  affected. For them, make a new backup after the update: it is right, and
  nothing has to be cleaned up first. Backups of such a website that were made
  between the cut-off backup and the update keep the old database and emails;
  the update does not change them.
- Backup V2: the request with which the pages show the progress of a
  backup or restore now asks for the paid add-on, like the other Backup V2
  requests. A confirmed add-on is remembered in the signed-in session for
  one hour, so the page does not ask the licence service every second.
  Without the add-on the request answers that an active Backup V2
  entitlement is required; a job that is already running goes on. The
  requests that delete a schedule and remove stored storage settings are
  unchanged and still answer without the add-on.
- Security, webmail: a message is now shown in a frame of its own that runs
  no scripts, and of its HTML only text, pictures and formatting are kept.
  Links in a message open in a new tab; a link to a place inside the same
  message does nothing. The text of a message is shown in the browser's
  standard font.
- Security, staging: "Sync to Production" now runs WordPress and copies the
  files as the website's own user instead of with administrator rights. A
  sync stops with a message when one of its steps fails, for example
  because the website's disk quota is used up or the database could not be
  imported. The recovery folder holds a copy of the production website and
  its database only.
- Security, email: the panel checks the names of new mailboxes and the
  programs of "Pipe to program" forwardings, and no longer writes the mail
  server's files through a command line. A new mailbox name can have
  letters, digits and `. _ -`, up to 64 characters; existing mailboxes keep
  working. A program is entered as one line with its full path and without
  quotes, `$`, `;` or `|`, and each mailbox can have one program. Put any
  other command into a script and enter the path of the script. The list of
  mailboxes with their sending limits also opens faster on websites with
  many mailboxes.
- Security: the form for a domain alias takes only "on" or "off" for SSL,
  and every value of it is checked or passed on as plain text.
- Security, API: the requests with which another CyberPanel server transfers
  websites from this one, and the request that starts the AWS backup plans,
  now need an administrator account. "Remote Transfer" signs in as `admin`
  and works as before. The details of an account are given only to the
  account itself, its reseller and administrators, and a website deletion
  checks the permission before it changes anything.
- Security, DNS: a DNS zone is managed by the account it belongs to, by the
  reseller above that account and by administrators. A website of the same
  name no longer gives access to the zone of another account, and a website,
  child domain, alias, zone or nameserver cannot be created in the domain of
  another account. Zones of an administrator stay shared, so websites below
  a provider's own domain can be created as before. A record added by a user
  has to lie in its zone. When a website gets a new owner, its zones go
  along; when a website is deleted, a zone of another account stays.
  `/usr/local/CyberCP/bin/python /usr/local/CyberCP/plogical/zoneOwnership.py list`
  shows the zones whose website belongs to another account, and
  `assign example.com username` in place of `list` gives a zone to an account.
- DNS: an administrator can delete every zone that the Delete Zone page
  lists; before, the page refused the zones of other accounts.
- Security, sign-ins: when the password of an account is changed, its other
  sign-ins end; the one in which it was changed goes on. When an account is
  suspended or deleted, all of its sign-ins end at once. Sign-ins from before
  the update go on. You can no longer suspend the account you are signed in
  with.
- WordPress installations started through the cloud API: when one fails, the
  website or child domain it was started for stays as it was. Before, a
  failure removed that website, also one that had been there all along; only
  a website that the same request has created is taken back now, without a
  DNS zone, mail folder or certificate that was there before. The request
  installs the release it names, or the current one for `latest`; until now
  it stopped before downloading WordPress. An error after a finished
  installation no longer removes the website.
- WordPress and Mautic installers: nothing in the website's folder is
  removed before the check that the folder is empty. The Mautic installer
  used to empty the folder first, and for a child domain also neighbouring
  folders whose name starts the same way. The start page (`index.html`) of a
  new website goes only when the installation is complete, and a failed
  Mautic installation takes its own files back. If the folder of a website
  holds other files, the Mautic installer now answers "Directory is not
  empty": move or delete them first. A Mautic installation that fails at
  the very start shows its error instead of waiting forever.
- Security: the panel log no longer receives the password of a new WordPress
  administrator. The upgrade blanks the ones that earlier installations left
  in `error-logs.txt` and `stderr.log` in `/home/cyberpanel`, a folder that
  only the panel and root can open. Copies of these logs made elsewhere are
  not touched; change the password of a WordPress administrator if someone
  else could read one.
- Mail: new websites got no `mail.` address of their own, no certificate for
  it and no entry for it in the mail server, since a change of
  15 October 2026; mail programs then warned about a wrong certificate. New
  websites with a valid certificate get all three again. For a website
  created in between, press "Fix SSL Now" on its List Emails page. That
  button said "applied successfully" also when nothing could be set up; it
  now says that the website needs a valid certificate first.
- Upgrade: when disk quotas could not be turned on, the upgrade put back an
  old copy of `/etc/fstab`, which could be years old. Disks added since then
  were missing after the next restart of the server, and removed ones came
  back. The upgrade and the installer now take back only the options they
  added themselves. They also no longer write the options twice or leave out
  the line of the main disk. The update cannot know what an earlier upgrade
  took out: if a disk has been missing since one, add its line to
  `/etc/fstab` again.
- Panels that run on Python 3.6, the usual one on AlmaLinux 8, Rocky Linux 8
  and CloudLinux 8: extracting an archive in the File Manager always failed
  there, and so did the disk quotas of packages, blocking an address from
  the dashboard, the web terminal's reading of the SSH port, the hostname
  setup, the MariaDB upgrade page and parts of the mail filter and Roundcube
  setup. They used functions that this Python does not have.
- Websites: deleting a website could stop half-way on AlmaLinux and related
  systems when a cron job of the website had run before: its files and
  databases were gone, but the website stayed in the list. The system keeps
  a small service of the website user after such a job, for ten seconds or
  for months. The deletion now ends that service, waits up to 60 seconds for
  other programs of the website user, and names the program in the log if
  one is still running after that.

### Fixed later in build 22 (2026-12-30)
- Security, panel web worker: the worker now reads every request to its end
  before it takes the next one on the same connection, also a request it
  answers itself. This could be misused without an account, so please update
  soon. The worker's source is part of the panel now, with its checksum; new
  installations, both ways to upgrade and the repair script build it from
  there. `lswsgi -v` shows `2.1.0-cyberpanel1`.
- Security, background jobs: a command that the panel's own schedule runs for
  a website runs completely as that website's user, also when the line holds
  several commands, such as the saved commands after an automatic Git commit.
- Security, backups: the panel no longer reads names from a website's own
  backup folder and does nothing with administrator rights inside it.
  "Cancel backup" works again: it stops the programs of that one backup and
  removes its unfinished files.
- Security, restore and rebuild: the names, folders and addresses in a backup
  are checked before anything is created. A backup never creates an
  administrator; such an owner becomes a normal user, with a notice. A
  rebuild from an incremental backup works only for the website it was
  started for.
- Security, websites and child domains: the folder of a child domain has to
  lie in the home of its website, also when it is deleted or converted, and
  links that lead elsewhere are not followed. The upgrade repairs `.htaccess`
  of websites on Apache without following links.
- Security, sign-in: after ten wrong passwords for one account from one
  address, fifty from one address for all accounts, or ten wrong verification
  codes for one account, further tries are refused for up to 15 minutes. The
  sign-in page and the API share the count. A suspended account and the
  second step are mentioned only after the right password. The API answers
  an unknown user name like a wrong password (401, before 404) and refuses
  with "Too many failed attempts" when there were too many tries.
- Security, requests: a request without a sign-in may hold up to 1 MB, one to
  the API or a webhook up to 32 MB; a larger one is refused (413) before it
  is read. Values inside lists and objects are checked like all others. A
  refused request is logged by the name of its field, no longer with its
  content.
- Security, backup schedules: a schedule is managed by administrators, or by
  a user who owns every website in it. Only administrators can back up all
  websites.
- Security, WordPress: scheduled updates, the check for WordPress and the
  change of the address after a restore run as the website's own user.
- Security, installers: the Mautic and PrestaShop installers check the e-mail
  address and the folder first. The WordPress installer gives the folder to
  every command as one name.
- Security, rights: every address of Email Delivery needs an administrator,
  not only the page. Installing Docker needs an administrator, and so does
  asking for the progress of the SpamAssassin and ModSecurity installations;
  for OpenDKIM it needs the "DKIM Manager" right. A right the panel does not
  know is refused. A reseller can assign only roles without a right the
  reseller lacks, and never to the own account.
- Security, transfer from another server: administrators only. The other
  server's key has to be one valid public key, gets no further rights and is
  removed when the transfer ends.
- Security, private files: a reset of DNS, FTP or mail and the upgrade leave
  the panel's private files readable by the panel only.
- Security, pages: error messages of the backup, website, Docker and version
  pages are plain text and carry no text from the request.
- Security, progress of jobs: the files in which the panel notes the progress
  of a job have names that cannot be guessed.
- Security, installer: LiteSpeed's packages and keys are downloaded over
  https, the first certificate of the panel has a 2048-bit key, and the
  unused example keys are no longer shipped. No server used those keys.
- Security: the upgrade blanks passwords that the sign-in page of releases
  before 2.4.6 wrote to the panel's logs.
- API: deleting a website no longer deletes the panel account of its owner.
- File Manager: files whose name starts with a dash can be compressed.
- Upgrade: an extra settings file of the web server's service that only sets
  environment values or resource limits no longer stops the upgrade. For any
  other one the message names the file and the setting.
- Thank you for the private security reports behind this update. Reported by
  Epihack Bénin (epihack.site), Deniz Bektaş (linkedin.com/in/denizbektas),
  0xPedrop (linkedin.com/in/0xpedrop), Sam Lazarus (Standard Output Pty Ltd),
  Agit Isik (IOVA LTD, iova.co.uk), Takumasa Okamoto (Layer8, layer8.co.jp),
  Baris Cihan (linkedin.com/in/baris-cihan), Indar Joko (github.com/indarjoko)
  and Zed Myron Davatos (datsuraku147, datsuraku.org).

### Fixed later in build 22 (2027-01-02)
- Security, e-mail marketing: the verification settings are saved only under
  a valid website name and only for a website that the signed-in account
  manages. A send job can be deleted only by the account it belongs to or by
  the administrator.
- Security, cloud backups: the priority, the processor limit and the waiting
  time of a cloud backup are accepted only as whole numbers within fixed
  limits, when they are saved and each time a backup or a restore uses them.
- Security, installation and upgrade: the panel's Python packages in
  `/usr/local/CyberCP/lib` belong to root and cannot be changed by any other
  account. An upgrade puts this right on servers that are already installed.
- Security, restore: a backup archive is refused when an entry lies below one
  of the archive's own links or when its links lead out of the restore
  folder. This is the same on every Python version now. Ordinary links inside
  a website are restored as before.
- Restore: a website created from a backup keeps the account name stored in
  the backup only when that name is free on the server. Otherwise it gets a
  new name, as a new website does.
- Thank you for the private security reports behind this update.

### Fixed later in build 22 (2027-01-03)
- DKIM on AlmaLinux, Rocky Linux and CloudLinux: making the DNS record of a
  DKIM key from the panel failed with "Could not publish the DKIM DNS
  record", because the panel's own account may not open the keys folder on
  these systems. The key is now read with the rights it needs.
- Restore and "Fix permissions": a website with a link at the top of
  `public_html` got no permission repair. After a restore its pages answered
  403, and the file manager only said "Symlink attack". Links inside a
  website's folders no longer stop the repair. It is refused only when the
  website's home, its document root or a child domain's folder is itself a
  link, and the refusal is written to the panel log.
- Certificates of the mail services: when acme.sh renewed a certificate on
  its own days, Postfix and Dovecot kept serving the previous one until their
  next restart. The weekly renewal job now refreshes the mail services when a
  certificate they serve is newer than the one they loaded.
- Webmail: a message that is only a file, such as a DMARC report sent as a
  bare ZIP, was shown as unreadable text. It is now listed as an attachment
  and can be downloaded.
- Upgrade on AlmaLinux 8, Rocky Linux 8 and CloudLinux 8: when a web server
  watchdog that was started by hand is running, the upgrade stops with exit
  code 78 before it changes anything. The message now says what to do: stop
  the watchdog with `watchdog kill`, run the upgrade again, then start the
  watchdog again.
- Website deletion: on a server where the panel's DNS tables could not be
  loaded, deleting a website ended with "name 'Domains' is not defined". The
  real reason is now written to the panel log and shown by the deletion. The
  upgrade also creates `/root/.acme.sh` when it is missing instead of
  failing there.
- Sign-in page: the page loaded its script library from a public CDN, so
  nobody could sign in from a network that cannot reach it. The page now
  uses the copy that comes with the panel.
- One-Click Backups: a plan that has ended can be removed from the server
  with the new "Remove" button on the One-Click Backups page. It removes the
  plan's backup destination, the schedules that use it and the plan from
  this server, so its nightly job and the daily mail about it stop. Backups
  already stored and billing are not changed. A plan that is still active
  cannot be removed, and nothing is removed when CyberPanel billing cannot
  be asked.
- Security, scheduled backups: the archive of a scheduled backup is moved to
  the local backup folder or sent to the backup server only when it is an
  ordinary file in the website's backup folder. Otherwise the website is
  counted as failed in the backup log.
- Security, restore: a backup made before version 2.0 is restored only into
  a document root that is a real folder.
- Security, e-mail marketing: a send job is started only for a template name
  that a template can have.

## v3.0.21 (build 21) — 2026-11-25

Upgrades from releases older than 3.0.8 no longer stop at the mail check, and
mail that those releases had stopped runs again after the upgrade.

### Upgrade
- Releases before 3.0.8 added a mail TLS block to `/etc/dovecot/dovecot.conf`
  for every new website, also when the website had no certificate yet.
  Dovecot cannot load such a file: on 2.x servers mail stopped at once, on
  3.0.0–3.0.7 at the next restart, and the upgrade command refused to start
  with "the running Dovecot configuration cannot be reloaded" (seen upgrading
  2.4.8 and the CyberPanel 3.0.5 Cloud VPS image). The upgrade now removes
  those blocks, and only blocks exactly as CyberPanel wrote them whose
  certificate or key file is missing, keeps the previous file as
  `dovecot.conf.cyberpanel-<time>.before-tls-repair`, and continues. Mail that
  had stopped for that reason runs again after the upgrade. Any other error
  in the mail configuration still stops the upgrade, as before.

### Tests
- The OpenLiteSpeed controller test
  `test_grant_binds_the_command_symlink_and_not_only_its_old_target` no longer
  fails at random on Ubuntu 22.04 (a re-created link could get the same inode
  and change time as the one it replaced).
- The upgrade service-health tests run on Python 3.6 again (on AlmaLinux 8
  they had all errored before running).

### When the changes apply
- The repair is part of the upgrade command (`preUpgrade.sh`), the way the
  upgrade guide tells servers older than 3.0.9 to upgrade. An upgrade started
  from the panel page or by automatic updates does not run it; such an
  upgrade never stopped for this reason.

### Fixed later in build 21 (2026-11-25)
These fixes were added to the 3.0.21 branch after its release, without a new
version number. New installs and the upgrade command get them; a server that
is already on 3.0.21 gets them by running the upgrade command again.

- Dashboard, Recent SSH Logins: on Ubuntu 26.04 (which has no `last` command)
  the card showed one row "sudo: / command / N/A", the text of the error. It
  now shows the SSH daemon's accepted logins from the journal there, and never
  shows error text as a login.
- Dashboard, Recent SSH Logs: on Ubuntu 26.04 the first word of every line
  was lost (so "Failed password" and "Accepted password" looked the same), and
  the panel's own sudo commands filled the list. It now reads both date
  formats and shows the SSH daemon's lines only.
- Dashboard, Disk IO: each disk was counted together with its partitions and
  the CD-ROM drive, about twice the real figure. Each disk now counts once.
- Dashboard: a user's server card no longer shows made-up hardware (2 cores,
  4 GB, 100 GB) when its figures cannot be read.
- Changing a website's SSH/SFTP password, starting, stopping or reloading the
  firewall, and the service start/stop/restart buttons said "done" also when
  the command failed: the panel's privileged helper reports the same result
  for every command that ends, successful or not. These actions now ask the
  command for its real exit status (`ProcessUtilities.checkedExecutioner`).
- Email debugger: the mail server SSL check said a certificate was valid when
  it was self-signed (OpenSSL 3 writes "self-signed", which the check did not
  recognise) or when the connection failed. It now trusts only OpenSSL's own
  "Verify return code: 0 (ok)".
- New installs write OpenLiteSpeed's error log at NOTICE level and keep 14
  days, instead of DEBUG.

### Fixed later in build 21 (2026-11-26)
Preparation for reporting every command's real exit status (next release):
the flows below now say which exit statuses are their normal end, so they
keep working once failures are no longer hidden. Where the panel already sees
real exit statuses (scheduled jobs run as root) the fixes apply now.

- `ProcessUtilities.outputExecutioner(..., retRequired=True, okStatuses=...)`:
  the exit statuses that count as success.
- WordPress backups copy the site with one `rsync -a` as the site user, hidden
  files included. The old `cp` of `path.[^.]*` failed on a site without any
  hidden file (scheduled backups failed there), and a site path without a
  trailing slash was copied into a nested folder. A file that vanished during
  the copy (rsync 24) is normal; a full disk is not.
- Staging "deploy to production": a live site that changes while it is
  archived (tar 1) and a cache file that vanishes during the content copy
  (rsync 24) no longer stop the deploy. wp-config.php one folder above the
  WordPress root is accepted, as WordPress does. A failure names the program,
  not "sudo". The one-deploy-per-site lock is now held by the deploying
  process, so a worker that died cannot leave a lock that blocks every later
  deploy.
- Fix Permissions: a folder its owner cannot enter, or a cache file removed
  during the walk, no longer stops the repair (find/chown 1, logged); a child
  domain whose folder was removed is skipped.
- Website resource usage: files that vanish during the disk scan (du 1) no
  longer make disk usage "unavailable"; the total line is read even after du's
  warnings.
- Remote backup restore progress: a poll that comes before the restore has
  written its log shows "Starting the restore..." and keeps polling.
- n8n PostgreSQL setup: one broken package source (`apt-get update` 100) or
  no EPEL no longer stops it; an initialised data directory is not
  initialised again; on AlmaLinux "which: no psql in (...)" no longer counts
  as installed (nor "which: no apt-get" as an apt system); "inactive" no
  longer counts as running.
- Docker sites: a stopped Docker service is reported as "Docker service is
  not running", not as a failed check.

Upgrade:

- An upgrade no longer stops at the OpenLiteSpeed check because a website's
  own `vhost.conf` leaves a block open at the end of the file
  (`[PlainConf] [context:/] parseFile find '{' and '}' do not match in the end
  of file .../vhosts/<website>/vhost.conf, rootTag virtualHostConfig.`; seen
  with "Custom OLS configuration failed validation" from the terminal command
  and "Upgrade exited with code 78 ... OpenLiteSpeed configuration validation
  failed" from the panel page). OpenLiteSpeed runs with such a file and serves
  every other website, so the upgrade now lists the files, says how to correct
  them and continues, as it has done since 3.0.10 for a stray closing brace or
  a PHP version that is no longer installed. The upgrade does not edit these
  files. Still refused: the same message for the server's own configuration,
  and a website that was clean when the upgrade began and has the error later.
- A website whose configuration gains an error in the seconds while the
  upgrade has OpenLiteSpeed stopped to replace its files no longer leaves
  every website down. The upgrade is refused as before ("Upgrade exited with
  code 78") and the previous OpenLiteSpeed files are put back unchanged; they
  are now started again as well. Before, the check ahead of that start refused
  the new error too ("OLS rollback requires attention") and OpenLiteSpeed
  stayed stopped until the watchdog or an administrator started it. Any other
  new error (the server's own configuration, a failed configuration test)
  keeps the server stopped as before.

Also fixed:

- AlmaLinux 8, 9 and 10: a fresh install left `/usr/local/lsws/lsphp86` with
  PHP 8.6's development and MySQL packages but without PHP 8.6 itself, since
  LiteSpeed's repositories carry PHP 8.6. The timezone step's
  `lsphp??-devel lsphp??-mysqlnd` named every version in the repository; it
  now installs those packages for the installed versions only. On a server
  installed before, `dnf install -y lsphp86` completes PHP 8.6.
- Creating a website or a child domain on the command line
  (`cyberpanel createWebsite`/`createChild --php`) or from the panel's pages
  refuses a PHP version that is not installed ("PHP 8.6 is not installed on
  this server."). Before, such a website was created without a working PHP.

### Fixed later in build 21 (2026-11-27)
Two refusals of the upgrade at its OpenLiteSpeed check (code 78).

- "An OLS restart marker, trial hook or watchdog is active" now says which of
  the three it found and what to do: the file
  `/usr/local/lsws/bin/get_trial_key.sh` (move it away), the environment
  variable `WSWATCH` (unset it), or a restart of OpenLiteSpeed that did not
  finish (`systemctl restart lsws`, check the websites, run the upgrade
  again). A restart that is simply in progress when the upgrade first looks at
  OpenLiteSpeed is waited for, 20 seconds at most, instead of stopping the
  upgrade. What is refused has not changed.
- The upgrade command no longer stops with "OLS systemd unit and process
  control group disagree" at every attempt on a server where OpenLiteSpeed was
  last started with `lswsctrl` outside its service: after the Upgrade button
  of the Version Management page of a release before 3.0.9 (seen on
  AlmaLinux 8 going from 3.0.1), or after `lswsctrl stop` and `lswsctrl start`
  in a terminal. When the OpenLiteSpeed service is active and names that
  process as its own, the upgrade now stops and starts it through the service,
  which puts it back where the service expects it. Anything else the service
  and the process disagree about is refused as before.

A second update the same day: the Version Management page now says why an
upgrade stopped at its OpenLiteSpeed step.

- The error such an upgrade ends with repeats the reason and what the step
  did about it: for example which file to move away, or that the previous
  OpenLiteSpeed files are back in place and OpenLiteSpeed runs again. The
  page shows that error in its error box, where it used to end with only
  "Custom OLS bundle installation failed; upgrade stopped before further
  service changes. Check the upgrade log and any rollback diagnostics."; the
  summary of an automatic update and the last lines in a terminal show it
  too. The page keeps 900 characters of the error, so a long reason loses its
  middle and the rest is shown whole; the complete text is in the progress
  log as before. What is refused has not changed.
- Where the panel runs on Python 3.12 (seen on Ubuntu 24.04 and
  AlmaLinux 10), the same error box was filled with warnings about the
  upgrade script itself ("SyntaxWarning: invalid escape sequence"), ahead of
  that sentence. The script no longer causes them; they are gone from the
  terminal as well.
- A configuration change that OpenLiteSpeed could not take up now lets a
  start or stop of the service finish before the previous configuration is
  put back into use. Before, a restart at that moment could stop the upgrade
  with the previous configuration on disk but not yet in use.

### Fixed later in build 21 (2026-11-28)
Security update for the built-in webmail (reported privately). Upgrading is
recommended for every server whose webmail is used.

- The image proxy of the webmail (`/webmail/api/proxyImage`), which shows the
  remote pictures of a message through the panel, now hands back only PNG,
  JPEG, GIF, WebP, AVIF, BMP and ICO images, recognised from the image itself
  and sent with that type, under a policy that lets nothing in them run. SVG
  and anything else are refused. Before, an SVG picture could run script in
  the panel with the rights of whoever was signed in. Pictures are fetched
  only from public addresses on the standard web ports: every address a name
  resolves to (IPv4 and IPv6) must be public, the connection goes to the
  address that was checked, and each redirect is checked again (three at
  most). One picture may take 30 seconds and 5 MB at most.
- Links in a message no longer lead into the panel: a relative link, or a web
  link without a host name, is removed. Attachments are downloaded under the
  same policy as pictures.
- A webmail sign-in with a mailbox address and password (`/webmail/login`) no
  longer keeps the mailbox password in the panel database. The session keeps
  it encrypted, and the key exists only in a cookie of the signed-in browser.
  The upgrade removes the passwords that earlier releases left in stored
  sessions and deletes sessions that had expired; mailboxes signed in that
  way sign in again. Copies of the panel database made before the upgrade can
  still contain such passwords.
- Filter rules accept only what the Filters page offers (From, To, Subject or
  Size; contains, is, matches, or greater than with a size such as 100K or
  5M; move to a folder, forward to one address, discard or flag), and every
  value is written into the filter script as text. Rules saved earlier with a
  field or size the page does not offer are left out of the script. When a
  filter script made in another mail client is active on the mailbox, saving
  a rule no longer switches it off: the page asks before replacing it.
- Folder names are sent to the mail server quoted in every command, so
  folders whose names contain spaces, quotes or a backslash are created,
  renamed, deleted and listed as typed (a name with a space used to be
  created cut off at the space). Message numbers and search text are checked
  first.
- Bcc recipients receive the message. The webmail never handed them to the
  mail server, so they received nothing. The other recipients still do not
  see them; the sender's Sent copy shows them.

When the changes apply: from the upgrade to this update on, by any path (the
guide's command, the Version Management page or automatic updates). The
webmail page loads its new script by itself.

### Fixed later in build 21 (2026-11-29)
- A website suspended by CyberPanel 3.0.7 or older shows the suspension page
  again after an upgrade. Those versions wrote the page
  (`websiteFunctions/suspension.html`) into the panel directory when they
  first suspended a website, and every upgrade since dropped it, so such a
  website answered "404 Not Found" until it was suspended or restored again.
  The upgrade now keeps the page, including changes made to it by hand, and
  where an earlier upgrade already removed it while a website still uses it,
  puts the default suspension page back before it restarts OpenLiteSpeed.
  No website file is changed.

When the change applies: on the upgrade to this update, by any path (the
guide's command, the Version Management page or automatic updates).

### Fixed later in build 21 (2026-12-02)
- Servers with many websites can upgrade again. Before it changes anything,
  the upgrade checks the OpenLiteSpeed configuration in an isolated copy of
  the system, and that check had 30 seconds. On a busy CloudLinux 8 server
  with 299 websites it needs about 45 seconds there, far longer than a plain
  `openlitespeed -t`, so the upgrade stopped with "Command
  '['/usr/local/lsws/bin/openlitespeed', '-t']' timed out after 30 seconds"
  although the configuration had no errors. The check now gets 120 seconds
  plus 0.3 seconds for each website declared in `httpd_config.conf`, at most
  30 minutes, and `CYBERPANEL_OLS_TEST_TIMEOUT=<seconds>` (30 to 3600) sets
  the limit by hand. The limit only stops a check that hangs: a finished
  check is judged exactly as before.

When the change applies: on the upgrade to this update, by any path (the
guide's command, the Version Management page or automatic updates).

## v3.0.20 (build 20) — 2026-11-25

Upgrades started from the panel (Version Management → Upgrade) finish like a
command-line upgrade, stop when they hang, and say which steps did not
complete.

### Upgrade from the panel page
- A page upgrade now installs the release's Python packages and its panel
  server (lscpd), as the command-line upgrade does. x86 servers installed before
  20 Oct 2026 and upgraded only from the page kept lscpd 0.3.1, which ends
  large phpMyAdmin exports early; they get the current server with this
  upgrade. Packages are installed only when the panel lacks one, and the
  server binary is replaced only when it differs; the panel is restarted on
  the new binary at once, and the previous one is put back if the panel does
  not answer.
- phpMyAdmin is no longer removed before its new copy is in place. An upgrade
  that could not reach GitHub used to leave the panel without phpMyAdmin; it
  now uses the copy in the release itself and replaces the installed one only
  with a complete copy.
- Steps that fail without stopping the upgrade are listed at the end of the
  upgrade log, on the Version Management page and in the automatic-update
  report, instead of a plain "upgrade completed".
- A run that writes nothing for 30 minutes is stopped (4 hours at most), with
  everything it started, and handled like a failed upgrade: the previous
  installation is put back if it was already replaced, and the staging
  directory is removed. After 5 minutes without output the page offers a
  Stop button.
- When GitHub cannot be reached, the upgrade asks three times and then says
  so and that nothing was changed, instead of showing git's error; a download
  that slows below 1 KB/s for a minute gives up instead of waiting forever.
- An upgrade no longer refuses with "An unmanaged OLS process is also
  running" when OpenLiteSpeed is restarted (for example by a panel action)
  during the two seconds the upgrade's stop of OpenLiteSpeed takes, or when
  processes of an earlier OpenLiteSpeed generation are still ending. The
  upgrade stops the restarted instance once more, or waits for and ends the
  earlier generation, as it already did while that generation's main process
  was running.

### Multi-Server Manager
- An empty Managed servers list now says to follow the two steps of Add a
  server (it still said four after 3.0.19).

### When the changes apply
- The page runs the upgrade code of the release it installs, so an upgrade to
  3.0.20 from 3.0.9 or later already gets the packages, the panel server,
  phpMyAdmin and the OpenLiteSpeed fixes. The time limit, the Stop button,
  the GitHub message and the list of incomplete steps on the page and in the
  automatic-update report belong to the installed panel and work from the
  first upgrade after 3.0.20.

## v3.0.19 (build 19) — 2026-11-25

Multi-Server Manager: connecting a server takes three steps.

### Multi-Server Manager
- A server is connected to a controller from its own Multi-Server page in
  one form, "Connect this server to a controller": the controller's address
  and the password. The server becomes a managed server and shows a pairing
  code. Pasted on the controller (Managed servers, Add a server), the two
  servers are connected at once: there is no eight-digit number to type back
  on the managed server and no "check now" to press. The code works once,
  for ten minutes, only from the controller address that was entered, and
  only while the administrator who made it is still a full administrator.
- Two-factor login is needed only to make a server a controller, because a
  controller opens the panels of all its servers. A managed server asks for
  the password, and a code only from an account that has two-factor login.
- After a sign-in or a confirmation, the same browser session is not asked
  for the password again for 15 minutes. A confirmation without a code never
  counts where a code is needed, and a new password or two-factor key ends it.
- The role page shows the two ways to start side by side, the controller's
  page shows the address to enter on the other servers, and a server added
  without a name is named after its address.
- Mixed versions keep working: a 3.0.19 controller still shows the number
  for a managed server of 3.0.18 or older, and a 3.0.18 controller connects
  a 3.0.19 server with one "I approved it, check now". Links that were
  waiting for a number before the upgrade can still be approved with it.

## v3.0.18 (build 18) — 2026-11-24

Upgrade reliability on servers that keep the vendor OpenLiteSpeed, and a
simpler Multi-Server Manager set-up.

### Upgrade
- An upgrade no longer stops with "OpenLiteSpeed configuration failed
  validation" and "Failed to load module [cyberpanel_ols] ...
  cyberpanel_ols.so: cannot open shared object file". Earlier versions
  declared the CyberPanel OpenLiteSpeed module in httpd_config.conf also
  where they did not install it: fresh installs on systems without a
  CyberPanel OpenLiteSpeed build (ARM servers, Ubuntu before 22.04, systems
  the installer did not recognise) and upgrades from November 2025 to
  November 2026 whose download failed. OpenLiteSpeed served websites
  normally, but every upgrade since 3.0.8 stopped there. The upgrade now
  recognises exactly that state. Where a CyberPanel OpenLiteSpeed build
  exists for the system it installs the module, so the declaration becomes
  valid; elsewhere it removes only that declaration, keeps a copy of the
  previous file beside it, tests the configuration and puts the previous
  file back if the test fails. The terminal upgrade, the panel's upgrade
  page and automatic updates decide the same way. Any other configuration
  error still stops the upgrade before it changes anything.

### Installer
- A fresh install that keeps the vendor OpenLiteSpeed no longer declares
  the CyberPanel module, and the module is declared only beside the
  CyberPanel OpenLiteSpeed core and module.

### Multi-Server Manager
- Two-factor login can be set up on the role page itself: an account
  without it presses Set up two-factor login, scans the QR code (drawn on
  the server, so it works offline) or types the key, and saves the role with
  the app's code and the password. No sign-out is needed afterwards:
  changing the role counts as a sign-in with password and code, and where
  Managed servers still needs that it asks for them in place.
- The role page no longer offers to buy a licence once the server has one.
- New page design for the role, Managed servers, Controllers and Add a
  server pages, using the panel's theme colours in light and dark mode.

## v3.0.17 (build 17) — 2026-11-24

Upgrade reliability and Multi-Server Manager wording.

### Upgrade
- An upgrade no longer stops with "An unmanaged OLS process is also
  running" (code 78) on a busy server. A graceful restart or reload of
  OpenLiteSpeed starts a new main process, and the previous one keeps
  running until its open connections end; `systemctl stop lshttpd` does not
  stop it, so every retry stopped again, including right after the
  upgrade's own configuration reload. The upgrade now gives such a previous
  generation 60 seconds to finish, then ends exactly those processes and
  names them in its log. Any other unexpected OpenLiteSpeed process still
  stops the upgrade before it changes anything.

### Multi-Server Manager
- The controller's page is called Managed servers and shows the four steps
  to add a server, each server's status in plain words with what to do next,
  and actions named by what they do (Pause, Remove this server, Delete from
  this list only). The role page has a getting-started list, and the
  pairing and managed-server pages use the same names. Nothing about how
  pairing works changed.

## v3.0.16 (build 16) — 2026-11-23

Installer, upgrade and File Manager reliability release.

### File Manager
- A delete in the File Manager no longer makes the website's whole home
  immutable. From 3.0.9 every delete did, and uploads by FTP and by the
  File Manager, and the website's own writes, then failed with "Operation
  not permitted" (GitHub issue 2018).
- The upgrade unlocks every website home whose folder is immutable, which
  is what that delete left, without following links. Homes whose folder is
  not immutable, including files an owner protected with chattr, are left
  as they are.

### Upgrade
- On AlmaLinux, Rocky and other RPM systems the upgrade no longer leaves
  the server without the Remi repository. Removing and installing EPEL
  again removed Remi with it at every upgrade, and `dnf update` then failed
  for LiteSpeed PHP packages that need libicu78 from Remi. On 9 and 10 the
  upgrade installs Remi again also where an earlier upgrade removed it.

### Installer
- The installer waits while another apt process holds a package lock
  (the daily apt update or unattended upgrades on a new server) instead of
  failing at once. Before, an installation on Ubuntu could end with exit 71
  at "systemctl enable pdns" when the daily apt update started during the
  PowerDNS step. It waits at most 30 minutes and says once a minute which
  lock it is waiting for; `cyberpanel.sh` waits the same way before its own
  `apt` and `apt-get` commands.

## v3.0.15 (build 15) — 2026-11-23

Installer and first-administrator release.

### Panel sign-in
- The sign-in page never creates an administrator with a known password. A
  panel that has no administrator gets "admin" with a generated password of
  20 letters and digits, made once under a lock by
  `adminPass.py --first-administrator` and stored for root only in
  `/etc/cyberpanel/adminPass`. Until "admin" signs in, the page says that the
  password was generated and where it is stored; if no administrator could be
  made, the page says to run `adminPass` on the server.

### Installer
- An installation is reported complete only when the panel's service is set
  to start at boot; otherwise it ends as failed (`panel_setup`) with the
  command that sets it.
- A run that fails after the administrator's password was confirmed says
  that the panel is stopped and which two commands start it.
- `cyberpanel.sh` enables the panel's service itself, after the password
  check, and tells `install.py` to leave the service alone; other callers of
  `install.py` behave as before.
- `-v <serial> -v ols` installs OpenLiteSpeed without passing the earlier
  serial number on to `install.py`.

## v3.0.14 (build 14) — 2026-11-23

Reliability release. It corrects the eleven Medium and Low defects found in
acceptance testing of 3.0.11 and the defects of the same kind found beside
them.

### Users
- The two-factor set-up shows the key for typing by hand next to the QR
  code. The secret is sent only while two-factor is being set up for an
  account that does not have it yet; an enrolled account's secret is never
  sent to the browser, and loading an account no longer creates one.
- Two-factor is switched on only with a code from the authenticator app, for
  a secret issued fresh by that set-up.
- Saving a user leaves two-factor as it is unless the request changes it;
  `cyberpanel editUser`, the cloud API and a page left open no longer
  switch it off.
- The Reseller Center saves a website limit when the current owner is kept,
  refuses an unknown owner, and checks a limit sent as text like any other.
- A reseller with a website limit cannot give out unlimited websites, change
  its own limit or owner, or make a user its own owner; a user moved to a
  new owner counts against that owner's allowance as it should.

### Websites and applications
- After an FTP account is created the page shows the user name that was
  stored.
- An SRV record takes weight, port and target beside its own priority; the
  form's example says so and a record that cannot be served is refused.
- WordPress and Docker site deployment show their real progress up to 100%.
- Cloning a website reports success only when the copy works; a failed clone
  says why and removes what it created. The copy runs as the website's user
  after the site's permissions are repaired, the recorded WordPress folder is
  checked first, and the database dump is private and no longer lands in the
  new site's folder.
- Each application installer shows only its own progress; the PrestaShop
  installer names the page where a website is switched to Apache and refuses
  before it changes anything. The Visit links after an installation open the
  website itself.

### Services and pages
- Redis and Elasticsearch are shown as installed only when the program is
  there and its service runs; a busy package manager is reported as such.
  A SpamAssassin installation that failed is reported as failed.
- Links to the guides point to their current addresses.
- The AI Scanner says that an account must be connected before a scan and
  where to connect it, and why a scan was refused.

## v3.0.13 (build 13) — 2026-11-22

Reliability release. It corrects nine defects found in acceptance testing of
3.0.11: certificates on servers with more than one website, website
suspension, the Create ACL page, mail in incremental backups, the Backup V2
pages, WordPress restore to a new site, the Web Terminal service, pattern
forwarding of mail and websites on the Apache backend. Upgrading is
recommended for every server. A fresh installation now reports its steps and
its result, and installs only the components it is asked for.

### Certificates
- A website with a certificate is mapped on the IPv4 and on the IPv6 HTTPS
  listener and carries its own certificate. Before, the first website to get
  a certificate was mapped on IPv4 only and the second on IPv6 only, so each
  could be answered with the other's certificate. The DNS-validated route
  follows the same rule.
- An upgrade completes the listener maps of websites that already have a
  certificate that is in date and names the website. Listeners on other
  ports or on a single address are left as they are, and a website whose
  file cannot be changed is named in the upgrade log and skipped.
- A website that is created again after it was deleted is created over the
  self-signed certificate its predecessor left, as a first creation would
  be. Before, the creation failed when no public certificate could be
  issued.

### Websites
- A website is suspended and restored on a server whose OpenLiteSpeed
  configuration test already reports warnings or an error in another
  website. The change is refused, and undone, only when it adds an error.
  The same holds for a child domain created under a suspended website and
  for a child domain's state restored from a backup. Restoring a suspended
  website is undone only for damage (a fatal error, a web server that does
  not restart), not for an error its own configuration brings back.
- A website on the Apache backend is written only for a system user that
  exists. Apache's own configuration test runs before and after the change,
  a refused change is undone and reported, and Apache is not restarted into
  a configuration it refuses. Switching a website to Apache keeps its
  OpenLiteSpeed configuration until Apache runs with the new one. The Apache
  configuration editor and the PHP version change follow the same rule.
- The system user of a new website is named in lower case.
- An upgrade closes a virtual host of the panel that names a missing system
  user (it answers 403) and sets its PHP-FPM pool aside, so that the other
  websites on Apache answer again. Once the user exists, changing the
  website's PHP version opens it again. Files the panel did not write are
  reported and left alone.
- The OpenLiteSpeed proxy backends for Apache are defined once and on the
  right ports; duplicate definitions of earlier releases are removed.
- A backup whose website user name this system does not accept is restored
  under a new name.

### Users
- The Create ACL page shows a checkbox for every permission it saves,
  including the backup, SSL and AI Scanner permissions. The panel grants
  only what the request names; a permission that is not sent is not granted.
  Stored ACLs are not changed by the upgrade: open an ACL made on the earlier
  page in Modify ACL to review its backup and SSL permissions.
- A permission is sent as true or false (1, 0 and the words are accepted). A
  request with any other value is refused and nothing is stored.

### Backups
- An incremental backup with emails selected stores the website's mail, read
  by the mail user and stored by the website's user. It says so when the
  website has no mail folder, and fails when the mail cannot be read in
  full. Restoring mail checks the whole archive first, writes inside the
  website's mail folder only, with private permissions, and leaves Dovecot's
  index files of a mailbox in use as they are. Restore points of mail made
  by earlier releases hold no mail.
- Backup V2 stores and restores mail the same way; nothing runs as root on a
  website's own storage settings. Mail in Backup V2 snapshots of earlier
  releases is not restored by the panel: take a new backup.
- A mail folder that is a link to another location fails the mail step with
  the link named; mount the location at that path instead.
- A Backup V2 job no longer ends as successful after a step that failed.
- A restore stops at a step that failed, and a backup fails when its
  metadata could not be stored.
- The Backup V2 create, restore, schedule and repository pages, the
  incremental backup schedule and remote restore pages, and the email
  marketing and container limit pages load the script they need.

### WordPress
- Restoring a WordPress backup to a new site produces a working copy with
  its own database, or reports why not and removes the website it created.
  The new site starts from the current WordPress release. A DNS zone, mail
  folder or certificate folder that existed before the job is kept when the
  website is removed again. Multisite backups and backups that fix the site
  address in wp-config.php are refused before anything is created.
- A backup is never unpacked as root, and a restore into an existing website
  keeps that website's own database settings even when it stops half way.
- Restore steps see the real result of a copy or a database import; a
  failed step is reported instead of "Completed".
- A failed WordPress deployment to a new domain removes the website it
  created and the files it added.

### Mail
- A pattern forwarding rule reaches Postfix: the panel writes the map
  through its root helper and Postfix reads it after exact forwardings and
  mailboxes and before the catch-all. A rule is refused when the map cannot
  be written. Patterns match addresses of their own domain only and are
  limited in length and repetition; a domain holds up to 20 rules. A rule
  the mail server cannot use is left out and marked on the page. Rules of a
  deleted website or mail domain leave the map with it. An upgrade puts
  rules saved by earlier releases into use.

### Installation
- A fresh installation records each of its steps, and how it ended, in
  /var/log/cyberpanel/install_events.log (readable by root only).
- An installation that fails ends with a failing exit status and a reason;
  before, several failure paths ended with status 0. A server that already
  has the panel is recognised before any service is stopped. A panel that
  does not answer on port 8090 within about three minutes of the end of the
  installation counts as a failed installation.
- `-m` installs only the components it names (postfix, powerdns, pureftpd);
  before, `-m postfix` installed all three. Sieve and Dovecot are installed
  with the mail server only. A word the installer does not know, such as
  `nopostfix`, is now refused instead of ignored.
- The administrator password can be given in a file only root can read
  (CP_ADMIN_PASSWORD_FILE); it is not echoed or written to a log, and a
  password given with `-p` is masked in the installer's logs.
- When the hostname certificate cannot be issued the installer says how the
  panel is reached and records a warning.
- The panel is enabled and started only once the administrator's password
  has been set and confirmed, also when an older release is installed with
  `-b`. An installation that fails or is interrupted before that leaves the
  panel disabled, so that it cannot come up with a well-known password; the
  `adminPass` command sets a password and starts it.
- The values of `-p`, `-b` and `-v` are checked before anything on the
  server is changed, `--help` is answered wherever it stands, and an
  installation ended by a signal is recorded as interrupted.

### Web Terminal
- The Web Terminal service is started once its interpreter exists, at the
  end of an installation. An upgrade starts an enabled service that failed
  because its program could not be executed; a service that failed for
  another reason, or is stopped, disabled or masked, is left as it is and
  named in the upgrade output.

## v3.0.12 (build 12) — 2026-11-22

Security and reliability release. It hardens databases, Docker sites, the PHP
manager, the AI Scanner and the way the panel takes requests, and adds a link
to where a Multi-Server Manager licence is bought. Upgrading is recommended for
every server, especially servers with more than one panel user.

### Databases
- A database user is granted its own database and nothing else, whatever the
  database is called. An upgrade gives the grants of earlier releases the same
  exact form, keeps every account's access to its own database, and lists in
  the upgrade log any pattern grant it did not make itself.
- The prefix of a new database name comes from the website, not from the
  browser.
- A database dump (restore, Backup V2, incremental backup, cPanel import) is
  loaded by a temporary account that can use the target database only. Views,
  triggers and routines of the dump are handed to the database's own user.
- A restore re-creates only the accounts that belong to the database, and the
  site's own user wherever the backup lists it. Deleting a database removes
  only its own accounts. Backups no longer record phpMyAdmin sign-in accounts.
- Database dumps are private files from the moment they exist, and an
  incremental backup fails when its fresh dump cannot be saved.
- A user who is not an administrator signs in to phpMyAdmin with an account
  named after the user's number. It is rebuilt at every visit from what the
  user manages then and removed when that changes (suspension, deletion, role
  change, a website moving to another owner).
- Changing a database user's password or remote access acts on the user
  registered for one's own websites only, never on an account of the server.
- The name of a new panel user starts with a letter or number and may contain
  letters and numbers of any alphabet, dots, dashes, underscores and @, 50
  characters at most. Existing users keep their names.

### Docker sites
- An application is put on an existing website, and a site's containers are
  started, stopped, restarted and deleted, only for the owner of that website.
  A site's containers are found by its Compose project and directory, never by
  part of a name.
- A new n8n site is published on the loopback address only, gets its owner
  account from the creation form before it goes online, an encryption key of
  its own, and at least 768 MB. A failed deployment says why and can be tried
  again.
- An upgrade lists n8n sites that earlier releases deployed and that still
  publish their port on every address or have no owner account yet, and
  changes nothing on them. Review the sites it names; the list can be printed
  again with `python /usr/local/CyberCP/plogical/DockerSites.py CheckN8NSites`.
- Deleting a Docker site takes only the panel's own rules out of the
  website's `.htaccess`, and a port is never given to a second site.
- Compose files are written with every value quoted and are private from the
  start; a site's directory is private to root.
- The Docker and container package installers start from the panel's own page
  only, and a command run from the container page has the container's own
  privileges.

### PHP
- A PHP version is accepted only as one of the panel's selections, in every
  request and again in the workers. Older spellings from the command line, the
  API and backups (`PHP 74`, `7.4`) are still understood.
- A PHP change for one website on the Apache backend reloads PHP-FPM instead
  of stopping it, and every PHP-FPM pool has a name of its own.
- The PHP settings pages write only the php.ini files the panel manages, from
  checked values, and replace a file in one step.
- The extension pages install and remove PHP packages only. Tuning and
  open_basedir values are checked before the worker runs.
- The first website on the Apache backend, which installs Apache and PHP-FPM
  for the whole server, is created by an administrator.

### AI Scanner
- The scanner reads and changes a website's files as the website's own user
  and only inside the site. The access token of a scan can only read; the
  scanner key reaches only the website its scan was started for, for a week.
  Reported by Shalitha Madhuwantha (shalitha.me).
- Backups made before a fix are kept in the website's home, outside every
  served folder, and an upgrade moves the backups of earlier releases there.
- A scan result is stored once, scheduled scans are checked and escaped, live
  progress is shown to the signed-in owner only, and tokens and keys stay out
  of the panel log.

### Requests
- The panel reads every request body to its end before it answers, so nothing
  of one request is left for the next one on the same connection.

### Multi-Server Manager
- The role page, the Nodes page and the combined lists link to where a
  licence for this controller is bought.

## v3.0.11 (build 11) — 2026-11-22

Multi-Server Manager. One CyberPanel server, the controller, manages your other
CyberPanel servers from its own panel. It is a separately licensed add-on for
the controller; the servers it manages need no licence. The feature is off on
every server until an administrator turns it on, and an upgrade changes nothing
for a server that does not use it.

### Multi-Server Manager
- Multi-Server in the sidebar gives a server its role: controller or managed
  server. Changing the role needs two-factor login on the administrator's
  account, the password and a fresh verification code. Root can do the same on
  the command line with `multiServer/msctl.py`.
- Two servers are paired by their administrators. The managed server makes a
  one-time pairing code for the address of the controller. The controller
  shows what the code says before it connects, connects only to the
  certificate the code names, and then shows an eight-digit number. The link
  becomes active when that number is typed on the managed server.
- On the controller: the Nodes page (status, version, pause, resume, revoke),
  combined lists of the websites, databases and mailboxes of all servers, a
  server switcher in the header, and "Open this page on another server" on
  create pages. Opening a server signs the administrator in to that server's
  own panel with a single-use ticket; the session shows which controller it
  came from and ends when the link is paused, revoked or ended.
- On the managed server: the Controllers page lists the controllers, approves
  or rejects a request, and ends a link at once.
- Every request between two servers is signed, bound to the certificate that
  was pinned when the servers were paired, and accepted only from the address
  of the controller. The managed server keeps an audit trail of what a
  controller did.
- A session opened from a controller cannot create or change panel users,
  access rights or API access, and cannot open phpMyAdmin, the terminal or SSH
  keys of the managed server.

### Upgrades
- On AlmaLinux, Rocky and CloudLinux 8 an upgrade stopped with "Cannot safely
  preserve SESSION_COOKIE_SECURE" (or CSRF_COOKIE_SECURE,
  SESSION_COOKIE_HTTPONLY) when an administrator had set these cookie options
  in the panel's settings by hand. The upgrade now keeps them there too.

## v3.0.10 (build 10) — 2026-11-21

Automatic updates. A server can now keep its own CyberPanel up to date, and
only with a release that CyberPanel signed. The feature is off until an
administrator turns it on.

### Automatic updates
- Version Management has an Automatic Updates card: do nothing, tell me by
  e-mail, or install new releases automatically during an hour you choose.
- A release is installed only when its signature verifies against keys built
  into the panel, and the server installs exactly the signed commit, whatever
  the release branch holds at that moment.
- A new release is installed after a waiting period, and servers take their
  turn over a spread of hours instead of all at once. CyberPanel can pause the
  automatic installation of a release.
- One attempt is made per release. If it fails, the previous version is put
  back, the result is sent by e-mail and the release can be installed from the
  page. Low disk space or an installed CSF stops the installation with a
  message instead of an attempt.
- Nothing is scheduled on a server that has not turned the feature on, and
  operating-system packages are not touched.

### Mail on AlmaLinux, Rocky and CloudLinux 8
- A fresh install on these systems ended up with Dovecot but without its MySQL
  driver, so no mailbox could sign in and Postfix refused every connection.
  Installation now completes the mail server, and an upgrade installs the
  missing driver on servers that were set up that way.

### Upgrade page
- Carries the upgrade page changes published on the v3.0.9 line on 21 November
  (listed under v3.0.9 below).

### Upgrades on servers with a misconfigured website (22 November)
- An upgrade stopped at its OpenLiteSpeed check when a single website was
  misconfigured, for example a website still set to a PHP version that is no
  longer installed, or a stray brace in one website's file. OpenLiteSpeed runs
  with such errors and they do not come from the upgrade. The upgrade now
  lists the affected websites and continues. It still stops for an error that
  affects the whole server, and for an error that appears in a website that
  had none when the upgrade began.
- A server running the stock OpenLiteSpeed package is checked before any
  package is changed, instead of after.

## v3.0.9 (build 9) — 2026-11-20

Security and reliability release. It contains every fix published on the
v3.0.8 line since 18 October and the hardening below. Upgrading is recommended
for every server, especially servers with more than one panel user.

### Panel requests and progress pages
- Progress polling for website creation, application installs, backups,
  restores, DNS and FTP resets reads only the panel's own progress files, and
  restore progress now requires a signed-in user with backup permission.
- List pages delete an item only when the request comes from the panel's own
  page, so a link on another site can no longer trigger a deletion.
- Backup progress is reported only to the website's owner, and cancelling a
  remote transfer accepts a transfer number only.
- A command run for a website's account is refused if a stored value would make
  it run a second command.

### Websites, files and keys
- Permission repair, per-site SSH keys, git settings and File Manager saves act
  as the website's own user and do not follow links placed in the home directory.
- File Manager uploads, edits, rewrite rules and new cron entries pass through
  private files with unguessable names instead of four-digit names in shared
  directories.
- Website and child-domain creation options, cron line numbers, WordPress plugin
  and theme names are checked before they reach a command.
- A DKIM key is shown or created only for the owner of every site under its
  domain.

### Backups and WordPress tools
- Backup V2 restores only the selected website's own files, mail and databases,
  sets up storage without placing credentials on a command line, and keeps only
  checked values in a schedule.
- Restoring a database from a Backup V2 snapshot works from the panel again;
  the dump is read as the website's own account and passed straight to MySQL.
- Restoring a WordPress or one-click backup downloads the archive over SFTP
  instead of installing a key for the storage host on this server. Servers that
  restored such a backup with an earlier build should review
  `/root/.ssh/authorized_keys` and remove keys they do not recognise.
- Remote WordPress backup destinations, schedules and sites belong to the user
  who created them.

### Installation
- Fresh Ubuntu 22.04 and 24.04 installs since 15 November left the panel's
  interpreter configuration unreadable to website users, so a website's cron
  page showed a start-up error. Installation and upgrade now set the mode that
  website users need.

### Upgrade page (added 21 November)
- An upgrade started from Version Management rebuilds the panel's web worker,
  as the command-line upgrade does, so background jobs keep running between
  requests on those servers too.
- The newest release is selected by default, an older release is neither
  offered nor accepted, and the page asks before it starts.
- Each run has its own log, kept to its end. A failure shows its reason and the
  last lines of the log, and a second tab or click joins the running upgrade.
- If an upgrade fails after the new files are in place, or the panel does not
  start on them, the previous version is put back and the panel restarted.
- A server on the stable branch is no longer told that its commit does not
  match, and only an administrator can rewrite the stored version number.

## v3.0.8 (build 8) — 2026-10-18

Maintenance release collecting the fixes developed on the v3.0.7 line.

### Backups, databases and transfers
- Clarifies all-site versus selected-site scheduled backups, reports failed or
  exited workers, and uses private temporary backup metadata.
- Preserves restored website ownership, private modes and certificate chains;
  handles database-deletion retries without deleting MySQL filesystem paths.
- Improves remote-transfer callbacks, SSH-port handling and failure reporting.
- Keeps phpMyAdmin sign-on on the configured panel port and reports access
  failures without duplicate handoffs; refreshes stale database-controller assets.

### Websites, mail and daily administration
- Allows quoted apostrophes and parentheses in File Manager upload names while
  retaining ownership, path-containment and command-input checks.
- Corrects secondary-administrator greetings and subdomain DKIM record selection.
- Keeps webmail inbox headers intact when a long Unicode subject would make
  an unused IMAP envelope arrive as a separate literal response.
- Initializes required email-filter tables during a fresh install so native
  website deletion can complete without missing-table errors.
- Repairs domain-alias routing/certificate names and WordPress Docker readiness;
  preserves explicit host-port bindings and exact Docker image tags.
- Reloads OpenLiteSpeed once for an observed .htaccess change rather than on
  every polling cycle, and keeps SSL renewal from restarting panel backup workers.
- Adds guarded optional Sieve configuration, certificate-aware mail SNI setup,
  improved theme fallback and Brazilian Portuguese interface coverage.

### Upgrade and authentication safeguards
- Preserves working Python environments and restores panel runtimes when an
  upgrade rebuild fails; limits retained rollback directories and preserves
  operator firewall and optional-service policies.
- Normalizes IPv4/IPv6 session binding, rejects ambiguous legacy bindings and
  permits a fresh login after a stale session's address changes.
- Isolates ACME staging state, validates production certificates before deploying
  them and reissues already-installed staging certificates.
- Keeps Google Drive authorization handoffs and feature entitlements guarded;
  publication does not validate an individual customer's external OAuth flow.

### Known limitation
- Issue #1924 remains open: PHP lint can crash when ionCube and OPcache are
  enabled together. The verified workaround is the separate PHP CLI with
  `opcache.enable_cli=0` for syntax checks. This release does not change global
  OPcache settings or claim to fix the runtime compatibility defect.

## v3.0.7 (build 7) — 2026-09-21

Feature release for optional Roundcube webmail and upgrade visibility.

### Roundcube paid add-on
- Added an optional, entitlement-gated Roundcube 1.7.4 integration while
  retaining CyberPanel's integrated webmail as the default client.
- Runs Roundcube behind the panel HTTPS endpoint in a dedicated PHP-FPM service
  with a private Unix socket, restricted runtime state, and protected sessions.
- Preserves contacts, preferences, database state, and the encryption key across
  disable, re-enable, and install/update operations.
- Blocks installer, configuration, SQL, arbitrary PHP, and traversal paths and
  fails closed when the paid entitlement expires or cannot be verified.

### Webmail and upgrades
- Updated standalone integrated webmail with the current CyberPanel branding,
  a focused mailbox layout, dark mode, and corrected mobile detail views.
- Streams Python upgrader progress live while retaining the command exit status
  and complete upgrade log.

## v3.0.6 (build 6) — 2026-09-07

Maintenance and security hardening for standalone webmail authentication.

### Webmail authentication
- The dedicated `/webmail/login` page and its login/logout APIs are reachable
  without a CyberPanel administrator session, allowing ordinary mailbox users
  to authenticate directly against IMAP.
- Standalone mailbox sessions are isolated from CyberPanel administrator
  sessions and are accepted only when all required mailbox-session fields are
  present.
- Standalone login rotates the session identifier, expires after 12 hours,
  rate-limits repeated failures, and returns a generic authentication error.
- Login and logout are POST-only and CSRF-protected. The login page now always
  issues the CSRF cookie needed by the browser client.
- Standalone users can access only their authenticated mailbox and now have a
  dedicated sign-out action.

## v3.0.5 (build 5) — 2026-08-26

Security update for API authentication and two-factor enforcement.

### Security
- Standard API, cloud API, connection verification, and panel-session handoff
  now require a current TOTP code whenever two-factor authentication is
  enabled for the account.
- API keys are versioned, cryptographically random credentials independent of
  the account password. Enabled accounts using legacy keys receive a new key
  during upgrade.
- API Access can display a newly enabled key, regenerate it on demand, and
  revoke it completely when access is disabled.
- Repeated invalid API TOTP attempts are rate-limited per account and source.
- Password-authenticated connection verification returns the account's current
  API key only after all required factors succeed and marks the response as
  non-cacheable.

### Integration guidance
- Send the current TOTP code in the `X-CyberPanel-OTP` header or the JSON
  `otp` field. TOTP values are not accepted from query strings.
- After upgrading, replace legacy password-derived keys in external tools with
  the key shown under **Users > API Access**.
- Provisioning systems can set a pre-generated `cp_api_v1_` credential with
  `adminPass.py --api 1 --api-token '<key>'`.

## v3.0.4 (build 4) — 2026-08-23

Reliability release for installation, upgrades, remote databases, SSL,
WordPress, file management, and native webmail.

### Platform support
- AlmaLinux 10 fresh installations and upgrades now use native EL10
  repositories and a matched OpenLiteSpeed ABI set: OpenLiteSpeed 2.5.2,
  `cyberpanel_ols.so` 2.7.6, and `mod_security.so` 2.5.2.
- The installer provisions the EL10 `udns`, Postfix, MariaDB, Remi, EPEL, and
  LiteSpeed dependencies without relying on EL9 packages or removed DNF
  modularity commands.
- Existing Ubuntu, EL8, EL9, and openEuler artifact selections are unchanged.

### Installation and upgrades
- Remote MySQL installations now configure every database consumer for the
  selected host and port, validate the endpoint before package setup, fail
  early when the CyberPanel database cannot be prepared, and keep database
  passwords out of installation logs and process arguments.
- Remote database settings, the Django secret, and other private configuration
  survive upgrades. Upgrade helpers load only after the new source is staged,
  preserving compatibility with older installed launchers.
- Interrupted upgrades report partial state safely, deployed firewall assets
  are validated, and unavailable legacy PHP development packages are skipped.

### Mail and webmail
- CyberPanel's integrated webmail is now the supported mail interface. Fresh
  installations no longer provision the retired RainLoop or SnappyMail clients;
  upgrades preserve and protect existing legacy data without exposing it.
- Postfix domain lookups work with MariaDB 11.8, and Dovecot 2.4 local delivery
  can read its protected SQL configuration without weakening file permissions.
- Generated Sieve redirect rules are valid and mailbox delivery was verified
  end to end through the integrated client.

### Websites and files
- WordPress can be installed on an existing website, uses an available PHP CLI,
  avoids an unnecessary PHP restart, and is registered correctly in WordPress
  Manager.
- phpMyAdmin auto-login now validates a short-lived, one-time handoff from the
  authenticated panel session instead of relying on an unrelated PHP session.
- File Manager downloads preserve filenames containing spaces, `#`, `&`, `+`,
  or `%` while retaining path traversal protection (#1902).
- Plugin routes and OpenSSH authorized-key deletion now match only the intended
  entry.

### SSL and security
- SSL renewal is reported as successful only after the renewed certificate is
  deployed. ACME account state is preserved, private keys retain owner-only
  permissions, and sensitive ACME response metadata is not logged.
- Strong database-account passwords containing shell, SQL, whitespace, and
  environment-file metacharacters are handled without interpolation.

## v3.0.3 (build 3) — 2026-08-20

Security hotfix for API authentication and account authorization.

### Security
- Placeholder and empty API tokens are rejected across all token-authenticated
  endpoints. API-created accounts now receive cryptographically random tokens,
  and upgrade rotates invalid tokens on enabled accounts.
- Cloud session access now uses uniform authentication failures, rejects
  suspended accounts, rate-limits failed attempts, rotates the session key, and
  prevents credentials from being forwarded in referrer headers.
- API-created site owners and user-management flows now evaluate the effective
  ACL configuration, preventing non-administrators from assigning an
  administrator-level custom ACL. Existing custom ACL records are synchronized
  during upgrade.
- Debug logging for website-creation API calls no longer records request
  payloads containing account credentials.

## v3.0.2 (build 2) — 2026-08-18

Adds Hermes Agent as a one-click Docker application and consolidates the fixes
that landed on the `v3.0.1` branch after its initial build, which were never
given their own changelog entry.

### Applications
- Hermes Agent can now be deployed from Docker Sites the same way as n8n: pick
  the domain, the resources and the dashboard login, and the panel builds the
  container, the reverse proxy and the SSL-terminated dashboard. The agent keeps
  its state in its own data volume and needs no database container, and its
  dashboard is reachable only through the domain, never on a public port. The
  model provider API key is added from inside the dashboard, so no credential
  for it is stored by the panel.
- The application list, the resources shown for each application, and the
  application recorded against a Docker site are now driven by one definition,
  so every site is recorded as the application it actually runs. Previously
  every Docker site was recorded as WordPress.

### Fixes
- Git repositories whose name contains a dot, such as `repo.ltd`, can be
  attached again instead of being rejected as invalid input (#1716).
- The Email Marketing page loads its application script, so the page renders
  its lists instead of staying empty (#1707).
- Logging out of phpMyAdmin now ends the session and returns to the panel
  instead of leaving a blank page with the session still open (#1680).
- Corrected a "Pleas wait" typo on the manage git page (#1752).
- The Docker site form starts with valid owner, application and resource
  values, and the selected entry in each dropdown is no longer clipped.

### Consolidated from the v3.0.1 branch
- Ubuntu 26 installer detection completed, and login sessions persist correctly
  with tightened secret access.
- Scheduled local backups validate their destination and apply retention;
  backups of sites without DNS or mail records complete.
- Downloads staged for the file manager use a private directory owned by the
  service account instead of loosening permissions on the panel home (#1894).
- Local database credentials are repaired during upgrade, and a failed upgrade
  reports partial state instead of claiming the old build is still running
  (#1891).
- Webmail handles unknown MIME charsets, and webmail content and SSH password
  changes are hardened.
- WordPress installation fails safely, remote transfer error responses are
  handled, self-hosted git deployment is restored, and Imunify installation and
  panel integration are fixed.
- Web Terminal keeps working after upgrades and runtime rebuilds, honours a
  custom SSH port, and requires a one-time authorization.
- Docker environment variable rows are indexed correctly, ACME logging exposure
  is reduced, and the dashboard no longer renders a raw uptime placeholder.

## v3.0.0 (build 0) — 2026-08-09

### Platform support
- Added Ubuntu 26.04 installation and upgrade support with a Python 3.12 panel
  runtime, distribution MariaDB packages, available mail-scanning packages,
  reliable DNS handoff, and compatible Memcached fallback behavior.
- Package operations now wait for package-manager locks, DNS readiness is
  verified before downloads, and Ubuntu 26 installer sessions remain available
  while long-running setup steps complete.

### Backup and restore
- Backup archives are accepted only after they are complete, stable, and valid.
- Version 3 backups use the modern multi-user database metadata restore path;
  all established legacy format boundaries remain supported.
- Version comparisons no longer treat dotted releases as decimal numbers.
- Restores preserve whether the original website had an automatic mail child
  domain instead of always creating one.
- Incremental backups exclude per-site logs and retain the correct Restic
  snapshot identifier even when the backup command ends with a warning.
- V2 local backups use their on-disk Rustic repository directly and remain
  available without a configured Rclone remote.
- V2 database restores use the valid MySQL defaults-file option and report
  failed database or file imports instead of returning false success.
- Full site archives omit local incremental repository directories to prevent
  nested backup growth.

### Security and reliability
- Backup restores reject archive path traversal, escaping links, and special
  filesystem entries before extracting any content.
- V2 backup diagnostics no longer record repository tokens or database
  passwords.
- Child-domain deletion now invokes certificate cleanup correctly and removes
  the dedicated certificate and ACME state directories.
- Hardened Web Terminal authentication and secret-file permissions.
- Blocked sensitive application files through generated website
  configurations and tightened certificate-file handling.
- Restored domain-alias management, free WordPress installation navigation,
  Ubuntu Pure-FTPd reset behavior, PHP 8.5 parsing, and DNS SOA serial updates.

### Release versioning
- Consolidated runtime, API, installer, upgrade, backup, and CLI version values
  into one source for v3.0.0.
- Installer and upgrade scripts now parse version metadata without fixed byte
  offsets and support multi-digit build numbers.
- Fresh installations write the machine-readable JSON format expected by the
  CyberPanel CLI.
- Upgrades now synchronize the database-backed version returned by the API.

## v2.4.9 (build 9) — 2026-07-23

A maintenance release: a broad batch of security, SSL, backup/restore and
upgrade-reliability fixes, plus the updated CyberPanel-OLS stack. Most items
below were already shipped to the `v2.4.8` branch and are consolidated here.

### Security
- **Backup IDOR:** `cancelBackupCreation` performed no ownership check, letting
  any authenticated user kill, delete and corrupt another tenant's backups as
  root; the incremental-backup endpoints (`deleteBackup` / `fetchRestorePoints`
  / `restorePoint`) checked one field but acted on an unscoped id, allowing
  cross-tenant read/delete/restore. Both are now ownership-scoped (#1829, #1828).
- Hardened command/cron handling, confined `tuneSettings` `phpPath` to the
  owned pool file, and rotate the 2FA secret on disable.
- Fixed command injection, SQLi, path traversal, privilege-escalation and
  crypto weaknesses across several endpoints.
- Added authentication to previously-unauthenticated git-webhook, AWS-backup
  and AI-Scanner file-access endpoints (#1806).
- Generate a strong SnappyMail admin password on install.
- Installed `fullchain.pem` files with trailing binary data no longer break
  SSL status display or block self-repair (#1847).

### SSL
- **Renewals now actually apply:** the renewed certificate is copied into
  `/etc/letsencrypt/live/<domain>` and LiteSpeed is reloaded, and acme.sh's own
  cron is registered with `--ecc`/`--reloadcmd` so auto-renewals self-apply —
  fixes sites silently stuck on the old (expiring) certificate (#1676).
- Manual "Issue SSL" forces a reissue instead of silently no-opping (#1814).

### Backups & restore
- **Restore ownership:** restored/migrated files are reliably re-owned by the
  domain user, fixing WordPress asking for FTP credentials after a restore
  (a `chown` glob was passed literally under `shell=False` and never matched)
  (#1735).
- A website backup now fails loudly instead of silently producing an archive
  with no SQL when a database dump fails (#1823).

### Domain aliases
- Alias creation, listing, SSL issuance and delete fixed end-to-end: the alias
  DB row is persisted regardless of SSL outcome, the list renders and its
  buttons call the right handlers, and orphaned aliases can be cleaned up
  (#1738).

### Upgrade & install
- The upgrade script no longer false-flags healthy installs as corrupt (a
  non-existent `manage` directory in the integrity check) and triggers a
  destructive recovery re-clone (#1720).
- Upgrade scripts validate downloads before executing them, with clear errors
  and retries when GitHub returns HTTP 429 (#1835).
- PHP 8.5 no longer raises `UnboundLocalError` on the subdomain list; version
  mapping is future-proofed (#1726).
- OWASP CRS install uses the canonical GitHub tag-archive URL (#1715).

### Other fixes
- Apache 503 after upgrade when mod_ssl re-added `Listen 443` while LiteSpeed
  owns the port.
- Remote transfer regression (status stuck on "Just started.."; silently
  dropped sends).
- `secMiddleware` no longer blocks valid webmail content (#1813).
- Re-linked Modify Website and owner transfer in the new UI (#1816); restored
  Delete/Suspend website and Delete database actions (#1800).
- Repaired the dashboard for non-admin users (#1808) and dark mode across the
  panel (#1804).
- Blank password field no longer wipes a user's password on edit (#1811).

### CyberPanel-OLS stack update (core 2.5.1 / module 2.7.5 / mod_security 2.5.1)
- Upgraded the custom OpenLiteSpeed stack shipped by `upgrade.py`:
  OpenLiteSpeed core **2.5.1**, `cyberpanel_ols.so` **2.7.5**,
  `mod_security.so` **2.5.1**.
- **Fixes the 4xx segfault / Cloudflare 520 storm**: module versions
  2.7.0–2.7.3 crashed the OLS worker on every 4xx generated for a request
  whose `Host` matched no vhost (bot probes), causing random 520s across all
  sites. Core 2.5.1 additionally hardens OLS itself
  (`HttpReq::getDocRoot` NULL-vhost check) so no module can trigger this
  crash class again. Root cause and release notes live in the
  `cyberpanel_ols` repo (`BUGREPORT_cyberpanel_ols_4xx_segfault.md`,
  `RELEASE_v2.7.4.md`, `RELEASE_v2.7.5.md`,
  `docs/FIELD_RECOVERY_AND_ROLLOUT.md`).
- All artifacts are now verified against pinned SHA256 checksums before
  install; a mismatch aborts and keeps/restores the previous binaries via the
  timestamped backup + rollback path. Rollback now also restores the module
  and mod_security binaries, not just the core.
- Binary installation now does a **full lsws stop/start** around the swap
  (never a graceful restart) and removes the target before copying.
- Ubuntu < 22.04 (e.g. 20.04, glibc 2.31) now skips the custom overlay
  entirely — the `ubuntu` artifact needs GLIBC ≥ 2.34 (ticket #OXHTOK7AH).
- At the time of this release, AlmaLinux/Rocky/RHEL 10 selected the `rhel9`
  artifact. CyberPanel 3.0.4 supersedes this with a native EL10 ABI set.

**Support notes:**
- Servers where support removed the `module cyberpanel_ols { }` block from
  `httpd_config.conf` as the emergency 520 mitigation: **restore the block
  (`ls_enabled 1`) after this upgrade lands** — full procedure in
  `docs/FIELD_RECOVERY_AND_ROLLOUT.md` §4 (cyberpanel_ols repo).
- `ls_enabled 0` + a FULL restart is now a safe kill-switch, but **only with
  module ≥ 2.7.5**. On 2.7.0–2.7.3 it does not stop the crash — upgrade,
  don't toggle.
- Never reinstall module 2.7.0/2.7.1/2.7.2/2.7.3 (bad-build sha256 list in
  the bug report §6).
- The previous (2.4.4) artifacts remain published for rollback.

## v2.4.8 (build 8) — 2026-05-30

A panel-wide UI/UX overhaul focused on making CyberPanel easier to use, calmer
to look at, and faster — plus integrated development services. See
`docs/UI-Guide.md` for a full walkthrough.

### Navigation & information architecture
- Replaced the deep, nested sidebar with a short, **flat, object-based
  navigation** grouped into Hosting / Account / Administration / Help — no more
  accordions.
- Added category **hub pages** (Email, Databases & FTP, Backups, Users & Plans,
  Server, Security, Settings): each area's tools shown as a scannable grid of
  labelled, permission-aware tiles.
- Added a global **command palette** (`Ctrl/⌘-K`) that searches every page and
  common action, including a searchable "Build services" group.
- New per-site **Site Workspace** (`/websites/<domain>/workspace`) gathering
  files, SSL, DNS, email, databases, backups and advanced tools for one domain.

### Dashboard
- Action-first dashboard: quick actions and a getting-started checklist for new
  installs, with the health metrics and activity board retained.

### Site management page
- Reorganized the long single-scroll site page into **tabs** (Overview /
  Domains / Logs / Config / Files / Apps); hero and quick actions stay pinned.
  Degrades gracefully (all sections remain visible if scripting is unavailable).

### Visual design
- Neutralized the palette (calmer neutrals in light, neutral slate in dark),
  flattened the sidebar, softened shadows and spacing, and set comfortable
  typography.
- Added a single global **theme harmonizer** that re-skins every internal page
  (the many pages carrying their own embedded styles) to the design tokens —
  consistent and correct in both light and dark mode.

### Performance
- Preconnect to third-party origins; deferred Chart.js, QRious and the
  per-module script bundle so they no longer block first paint and download in
  parallel.
- Lightweight shell pages (dashboard, hubs, build services, site workspace) skip
  the large per-module script bundle entirely.
- Per-page code-splitting: single-controller pages load only their own module's
  JS (statically verified safe).
- Cached the non-admin dashboard disk-usage computation, which previously ran a
  `du` subprocess per website on every poll.

### Development services
- Integrated a prominent but tasteful **Build Services** area (sidebar entry,
  dashboard card, empty-state prompts, and an in-panel landing page) linking to
  the development services on cyberpanel.net, with per-service deep links and
  UTM tracking.
- Advertised the managed **Email Delivery** service via a banner on the Email
  hub and a header notification.

### Documentation
- Added `docs/UI-Guide.md` documenting the new interface for administrators,
  resellers and website owners.

## v2.4.7 (build 7) — 2026-05-19

### Dashboard UI/UX overhaul
- Extracted the large inline shell/dashboard CSS into cached static
  stylesheets (`cyberpanel-ui.css`, `dashboard.css`) and fixed
  cache-busting to track the real application version.
- Self-hosted the panel logo (no more third-party hot-link).
- Completed the dark theme so cards, tables, modals, pagination and the
  activity board switch correctly — not just the shell.
- Added usage-threshold colors (green/amber/red) to CPU/RAM/Disk bars,
  loading skeletons, and an error/retry state for system metrics.
- Replaced the fake "demo data" shown while SSH logins load with a
  proper skeleton.

### Navigation & layout
- Replaced the three stacked promo banners with a single header
  notification center (bell + dropdown, per-item dismiss, "dismiss
  all"); removed the layout shift they caused.
- Added a sidebar quick-filter search and a breadcrumb / page-context
  strip.
- Decluttered the shell: flat sidebar items, quiet section labels,
  trimmed header; neutralized the palette and lightened chrome for a
  cleaner look.
- Insight cards are now real links to their list pages.

### Accessibility & i18n
- Semantic landmarks, visible focus styles, ARIA tablist, skip link,
  reduced-motion support, SSH-activity modal focus trap + Esc-to-close.
- Full translation pass over the dashboard strings.

### Performance
- Deferred all external scripts (Angular bootstrap order preserved) to
  cut render-blocking on every page.

### Other
- Standardized UI feedback helpers (`cpToast`, `cpBusy`).
- Responsive dashboard tables on small screens.
- Continued API authorization and security hardening.
