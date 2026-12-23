"""Run real Bash/legacy watchers, pidfd handoff and flock in a disposable PID namespace."""
import fcntl
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
import time
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

REPO = Path(__file__).resolve().parent.parent
IMAGE = os.environ.get('CP_OLS_NATIVE_SERVICE_IMAGE')
LEGACY = os.environ.get('CP_OLS_NATIVE_LEGACY_WATCHDOG')


def wait_for(predicate):
    end = time.monotonic() + 6
    while time.monotonic() < end:
        try:
            result = predicate()
        except (FileNotFoundError, ProcessLookupError):
            result = False
        if result:
            return result
        time.sleep(.04)
    raise AssertionError('Timed out waiting for the watchdog fixture')


def wait_for_watchdog_snapshot(inspect, expected, live_identity, timeout=2):
    """Wait only for an exact read-only snapshot of this fixture's known owners."""
    expected = sorted(expected)
    deadline = time.monotonic() + timeout
    last_refusal = None
    while time.monotonic() < deadline:
        for pid, ticks, unused_kind in expected:
            if live_identity(pid) != ticks:
                raise RuntimeError('A known watchdog fixture identity changed')
        try:
            observed = inspect()
        except RuntimeError as error:
            # A /proc snapshot can cross a Bash child fork/exec boundary. The
            # production guard keeps refusing; no handoff or mutation is retried.
            last_refusal = error
            time.sleep(.04)
            continue
        if sorted(record[:3] for record in observed) != expected:
            raise AssertionError('Unexpected watchdog in the fixture snapshot')
        for pid, ticks, unused_kind in expected:
            if live_identity(pid) != ticks:
                raise RuntimeError('A known watchdog fixture identity changed')
        return observed
    raise RuntimeError('Watchdog fixture snapshot did not settle: ' + str(last_refusal))


