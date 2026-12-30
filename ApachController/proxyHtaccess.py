"""The .htaccess with which OpenLiteSpeed hands a website over to Apache.

An upgrade writes it for the websites on Apache that lack it or have an old
one. The upgrade runs as root and the file lies in a folder of the website, so
folder and file are opened one step at a time and never through a link, and the
owner is set on the open file.
"""
import os
import stat

from plogical.fileSystemSecurity import _open_directory_under

NAME = '.htaccess'
MAX_BYTES = 4 * 1024 * 1024

CONTENT = '''RewriteEngine On

# HTTP to backend
RewriteCond %{HTTPS} off
RewriteRule ^(.*)$ http://apachebackend/$1 [P,L]

# HTTPS to SSL backend
RewriteCond %{HTTPS} on
RewriteRule ^(.*)$ https://proxyApacheBackendSSL/$1 [P,L]
'''


def needs_update(content):
    """Whether this is a hand-over to Apache of an earlier release."""
    if 'apachebackend' not in content.lower():
        return False
    if 'REWRITERULE ^(.*)$ HTTP://apachebackend/$1 [P]' in content:
        return True
    return 'RewriteCond %{HTTPS} off' not in content or 'proxyApacheBackendSSL' not in content


def repair(home, uid, gid):
    """Put the hand-over into public_html of this home: 'fixed', 'created' or None when nothing was needed.

    Raises OSError when public_html or the file is a link or not a plain file;
    nothing was changed then.
    """
    folder = _open_directory_under(home, home + '/public_html')
    try:
        try:
            descriptor = os.open(NAME, os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC, dir_fd=folder)
            result = 'fixed'
        except FileNotFoundError:
            # O_EXCL: a link that leads nowhere is "not found" above and refused here.
            descriptor = os.open(NAME, os.O_RDWR | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o644,
                                 dir_fd=folder)
            result = 'created'
    finally:
        os.close(folder)
    with os.fdopen(descriptor, 'r+b') as file:
        status = os.fstat(file.fileno())
        if not stat.S_ISREG(status.st_mode) or status.st_nlink != 1:
            raise OSError('%s is not a plain file with one name' % NAME)
        if result == 'fixed':
            if not needs_update(file.read(MAX_BYTES).decode('utf-8', 'replace')):
                return None
            file.seek(0)
        file.write(CONTENT.encode())
        file.truncate()
        if result == 'created':
            os.fchmod(file.fileno(), 0o644)
            os.fchown(file.fileno(), uid, gid)
    return result
