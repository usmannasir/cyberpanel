import copy
import os
import sys
import tarfile
import time


def backup_command_error(stage, output):
    """Keep command diagnostics bounded for the backup status and server log."""
    diagnostic = (output or '').strip()
    if len(diagnostic) > 4096:
        diagnostic = '[earlier output omitted] ' + diagnostic[-4096:]
    return '%s: %s' % (stage, diagnostic or 'command failed without diagnostic output')


def backup_process_is_running(process_list, domain):
    """Return whether the process list contains a backup worker for domain."""
    has_backup_worker = 'startBackup' in process_list or 'BackupRoot' in process_list
    return has_backup_worker and ('/%s/' % domain) in process_list


class UnsafeArchiveError(tarfile.TarError):
    """Raised when an archive member could escape its extraction directory."""


def _path_is_within(parent, candidate):
    try:
        return os.path.commonpath((parent, candidate)) == parent
    except ValueError:
        return False


def _member_parts(member_name):
    """The name of an entry as its folders and its own name. No absolute name and no way up."""
    if not member_name or not isinstance(member_name, str) or os.path.isabs(member_name) or '\x00' in member_name:
        raise UnsafeArchiveError('Archive contains an unsafe path: %s' % member_name)
    parts = tuple(part for part in member_name.split('/') if part not in ('', '.'))
    if '..' in parts:
        raise UnsafeArchiveError('Archive path escapes the restore directory: %s' % member_name)
    return parts


def _resolved_archive_path(destination, member_name):
    member_path = os.path.realpath(os.path.join(destination, *_member_parts(member_name)))
    if not _path_is_within(destination, member_path):
        raise UnsafeArchiveError('Archive path escapes the restore directory: %s' % member_name)
    return member_path


def _validate_archive_member(destination, member):
    """Judge one entry against what is in the restore directory at this moment."""
    parts = _member_parts(member.name)

    if not (member.isfile() or member.isdir() or member.issym() or member.islnk()):
        raise UnsafeArchiveError('Archive contains an unsupported entry: %s' % member.name)

    # The real folder in which the entry itself is made.
    parent = os.path.realpath(os.path.join(destination, *parts[:-1]))
    if not _path_is_within(destination, parent):
        raise UnsafeArchiveError('Archive path escapes the restore directory: %s' % member.name)

    if member.issym():
        if not parts or not member.linkname or os.path.isabs(member.linkname):
            raise UnsafeArchiveError('Archive contains an unsafe link: %s' % member.name)
        link_path = os.path.realpath(os.path.join(parent, member.linkname))
        if not _path_is_within(destination, link_path):
            raise UnsafeArchiveError('Archive link escapes the restore directory: %s' % member.name)
        return

    # What is at this name already must not lead out of the directory either.
    _resolved_archive_path(destination, member.name)
    if member.islnk():
        if not member.linkname or os.path.isabs(member.linkname):
            raise UnsafeArchiveError('Archive contains an unsafe link: %s' % member.name)
        link_path = os.path.realpath(os.path.join(destination, member.linkname))
        if not _path_is_within(destination, link_path):
            raise UnsafeArchiveError('Archive link escapes the restore directory: %s' % member.name)


def _portable_data_members(members):
    """Apply the ownership and mode protections used by Python's data filter."""
    safe_members = []
    for member in members:
        safe_member = copy.copy(member)
        # Older tarfile implementations do not accept None for ownership:
        # they pass gname straight to getgrnam and uid/gid to chown. POSIX -1
        # leaves ownership unchanged, including for already-existing files.
        safe_member.uid = -1
        safe_member.gid = -1
        safe_member.uname = ''
        safe_member.gname = ''
        safe_member.mode &= 0o777
        safe_members.append(safe_member)
    return safe_members


def _followed(folder, linkname, link_names, budget):
    """Where a link of the archive leads, counted from the restore directory, with the
    other links of the archive followed as if all of them were there already."""
    current = list(folder)
    for part in linkname.split('/'):
        if part in ('', '.'):
            continue
        if part == '..':
            if not current:
                raise UnsafeArchiveError('Archive link escapes the restore directory: %s' % linkname)
            current.pop()
            continue
        current.append(part)
        onward = link_names.get(tuple(current))
        if onward is not None and budget[0] > 0:
            budget[0] -= 1
            current.pop()
            current = _followed(current, onward, link_names, budget)
    return current


