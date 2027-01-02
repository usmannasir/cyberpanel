"""Coordinate the CyberPanel OLS watchdog with an exclusively locked OLS upgrade."""
import fcntl
import hashlib
import os
from pathlib import Path
import select
import signal
import stat
import subprocess
import tempfile
import time

LEGACY = '102339b7888b253d56eecf9b2e1aac7bfa15f8661c393c2324cb96fd77315634'
COOPERATIVE = 'b4aa22d3f13ee8c1f4b66274d9f961ab1a58bd6732e1ffa069653e822b7fb0c1'
SCRIPT = Path('/etc/cyberpanel/watchdog.sh')
ALIAS = Path('/usr/local/bin/watchdog')
SERVICES = ('lsws', 'web', 'litespeed', 'openlitespeed')
PROTOCOL = '--ols-lock-v1'
REFUSAL = 'Cannot verify the CyberPanel OLS watchdog. Leave OLS and its monitor unchanged and review the OLS watchdog process before retrying.'
# AlmaLinux 8, Rocky Linux 8 and CloudLinux 8 (Python 3.6): a watchdog started by hand, at boot or by cron.
NO_HANDOVER = ('The web server watchdog is running, and the Python of this system cannot hand it over safely. '
               'Nothing was changed. Do these three steps: 1. stop the watchdog: watchdog kill  '
               '2. run the upgrade again  '
               '3. start the watchdog again: nohup watchdog lsws > /dev/null 2>&1 &')


