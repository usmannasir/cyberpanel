"""Preservation policy tests; all filesystem paths and commands are isolated."""
import importlib.util
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

MODULE = Path(__file__).resolve().parents[1] / 'cyberpanel_firewall_migration.py'
spec = importlib.util.spec_from_file_location('csf_preservation', MODULE)
csf = importlib.util.module_from_spec(spec)
spec.loader.exec_module(csf)


class PreservationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.root.chmod(0o700)
        self.config = self.root / 'csf.conf'
        self.config.write_text('TCP_IN = "22,8090"\n')
        self.files = {str(self.config): csf._tree((str(self.config),))[str(self.config)]}
        self.services = {'csf.service': 'ActiveState=active', 'lfd.service': 'ActiveState=active'}
        self.rules = {'ipv4': '*filter\n:INPUT DROP [1:80]\n-A INPUT -p tcp --dport 22 -j ACCEPT\nCOMMIT\n'}
        self.manifest = {'version': 1, 'roots': [str(self.config)], 'files': self.files,
                         'services': self.services, 'plugin': None,
                         'rules': {'ipv4': csf.hashlib.sha256(csf._normalized_rules(self.rules['ipv4']).encode()).hexdigest()}}
        self.path = self.root / 'manifest.json'
        self.path.write_text(json.dumps(self.manifest))
        self.path.chmod(0o600)
        for name, value in (('_service_state', self.services), ('_plugin_state', None), ('_rules', self.rules)):
            mock = patch.object(csf, name, return_value=value)
            mock.start()
            self.addCleanup(mock.stop)

    def test_unchanged_snapshot_verifies(self):
        self.assertTrue(csf.verify(str(self.root)))

    def test_config_change_is_detected(self):
        self.config.write_text('TCP_IN = "1"')
        with self.assertRaisesRegex(RuntimeError, 'configuration'):
            csf.verify(str(self.root))

    def test_mode_change_is_detected(self):
        self.config.chmod(0o600)
        with self.assertRaisesRegex(RuntimeError, 'configuration'):
            csf.verify(str(self.root))

    def test_deleted_config_is_detected(self):
        self.config.unlink()
        with self.assertRaisesRegex(RuntimeError, 'configuration'):
            csf.verify(str(self.root))

    def test_policy_change_is_detected(self):
        self.rules['ipv4'] += '-A INPUT -j ACCEPT\n'
        with self.assertRaisesRegex(RuntimeError, 'policy'):
            csf.verify(str(self.root))

    def test_counters_do_not_fail_verification(self):
        self.rules['ipv4'] = self.rules['ipv4'].replace('[1:80]', '[900:99000]')
        self.assertTrue(csf.verify(str(self.root)))

    def test_configured_timeouts_are_not_ignored(self):
        self.assertNotEqual(csf._normalized_rules('create qa hash:ip timeout 60'),
                            csf._normalized_rules('create qa hash:ip timeout 90'))
        self.assertNotEqual(csf._normalized_rules('timeout 60s'),
                            csf._normalized_rules('timeout 90s'))

    def test_member_countdowns_are_normalized(self):
        self.assertEqual(csf._normalized_rules('add qa 198.51.100.1 timeout 59'),
                         csf._normalized_rules('add qa 198.51.100.1 timeout 57'))
        self.assertEqual(csf._normalized_rules('expires 59s12ms'),
                         csf._normalized_rules('expires 57s98ms'))

    # One block by LFD, as recorded on AlmaLinux 8 with CSF 15.10 on 6 Dec 2026: ten failed SSH
    # sign-ins from 74.81.48.14, "*Blocked in csf* for 1800 secs [LF_SSHD]".
    IPV4 = ('*filter\n:INPUT DROP [0:0]\n:DENYIN - [0:0]\n:DENYOUT - [0:0]\n'
            '-A INPUT -p tcp --dport 22 -j ACCEPT\n'
            '-A DENYIN -m set --match-set chain_DENY src -j DROP\n%s'
            '-A DENYOUT -m set --match-set chain_DENY dst -j LOGDROPOUT\n%sCOMMIT\n')
    NFT = ('table ip filter {\n\tchain DENYIN {\n\t\txt match "set" counter packets 0 bytes 0 drop\n%s\t}\n\n'
           '\tchain DENYOUT {\n%s\t}\n\n\tchain LOCALINPUT {\n%s\t\tiifname != "lo" counter packets 0 bytes 0 jump DENYIN\n\t}\n}\n')

    def test_a_block_that_lfd_adds_or_drops_is_not_a_policy_change(self):
        quiet = csf._normalized_rules(self.IPV4 % ('', ''))
        self.assertEqual(quiet, csf._normalized_rules(self.IPV4 % (
            '-A DENYIN -s 74.81.48.14/32 ! -i lo -j DROP\n', '-A DENYOUT -d 74.81.48.14/32 ! -o lo -j LOGDROPOUT\n')))
        self.assertEqual(quiet, csf._normalized_rules(self.IPV4 % (
            '-A DENYIN -s 2001:db8::7/128 ! -i lo -p tcp -m tcp --dport 22 -j DROP\n', '')))
        nft = csf._normalized_rules(self.NFT % ('', '', ''))
        self.assertEqual(nft, csf._normalized_rules(self.NFT % (
            '\t\tiifname != "lo" ip saddr 74.81.48.14 counter packets 3 bytes 180 drop\n',
            '\t\toifname != "lo" ip daddr 74.81.48.14 counter packets 0 bytes 0 jump LOGDROPOUT\n', '')))
        sets = 'create chain_DENY hash:net family inet hashsize 1024 maxelem 65536\n%s'
        self.assertEqual(csf._normalized_rules(sets % ''),
                         csf._normalized_rules(sets % 'add chain_DENY 74.81.48.14\nadd chain_6_DENY 2001:db8::7\n'))

    def test_everything_else_in_the_firewall_is_still_compared(self):
        quiet = csf._normalized_rules(self.IPV4 % ('', ''))
        for name, changed in (
                ('the deny chain no longer consults the deny set',
                 (self.IPV4 % ('', '')).replace('-A DENYIN -m set --match-set chain_DENY src -j DROP\n', '')),
                ('an address accepted in the deny chain\'s place', self.IPV4 % ('', '-A INPUT -s 74.81.48.14/32 -j ACCEPT\n')),
                ('an address allowed', self.IPV4 % ('-A ALLOWIN -s 74.81.48.14/32 ! -i lo -j ACCEPT\n', '')),
                ('the deny chain flushed and removed', (self.IPV4 % ('', '')).replace(':DENYIN - [0:0]\n', '')),
                ('a rule of the deny chain that names no address', self.IPV4 % ('-A DENYIN -j ACCEPT\n', ''))):
            with self.subTest(name):
                self.assertNotEqual(quiet, csf._normalized_rules(changed))
        nft = csf._normalized_rules(self.NFT % ('', '', ''))
        self.assertNotEqual(nft, csf._normalized_rules(self.NFT % (
            '', '', '\t\tiifname != "lo" ip saddr 74.81.48.14 counter packets 0 bytes 0 accept\n')))
        sets = 'create chain_DENY hash:net family inet hashsize 1024 maxelem 65536\n%s'
        self.assertNotEqual(csf._normalized_rules(sets % ''), csf._normalized_rules(sets % 'add chain_ALLOW 74.81.48.14\n'))
        self.assertNotEqual(csf._normalized_rules(sets % ''),
                            csf._normalized_rules((sets % '').replace('maxelem 65536', 'maxelem 10')))

    def test_a_block_by_lfd_passes_verification_and_a_removed_port_rule_does_not(self):
        self.rules['ipv4'] = self.IPV4 % ('', '')
        self.manifest['rules'] = {'ipv4': csf.hashlib.sha256(csf._normalized_rules(self.rules['ipv4']).encode()).hexdigest()}
        self.path.write_text(json.dumps(self.manifest))
        self.rules['ipv4'] = self.IPV4 % ('-A DENYIN -s 74.81.48.14/32 ! -i lo -j DROP\n',
                                          '-A DENYOUT -d 74.81.48.14/32 ! -o lo -j LOGDROPOUT\n')
        self.assertTrue(csf.verify(str(self.root)))
        self.rules['ipv4'] = self.rules['ipv4'].replace('-A INPUT -p tcp --dport 22 -j ACCEPT\n', '')
        with self.assertRaisesRegex(RuntimeError, 'policy'):
            csf.verify(str(self.root))

    def deny_list(self, content):
        """The sha256 recorded for a file with this content when it is CSF's deny list, and when it is any other file."""
        listed = self.root / 'csf.deny'
        listed.write_bytes(content)
        with patch.object(csf, 'DENY_LIST', str(listed)):
            as_deny_list = csf._tree((str(listed),))[str(listed)]['sha256']
        return as_deny_list, csf._tree((str(listed),))[str(listed)]['sha256']

    def test_lines_that_lfd_writes_to_the_deny_list_are_not_a_configuration_change(self):
        header = b'# Note: place a comment after an address\n198.51.100.9 # Manually denied: 198.51.100.9 (-) - Sat Dec  5 10:00:00 2026\n'
        blocked = (b'74.81.48.14 # lfd: (sshd) Failed SSH login from 74.81.48.14 (SG/Singapore/-): '
                   b'5 in the last 3600 secs - Sun Dec  6 08:55:15 2026\n')
        before, plain_before = self.deny_list(header)
        after, plain_after = self.deny_list(header + blocked)
        self.assertEqual(before, after)
        self.assertNotEqual(plain_before, plain_after)  # only csf.deny itself is read this way
        # An entry that LFD did not write is a change, added or removed.
        self.assertNotEqual(before, self.deny_list(header + b'203.0.113.4 # Manually denied\n')[0])
        self.assertNotEqual(before, self.deny_list(header.split(b'\n', 1)[0] + b'\n')[0])

    def test_csf_writing_the_deny_list_again_without_trailing_blanks_is_not_a_change(self):
        # CSF 15.10 ships csf.deny with blanks at the ends of its comment lines and drops them the first
        # time an entry leaves the file (recorded on AlmaLinux 8, 6 Dec 2026).
        shipped = b'# The following IP addresses will be blocked   \n#   \n# see readme.txt.  \n198.51.100.9 # kept\n'
        written_again = b'# The following IP addresses will be blocked\n#\n# see readme.txt.\n198.51.100.9 # kept\n'
        self.assertEqual(self.deny_list(shipped)[0], self.deny_list(written_again)[0])
        self.assertNotEqual(self.deny_list(shipped)[1], self.deny_list(written_again)[1])
        self.assertNotEqual(self.deny_list(shipped)[0], self.deny_list(written_again.replace(b'198.51.100.9', b'198.51.100.8'))[0])

    def registered(self):
        """The snapshot also holds the panel's list entry for the plugin, as "Install CSF" leaves it."""
        entry = self.root / 'configservercsf'
        entry.write_bytes(b'')
        entry.chmod(0o600)
        mock = patch.object(csf, 'REGISTRY', str(entry))
        mock.start()
        self.addCleanup(mock.stop)
        self.manifest['roots'].append(str(entry))
        self.manifest['files'].update(csf._tree((str(entry),)))
        self.path.write_text(json.dumps(self.manifest))
        return entry

    def owned_by(self, path, uid, gid):
        """lstat as it answers once that path has been given to that user."""
        real = os.lstat

        def lstat(name, *args, **kwargs):
            info = real(name, *args, **kwargs)
            if str(name) != str(path):
                return info
            return os.stat_result(tuple(info[:4]) + (uid, gid) + tuple(info[6:10]))
        return patch.object(csf.os, 'lstat', lstat)

    def test_the_panel_giving_its_plugin_entry_to_its_own_user_is_not_a_csf_change(self):
        # Recorded on AlmaLinux 8, 6 Dec 2026: the entry was root's when the snapshot was taken, and the
        # panel's hourly job (chown -R cyberpanel:cyberpanel /home/cyberpanel) ran during the upgrade.
        entry = self.registered()
        with self.owned_by(entry, 1001, 1001):
            self.assertTrue(csf.verify(str(self.root)))
        # A CSF file that changes hands is a change.
        with self.owned_by(self.config, 1001, 1001), self.assertRaisesRegex(RuntimeError, 'configuration'):
            csf.verify(str(self.root))

    def test_the_plugin_entry_itself_is_still_compared(self):
        entry = self.registered()
        self.assertTrue(csf.verify(str(self.root)))
        for change in (lambda: entry.chmod(0o666), lambda: (entry.chmod(0o600), entry.write_text('x')), entry.unlink):
            change()
            with self.assertRaisesRegex(RuntimeError, 'configuration'):
                csf.verify(str(self.root))

    def firewall_units(self, **active):
        """systemctl is-active as it answers for the three other firewalls; ufw's files are under the test folder."""
        def run(command, allowed=(0,)):
            self.assertEqual(['systemctl', 'is-active'], command[:2])
            return 'active' if active.get(command[2].split('.')[0]) else 'inactive'
        self.ufw_conf = self.root / 'ufw.conf'
        self.ufw_binary = self.root / 'ufw'
        for mock in (patch.object(csf, '_run', run), patch.object(csf, 'UFW_CONF', str(self.ufw_conf)),
                     patch.object(csf, 'UFW_BINARY', str(self.ufw_binary)),
                     patch.object(csf.shutil, 'which', return_value=None)):
            mock.start()
            self.addCleanup(mock.stop)

    def test_a_removed_ufw_whose_unit_still_reads_active_is_not_a_competing_firewall(self):
        # Ubuntu 22.04, 6 Dec 2026: CyberPanel's installer had removed the ufw package; until the next boot
        # ufw.service stayed "active (exited)", masked, with ENABLED=no left in its configuration.
        self.firewall_units(ufw=True)
        self.ufw_conf.write_text('# /etc/ufw/ufw.conf\nENABLED=no\nLOGLEVEL=low\n')
        self.assertIsNone(csf._competing_firewall())
        self.ufw_conf.write_text('ENABLED=yes\n')  # what a removed package can leave behind
        self.assertIsNone(csf._competing_firewall())
        self.ufw_conf.unlink()
        self.assertIsNone(csf._competing_firewall())

    def test_an_installed_ufw_that_is_switched_off_is_not_a_competing_firewall(self):
        self.firewall_units(ufw=True)
        self.ufw_binary.write_text('')
        self.ufw_conf.write_text('ENABLED=no\n')
        self.assertIsNone(csf._competing_firewall())

    def test_a_ufw_that_is_switched_on_is_still_a_competing_firewall(self):
        self.firewall_units(ufw=True)
        self.ufw_binary.write_text('')
        for text in ('ENABLED=yes\n', '# set by ufw\n ENABLED = "yes" \n', 'enabled=YES\n'):
            self.ufw_conf.write_text(text)
            with self.subTest(text=text):
                self.assertEqual('ufw.service', csf._competing_firewall())
        self.ufw_conf.unlink()  # installed and nothing says it is off
        self.assertEqual('ufw.service', csf._competing_firewall())

    def test_the_other_firewalls_are_judged_by_their_units_as_before(self):
        for unit in ('firewalld', 'imunify360'):
            self.firewall_units(**{unit: True})
            with self.subTest(unit=unit):
                self.assertEqual(unit + '.service', csf._competing_firewall())
        self.firewall_units()
        self.assertIsNone(csf._competing_firewall())

    def test_service_change_is_detected(self):
        self.services['lfd.service'] = 'ActiveState=inactive'
        with self.assertRaisesRegex(RuntimeError, 'service state'):
            csf.verify(str(self.root))

    def test_plugin_change_is_detected(self):
        with patch.object(csf, '_plugin_state', return_value={'files': {}, 'activation': {}}):
            with self.assertRaisesRegex(RuntimeError, 'integration'):
                csf.verify(str(self.root))

    def test_public_state_directory_rejected(self):
        self.root.chmod(0o755)
        with self.assertRaisesRegex(RuntimeError, 'private root-owned'):
            csf.verify(str(self.root))

    def test_public_manifest_rejected(self):
        self.path.chmod(0o644)
        with self.assertRaisesRegex(RuntimeError, 'private root-owned'):
            csf.verify(str(self.root))

    def test_symlink_manifest_rejected(self):
        target = self.root / 'saved'
        self.path.rename(target)
        self.path.symlink_to(target)
        with self.assertRaisesRegex(RuntimeError, 'regular file'):
            csf.verify(str(self.root))

    def test_unexpected_manifest_version_rejected(self):
        self.manifest['version'] = 999
        self.path.write_text(json.dumps(self.manifest))
        with self.assertRaisesRegex(RuntimeError, 'version'):
            csf.verify(str(self.root))

    def test_deleted_csf_marker_does_not_bypass_state_verification(self):
        with patch.dict(os.environ, {csf.STATE_ENV: str(self.root)}), patch.object(csf, 'verify', side_effect=RuntimeError('removed')):
            with self.assertRaises(SystemExit):
                csf.requireCSFMigration()

    def test_missing_manifest_never_bypasses_guard(self):
        self.path.unlink()
        with patch.dict(os.environ, {csf.STATE_ENV: str(self.root)}):
            with self.assertRaises(SystemExit):
                csf.requireCSFMigration()

    def test_internal_link_target_is_covered(self):
        link = self.root / 'covered'
        link.symlink_to(self.config)
        csf._check_link_coverage(csf._tree((str(self.root),)), [str(self.root)])

    def test_external_link_target_is_rejected(self):
        link = self.root / 'external'
        link.symlink_to('/outside-csf-snapshot/config')
        with self.assertRaisesRegex(RuntimeError, 'outside the recovery snapshot'):
            csf._check_link_coverage(csf._tree((str(self.root),)), [str(self.root)])

    def panel_installed(self):
        """The two links CyberPanel's own "Install CSF" leaves in /etc/csf/ui (recorded on AlmaLinux 8, 6 Dec 2026)."""
        return {'/etc/csf/ui/server.crt': {'mode': 0o777, 'uid': 0, 'gid': 0, 'link': '/usr/local/lscp/conf/cert.pem'},
                '/etc/csf/ui/server.key': {'mode': 0o777, 'uid': 0, 'gid': 0, 'link': '/usr/local/lscp/conf/key.pem'}}

    def test_the_panel_certificate_links_of_a_panel_installed_csf_are_accepted(self):
        csf._check_link_coverage(self.panel_installed(), ['/etc/csf'])

    def test_those_paths_linked_anywhere_else_are_still_rejected(self):
        for path, target in (('/etc/csf/ui/server.crt', '/usr/local/lscp/conf/key.pem'),
                             ('/etc/csf/ui/server.key', '/root/.ssh/id_rsa'),
                             ('/etc/csf/ui/server.crt', '../../../usr/local/lscp/conf/cert.pem')):
            files = self.panel_installed()
            files[path]['link'] = target
            with self.subTest(path=path, target=target), \
                    self.assertRaisesRegex(RuntimeError, 'outside the recovery snapshot: ' + path):
                csf._check_link_coverage(files, ['/etc/csf'])

    def test_another_link_to_the_panel_certificate_is_still_rejected(self):
        files = {'/etc/csf/extra.pem': {'mode': 0o777, 'uid': 0, 'gid': 0, 'link': '/usr/local/lscp/conf/cert.pem'}}
        with self.assertRaisesRegex(RuntimeError, 'outside the recovery snapshot: /etc/csf/extra.pem'):
            csf._check_link_coverage(files, ['/etc/csf'])

    def test_the_stop_message_gives_the_whole_command(self):
        self.assertIn('run this in a terminal as root: sh <(curl https://raw.githubusercontent.com/usmannasir/'
                      'cyberpanel/stable/preUpgrade.sh || wget -O - ', csf.CSF_UPGRADE_MESSAGE)
        self.assertTrue(csf.CSF_UPGRADE_MESSAGE.endswith('/preUpgrade.sh) --preserve-csf'))
        root = Path(__file__).resolve().parents[1]
        # The shell prints the same sentence, and the one-line command hands its options to the upgrader.
        self.assertIn(csf.CSF_UPGRADE_MESSAGE, (root / 'cyberpanel_upgrade.sh').read_text())
        self.assertIn('exec /usr/local/cyberpanel_upgrade.sh "$@"\n', (root / 'preUpgrade.sh').read_text())

    def test_linked_root_cannot_claim_its_target_is_backed_up(self):
        link = self.root / 'external-root'
        link.symlink_to('/etc')
        with self.assertRaisesRegex(RuntimeError, 'outside the recovery snapshot'):
            csf._check_link_coverage(csf._tree((str(link),)), [str(link)])

    def test_symlinks_are_recorded_without_following(self):
        link = self.root / 'link'
        link.symlink_to('/unavailable')
        self.assertEqual('/unavailable', csf._tree((str(link),))[str(link)]['link'])


if __name__ == '__main__':
    unittest.main()