def guest():
    from olsWatchdog import (ALIAS, COOPERATIVE, LEGACY as LEGACY_HASH, SCRIPT, hash_file,
                             inspect_watchdog, prepare_watchdog, process_fields, sleep_child)
    root = Path('/usr/local/lsws')
    root.mkdir(exist_ok=True)
    SCRIPT.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy('/legacy', SCRIPT)
    SCRIPT.chmod(0o700)
    ALIAS.parent.mkdir(parents=True, exist_ok=True)
    ALIAS.symlink_to(SCRIPT)
    assert hash_file(SCRIPT) == LEGACY_HASH
    # Record manager requests locally. The container has no host PID namespace,
    # socket or network. The PHP-kill branch must not execute while locked.
    stub = ALIAS.parent / 'systemctl'
    stub.write_text('#!/bin/sh\necho "$@" >>/tmp/controller\nexit 0\n')
    stub.chmod(0o755)
    service_env = dict(os.environ, PATH='/usr/local/bin:/usr/bin:/bin')
    def launch(args):
        code = ('import subprocess; p=subprocess.Popen(%r, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL);'
                'print(p.pid)' % args)
        return int(subprocess.check_output([sys.executable, '-c', code], env=service_env))
    old = launch(['/bin/bash', str(ALIAS), 'lsws'])
    maria = launch(['/bin/bash', str(ALIAS), 'mariadb'])
    def idle(pid):
        entry = Path('/proc') / str(pid)
        children = (entry / ('task/%d/children' % pid)).read_text().split()
        return len(children) == 1 and sleep_child(Path('/proc') / children[0])
    wait_for(lambda: idle(old) and idle(maria))
    maria_ticks = process_fields(Path('/proc') / str(maria))[19]
    lockfile = root / '.ols-bundle-install.lock'
    with lockfile.open('w') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        original = inspect_watchdog(root, allow_legacy=True)
        assert len(original) == 1 and original[0][0] == old
        for attempt in ('stopped', 'ambiguous'):
            ambiguous = None
            if attempt == 'ambiguous':
                ambiguous = launch(['/bin/bash', '-x', str(ALIAS), 'web'])
                wait_for(lambda: idle(ambiguous))
            try:
                prepare_watchdog(root, attempt != 'stopped', script='/candidate')
            except RuntimeError:
                pass
            else:
                raise AssertionError('Did not refuse ' + attempt)
            assert hash_file(SCRIPT) == LEGACY_HASH and idle(old)
            if ambiguous:
                # This is the PID returned by our own bounded disposable process.
                os.kill(ambiguous, 15)
                wait_for(lambda: not (Path('/proc') / str(ambiguous)).exists())
        # A blocked/ignored signal must be refused before touching the active
        # monitor or its installed script. Override only this test's /proc read.
        status_path = Path('/proc') / str(old) / 'status'
        original_read = Path.read_text
        def ignoring_term(path, *args, **kwargs):
            text = original_read(path, *args, **kwargs)
            if path == status_path:
                lines = text.splitlines()
                lines = [('SigIgn:\t0000000000004000' if line.startswith('SigIgn:') else line) for line in lines]
                return '\n'.join(lines)
            return text
        with patch.object(Path, 'read_text', ignoring_term):
            try:
                prepare_watchdog(root, True, script='/candidate')
            except RuntimeError as error:
                assert 'normal termination' in str(error)
            else:
                raise AssertionError('Ignored TERM did not refuse')
        assert hash_file(SCRIPT) == LEGACY_HASH and inspect_watchdog(root, allow_legacy=True) == original
        before = Path('/tmp/controller').read_text()
        # Crash boundary between successor acknowledgement and retiring the
        # original. The retry must adopt that waiter, not launch a duplicate.
        successors = []
        original_popen = subprocess.Popen
        def start_successor(*args, **kwargs):
            process = original_popen(*args, **kwargs)
            fields = process_fields(Path('/proc') / str(process.pid))
            successors.append((process.pid, fields[19], 'cooperative'))
            return process
        with patch('olsWatchdog.subprocess.Popen', side_effect=start_successor), \
                patch('olsWatchdog.signal.pidfd_send_signal', side_effect=RuntimeError('injected interruption')):
            try:
                prepare_watchdog(root, True, script='/candidate')
            except RuntimeError as error:
                assert 'injected interruption' in str(error)
            else:
                raise AssertionError('Missing interrupted handoff')
        assert len(successors) == 1
        def live_identity(pid):
            fields = process_fields(Path('/proc') / str(pid))
            return fields[19] if fields[0] not in ('X', 'Z') else None
        waiting = wait_for_watchdog_snapshot(
            lambda: inspect_watchdog(root, allow_legacy=True),
            [original[0][:3], successors[0]], live_identity)
        assert len(waiting) == 2 and hash_file(SCRIPT) == COOPERATIVE and idle(old)
        waiter = next(r[0] for r in waiting if r[2] == 'cooperative')
        prepare_watchdog(root, True, script='/candidate')
        current = inspect_watchdog(root)
        assert len(current) == 1 and current[0][0] == waiter and waiter != old and current[0][2] == 'cooperative'
        assert hash_file(SCRIPT) == COOPERATIVE and not (Path('/proc') / str(old)).exists()
        time.sleep(1.3)
        assert Path('/tmp/controller').read_text() == before
        prepare_watchdog(root, True, script='/candidate')
        assert inspect_watchdog(root)[0][:3] == current[0][:3]
    assert process_fields(Path('/proc') / str(maria))[19] == maria_ticks
    assert idle(maria)
    # Start a new cooperative iteration without waiting for the live watcher's
    # usual minute-long sleep. Its manager child must see the shared lock held,
    # and must not inherit the lock descriptor itself.
    stub.write_text('#!/bin/sh\nif flock -xn /usr/local/lsws/.ols-bundle-install.lock -c true; then exit 2; fi\n'
                    'for f in /proc/self/fd/*; do [ "$(readlink "$f")" != /usr/local/lsws/.ols-bundle-install.lock ] || exit 3; done\n'
                    'echo "$@" >>/tmp/locked-check\nexit 0\n')
    launch(['/bin/bash', str(SCRIPT), 'lsws'])
    wait_for(lambda: Path('/tmp/locked-check').is_file())
    print('positive handoff; stopped/ambiguous refusal; shared-lock exclusion; no inherited lock; MariaDB preserved')


