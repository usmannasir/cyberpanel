import ast
import builtins
import hashlib
import json
import io
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
from types import SimpleNamespace
import unittest
from unittest import mock

from test_custom_ols_platforms import ROOT, binary_configs, load_method


def load_modsec():
    path = ROOT / 'plogical' / 'modSec.py'
    tree = ast.parse(path.read_text())
    original = next(n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == 'modSec')
    selected = []
    for node in original.body:
        if isinstance(node, ast.Assign) and any(isinstance(t, ast.Name) and t.id in ('MODSEC_COMPATIBLE', 'MODSEC_PREVIOUS') for t in node.targets):
            selected.append(node)
        if isinstance(node, ast.FunctionDef) and node.name in ('detectPlatform', 'downloadCompatibleModSec'):
            selected.append(node)
    names = [n.name for n in selected if isinstance(n, ast.FunctionDef)]
    if len(names) != len(set(names)):
        raise AssertionError('A release consumer is shadowed by a duplicate method')
    original.body = selected
    module = ast.fix_missing_locations(ast.Module(body=[original], type_ignores=[]))
    namespace = dict(os=os, tempfile=tempfile, subprocess=subprocess, shutil=shutil, logging=mock.Mock())
    exec(compile(module, str(path), 'exec'), namespace)
    return namespace['modSec']


