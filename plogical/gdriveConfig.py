"""Append a new Drive remote atomically, as its website user, without shell secrets."""
import os
import stat
import sys


def add_base_standard_library(library=None, owner=0):
    """Let "python -I -S" find the whole standard library in an old-style virtualenv.

    This file runs as root with -S. An environment made by virtualenv before
    version 20 (panels installed in 2020 and 2021 can still have one) holds only
    part of the standard library; its own site.py, which -S skips, adds the rest
    from the interpreter named in orig-prefix.txt. Add those same folders here.
    Like the interpreter's own files they must belong to root and be writable by
    nobody else. Returns the folders added.
    """
    def trusted(path, kind, info):
        try:
            found = info(path)
        except OSError:
            return False
        return kind(found.st_mode) and found.st_uid == owner and not found.st_mode & 0o022

    added = []
    marker = os.path.join(library or os.path.dirname(os.__file__), 'orig-prefix.txt')
    if not trusted(marker, stat.S_ISREG, os.lstat):
        return added
    try:
        with open(marker) as handle:
            prefix = handle.read(4097).strip()
    except (OSError, ValueError):
        return added
    if not prefix.startswith('/') or len(prefix) > 4096 or '\n' in prefix or '\0' in prefix:
        return added
    version = 'python%d.%d' % sys.version_info[:2]
    for folder in ('lib64', 'lib'):
        base = os.path.join(prefix, folder, version)
        if not trusted(base, stat.S_ISDIR, os.stat):
            continue
        for path in (base, os.path.join(base, 'lib-dynload')):
            if path not in sys.path and trusted(path, stat.S_ISDIR, os.stat):
                sys.path.append(path)
                added.append(path)
    return added


try:
    import configparser
except ImportError:
    add_base_standard_library()
    import configparser
from datetime import datetime, timezone
import fcntl
import json
import pwd
from pathlib import Path
import re
import tempfile


def validate_credentials(credentials):
    if not isinstance(credentials, dict):
        raise ValueError('Invalid credentials')
    if any(not isinstance(credentials.get(key), str) for key in
           ('token', 'refresh_token', 'client_id', 'client_secret', 'expiry')):
        raise ValueError('Invalid credentials')
    for key in ('token', 'refresh_token'):
        if not isinstance(credentials.get(key), str) or not re.fullmatch(r'[A-Za-z0-9._~+/=-]{1,8192}', credentials[key]):
            raise ValueError('Invalid credentials')
    if not re.fullmatch(r'[A-Za-z0-9_.-]{1,256}\.apps\.googleusercontent\.com', credentials.get('client_id', '')):
        raise ValueError('Invalid client')
    if not re.fullmatch(r'[A-Za-z0-9._~-]{1,512}', credentials.get('client_secret', '')):
        raise ValueError('Invalid client')
    expiry = parse_expiry(credentials['expiry'])
    if expiry.tzinfo is None or not 0 < (expiry - datetime.now(timezone.utc)).total_seconds() <= 86400:
        raise ValueError('Invalid expiry')


def parse_expiry(value, _native=True):
    """Read a token expiry time such as 2026-12-21T10:15:00.123456Z.

    datetime.fromisoformat() only exists from Python 3.7, and AlmaLinux and
    CloudLinux 8 panels run Python 3.6. plogical/isoTime.py does this for the
    panel; this file also runs alone as the root helper (python -I -S), where
    project modules cannot be imported, so it reads the time itself.
    """
    value = value.replace('Z', '+00:00')
    if _native and hasattr(datetime, 'fromisoformat'):
        return datetime.fromisoformat(value)
    # Python 3.6: strptime() %z does not accept a colon in the UTC offset.
    if len(value) > 6 and value[-6] in '+-' and value[-3] == ':':
        value = value[:-3] + value[-2:]
    for layout in ('%Y-%m-%dT%H:%M:%S.%f%z', '%Y-%m-%dT%H:%M:%S%z',
                   '%Y-%m-%dT%H:%M:%S.%f', '%Y-%m-%dT%H:%M:%S'):
        try:
            return datetime.strptime(value, layout)
        except ValueError:
            continue
    raise ValueError('Invalid expiry')


def _owned_directory(path):
    info = path.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.geteuid():
        raise ValueError('Unsafe configuration directory')


