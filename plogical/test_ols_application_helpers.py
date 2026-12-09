"""The helper OpenLiteSpeed leaves beside each PHP process is not an unmanaged server.

With namespace isolation (`namespace` in httpd_config.conf) the CGI daemon starts
each PHP process in a new session and leaves a copy of itself, titled like the
CGI daemon, as that PHP process's child. On a busy server they are always there.
The upgrade took them for unmanaged OpenLiteSpeed processes and stopped with
exit 78 on every run (our shared-eu server, 9 Dec 2026: "PID 533570 (parent
533569, openlitespeed (lscgid), /system.slice/lshttpd.service)", where 533569 was
lsphp). They also outlive a stop of OpenLiteSpeed with their PHP process, and once
the binary was replaced they run a deleted copy of it. When their PHP process
exits they end with it (they ask for SIGTERM when their parent dies); in that
moment they are looked at again instead of being counted.

Runs on Python 3.6 and later, as root or not.
"""
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from plogical import olsServiceControl as control

MAIN = b'openlitespeed (lshttpd - main)\x00'
WORKER = b'openlitespeed (lshttpd - #01)\x00'
CGID = b'openlitespeed (lscgid)\x00'
PHP = b'lsphp\x00'


class ApplicationHelperTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.binary = self.root / 'bin/openlitespeed'
        self.binary.parent.mkdir()
        self.binary.write_bytes(b'installed core fixture')
        self.replaced = self.root / 'replaced-core'  # what a running copy shows once the file was replaced
        self.replaced.write_bytes(b'earlier core fixture')
        self.lsphp = self.root / 'lsphp83/bin/lsphp'
        self.lsphp.parent.mkdir(parents=True)
        self.lsphp.write_bytes(b'php fixture')
        self.proc = self.root / 'proc'
        self.proc.mkdir()
        # The running server: master 200 (session 199), a worker and its CGI daemon.
        self.process(200, 1, '500', MAIN, session=199)
        self.process(201, 200, '501', WORKER, session=199)
        self.process(202, 200, '502', CGID, session=199)
        # A PHP process its CGI daemon started (new session) and the helper beside it.
        self.process(300, 202, '600', PHP, session=300, executable=self.lsphp, comm='lsphp')
        self.process(301, 300, '600', CGID, session=300)
        # PHP and its helper left running under init by an earlier restart, started before the master.
        self.process(400, 1, '100', PHP, session=400, executable=self.lsphp, comm='lsphp')
        self.process(401, 400, '100', CGID, session=400)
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
        self.service.kill = lambda pid, number: self.killed.append(pid)
        # A clock that moves only when the code under test pauses; each pause runs the next queued step.
        self.clock, self.steps, self.pauses = [1000.0], [], []
        for target, replacement in (('monotonic', lambda: self.clock[0]), ('sleep', self.pause)):
            patcher = patch.object(control.time, target, side_effect=replacement)
            patcher.start()
            self.addCleanup(patcher.stop)

    def pause(self, delay):
        self.pauses.append(delay)
        self.clock[0] += delay
        if self.steps:
            self.steps.pop(0)()

    def waited(self):
        # Rounded: Python before 3.12 sums fifty 0.1 s pauses to 4.999...
        return round(sum(self.pauses), 6)

    def process(self, pid, parent, ticks, cmdline, session, group='lshttpd.service', executable=None,
                comm='litespeed'):
        entry = self.proc / str(pid)
        entry.mkdir()
        (entry / 'comm').write_text(comm + '\n')
        (entry / 'exe').symlink_to(executable or self.binary)
        fields = ['S', str(parent), str(session), str(session)] + ['0'] * 15 + [ticks]
        (entry / 'stat').write_text('%s (%s) %s\n' % (pid, comm, ' '.join(fields)))
        (entry / 'cgroup').write_text('0::/system.slice/' + group + '\n')
        (entry / 'cmdline').write_bytes(cmdline)

    def remove(self, pid):
        for path in (self.proc / str(pid)).iterdir():
            path.unlink()
        (self.proc / str(pid)).rmdir()

    def refused(self):
        with self.assertRaisesRegex(RuntimeError, 'unmanaged OLS process') as raised:
            self.service._native_state()
        self.assertNotIsInstance(raised.exception, control.OLSPreviousGeneration)
        return str(raised.exception)

    def test_helpers_beside_php_are_not_processes_of_the_server(self):
        self.assertEqual(self.service._native_state(), (200, '500', 'lshttpd.service'))
        self.assertEqual(sorted(self.service._observed_processes), [200, 201, 202])
        self.assertEqual(self.killed, [])

    def test_a_helper_running_the_replaced_binary_is_still_only_a_helper(self):
        for pid, parent, ticks, session in ((301, 300, '600', 300), (401, 400, '100', 400)):
            self.remove(pid)
            self.process(pid, parent, ticks, CGID, session=session, executable=self.replaced)
        self.assertEqual(self.service._native_state(), (200, '500', 'lshttpd.service'))

    def test_the_stop_completes_while_php_and_its_helpers_keep_running(self):
        self.stop_with(self.master_exits)
        # The binary is replaced next; the helpers keep the copy they were started from.
        for pid, parent, ticks, session in ((301, 300, '600', 300), (401, 400, '100', 400)):
            self.remove(pid)
            self.process(pid, parent, ticks, CGID, session=session, executable=self.replaced)
        self.assertIsNone(self.state())
        for pid in (300, 301, 400, 401):
            self.assertTrue((self.proc / str(pid)).exists())
        self.assertEqual(self.killed, [])

    def stop_with(self, *steps):
        """Stops the server; the stop action queues steps, which run one per pause of the stop's wait."""
        original = self.state()

        def systemctl(command, **options):
            self.assertEqual(command, ['systemctl', 'stop', 'lshttpd.service'])
            self.steps.extend(steps)
            return SimpleNamespace(returncode=0)
        with patch.object(control.watchdog, 'inspect_watchdog', return_value=[]), \
                patch.object(self.service, 'verify_mapped_bundle'), \
                patch.object(control.subprocess, 'run', side_effect=systemctl), patch('builtins.print'):
            self.assertIsNone(self.service.change('stop', original))

    def state(self):
        with patch.object(control.watchdog, 'inspect_watchdog', return_value=[]):
            return self.service.state()

    def master_exits(self):
        for pid in (200, 201, 202):
            self.remove(pid)
        control.run.return_value = SimpleNamespace(returncode=0, stdout='litespeed is not running.')

    def php_exits(self, php, helper, executable=None):
        """The moments while PHP process `php` exits: first its executable can no longer be read while
        the helper is still its child; then the helper has init as parent (and the SIGTERM it asked for)."""
        def exiting():
            (self.proc / str(php) / 'exe').unlink()

        def reparented():
            self.remove(php)
            self.remove(helper)
            self.process(helper, 1, '600', CGID, session=php, executable=executable)
        return exiting, reparented

    def gone(self, *pids):
        return lambda: [self.remove(pid) for pid in pids]

    def test_a_helper_whose_php_is_exiting_is_looked_at_again(self):
        exiting, reparented = self.php_exits(300, 301)
        exiting()
        self.steps.extend([reparented, self.gone(301)])
        self.assertEqual(self.service._native_state(), (200, '500', 'lshttpd.service'))
        self.assertEqual(self.pauses, [0.1, 0.1])
        self.assertEqual(sorted(self.service._observed_processes), [200, 201, 202])

    def test_a_helper_still_there_after_five_seconds_counts_as_before(self):
        exiting, reparented = self.php_exits(300, 301)
        exiting()
        reparented()
        self.assertIn('PID 301 (parent 1, openlitespeed (lscgid)', self.refused())
        self.assertTrue(5 <= self.waited() < 5.2, self.pauses)

    def orphan(self, pid):
        # A helper whose PHP process ended: under init, in the session the PHP process led.
        self.process(pid, 1, str(pid), CGID, session=pid - 1)

    def test_helpers_ending_one_after_another_are_each_given_their_time(self):
        # A busy server: a PHP process ends every 0.5 s and its helper takes a second to go.
        def churn(pid):
            def step():
                self.orphan(pid)
                if pid - 2 >= 1001 and (self.proc / str(pid - 2)).exists():
                    self.remove(pid - 2)
            return step
        self.orphan(1001)
        for pid in range(1002, 1041):
            self.steps.extend([lambda: None] * 4 + [churn(pid)])  # 0.5 s apart at 0.1 s per look
        self.steps.extend([lambda: None] * 10 + [self.gone(1039), lambda: None, self.gone(1040)])
        self.assertEqual(self.service._native_state(), (200, '500', 'lshttpd.service'))
        self.assertTrue(19 < self.waited() < 30, self.waited())

    def test_one_look_waits_thirty_seconds_at_most(self):
        def churn(pid):
            def step():
                self.orphan(pid)
                if (self.proc / str(pid - 1)).exists():
                    self.remove(pid - 1)
            return step
        self.orphan(2001)
        self.steps.extend(churn(pid) for pid in range(2002, 2400))  # a new one at every look
        self.assertIn('(parent 1, openlitespeed (lscgid)', self.refused())
        self.assertTrue(30 <= self.waited() < 30.2, self.waited())

    def test_after_the_replacement_too(self):
        self.master_exits()
        exiting, reparented = self.php_exits(300, 301, executable=self.replaced)
        reparented()
        self.steps.append(self.gone(301))
        self.assertIsNone(self.state())
        self.assertEqual(self.pauses, [0.1])
        self.process(301, 1, '600', CGID, session=300, executable=self.replaced)  # one that stays
        with self.assertRaisesRegex(RuntimeError, 'A different or deleted LiteSpeed process is active'):
            self.state()

    def test_a_php_process_that_exits_while_the_stop_waits(self):
        exiting, reparented = self.php_exits(300, 301)

        def master_and_php_exit():
            self.master_exits()
            exiting()
        self.stop_with(master_and_php_exit, reparented, self.gone(301))
        self.assertIsNone(self.state())
        self.assertEqual(self.killed, [])

    def test_the_servers_own_cgi_daemon_is_not_looked_at_again(self):
        self.state()
        self.remove(202)
        self.process(202, 1, '502', CGID, session=199)  # under init although the server's master runs
        self.assertIn('PID 202 (parent 1', self.refused())
        self.assertEqual(self.pauses, [])

    def test_a_cgi_daemon_under_another_program_outside_its_session_stays_unmanaged(self):
        self.remove(301)
        self.process(301, 300, '600', CGID, session=199)
        self.assertIn('PID 301 (parent 300, openlitespeed (lscgid)', self.refused())

    def test_a_server_title_under_php_stays_unmanaged(self):
        for title in (MAIN, WORKER):
            with self.subTest(title):
                self.setUp()
                self.remove(301)
                self.process(301, 300, '600', title, session=300)
                self.refused()

    def test_a_helper_outside_its_parents_control_group_stays_unmanaged(self):
        self.remove(301)
        self.process(301, 300, '600', CGID, session=300, group='other.service')
        self.refused()

    def test_a_cgi_daemon_under_init_that_is_younger_than_the_master_stays_unmanaged(self):
        self.process(500, 1, '900', CGID, session=500)
        self.refused()

    def test_a_cgi_daemon_under_a_replaced_openlitespeed_is_no_helper(self):
        # Its parent runs LiteSpeed, which is refused for itself as before.
        self.process(600, 1, '50', MAIN, session=600, executable=self.replaced)
        self.process(601, 600, '50', CGID, session=600)
        with self.assertRaisesRegex(RuntimeError, 'A different or deleted LiteSpeed process is active'):
            self.service._native_state()

    def test_another_litespeed_binary_that_is_no_helper_is_still_refused(self):
        self.process(700, 1, '50', WORKER, session=700, executable=self.replaced)
        with self.assertRaisesRegex(RuntimeError, 'A different or deleted LiteSpeed process is active'):
            self.service._native_state()


if __name__ == '__main__':
    unittest.main()