def load_classifier():
    import importlib.util
    spec = importlib.util.spec_from_file_location('release_consumers_classifier',
                                                  str(ROOT / 'plogical' / 'olsStockClassifier.py'))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class ReleaseConsumerTests(unittest.TestCase):
    def test_every_installer_and_modsecurity_action_selects_the_same_artifacts(self):
        install = binary_configs(ROOT / 'install/installCyberPanel.py', 'InstallCyberPanel')
        upgrade = binary_configs(ROOT / 'plogical/upgrade.py', 'Upgrade')
        self.assertEqual(install, upgrade)
        self.assertEqual(set(install), {'ubuntu', 'ubuntu22', 'ubuntu26', 'rhel8', 'rhel9', 'rhel10'})
        modsec = load_modsec().MODSEC_COMPATIBLE
        self.assertEqual(set(modsec), set(install))
        for platform, config in install.items():
            with self.subTest(platform=platform):
                self.assertEqual(modsec[platform]['url'], config['modsec_url'])
                self.assertEqual(modsec[platform]['sha256'], config['sha256']['modsec'])
                self.assertEqual(modsec[platform]['core_sha256'], config['sha256']['binary'])

    def test_jammy_retains_its_earlier_pairs_and_both_exact_previous_ubuntu_pairs(self):
        target = load_modsec()
        previous = target.MODSEC_PREVIOUS['ubuntu22']
        self.assertEqual(target.MODSEC_COMPATIBLE['ubuntu22']['core_sha256'],
                         '348fe4e7f962556270eece2e7e4657e8dbb2608e729f814d2a28087788ad019d')
        # The jammy-pq core takes ModSecurity 3.0.18, as released for it.
        self.assertEqual(previous[0], dict(
            target.MODSEC_COMPATIBLE['ubuntu22'],
            core_sha256='3cf1fa648c024f472e0c646544794a9d1b34dc44c7ed56697c1a4bd33ff7fa36'))
        # The jammy-r1 core was released with ModSecurity 3.0.17 only and keeps that pair.
        self.assertEqual(previous[1], dict(
            target.MODSEC_PREVIOUS['ubuntu'][1],
            core_sha256='863687f29a529d379224fe32115d9326028038dd2d38e5aac26ddb4bc5a3bf55'))
        self.assertEqual(previous[2:], target.MODSEC_PREVIOUS['ubuntu'][1:])
        self.assertEqual(previous[2]['core_sha256'],
                         'b9cc7c65c56349f3a10ede68c59ae6188bb6eda6ace4d1f3f27b827d3caf83b5')
        self.assertEqual(previous[3]['core_sha256'],
                         'a533f7158c2d40c354b6bdc71cd1742ad269ce051e57030a5a9b8c25cac76a1f')

    def test_every_2_5_7_core_takes_modsecurity_3_0_18_until_it_is_upgraded(self):
        target = load_modsec()
        self.assertEqual(set(target.MODSEC_PREVIOUS), set(target.MODSEC_COMPATIBLE))
        for platform, current in target.MODSEC_COMPATIBLE.items():
            with self.subTest(platform=platform):
                first = target.MODSEC_PREVIOUS[platform][0]
                self.assertEqual((first['url'], first['sha256']), (current['url'], current['sha256']))
                self.assertNotEqual(first['core_sha256'], current['core_sha256'])
                cores = [current['core_sha256']] + [e['core_sha256'] for e in target.MODSEC_PREVIOUS[platform]]
                self.assertEqual(len(cores), len(set(cores)))

    def test_each_jammy_modsecurity_pair_is_selected_by_exact_core_hash(self):
        for selected_index in range(5):
            with self.subTest(selected_index=selected_index), tempfile.TemporaryDirectory() as directory:
                target = load_modsec()
                candidates = (target.MODSEC_COMPATIBLE['ubuntu22'],) + target.MODSEC_PREVIOUS['ubuntu22']
                selected = candidates[selected_index]
                core = b'fixture core cyberpanel_lsi_api_abi_v1'
                selected['core_sha256'] = hashlib.sha256(core).hexdigest()
                selected['sha256'] = hashlib.sha256(b'module').hexdigest()
                actual_open, actual_temp = builtins.open, tempfile.TemporaryDirectory
                def opening(path, *args, **kwargs):
                    return io.BytesIO(core) if str(path) == '/usr/local/lsws/bin/openlitespeed' else actual_open(path, *args, **kwargs)
                def download(args):
                    self.assertIn(selected['url'], args)
                    Path(args[-1]).write_bytes(b'module')
                    return 0
                with mock.patch.object(builtins, 'open', side_effect=opening), \
                        mock.patch.object(tempfile, 'TemporaryDirectory', side_effect=lambda **kwargs: actual_temp(dir=directory)), \
                        mock.patch.object(subprocess, 'call', side_effect=download), \
                        mock.patch.object(subprocess, 'run', return_value=SimpleNamespace(returncode=0, stdout='libc => /lib/libc', stderr='')), \
                        mock.patch.object(os.path, 'exists', return_value=False), \
                        mock.patch.object(os, 'replace') as replace:
                    self.assertTrue(target.downloadCompatibleModSec('ubuntu22'))
                    replace.assert_called_once()
                with mock.patch.object(builtins, 'open', return_value=io.BytesIO(b'unknown cyberpanel_lsi_api_abi_v1')), \
                        mock.patch.object(subprocess, 'call') as download_call:
                    self.assertFalse(target.downloadCompatibleModSec('ubuntu22'))
                    download_call.assert_not_called()

    def test_modsecurity_detects_native_abis_and_refuses_unsupported_versions(self):
        detect = load_modsec().detectPlatform
        cases = [('ubuntu', '22.04', 'ubuntu22'), ('ubuntu', '24.04', 'ubuntu'),
                 ('ubuntu', '26.04', 'ubuntu26'), ('ubuntu', '20.04', None),
                 ('almalinux', '10.1', 'rhel10'), ('rocky', '9', 'rhel9'),
                 ('rhel', '8.10', 'rhel8'), ('debian', '12', 'ubuntu'),
                 ('debian', '10', None), ('alpine', '3.22', None)]
        for name, version, expected in cases:
            with self.subTest(name=name, version=version):
                content = 'ID="%s"\nVERSION_ID="%s"\n' % (name, version)
                with mock.patch.object(builtins, 'open', mock.mock_open(read_data=content)):
                    self.assertEqual(detect(), expected)
        with mock.patch.object(builtins, 'open', side_effect=OSError('missing')):
            self.assertIsNone(detect())

    def test_upgrade_aborts_on_failed_or_inconclusive_runtime_probe(self):
        verify = load_method(ROOT / 'plogical/upgrade.py', 'Upgrade', 'checkGlibcCompat')
        verify.__globals__['subprocess'] = subprocess
        for code, output in ((1, 'not a dynamic executable'), (0, ''),
                             (0, 'libfoo.so => not found'), (1, 'libc.so => /lib/libc.so')):
            result = SimpleNamespace(returncode=code, stdout=output, stderr='')
            with self.subTest(code=code, output=output), mock.patch.object(subprocess, 'run', return_value=result):
                self.assertFalse(verify('candidate'))
        with mock.patch.object(subprocess, 'run', side_effect=OSError('ldd unavailable')):
            self.assertFalse(verify('candidate'))

    def test_checksum_verifiers_fail_closed_and_accept_only_matching_bytes(self):
        with tempfile.NamedTemporaryFile() as artifact:
            artifact.write(b'verified binary')
            artifact.flush()
            digest = hashlib.sha256(b'verified binary').hexdigest()
            for path, class_name, static in [('install/installCyberPanel.py', 'InstallCyberPanel', False),
                                             ('plogical/upgrade.py', 'Upgrade', True)]:
                verify = load_method(ROOT / path, class_name, 'verifyChecksum')
                for expected, accepted in [(digest, True), (digest.upper(), True), ('0' * 64, False),
                                           (None, False), ('', False), ('PENDING_CORE_2_5_4_UBUNTU', False)]:
                    with self.subTest(path=path, expected=expected):
                        args = (artifact.name, expected)
                        self.assertEqual(verify(*args) if static else verify(None, *args), accepted)

    def test_modsecurity_refuses_unpublished_hash_without_downloading(self):
        target = load_modsec()
        target.MODSEC_COMPATIBLE['ubuntu']['sha256'] = 'PENDING_MODSEC_2_5_4_UBUNTU'
        with mock.patch.object(subprocess, 'call') as download, \
             mock.patch.object(builtins, 'open') as opening:
            self.assertFalse(target.downloadCompatibleModSec('ubuntu'))
        download.assert_not_called()
        opening.assert_not_called()

    def test_modsecurity_refuses_stock_core_before_any_download(self):
        target = load_modsec()
        target.MODSEC_COMPATIBLE['ubuntu']['sha256'] = hashlib.sha256(b'module').hexdigest()
        with mock.patch.object(builtins, 'open', return_value=io.BytesIO(b'stock core')), \
             mock.patch.object(subprocess, 'call') as download:
            self.assertFalse(target.downloadCompatibleModSec('ubuntu'))
        download.assert_not_called()

    def test_modsecurity_refuses_an_older_custom_core_even_with_matching_api_marker(self):
        target = load_modsec()
        with mock.patch.object(builtins, 'open', return_value=io.BytesIO(b'old-core cyberpanel_lsi_api_abi_v1')), \
             mock.patch.object(subprocess, 'call') as download:
            self.assertFalse(target.downloadCompatibleModSec('ubuntu'))
        download.assert_not_called()

    def test_verified_modsecurity_is_installed_only_when_dependencies_resolve(self):
        for legacy in (False, True):
            for mismatch, missing, accepted in [(False, False, True), (True, False, False), (False, True, False)]:
                with self.subTest(legacy=legacy, mismatch=mismatch, missing=missing), tempfile.TemporaryDirectory() as directory:
                    target = load_modsec()
                    selected = ({key: values[0] for key, values in target.MODSEC_PREVIOUS.items()}
                                if legacy else target.MODSEC_COMPATIBLE)
                    selected['ubuntu']['sha256'] = hashlib.sha256(b'module').hexdigest()
                    selected['ubuntu']['core_sha256'] = hashlib.sha256(b'core cyberpanel_lsi_api_abi_v1').hexdigest()
                    real_open = builtins.open
                    real_temp = tempfile.TemporaryDirectory

                    def opening(path, *args, **kwargs):
                        if str(path) == '/usr/local/lsws/bin/openlitespeed':
                            return io.BytesIO(b'core cyberpanel_lsi_api_abi_v1')
                        return real_open(path, *args, **kwargs)

                    def download(args):
                        self.assertIn(selected['ubuntu']['url'], args)
                        Path(args[-1]).write_bytes(b'wrong' if mismatch else b'module')
                        return 0

                    result = SimpleNamespace(returncode=0, stdout='libcrypto => not found' if missing else 'libcrypto => /lib/libcrypto.so', stderr='')
                    with mock.patch.object(builtins, 'open', side_effect=opening), \
                         mock.patch.object(tempfile, 'TemporaryDirectory', side_effect=lambda **kw: real_temp(dir=directory)), \
                         mock.patch.object(subprocess, 'call', side_effect=download), \
                         mock.patch.object(subprocess, 'run', return_value=result), \
                         mock.patch.object(os.path, 'exists', return_value=False), \
                         mock.patch.object(os, 'replace') as replace:
                        self.assertEqual(target.downloadCompatibleModSec('ubuntu'), accepted)
                    self.assertEqual(replace.call_count, int(accepted))