def hash_file(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def process_fields(entry):
    return (entry / 'stat').read_text().rsplit(')', 1)[1].split()


def trusted_file(path):
    info = path.stat()
    if not stat.S_ISREG(info.st_mode) or info.st_uid or info.st_mode & 0o022:
        raise RuntimeError(REFUSAL)
    return info


def inspect_watchdog(root, proc='/proc', allow_legacy=False):
    """Read script bytes from the executing Bash descriptor, never argv alone."""
    monitors = []
    for entry in Path(proc).iterdir():
        if not entry.name.isdigit():
            continue
        candidate = False
        try:
            args = [os.fsdecode(part) for part in (entry / 'cmdline').read_bytes().split(b'\0') if part]
            indexes = [i for i, arg in enumerate(args[:-1])
                       if Path(arg).name in ('watchdog', 'watchdog.sh') and
                       args[i + 1] in SERVICES + ('check', 'status', 'kill')]
            if not indexes:
                if any(arg in SERVICES for arg in args) and (entry / 'fd/255').is_symlink():
                    if os.readlink(str(entry / 'fd/255')).split(' (deleted)')[0] == str(SCRIPT):
                        raise RuntimeError(REFUSAL)
                continue
            candidate = True
            if indexes != [1] or len(args) < 3:
                raise RuntimeError(REFUSAL)
            if args[2] not in SERVICES:
                if args[2] in ('check', 'status', 'kill'):
                    raise RuntimeError('The CyberPanel watchdog is changing monitored services. Retry when it finishes.')
                continue
            pid = int(entry.name)
            fields = process_fields(entry)
            if fields[0] in ('X', 'Z'):
                continue
            if (args[1] not in (str(SCRIPT), str(ALIAS)) or
                    not os.path.samefile(str(entry / 'exe'), '/bin/bash') or
                    (entry / 'status').read_text().split('Uid:', 1)[1].splitlines()[0].split() != ['0'] * 4):
                raise RuntimeError(REFUSAL)
            fd = entry / 'fd/255'
            if os.readlink(str(fd)) not in (str(SCRIPT), str(SCRIPT) + ' (deleted)'):
                raise RuntimeError(REFUSAL)
            trusted_file(fd)
            digest = hash_file(fd)
            if len(args) == 3 and digest == LEGACY:
                if not allow_legacy:
                    raise RuntimeError('An active legacy CyberPanel OLS watchdog must be prepared before changing OLS.')
                kind = 'legacy'
            elif (digest == COOPERATIVE and args[3:4] == [PROTOCOL] and
                  (len(args) == 4 or (len(args) == 7 and all(a.isdigit() for a in args[4:])))):
                kind = 'cooperative'
            else:
                raise RuntimeError(REFUSAL)
            monitors.append((pid, fields[19], kind, int(fields[1]), args[2:]))
        except (FileNotFoundError, ProcessLookupError):
            # An exited PID is benign. Missing script/proc proof on a living
            # candidate is not.
            if candidate and entry.exists():
                raise RuntimeError(REFUSAL)
    parents = {record[0] for record in monitors if record[2] == 'cooperative'}
    monitors = [r for r in monitors if not (r[2] == 'cooperative' and r[3] in parents)]
    if (len(monitors) > 2 or len({r[2] for r in monitors}) != len(monitors) or
            (monitors and Path(root) != Path('/usr/local/lsws'))):
        raise RuntimeError(REFUSAL)
    return monitors


def check_watchdog(root, proc='/proc'):
    return inspect_watchdog(root, proc)


def atomic_script(data, original):
    if SCRIPT.is_symlink() or hash_file(SCRIPT) != original:
        raise RuntimeError(REFUSAL)
    before = trusted_file(SCRIPT)
    info = SCRIPT.parent.stat()
    if SCRIPT.parent.is_symlink() or info.st_uid or info.st_mode & 0o022:
        raise RuntimeError(REFUSAL)
    with tempfile.NamedTemporaryFile(dir=str(SCRIPT.parent), delete=False) as out:
        temp = Path(out.name)
        try:
            out.write(data)
            out.flush()
            os.fchown(out.fileno(), before.st_uid, before.st_gid)
            os.fchmod(out.fileno(), stat.S_IMODE(before.st_mode))
            os.fsync(out.fileno())
            current = SCRIPT.lstat()
            if (current.st_dev, current.st_ino, current.st_mode, current.st_mtime_ns) != (
                    before.st_dev, before.st_ino, before.st_mode, before.st_mtime_ns):
                raise RuntimeError(REFUSAL)
            os.replace(str(temp), str(SCRIPT))
        finally:
            if temp.exists():
                temp.unlink()


def control_group(entry):
    """The systemd control group of a process, or None when the evidence is missing or conflicting."""
    candidates = []
    for line in (entry / 'cgroup').read_text().splitlines():
        hierarchy, controllers, path = line.split(':', 2)
        if (hierarchy == '0' and not controllers) or 'name=systemd' in controllers.split(','):
            candidates.append(path)
    return candidates[0] if len(set(candidates)) == 1 else None


def manual_session(entry):
    path = control_group(entry)
    if path is None:
        return False
    parts = path.strip('/').split('/')
    # AlmaLinux's rc-local.service leaves the boot-started watchdog in its
    # own cgroup after rc.local exits. Limit this to the exact systemd unit.
    return (path in ('/', '/init.scope', '/system.slice/rc-local.service') or
            (len(parts) == 3 and parts[0] == 'user.slice' and parts[1].startswith('user-') and
             parts[1].endswith('.slice') and parts[2].startswith('session-') and parts[2].endswith('.scope')))


def sleep_child(entry):
    args = (entry / 'cmdline').read_bytes().rstrip(b'\0').split(b'\0')
    if args == [b'sleep', b'60']:
        return os.path.samefile(str(entry / 'exe'), '/bin/sleep')
    wrapper = Path('/usr/bin/sleep')
    coreutils = Path('/usr/bin/coreutils')
    if args != [b'/usr/bin/coreutils', b'--coreutils-prog-shebang=sleep', b'/usr/bin/sleep', b'60']:
        return False
    trusted_file(wrapper)
    trusted_file(coreutils)
    return (wrapper.read_bytes() == b'#!/usr/bin/coreutils --coreutils-prog-shebang=sleep\n' and
            os.path.samefile(str(entry / 'exe'), str(coreutils)))


SERVICE_PROPERTIES = ('Id,LoadState,ActiveState,SubState,MainPID,ControlGroup,RemainAfterExit,'
                      'ExecStartPre,ExecStartPost,ExecCondition,ExecStop,ExecStopPost')
# The legacy loop waits this long between two checks (see sleep_child).
WAIT_SECONDS = 60
# The old monitor is retired only while at least this much of its wait is left...
WAIT_MARGIN = 15
# ...and counts as idle throughout when it ended with this much still left.
WAIT_PROOF = 2
# The clock that process start times in /proc are counted on. Python names it from 3.7 on; 7 is its number on Linux.
BOOT_CLOCK = getattr(time, 'CLOCK_BOOTTIME', 7)


def placement_refusal(pid, where, remedy):
    return RuntimeError('The OLS watchdog (PID %d) runs %s, where this upgrade cannot hand it over safely. %s, '
                        'run the upgrade again and start the watchdog again afterwards. OLS was not changed.'
                        % (pid, where, remedy))


def owning_service(record, proc='/proc'):
    """(unit, control group, restarts) for a legacy monitor that runs inside a systemd service.

    A monitor started by hand or by rc.local belongs to no service that looks
    after it (see manual_session). Inside a service there are two cases that can
    be handed over without leaving the server with two monitors or with none:

    restarts=True: the monitor is the main process of a running service that
    holds nothing else and has no other command to run around it. systemd
    itself starts the successor: once the script on disk is the cooperative
    one, the service's own start command runs it, and it stays the service's
    main process (see retire_in_service).

    restarts=False: the service does not look after the monitor at all. It has
    a different, living main process (a job that cron started at boot sits in
    crond.service like that), or it is a finished start-up job that stays
    active (RemainAfterExit, as rc-local.service is). The end of the monitor
    means nothing to such a service, so the monitor is handed over as one
    started by hand is.

    Anything else is refused with the service's name and what to do.
    """
    pid = record[0]
    path = control_group(Path(proc) / str(pid))
    parts = path.strip('/').split('/') if path else []
    if (len(parts) < 2 or parts[0] != 'system.slice' or not parts[-1].endswith('.service')
            or any(part.endswith(('.service', '.scope')) for part in parts[:-1])):
        raise placement_refusal(pid, 'in the control group %s' % (path or 'that cannot be read'),
                                'End that watchdog (kill %d)' % pid)
    unit = parts[-1]

    def refusal(reason):
        return placement_refusal(pid, 'inside the systemd service %s, %s' % (unit, reason),
                                 'Stop that service (systemctl stop %s)' % unit)

    result = subprocess.run(['systemctl', 'show', unit, '--property=' + SERVICE_PROPERTIES],
                            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, universal_newlines=True, timeout=30)
    values = dict(line.split('=', 1) for line in result.stdout.splitlines() if '=' in line)
    if (result.returncode or values.get('Id') != unit or values.get('LoadState') != 'loaded'
            or values.get('ActiveState') != 'active' or values.get('ControlGroup') != path):
        raise refusal('which systemd does not report as loaded and active')
    state, main = values.get('SubState'), values.get('MainPID', '')
    if state == 'running' and main == str(pid):
        hooks = [name for name in ('ExecStartPre', 'ExecStartPost', 'ExecCondition', 'ExecStop', 'ExecStopPost')
                 if values.get(name)]
        if hooks:
            raise refusal('which runs further commands when it starts or stops (%s)' % ', '.join(hooks))
        return unit, path, True
    if ((state == 'running' and main.isdigit() and int(main) > 1 and (Path(proc) / main).is_dir())
            or (state == 'exited' and values.get('RemainAfterExit') == 'yes')):
        return unit, path, False
    raise refusal('which has no main process that outlives the watchdog')


def idle_legacy(record, proc, group=None):
    """`group`: the control group of the service that owning_service() accepted for this monitor."""
    pid, ticks, _, ppid, _ = record
    entry = Path(proc) / str(pid)
    fields = process_fields(entry)
    if (fields[19] != ticks or fields[0] != 'S' or ppid != 1 or
            not (manual_session(entry) if group is None else control_group(entry) == group)):
        raise RuntimeError(REFUSAL)
    status = dict(line.split(':', 1) for line in (entry / 'status').read_text().splitlines() if ':' in line)
    if any(int(status[label].strip(), 16) & (1 << (signal.SIGTERM - 1)) for label in ('SigBlk', 'SigIgn', 'SigCgt')):
        raise RuntimeError('The OLS watchdog does not accept normal termination. Arrange a targeted watchdog maintenance window before upgrading.')
    children = (entry / ('task/%d/children' % pid)).read_text().split()
    if len(children) != 1:
        raise RuntimeError(REFUSAL)
    child = Path(proc) / children[0]
    if not sleep_child(child):
        raise RuntimeError(REFUSAL)
    return child, process_fields(child)[19]


def alone_in_service(record, child, group, proc):
    """The service's control group must hold the monitor and its wait, nothing else: systemd ends
    every process of a service when its main process has ended."""
    own = {str(record[0]), child[0].name}
    for entry in Path(proc).iterdir():
        if not entry.name.isdigit() or entry.name in own:
            continue
        try:
            inside = control_group(entry) == group
        except (FileNotFoundError, ProcessLookupError):
            continue
        if inside:
            raise placement_refusal(record[0], 'inside a systemd service that also runs other processes (PID %s)'
                                    % entry.name, 'Stop that service (systemctl stop %s)' % group.rsplit('/', 1)[1])


def wait_left(started):
    """Seconds until a `sleep 60` with this start time (clock ticks since boot, as text) can end."""
    age = time.clock_gettime(BOOT_CLOCK) - int(started) / os.sysconf('SC_CLK_TCK')
    return WAIT_SECONDS - age


def service_main(unit):
    """What systemd reports for the unit, as ['ActiveState=...', 'MainPID=...']."""
    shown = subprocess.run(['systemctl', 'show', unit, '--property=MainPID,ActiveState'], stdout=subprocess.PIPE,
                           stderr=subprocess.DEVNULL, universal_newlines=True, timeout=30)
    return sorted(shown.stdout.split())


def ended(record, proc):
    """Whether the process of this record (PID and start time) is gone."""
    try:
        fields = process_fields(Path(proc) / str(record[0]))
    except (FileNotFoundError, ProcessLookupError):
        return True
    return fields[19] != record[1] or fields[0] in ('Z', 'X', 'x')


def retire_in_service(root, proc, legacy, unit, group):
    """Retire a legacy monitor that is the main process of its own service; systemd starts the successor.

    The script on disk is already the cooperative one, so the service's own start
    command runs it, in the service's control group and as its main process. A
    successor started from here would sit outside the service, and a service that
    restarts itself (Restart=) would start a second one beside it.

    systemd ends the old monitor's wait together with the monitor, so the wait
    cannot be found alive afterwards as it is for a monitor started by hand. That
    the old monitor never left its wait is proven by the clock instead: it is
    retired only while the `sleep 60` it waits for cannot end for another
    WAIT_MARGIN seconds, and it must be gone while WAIT_PROOF seconds are left.
    A monitor about to run its check is left to run it and retired in its next
    wait; OpenLiteSpeed is running (the caller established that), so the check
    changes nothing.

    systemd sends the signal, to the main process of the unit only: it cannot
    reach a process outside the unit even when the monitor ended a moment
    before, and it needs no pidfd (the panel's Python 3.6 on AlmaLinux 8 has none).
    """
    child, started = idle_legacy(legacy, proc, group)
    deadline = time.monotonic() + WAIT_SECONDS + 2 * WAIT_MARGIN
    while wait_left(started) < WAIT_MARGIN:
        if time.monotonic() >= deadline:
            raise RuntimeError('The OLS watchdog of %s did not return to its wait; OLS was not changed. '
                               'Run the upgrade again' % unit)
        time.sleep(1)
        try:
            child, started = idle_legacy(legacy, proc, group)
        except RuntimeError:
            continue  # between two waits: it is running its check
    if service_main(unit) != ['ActiveState=active', 'MainPID=%d' % legacy[0]]:
        raise RuntimeError('The OLS watchdog service %s changed while it was being handed over; OLS was not '
                           'changed. Run the upgrade again' % unit)
    for option in ('--kill-who=main', '--kill-whom=main'):  # the option's name before and since systemd 252
        sent = subprocess.run(['systemctl', 'kill', option, '--signal=SIGTERM', unit], stdout=subprocess.DEVNULL,
                              stderr=subprocess.DEVNULL, timeout=30)
        if not sent.returncode:
            break
    retired = time.monotonic() + 5
    while sent.returncode or not ended(legacy, proc):
        if sent.returncode or time.monotonic() >= retired:
            raise RuntimeError('The old OLS monitor did not retire; OLS was not changed')
        time.sleep(0.1)
    # Not yet restarted or started again: nothing but the old monitor could have run until here.
    if wait_left(started) < WAIT_PROOF:
        raise RuntimeError('Could not prove the old monitor remained idle during retirement; OLS was not changed')
    lost = RuntimeError('The OLS watchdog service %s did not come back with the new watchdog script after its '
                        'old monitor was retired. Start it (systemctl start %s), check it (systemctl status %s) '
                        'and run the upgrade again. OLS was not changed.' % (unit, unit, unit))
    # A service that restarts itself is already doing so; this start then joins that job.
    result = subprocess.run(['systemctl', 'start', unit], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                            timeout=60)
    if result.returncode:
        raise lost
    deadline = time.monotonic() + 15
    while True:
        try:
            # A snapshot can catch the new shell before it has re-executed itself with the protocol flag.
            monitors = check_watchdog(root, proc)
            if (len(monitors) == 1 and monitors[0][2] == 'cooperative' and monitors[0][0] != legacy[0]
                    and control_group(Path(proc) / str(monitors[0][0])) == group
                    and service_main(unit) == ['ActiveState=active', 'MainPID=%d' % monitors[0][0]]):
                return
        except (RuntimeError, FileNotFoundError, ProcessLookupError):
            pass
        if time.monotonic() >= deadline:
            raise lost
        time.sleep(0.25)


def lock_identity(root, require_exclusive=False):
    directory = Path(root)
    info = directory.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid or info.st_mode & 0o022:
        raise RuntimeError('Unverified OLS transaction lock directory')
    path = directory / '.ols-bundle-install.lock'
    fd = os.open(str(path), os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
    try:
        actual = os.fstat(fd)
        if (not stat.S_ISREG(actual.st_mode) or actual.st_uid or actual.st_mode & 0o022 or
                actual.st_nlink != 1 or (actual.st_dev, actual.st_ino) != (path.lstat().st_dev, path.lstat().st_ino)):
            raise RuntimeError('Unverified OLS transaction lock file')
        if require_exclusive:
            try:
                fcntl.flock(fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
            except BlockingIOError:
                pass
            else:
                raise RuntimeError('The OLS watchdog handoff requires the exclusive OLS bundle lock')
        return actual.st_dev, actual.st_ino
    finally:
        os.close(fd)


def prepare_watchdog(root, running, proc='/proc', script=None):
    """Called under the installer's exclusive lock. Retire only an attested idle worker."""
    records = inspect_watchdog(root, proc, allow_legacy=True)
    if records and not running:
        raise RuntimeError('Stopped OLS has an active auto-start watchdog. Resolve its monitoring policy before upgrading.')
    if records:
        lock_identity(root, require_exclusive=True)
    legacy = next((r for r in records if r[2] == 'legacy'), None)
    if legacy is None:
        return
    # A monitor inside a systemd service is handed over only as owning_service() allows.
    service = None if manual_session(Path(proc) / str(legacy[0])) else owning_service(legacy, proc)
    group = service[1] if service else None
    restarted = bool(service and service[2])  # systemd retires and restarts it; every other one needs a pidfd
    if not restarted and not (hasattr(os, 'pidfd_open') and hasattr(signal, 'pidfd_send_signal')):
        raise RuntimeError(NO_HANDOVER)
    if not ALIAS.is_symlink() or ALIAS.resolve() != SCRIPT or SCRIPT.is_symlink():
        raise RuntimeError(REFUSAL)
    trusted_file(SCRIPT)
    if script is None:
        adjacent = Path(__file__).with_name('watchdog.sh')
        script = adjacent if adjacent.exists() else Path(__file__).resolve().parents[1] / 'CPScripts/watchdog.sh'
    data = Path(script).read_bytes()
    if hashlib.sha256(data).hexdigest() != COOPERATIVE:
        raise RuntimeError('Cannot verify the release OLS watchdog script')
    current = hash_file(SCRIPT)
    if current not in (LEGACY, COOPERATIVE):
        raise RuntimeError(REFUSAL)
    pidfd = None if restarted else os.pidfd_open(legacy[0])
    try:
        child = idle_legacy(legacy, proc, group)
        pending = next((r for r in records if r[2] == 'cooperative'), None)
        if pending and (pending[4][2:4] != [str(legacy[0]), legacy[1]] or restarted):
            raise RuntimeError(REFUSAL)
        if restarted:
            alone_in_service(legacy, child, group, proc)
        if current == LEGACY:
            atomic_script(data, LEGACY)
        if restarted:
            retire_in_service(root, proc, legacy, service[0], group)
            return
        if pending is None:
            reader, writer = os.pipe()
            try:
                successor = subprocess.Popen(['/bin/bash', str(SCRIPT), legacy[4][0], PROTOCOL,
                                              str(legacy[0]), legacy[1], str(writer)],
                                             stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                             start_new_session=True, close_fds=True, pass_fds=(writer,),
                                             env={'PATH': '/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin',
                                                  'HOME': '/root', 'LANG': 'C'})
            finally:
                os.close(writer)
            try:
                if not select.select([reader], [], [], 5)[0] or os.read(reader, 32) != b'ready\n':
                    raise RuntimeError('The successor OLS monitor did not acknowledge its handoff; old monitor retained')
            finally:
                os.close(reader)
            records = inspect_watchdog(root, proc, allow_legacy=True)
            pending = next((r for r in records if r[0] == successor.pid and r[2] == 'cooperative'), None)
            if pending is None:
                raise RuntimeError(REFUSAL)
        # The new monitor waits for exactly this old PID and start time.
        # It survives launcher exit and cannot enter check_service under our lock.
        if idle_legacy(legacy, proc, group) != child:
            raise RuntimeError(REFUSAL)
        signal.pidfd_send_signal(pidfd, signal.SIGTERM)
        if not select.select([pidfd], [], [], 5)[0]:
            raise RuntimeError('The old OLS monitor did not retire; OLS was not changed')
        # This exact sleep was still alive after the shell's exit; it could
        # never have returned to the legacy loop to launch another control call.
        sleep, started = child
        if process_fields(sleep)[19] != started or not sleep_child(sleep):
            raise RuntimeError('Could not prove the old monitor remained idle during retirement; OLS was not changed')
        monitors = check_watchdog(root, proc)
        if not any(r[:3] == pending[:3] for r in monitors):
            raise RuntimeError('Could not verify the successor OLS watchdog; OLS was not changed')
    finally:
        if pidfd is not None:
            os.close(pidfd)