class WatchdogSnapshotReadinessTests(unittest.TestCase):
    def setUp(self):
        self.expected = [(12, '100', 'legacy'), (34, '200', 'cooperative')]
        self.observed = [entry + (1, ['lsws']) for entry in self.expected]
        self.identities = {12: '100', 34: '200'}

    def test_transient_refusal_requires_a_fresh_exact_snapshot(self):
        inspect = Mock(side_effect=[RuntimeError('missing executing descriptor'), self.observed])
        with patch.object(time, 'sleep'):
            self.assertEqual(wait_for_watchdog_snapshot(
                inspect, self.expected, self.identities.get), self.observed)
        self.assertEqual(inspect.call_count, 2)

    def test_persistent_foreign_candidate_refusal_is_not_accepted(self):
        inspect = Mock(side_effect=RuntimeError('unverified foreign candidate'))
        with patch.object(time, 'monotonic', side_effect=[0, 0, .04, .08, .12]), \
                patch.object(time, 'sleep'):
            with self.assertRaisesRegex(RuntimeError, 'did not settle.*foreign candidate'):
                wait_for_watchdog_snapshot(inspect, self.expected, self.identities.get, timeout=.1)
        self.assertEqual(inspect.call_count, 3)

    def test_unknown_watcher_in_a_complete_snapshot_is_immediately_rejected(self):
        inspect = Mock(return_value=self.observed + [(56, '300', 'cooperative', 1, ['lsws'])])
        with self.assertRaisesRegex(AssertionError, 'Unexpected watchdog'):
            wait_for_watchdog_snapshot(inspect, self.expected, self.identities.get)
        inspect.assert_called_once()

    def test_changed_known_identity_is_rejected_before_snapshot(self):
        inspect = Mock()
        self.identities[34] = 'reused-pid'
        with self.assertRaisesRegex(RuntimeError, 'identity changed'):
            wait_for_watchdog_snapshot(inspect, self.expected, self.identities.get)
        inspect.assert_not_called()

    def test_known_identity_must_survive_the_snapshot(self):
        def inspect():
            self.identities[34] = 'reused-pid'
            return self.observed
        with self.assertRaisesRegex(RuntimeError, 'identity changed'):
            wait_for_watchdog_snapshot(inspect, self.expected, self.identities.get)


class WatchdogScopeTests(unittest.TestCase):
    def test_boot_watchdog_is_accepted_only_in_the_exact_rc_local_unit(self):
        from plogical.olsWatchdog import manual_session

        with TemporaryDirectory() as directory:
            entry = Path(directory)
            for scope, allowed in (
                ('0::/system.slice/rc-local.service', True),
                ('1:name=systemd:/system.slice/rc-local.service', True),
                ('0::/system.slice/another.service', False),
                ('0::/system.slice/rc-local.service/child.scope', False),
                ('0::/system.slice/rc-local.service\n1:name=systemd:/init.scope', False),
            ):
                with self.subTest(scope=scope):
                    (entry / 'cgroup').write_text(scope + '\n')
                    self.assertEqual(manual_session(entry), allowed)