class BundleFixture:
    """Run the real consumer method against an isolated filesystem and service."""
    core = '/usr/local/lsws/bin/openlitespeed'
    module = '/usr/local/lsws/modules/cyberpanel_ols.so'
    waf = '/usr/local/lsws/modules/mod_security.so'
    admin = '/usr/local/lsws/admin/fcgi-bin/admin_php'
    policy = '/usr/local/lsws/.cyberpanel-stock-recovery-policy'
    ABI = ('[cyberpanel_ols] Module v2.7.7 DISABLED: incompatible OpenLiteSpeed '
           'core ABI (expected CyberPanel OLS 2.5.2)')

    # What the configuration test reports once somebody changed a file while the
    # web server was stopped for the transaction: (exit status, lines).
    WEBSITE_FAULT = ("2026-11-26 12:05:48.017291 [ERROR] [280588] [PlainConf] [context:/added-during-upgrade/] "
                     "parseFile find '{' and '}' do not match in the end of file "
                     "/usr/local/lsws/conf/vhosts/late.example.invalid/vhost.conf, rootTag virtualHostConfig.")
    SERVER_FAULT = ('2026-11-26 11:28:49.699206 [ERROR] [152640] Failed to load module [missing], error: '
                    '/usr/local/lsws//modules/missing.so: cannot open shared object file: No such file or directory')
    KNOWN_WEBSITE = ('2026-11-26 11:15:30.492192 [ERROR] [104862] [config:server:vhosts:vhost:old.example.invalid'
                     ':epsr:old1.655340] invalid path - /usr/local/lsws/lsphp73/bin/lsphp, it cannot be started '
                     'by Web server!')
    LATE_FAULTS = {
        'website-fault-while-stopped': (2, [WEBSITE_FAULT]),
        'server-fault-while-stopped': (2, [SERVER_FAULT]),
        'website-and-server-fault-while-stopped': (2, [WEBSITE_FAULT, SERVER_FAULT]),
        'website-fault-and-failed-test-while-stopped': (139, [WEBSITE_FAULT]),
    }

    def __init__(self, directory, source, class_name, failure=None, module=True, waf=True, platform='ubuntu',
                 split=False, known_website=False):
        self.root = Path(directory)
        self.failure = failure
        # known_website: one website had an error of its own before the upgrade began.
        self.known_website = known_website
        # split: a package update left a vendor core (old-core) beside our module.
        self.split = split
        self.drift = False
        self.bound = None
        self.active = True
        self.commands = []
        self.downloads = []
        self.start_bundles = []
        self.old = {self.core: b'old-core', self.admin: b'old-admin'}
        if module:
            self.old[self.module] = b'old-module'
        if waf:
            self.old[self.waf] = b'old-waf'
        for name, data in self.old.items():
            target = self.path(name)
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(data)
        self.managed = False
        self.draining = 0
        self.active_bytes = b'old-core'
        payloads = {'binary': b'new-core', 'module': b'new-module', 'modsec': b'new-waf', 'assets': b'verified-assets'}
        config = binary_configs(source, class_name)[platform]
        self.by_url = {config[key]: kind for key, kind in
                       [('url', 'binary'), ('module_url', 'module'), ('modsec_url', 'modsec')]}
        fixture_digests = {config['sha256'][kind]: hashlib.sha256(data).hexdigest()
                           for kind, data in payloads.items() if kind != 'assets'}
        fake_os = SimpleNamespace(
            path=SimpleNamespace(exists=lambda p: self.path(p).exists(),
                                 lexists=lambda p: os.path.lexists(self.path(p)),
                                 isdir=lambda p: self.managed and p == '/run/systemd/system',
                                 samefile=self.samefile, join=os.path.join,
                                 dirname=os.path.dirname, basename=os.path.basename),
            makedirs=lambda p, **kw: os.makedirs(self.path(p), **kw),
            fsync=os.fsync, chmod=lambda p, mode: os.chmod(self.path(p), mode),
            lstat=lambda p: os.lstat(self.path(p)),
            chown=lambda p, uid, gid, **kw: os.chown(self.path(p), uid, gid, **kw),
            replace=self.replace, remove=lambda p: os.remove(self.path(p)))
        fake_temp = SimpleNamespace(
            TemporaryDirectory=lambda **kw: tempfile.TemporaryDirectory(dir=self.root),
            mkdtemp=lambda **kw: tempfile.mkdtemp(prefix=kw['prefix'], dir=self.path(kw['dir'])))
        real_import = builtins.__import__

        fixture = self
        assets_url = 'https://fixture.invalid/security-assets.tar.gz'
        self.by_url[assets_url] = 'assets'

        class FixturePolicy:
            def __init__(self, root):
                self.created = None

            def verify(self):
                return self.created

            def apply(self):
                if fixture.active:
                    raise AssertionError('The policy must be created only while OLS is stopped')
                if not fixture.path(fixture.policy).exists():
                    fixture.path(fixture.policy).write_bytes(b'CYBERPANEL_STOCK_RECOVERY_V1\nAUTO_SSL=disabled\n')
                    self.created = (1,)

            def rollback(self):
                if self.created is not None:
                    if fixture.active:
                        raise AssertionError('The policy must be removed only while OLS is stopped')
                    fixture.path(fixture.policy).unlink()
                    self.created = None

        class SplitStateRefused(RuntimeError):
            pass

        def split_state(binary, returncode, output, parser):
            if fixture.ABI not in output or fixture.path(fixture.core).read_bytes() != b'old-core':
                return None
            return {'returncode': returncode,
                    'errors': sorted(line for line in output.splitlines() if line == fixture.ABI or '[ERROR]' in line)}

        class FixtureService:
            root = Path('/usr/local/lsws')
            binary = Path(fixture.core)

            def __init__(self, *args, **kwargs):
                self.unit = None
                self.authorized = False

            def bind_recovery_policy(self, policy, original_core, candidate_core):
                if platform != 'ubuntu22' or candidate_core != config['sha256']['binary']:
                    raise RuntimeError('Stock recovery policy requires the pinned Jammy core')
                fixture.bound = (policy, original_core, candidate_core)

            def verify_stock_recovery_policy(self, candidate_core_sha256=None):
                if fixture.failure == 'recovery-policy':
                    raise RuntimeError('injected recovery policy refusal')
                if candidate_core_sha256 is not None and candidate_core_sha256 != config['sha256']['binary']:
                    raise AssertionError('Policy must validate the selected candidate core')
                if fixture.failure == 'policy-backup' and candidate_core_sha256 is not None:
                    raise RuntimeError('backup core lacks policy support')
                return (1,) if fixture.path('/usr/local/lsws/.cyberpanel-stock-recovery-policy').exists() else None

            def authorize_recovered_jammy_controller(self, candidate=None, repairing=False):
                if fixture.failure == 'controller-authorization':
                    raise RuntimeError('injected controller authorization failure')
                if repairing and getattr(fixture, 'bound', None) is None:
                    raise AssertionError('A repair must bind the recovery policy before the controller')
                fixture.authorized_candidates = getattr(fixture, 'authorized_candidates', []) + [candidate]
                fixture.authorized_repairs = getattr(fixture, 'authorized_repairs', []) + [repairing]
                self.authorized = True

            def prepare_state(self):
                state = self.state()
                self.verify_mapped_bundle(state)
                return state

            def state(self):
                if class_name == 'Upgrade' and not self.authorized:
                    raise AssertionError('Upgrade must authorize the recovered controller before inspection')
                fixture.run(['lswsctrl', 'status'])
                if fixture.active and not fixture.samefile('/proc/123/exe', fixture.core):
                    raise RuntimeError('Fixture master differs from the installed binary')
                return (123, '1', None) if fixture.active else None

            def settled_state(self):
                return self.state()

            def wait_for_unit(self):
                pass  # The fixture has no systemd job to wait for.

            def verify_mapped_bundle(self, state):
                pass  # Real mapped-image verification runs in the native controller fixture.

            def change(self, action, expected):
                if self.state() != expected:
                    raise RuntimeError('Fixture service changed')
                result = fixture.run(['lswsctrl', action])
                if result.returncode or bool(self.state()) != (action == 'start'):
                    raise RuntimeError('Fixture controller failed: ' + action)
                return self.state()

        class AssetTransaction:
            # The helper's native PHP/archive tests live in test_ols_security_assets.
            # This fixture checks consumer sequencing and shared rollback behavior.
            def __init__(self, archive, digest, **kwargs):
                if class_name == 'Upgrade' and kwargs.get('webadmin_policy') != 'preserve':
                    raise AssertionError('The upgrader must explicitly preserve the WebAdmin gate')
                if fixture.failure == 'asset-validation':
                    raise RuntimeError('injected asset validation failure')
                self.backup_dir = tempfile.mkdtemp(dir=fixture.root)
                (Path(self.backup_dir) / 'rollback.json').write_text('{"previous":{},"entries":[]}')
                self.applied = False
                self.touched = []

            def apply(self):
                if fixture.active:
                    raise AssertionError('Assets must be replaced only while OLS is stopped')
                fixture.path(fixture.admin).write_bytes(b'new-admin')
                self.applied = True
                self.touched.append(fixture.admin)
                if fixture.failure == 'asset-apply':
                    raise RuntimeError('injected asset write failure')

            def rollback(self):
                if self.applied:
                    if fixture.active:
                        raise AssertionError('Assets must be restored only while OLS is stopped')
                    fixture.path(fixture.admin).write_bytes(fixture.old[fixture.admin])
                    self.applied = False

        def restore_assets(backup_dir, **kwargs):
            if fixture.active:
                raise AssertionError('Persisted asset restore must follow service stop')
            fixture.path(fixture.admin).write_bytes(fixture.old[fixture.admin])

        def imports(name, *args, **kwargs):
            if name == 'plogical.olsSecurityAssets':
                return SimpleNamespace(SecurityAssetsTransaction=AssetTransaction,
                    SECURITY_ASSETS_URL=assets_url, SECURITY_ASSETS_SHA256='a' * 64,
                    restore_security_assets=restore_assets)
            if name == 'tempfile':
                return fake_temp
            if name == 'time':
                return SimpleNamespace(sleep=lambda seconds: None)
            return real_import(name, *args, **kwargs)

        tree = ast.parse(source.read_text())
        cls = next(n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == class_name)
        cls.body = [n for n in cls.body if isinstance(n, ast.FunctionDef) and
                    n.name in ('installCustomOLSBinaries', 'verifyChecksum', 'checkGlibcCompat', 'copyOLSBackup', 'rollbackOLSBinary')]
        namespace = dict(os=fake_os, re=__import__('re'), tempfile=fake_temp, shutil=SimpleNamespace(copy2=self.copy2,
                                               move=lambda src, dst: shutil.move(self.path(src), self.path(dst))),
                         subprocess=SimpleNamespace(run=self.run, PIPE=subprocess.PIPE, DEVNULL=subprocess.DEVNULL),
                         time=SimpleNamespace(sleep=lambda seconds: None), logging=mock.Mock(),
                         OLSUpgradeFailure=RuntimeError,
                         OLSNewWebsiteFault=type('OLSNewWebsiteFault', (RuntimeError,), {}),
                         load_ols_diagnostic_helper=lambda name: SimpleNamespace(
                             # The real rules for faults that appear during a transaction.
                             **(self.classifier_rules() if failure in self.LATE_FAULTS or known_website else {}),
                             validate=lambda binary: self.run([binary, '-t']), OLSService=FixtureService,
                             split_state=split_state, SplitStateRefused=SplitStateRefused,
                             jammy_platform=lambda: platform == 'ubuntu22', RecoveryPolicy=FixturePolicy,
                             digest=lambda path: config['sha256']['binary'],
                             original_record=lambda path: None, bundle_records=lambda *args: ({}, {}),
                             verify_originals=lambda *args: None, verify_installed=lambda *args: None, recovery_hint=lambda *args: ''),
                         load_ols_security_assets=lambda: imports('plogical.olsSecurityAssets'),
                         open=lambda p, *a, **kw: open(self.path(p), *a, **kw),
                         __builtins__=dict(vars(builtins), __import__=imports))
        helpers = [n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == 'validate_ols_configuration']
        exec(compile(ast.fix_missing_locations(ast.Module(body=helpers + [cls], type_ignores=[])),
                     str(source), 'exec'), namespace)
        target_class = namespace[class_name]
        self.said = mock.Mock()
        target_class.stdOut = staticmethod(self.said)
        self.validate = namespace.get('validate_ols_configuration')
        target = target_class() if class_name == 'InstallCyberPanel' else target_class
        target.detectArchitecture = lambda: True
        target.detectPlatform = lambda: platform

        def download(url, destination):
            kind = self.by_url[url]
            self.downloads.append(kind)
            if self.failure == 'missing-assets' and kind == 'assets':
                return False
            if self.failure in ('missing-module', 'missing-waf') and kind == (
                    'module' if self.failure == 'missing-module' else 'modsec'):
                return False
            self.path(destination).parent.mkdir(parents=True, exist_ok=True)
            self.path(destination).write_bytes(b'corrupted' if self.failure == 'corrupt-waf'
                                              and kind == 'modsec' else payloads[kind])
            return True

        target.downloadCustomBinary = download
        verify = target.verifyChecksum
        target.verifyChecksum = lambda path, published: verify(path, fixture_digests[published])
        self.call = target.installCustomOLSBinaries
        self.rollback = getattr(target, 'rollbackOLSBinary', None)

    @staticmethod
    def classifier_rules():
        classifier = load_classifier()
        return {name: getattr(classifier, name) for name in ('blocking_errors', 'status_refused', 'site_errors')}

    def path(self, path):
        path = Path(path)
        if (str(path).startswith('/usr/local/lsws') or
                str(path) in ('/tmp/openlitespeed-custom', '/tmp/cyberpanel_ols.so', '/tmp/mod_security.so')):
            return self.root / str(path).lstrip('/')
        return path

    def samefile(self, proc, target):
        return (self.active and self.failure != 'unrelated-process' and
                self.path(target).read_bytes() == self.active_bytes)

    def copy2(self, source, destination, **kwargs):
        if self.failure == 'partial-restore' and str(source).endswith('mod_security.so.backup') and str(destination).endswith('.restore'):
            raise OSError('injected WAF restoration failure')
        if self.failure == 'backup' and str(destination).endswith('mod_security.so.backup'):
            raise OSError('injected backup failure')
        return shutil.copy2(self.path(source), self.path(destination), **kwargs)

    def replace(self, source, destination):
        if self.failure == 'module-write' and str(source).endswith('module.new'):
            raise OSError('injected module replacement failure')
        return os.replace(self.path(source), self.path(destination))

    def run(self, args, **kwargs):
        self.commands.append(tuple(args))
        stdout, code = '', 0
        if args[0] == 'ldd':
            stdout = 'libmissing.so => not found' if self.failure == 'waf-abi' and args[1].endswith('/modsec') else 'libc.so => /lib/libc.so'
        elif args[0] == 'pgrep':
            code = 0 if self.active else 1
        elif args[:2] == ['systemctl', 'show']:
            pid = 514 if self.failure == 'other-manager-pid' else 123
            stdout = f'Id=lshttpd.service\nLoadState=loaded\nActiveState=active\nMainPID={pid}\n'
        elif args[-1] == 'status':
            if self.draining:
                self.draining -= 1
                if not self.draining:
                    self.active = False
            stdout = 'litespeed is running with PID 123.' if self.active else '[ERROR] litespeed is not running.'
        elif args[-1] == 'stop' or args[:2] == ['systemctl', 'stop']:
            if self.failure == 'stop':
                code = 1
            elif self.managed:
                self.draining = 3
            else:
                self.active = False
        elif args[-1] == 'start' or args[:2] == ['systemctl', 'start']:
            self.start_bundles.append(self.bundle())
            data = self.path(self.core).read_bytes()
            self.active = not ((self.failure in ('startup', 'partial-restore') and data == b'new-core') or self.failure == 'rollback-start')
            self.active_bytes = data
            code = 0 if self.active else 1
        elif args[-1] == '-t' and self.split and self.path(self.core).read_bytes() == b'old-core':
            # The vendor core cannot load our module; a drifted state adds a fault.
            code, stdout = 1, self.ABI
            if self.drift and not self.active:
                code, stdout = 2, self.ABI + '\n[ERROR] fault that was not there before the repair'
        elif args[-1] == '-t' and (self.failure in self.LATE_FAULTS or self.known_website):
            lines = [self.KNOWN_WEBSITE] if self.known_website else []
            code = 2 if lines else 0
            if self.failure in self.LATE_FAULTS and not self.active:
                code = self.LATE_FAULTS[self.failure][0]
                lines = lines + self.LATE_FAULTS[self.failure][1]
            stdout = '\n'.join(lines)
        elif args[-1] == '-t':
            code = 2 if self.failure == 'config' and self.path(self.core).read_bytes() == b'new-core' else 0
            stdout = '[ERROR] injected candidate configuration failure' if code else ''
        elif args[-1] == '-v':
            if self.failure == 'unexpected-start':
                self.active = True
                self.active_bytes = self.path(self.core).read_bytes()
            if self.failure == 'version-timeout':
                raise subprocess.TimeoutExpired(args, 10)
            stdout = 'OpenLiteSpeed/2.5.5'
        else:
            raise AssertionError('Unexpected command: ' + repr(args))
        return SimpleNamespace(returncode=code, stdout=stdout, stderr='')

    def bundle(self):
        return {p: self.path(p).read_bytes() for p in (self.core, self.module, self.waf, self.admin)
                if self.path(p).exists()}


