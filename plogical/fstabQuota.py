"""The quota options of the root filesystem in /etc/fstab: added, and taken back when quotas cannot be turned on.

Taking back means the file as it was right before this run. Earlier releases
put back /etc/fstab.bak, which could be years old: mounts added since then were
lost and removed ones came back, and the server showed it at its next start.
They could also write the options twice, or leave out the line of "/".
"""
import os
import re
import stat
import tempfile

FSTAB = '/etc/fstab'
ROOT_LINE = re.compile(r'^(\s*[^#\s]\S*\s+/\s+(\S+)\s+)(\S+)(.*)$', re.DOTALL)
# Names in comments may be in any language; Python 3.6 would read them as ASCII.
ANY_TEXT = {'encoding': 'utf-8', 'errors': 'surrogateescape', 'newline': ''}
# Options that already say the same.
SAME = {'uquota': ('usrquota', 'quota'), 'usrquota': ('usrjquota',), 'grpquota': ('grpjquota',)}


def with_root_quota(text):
    """The text of fstab with the quota options on the line of "/"; every other line and all spacing stay."""
    lines = []
    for line in text.splitlines(True):
        match = ROOT_LINE.match(line)
        if match:
            wanted = ('uquota',) if match.group(2) == 'xfs' else ('usrquota', 'grpquota')
            present = [option.split('=')[0] for option in match.group(3).split(',')]
            missing = [option for option in wanted
                       if option not in present and not any(same in present for same in SAME[option])]
            line = match.group(1) + ','.join([match.group(3)] + missing) + match.group(4)
        lines.append(line)
    return ''.join(lines)


def write_whole(path, text):
    """Replace a file in one step: a run that is cut off leaves the old or the new one, never half of it."""
    path = os.path.realpath(path)
    details = os.stat(path)
    descriptor, temporary = tempfile.mkstemp(prefix='.fstab.', dir=os.path.dirname(path))
    try:
        with os.fdopen(descriptor, 'w', **ANY_TEXT) as target:
            target.write(text)
            target.flush()
            os.fchown(target.fileno(), details.st_uid, details.st_gid)
            os.fchmod(target.fileno(), stat.S_IMODE(details.st_mode))
            os.fsync(target.fileno())
        os.replace(temporary, path)
    except BaseException:
        os.unlink(temporary)
        raise


class RootQuota:
    def __init__(self, path=FSTAB):
        self.path = path
        self.before = self.after = None

    def add(self):
        """Add what is missing; True when the file was changed."""
        with open(self.path, **ANY_TEXT) as source:
            before = source.read()
        after = with_root_quota(before)
        if after == before:
            return False
        write_whole(self.path, after)
        self.before, self.after = before, after
        return True

    def take_back(self):
        """Undo add(). False when somebody else has changed the file since: it then stays as it is."""
        if self.after is None:
            return True
        with open(self.path, **ANY_TEXT) as source:
            if source.read() != self.after:
                return False
        write_whole(self.path, self.before)
        self.before = self.after = None
        return True