def write_remote(home, account, credentials):
    validate_credentials(credentials)
    if not isinstance(account, str) or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_-]{0,63}', account):
        raise ValueError('Invalid account')
    home = Path(home)
    if not home.is_absolute() or any(path.is_symlink() for path in [home, *home.parents]):
        raise ValueError('Unsafe home directory')
    _owned_directory(home)
    directory = home
    for part in ('.config', 'rclone'):
        directory = directory / part
        try:
            directory.mkdir(mode=0o700)
        except FileExistsError:
            pass
        _owned_directory(directory)
        if directory.stat().st_mode & 0o022:
            raise ValueError('Configuration directory is writable by another user')
    lock = os.open(str(directory / '.gdrive-oauth.lock'), os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
    temp = None
    try:
        info = os.fstat(lock)
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid() or info.st_mode & 0o077 or info.st_nlink != 1:
            raise ValueError('Unsafe lock')
        fcntl.flock(lock, fcntl.LOCK_EX)
        config = directory / 'rclone.conf'
        old = b''
        original_info = None
        if config.exists() or config.is_symlink():
            descriptor = os.open(str(config), os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
            try:
                info = os.fstat(descriptor)
                original_info = info
                if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid() or
                        info.st_size > 4 * 1024 * 1024 or info.st_mode & 0o077 or info.st_nlink != 1):
                    raise ValueError('Unsafe existing config')
                with os.fdopen(descriptor, 'rb', closefd=False) as handle:
                    old = handle.read(4 * 1024 * 1024 + 1)
            finally:
                os.close(descriptor)
        parser = configparser.ConfigParser(interpolation=None, strict=True)
        parser.read_string(old.decode('utf-8'))
        if parser.has_section(account):
            raise ValueError('A destination with this name already exists')
        token = json.dumps({'access_token': credentials['token'], 'refresh_token': credentials['refresh_token'],
                            'token_type': 'Bearer', 'expiry': credentials['expiry']}, separators=(',', ':'))
        new = ('\n[' + account + ']\ntype = drive\nscope = drive.file\nclient_id = ' + credentials['client_id'] +
               '\nclient_secret = ' + credentials['client_secret'] + '\ntoken = ' + token + '\n').encode()
        descriptor, temp = tempfile.mkstemp(prefix='.gdrive-', dir=str(directory))
        with os.fdopen(descriptor, 'wb') as handle:
            handle.write(old + new)
            handle.flush()
            os.fsync(handle.fileno())
        # Native rclone does not honor this enrollment lock. Refuse an observed
        # concurrent edit rather than replacing newer credentials. This check is
        # not filesystem CAS: operators must serialize configuration changes.
        if original_info is None:
            if config.exists() or config.is_symlink():
                raise ValueError('Drive configuration changed concurrently')
        else:
            current_fd = os.open(str(config), os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
            try:
                fingerprint = lambda value: (value.st_dev, value.st_ino, value.st_size,
                                             value.st_mtime_ns, value.st_ctime_ns)
                if fingerprint(os.fstat(current_fd)) != fingerprint(original_info):
                    raise ValueError('Drive configuration changed concurrently')
                with os.fdopen(current_fd, 'rb', closefd=False) as current:
                    if current.read(4 * 1024 * 1024 + 1) != old:
                        raise ValueError('Drive configuration changed concurrently')
                if fingerprint(config.lstat()) != fingerprint(original_info):
                    raise ValueError('Drive configuration changed concurrently')
            finally:
                os.close(current_fd)
        os.replace(temp, config)
        temp = None
        dir_descriptor = os.open(str(directory), os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(dir_descriptor)
        finally:
            os.close(dir_descriptor)
    finally:
        if temp:
            os.unlink(temp)
        os.close(lock)


def install_for_website(data):
    """Root entry point: validate OS identity, then permanently shed privilege."""
    if os.getuid() != 0 or os.geteuid() != 0:
        raise ValueError('Root launcher required')
    if not isinstance(data, dict) or set(data) != {'user', 'home', 'account', 'credentials'}:
        raise ValueError('Invalid request')
    user, home = data['user'], data['home']
    if (not isinstance(user, str) or not re.fullmatch(r'[A-Za-z_][A-Za-z0-9_-]{0,63}', user)
            or user in {'root', 'cyberpanel', 'lscpd', 'nobody'}):
        raise ValueError('Invalid website user')
    if (not isinstance(home, str) or not re.fullmatch(
            r'/home/[A-Za-z0-9](?:[A-Za-z0-9.-]{0,251}[A-Za-z0-9])?', home)
            or '.' not in home[6:] or '..' in home):
        raise ValueError('Invalid website home')
    owner = pwd.getpwnam(user)
    if owner.pw_uid < 1000 or owner.pw_gid == 0 or owner.pw_dir != home:
        raise ValueError('Invalid website identity')
    for ancestor in (Path('/'), Path('/home')):
        info = ancestor.lstat()
        if not stat.S_ISDIR(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o022:
            raise ValueError('Unsafe website parent')
    info = Path(home).lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != owner.pw_uid or info.st_mode & 0o022:
        raise ValueError('Unsafe website home')
    # No project imports, shell, subprocess, environment lookup, or file writes
    # occur as root. The caller's OS identity is the trusted account boundary.
    os.setgroups([])
    os.setgid(owner.pw_gid)
    os.setuid(owner.pw_uid)
    if (os.getuid(), os.geteuid(), os.getgid(), os.getegid()) != (
            owner.pw_uid, owner.pw_uid, owner.pw_gid, owner.pw_gid):
        raise ValueError('Privilege drop failed')
    write_remote(home, data['account'], data['credentials'])


def main():
    try:
        if len(sys.argv) != 1:
            raise ValueError('Arguments are not accepted')
        raw = sys.stdin.buffer.read(32769)
        if len(raw) > 32768:
            raise ValueError('Request too large')
        def unique_object(pairs):
            result = {}
            for key, value in pairs:
                if key in result:
                    raise ValueError('Duplicate request key')
                result[key] = value
            return result
        data = json.loads(raw, object_pairs_hook=unique_object)
        install_for_website(data)
    except Exception:
        print('Google Drive destination was not saved.', file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