class BundleTransactionTests(unittest.TestCase):
    def test_fresh_install_stops_and_starts_the_systemd_unit_that_owns_ols(self):
        with tempfile.TemporaryDirectory() as directory:
            fixture = BundleFixture(directory, ROOT / 'install/installCyberPanel.py', 'InstallCyberPanel')
            fixture.managed = True
            self.assertTrue(fixture.call())
            self.assertIn(('systemctl', 'stop', 'lshttpd.service'), fixture.commands)
            self.assertIn(('systemctl', 'start', 'lshttpd.service'), fixture.commands)

    def test_fresh_install_refuses_to_stop_a_mismatched_systemd_unit(self):
        with tempfile.TemporaryDirectory() as directory:
            fixture = BundleFixture(directory, ROOT / 'install/installCyberPanel.py', 'InstallCyberPanel',
                                    failure='other-manager-pid')
            fixture.managed = True
            self.assertFalse(fixture.call())
            self.assertEqual(fixture.bundle(), fixture.old)
            self.assertFalse(any(command[:2] == ('systemctl', 'stop') for command in fixture.commands))

    def test_upgrade_candidate_invalid_config_restores_before_start(self):
        with tempfile.TemporaryDirectory() as directory:
            fixture = BundleFixture(directory, ROOT / 'plogical/upgrade.py', 'Upgrade', failure='config')
            self.assertFalse(fixture.call())
            self.assertEqual(fixture.bundle(), fixture.old)
            self.assertTrue(fixture.active)
            self.assertEqual(fixture.start_bundles, [fixture.old])

    # 26 Nov 2026: a website's own file gained an unclosed block while the web server was
    # stopped for the bundle transaction. The upgrade was refused and the previous bundle
    # put back, as it must be; but the check before the restart refused that same new
    # error, so OpenLiteSpeed stayed down for every website until a watchdog started it.
    def test_upgrade_restarts_the_restored_bundle_when_only_a_website_gained_a_fault(self):
        for known in (False, True):
            with self.subTest(known_website=known), tempfile.TemporaryDirectory() as directory:
                fixture = BundleFixture(directory, ROOT / 'plogical/upgrade.py', 'Upgrade',
                                        failure='website-fault-while-stopped', known_website=known)
                self.assertFalse(fixture.call())                       # the upgrade is still refused
                self.assertEqual(fixture.bundle(), fixture.old)        # previous bytes, every file
                self.assertTrue(fixture.active)                        # and the web server runs again
                self.assertEqual(fixture.active_bytes, b'old-core')
                self.assertEqual(fixture.start_bundles, [fixture.old])  # started once, from the old bundle only
                said = '\n'.join(str(call[0][0]) for call in fixture.said.call_args_list)
                self.assertIn('restoring the previous OLS bundle', said)
                self.assertIn('OpenLiteSpeed runs again', said)
                self.assertIn('late.example.invalid', said)
                self.assertNotIn('rollback requires attention', said)
                if known:
                    self.assertNotIn('old.example.invalid', said.split('OpenLiteSpeed runs again')[1])

    def test_upgrade_keeps_the_restored_bundle_stopped_for_any_other_new_fault(self):
        for failure in ('server-fault-while-stopped', 'website-and-server-fault-while-stopped',
                        'website-fault-and-failed-test-while-stopped'):
            for known in (False, True):
                with self.subTest(failure=failure, known_website=known), tempfile.TemporaryDirectory() as directory:
                    fixture = BundleFixture(directory, ROOT / 'plogical/upgrade.py', 'Upgrade',
                                            failure=failure, known_website=known)
                    self.assertFalse(fixture.call())
                    self.assertEqual(fixture.bundle(), fixture.old)
                    self.assertFalse(fixture.active)
                    self.assertEqual(fixture.start_bundles, [])
                    said = '\n'.join(str(call[0][0]) for call in fixture.said.call_args_list)
                    self.assertIn('rollback requires attention', said)
                    self.assertNotIn('OpenLiteSpeed runs again', said)

    def test_a_website_fault_before_the_stop_changes_nothing_and_stops_nothing(self):
        with tempfile.TemporaryDirectory() as directory:
            fixture = BundleFixture(directory, ROOT / 'plogical/upgrade.py', 'Upgrade',
                                    failure='website-fault-while-stopped')
            # The same fault, but already there at the check before the stop.
            real_run = fixture.run

            def run(args, **kwargs):
                if args[-1] == '-t' and fixture.active and fixture.checks:
                    return SimpleNamespace(returncode=2, stdout=fixture.WEBSITE_FAULT, stderr='')
                if args[-1] == '-t':
                    fixture.checks += 1
                return real_run(args, **kwargs)
            fixture.checks = 0
            fixture.run = run
            # A first check of the run records that no website had an error.
            fixture.validate('/usr/local/lsws/bin/openlitespeed')
            self.assertFalse(fixture.call())
            self.assertEqual(fixture.bundle(), fixture.old)
            self.assertTrue(fixture.active)
            self.assertFalse(any(args[-1] in ('stop', 'start') for args in fixture.commands))

    consumers = [('install/installCyberPanel.py', 'InstallCyberPanel'),
                 ('plogical/upgrade.py', 'Upgrade')]

    def test_required_download_integrity_and_abi_failures_do_not_touch_bundle_or_service(self):
        for source, cls in self.consumers:
            for failure in ('corrupt-waf', 'missing-module', 'missing-waf', 'waf-abi', 'missing-assets', 'asset-validation'):
                with self.subTest(consumer=cls, failure=failure), tempfile.TemporaryDirectory() as directory:
                    f = BundleFixture(directory, ROOT / source, cls, failure)
                    self.assertFalse(f.call())
                    self.assertEqual(f.bundle(), f.old)
                    self.assertTrue(f.active)
                    self.assertFalse(any(args[-1] in ('stop', 'start') for args in f.commands))

    def test_backup_failure_aborts_before_service_stop_or_any_replacement(self):
        for source, cls in self.consumers:
            with self.subTest(consumer=cls), tempfile.TemporaryDirectory() as directory:
                f = BundleFixture(directory, ROOT / source, cls, 'backup')
                self.assertFalse(f.call())
                self.assertEqual(f.bundle(), f.old)
                self.assertTrue(f.active)
                self.assertFalse(any(args[-1] in ('stop', 'start') for args in f.commands))

    def test_start_failure_restores_all_previous_bundle_files_and_service(self):
        for source, cls in self.consumers:
            with self.subTest(consumer=cls), tempfile.TemporaryDirectory() as directory:
                f = BundleFixture(directory, ROOT / source, cls, 'startup')
                self.assertFalse(f.call())
                self.assertEqual(f.bundle(), f.old)
                self.assertTrue(f.active)
                self.assertEqual(f.active_bytes, b'old-core')

    def test_rollback_removes_modules_that_did_not_previously_exist(self):
        for source, cls in self.consumers:
            for module in (False, True):
                with self.subTest(consumer=cls, existing_module=module), tempfile.TemporaryDirectory() as directory:
                    f = BundleFixture(directory, ROOT / source, cls, 'startup', module=module, waf=False)
                    self.assertFalse(f.call())
                    self.assertEqual(f.start_bundles[0][f.waf], b'new-waf')
                    self.assertNotIn(f.waf, f.start_bundles[-1])
                    self.assertEqual(f.bundle(), f.old)
                    self.assertTrue(f.active)
                    self.assertEqual(f.active_bytes, b'old-core')

    def test_write_and_version_failures_restore_bundle_and_service(self):
        for source, cls in self.consumers:
            for failure in ('module-write', 'version-timeout', 'asset-apply'):
                with self.subTest(consumer=cls, failure=failure), tempfile.TemporaryDirectory() as directory:
                    f = BundleFixture(directory, ROOT / source, cls, failure)
                    self.assertFalse(f.call())
                    self.assertEqual(f.bundle(), f.old)
                    self.assertTrue(f.active)

    def test_unrelated_process_and_failed_stop_cannot_allow_bundle_replacement(self):
        for source, cls in self.consumers:
            for failure in ('unrelated-process', 'stop'):
                with self.subTest(consumer=cls, failure=failure), tempfile.TemporaryDirectory() as directory:
                    f = BundleFixture(directory, ROOT / source, cls, failure)
                    self.assertFalse(f.call())
                    self.assertEqual(f.bundle(), f.old)
                    self.assertTrue(f.active)

    def test_legacy_fallback_restores_files_and_honors_explicit_absence_markers(self):
        for had_module, had_waf in ((False, False), (True, True)):
            with self.subTest(module=had_module, waf=had_waf), tempfile.TemporaryDirectory() as directory:
                f = BundleFixture(directory, ROOT / 'plogical/upgrade.py', 'Upgrade',
                                  module=had_module, waf=had_waf)
                backup = f.path('/usr/local/lsws/backup-legacy-test')
                backup.mkdir()
                for target, name in ((f.core, 'openlitespeed.backup'),
                                     (f.module, 'cyberpanel_ols.so.backup'),
                                     (f.waf, 'mod_security.so.backup')):
                    if target in f.old:
                        (backup / name).write_bytes(f.old[target])
                    else:
                        (backup / (name + '.absent')).touch()
                    f.path(target).parent.mkdir(parents=True, exist_ok=True)
                    f.path(target).write_bytes(b'new-file')
                f.active_bytes = b'new-file'
                self.assertTrue(f.rollback(str(backup), f.core, f.module))
                self.assertEqual(f.bundle(), f.old)
                self.assertTrue(f.active)
                self.assertEqual(f.active_bytes, b'old-core')

    def test_cannot_stop_an_unrequested_live_service_or_roll_back_under_it(self):
        with tempfile.TemporaryDirectory() as directory:
            f = BundleFixture(directory, ROOT / 'plogical/upgrade.py', 'Upgrade', 'unexpected-start')
            f.active = False
            self.assertFalse(f.call())
            self.assertTrue(f.active)
            self.assertEqual(f.path(f.core).read_bytes(), b'new-core')
            self.assertFalse(any(args[-1] in ('stop', 'start') for args in f.commands))

    def test_incomplete_persisted_receipt_is_refused_before_stopping_service(self):
        with tempfile.TemporaryDirectory() as directory:
            f = BundleFixture(directory, ROOT / 'plogical/upgrade.py', 'Upgrade')
            backup = f.path('/usr/local/lsws/backup-legacy-test')
            backup.mkdir()
            (backup / 'openlitespeed.backup').write_bytes(b'old-core')
            self.assertFalse(f.rollback(str(backup), f.core, f.module))
            self.assertTrue(f.active)
            self.assertFalse(any(args[-1] in ('stop', 'start') for args in f.commands))

    def test_partial_restore_never_restarts_the_old_core(self):
        with tempfile.TemporaryDirectory() as directory:
            f = BundleFixture(directory, ROOT / 'plogical/upgrade.py', 'Upgrade', 'partial-restore')
            self.assertFalse(f.call())
            self.assertFalse(f.active)
            self.assertEqual(len(f.start_bundles), 1)
            self.assertNotEqual(f.bundle(), f.old)

    def test_persisted_rollback_of_stopped_install_remains_stopped(self):
        with tempfile.TemporaryDirectory() as directory:
            f = BundleFixture(directory, ROOT / 'plogical/upgrade.py', 'Upgrade')
            f.active = False
            self.assertTrue(f.call())
            backup = next(f.path('/usr/local/lsws').glob('backup-*'))
            self.assertTrue(f.rollback(str(backup), f.core, f.module))
            self.assertFalse(f.active)
            self.assertEqual(f.start_bundles, [])
            self.assertEqual(f.bundle(), f.old)

    def test_upgrade_rollback_preserves_package_owned_symlink(self):
        with tempfile.TemporaryDirectory() as directory:
            f = BundleFixture(directory, ROOT / 'plogical/upgrade.py', 'Upgrade', 'startup')
            path = f.path(f.module)
            old_name = path.name + '.vendor'
            path.rename(path.with_name(old_name))
            path.symlink_to(old_name)
            self.assertFalse(f.call())
            self.assertEqual(os.readlink(path), old_name)
            self.assertEqual(f.bundle(), f.old)
            self.assertTrue(f.active)

    def test_persisted_rollback_restores_assets_and_reports_restart_failure(self):
        with tempfile.TemporaryDirectory() as directory:
            f = BundleFixture(directory, ROOT / 'plogical/upgrade.py', 'Upgrade')
            self.assertTrue(f.call())
            backup = next(f.path('/usr/local/lsws').glob('backup-*'))
            self.assertTrue((backup / 'security_assets_backup.json').is_file())
            f.failure = 'rollback-start'
            self.assertFalse(f.rollback(str(backup), f.core, f.module))
            self.assertEqual(f.bundle(), f.old)
            self.assertFalse(f.active)

    def test_persisted_rollback_does_not_replace_files_if_stop_fails(self):
        with tempfile.TemporaryDirectory() as directory:
            f = BundleFixture(directory, ROOT / 'plogical/upgrade.py', 'Upgrade')
            self.assertTrue(f.call())
            installed = f.bundle()
            backup = next(f.path('/usr/local/lsws').glob('backup-*'))
            f.failure = 'stop'
            self.assertFalse(f.rollback(str(backup), f.core, f.module))
            self.assertEqual(f.bundle(), installed)
            self.assertTrue(f.active)

    def test_recovered_controller_refusal_precedes_bundle_download_and_service_changes(self):
        with tempfile.TemporaryDirectory() as directory:
            f = BundleFixture(directory, ROOT / 'plogical/upgrade.py', 'Upgrade', 'controller-authorization')
            self.assertFalse(f.call())
            self.assertEqual(f.downloads, [])
            self.assertEqual(f.bundle(), f.old)
            self.assertTrue(f.active)
            self.assertEqual(f.start_bundles, [])

    def test_persisted_rollback_reauthorizes_before_service_changes(self):
        with tempfile.TemporaryDirectory() as directory:
            f = BundleFixture(directory, ROOT / 'plogical/upgrade.py', 'Upgrade')
            self.assertTrue(f.call())
            installed = f.bundle()
            backup = next(f.path('/usr/local/lsws').glob('backup-*'))
            f.failure = 'controller-authorization'
            self.assertFalse(f.rollback(str(backup), f.core, f.module))
            self.assertEqual(f.bundle(), installed)
            self.assertTrue(f.active)

    def test_jammy_policy_refusal_precedes_download_and_service_changes(self):
        with tempfile.TemporaryDirectory() as directory:
            f = BundleFixture(directory, ROOT / 'plogical/upgrade.py', 'Upgrade',
                              'recovery-policy', platform='ubuntu22')
            self.assertFalse(f.call())
            self.assertEqual(f.downloads, [])
            self.assertEqual(f.bundle(), f.old)
            self.assertTrue(f.active)
            self.assertEqual(f.start_bundles, [])

    def test_policy_incompatible_backup_refuses_before_stopping_service(self):
        with tempfile.TemporaryDirectory() as directory:
            f = BundleFixture(directory, ROOT / 'plogical/upgrade.py', 'Upgrade', platform='ubuntu22')
            f.path('/usr/local/lsws/.cyberpanel-stock-recovery-policy').write_bytes(b'policy fixture')
            self.assertTrue(f.call())
            installed = f.bundle()
            backup = next(f.path('/usr/local/lsws').glob('backup-*'))
            f.commands.clear()
            f.failure = 'policy-backup'
            self.assertFalse(f.rollback(str(backup), f.core, f.module))
            self.assertEqual(f.bundle(), installed)
            self.assertTrue(f.active)
            self.assertNotIn(('lswsctrl', 'stop'), f.commands)

    def test_policy_refuses_nonregular_core_backup_before_stop(self):
        for shape in ('symlink', 'fifo'):
            with self.subTest(shape=shape), tempfile.TemporaryDirectory() as directory:
                f = BundleFixture(directory, ROOT / 'plogical/upgrade.py', 'Upgrade', platform='ubuntu22')
                f.path('/usr/local/lsws/.cyberpanel-stock-recovery-policy').write_bytes(b'policy fixture')
                self.assertTrue(f.call())
                installed = f.bundle()
                backup = next(f.path('/usr/local/lsws').glob('backup-*'))
                core = backup / 'openlitespeed.backup'
                core.unlink()
                if shape == 'symlink': core.symlink_to(f.path(f.core))
                else: os.mkfifo(core, 0o600)
                f.commands.clear()
                self.assertFalse(f.rollback(str(backup), f.core, f.module))
                self.assertEqual(f.bundle(), installed)
                self.assertTrue(f.active)
                self.assertNotIn(('lswsctrl', 'stop'), f.commands)

    def test_jammy_upgrade_and_rollback_preserve_policy_file(self):
        with tempfile.TemporaryDirectory() as directory:
            f = BundleFixture(directory, ROOT / 'plogical/upgrade.py', 'Upgrade', platform='ubuntu22')
            policy = f.path('/usr/local/lsws/.cyberpanel-stock-recovery-policy')
            policy.write_bytes(b'CYBERPANEL_STOCK_RECOVERY_V1\nAUTO_SSL=disabled\n')
            policy.chmod(0o600)
            before = policy.read_bytes(), policy.stat()
            config = binary_configs(ROOT / 'plogical/upgrade.py', 'Upgrade')['ubuntu22']
            self.assertTrue(f.call())
            # The upgrade authorizes exactly the bundle it places.
            self.assertEqual(f.authorized_candidates[-1],
                             tuple(config['sha256'][kind] for kind in ('binary', 'module', 'modsec')))
            backup = next(f.path('/usr/local/lsws').glob('backup-*'))
            self.assertTrue(f.rollback(str(backup), f.core, f.module))
            # The rollback authorizes the bundle read from its backups (this fixture's
            # digest gives the configured core hash for every file).
            self.assertEqual(f.authorized_candidates[-1], (config['sha256']['binary'],) * 3)
            self.assertEqual(policy.read_bytes(), before[0])
            for attr in ('st_ino', 'st_mode', 'st_uid', 'st_gid', 'st_nlink'):
                self.assertEqual(getattr(policy.stat(), attr), getattr(before[1], attr))

    def vendor_core(self, directory, failure=None, **options):
        fixture = BundleFixture(directory, ROOT / 'plogical/upgrade.py', 'Upgrade', failure, split=True, **options)
        return fixture, {'returncode': 1, 'errors': [BundleFixture.ABI]}

    def test_vendor_core_beside_our_module_is_replaced_by_the_complete_bundle(self):
        for waf in (True, False):
            with self.subTest(previous_waf=waf), tempfile.TemporaryDirectory() as directory:
                f, baseline = self.vendor_core(directory, waf=waf)
                self.assertTrue(f.call(baseline))
                self.assertEqual({f.core: b'new-core', f.module: b'new-module', f.waf: b'new-waf', f.admin: b'new-admin'},
                                 f.bundle())
                self.assertTrue(f.active)
                self.assertEqual(f.active_bytes, b'new-core')
                self.assertFalse(f.path(f.policy).exists())  # Only the Jammy core has the AutoSSL policy.
                receipt = next(f.path('/usr/local/lsws').glob('backup-*/security_assets_backup.json'))
                self.assertEqual(json.loads(receipt.read_text())['split'], baseline)

    def test_vendor_core_is_restored_and_restarted_when_the_bundle_cannot_be_activated(self):
        for failure in ('config', 'startup', 'module-write', 'asset-apply', 'version-timeout'):
            with self.subTest(failure=failure), tempfile.TemporaryDirectory() as directory:
                f, baseline = self.vendor_core(directory, failure)
                self.assertFalse(f.call(baseline))
                self.assertEqual(f.bundle(), f.old)
                self.assertTrue(f.active)  # No worse than before: the same vendor core is serving again.
                self.assertEqual(f.active_bytes, b'old-core')
                self.assertEqual(f.start_bundles[-1], f.old)

    def test_vendor_core_that_differs_from_the_recorded_state_is_neither_replaced_nor_restarted(self):
        with tempfile.TemporaryDirectory() as directory:
            f, baseline = self.vendor_core(directory)
            self.assertFalse(f.call({'returncode': 2, 'errors': [BundleFixture.ABI, '[ERROR] earlier fault']}))
            self.assertEqual(f.bundle(), f.old)
            self.assertTrue(f.active)
            self.assertFalse(any(args[-1] in ('stop', 'start') for args in f.commands))
        with tempfile.TemporaryDirectory() as directory:
            f, baseline = self.vendor_core(directory, 'config')
            f.drift = True
            self.assertFalse(f.call(baseline))
            self.assertEqual(f.bundle(), f.old)  # Restored byte for byte, but not the state we recorded.
            self.assertFalse(f.active)
            self.assertEqual(f.start_bundles, [])

    def test_transaction_without_a_baseline_still_refuses_a_vendor_core_beside_our_module(self):
        with tempfile.TemporaryDirectory() as directory:
            f, baseline = self.vendor_core(directory)
            self.assertFalse(f.call())
            self.assertEqual(f.bundle(), f.old)
            self.assertTrue(f.active)
            self.assertFalse(any(args[-1] in ('stop', 'start') for args in f.commands))

    def test_jammy_repair_keeps_native_autossl_inactive_and_rollback_removes_only_its_policy(self):
        with tempfile.TemporaryDirectory() as directory:
            f, baseline = self.vendor_core(directory, platform='ubuntu22')
            self.assertTrue(f.call(baseline))
            self.assertEqual(f.path(f.policy).read_bytes(), b'CYBERPANEL_STOCK_RECOVERY_V1\nAUTO_SSL=disabled\n')
            self.assertEqual(f.bound[2], binary_configs(ROOT / 'plogical/upgrade.py', 'Upgrade')['ubuntu22']['sha256']['binary'])
            # Only this repair asks for the reviewed controller beside a vendor core.
            self.assertEqual(f.authorized_repairs, [True])
        for failure in ('config', 'asset-apply', 'startup'):
            with self.subTest(failure=failure), tempfile.TemporaryDirectory() as directory:
                f, baseline = self.vendor_core(directory, failure, platform='ubuntu22')
                self.assertFalse(f.call(baseline))
                self.assertFalse(f.path(f.policy).exists())
                self.assertEqual(f.bundle(), f.old)
                self.assertTrue(f.active)
        # A policy left by an earlier repair is kept, also when this repair fails.
        policy = b'CYBERPANEL_STOCK_RECOVERY_V1\nAUTO_SSL=disabled\n'
        for failure in (None, 'config'):
            with self.subTest(existing_policy=True, failure=failure), tempfile.TemporaryDirectory() as directory:
                f, baseline = self.vendor_core(directory, failure, platform='ubuntu22')
                f.path(f.policy).write_bytes(policy)
                self.assertEqual(bool(f.call(baseline)), failure is None)
                self.assertEqual(f.path(f.policy).read_bytes(), policy)
                self.assertTrue(f.active)
                self.assertEqual(f.active_bytes, b'new-core' if failure is None else b'old-core')
        with tempfile.TemporaryDirectory() as directory:
            f = BundleFixture(directory, ROOT / 'plogical/upgrade.py', 'Upgrade', platform='ubuntu22')
            self.assertTrue(f.call())  # An ordinary Jammy upgrade never creates the policy.
            self.assertFalse(f.path(f.policy).exists())
            self.assertIsNone(f.bound)
            self.assertEqual(f.authorized_repairs, [False])
        with tempfile.TemporaryDirectory() as directory:
            f, baseline = self.vendor_core(directory)  # The repair on another system binds no policy.
            self.assertTrue(f.call(baseline))
            self.assertEqual(f.authorized_repairs, [False])

    def test_success_installs_the_complete_required_bundle(self):
        for source, cls in self.consumers:
            for waf in (False, True):
                with self.subTest(consumer=cls, existing_waf=waf), tempfile.TemporaryDirectory() as directory:
                    f = BundleFixture(directory, ROOT / source, cls, waf=waf)
                    self.assertTrue(f.call())
                    if cls == 'InstallCyberPanel':
                        cleanup = load_method(ROOT / 'install/install.py',
                                              'preFlightsChecks', 'modSecPreReqs')
                        cleanup.__globals__['is_el10_release'] = lambda: False
                        cleanup(SimpleNamespace(server_root_path=str(f.path('/usr/local/lsws'))))
                    expected = {f.core: b'new-core', f.module: b'new-module', f.waf: b'new-waf', f.admin: b'new-admin'}
                    self.assertIn('modsec', f.downloads)
                    self.assertEqual(f.bundle(), expected)
                    self.assertTrue(f.active)
                    self.assertEqual(f.active_bytes, b'new-core')


if __name__ == '__main__':
    unittest.main()
