# Upgrading an installation that already uses CSF

The default upgrader stops when `/etc/csf` exists. The explicit `--preserve-csf`
option keeps the installed CSF firewall instead of migrating it to another
firewall. It does not install, update, repair, or uninstall CSF.

Use the current official upgrader and a release that supports preservation:

```sh
bash <(curl -fsSL https://raw.githubusercontent.com/usmannasir/cyberpanel/stable/cyberpanel_upgrade.sh) --preserve-csf --branch 3.0.8
```

The ordinary one-line upgrade command takes the option too, at its end:

```sh
sh <(curl https://raw.githubusercontent.com/usmannasir/cyberpanel/stable/preUpgrade.sh || wget -O - https://raw.githubusercontent.com/usmannasir/cyberpanel/stable/preUpgrade.sh) --preserve-csf
```

Until the fix of 6 December 2026 that command dropped the option and stopped
with the notice that asks for it.

Keep an independent console available and confirm existing SSH and panel access
before upgrading. Use this mode when CSF is the sole active firewall manager.
Active firewalld, UFW, or Imunify360 causes the preflight to stop. UFW counts
as active when it is installed and its configuration says `ENABLED=yes`: the
unit of a UFW that was removed (CyberPanel's installer removes it on Ubuntu) or
switched off still reads "active" until the next restart of the server, and
until the fix of 6 December 2026 that alone stopped the preflight.

Before package, service, or source changes, the upgrader writes a root-only
recovery directory under `/root/cyberpanel-csf-preserve.*`. It contains the CSF
configuration and executable files, systemd unit files, registered panel plugin,
firewall rules, and a manifest of contents, permissions, ownership, activation,
and service state. The directory is retained after success or failure.

The mode skips blanket operating-system package upgrades, automatic Imunify
firewall repair, and automatic Sieve firewall-rule additions. Existing firewall
ports and access policy remain the administrator's responsibility. Normal
CyberPanel dependency and source updates still run. Registered CSF plugin source,
activation, and permissions are carried into the new source tree.

Verification runs before the Python upgrade and after the wrapper finishes.
Packet counters and expiring-rule countdowns are ignored; actual policy changes
are not.

What LFD does by itself while the upgrade runs is not a policy change and is
left out of the comparison: the addresses it blocks and unblocks in CSF's deny
chains (`DENYIN`, `DENYOUT`) and deny sets (`chain_DENY`), and its own lines in
`csf.deny` (those marked `# lfd:`). A server on the internet gets such a block
every few minutes, and until the fix of 6 December 2026 one of them during the
upgrade stopped it with "Firewall policy changed during the upgrade". The same
fix leaves out who owns the plugin's list entry
(`/home/cyberpanel/plugins/configservercsf`), which the panel's hourly job hands
to the `cyberpanel` user.

If an administrator or another process changes anything else during the upgrade
(a rule, a chain, a set definition, a CSF setting, a `csf.deny` entry that LFD
did not write), verification reports a difference and the command fails. So does
a list that CSF refreshes on a timer when it refreshes during the upgrade: block
lists (`csf.blocklists`), country lists, dynamic DNS and global lists, all of
which are off unless the administrator turned them on.
Do not assume that a reported difference is an upgrade defect or overwrite new
security blocks automatically. Review the retained snapshots from the console.

The updater never automatically restores a firewall snapshot: doing so could
remove a new security block or replace a concurrent administrator change. The
source swap retains the previous installation and automatically rolls it back
if activation fails. Retained file archives and rule snapshots support reviewed
manual recovery; they are not a transaction covering package or database changes.

The panel and cloud upgrade buttons continue to refuse CSF installations because
they cannot provide this explicit preflight and recovery workflow. Do not bypass
their guards or remove `/etc/csf` to make an upgrade proceed.

## Verified scope

Acceptance used Ubuntu 22.04.5 **x86_64** in an isolated KVM guest with the
Aetherinox `csf-firewall` **15.10** release and CyberPanel 3.0.8. Two complete
shell upgrades passed with active CSF/LFD, retained configuration and rule
snapshots, fresh SSH connections, and a responding panel. The native CSF form
saved a real configuration change; a submission without CSRF was rejected
without changing the configuration. Injected source-activation failure restored
the original source tree. Real ipset/nft expiration counters and configured
policy-timeout changes were checked separately.

The final additional link-coverage preflight was exercised on that running
installation after the complete upgrade tests. Custom links outside the captured
recovery paths are refused. This prevents a link-only archive from being mistaken
for a backup of its target.

On 6 December 2026 the fixes named above were checked with CSF 15.10 installed
by the panel's own "Install CSF" (which adds the two certificate links in
`/etc/csf/ui` and the plugin's list entry), on Singapore KVM guests, **x86_64**:

- AlmaLinux 8.10, CyberPanel 3.0.7: the released upgrader stopped at the
  certificate links; with the fixes the one-line command with `--preserve-csf`
  finished with exit 0 and every step completed.
- Ubuntu 22.04.5, CyberPanel 3.0.22 (not restarted since it was installed): the
  released check stopped at `ufw.service`; with the fixes the same command
  finished with exit 0 and every step completed.

During each of the two upgrades LFD blocked an address after ten failed SSH
sign-ins (twice on AlmaLinux) and the panel's hourly job gave the plugin's list
entry to the `cyberpanel` user. Afterwards the three test websites, the mail
and panel services, CSF's files, LFD, the firewall rules other than LFD's own
blocks, and the CSF page in the panel were as before. On both servers a rule
added by hand, an address denied by hand, a changed CSF setting and a changed
mode of the list entry were each still reported. Not checked: an LFD block
expiring during an upgrade on a real server (unit tests only), CSF installed
any other way on these two systems, other systems, and lists that CSF
refreshes on a timer.

The issue reporter's Ubuntu 22.04 **arm64** system was not tested. This acceptance
does not establish compatibility with that server, other operating systems, or
other CSF fork versions.

The [CSF interface adapter](../support_docs/csf-plugin-adapter.md) retains
administrator and CSRF checks without copying the fork's core input-filter
bypass. State-changing GET actions require confirmation. Advanced vendor AJAX
navigation outside the inspected display actions may require direct navigation;
the adapter does not silently permit those actions on GET.