class WatchdogServiceTests(unittest.TestCase):
    """A legacy monitor that runs inside a systemd service.

    Reported for AlmaLinux 9 (December 2026): the watchdog had been given a unit of
    its own, and every upgrade stopped with "Cannot verify the CyberPanel OLS watchdog".
    """
    GROUP = '/system.slice/cp-watchdog.service'

    def setUp(self):
        import plogical.olsWatchdog as module
        self.module = module
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.proc = Path(directory.name)
        self.process(400, self.GROUP)
        self.record = (400, '900', 'legacy', 1, ['lsws'])
        self.shown = {'Id': 'cp-watchdog.service', 'LoadState': 'loaded', 'ActiveState': 'active',
                      'SubState': 'running', 'MainPID': '400', 'ControlGroup': self.GROUP,
                      'RemainAfterExit': 'no', 'ExecStartPre': '', 'ExecStartPost': '', 'ExecStop': '',
                      'ExecStopPost': ''}
        self.commands = []
        patcher = patch.object(module.subprocess, 'run', side_effect=self.systemctl)
        patcher.start()
        self.addCleanup(patcher.stop)

    def process(self, pid, group):
        entry = self.proc / str(pid)
        entry.mkdir()
        (entry / 'cgroup').write_text('0::%s\n' % group)
        return entry

    def systemctl(self, command, **kwargs):
        self.commands.append(command)
        self.assertEqual(command[:2], ['systemctl', 'show'])
        if self.shown is None:
            return SimpleNamespace(returncode=1, stdout='')
        return SimpleNamespace(returncode=0, stdout=''.join('%s=%s\n' % item for item in self.shown.items()))

    def owning(self):
        return self.module.owning_service(self.record, self.proc)

    def test_the_main_process_of_its_own_service_is_restarted_by_systemd(self):
        self.assertEqual(self.owning(), ('cp-watchdog.service', self.GROUP, True))
        self.assertEqual(self.commands[0][2], 'cp-watchdog.service')

    def test_a_template_instance_in_its_own_slice_is_found_by_its_unit_name(self):
        group = '/system.slice/system-watch.slice/watch@lsws.service'
        (self.proc / '400/cgroup').write_text('0::%s\n' % group)
        self.shown.update(Id='watch@lsws.service', ControlGroup=group)
        self.assertEqual(self.owning(), ('watch@lsws.service', group, True))

    def test_a_service_with_other_commands_around_the_watchdog_is_refused_by_name(self):
        for hook in ('ExecStartPre', 'ExecStartPost', 'ExecCondition', 'ExecStop', 'ExecStopPost'):
            with self.subTest(hook):
                self.shown[hook] = '{ path=/usr/local/bin/watchdog ; argv[]=/usr/local/bin/watchdog kill ; }'
                with self.assertRaisesRegex(RuntimeError, r'PID 400\) runs inside the systemd service '
                                            r'cp-watchdog\.service, which runs further commands when it starts or '
                                            r'stops \(%s\).*systemctl stop cp-watchdog\.service.*OLS was not changed'
                                            % hook):
                    self.owning()
                self.shown[hook] = ''

    def test_a_job_that_cron_started_is_handed_over_like_one_started_by_hand(self):
        group = '/system.slice/crond.service'
        (self.proc / '400/cgroup').write_text('0::%s\n' % group)
        self.process(77, group)  # crond itself
        self.shown.update(Id='crond.service', ControlGroup=group, MainPID='77')
        self.assertEqual(self.owning(), ('crond.service', group, False))

    def test_a_finished_start_up_job_that_stays_active_is_handed_over_that_way_too(self):
        self.shown.update(SubState='exited', MainPID='0', RemainAfterExit='yes')
        self.assertEqual(self.owning(), ('cp-watchdog.service', self.GROUP, False))

    def test_a_service_that_would_end_or_restart_with_the_watchdog_is_refused(self):
        cases = {'no main process': {'MainPID': '0'},
                 'a main process that is gone': {'MainPID': '78'},
                 'finished without RemainAfterExit': {'SubState': 'exited', 'MainPID': '0'},
                 'restarting': {'ActiveState': 'activating', 'SubState': 'auto-restart'},
                 'another control group': {'ControlGroup': '/system.slice/other.service'},
                 'another unit under that name': {'Id': 'alias.service'},
                 'not loaded': {'LoadState': 'not-found'}}
        for name, change in cases.items():
            with self.subTest(name):
                self.setUp()
                self.shown.update(change)
                with self.assertRaisesRegex(RuntimeError, 'inside the systemd service cp-watchdog.service, which'):
                    self.owning()
        self.setUp()
        self.shown = None  # systemctl show fails
        with self.assertRaisesRegex(RuntimeError, 'does not report as loaded and active'):
            self.owning()

    def test_outside_the_system_services_nothing_is_asked_and_the_place_is_named(self):
        for group in ('/user.slice/user-0.slice/user@0.service/app.slice/watch.service',
                      '/system.slice/cp-watchdog.service/sub', '/machine.slice/box.service',
                      '/system.slice/docker.service/x.scope/y.service', '/system.slice'):
            with self.subTest(group):
                (self.proc / '400/cgroup').write_text('0::%s\n' % group)
                with self.assertRaisesRegex(RuntimeError, r'runs in the control group %s, where this upgrade cannot '
                                            r'hand it over safely\. End that watchdog \(kill 400\), run the upgrade '
                                            r'again' % re.escape(group)):
                    self.owning()
        self.assertEqual(self.commands, [])

    def test_the_wait_is_measured_from_a_process_start_time_on_every_supported_python(self):
        # Python 3.6 (the panel's on AlmaLinux 8) has no name for the clock of process start times.
        own = Path('/proc/self/stat').read_text().rsplit(')', 1)[1].split()[19]
        left = self.module.wait_left(own)
        self.assertLessEqual(left, 60)
        self.assertGreater(left, 60 - 3600)   # this test process is younger than an hour

    def test_the_service_must_hold_nothing_but_the_monitor_and_its_wait(self):
        sleep = self.process(401, self.GROUP)
        self.process(50, '/system.slice/sshd.service')
        self.module.alone_in_service(self.record, (sleep, '901'), self.GROUP, self.proc)
        self.process(402, self.GROUP)
        with self.assertRaisesRegex(RuntimeError, r'also runs other processes \(PID 402\).*'
                                                  r'systemctl stop cp-watchdog\.service'):
            self.module.alone_in_service(self.record, (sleep, '901'), self.GROUP, self.proc)