def _ordered_for_extraction(members):
    """The entries in the order in which they are written: (folders and files, hard links, links).

    A symbolic link changes where every name below it points. An archive that
    tar made of a real folder never has an entry below one of its own links,
    never names a link twice, and its hard links point at files it holds
    itself. Anything else is refused here, before a single entry is written.
    The links are made last, after every folder and file is in its place, so
    that no entry is ever written through a link of the archive, whatever the
    order of the entries is.
    """
    by_name = {}
    for member in members:
        by_name.setdefault(_member_parts(member.name), []).append(member)
    links = dict((parts, [member for member in same if member.issym()][0].linkname)
                 for parts, same in by_name.items() if any(member.issym() for member in same))

    entries, hard_links, symbolic_links, second_names = [], [], [], []
    for member in members:
        if member.issym():
            symbolic_links.append(member)
        elif member.islnk():
            if not member.linkname or os.path.isabs(member.linkname):
                raise UnsafeArchiveError('Archive contains an unsafe link: %s' % member.name)
            target = by_name.get(_member_parts(member.linkname), [])
            if len(target) == 1 and target[0].issym():
                # A second name of a symbolic link: it is a link itself, made after the first.
                links[_member_parts(member.name)] = target[0].linkname
                second_names.append(member)
            elif any(other.isfile() for other in target):
                hard_links.append(member)
            else:
                raise UnsafeArchiveError(
                    'Archive hard link does not point at a file of the archive: %s' % member.name)
        else:
            entries.append(member)

    for member in members:
        parts = _member_parts(member.name)
        if parts in links and (not parts or len(by_name[parts]) > 1):
            raise UnsafeArchiveError('Archive names a link more than once: %s' % member.name)
        for depth in range(1, len(parts)):
            if parts[:depth] in links:
                raise UnsafeArchiveError('Archive entry lies below a link of the archive: %s' % member.name)
    for parts, linkname in links.items():
        if not linkname or os.path.isabs(linkname):
            raise UnsafeArchiveError('Archive contains an unsafe link: %s' % '/'.join(parts))
        _followed(parts[:-1], linkname, links, [64])
    return entries, hard_links, symbolic_links + second_names


_FILTER_ERROR = getattr(tarfile, 'FilterError', None)


def _filter_refused(error):
    return _FILTER_ERROR is not None and isinstance(error, _FILTER_ERROR)


def _extract_entry(archive, member, destination, set_attrs=True):
    try:
        if sys.version_info >= (3, 12):
            archive.extract(member, destination, set_attrs=set_attrs, filter='data')
        else:
            archive.extract(member, destination, set_attrs=set_attrs, numeric_owner=True)
    except tarfile.TarError as error:
        if _filter_refused(error):
            raise UnsafeArchiveError(str(error))
        raise


def _finish_directories(archive, directories, destination):
    """Owner, time and mode of the folders, set when everything inside them is written."""
    for member in sorted(directories, key=lambda entry: entry.name, reverse=True):
        path = os.path.join(destination, *_member_parts(member.name))
        try:
            if sys.version_info >= (3, 12):
                member = tarfile.data_filter(member, destination)
            archive.chown(member, path, numeric_owner=True)
            archive.utime(member, path)
            archive.chmod(member, path)
        except (tarfile.TarError, OSError):
            pass


