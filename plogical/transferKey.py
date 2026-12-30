"""The key of another CyberPanel server while it sends its websites to this one.

"Transfer from CyberPanel" lets the other server copy backups to this server
as root. Its key is therefore accepted only as one plain public key, written
without any further right (no forwarding, no terminal), marked with the
address it belongs to and removed when the transfer ends. Should nobody be
there to see the end, it stops working after EXPIRY_DAYS.
"""
import datetime
import os
import re
import stat
import subprocess

from plogical.sshKeyUtilities import delete_authorized_key, parse_authorized_key

AUTHORIZED_KEYS = '/root/.ssh/authorized_keys'
EXPIRY_DAYS = 7


def marker(address):
    return 'cyberpanel-transfer-%s' % address


def one_public_key(text):
    """The type and the data of one public key, or ValueError for anything else."""
    text = text.strip() if isinstance(text, str) else ''
    parsed = None if len(text.splitlines()) != 1 else parse_authorized_key(text)
    if parsed is None or text.split()[0] != parsed['keyType'] or '-cert-' in parsed['keyType']:
        raise ValueError('The other server did not send one valid public SSH key.')
    return '%s %s' % (parsed['keyType'], parsed['keyData'])


def _knows_expiry():
    """OpenSSH 7.7 and later; an older one would refuse the whole line."""
    try:
        said = subprocess.run(['ssh', '-V'], stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                              universal_newlines=True).stdout
        version = re.search(r'OpenSSH_(\d+)\.(\d+)', said)
        return version is not None and (int(version.group(1)), int(version.group(2))) >= (7, 7)
    except OSError:
        return False


def _records(path):
    try:
        with open(path, encoding='utf-8', errors='surrogateescape') as file:
            content = file.read()
    except FileNotFoundError:
        return '', []
    return content, [parsed for parsed in map(parse_authorized_key, content.splitlines()) if parsed is not None]


def allow(key, address, path=None):
    """Accept the key of the server at this address until the transfer ends."""
    path = path or AUTHORIZED_KEYS
    key = one_public_key(key)
    revoke(address, path)
    content, records = _records(path)
    if parse_authorized_key(key)['keyId'] in [record['keyId'] for record in records]:
        # The administrator allowed this server earlier; that line is not ours.
        return
    options = 'restrict'
    if _knows_expiry():
        until = datetime.datetime.now() + datetime.timedelta(days=EXPIRY_DAYS)
        options += ',expiry-time="%s"' % until.strftime('%Y%m%d%H%M')
    os.makedirs(os.path.dirname(path), mode=0o700, exist_ok=True)
    descriptor = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
    with os.fdopen(descriptor, 'a') as file:
        if not stat.S_ISREG(os.fstat(file.fileno()).st_mode):
            raise ValueError('%s is not a plain file.' % path)
        file.write('%s%s %s %s\n' % ('' if not content or content.endswith('\n') else '\n', options, key,
                                     marker(address)))


def revoke(address, path=None):
    """Remove the key this server accepted for a transfer from that address."""
    path = path or AUTHORIZED_KEYS
    for record in _records(path)[1]:
        if record['comment'] == marker(address):
            delete_authorized_key(path, record['keyId'])
