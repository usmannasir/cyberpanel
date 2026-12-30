"""Blank out in the panel's logs what earlier releases wrote there about a WordPress installation or a sign-in.

Those lines hold every argument of the installation, the new WordPress
administrator's password among them. The installer no longer writes them;
an upgrade blanks the old ones.
"""
import os
import stat

PANEL_LOGS = ('/home/cyberpanel/error-logs.txt', '/home/cyberpanel/stderr.log')
ARGUMENT_LINES = (
    b'installWordPress started with extraArgs: ',
    b'DeployWordPress started with args: ',
    # The sign-in page of releases before 2.4.6.
    b'Raw password: ',
    b'Raw request body: ',
)


def blank_logged_arguments(path):
    """Overwrite those arguments with asterisks and return in how many lines.

    The file is changed in place and keeps its size: the panel has it open
    and goes on appending to it. A line that is already blank is left out.
    """
    try:
        descriptor = os.open(path, os.O_RDWR | os.O_NOFOLLOW)
    except FileNotFoundError:
        return 0
    with os.fdopen(descriptor, 'r+b') as log:
        if not stat.S_ISREG(os.fstat(log.fileno()).st_mode):
            return 0
        found, position = [], 0
        for line in log:
            for marker in ARGUMENT_LINES:
                start = line.find(marker)
                if start == -1:
                    continue
                start += len(marker)
                length = len(line.rstrip(b'\r\n')) - start
                if line[start:start + length].strip(b'*'):
                    found.append((position + start, length))
                break
            position += len(line)
        for start, length in found:
            log.seek(start)
            log.write(b'*' * length)
    return len(found)


def remove_logged_arguments(paths=PANEL_LOGS):
    """Clean each log; one that cannot be cleaned does not keep the next from it. Returns the number of lines."""
    cleaned, failures = 0, []
    for path in paths:
        try:
            cleaned += blank_logged_arguments(path)
        except OSError as error:
            failures.append('%s: %s' % (path, error))
    if failures:
        raise RuntimeError('; '.join(failures))
    return cleaned
