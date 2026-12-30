import os
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from plogical import olsServiceControl as control


@unittest.skipUnless(os.geteuid() == 0, 'requires root-owned policy fixture')
class RecoveredJammyControllerTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        (self.root / 'bin').mkdir()
        (self.root / 'modules').mkdir()
        self.files = ('bin/openlitespeed', 'modules/cyberpanel_ols.so', 'modules/mod_security.so')
        self.hashes = {b'reviewed-controller': control.REVIEWED_JAMMY_CONTROLLER,
                       b'vendor-controller': next(iter(control.CONTROLLER_HASHES)),
                       b'environment': control.ENV_HASH}
        for name, checksum in zip(self.files, control.RECOVERED_JAMMY_BUNDLE):
            content = name.encode()
            self.hashes[content] = checksum
            (self.root / name).write_bytes(content)
        (self.root / 'bin/lswsctrl.open').write_bytes(b'reviewed-controller')
        (self.root / 'bin/lswsctrl').symlink_to('lswsctrl.open')
        (self.root / 'bin/lsws_env').write_bytes(b'environment')
        policy = self.root / control.RECOVERY_POLICY_NAME
        policy.write_bytes(control.RECOVERY_POLICY_BYTES)
        policy.chmod(0o600)
        for name, value in [('jammy_platform', lambda: True),
                            ('digest', lambda path: self.hashes.get(Path(path).read_bytes(), 'unknown'))]:
            patcher = patch.object(control, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def test_recovered_grant_is_explicit_and_needs_no_standalone_recovery_modules(self):
        service = control.OLSService(self.root)
        with self.assertRaisesRegex(RuntimeError, 'controller'):
            service.controller()
        with patch.dict('sys.modules', {'olsStockClassifier': None, 'installBundle': None}):
            service.authorize_recovered_jammy_controller()
            service.controller()
        self.assertEqual(service.unit, 'lshttpd.service')
        with self.assertRaises(RuntimeError):
            control.OLSService(self.root).controller()

    def test_reviewed_controller_grant_requires_the_recovery_policy(self):
        (self.root / control.RECOVERY_POLICY_NAME).unlink()
        with self.assertRaisesRegex(RuntimeError, 'policy'):
            control.OLSService(self.root).authorize_recovered_jammy_controller()

    def test_exact_bundle_os_and_manager_are_required(self):
        for name in self.files:
            path = self.root / name
            original = path.read_bytes()
            path.write_bytes(b'unknown')
            with self.assertRaisesRegex(RuntimeError, 'exact recovered Jammy bundle'):
                control.OLSService(self.root).authorize_recovered_jammy_controller()
            path.write_bytes(original)
        with patch.object(control, 'jammy_platform', return_value=False), self.assertRaises(RuntimeError):
            control.OLSService(self.root).authorize_recovered_jammy_controller()
        with self.assertRaisesRegex(RuntimeError, 'requires lshttpd.service'):
            control.OLSService(self.root, unit='lsws.service').authorize_recovered_jammy_controller()

    def test_grant_rechecks_bundle_environment_and_controller_identity(self):
        for name in (*self.files, 'bin/lsws_env', 'bin/lswsctrl.open'):
            service = control.OLSService(self.root)
            service.authorize_recovered_jammy_controller()
            path = self.root / name
            original = path.read_bytes()
            path.write_bytes(b'changed')
            with self.assertRaises(RuntimeError):
                service.controller()
            path.write_bytes(original)
            if name == 'bin/lswsctrl.open':
                with self.assertRaises(RuntimeError):
                    service.controller()
            else:
                service.controller()

    def test_grant_binds_the_command_symlink_and_not_only_its_old_target(self):
        service = control.OLSService(self.root)
        service.authorize_recovered_jammy_controller()
        replacement = self.root / 'bin/replacement'
        replacement.write_bytes(b'reviewed-controller')
        command = self.root / 'bin/lswsctrl'
        # Keep the granted link allocated. A link deleted and re-created within one
        # filesystem clock tick usually gets the same inode number and ctime back,
        # which no stat() can tell apart (and which names the same verified target).
        command.rename(self.root / 'bin/lswsctrl.granted')
        command.symlink_to('replacement')
        with self.assertRaises(RuntimeError):
            service.controller()
        with self.assertRaisesRegex(RuntimeError, 'command path is not pinned'):
            control.OLSService(self.root).authorize_recovered_jammy_controller()
        command.unlink()
        command.symlink_to('lswsctrl.open')
        with self.assertRaises(RuntimeError):
            service.controller()
        control.OLSService(self.root).authorize_recovered_jammy_controller()

    def test_standard_controller_does_not_need_recovered_bundle(self):
        (self.root / control.RECOVERY_POLICY_NAME).unlink()
        (self.root / 'bin/lswsctrl.open').write_bytes(b'vendor-controller')
        (self.root / self.files[0]).write_bytes(b'other-core')
        service = control.OLSService(self.root)
        with patch.object(control, 'jammy_platform', side_effect=AssertionError('unneeded platform check')):
            service.authorize_recovered_jammy_controller()
            service.controller()
        self.assertIsNone(service.unit)

    def test_post_quantum_bundle_is_recovered_and_exchanges_with_jammy_r1(self):
        self.assertEqual(control.RECOVERED_JAMMY_PQ_BUNDLE[1:], control.RECOVERED_JAMMY_BUNDLE[1:])
        self.hashes[b'jammy-pq core'] = control.RECOVERED_JAMMY_PQ_BUNDLE[0]
        core = self.root / self.files[0]
        r1_core = core.read_bytes()
        # Upgrade: installed jammy-r1, candidate jammy-pq; either core is a complete bundle.
        upgrade = control.OLSService(self.root)
        upgrade.authorize_recovered_jammy_controller(control.RECOVERED_JAMMY_PQ_BUNDLE)
        upgrade.controller()
        core.write_bytes(b'jammy-pq core')
        upgrade.controller()
        self.assertTrue(upgrade.reviewed_bundle_complete())
        # The installed jammy-pq bundle is recovered by itself, and a rollback may return to jammy-r1.
        control.OLSService(self.root).authorize_recovered_jammy_controller()
        rollback = control.OLSService(self.root)
        rollback.authorize_recovered_jammy_controller(control.RECOVERED_JAMMY_BUNDLE)
        core.write_bytes(r1_core)
        rollback.controller()

    def test_module_278_bundle_is_recovered_and_exchanges_with_both_earlier_bundles(self):
        new = control.RECOVERED_JAMMY_PQ_278_BUNDLE
        self.assertEqual((new[0], new[2]), (control.RECOVERED_JAMMY_PQ_BUNDLE[0],
                                            control.RECOVERED_JAMMY_PQ_BUNDLE[2]))
        self.assertEqual(new[1], 'fbaed61e46f327e98d78c58e58bf0ee1abed7cf7f4863ac884de033536ddcc7f')
        self.assertIn(new, control.RECOVERED_JAMMY_BUNDLES)
        self.hashes[b'jammy-pq core'] = new[0]
        self.hashes[b'module 2.7.8'] = new[1]
        core, module = self.root / self.files[0], self.root / self.files[1]
        r1_core, old_module = core.read_bytes(), module.read_bytes()
        for start in (r1_core, b'jammy-pq core'):
            with self.subTest(start=start):
                core.write_bytes(start)
                module.write_bytes(old_module)
                # Upgrade: the stop sees the installed bundle, the start the new one.
                upgrade = control.OLSService(self.root)
                upgrade.authorize_recovered_jammy_controller(new)
                upgrade.controller()
                core.write_bytes(b'jammy-pq core')
                module.write_bytes(b'module 2.7.8')
                upgrade.controller()
                self.assertTrue(upgrade.reviewed_bundle_complete())
                # The installed 2.7.8 bundle is recovered by itself, and a rollback
                # may return to the bundle the upgrade came from.
                control.OLSService(self.root).authorize_recovered_jammy_controller()
                rollback = control.OLSService(self.root)
                rollback.authorize_recovered_jammy_controller(
                    control.RECOVERED_JAMMY_BUNDLE if start == r1_core
                    else control.RECOVERED_JAMMY_PQ_BUNDLE)
                core.write_bytes(start)
                module.write_bytes(old_module)
                rollback.controller()
                self.assertTrue(rollback.reviewed_bundle_complete())

    def test_modsecurity_3018_bundle_is_recovered_and_exchanges_with_every_earlier_bundle(self):
        new = control.RECOVERED_JAMMY_PQ_278_MODSEC_3018_BUNDLE
        self.assertEqual(new[:2], control.RECOVERED_JAMMY_PQ_278_BUNDLE[:2])
        self.assertEqual(new[2], 'a4e65b63574dd18dc59f8ea7a5e2247edcd0ec2f603415b00ab3f7216c6f6f37')
        self.assertIn(new, control.RECOVERED_JAMMY_BUNDLES)
        self.hashes[b'jammy-pq core'] = new[0]
        self.hashes[b'module 2.7.8'] = new[1]
        self.hashes[b'modsecurity 3.0.18'] = new[2]
        core, module, waf = (self.root / name for name in self.files)
        r1_core, old_module, old_waf = core.read_bytes(), module.read_bytes(), waf.read_bytes()
        starts = ((r1_core, old_module, control.RECOVERED_JAMMY_BUNDLE),
                  (b'jammy-pq core', old_module, control.RECOVERED_JAMMY_PQ_BUNDLE),
                  (b'jammy-pq core', b'module 2.7.8', control.RECOVERED_JAMMY_PQ_278_BUNDLE))
        for start_core, start_module, start_bundle in starts:
            with self.subTest(start=start_bundle):
                core.write_bytes(start_core)
                module.write_bytes(start_module)
                waf.write_bytes(old_waf)
                # Upgrade: the stop sees the installed bundle, the start the new one.
                upgrade = control.OLSService(self.root)
                upgrade.authorize_recovered_jammy_controller(new)
                upgrade.controller()
                core.write_bytes(b'jammy-pq core')
                module.write_bytes(b'module 2.7.8')
                waf.write_bytes(b'modsecurity 3.0.18')
                upgrade.controller()
                self.assertTrue(upgrade.reviewed_bundle_complete())
                # The installed bundle is recovered by itself, and a rollback may
                # return to the bundle the upgrade came from.
                control.OLSService(self.root).authorize_recovered_jammy_controller()
                rollback = control.OLSService(self.root)
                rollback.authorize_recovered_jammy_controller(start_bundle)
                core.write_bytes(start_core)
                module.write_bytes(start_module)
                waf.write_bytes(old_waf)
                rollback.controller()
                self.assertTrue(rollback.reviewed_bundle_complete())

    def test_core_258_bundle_is_recovered_and_exchanges_with_every_earlier_bundle(self):
        new = control.RECOVERED_JAMMY_258_BUNDLE
        self.assertEqual(new[0], '348fe4e7f962556270eece2e7e4657e8dbb2608e729f814d2a28087788ad019d')
        self.assertEqual(new[1:], control.RECOVERED_JAMMY_PQ_278_MODSEC_3018_BUNDLE[1:])
        self.assertEqual(control.RECOVERED_JAMMY_BUNDLES[-1], new)
        self.hashes[b'jammy-pq core'] = control.RECOVERED_JAMMY_PQ_BUNDLE[0]
        self.hashes[b'jammy 2.5.8 core'] = new[0]
        self.hashes[b'module 2.7.8'] = new[1]
        self.hashes[b'modsecurity 3.0.18'] = new[2]
        core, module, waf = (self.root / name for name in self.files)
        r1_core, old_module, old_waf = core.read_bytes(), module.read_bytes(), waf.read_bytes()
        starts = ((r1_core, old_module, old_waf, control.RECOVERED_JAMMY_BUNDLE),
                  (b'jammy-pq core', old_module, old_waf, control.RECOVERED_JAMMY_PQ_BUNDLE),
                  (b'jammy-pq core', b'module 2.7.8', old_waf, control.RECOVERED_JAMMY_PQ_278_BUNDLE),
                  (b'jammy-pq core', b'module 2.7.8', b'modsecurity 3.0.18',
                   control.RECOVERED_JAMMY_PQ_278_MODSEC_3018_BUNDLE))
        for start_core, start_module, start_waf, start_bundle in starts:
            with self.subTest(start=start_bundle):
                core.write_bytes(start_core)
                module.write_bytes(start_module)
                waf.write_bytes(start_waf)
                upgrade = control.OLSService(self.root)
                upgrade.authorize_recovered_jammy_controller(new)
                upgrade.controller()
                core.write_bytes(b'jammy 2.5.8 core')
                module.write_bytes(b'module 2.7.8')
                waf.write_bytes(b'modsecurity 3.0.18')
                upgrade.controller()
                self.assertTrue(upgrade.reviewed_bundle_complete())
                control.OLSService(self.root).authorize_recovered_jammy_controller()
                rollback = control.OLSService(self.root)
                rollback.authorize_recovered_jammy_controller(start_bundle)
                core.write_bytes(start_core)
                module.write_bytes(start_module)
                waf.write_bytes(start_waf)
                rollback.controller()
                self.assertTrue(rollback.reviewed_bundle_complete())

    def test_modsecurity_3018_was_not_released_with_an_earlier_core_or_module(self):
        new = control.RECOVERED_JAMMY_PQ_278_MODSEC_3018_BUNDLE
        for mixed in ((control.RECOVERED_JAMMY_BUNDLE[0], new[1], new[2]),
                      (new[0], control.RECOVERED_JAMMY_BUNDLE[1], new[2])):
            with self.subTest(mixed=mixed), self.assertRaisesRegex(RuntimeError, 'exact recovered Jammy bundle'):
                control.OLSService(self.root).authorize_recovered_jammy_controller(mixed)

    def test_module_278_was_not_released_with_the_jammy_r1_core(self):
        new = control.RECOVERED_JAMMY_PQ_278_BUNDLE
        mixed = (control.RECOVERED_JAMMY_BUNDLE[0], new[1], new[2])
        with self.assertRaisesRegex(RuntimeError, 'exact recovered Jammy bundle'):
            control.OLSService(self.root).authorize_recovered_jammy_controller(mixed)
        self.hashes[b'module 2.7.8'] = new[1]
        (self.root / self.files[1]).write_bytes(b'module 2.7.8')
        with self.assertRaisesRegex(RuntimeError, 'exact recovered Jammy bundle'):
            control.OLSService(self.root).authorize_recovered_jammy_controller()

    def test_candidate_must_be_an_exact_recovered_bundle(self):
        unknown = ('0' * 64,) + control.RECOVERED_JAMMY_BUNDLE[1:]
        mixed = (control.RECOVERED_JAMMY_PQ_BUNDLE[0], '1' * 64, control.RECOVERED_JAMMY_BUNDLE[2])
        for candidate in (unknown, mixed, control.RECOVERED_JAMMY_BUNDLE[:2]):
            with self.subTest(candidate=candidate), \
                    self.assertRaisesRegex(RuntimeError, 'exact recovered Jammy bundle'):
                control.OLSService(self.root).authorize_recovered_jammy_controller(candidate)
        service = control.OLSService(self.root)
        service.authorize_recovered_jammy_controller(control.RECOVERED_JAMMY_PQ_BUNDLE)
        (self.root / self.files[0]).write_bytes(b'neither recovered core')
        with self.assertRaises(RuntimeError):
            service.controller()

    def vendor_state(self):
        """A vendor core and WAF beside the CyberPanel module, as a package update leaves them: no policy yet."""
        (self.root / control.RECOVERY_POLICY_NAME).unlink()
        self.hashes[b'vendor core'] = 'a' * 64
        self.hashes[b'vendor waf'] = 'b' * 64
        (self.root / self.files[0]).write_bytes(b'vendor core')
        (self.root / self.files[2]).write_bytes(b'vendor waf')
        return ('a' * 64, control.RECOVERED_JAMMY_BUNDLE[1], 'b' * 64)

    def test_repair_of_a_vendor_core_admits_the_reviewed_controller_for_that_exchange_only(self):
        installed = self.vendor_state()
        new = control.RECOVERED_JAMMY_PQ_278_BUNDLE
        # An ordinary upgrade still refuses this state, and so does a repair without its bound policy.
        with self.assertRaisesRegex(RuntimeError, 'exact recovered Jammy bundle'):
            control.OLSService(self.root).authorize_recovered_jammy_controller(new)
        with self.assertRaisesRegex(RuntimeError, 'exact recovered Jammy bundle'):
            control.OLSService(self.root).authorize_recovered_jammy_controller(new, repairing=True)
        service = control.OLSService(self.root)
        policy = control.RecoveryPolicy(self.root)
        service.bind_recovery_policy(policy, installed[0], new[0])
        service.authorize_recovered_jammy_controller(new, repairing=True)
        self.assertEqual(service.unit, 'lshttpd.service')
        service.controller()  # the stop sees the vendor files
        self.assertTrue(service.reviewed_bundle_complete())
        policy.apply()
        self.hashes[b'jammy-pq core'] = new[0]
        self.hashes[b'module 2.7.8'] = new[1]
        (self.root / self.files[0]).write_bytes(b'jammy-pq core')
        service.controller()  # a partial placement may be inspected,
        self.assertFalse(service.reviewed_bundle_complete())  # but is never complete
        (self.root / self.files[1]).write_bytes(b'module 2.7.8')
        (self.root / self.files[2]).write_bytes(self.files[2].encode())
        service.controller()  # the start sees the recovered bundle
        self.assertTrue(service.reviewed_bundle_complete())
        # From here on it is an ordinary recovered server.
        control.OLSService(self.root).authorize_recovered_jammy_controller()

    def test_repair_grant_is_bound_to_the_installed_core_and_an_exact_candidate(self):
        installed = self.vendor_state()
        new = control.RECOVERED_JAMMY_PQ_278_BUNDLE
        mixed = (new[0], '1' * 64, new[2])
        for original, candidate in ((installed[0], mixed), ('c' * 64, new)):
            with self.subTest(original=original, candidate=candidate):
                service = control.OLSService(self.root)
                service.bind_recovery_policy(control.RecoveryPolicy(self.root), original, new[0])
                with self.assertRaisesRegex(RuntimeError, 'exact recovered Jammy bundle'):
                    service.authorize_recovered_jammy_controller(candidate, repairing=True)
        # The policy bound for another candidate core does not admit this one.
        service = control.OLSService(self.root)
        service.bind_recovery_policy(control.RecoveryPolicy(self.root), installed[0],
                                     control.RECOVERED_JAMMY_BUNDLE[0])
        with self.assertRaisesRegex(RuntimeError, 'exact recovered Jammy bundle'):
            service.authorize_recovered_jammy_controller(new, repairing=True)
        # A changed file after the grant is neither the vendor file nor the new one.
        service = control.OLSService(self.root)
        service.bind_recovery_policy(control.RecoveryPolicy(self.root), installed[0], new[0])
        service.authorize_recovered_jammy_controller(new, repairing=True)
        (self.root / self.files[2]).write_bytes(b'another waf')
        with self.assertRaises(RuntimeError):
            service.controller()

    def test_repair_grant_is_not_for_a_recovered_bundle_or_another_controller(self):
        new = control.RECOVERED_JAMMY_PQ_278_BUNDLE
        # Installed jammy-r1 with its policy: an ordinary exchange, never a repair.
        service = control.OLSService(self.root)
        service.bind_recovery_policy(control.RecoveryPolicy(self.root), control.RECOVERED_JAMMY_BUNDLE[0], new[0])
        with self.assertRaisesRegex(RuntimeError, 'exact recovered Jammy bundle'):
            service.authorize_recovered_jammy_controller(new, repairing=True)
        # The vendor controller needs no grant, repairing or not.
        self.vendor_state()
        (self.root / 'bin/lswsctrl.open').write_bytes(b'vendor-controller')
        service = control.OLSService(self.root)
        service.authorize_recovered_jammy_controller(new, repairing=True)
        self.assertIsNone(service.unit)


@unittest.skipUnless(os.geteuid() == 0, 'requires root-owned policy fixture')
class StockRecoveryPolicyTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        (self.root / 'bin').mkdir()
        (self.root / 'bin/openlitespeed').write_bytes(b'policy-aware native core fixture')
        self.policy = self.root / control.RECOVERY_POLICY_NAME
        self.service = control.OLSService(self.root)
        for name, value in [('jammy_platform', lambda: True),
                            ('digest', lambda path: control.RECOVERED_JAMMY_BUNDLE[0])]:
            patcher = patch.object(control, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def create_policy(self):
        self.policy.write_bytes(control.RECOVERY_POLICY_BYTES)
        self.policy.chmod(0o600)

    def test_absent_policy_needs_no_core_hash_but_later_appearance_refuses(self):
        with patch.object(control, 'digest', side_effect=AssertionError('must not read absent policy core')):
            self.assertIsNone(self.service.verify_stock_recovery_policy())
        self.create_policy()
        with self.assertRaisesRegex(RuntimeError, 'appeared or disappeared'):
            self.service.verify_stock_recovery_policy()

    def test_exact_policy_binds_identity_and_requires_supported_selected_core(self):
        self.create_policy()
        identity = self.service.verify_stock_recovery_policy()
        self.assertTrue(identity)
        self.assertEqual(self.service.verify_stock_recovery_policy(control.RECOVERED_JAMMY_BUNDLE[0]), identity)
        with self.assertRaisesRegex(RuntimeError, 'does not support'):
            self.service.verify_stock_recovery_policy('0' * 64)
        self.policy.unlink()
        with self.assertRaisesRegex(RuntimeError, 'appeared or disappeared'):
            self.service.verify_stock_recovery_policy()

    def test_policy_accepts_every_policy_aware_jammy_core(self):
        self.assertEqual(control.RECOVERED_JAMMY_CORES, {
            '863687f29a529d379224fe32115d9326028038dd2d38e5aac26ddb4bc5a3bf55',
            '3cf1fa648c024f472e0c646544794a9d1b34dc44c7ed56697c1a4bd33ff7fa36',
            '348fe4e7f962556270eece2e7e4657e8dbb2608e729f814d2a28087788ad019d'})
        self.create_policy()
        identity = self.service.verify_stock_recovery_policy()
        for core in control.RECOVERED_JAMMY_CORES:
            self.assertEqual(self.service.verify_stock_recovery_policy(core), identity)
        with patch.object(control, 'digest', return_value=control.RECOVERED_JAMMY_PQ_BUNDLE[0]):
            self.assertTrue(control.OLSService(self.root).verify_stock_recovery_policy())
        with patch.object(control, 'digest', return_value='0' * 64), \
                self.assertRaisesRegex(RuntimeError, 'does not support'):
            control.OLSService(self.root).verify_stock_recovery_policy()

    def test_bind_accepts_only_policy_aware_jammy_cores(self):
        policy = Mock()
        for core in control.RECOVERED_JAMMY_CORES:
            control.OLSService(self.root).bind_recovery_policy(policy, 'vendor core', core)
        with self.assertRaisesRegex(RuntimeError, 'pinned Jammy core'):
            control.OLSService(self.root).bind_recovery_policy(policy, 'vendor core', '0' * 64)
        with patch.object(control, 'jammy_platform', return_value=False), \
                self.assertRaisesRegex(RuntimeError, 'pinned Jammy core'):
            control.OLSService(self.root).bind_recovery_policy(policy, 'vendor core',
                                                               control.RECOVERED_JAMMY_PQ_BUNDLE[0])

    def test_invalid_file_shapes_and_content_refuse(self):
        for mutation in ('permissions', 'owner', 'content', 'hardlink', 'symlink', 'fifo'):
            with self.subTest(mutation=mutation):
                self.create_policy()
                extra = self.root / 'extra'
                if mutation == 'permissions': self.policy.chmod(0o644)
                if mutation == 'owner': os.chown(self.policy, 1, 0)
                if mutation == 'content': self.policy.write_bytes(b'AUTO_SSL=enabled\n')
                if mutation == 'hardlink': os.link(self.policy, extra)
                if mutation == 'symlink':
                    self.policy.rename(extra)
                    self.policy.symlink_to(extra)
                if mutation == 'fifo':
                    self.policy.unlink()
                    os.mkfifo(self.policy, 0o600)
                with self.assertRaises(RuntimeError):
                    control.OLSService(self.root).verify_stock_recovery_policy()
                self.policy.unlink()
                if extra.exists(): extra.unlink()


class NativeDrainingStateTests(unittest.TestCase):
    """Exercise the actual /proc classifier when the stopped master exits first."""
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.binary = self.root / 'bin/openlitespeed'
        self.binary.parent.mkdir()
        self.binary.write_bytes(b'installed core fixture')
        self.proc = self.root / 'proc'
        self.proc.mkdir()
        self.worker(124, '22')
        self.service = control.OLSService(self.root, self.proc)
        self.service.draining = (123, '11', 'lshttpd.service')
        self.service._draining_processes = {123: '11', 124: '22'}
        for target, value in [('controller', None), ('verify_unit_claims', None), ('systemd', None)]:
            patcher = patch.object(self.service, target, return_value=value)
            patcher.start()
            self.addCleanup(patcher.stop)
        patcher = patch.object(control, 'run', return_value=SimpleNamespace(stdout='OLS is running with PID 123.'))
        patcher.start()
        self.addCleanup(patcher.stop)

    def worker(self, pid, ticks, state='S', executable=None, group='lshttpd.service'):
        entry = self.proc / str(pid)
        entry.mkdir()
        (entry / 'comm').write_text('openlitespeed\n')
        (entry / 'exe').symlink_to(executable or self.binary)
        fields = [state, '1'] + ['0'] * 17 + [ticks]
        (entry / 'stat').write_text('%s (openlitespeed) %s\n' % (pid, ' '.join(fields)))
        (entry / 'cgroup').write_text('0::/system.slice/' + group + '\n')
        return entry

    def test_verified_stop_waits_when_master_disappears_before_known_worker(self):
        with self.assertRaises(control.OLSWorkersRemain):
            self.service._native_state()
        self.service.systemd.assert_not_called()

    def test_actual_stop_records_workers_and_waits_for_an_empty_proc_snapshot(self):
        self.worker(123, '11')
        worker_stat = self.proc / '124/stat'
        worker_stat.write_text(worker_stat.read_text().replace(') S 1 ', ') S 123 '))
        self.service.draining = None
        self.service._draining_processes = {}
        original = self.service._native_state()
        self.assertEqual(self.service._observed_processes, {123: '11', 124: '22'})

        def remove(pid):
            for path in (self.proc / str(pid)).iterdir(): path.unlink()
            (self.proc / str(pid)).rmdir()

        def stop(command, **kwargs):
            self.assertEqual(command, ['systemctl', 'stop', 'lshttpd.service'])
            remove(123)
            worker_stat.write_text(worker_stat.read_text().replace(') S 123 ', ') S 1 '))
            return SimpleNamespace(returncode=0)

        def finish_drain(delay):
            self.assertEqual(delay, .25)
            self.assertEqual(self.service._draining_processes, {123: '11', 124: '22'})
            remove(124)

        with patch.object(control.watchdog, 'inspect_watchdog', return_value=[]), \
                patch.object(self.service, 'verify_mapped_bundle'), \
                patch.object(control.subprocess, 'run', side_effect=stop), \
                patch.object(control.time, 'sleep', side_effect=finish_drain) as sleep:
            self.assertIsNone(self.service.change('stop', original))
        sleep.assert_called_once()
        self.assertEqual(self.service._draining_processes, {})

    def test_master_first_exit_is_not_treated_as_success_with_live_workers(self):
        with self.assertRaises(control.OLSWorkersRemain):
            self.service._native_state()
        for path in (self.proc / '124').iterdir():
            path.unlink()
        (self.proc / '124').rmdir()
        self.assertIsNone(self.service._native_state())
        self.service.systemd.assert_called_once_with(None)

    def test_unrelated_or_reused_pid_and_changed_cgroup_still_refuse(self):
        for mutation in ('not-stopping', 'other-master', 'unknown-worker', 'reused-worker', 'other-cgroup'):
            with self.subTest(mutation=mutation):
                self.service.draining = (123, '11', 'lshttpd.service')
                self.service._draining_processes = {123: '11', 124: '22'}
                if mutation == 'not-stopping': self.service.draining = None
                if mutation == 'other-master': self.service.draining = (999, '11', 'lshttpd.service')
                if mutation == 'unknown-worker': self.service._draining_processes = {123: '11'}
                if mutation == 'reused-worker': self.service._draining_processes[124] = 'different-start'
                group = 'other.service' if mutation == 'other-cgroup' else 'lshttpd.service'
                (self.proc / '124/cgroup').write_text('0::/system.slice/' + group + '\n')
                with self.assertRaises(RuntimeError) as error:
                    self.service._native_state()
                self.assertNotIsInstance(error.exception, control.OLSWorkersRemain)

    def test_foreign_litespeed_binary_still_refuses_during_known_stop(self):
        foreign = self.root / 'foreign'
        foreign.write_bytes(b'unrelated binary')
        self.worker(125, '33', executable=foreign)
        with self.assertRaisesRegex(RuntimeError, 'different or deleted'):
            self.service._native_state()


class NativeExitRaceTests(unittest.TestCase):
    setUp = NativeDrainingStateTests.setUp
    worker = NativeDrainingStateTests.worker

    def add_master(self):
        self.worker(123, '11')
        path=self.proc/'124/stat'
        path.write_text(path.read_text().replace(') S 1 ', ') S 123 '))

    def remove(self, pid):
        for path in (self.proc/str(pid)).iterdir():path.unlink()
        (self.proc/str(pid)).rmdir()

    def test_master_cgroup_disappearance_requires_fresh_empty_snapshot(self):
        self.add_master()
        read=Path.read_text
        fired=[]
        def disappear(path,*args,**kwargs):
            if path==self.proc/'123/cgroup' and not fired:
                fired.append(True);self.remove(123)
                raise FileNotFoundError('master exited between scan and cgroup read')
            return read(path,*args,**kwargs)
        with patch.object(Path,'read_text',disappear):
            with self.assertRaises(control.OLSWorkersRemain):self.service._native_state()
        self.service.systemd.assert_not_called()
        with self.assertRaises(control.OLSWorkersRemain):self.service._native_state()
        self.service.systemd.assert_not_called()
        self.remove(124)
        self.assertIsNone(self.service._native_state())
        self.service.systemd.assert_called_once_with(None)

    def test_real_stop_loop_retries_midscan_exit_before_returning_stopped(self):
        self.add_master();self.service.draining=None;self.service._draining_processes={}
        original=self.service._native_state()
        armed=[];fired=[];read=Path.read_text
        def stop(command,**kwargs):
            self.assertEqual(command,['systemctl','stop','lshttpd.service'])
            armed.append(True);return SimpleNamespace(returncode=0)
        def disappear(path,*args,**kwargs):
            if armed and not fired and path==self.proc/'123/cgroup':
                fired.append(True);self.remove(123)
                raise ProcessLookupError('master exited after scan')
            return read(path,*args,**kwargs)
        def drain(delay):
            self.assertEqual(delay,.25)
            self.assertEqual(self.service._draining_processes,{123:'11',124:'22'})
            self.remove(124)
        with patch.object(control.watchdog,'inspect_watchdog',return_value=[]), \
             patch.object(self.service,'verify_mapped_bundle'), \
             patch.object(control.subprocess,'run',side_effect=stop), \
             patch.object(Path,'read_text',disappear), \
             patch.object(control.time,'sleep',side_effect=drain) as sleep:
            self.assertIsNone(self.service.change('stop',original))
        sleep.assert_called_once();self.assertTrue(fired)

    def test_disappearance_does_not_waive_unknown_or_reused_process_identity(self):
        self.add_master();read=Path.read_text
        def absent(path,*args,**kwargs):
            if path==self.proc/'123/cgroup':raise FileNotFoundError('master disappeared')
            return read(path,*args,**kwargs)
        for case in ('not-stopping','other-master','reused-master','unknown-master','unknown-worker','reused-worker','foreign-worker'):
            with self.subTest(case=case):
                self.service.draining=(123,'11','lshttpd.service')
                self.service._draining_processes={123:'11',124:'22'}
                (self.proc/'124/cgroup').write_text('0::/system.slice/lshttpd.service\n')
                if case=='not-stopping':self.service.draining=None
                elif case=='other-master':self.service.draining=(999,'11','lshttpd.service')
                elif case=='reused-master':self.service.draining=(123,'different','lshttpd.service')
                elif case=='unknown-master':self.service._draining_processes.pop(123)
                elif case=='unknown-worker':self.service._draining_processes.pop(124)
                elif case=='reused-worker':self.service._draining_processes[124]='different'
                elif case=='foreign-worker':(self.proc/'124/cgroup').write_text('0::/system.slice/other.service\n')
                with patch.object(Path,'read_text',absent):
                    with self.assertRaises((FileNotFoundError,RuntimeError)) as error:self.service._native_state()
                self.assertNotIsInstance(error.exception,control.OLSWorkersRemain)

    def test_permission_errors_and_unknown_master_owner_remain_fatal(self):
        self.add_master();read=Path.read_text
        def denied(path,*args,**kwargs):
            if path==self.proc/'123/cgroup':raise PermissionError('access denied')
            return read(path,*args,**kwargs)
        with patch.object(Path,'read_text',denied):
            with self.assertRaises(PermissionError):self.service._native_state()
        (self.proc/'123/cgroup').write_text('0::/system.slice/other.service\n')
        # An installed service (see TransientServiceTests for what systemd is asked about it).
        with patch.object(control.OLSService,'passing_service',return_value=False):
            with self.assertRaisesRegex(RuntimeError,'unrecognized systemd'):self.service._native_state()

    def test_repeated_pending_race_cannot_extend_stop_deadline(self):
        self.service.draining=None;self.service._draining_processes={}
        original=(123,'11',None)
        with patch.object(self.service,'state',side_effect=[original,control.OLSWorkersRemain('exit race')]), \
             patch.object(self.service,'verify_mapped_bundle'), \
             patch.object(control.subprocess,'run',return_value=SimpleNamespace(returncode=0)), \
             patch.object(control.time,'monotonic',side_effect=[0,0,26]), \
             patch.object(control.time,'sleep') as sleep:
            with self.assertRaisesRegex(RuntimeError,'did not stop'):self.service.change('stop',original)
        sleep.assert_called_once_with(.25)


class ServiceControlTests(unittest.TestCase):
    def test_rejects_unknown_owners_and_unproven_cgroups(self):
        for cgroup in ('', '3:cpu:/foo', '0::/system.slice/other.service',
                       '0::/system.slice/lsws.service\n1:name=systemd:/manual.scope'):
            with self.subTest(cgroup=cgroup), self.assertRaises(RuntimeError):
                control.process_owner(cgroup)
        self.assertIsNone(control.process_owner('0::/user.slice/example.scope'))
        self.assertEqual(control.process_owner('1:name=systemd:/system.slice/lshttpd.service'), 'lshttpd.service')

    def test_stop_waits_for_last_worker_before_success(self):
        svc = control.OLSService()
        original = (123, '11', None)
        with patch.object(svc, 'state', side_effect=[original, control.OLSWorkersRemain('draining'), None]), \
                patch.object(svc, 'verify_mapped_bundle'), patch.object(control.time, 'sleep'), \
                patch.object(control.subprocess, 'run', return_value=SimpleNamespace(returncode=0)) as action:
            self.assertIsNone(svc.change('stop', original))
        action.assert_called_once()

    def test_active_registered_owner_must_agree_with_manual_or_managed_cgroup(self):
        svc = control.OLSService()
        result = SimpleNamespace(returncode=0, stdout='Id=lshttpd.service\nLoadState=loaded\nActiveState=active\nMainPID=123\n')
        with patch.object(Path, 'is_dir', return_value=True), patch.object(control, 'run', return_value=result):
            with self.assertRaisesRegex(RuntimeError, 'disagree'):
                svc.verify_unit_claims(123, None)
            with self.assertRaisesRegex(RuntimeError, 'manager or PID'):
                svc.verify_unit_claims(None, None)
            svc.verify_unit_claims(123, 'lshttpd.service')

    def test_systemd_identity_hooks_and_file_must_all_match(self):
        with tempfile.TemporaryDirectory() as temp:
            unit = Path(temp) / 'lshttpd.service'
            unit.write_text('fixture unit\n')
            svc = control.OLSService(unit='lshttpd.service')
            props = dict(Id='lshttpd.service', LoadState='loaded', ActiveState='active',
                         MainPID='123', FragmentPath=str(unit), DropInPaths='', NeedDaemonReload='no')
            for prop, action in [('ExecStart', 'start'), ('ExecStop', 'delay-stop'), ('ExecReload', 'restart')]:
                props[prop] = '{ path=%s ; argv[]=%s %s ; }' % (svc.control, svc.control, action)

            def response(override):
                fields = dict(props, **override)
                return SimpleNamespace(returncode=0, stdout='\n'.join('%s=%s' % item for item in fields.items()))

            with patch.object(control, 'UNIT_HASH', control.digest(unit)):
                for override in ({}, {'MainPID': '37'}, {'ExecStopPost': '/bin/x'}, {'DropInPaths': '/override'},
                                 {'NeedDaemonReload': 'yes'}, {'ExecStart': 'unverified hook'}):
                    with self.subTest(override=override), patch.object(control, 'run', return_value=response(override)):
                        if override:
                            with self.assertRaises(RuntimeError):
                                svc.systemd(123)
                        else:
                            svc.systemd(123)

    def test_extra_settings_file_of_the_unit(self):
        with tempfile.TemporaryDirectory() as temp:
            unit = Path(temp) / 'lshttpd.service'
            unit.write_text('fixture unit\n')
            extra = Path(temp) / 'lmdb-preload.conf'
            svc = control.OLSService(unit='lshttpd.service')
            props = dict(Id='lshttpd.service', LoadState='loaded', ActiveState='active', MainPID='123',
                         FragmentPath=str(unit), DropInPaths=str(extra), NeedDaemonReload='no')
            for prop, action in [('ExecStart', 'start'), ('ExecStop', 'delay-stop'), ('ExecReload', 'restart')]:
                props[prop] = '{ path=%s ; argv[]=%s %s ; }' % (svc.control, svc.control, action)
            shown = SimpleNamespace(returncode=0, stdout='\n'.join('%s=%s' % item for item in props.items()))
            allowed = ('[Service]\nEnvironment="LD_PRELOAD=/lib64/liblmdb.so.0.0.0"\n',
                       '# note\n\n[Service]\nLimitNOFILE=65535\nMemoryMax=4G\n', '')
            refused = (('[Service]\nExecStartPre=/bin/x\n', 'ExecStartPre'), ('[Service]\nPIDFile=/run/x\n', 'PIDFile'),
                       ('[Service]\nEnvironmentFile=/etc/x\n', 'EnvironmentFile'), ('[Service]\nUser=nobody\n', 'User'),
                       ('[Unit]\nEnvironment=A=1\n', 'Environment'), ('Environment=A=1\n', 'Environment'),
                       ('[Service]\nEnvironment=A=1 \\\nB=2\n', 'several lines'))
            with patch.object(control, 'UNIT_HASH', control.digest(unit)), \
                    patch.object(control, 'run', return_value=shown):
                for text in allowed:
                    extra.write_text(text)
                    extra.chmod(0o644)
                    with self.subTest(text=text):
                        svc.systemd(123)
                for text, reason in refused:
                    extra.write_text(text)
                    with self.subTest(text=text), self.assertRaises(RuntimeError) as caught:
                        svc.systemd(123)
                    self.assertIn(str(extra), str(caught.exception))
                    self.assertIn(reason, str(caught.exception))
                # systemd lists a hook that such a file sets; the message still names the file.
                hook = dict(props, ExecStartPre='{ path=/bin/x ; argv[]=/bin/x ; }')
                extra.write_text(refused[0][0])
                with patch.object(control, 'run', return_value=SimpleNamespace(
                        returncode=0, stdout='\n'.join('%s=%s' % item for item in hook.items()))):
                    with self.assertRaises(RuntimeError) as caught:
                        svc.systemd(123)
                    self.assertIn(str(extra), str(caught.exception))
                    self.assertIn('ExecStartPre', str(caught.exception))
                    # A hook that no extra file explains is refused as before.
                    extra.write_text(allowed[0])
                    with self.assertRaisesRegex(RuntimeError, 'Unverified OLS systemd unit or hook'):
                        svc.systemd(123)
                extra.write_text(allowed[0])
                extra.chmod(0o666)
                with self.assertRaisesRegex(RuntimeError, 'only root can change'):
                    svc.systemd(123)
                extra.unlink()
                with self.assertRaisesRegex(RuntimeError, 'cannot be read'):
                    svc.systemd(123)

    def test_watchdog_and_unrelated_process_prevent_actions(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            proc = root / 'proc'
            p = proc / '884'
            p.mkdir(parents=True)
            binary = root / 'bin/openlitespeed'
            binary.parent.mkdir()
            binary.write_bytes(b'fixture')
            other = root / 'other'
            other.write_bytes(b'foreign')
            (p / 'exe').symlink_to(other)
            svc = control.OLSService(root, proc)
            with patch.object(svc, 'controller'), patch.object(control, 'run', return_value=SimpleNamespace(stdout='is not running.')):
                for name in ('wswatch.sh', 'other-litespeed'):
                    (p / 'comm').write_text(name + '\n')
                    with self.subTest(name=name), patch.object(control.subprocess, 'run') as command, self.assertRaises(RuntimeError):
                        svc.change('start', None)
                    command.assert_not_called()

    def test_config_only_changes_are_restored_before_any_reload_on_invalid_input(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            conf = root / 'conf/httpd_config.conf'
            conf.parent.mkdir()
            conf.write_bytes(b'old\r\n')
            conf.chmod(0o640)
            svc = Mock(root=root)
            svc.state.return_value = svc.prepare_state.return_value = (123, '1', 'lshttpd.service')

            def validate():
                if conf.read_text() == 'broken\n':
                    raise ValueError('bad config')

            with self.assertRaisesRegex(ValueError, 'bad config'):
                control.apply_config_changes({str(conf): ('old\n', 'broken\n')}, validate, svc)
            self.assertEqual(conf.read_bytes(), b'old\r\n')
            self.assertEqual(conf.stat().st_mode & 0o777, 0o640)
            svc.reload.assert_not_called()
            svc.change.assert_not_called()

    def test_failed_reload_restores_config_then_reloads_the_original(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            conf = root / 'conf/httpd_config.conf'
            conf.parent.mkdir()
            conf.write_text('before')
            svc = Mock(root=root)
            svc.state.return_value = svc.prepare_state.return_value = (123, '4', None)
            svc.reload.side_effect = [RuntimeError('failed reload'), None]
            with self.assertRaisesRegex(RuntimeError, 'failed reload'):
                control.apply_config_changes({str(conf): ('before', 'after')}, Mock(), svc)
            self.assertEqual(conf.read_text(), 'before')
            self.assertEqual(svc.reload.call_count, 2)

    def failed_reload(self, svc):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            conf = root / 'conf/httpd_config.conf'
            conf.parent.mkdir()
            conf.write_text('before')
            svc.root = root
            svc.state.return_value = svc.prepare_state.return_value = (123, '4', 'lshttpd.service')
            svc.reload.side_effect = [RuntimeError('failed reload'), None]
            try:
                control.apply_config_changes({str(conf): ('before', 'after')}, Mock(), svc)
            finally:
                self.assertEqual(conf.read_text(), 'before')

    def test_a_failed_reload_lets_the_units_job_finish_before_it_looks_at_the_service(self):
        # A failed start, or a restart that raced the stop and start of reload, leaves the unit
        # activating for seconds. Looked at then, its claims on the main PID cannot be verified
        # and the restored configuration would not be activated.
        svc, order = Mock(), []
        svc.wait_for_unit.side_effect = lambda: order.append('wait')
        svc.settled_state.side_effect = lambda: order.append('look') or (456, '9', 'lshttpd.service')
        with self.assertRaisesRegex(RuntimeError, 'failed reload'):
            self.failed_reload(svc)
        self.assertEqual(order, ['wait', 'look'])
        svc.reload.assert_called_with((456, '9', 'lshttpd.service'))
        svc.change.assert_not_called()

    def test_a_unit_job_that_does_not_end_stops_with_the_configuration_restored(self):
        svc = Mock()
        svc.wait_for_unit.side_effect = RuntimeError('The OpenLiteSpeed unit is still activating after 60 seconds')
        with self.assertRaisesRegex(RuntimeError, 'still activating'):
            self.failed_reload(svc)
        svc.settled_state.assert_not_called()
        self.assertEqual(svc.reload.call_count, 1)
        svc.change.assert_not_called()

    def test_concurrent_config_edit_is_preserved(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            conf = root / 'conf/httpd_config.conf'
            conf.parent.mkdir()
            conf.write_text('operator edit')
            svc = Mock(root=root)
            svc.state.return_value = svc.prepare_state.return_value = None
            with self.assertRaisesRegex(RuntimeError, 'changed during migration'):
                control.apply_config_changes({str(conf): ('old', 'another edit')}, Mock(), svc)
            self.assertEqual(conf.read_text(), 'operator edit')
            svc.reload.assert_not_called()

    def test_config_reload_preserves_stopped_service(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            conf = root / 'conf/httpd_config.conf'
            conf.parent.mkdir()
            conf.write_text('old')
            svc = Mock(root=root)
            svc.state.return_value = svc.prepare_state.return_value = None
            control.apply_config_changes({str(conf): ('old', 'new')}, Mock(), svc)
            self.assertEqual(conf.read_text(), 'new')
            svc.reload.assert_not_called()
            svc.change.assert_not_called()


class PreviousGenerationTests(unittest.TestCase):
    """A graceful restart leaves the old main and its busy worker running under init."""
    MAIN = b'openlitespeed (lshttpd - main)\x00'

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.binary = self.root / 'bin/openlitespeed'
        self.binary.parent.mkdir()
        self.binary.write_bytes(b'installed core fixture')
        self.proc = self.root / 'proc'
        self.proc.mkdir()
        # Live generation: master 200 with two workers. Old generation: 100 with worker 101.
        self.process(200, 1, '500')
        self.process(201, 200, '501', cmdline=b'openlitespeed (lshttpd - #01)\x00')
        self.process(202, 200, '502', cmdline=b'openlitespeed (lscgid)\x00')
        self.process(100, 1, '300')
        self.process(101, 100, '301', cmdline=b'openlitespeed (lshttpd - #03)\x00')
        self.service = control.OLSService(self.root, self.proc)
        for target in ('controller', 'verify_unit_claims', 'systemd'):
            patcher = patch.object(self.service, target, return_value=None)
            patcher.start()
            self.addCleanup(patcher.stop)
        patcher = patch.object(control, 'run', return_value=SimpleNamespace(
            returncode=0, stdout='litespeed is running with PID 200.'))
        patcher.start()
        self.addCleanup(patcher.stop)
        self.killed = []
        self.service.kill = self.kill

    def process(self, pid, parent, ticks, cmdline=MAIN, group='lshttpd.service', executable=None):
        entry = self.proc / str(pid)
        entry.mkdir()
        (entry / 'comm').write_text('litespeed\n')
        (entry / 'exe').symlink_to(executable or self.binary)
        fields = ['S', str(parent)] + ['0'] * 17 + [ticks]
        (entry / 'stat').write_text('%s (litespeed) %s\n' % (pid, ' '.join(fields)))
        (entry / 'cgroup').write_text('0::/system.slice/' + group + '\n')
        (entry / 'cmdline').write_bytes(cmdline)

    def remove(self, pid):
        for path in (self.proc / str(pid)).iterdir():
            path.unlink()
        (self.proc / str(pid)).rmdir()

    def kill(self, pid, number):
        self.assertEqual(number, control.signal.SIGKILL)
        self.killed.append(pid)
        self.remove(pid)

    def clock(self):
        """Fake monotonic time: every sleep advances it; returns the sleep mock."""
        now = [1000.0]
        patchers = [patch.object(control.time, 'monotonic', side_effect=lambda: now[0]),
                    patch.object(control.time, 'sleep', side_effect=lambda delay: now.__setitem__(0, now[0] + delay))]
        for patcher in patchers:
            patcher.start()
            self.addCleanup(patcher.stop)
        return now

    def test_the_old_generation_is_recognised_and_named(self):
        with self.assertRaises(control.OLSPreviousGeneration) as raised:
            self.service._native_state()
        self.assertEqual(raised.exception.generation, {100: '300', 101: '301'})
        self.assertIn('PIDs 100, 101', str(raised.exception))
        self.service.systemd.assert_called_once_with(200)  # the master is verified first

    def test_anything_that_is_not_an_earlier_generation_of_this_service_stays_unmanaged(self):
        def mutate_parent():
            self.remove(100); self.process(100, 77, '300')
        def mutate_cmdline():
            self.remove(100); self.process(100, 1, '300', cmdline=b'openlitespeed -d\x00')
        def mutate_group():
            self.remove(100); self.process(100, 1, '300', group='lsws.service')
        def mutate_worker_group():
            self.remove(101); self.process(101, 100, '301', group='other.service')
        def mutate_younger():
            self.remove(100); self.process(100, 1, '900')
        def mutate_orphan_worker():
            self.remove(100)
        for name, mutate in [('parent is not init', mutate_parent), ('other command line', mutate_cmdline),
                             ('other service', mutate_group), ('worker in another service', mutate_worker_group),
                             ('started after the master', mutate_younger), ('worker without its main', mutate_orphan_worker)]:
            with self.subTest(name):
                self.setUp()
                mutate()
                with self.assertRaisesRegex(RuntimeError, 'unmanaged OLS process') as raised:
                    self.service._native_state()
                self.assertNotIsInstance(raised.exception, control.OLSPreviousGeneration)

    def test_during_our_stop_an_earlier_generation_beside_the_stopping_master_is_reported_for_ending(self):
        self.service.draining = (200, '500', 'lshttpd.service')
        with self.assertRaises(control.OLSPreviousGeneration) as raised:
            self.service._native_state()
        self.assertEqual(raised.exception.generation, {100: '300', 101: '301'})

    def test_during_our_stop_anything_else_stays_unmanaged(self):
        def other_master():
            self.service.draining = (999, '500', 'lshttpd.service')
        def younger():
            self.remove(100); self.remove(101); self.process(300, 1, '900')
        def other_group():
            self.remove(101); self.process(101, 100, '301', group='other.service')
        for name, mutate in [('a master other than the one being stopped', other_master),
                             ('started after the master being stopped', younger),
                             ('in another control group', other_group)]:
            with self.subTest(name):
                self.setUp()
                self.service.draining = (200, '500', 'lshttpd.service')
                mutate()
                with self.assertRaisesRegex(RuntimeError, 'unmanaged OLS process') as raised:
                    self.service._native_state()
                self.assertNotIsInstance(raised.exception, control.OLSPreviousGeneration)

    def test_workers_and_cgi_daemon_left_under_init_by_a_graceful_restart_are_an_earlier_generation(self):
        # The old main has exited; its busy worker and its CGI daemon were reparented to init.
        self.remove(101); self.remove(100)
        self.process(101, 1, '301', cmdline=b'openlitespeed (lshttpd - #03)\x00')
        self.process(102, 1, '299', cmdline=b'openlitespeed (lscgid)\x00')
        with self.assertRaises(control.OLSPreviousGeneration) as raised:
            self.service._native_state()
        self.assertEqual(raised.exception.generation, {101: '301', 102: '299'})
        self.clock()
        with patch('builtins.print'):
            self.assertEqual(self.service.settled_state()[0], 200)
        self.assertEqual(sorted(self.killed), [101, 102])

    def test_an_orphan_without_an_openlitespeed_title_stays_unmanaged(self):
        self.remove(101); self.remove(100)
        self.process(101, 1, '301', cmdline=b'openlitespeed -d\x00')
        with self.assertRaisesRegex(RuntimeError, 'unmanaged OLS process') as raised:
            self.service._native_state()
        self.assertNotIsInstance(raised.exception, control.OLSPreviousGeneration)

    def test_an_exiting_process_is_waited_for_and_never_killed(self):
        # Caught between exit and reaping: no command line and no control group any more.
        self.remove(101); self.remove(100)
        self.process(101, 1, '301', cmdline=b'')
        (self.proc / '101/cgroup').write_text('')
        now = self.clock()
        start = now[0]

        def check():
            if now[0] - start >= control.OLSService.PREVIOUS_GENERATION_WAIT + 10 and (self.proc / '101').exists():
                self.remove(101)
            return self.service._native_state()
        with patch('builtins.print'):
            self.assertEqual(self.service.settle_previous_generation(check)[0], 200)
        self.assertEqual(self.killed, [])

    def test_a_generation_that_finishes_on_its_own_is_never_killed(self):
        now = self.clock()
        start = now[0]
        calls = []

        def check():
            calls.append(now[0])
            if now[0] - start >= 5:
                for pid in (101, 100):
                    if (self.proc / str(pid)).exists():
                        self.remove(pid)
            return self.service._native_state()

        state = self.service.settle_previous_generation(check)
        self.assertEqual(state[0], 200)
        self.assertEqual(self.killed, [])

    def test_after_the_wait_exactly_the_old_generation_is_ended_and_the_live_one_kept(self):
        now = self.clock()
        start = now[0]
        with patch('builtins.print') as said:
            state = self.service.settled_state()
        self.assertEqual(state[0], 200)
        self.assertEqual(sorted(self.killed), [100, 101])
        self.assertGreaterEqual(now[0] - start, control.OLSService.PREVIOUS_GENERATION_WAIT)
        for pid in (200, 201, 202):
            self.assertTrue((self.proc / str(pid)).exists())
        self.assertIn('PIDs 100, 101', said.call_args[0][0])

    def test_prepare_state_settles_the_old_generation_first(self):
        self.clock()
        with patch.object(control.watchdog, 'inspect_watchdog', return_value=[]), \
                patch.object(control.watchdog, 'prepare_watchdog'), \
                patch.object(self.service, 'verify_mapped_bundle'), patch('builtins.print'):
            state = self.service.prepare_state()
        self.assertEqual(state[0], 200)
        self.assertEqual(sorted(self.killed), [100, 101])

    def swap_before_kill(self, change):
        real_end = self.service._end_previous_generation

        def swapped(generation):
            change()
            return real_end(generation)
        return patch.object(self.service, '_end_previous_generation', side_effect=swapped)

    def test_a_reused_pid_is_not_killed_and_what_remains_stops_the_upgrade(self):
        self.clock()

        def reuse_101():
            # 101 exited and its number now belongs to a process started after the master.
            self.remove(101); self.process(101, 100, '999', cmdline=b'openlitespeed (lshttpd - #03)\x00')

        with self.swap_before_kill(reuse_101), patch('builtins.print'), \
                self.assertRaisesRegex(RuntimeError, 'unmanaged OLS process'):
            self.service.settled_state()
        self.assertEqual(self.killed, [100])
        self.assertTrue((self.proc / '101').exists())

    def test_a_process_whose_binary_changed_is_not_killed(self):
        self.clock()
        foreign = self.root / 'foreign'
        foreign.write_bytes(b'unrelated')

        def other_binary():
            (self.proc / '100/exe').unlink(); (self.proc / '100/exe').symlink_to(foreign)

        with self.swap_before_kill(other_binary), patch('builtins.print'), \
                self.assertRaisesRegex(RuntimeError, 'different or deleted'):
            self.service.settled_state()
        self.assertEqual(self.killed, [101])
        self.assertTrue((self.proc / '100').exists())

    def outside_a_service(self, group='user.slice/user-0.slice/session-7.scope'):
        """Both generations where `lswsctrl start` from a login session leaves OpenLiteSpeed."""
        for pid, parent, ticks in ((200, 1, '500'), (201, 200, '501'), (202, 200, '502'), (100, 1, '300'), (101, 100, '301')):
            self.remove(pid)
            self.process(pid, parent, ticks, group=group)

    def test_an_ols_started_outside_a_service_leaves_its_earlier_generation_in_the_same_session(self):
        # A graceful restart forks the new main from the old one: both sit in the session that started the first.
        self.outside_a_service()
        with self.assertRaises(control.OLSPreviousGeneration) as raised:
            self.service._native_state()
        self.assertEqual(raised.exception.generation, {100: '300', 101: '301'})

    def test_outside_a_service_an_earlier_generation_in_another_session_stays_unmanaged(self):
        self.outside_a_service()
        for pid, parent, ticks in ((100, 1, '300'), (101, 100, '301')):
            self.remove(pid)
            self.process(pid, parent, ticks, group='user.slice/user-0.slice/session-9.scope')
        with self.assertRaisesRegex(RuntimeError, 'unmanaged OLS process') as raised:
            self.service._native_state()
        self.assertNotIsInstance(raised.exception, control.OLSPreviousGeneration)

    def test_beside_a_master_that_another_service_owns_nothing_is_a_generation(self):
        self.outside_a_service(group='other.service')
        with self.assertRaisesRegex(RuntimeError, 'unmanaged OLS process') as raised:
            self.service._native_state()
        self.assertNotIsInstance(raised.exception, control.OLSPreviousGeneration)

    def test_the_refusal_names_what_was_found_and_the_next_step(self):
        self.remove(100)
        self.process(100, 77, '300', cmdline=b'openlitespeed\x00-d\x00')
        with self.assertRaises(RuntimeError) as raised:
            self.service._native_state()
        self.assertEqual(
            'An unmanaged OLS process is also running: '
            'PID 100 (parent 77, openlitespeed -d, /system.slice/lshttpd.service); '
            'PID 101 (parent 100, openlitespeed (lshttpd - #03), /system.slice/lshttpd.service). '
            'The running server is main PID 200 (/system.slice/lshttpd.service). If these are left over from an '
            'earlier restart of OpenLiteSpeed, end them (kill -9 100 101) and run the upgrade again',
            str(raised.exception))

    def test_the_refusal_stays_short_when_many_processes_are_found(self):
        self.remove(100)
        self.process(100, 77, '300')
        for last, more, command in ((123, 20, 'end them (kill -9 100 101 102 '), (139, 36, 'end them and run')):
            for pid in range(102, last + 1):
                if not (self.proc / str(pid)).exists():
                    self.process(pid, 100, '3%d' % pid, cmdline=b'openlitespeed (lshttpd - #%d)\x00' % pid,
                                 group='lshttpd.service/' + 'x' * 200)
            with self.assertRaises(RuntimeError) as raised:
                self.service._native_state()
            message = str(raised.exception)
            self.assertLess(len(message), 900)
            self.assertIn('; and %d more. The running server is main PID 200' % more, message)
            self.assertIn(command, message)
            self.assertTrue(message.endswith(' and run the upgrade again'))

    def test_a_process_that_vanished_while_it_was_being_described_is_still_named(self):
        self.remove(100)
        self.process(100, 77, '300')
        (self.proc / '100/cmdline').unlink()
        (self.proc / '100/cgroup').unlink()
        with self.assertRaisesRegex(RuntimeError, r'PID 100 \(parent 77, exiting, unknown control group\)'):
            self.service._native_state()

    def test_a_different_control_group_under_the_same_unit_is_not_the_same_service(self):
        self.remove(100)
        self.process(100, 1, '300', group='lshttpd.service/other')
        with self.assertRaisesRegex(RuntimeError, 'unmanaged OLS process'):
            self.service._native_state()

    def test_a_query_never_waits_or_kills(self):
        with patch.object(control.time, 'sleep', side_effect=AssertionError('a query must not wait')):
            with self.assertRaises(control.OLSPreviousGeneration):
                self.service.settled_state(retire_previous=False)
        self.assertEqual(self.killed, [])

    def test_a_generation_left_by_a_restart_during_the_wait_gets_its_own_full_wait(self):
        now = self.clock()
        start = now[0]
        restarted = []

        def check():
            if not restarted and now[0] - start >= 59:
                # The panel restarts OLS: 200's generation drains under init, 400 is the new master.
                restarted.append(True)
                for pid in (100, 101):
                    self.remove(pid)
                self.remove(200); self.process(200, 1, '500')
                self.process(400, 1, '700')
                for pid in (201, 202):
                    self.remove(pid)
                self.process(201, 200, '501', cmdline=b'openlitespeed (lshttpd - #01)\x00')
                control.run.return_value = SimpleNamespace(stdout='litespeed is running with PID 400.')
            return self.service._native_state()

        with patch('builtins.print'):
            state = self.service.settle_previous_generation(check)
        self.assertEqual(state[0], 400)
        self.assertEqual(sorted(self.killed), [200, 201])
        self.assertGreaterEqual(now[0] - start, 59 + control.OLSService.PREVIOUS_GENERATION_WAIT)

    def test_a_kill_that_is_refused_stops_the_upgrade_clearly(self):
        self.clock()
        self.service.kill = Mock(side_effect=PermissionError('not permitted'))
        with patch('builtins.print'), self.assertRaisesRegex(RuntimeError, 'Cannot end previous OpenLiteSpeed process'):
            self.service.settled_state()

    def test_the_masters_unit_checks_come_before_the_previous_generation_signal(self):
        self.service.verify_unit_claims.side_effect = RuntimeError('OLS unit claim mismatch')
        with self.assertRaisesRegex(RuntimeError, 'unit claim mismatch') as raised:
            self.service._native_state()
        self.assertNotIsInstance(raised.exception, control.OLSPreviousGeneration)

    def test_an_older_generation_waits_until_a_newer_one_is_also_old_enough(self):
        now = self.clock()
        start = now[0]
        restarted = []

        def check():
            if not restarted and now[0] - start >= 59:
                # Another restart: 200's generation drains under init beside 100's, 400 is the new master.
                restarted.append(True)
                self.remove(200); self.process(200, 1, '500')
                self.remove(202)
                self.process(400, 1, '700')
                control.run.return_value = SimpleNamespace(stdout='litespeed is running with PID 400.')
            return self.service._native_state()

        with patch('builtins.print'):
            state = self.service.settle_previous_generation(check)
        self.assertEqual(state[0], 400)
        self.assertEqual(sorted(self.killed), [100, 101, 200, 201])
        self.assertGreaterEqual(now[0] - start, 59 + control.OLSService.PREVIOUS_GENERATION_WAIT)

    def test_a_kill_without_effect_is_sent_once_and_the_wait_is_bounded(self):
        now = self.clock()
        start = now[0]
        self.service.kill = Mock()  # the processes stay, as in uninterruptible sleep
        with patch('builtins.print') as said, self.assertRaises(control.OLSPreviousGeneration):
            self.service.settled_state()
        self.assertEqual(sorted(call[0][0] for call in self.service.kill.call_args_list), [100, 101])
        self.assertEqual(said.call_count, 1)
        self.assertGreaterEqual(now[0] - start, 3 * control.OLSService.PREVIOUS_GENERATION_WAIT)

    def test_systemd_still_naming_the_earlier_main_is_accepted_only_beside_that_generation(self):
        # systemd 239 (AlmaLinux 8) keeps MainPID on the old main after a graceful restart.
        def claims(pid, owner=None):
            if pid != 100:
                raise RuntimeError('Conflicting OLS systemd manager or PID')
        self.service.verify_unit_claims.side_effect = claims
        self.service.systemd.side_effect = claims
        with self.assertRaises(control.OLSPreviousGeneration):
            self.service._native_state()
        # Once that generation is gone, the same claim no longer fits the live master.
        for pid in (101, 100):
            self.remove(pid)
        with self.assertRaisesRegex(RuntimeError, 'Conflicting OLS systemd manager or PID'):
            self.service._native_state()

    def test_systemd_naming_some_other_pid_still_refuses(self):
        def claims(pid, owner=None):
            raise RuntimeError('Conflicting OLS systemd manager or PID')
        self.service.verify_unit_claims.side_effect = claims
        with self.assertRaisesRegex(RuntimeError, 'Conflicting OLS systemd manager or PID') as raised:
            self.service._native_state()
        self.assertNotIsInstance(raised.exception, control.OLSPreviousGeneration)


class StopBesideEarlierGenerationTests(unittest.TestCase):
    """The upgrade stops OLS shortly after a graceful restart (3.0.19 gate, AlmaLinux 9, 24 Nov 2026).

    The vendor unit stops with KillMode=none and `lswsctrl delay-stop`: systemctl
    returns at once and OpenLiteSpeed ends by itself about two seconds later. The
    old main's CGI daemon, left under init by the restart, was seen beside the master
    being stopped, and the upgrade refused with "An unmanaged OLS process is also running".
    """
    setUp = PreviousGenerationTests.setUp
    process = PreviousGenerationTests.process
    remove = PreviousGenerationTests.remove
    kill = PreviousGenerationTests.kill

    def stop(self, during_stop, after_master):
        """change('stop') on master 200: during_stop() as systemctl returns (the master is still
        counting down); at the first pause the master exits and after_master() leaves what remains."""
        for pid in (100, 101):
            self.remove(pid)
        with patch.object(control.watchdog, 'inspect_watchdog', return_value=[]):
            original = self.service.state()
        steps = [lambda: (self.master_exits(), after_master())]

        def systemctl(command, **options):
            self.assertEqual(command, ['systemctl', 'stop', 'lshttpd.service'])
            during_stop()
            return SimpleNamespace(returncode=0)

        def pause(delay):
            if steps:
                steps.pop(0)()
        with patch.object(control.watchdog, 'inspect_watchdog', return_value=[]), \
                patch.object(self.service, 'verify_mapped_bundle'), \
                patch.object(control.subprocess, 'run', side_effect=systemctl), \
                patch.object(control.time, 'sleep', side_effect=pause), patch('builtins.print'):
            return self.service.change('stop', original)

    def master_exits(self):
        for pid in (200, 201, 202):
            if (self.proc / str(pid)).exists():
                self.remove(pid)
        control.run.return_value = SimpleNamespace(stdout='litespeed is not running.')

    def test_the_earlier_generations_cgi_daemon_is_ended_with_the_stop(self):
        def old_cgid():
            self.process(150, 1, '400', cmdline=b'openlitespeed (lscgid)\x00')
        self.assertIsNone(self.stop(old_cgid, lambda: None))
        self.assertEqual(self.killed, [150])

    def test_an_earlier_worker_still_there_after_the_master_exited_is_ended_too(self):
        def old_worker_after_exit():
            self.process(150, 1, '400', cmdline=b'openlitespeed (lshttpd - #02)\x00')
        self.assertIsNone(self.stop(lambda: None, old_worker_after_exit))
        self.assertEqual(self.killed, [150])

    def test_a_process_younger_than_the_stopping_master_still_refuses(self):
        def newer():
            self.process(150, 1, '900', cmdline=b'openlitespeed (lscgid)\x00')
        # A CGI daemon under init is first looked at again (it may be a PHP helper that is ending,
        # see test_ols_application_helpers); meanwhile the master exits, so the refusal comes from the stop.
        with self.assertRaisesRegex(RuntimeError, 'unmanaged OLS process|unverified OLS process appeared during shutdown'):
            self.stop(newer, lambda: None)
        self.assertEqual(self.killed, [])

    def test_after_the_master_exited_an_unknown_process_still_refuses(self):
        def newer_after_exit():
            self.process(150, 1, '900', cmdline=b'openlitespeed (lshttpd - #01)\x00')
        with self.assertRaisesRegex(RuntimeError, 'unverified OLS process appeared during shutdown'):
            self.stop(lambda: None, newer_after_exit)
        self.assertEqual(self.killed, [])

    def restart_during_stop(self, restarts, group='lshttpd.service'):
        """change('stop') on master 200 while `systemctl restart lsws` runs during the countdown `restarts` times."""
        for pid in (100, 101):
            self.remove(pid)
        with patch.object(control.watchdog, 'inspect_watchdog', return_value=[]):
            original = self.service.state()
        stops = []

        def systemctl(command, **options):
            self.assertEqual(command, ['systemctl', 'stop', 'lshttpd.service'])
            stops.append(command)
            if len(stops) <= restarts:
                # SIGUSR1 to the main still counting down: it and its workers end, its CGI
                # daemon is left under init, and a new main takes over (as on AlmaLinux 9).
                old, new = (200, 300) if len(stops) == 1 else (300, 400)
                for pid in (old, old + 1):
                    if (self.proc / str(pid)).exists():
                        self.remove(pid)
                if (self.proc / '202').exists():
                    self.remove(202)
                self.process(old + 2, 1, '%d' % (int(old) * 3 + 2), cmdline=b'openlitespeed (lscgid)\x00')
                self.process(new, 1, '%d' % (new * 3), group=group)
                self.process(new + 1, new, '%d' % (new * 3 + 1), cmdline=b'openlitespeed (lshttpd - #01)\x00', group=group)
                control.run.return_value = SimpleNamespace(returncode=0, stdout='litespeed is running with PID %d.' % new)
                getattr(self, 'marker', []).append(True)
            return SimpleNamespace(returncode=0)

        def pause(delay):
            leftovers = [pid for pid in (202, 302) if (self.proc / str(pid)).exists()]
            if leftovers:
                self.remove(leftovers[0])  # the stopped instance's CGI daemon finishes
            elif len(stops) > restarts:
                for pid in sorted(int(entry.name) for entry in self.proc.iterdir()):
                    self.remove(pid)
                control.run.return_value = SimpleNamespace(returncode=0, stdout='litespeed is not running.')
        with patch.object(control.watchdog, 'inspect_watchdog', return_value=[]), \
                patch.object(self.service, 'verify_mapped_bundle'), \
                patch.object(control.subprocess, 'run', side_effect=systemctl), \
                patch.object(control.time, 'sleep', side_effect=pause), patch('builtins.print') as said:
            return self.service.change('stop', original), stops, said

    def test_a_restart_during_the_stop_is_stopped_once_more(self):
        # 3.0.19 gate, AlmaLinux 9: "An unmanaged OLS process is also running" two seconds into the stop.
        result, stops, said = self.restart_during_stop(1)
        self.assertIsNone(result)
        self.assertEqual(2, len(stops))
        self.assertEqual([], self.killed)
        self.assertIn('OpenLiteSpeed was started again (main PID 300) while the upgrade was stopping it; '
                      'stopping it once more', said.call_args_list[0][0][0])

    def test_a_second_restart_during_the_stop_refuses_with_its_reason(self):
        with self.assertRaisesRegex(RuntimeError, r'started again \(main PID 400\) while the upgrade was stopping it, '
                                                  r'and again after the upgrade stopped it once more; nothing was replaced'):
            self.restart_during_stop(2)

    def test_a_newer_master_outside_the_stopping_unit_is_not_taken_for_a_restart(self):
        # The old CGI daemon under init is looked at again first (see the test above); by then it has ended
        # and the newer master's own unit is refused.
        with self.assertRaisesRegex(RuntimeError, 'unmanaged OLS process|unrecognized systemd service owns the OLS master: other.service') as raised:
            self.restart_during_stop(1, group='other.service')
        self.assertNotIsInstance(raised.exception, control.OLSStartedDuringStop)

    def test_the_units_own_start_job_is_waited_for_before_the_second_stop(self):
        answers = iter(['ActiveState=activating\n', 'ActiveState=activating\n', 'ActiveState=active\n'])
        asked = []

        def systemctl_show(arguments, timeout=30):
            asked.append(arguments)
            return SimpleNamespace(returncode=0, stdout=next(answers))
        self.service.unit = 'lshttpd.service'
        with patch.object(control, 'run', side_effect=systemctl_show), \
                patch.object(control.time, 'sleep') as sleep:
            self.service.wait_for_unit()
        self.assertEqual(3, len(asked))
        self.assertEqual(['systemctl', 'show', 'lshttpd.service', '--property=ActiveState'], asked[0])
        self.assertEqual(2, sleep.call_count)

    def test_a_unit_job_that_does_not_end_refuses(self):
        self.service.unit = 'lshttpd.service'
        now = [0.0]
        with patch.object(control, 'run', return_value=SimpleNamespace(returncode=0, stdout='ActiveState=deactivating\n')), \
                patch.object(control.time, 'monotonic', side_effect=lambda: now[0]), \
                patch.object(control.time, 'sleep', side_effect=lambda delay: now.__setitem__(0, now[0] + delay)):
            with self.assertRaisesRegex(RuntimeError, 'still deactivating after 60 seconds'):
                self.service.wait_for_unit()

    def test_the_restart_marker_of_the_racing_restart_is_waited_for(self):
        # The graceful restart's marker (about 0.1 s) is seen by the first check after the race.
        marker = []
        self.marker = marker

        def controller():
            if marker:
                marker.pop()
                raise control.OLSRestarting(control.RESTARTING % '/usr/local/lsws/admin/tmp/.restart')
        self.service.controller.side_effect = controller
        result, stops, said = self.restart_during_stop(1)
        self.assertIsNone(result)
        self.assertEqual(2, len(stops))

    def test_outside_a_stop_the_restart_marker_still_refuses_and_settling_waits_for_it(self):
        calls = []

        def controller():
            calls.append(1)
            if len(calls) == 1:
                raise control.OLSRestarting(control.RESTARTING % '/usr/local/lsws/admin/tmp/.restart')
        self.service.controller.side_effect = controller
        with self.assertRaisesRegex(RuntimeError, 'restart marker'):
            self.service.state()
        calls.clear()
        for pid in (100, 101):
            self.remove(pid)
        with patch.object(control.time, 'sleep'), \
                patch.object(control.watchdog, 'inspect_watchdog', return_value=[]):
            self.assertEqual(200, self.service.settled_state()[0])
        self.assertEqual(2, len(calls))


class StartCommandSideEffectTests(unittest.TestCase):
    """What the vendor start command would run beside OpenLiteSpeed is refused by name.

    Until 27 Nov 2026 one sentence, "An OLS restart marker, trial hook or watchdog
    is active", stood for three different findings, and an administrator who met
    it (Facebook group, 27 Nov 2026) could not tell which one, or what to do.
    """
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        (self.root / 'bin').mkdir()
        (self.root / 'admin/tmp').mkdir(parents=True)
        (self.root / 'bin/openlitespeed').write_bytes(b'core')
        (self.root / 'bin/lswsctrl').write_bytes(b'vendor-controller')
        (self.root / 'bin/lsws_env').write_bytes(b'environment')
        hashes = {b'vendor-controller': next(iter(control.CONTROLLER_HASHES)), b'environment': control.ENV_HASH}
        for patcher in (patch.object(control, 'digest', lambda path: hashes.get(Path(path).read_bytes(), 'unknown')),
                        patch.dict(os.environ)):
            patcher.start()
            self.addCleanup(patcher.stop)
        os.environ.pop('WSWATCH', None)
        self.service = control.OLSService(self.root)

    def refusal(self):
        with self.assertRaises(RuntimeError) as caught:
            self.service.controller()
        return caught.exception

    def test_the_vendor_controller_alone_is_accepted(self):
        self.assertIsNone(self.service.controller())

    def test_a_trial_key_hook_is_refused_with_its_path_and_the_command_that_removes_it(self):
        hook = self.root / 'bin/get_trial_key.sh'
        for create in (lambda: hook.write_bytes(b''), lambda: hook.symlink_to('missing')):
            create()
            error = self.refusal()
            self.assertNotIsInstance(error, control.OLSRestarting)  # never waited for
            self.assertIn('%s exists' % hook, str(error))
            self.assertIn('(mv %s /root/)' % hook, str(error))
            self.assertIn('run the upgrade again', str(error))
            self.assertNotIn('restart marker', str(error))
            self.assertNotIn('watchdog', str(error))
            hook.unlink()
        self.assertIsNone(self.service.controller())

    def test_the_watchdog_variable_is_refused_by_name(self):
        os.environ['WSWATCH'] = '1'
        error = self.refusal()
        self.assertNotIsInstance(error, control.OLSRestarting)
        self.assertIn('WSWATCH', str(error))
        self.assertIn('(unset WSWATCH)', str(error))
        self.assertNotIn('trial', str(error))
        self.assertNotIn('restart marker', str(error))
        # Any value refuses, as before; the sentence says which value the vendor command acts on.
        os.environ['WSWATCH'] = '0'
        self.assertIn('with WSWATCH=1 the start command', str(self.refusal()))

    def test_the_restart_marker_is_a_restart_in_progress_and_is_named(self):
        marker = self.root / 'admin/tmp/.restart'
        marker.write_bytes(b'')
        error = self.refusal()
        self.assertIsInstance(error, control.OLSRestarting)
        self.assertIn('restart marker %s exists' % marker, str(error))
        self.assertIn('Run the upgrade again in a minute', str(error))  # a single look names the next step too
        self.assertNotIn('trial', str(error))
        self.assertNotIn('watchdog', str(error))
        marker.unlink()
        self.assertIsNone(self.service.controller())

    def test_the_hook_is_reported_before_a_restart_marker(self):
        # The marker goes away by itself; the hook never does.
        (self.root / 'admin/tmp/.restart').write_bytes(b'')
        (self.root / 'bin/get_trial_key.sh').write_bytes(b'')
        self.assertNotIsInstance(self.refusal(), control.OLSRestarting)

    def test_an_unknown_controller_is_still_refused_first(self):
        (self.root / 'bin/lswsctrl').write_bytes(b'another controller')
        (self.root / 'bin/get_trial_key.sh').write_bytes(b'')
        self.assertIn('cannot be verified', str(self.refusal()))


class RestartInProgressTests(unittest.TestCase):
    """A graceful restart by something else is waited for wherever the upgrade first looks at the service.

    prepare_state() is the first inspection of the bundle transaction and of every
    configuration migration. It refused the whole upgrade (status 78) when the
    restart marker happened to exist at that instant, while settled_state() waited.
    """
    setUp = PreviousGenerationTests.setUp
    process = PreviousGenerationTests.process
    remove = PreviousGenerationTests.remove
    kill = PreviousGenerationTests.kill
    clock = PreviousGenerationTests.clock
    MARKER = 'OpenLiteSpeed is restarting: its restart marker /usr/local/lsws/admin/tmp/.restart exists'

    def prepare(self):
        for pid in (100, 101):
            self.remove(pid)
        with patch.object(control.watchdog, 'inspect_watchdog', return_value=[]), \
                patch.object(control.watchdog, 'prepare_watchdog'), \
                patch.object(self.service, 'verify_mapped_bundle'), patch('builtins.print'):
            return self.service.prepare_state()

    def restarting(self, checks):
        """The marker is there for the first `checks` inspections (None: it never goes)."""
        seen = []

        def controller():
            seen.append(1)
            if checks is None or len(seen) <= checks:
                raise control.OLSRestarting(self.MARKER)
        self.service.controller.side_effect = controller
        return seen

    def test_prepare_state_waits_for_a_restart_in_progress(self):
        now = self.clock()
        self.restarting(3)
        self.assertEqual(200, self.prepare()[0])
        self.assertEqual(1000.75, now[0])  # three pauses of a quarter second
        self.assertEqual([], self.killed)

    def test_a_marker_that_stays_refuses_after_the_wait_and_names_the_next_step(self):
        now = self.clock()
        seen = self.restarting(None)
        with self.assertRaises(control.OLSRestarting) as caught:
            self.prepare()
        self.assertEqual(1000.0 + control.OLSService.RESTART_WAIT, now[0])
        self.assertEqual(81, len(seen))
        message = str(caught.exception)
        self.assertIn('did not finish within 20 seconds', message)
        self.assertIn(control.RESTARTING % self.service.restart_marker(), message)
        self.assertNotIn('in a minute', message)
        self.assertIn('systemctl restart lsws', message)
        self.assertIn('run the upgrade again', message)
        self.assertEqual([], self.killed)

    def test_a_restart_first_seen_after_the_wait_for_an_earlier_generation_gets_its_own_wait(self):
        # The 20 seconds count from the moment the marker is first seen. Counted from the first
        # look, a restart met after the minute an earlier generation is given would be refused at
        # once, with "did not finish within 20 seconds" for a restart that had just begun.
        now = self.clock()
        seen = []

        def controller():
            if self.killed:  # the earlier generation has just been ended
                seen.append(now[0])
                if len(seen) <= 3:
                    raise control.OLSRestarting(self.MARKER)
        self.service.controller.side_effect = controller
        with patch.object(control.watchdog, 'inspect_watchdog', return_value=[]), \
                patch.object(control.watchdog, 'prepare_watchdog'), \
                patch.object(self.service, 'verify_mapped_bundle'), patch('builtins.print'):
            self.assertEqual(200, self.service.prepare_state()[0])
        self.assertEqual([100, 101], sorted(self.killed))
        self.assertGreaterEqual(seen[0], 1000.0 + control.OLSService.PREVIOUS_GENERATION_WAIT)
        self.assertEqual(.75, seen[3] - seen[0])  # three pauses of a quarter second, then it went on

    def test_settling_gives_the_same_reason_after_its_wait(self):
        self.clock()
        self.restarting(None)
        for pid in (100, 101):
            self.remove(pid)
        with patch.object(control.watchdog, 'inspect_watchdog', return_value=[]):
            with self.assertRaisesRegex(control.OLSRestarting, 'did not finish within 20 seconds .*systemctl restart lsws'):
                self.service.settled_state()
            # A single look still reports the marker as it is, at once.
            with self.assertRaisesRegex(control.OLSRestarting, '^OpenLiteSpeed is restarting'):
                self.service.state()

    def test_anything_else_is_never_waited_for(self):
        now = self.clock()
        self.service.controller.side_effect = RuntimeError('/usr/local/lsws/bin/get_trial_key.sh exists.')
        with self.assertRaisesRegex(RuntimeError, 'get_trial_key.sh exists') as caught:
            self.prepare()
        self.assertNotIsInstance(caught.exception, control.OLSRestarting)
        self.assertEqual(1000.0, now[0])

    def test_workers_that_remain_are_still_reported_as_before(self):
        self.clock()
        for pid in (100, 101):
            self.remove(pid)
        with patch.object(self.service, 'state', side_effect=control.OLSWorkersRemain('OLS status missed a running process')):
            with self.assertRaisesRegex(control.OLSWorkersRemain, '^OLS status missed a running process$'):
                self.service.settled_state()


class SupervisedOutsideUnitTests(unittest.TestCase):
    """A master in the panel's old sudo session that the vendor unit names as its MainPID.

    Releases before 3.0.9 restarted OpenLiteSpeed with lswsctrl from the Version
    Management page; the unit (Restart=on-failure) then signalled that master and
    systemd read it from the PID file. Control groups as recorded on AlmaLinux 8.10
    (systemd 239, 27 Nov 2026) after that page was used on CyberPanel 3.0.1.
    """
    SESSION = ('12:freezer:/\n11:hugetlb:/\n10:memory:/user.slice/user-0.slice/session-c4.scope\n'
               '9:net_cls,net_prio:/\n8:blkio:/user.slice\n7:rdma:/\n6:perf_event:/\n5:cpuset:/\n'
               '4:pids:/user.slice/user-0.slice/session-c4.scope\n3:cpu,cpuacct:/\n2:devices:/user.slice\n'
               '1:name=systemd:/user.slice/user-0.slice/session-c4.scope\n')
    SERVICE = SESSION.replace('/user.slice/user-0.slice/session-c4.scope', '/system.slice/lshttpd.service')

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.binary = self.root / 'bin/openlitespeed'
        self.binary.parent.mkdir()
        self.binary.write_bytes(b'installed core fixture')
        self.proc = self.root / 'proc'
        self.proc.mkdir()
        self.process(123, 1, '11')
        self.process(124, 123, '22')
        self.service = control.OLSService(self.root, self.proc)
        # What systemd reports for the unit, under each of its names.
        self.units = {'lshttpd.service': ('active', '123')}
        self.status = 'litespeed is running with PID 123.'
        for target in ('controller', 'systemd'):
            patcher = patch.object(self.service, target, return_value=None)
            patcher.start()
            self.addCleanup(patcher.stop)
        for patcher in (patch.object(control, 'run', side_effect=self.answer),
                        patch.object(Path, 'is_dir', return_value=True)):
            patcher.start()
            self.addCleanup(patcher.stop)

    def process(self, pid, parent, ticks, cgroup=None):
        entry = self.proc / str(pid)
        entry.mkdir()
        (entry / 'comm').write_text('litespeed\n')
        (entry / 'exe').symlink_to(self.binary)
        fields = ['S', str(parent)] + ['0'] * 17 + [ticks]
        (entry / 'stat').write_text('%s (litespeed) %s\n' % (pid, ' '.join(fields)))
        (entry / 'cgroup').write_text(self.SESSION if cgroup is None else cgroup)
        (entry / 'cmdline').write_bytes(b'openlitespeed (lshttpd - main)\x00')

    def remove(self, pid):
        for path in (self.proc / str(pid)).iterdir():
            path.unlink()
        (self.proc / str(pid)).rmdir()

    def answer(self, command, timeout=30):
        if command[:2] == ['systemctl', 'show']:
            # lsws.service and openlitespeed.service are other names of lshttpd.service.
            name = command[2] if command[2] in self.units else 'lshttpd.service'
            state, main = self.units[name]
            return SimpleNamespace(returncode=0, stdout='Id=%s\nLoadState=loaded\nActiveState=%s\nMainPID=%s\n'
                                   % (name, state, main))
        self.assertEqual(command, [str(self.service.control), 'status'])
        return SimpleNamespace(returncode=0, stdout=self.status)

    def test_the_unit_that_names_the_master_manages_it(self):
        self.assertEqual(self.service._native_state(), (123, '11', 'lshttpd.service'))
        self.assertEqual(self.service.unit, 'lshttpd.service')
        self.service.systemd.assert_called_once_with(123)

    def test_it_is_stopped_through_that_unit_and_waited_for_like_any_other(self):
        original = self.service._native_state()
        polls = []

        def stop(command, **kwargs):
            self.assertEqual(command, ['systemctl', 'stop', 'lshttpd.service'])
            # KillMode=none: systemd reports the unit stopped at once and forgets the main,
            # while OpenLiteSpeed is still counting down.
            self.units['lshttpd.service'] = ('inactive', '0')
            return SimpleNamespace(returncode=0)

        def drain(delay):
            polls.append(delay)
            if len(polls) == 1:      # the master ends first; its worker is left under init
                self.remove(123)
                self.status = 'litespeed is not running.'
                stat_file = self.proc / '124/stat'
                stat_file.write_text(stat_file.read_text().replace(') S 123 ', ') S 1 '))
            elif len(polls) == 2:
                self.remove(124)

        with patch.object(control.watchdog, 'inspect_watchdog', return_value=[]), \
                patch.object(self.service, 'verify_mapped_bundle'), \
                patch.object(control.subprocess, 'run', side_effect=stop), \
                patch.object(control.time, 'sleep', side_effect=drain):
            self.assertIsNone(self.service.change('stop', original))
        self.assertEqual(polls, [.25, .25])
        self.service.systemd.assert_called_with(None)
        # The unit's own start then puts the new master into the unit's control group.
        self.process(130, 1, '33', cgroup=self.SERVICE)
        self.status = 'litespeed is running with PID 130.'
        self.units['lshttpd.service'] = ('active', '130')
        self.assertEqual(self.service._native_state(), (130, '33', 'lshttpd.service'))

    def test_a_worker_of_another_service_still_refuses_the_stop(self):
        original = self.service._native_state()

        def stop(command, **kwargs):
            self.units['lshttpd.service'] = ('inactive', '0')
            self.remove(123)
            self.status = 'litespeed is not running.'
            (self.proc / '124/cgroup').write_text(self.SESSION.replace(
                '/user.slice/user-0.slice/session-c4.scope', '/system.slice/other.service'))
            return SimpleNamespace(returncode=0)

        with patch.object(control.watchdog, 'inspect_watchdog', return_value=[]), \
                patch.object(self.service, 'verify_mapped_bundle'), \
                patch.object(control.subprocess, 'run', side_effect=stop), \
                patch.object(control.time, 'sleep'), \
                self.assertRaisesRegex(RuntimeError, 'other.service'):
            self.service.change('stop', original)

    def test_a_master_no_unit_names_stays_a_manual_instance(self):
        self.units['lshttpd.service'] = ('inactive', '0')
        self.assertEqual(self.service._native_state(), (123, '11', None))
        self.assertIsNone(self.service.unit)

    def test_a_unit_that_names_another_process_is_still_refused(self):
        self.units['lshttpd.service'] = ('active', '999')
        with self.assertRaisesRegex(RuntimeError, 'manager or PID'):
            self.service._native_state()

    def test_two_units_naming_the_master_are_still_refused(self):
        self.units['lsws.service'] = ('active', '123')
        with self.assertRaisesRegex(RuntimeError, 'disagree'):
            self.service._native_state()

    def test_a_unit_that_is_still_starting_reloading_or_failed_is_refused(self):
        for state in ('activating', 'reloading', 'deactivating', 'failed'):
            self.units['lshttpd.service'] = (state, '123')
            with self.assertRaisesRegex(RuntimeError, 'manager or PID'):
                self.service._native_state()
        self.assertIsNone(self.service.unit)

    clock = PreviousGenerationTests.clock

    def restarted_gracefully(self):
        """`lswsctrl restart` (the panel's cron job runs it after an .htaccess change): the new main 140
        is forked by 123 in the same session; 123 and its worker still serve one slow download. systemd
        keeps naming 123 until it exits. As recorded on Ubuntu 22.04 (systemd 249), 6 Dec 2026, where the
        upgrade refused with "An unmanaged OLS process is also running"."""
        self.process(140, 1, '44')
        self.process(141, 140, '45')
        self.status = 'litespeed is running with PID 140.'
        self.killed = []

        def kill(pid, number):
            self.assertEqual(number, control.signal.SIGKILL)
            self.killed.append(pid)
            self.remove(pid)
            if pid == 123 and self.units['lshttpd.service'] == ('active', '123'):
                self.units['lshttpd.service'] = ('active', '140')  # systemd reads the PID file again
        self.service.kill = kill

    def test_an_earlier_generation_beside_it_is_recognised(self):
        self.restarted_gracefully()
        with self.assertRaises(control.OLSPreviousGeneration) as raised:
            self.service._native_state()
        self.assertEqual(raised.exception.generation, {123: '11', 124: '22'})
        self.assertEqual(self.service.unit, 'lshttpd.service')
        self.assertEqual(self.killed, [])

    def test_the_earlier_generation_is_waited_for_then_ended_and_the_live_one_kept(self):
        self.restarted_gracefully()
        now = self.clock()
        start = now[0]
        with patch.object(control.watchdog, 'inspect_watchdog', return_value=[]), patch('builtins.print') as said:
            state = self.service.settled_state()
        self.assertEqual(state, (140, '44', 'lshttpd.service'))
        self.assertEqual(sorted(self.killed), [123, 124])
        self.assertGreaterEqual(now[0] - start, control.OLSService.PREVIOUS_GENERATION_WAIT)
        self.assertTrue((self.proc / '141').exists())
        self.assertIn('PIDs 123, 124', said.call_args[0][0])
        self.assertTrue(self.service.outside_its_unit(state))

    def test_an_earlier_generation_that_finishes_on_its_own_is_never_ended(self):
        self.restarted_gracefully()
        now = self.clock()
        start = now[0]

        def check():
            if now[0] - start >= 5 and (self.proc / '123').exists():
                self.remove(124)
                self.remove(123)
                self.units['lshttpd.service'] = ('active', '140')
            return self.service._native_state()
        self.assertEqual(self.service.settle_previous_generation(check), (140, '44', 'lshttpd.service'))
        self.assertEqual(self.killed, [])

    def test_beside_an_earlier_generation_a_unit_that_names_neither_main_is_still_refused(self):
        self.restarted_gracefully()
        self.units['lshttpd.service'] = ('active', '999')
        with self.assertRaisesRegex(RuntimeError, 'manager or PID') as raised:
            self.service._native_state()
        self.assertNotIsInstance(raised.exception, control.OLSPreviousGeneration)

    def test_beside_a_manual_instance_the_earlier_generation_is_recognised_too(self):
        self.restarted_gracefully()
        self.units['lshttpd.service'] = ('inactive', '0')
        self.clock()
        with patch.object(control.watchdog, 'inspect_watchdog', return_value=[]), patch('builtins.print'):
            self.assertEqual(self.service.settled_state(), (140, '44', None))
        self.assertEqual(sorted(self.killed), [123, 124])
        self.assertIsNone(self.service.unit)

    def test_what_is_not_an_earlier_generation_of_it_stays_unmanaged_and_is_named(self):
        other_session = self.SESSION.replace('session-c4.scope', 'session-c9.scope')
        cases = [('in another session', lambda: self.process(110, 1, '5', cgroup=other_session),
                  r'PID 110 \(parent 1, openlitespeed \(lshttpd - main\), /user.slice/user-0.slice/session-c9.scope\)'),
                 ('inside the unit', lambda: self.process(110, 1, '5', cgroup=self.SERVICE),
                  r'PID 110 \(parent 1, openlitespeed \(lshttpd - main\), /system.slice/lshttpd.service\)'),
                 ('parent is not init', lambda: self.process(110, 77, '5'), r'PID 110 \(parent 77, '),
                 ('started after the master', lambda: self.process(110, 1, '99'), r'PID 110 \(parent 1, ')]
        for name, add, named in cases:
            with self.subTest(name):
                self.setUp()
                add()
                with self.assertRaisesRegex(RuntimeError, 'An unmanaged OLS process is also running: ' + named) as raised:
                    self.service._native_state()
                self.assertNotIsInstance(raised.exception, control.OLSPreviousGeneration)
                self.assertIn('The running server is main PID 123 (/user.slice/user-0.slice/session-c4.scope). ',
                              str(raised.exception))
                self.assertIn('(kill -9 110) and run the upgrade again', str(raised.exception))

    def drained(self, master_group, worker_group):
        """Stop a master whose control group is master_group; its known worker is then found in worker_group."""
        for pid in (123, 124):
            (self.proc / str(pid) / 'cgroup').write_text(master_group)
        original = self.service._native_state()

        def stop(command, **kwargs):
            self.units['lshttpd.service'] = ('inactive', '0')
            self.remove(123)
            self.status = 'litespeed is not running.'
            (self.proc / '124/cgroup').write_text(worker_group)
            return SimpleNamespace(returncode=0)

        with patch.object(control.watchdog, 'inspect_watchdog', return_value=[]), \
                patch.object(self.service, 'verify_mapped_bundle'), \
                patch.object(control.subprocess, 'run', side_effect=stop), \
                patch.object(control.time, 'sleep'):
            return self.service.change('stop', original)

    def test_a_known_worker_must_stay_where_the_master_was_when_it_was_stopped(self):
        # Supervised from outside: its worker turning up inside the unit is not the process observed.
        with self.assertRaisesRegex(RuntimeError, 'An unverified OLS process appeared during shutdown'):
            self.drained(self.SESSION, self.SERVICE)

    def test_a_worker_of_a_master_inside_the_unit_may_not_turn_up_outside_it(self):
        with self.assertRaisesRegex(RuntimeError, 'An unverified OLS process appeared during shutdown'):
            self.drained(self.SERVICE, self.SESSION)

    def reloaded(self):
        """reload() of the current master; returns the service commands it ran."""
        original = self.service._native_state()
        commands = []

        def act(command, **kwargs):
            commands.append(command)
            if command[1] == 'stop':
                self.units['lshttpd.service'] = ('inactive', '0')
                self.remove(123)
                self.remove(124)
                self.status = 'litespeed is not running.'
            elif command[1] == 'start':
                self.process(130, 1, '33', cgroup=self.SERVICE)
                self.status = 'litespeed is running with PID 130.'
                self.units['lshttpd.service'] = ('active', '130')
            return SimpleNamespace(returncode=0)

        with patch.object(control.watchdog, 'inspect_watchdog', return_value=[]), \
                patch.object(self.service, 'verify_mapped_bundle'), \
                patch.object(control.subprocess, 'run', side_effect=act), \
                patch.object(control.time, 'sleep'):
            self.service.reload(original)
        return original, commands

    def test_its_configuration_is_reloaded_by_a_stop_and_a_start_through_the_unit(self):
        # A reload would fork the new main in the same session and leave the old generation beside it.
        original, commands = self.reloaded()
        self.assertEqual(commands, [['systemctl', 'stop', 'lshttpd.service'], ['systemctl', 'start', 'lshttpd.service']])
        current = self.service._native_state()
        self.assertEqual(current, (130, '33', 'lshttpd.service'))
        self.assertFalse(self.service.outside_its_unit(current))

    def test_a_master_inside_its_unit_is_reloaded_as_before(self):
        for pid in (123, 124):
            (self.proc / str(pid) / 'cgroup').write_text(self.SERVICE)
        original, commands = self.reloaded()
        self.assertFalse(self.service.outside_its_unit(original))
        self.assertEqual(commands, [['systemctl', 'reload', 'lshttpd.service']])

    def test_a_manual_instance_is_not_one_supervised_from_outside(self):
        self.units['lshttpd.service'] = ('inactive', '0')
        manual = self.service._native_state()
        self.assertEqual(manual, (123, '11', None))
        self.assertFalse(self.service.outside_its_unit(manual))
        self.assertFalse(self.service.outside_its_unit(None))

    def test_while_the_stopped_generation_is_still_there_a_restart_during_the_stop_is_recognised_too(self):
        # The new main is forked by the one being stopped, which is now its earlier generation:
        # as inside the unit, the upgrade stops the instance that took over once more (see change()).
        original = self.service._native_state()
        self.service.draining = original
        self.service._draining_processes = {123: '11', 124: '22'}
        self.service._draining_cgroup = self.SESSION
        self.process(140, 123, '44')
        self.status = 'litespeed is running with PID 140.'
        self.units['lshttpd.service'] = ('active', '140')
        with self.assertRaises(control.OLSStartedDuringStop) as raised:
            self.service._native_state()
        self.assertEqual(raised.exception.master, 140)

    def test_a_master_started_again_in_that_session_during_the_stop_is_recognised(self):
        # Once the generation that was stopped has gone (see the test above for the moment before).
        original = self.service._native_state()
        self.service.draining = original
        self.service._draining_processes = {123: '11', 124: '22'}
        self.service._draining_cgroup = self.SESSION
        self.remove(123)
        self.remove(124)
        self.process(140, 1, '44')
        self.status = 'litespeed is running with PID 140.'
        self.units['lshttpd.service'] = ('active', '140')
        with self.assertRaises(control.OLSStartedDuringStop):
            self.service._native_state()


class TransientServiceTests(unittest.TestCase):
    """A master inside a transient service (systemd-run) that does not manage it.

    As reported for two AlmaLinux 9 servers (December 2026): OpenLiteSpeed had been
    started by `lswsctrl` from a command that ran in run-<id>.service, every restart
    after that kept it there, and the upgrade refused with "An unrecognized systemd
    service owns the OLS master".
    """
    TRANSIENT = '0::/system.slice/run-r6f0a1c.service\n'
    SERVICE = '0::/system.slice/lshttpd.service\n'

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.binary = self.root / 'bin/openlitespeed'
        self.binary.parent.mkdir()
        self.binary.write_bytes(b'installed core fixture')
        self.proc = self.root / 'proc'
        self.proc.mkdir()
        self.process(123, 1, '11')
        self.process(124, 123, '22')
        self.service = control.OLSService(self.root, self.proc)
        self.units = {'lshttpd.service': ('active', '123')}
        # What systemd reports for the service that holds the master.
        self.holder = {'Id': 'run-r6f0a1c.service', 'LoadState': 'loaded', 'ActiveState': 'active',
                       'Transient': 'yes', 'Restart': 'no', 'ExecStop': '', 'ExecStopPost': ''}
        self.status = 'litespeed is running with PID 123.'
        self.asked = []
        for target in ('controller', 'systemd'):
            patcher = patch.object(self.service, target, return_value=None)
            patcher.start()
            self.addCleanup(patcher.stop)
        for patcher in (patch.object(control, 'run', side_effect=self.answer),
                        patch.object(Path, 'is_dir', return_value=True), patch('builtins.print')):
            self.said = patcher.start()
            self.addCleanup(patcher.stop)

    def process(self, pid, parent, ticks, cgroup=None):
        entry = self.proc / str(pid)
        entry.mkdir()
        (entry / 'comm').write_text('litespeed\n')
        (entry / 'exe').symlink_to(self.binary)
        fields = ['S', str(parent)] + ['0'] * 17 + [ticks]
        (entry / 'stat').write_text('%s (litespeed) %s\n' % (pid, ' '.join(fields)))
        (entry / 'cgroup').write_text(self.TRANSIENT if cgroup is None else cgroup)
        (entry / 'cmdline').write_bytes(b'openlitespeed (lshttpd - main)\x00')

    def remove(self, pid):
        for path in (self.proc / str(pid)).iterdir():
            path.unlink()
        (self.proc / str(pid)).rmdir()

    def answer(self, command, timeout=30):
        if command[:2] == ['systemctl', 'show'] and command[2] not in control.VENDOR_UNITS:
            self.asked.append(command[2])
            if self.holder is None:
                return SimpleNamespace(returncode=1, stdout='')
            return SimpleNamespace(returncode=0, stdout=''.join(
                '%s=%s\n' % item for item in self.holder.items()))
        if command[:2] == ['systemctl', 'show']:
            name = command[2] if command[2] in self.units else 'lshttpd.service'
            state, main = self.units[name]
            return SimpleNamespace(returncode=0, stdout='Id=%s\nLoadState=loaded\nActiveState=%s\nMainPID=%s\n'
                                   % (name, state, main))
        self.assertEqual(command, [str(self.service.control), 'status'])
        return SimpleNamespace(returncode=0, stdout=self.status)

    def test_the_vendor_unit_that_names_the_master_manages_it_from_outside(self):
        state = self.service._native_state()
        self.assertEqual(state, (123, '11', 'lshttpd.service'))
        self.assertEqual(self.service.unit, 'lshttpd.service')
        self.assertTrue(self.service.outside_its_unit(state))
        self.assertIn('inside the transient service run-r6f0a1c.service', self.said.call_args[0][0])
        # Asked once: what was established is kept for the checks that follow.
        self.service._native_state()
        self.assertEqual(self.asked, ['run-r6f0a1c.service'])
        self.assertEqual(self.said.call_count, 1)

    def test_without_a_unit_that_names_it_it_is_a_manual_instance(self):
        self.units['lshttpd.service'] = ('inactive', '0')
        self.assertEqual(self.service._native_state(), (123, '11', None))
        self.assertIsNone(self.service.unit)

    def test_a_transient_service_that_has_ended_but_still_holds_the_processes_is_the_same(self):
        # systemd-run -p KillMode=process: the command has exited, the unit is dead, the processes stay.
        for state in ('inactive', 'failed'):
            with self.subTest(state):
                self.setUp()
                self.holder['ActiveState'] = state
                self.assertEqual(self.service._native_state(), (123, '11', 'lshttpd.service'))

    def test_an_installed_service_is_still_refused_and_the_refusal_says_what_to_do(self):
        self.holder.update(Id='other.service', Transient='no')
        for pid in (123, 124):
            (self.proc / str(pid) / 'cgroup').write_text('0::/system.slice/other.service\n')
        with self.assertRaisesRegex(RuntimeError, 'An unrecognized systemd service owns the OLS master: '
                                                  r'other\.service\. .*systemctl start lsws') as raised:
            self.service._native_state()
        self.assertLess(len(str(raised.exception)), 600)  # the panel page shows about 900 characters
        self.assertEqual(self.said.call_count, 0)

    def test_a_transient_service_that_could_act_on_openlitespeed_is_still_refused(self):
        cases = {'restarts itself': {'Restart': 'always'}, 'restarts on failure': {'Restart': 'on-failure'},
                 'has a stop command': {'ExecStop': '{ path=/bin/sh ; argv[]=/bin/sh -c true ; }'},
                 'has a command after stopping': {'ExecStopPost': '{ path=/bin/true ; argv[]=/bin/true ; }'},
                 'is stopping': {'ActiveState': 'deactivating'}, 'is another unit': {'Id': 'alias.service'},
                 'is not loaded': {'LoadState': 'not-found'}, 'old systemd without the property': {'Transient': None}}
        for name, change in cases.items():
            with self.subTest(name):
                self.setUp()
                self.holder.update(change)
                self.holder = {key: value for key, value in self.holder.items() if value is not None}
                with self.assertRaisesRegex(RuntimeError,
                                            'unrecognized systemd service owns the OLS master: run-r6f0a1c'):
                    self.service._native_state()
        self.setUp()
        self.holder = None  # systemctl show fails
        with self.assertRaisesRegex(RuntimeError, 'unrecognized systemd service'):
            self.service._native_state()

    def test_without_systemd_nothing_is_asked_and_the_service_is_refused(self):
        with patch.object(Path, 'is_dir', return_value=False), \
                self.assertRaisesRegex(RuntimeError, 'unrecognized systemd service'):
            self.service._native_state()
        self.assertEqual(self.asked, [])

    def test_it_is_stopped_through_the_vendor_unit_and_started_inside_it(self):
        original = self.service._native_state()
        polls = []

        def stop(command, **kwargs):
            self.assertEqual(command, ['systemctl', 'stop', 'lshttpd.service'])
            self.units['lshttpd.service'] = ('inactive', '0')
            return SimpleNamespace(returncode=0)

        def drain(delay):
            polls.append(delay)
            if len(polls) == 1:      # the master ends first; its worker is left under init, in the transient service
                self.remove(123)
                self.status = 'litespeed is not running.'
                stat_file = self.proc / '124/stat'
                stat_file.write_text(stat_file.read_text().replace(') S 123 ', ') S 1 '))
                self.holder = None   # the transient service may be gone by now
            elif len(polls) == 2:
                self.remove(124)

        with patch.object(control.watchdog, 'inspect_watchdog', return_value=[]), \
                patch.object(self.service, 'verify_mapped_bundle'), \
                patch.object(control.subprocess, 'run', side_effect=stop), \
                patch.object(control.time, 'sleep', side_effect=drain):
            self.assertIsNone(self.service.change('stop', original))
        self.assertEqual(polls, [.25, .25])
        self.process(130, 1, '33', cgroup=self.SERVICE)
        self.status = 'litespeed is running with PID 130.'
        self.units['lshttpd.service'] = ('active', '130')
        current = self.service._native_state()
        self.assertEqual(current, (130, '33', 'lshttpd.service'))
        self.assertFalse(self.service.outside_its_unit(current))

    def test_a_worker_that_turns_up_in_another_service_still_refuses_the_stop(self):
        original = self.service._native_state()

        def stop(command, **kwargs):
            self.units['lshttpd.service'] = ('inactive', '0')
            self.remove(123)
            self.status = 'litespeed is not running.'
            (self.proc / '124/cgroup').write_text('0::/system.slice/other.service\n')
            return SimpleNamespace(returncode=0)

        with patch.object(control.watchdog, 'inspect_watchdog', return_value=[]), \
                patch.object(self.service, 'verify_mapped_bundle'), \
                patch.object(control.subprocess, 'run', side_effect=stop), \
                patch.object(control.time, 'sleep'), \
                self.assertRaisesRegex(RuntimeError, 'other.service'):
            self.service.change('stop', original)

    def test_its_configuration_is_reloaded_by_a_stop_and_a_start_through_the_unit(self):
        original = self.service._native_state()
        commands = []

        def act(command, **kwargs):
            commands.append(command)
            if command[1] == 'stop':
                self.units['lshttpd.service'] = ('inactive', '0')
                self.remove(123)
                self.remove(124)
                self.status = 'litespeed is not running.'
            elif command[1] == 'start':
                self.process(130, 1, '33', cgroup=self.SERVICE)
                self.status = 'litespeed is running with PID 130.'
                self.units['lshttpd.service'] = ('active', '130')
            return SimpleNamespace(returncode=0)

        with patch.object(control.watchdog, 'inspect_watchdog', return_value=[]), \
                patch.object(self.service, 'verify_mapped_bundle'), \
                patch.object(control.subprocess, 'run', side_effect=act), \
                patch.object(control.time, 'sleep'):
            self.service.reload(original)
        self.assertEqual(commands, [['systemctl', 'stop', 'lshttpd.service'], ['systemctl', 'start', 'lshttpd.service']])

    def test_an_earlier_generation_in_the_same_transient_service_is_recognised(self):
        # `systemctl restart lsws` within two seconds of the stop: the new main is forked by the old one.
        self.process(140, 1, '44')
        self.process(141, 140, '45')
        self.status = 'litespeed is running with PID 140.'
        with self.assertRaises(control.OLSPreviousGeneration) as raised:
            self.service._native_state()
        self.assertEqual(raised.exception.generation, {123: '11', 124: '22'})
        self.assertEqual(self.service.unit, 'lshttpd.service')

    def test_a_stray_main_in_another_transient_service_stays_unmanaged(self):
        self.process(110, 1, '5', cgroup='0::/system.slice/run-r999.service\n')
        with self.assertRaisesRegex(RuntimeError, 'An unmanaged OLS process is also running: PID 110 '):
            self.service._native_state()