class WatchdogServiceRetirementTests(unittest.TestCase):
    """retire_in_service(): the order of its steps and each of its refusals."""
    GROUP = '/system.slice/cp-watchdog.service'

    def setUp(self):
        import plogical.olsWatchdog as module
        self.module = module
        self.record = (400, '900', 'legacy', 1, ['lsws'])
        self.events = []
        self.left = [40.0]            # seconds of the old monitor's wait that are left
        self.busy = 0                 # later looks during which it is running its check
        self.looks = 0
        self.exits = True
        self.started = 0
        self.successor = [(500, '950', 'cooperative', 1, ['lsws', '--ols-lock-v1'])]
        self.main = ['ActiveState=active', 'MainPID=500']
        self.named = ['ActiveState=active', 'MainPID=400']   # what systemd names before the old one is retired
        self.kill = {'--kill-who=main': 0}
        self.clock = [0.0]

        def idle(record, proc, group=None):
            self.assertEqual((record, group), (self.record, self.GROUP))
            self.looks += 1
            if self.looks > 1 and self.busy:   # the first look finds it waiting
                self.busy -= 1
                raise RuntimeError(module.REFUSAL)
            return Path('/proc/401'), '901'

        def sleep(seconds):
            self.clock[0] += seconds
            self.left[0] -= seconds
            if self.left[0] <= 0 and not self.busy and not self.events:
                self.left[0] = 60.0   # the next wait has begun

        def systemctl(command, **kwargs):
            if command[1] == 'start':
                self.events.append('start ' + command[2])
                return SimpleNamespace(returncode=self.started)
            self.assertEqual((command[:2], command[3:]),
                             (['systemctl', 'kill'], ['--signal=SIGTERM', 'cp-watchdog.service']))
            code = self.kill.get(command[2], 1)
            if not code:
                self.events.append('TERM')
            return SimpleNamespace(returncode=code)

        def main(unit):
            self.assertEqual(unit, 'cp-watchdog.service')
            return self.main if 'TERM' in self.events else self.named

        def monitors(root, proc):
            self.clock[0] += 1
            if isinstance(self.successor, Exception):
                raise self.successor
            return self.successor

        for patcher in (patch.object(module, 'idle_legacy', side_effect=idle),
                        patch.object(module, 'wait_left', side_effect=lambda started: self.left[0]),
                        patch.object(module.time, 'sleep', side_effect=sleep),
                        patch.object(module.time, 'monotonic', side_effect=lambda: self.clock[0]),
                        patch.object(module, 'ended', side_effect=lambda record, proc: self.exits),
                        patch.object(module, 'service_main', side_effect=main),
                        patch.object(module.subprocess, 'run', side_effect=systemctl),
                        patch.object(module, 'check_watchdog', side_effect=monitors),
                        patch.object(module, 'control_group', side_effect=lambda entry: self.GROUP)):
            patcher.start()
            self.addCleanup(patcher.stop)

    def retire(self):
        return self.module.retire_in_service('/usr/local/lsws', '/proc', self.record, 'cp-watchdog.service',
                                             self.GROUP)

    def test_the_old_monitor_is_ended_and_systemd_starts_its_successor(self):
        self.retire()
        self.assertEqual(self.events, ['TERM', 'start cp-watchdog.service'])

    def test_a_monitor_about_to_run_its_check_is_retired_in_its_next_wait(self):
        self.left[0] = 4.0
        self.busy = 3   # the check, between the two waits
        self.retire()
        self.assertEqual(self.events, ['TERM', 'start cp-watchdog.service'])
        self.assertGreaterEqual(self.clock[0], 4)

    def test_a_monitor_that_never_returns_to_its_wait_is_left_alone(self):
        self.left[0] = 4.0
        self.busy = 10 ** 6
        with self.assertRaisesRegex(RuntimeError, 'did not return to its wait; OLS was not changed'):
            self.retire()
        self.assertEqual(self.events, [])

    def test_a_monitor_that_does_not_end_refuses_before_anything_is_started(self):
        self.exits = False
        with self.assertRaisesRegex(RuntimeError, 'did not retire; OLS was not changed'):
            self.retire()
        self.assertEqual(self.events, ['TERM'])

    def test_systemd_sends_the_signal_under_either_name_of_its_option(self):
        self.kill = {'--kill-whom=main': 0}   # a systemd that no longer knows --kill-who
        self.retire()
        self.assertEqual(self.events, ['TERM', 'start cp-watchdog.service'])
        self.setUp()
        self.kill = {}
        with self.assertRaisesRegex(RuntimeError, 'did not retire; OLS was not changed'):
            self.retire()
        self.assertEqual(self.events, [])

    def test_a_service_whose_main_process_changed_meanwhile_is_not_signalled(self):
        for named in (['ActiveState=active', 'MainPID=444'], ['ActiveState=activating', 'MainPID=400'], []):
            with self.subTest(named):
                self.setUp()
                self.named = named
                with self.assertRaisesRegex(RuntimeError, r'cp-watchdog\.service changed while it was being handed '
                                                          r'over; OLS was not changed'):
                    self.retire()
                self.assertEqual(self.events, [])

    def test_a_wait_that_could_have_ended_before_the_monitor_did_is_no_proof(self):
        def late(record, proc):
            self.left[0] = 1.0
            return True
        with patch.object(self.module, 'ended', side_effect=late), \
                self.assertRaisesRegex(RuntimeError, 'Could not prove the old monitor remained idle'):
            self.retire()
        self.assertEqual(self.events, ['TERM'])

    def test_a_service_that_does_not_come_back_says_how_to_start_it(self):
        for name in ('the start fails', 'nothing runs', 'the old script runs', 'another process is its main',
                     'two monitors'):
            with self.subTest(name):
                self.setUp()
                if name == 'the start fails':
                    self.started = 1
                elif name == 'nothing runs':
                    self.successor = []
                elif name == 'the old script runs':
                    self.successor = RuntimeError(self.module.REFUSAL)
                elif name == 'another process is its main':
                    self.main = ['ActiveState=active', 'MainPID=501']
                else:
                    self.successor = self.successor + [(600, '960', 'cooperative', 1, ['lsws', '--ols-lock-v1'])]
                with self.assertRaisesRegex(RuntimeError, r'cp-watchdog\.service did not come back with the new '
                                            r'watchdog script.*systemctl start cp-watchdog\.service.*'
                                            r'OLS was not changed'):
                    self.retire()
                self.assertEqual(self.events, ['TERM', 'start cp-watchdog.service'])

    def test_the_successor_is_waited_for_while_its_shell_is_still_starting(self):
        ready = self.successor
        looks = []

        def monitors(root, proc):
            looks.append(1)
            self.clock[0] += 1
            if len(looks) < 3:
                raise RuntimeError(self.module.REFUSAL)  # the new shell has not re-executed itself yet
            return ready
        with patch.object(self.module, 'check_watchdog', side_effect=monitors):
            self.retire()
        self.assertEqual(len(looks), 3)


class WatchdogTransactionTests(unittest.TestCase):
    @unittest.skipUnless(IMAGE and LEGACY, 'native watchdog fixture not configured')
    def test_real_legacy_watchdog_migrates_under_the_transaction_lock(self):
        command = ['docker', 'run', '--rm', '--init', '--network=none',
                   '-v', str(REPO / 'plogical') + ':/src:ro',
                   '-v', str(REPO / 'CPScripts/watchdog.sh') + ':/candidate:ro',
                   '-v', str(Path(LEGACY).resolve()) + ':/legacy:ro',
                   '-v', str(Path(__file__).resolve()) + ':/guest.py:ro',
                   '-e', 'PYTHONPATH=/src', IMAGE, 'python3', '-B', '/guest.py', 'guest']
        result = subprocess.run(command, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=35)
        self.assertEqual(0, result.returncode, result.stdout.decode())


if __name__ == '__main__' and sys.argv[-1:] == ['guest']:
    guest()
