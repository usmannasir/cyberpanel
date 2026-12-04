# CyberPanel v3.0.22 (build 22) — Django 5.2 LTS

_Released 2026-12-04._

The panel runs on Django 5.2.20 LTS where its Python is 3.10 or newer
(Ubuntu 22.04, 24.04, 26.04, AlmaLinux 10) and on Django 4.2.30 on AlmaLinux 9.
Upgrades stop before any change when the database server is too old for
Django 5.2 (MariaDB before 10.5, MySQL before 8.0.11), and they leave one copy
of each Python package in the panel. The changes are listed in CHANGELOG.md.

## Release gates

- On Ubuntu 22.04, 24.04 and 26.04 and AlmaLinux 8, 9 and 10, each on a
  fresh server: a fresh install of the release; upgrades from public 3.0.21
  by the upgrade command and from Version Management, with a website, a
  database, a mailbox, an FTP account, a DNS record with non-ASCII text and a
  reseller created beforehand and checked afterwards; the same upgrades from
  servers whose panel already held two copies of Django; a failed package
  reinstall, after which the page's launcher puts the previous installation
  back; a return to 3.0.21 with its own upgrade command.
- Against MariaDB 10.4: the upgrade command, the page and automatic updates
  stop with exit 69 and change nothing.
- The whole test collection on each of those systems against the published
  3.0.21 tree; no test fails that passed there.
- Browser checks of the panel's main pages after each upgrade.

## Publish checklist

1. Publish the tested candidate as v3.0.22 and merge the same commits into
   stable (equal tree).
2. Verify the release refs against the exact release commit.
3. Move the version pointer to build 22, clear both caches and compare bytes.
4. Run the public delivery gate, then sign the release file.
