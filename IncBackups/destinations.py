"""The destinations an incremental backup can go to.

A destination becomes part of the command lines of the backup program, and a
scheduled backup runs those as root. So a destination is never used as it
comes with a request or as it lies in a stored schedule: it has to be one of
the destinations the panel itself offers, which are `local` and one entry for
each SFTP and AWS destination an administrator has stored.
"""
from pathlib import Path

from .IncBackupPath import IncBackupPath

LOCAL = 'local'


def offered(local=False):
    """The destinations a page offers; `local` only where the page has it."""
    destinations = []
    if local:
        destinations.append(LOCAL)
    path = Path(IncBackupPath.SFTP.value)
    if path.exists():
        for item in path.iterdir():
            destinations.append('sftp:%s' % item.name)

    path = Path(IncBackupPath.AWS.value)
    if path.exists():
        for item in path.iterdir():
            destinations.append('s3:s3.amazonaws.com/%s' % item.name)
    return destinations


def is_offered(destination, local=False):
    """Whether this value is, letter for letter, one of the offered destinations."""
    return isinstance(destination, str) and destination in offered(local)