def safe_extract(archive, destination):
    """Extract a backup without allowing archive members to escape destination.

    Every entry is judged twice: all of them before anything is written, and
    each one again right before it is written, against what is then really in
    the directory. The links of the archive are made last and checked once
    more when all of them exist; if one of them leads out of the directory,
    all of them are removed again and the archive is refused. Before that,
    the links are followed on paper, each with all the others in place, so
    that such an archive is refused before anything is written. This is the
    same on every Python version.
    """
    os.makedirs(destination, exist_ok=True)
    destination = os.path.realpath(destination)
    members = archive.getmembers()

    entries, hard_links, links = _ordered_for_extraction(members)
    for member in entries + hard_links + links:
        _validate_archive_member(destination, member)

    if sys.version_info < (3, 12):
        entries, hard_links, links = [_portable_data_members(group) for group in (entries, hard_links, links)]

    made = []
    try:
        for member in entries + hard_links:
            _validate_archive_member(destination, member)
            _extract_entry(archive, member, destination, set_attrs=not member.isdir())
        for member in links:
            _validate_archive_member(destination, member)
            link = os.path.join(destination, *_member_parts(member.name))
            if os.path.islink(link):
                os.unlink(link)
            made.append((member.name, link))
            if member.issym():
                _extract_entry(archive, member, destination)
                continue
            # A second name of a link of the archive: the same link once more.
            first = os.path.join(destination, *_member_parts(member.linkname))
            if not os.path.islink(first):
                raise UnsafeArchiveError('Archive contains an unsafe link: %s' % member.name)
            os.makedirs(os.path.dirname(link), exist_ok=True)
            os.link(first, link, follow_symlinks=False)
        for name, link in made:
            if not _path_is_within(destination, os.path.realpath(link)):
                raise UnsafeArchiveError('Archive link escapes the restore directory: %s' % name)
    except UnsafeArchiveError:
        for _name, link in made:
            if os.path.islink(link):
                os.unlink(link)
        raise

    _finish_directories(archive, [member for member in entries if member.isdir()], destination)


def archive_is_plain_file(archive_path):
    """Whether a finished archive is an ordinary file in a real folder.

    A scheduled backup is written by the website's own account into the
    website's backup folder and is then moved or sent by root, by name. The
    account could put a link there in place of the archive or of the folder,
    so root only takes an archive that is a plain file with one name, in a
    folder that is a folder, inside a home that is a folder.
    """
    import stat
    try:
        path = os.path.abspath(archive_path)
        folder = os.path.dirname(path)
        for name in (os.path.dirname(folder), folder):
            if not stat.S_ISDIR(os.lstat(name).st_mode):
                return False
        details = os.lstat(path)
        return stat.S_ISREG(details.st_mode) and details.st_nlink == 1
    except (OSError, TypeError, ValueError):
        return False


def require_real_directory(path):
    """Refuse to restore into a folder that is a link, or that lies in a folder that is one.

    safe_extract keeps every entry inside the folder it is given, but it
    takes that folder as it finds it. The document root of an existing
    website belongs to the website's account, so a link standing in its
    place would send the whole restore somewhere else.
    """
    path = os.path.abspath(path)
    for name in (os.path.dirname(path), path):
        if os.path.islink(name) or (os.path.lexists(name) and not os.path.isdir(name)):
            raise UnsafeArchiveError('Restore folder is not a real folder: %s' % name)


def archive_is_valid(archive_path):
    """Read every archive header so truncated or malformed backups fail."""
    try:
        with tarfile.open(archive_path, mode='r:*') as archive:
            for _member in archive:
                pass
        return True
    except (OSError, EOFError, tarfile.TarError):
        return False


def archive_is_ready(archive_path, settle_seconds=10, max_wait_seconds=300, stable_checks=3):
    """Wait for a non-empty archive whose size has stopped changing."""
    if not archive_path or stable_checks < 1 or settle_seconds <= 0:
        return False

    checks = max(1, int(max_wait_seconds / settle_seconds) + 1)
    previous_size = None
    stable_count = 0

    for check_number in range(checks):
        try:
            current_size = os.path.getsize(archive_path) if os.path.exists(archive_path) else 0
        except OSError:
            current_size = 0

        if current_size > 0 and current_size == previous_size:
            stable_count += 1
        elif current_size > 0:
            stable_count = 1
        else:
            stable_count = 0

        if stable_count >= stable_checks:
            return archive_is_valid(archive_path)

        previous_size = current_size
        if check_number + 1 < checks:
            time.sleep(settle_seconds)

    return False


def resolve_archive_path(virtual_host, temp_storage_path, file_name):
    candidates = []
    if temp_storage_path:
        candidates.append(temp_storage_path + '.tar.gz')
    if file_name and file_name != 'Fetching..':
        archive_name = str(file_name).strip()
        if not archive_name.endswith('.tar.gz'):
            archive_name += '.tar.gz'
        if os.path.basename(archive_name) == archive_name:
            candidates.append(os.path.join('/home', virtual_host, 'backup', archive_name))

    for candidate in candidates:
        if os.path.exists(candidate):
            return candidate
    return candidates[0] if candidates else None
