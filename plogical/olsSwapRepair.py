"""Give OpenLiteSpeed's upload swap folders back to the account its workers run as.

The vendor package (1.9.6 and later) starts its workers as a dedicated account
named by "workerUser" in httpd_config.conf. Those workers create folders under
the swap directory with mode 0700. A CyberPanel core that does not know
"workerUser" runs its workers as "user"; they cannot enter the leftover folders,
and every request body too large for memory then fails with
"Failed to obtain or reinitialize VMemBuf" (HTTP 500 on uploads).

repair() changes the owner of such entries to "user". It does nothing when the
installed core itself supports "workerUser", because then the folders are right.
"""
import grp
import os
import pwd

RUNTIME = '/tmp/lshttpd'
KEYWORD = b'workeruser'


def _directive(lines, name):
    for line in lines:
        parts = line.split()
        if len(parts) >= 2 and parts[0].lower() == name.lower():
            return parts[1]
    return None


def core_supports_worker_user(binary):
    with open(binary, 'rb') as handle:
        tail = b''
        while True:
            block = handle.read(1 << 20)
            if not block:
                return False
            if KEYWORD in (tail + block).lower():
                return True
            tail = block[-len(KEYWORD):]


def repair(root='/usr/local/lsws', runtime=RUNTIME):
    """Return the number of entries whose owner was corrected."""
    binary = os.path.join(root, 'bin', 'openlitespeed')
    config = os.path.join(root, 'conf', 'httpd_config.conf')
    if not os.path.isfile(binary) or not os.path.isfile(config):
        return 0
    if core_supports_worker_user(binary):
        return 0
    with open(config, errors='replace') as handle:
        lines = handle.read().splitlines()
    swap = os.path.normpath(_directive(lines, 'swappingDir') or os.path.join(runtime, 'swap'))
    # Only the swap directory inside the server's own runtime directory is
    # handled. Both are opened without following links, and everything below
    # is reached through those descriptors, so a replaced entry cannot lead
    # the change elsewhere. (The runtime directory belongs to root or to the
    # server user, depending on the core.)
    if os.path.dirname(swap) != os.path.normpath(runtime):
        return 0
    try:
        account = pwd.getpwnam(_directive(lines, 'user') or 'nobody')
        group = _directive(lines, 'group')
        gid = grp.getgrnam(group).gr_gid if group else account.pw_gid
    except KeyError:
        return 0
    uid = account.pw_uid
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    try:
        parent = os.open(runtime, flags)
    except OSError:
        return 0
    try:
        if os.fstat(parent).st_uid not in (0, uid):
            return 0
        try:
            top = os.open(os.path.basename(swap), flags, dir_fd=parent)
        except OSError:
            return 0
    finally:
        os.close(parent)
    changed = 0
    try:
        if os.fstat(top).st_uid != uid:
            os.chown(top, uid, gid)
            changed += 1
        for _path, dirs, files, handle in os.fwalk('.', dir_fd=top, follow_symlinks=False):
            for name in dirs + files:
                try:
                    if os.stat(name, dir_fd=handle, follow_symlinks=False).st_uid != uid:
                        os.chown(name, uid, gid, dir_fd=handle, follow_symlinks=False)
                        changed += 1
                except OSError:
                    continue
    finally:
        os.close(top)
    return changed
