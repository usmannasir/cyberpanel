import os
import posixpath
import re
import shlex
import shutil
import stat
import subprocess
import time


BACKUP_RUN_NAME = re.compile(r'^\d{2}\.\d{2}\.\d{4}_\d{2}-\d{2}-\d{2}$')


def normalize_backup_retention_days(value):
    if isinstance(value, bool):
        raise ValueError('Backup retention must be a non-negative number of days.')
    candidate = str(value).strip()
    if re.fullmatch(r'\d+', candidate) is None:
        raise ValueError('Backup retention must be a non-negative number of days.')
    return int(candidate)


def normalize_local_backup_path(path):
    if not isinstance(path, str):
        raise ValueError('Local backup path is required.')

    candidate = path.strip()
    if not candidate:
        raise ValueError('Local backup path is required.')
    if '\x00' in candidate:
        raise ValueError('Local backup path contains an invalid character.')
    if not posixpath.isabs(candidate):
        raise ValueError('Local backup path must be an absolute path, such as /home/backup.')
    if '..' in candidate.split('/'):
        raise ValueError('Local backup path cannot contain parent-directory components.')

    normalized = posixpath.normpath(candidate)
    if normalized == '/':
        raise ValueError('The filesystem root cannot be used as a backup destination.')
    return normalized


def prepare_local_backup_run(destination_path, run_name):
    destination = normalize_local_backup_path(destination_path)
    if not run_name or '/' in run_name or run_name in ('.', '..'):
        raise ValueError('Invalid backup run name.')

    run_path = os.path.join(destination, run_name)
    os.makedirs(run_path, exist_ok=True)
    return run_path


def prune_expired_local_backup_runs(destination_path, retention_days, now=None):
    destination = normalize_local_backup_path(destination_path)
    retention_days = normalize_backup_retention_days(retention_days)
    if retention_days == 0 or not os.path.isdir(destination):
        return []

    cutoff = (time.time() if now is None else now) - (retention_days * 86400)
    removed = []
    for entry in os.scandir(destination):
        if not BACKUP_RUN_NAME.fullmatch(entry.name):
            continue
        if not entry.is_dir(follow_symlinks=False):
            continue
        if entry.stat(follow_symlinks=False).st_mtime >= cutoff:
            continue
        shutil.rmtree(entry.path)
        removed.append(entry.path)
    return removed


def move_local_backup_archive(archive_path, run_path):
    if not os.path.isfile(archive_path) or os.path.getsize(archive_path) <= 0:
        raise FileNotFoundError('Completed backup archive is missing or empty: %s' % archive_path)
    if not os.path.isdir(run_path):
        raise FileNotFoundError('Backup destination directory does not exist: %s' % run_path)
    return shutil.move(archive_path, run_path)


### Remote (SFTP) scheduled backups


def remote_backup_retention_days(value):
    """Days of remote retention; 0 (keep everything) when unset or invalid."""
    try:
        return normalize_backup_retention_days(value)
    except ValueError:
        return 0


def backup_job_has_sites(job_config, selected_sites_count):
    """A job backs something up when it covers all sites or has sites selected."""
    try:
        if job_config.get('allSites') == 'all':
            return True
    except AttributeError:
        pass
    try:
        return int(selected_sites_count) > 0
    except (TypeError, ValueError):
        return False


def remote_backup_base(path):
    """The job's base path on the destination, or None when it cannot be used
    safely for retention (empty, the root, a home shortcut, parent components)."""
    if not isinstance(path, str):
        return None
    candidate = path.strip()
    if not candidate or '\x00' in candidate or candidate.startswith('~'):
        return None
    if '..' in candidate.split('/'):
        return None
    normalized = posixpath.normpath(candidate)
    if normalized in ('/', '.'):
        return None
    return normalized


# An archive as the backup writes it: backup-<domain>-<MM.DD.YYYY_HH-MM-SS>.tar.gz
WEBSITE_ARCHIVE_NAME = re.compile(r'^backup-(.+)-\d{2}\.\d{2}\.\d{4}_\d{2}-\d{2}-\d{2}\.tar\.gz$')


def website_of_archive(name):
    """The website a backup archive belongs to, or None for any other file."""
    found = WEBSITE_ARCHIVE_NAME.match(name) if isinstance(name, str) else None
    return found.group(1) if found else None


def _is_backup_run_name(name):
    return isinstance(name, str) and BACKUP_RUN_NAME.fullmatch(name) is not None


def prune_remote_backups(sftp, base_path, retention_days, current_run=None, now=None, log=None):
    """Remove expired scheduled backups from an SFTP destination.

    Only what the scheduler itself writes is looked at: the dated run folders
    directly in the base path, the files directly inside them, and stray files
    in the base path that carry a run name. Nothing is removed when retention
    is 0 or invalid. Every website's newest non-empty archive is kept whatever
    its age and whichever run it is in, so a website's last backup survives
    any number of failed nights, also when later runs backed up only other
    websites. Files that are not a website's archive are kept while they are
    in the folder with the newest file overall. This run's folder is never
    touched, and a folder that still holds a file is not removed. Symbolic
    links are never followed or removed. A problem with one entry is
    recorded and the rest goes on.
    """
    result = {'removed_files': [], 'removed_folders': [], 'errors': [], 'kept_newest': None,
              'kept_archives': []}

    def problem(message):
        result['errors'].append(message)
        if log is not None:
            try:
                log(message)
            except Exception:
                pass

    days = remote_backup_retention_days(retention_days)
    if days <= 0:
        return result

    base = remote_backup_base(base_path)
    if base is None:
        problem('Remote backup retention skipped: %r is not a usable backup path.' % (base_path,))
        return result

    current_time = time.time() if now is None else now
    cutoff = current_time - (days * 86400)
    empty_folder_cutoff = current_time - 86400

    try:
        entries = sftp.listdir_attr(base)
    except Exception as error:
        problem('Remote backup retention skipped: %s could not be listed: %s' % (base, error))
        return result

    runs = []
    stray_files = []
    for entry in entries:
        name = getattr(entry, 'filename', None)
        mode = getattr(entry, 'st_mode', None)
        if not _is_backup_run_name(name) or name == current_run or mode is None:
            continue
        if stat.S_ISLNK(mode):
            continue
        path = '%s/%s' % (base, name)
        if stat.S_ISDIR(mode):
            try:
                children = sftp.listdir_attr(path)
            except Exception as error:
                problem('Remote backup retention: %s could not be listed: %s' % (path, error))
                continue
            files = []
            for child in children:
                child_name = getattr(child, 'filename', None)
                child_mode = getattr(child, 'st_mode', None)
                if not child_name or child_name.startswith('.') or '/' in child_name:
                    continue
                if child_mode is None or not stat.S_ISREG(child_mode):
                    continue
                files.append(child)
            runs.append({'name': name, 'path': path, 'entry': entry,
                         'files': files, 'others': len(children) - len(files)})
        elif stat.S_ISREG(mode):
            stray_files.append((path, entry))

    # The run folder with the newest backup file: other files in it stay.
    newest_run = None
    newest_time = None
    for wanted_non_empty in (True, False):
        for run in runs:
            for child in run['files']:
                modified = getattr(child, 'st_mtime', None)
                if modified is None:
                    continue
                if wanted_non_empty and not getattr(child, 'st_size', 0):
                    continue
                if newest_time is None or modified > newest_time:
                    newest_time = modified
                    newest_run = run['name']
        if newest_run is not None:
            break
    result['kept_newest'] = newest_run

    # Every website keeps its newest non-empty archive, whatever its age and
    # whichever run holds it: a later run that backed up only some websites
    # must not cost the others their last backup.
    newest_of_website = {}
    for run in runs:
        for child in run['files']:
            website = website_of_archive(child.filename)
            modified = getattr(child, 'st_mtime', None)
            if website is None or modified is None or not getattr(child, 'st_size', 0):
                continue
            if website not in newest_of_website or modified > newest_of_website[website][0]:
                newest_of_website[website] = (modified, run['name'], child.filename)
    protected = set((run_name, filename) for _, run_name, filename in newest_of_website.values())
    result['kept_archives'] = sorted(
        '%s/%s/%s' % (base, run_name, filename) for run_name, filename in protected)

    for run in runs:
        removed_here = 0
        for child in run['files']:
            if (run['name'], child.filename) in protected:
                continue
            if run['name'] == newest_run and website_of_archive(child.filename) is None:
                continue
            modified = getattr(child, 'st_mtime', None)
            if modified is None or modified >= cutoff:
                continue
            child_path = '%s/%s' % (run['path'], child.filename)
            try:
                sftp.remove(child_path)
            except Exception as error:
                problem('Remote backup retention: %s could not be removed: %s' % (child_path, error))
                continue
            removed_here += 1
            result['removed_files'].append(child_path)

        if run['others'] or removed_here != len(run['files']):
            continue
        # Empty now. A folder that was already empty is only removed once it is
        # a day old, so a folder another run has just created is left alone.
        folder_time = getattr(run['entry'], 'st_mtime', None)
        if removed_here == 0 and (folder_time is None or folder_time >= empty_folder_cutoff):
            continue
        try:
            sftp.rmdir(run['path'])
        except Exception as error:
            problem('Remote backup retention: %s could not be removed: %s' % (run['path'], error))
            continue
        result['removed_folders'].append(run['path'])

    for path, entry in stray_files:
        modified = getattr(entry, 'st_mtime', None)
        if modified is None or modified >= cutoff:
            continue
        try:
            sftp.remove(path)
        except Exception as error:
            problem('Remote backup retention: %s could not be removed: %s' % (path, error))
            continue
        result['removed_files'].append(path)

    return result


def remote_retention_find_commands(base_path, retention_days, current_run=None):
    """Shell commands for destinations that take commands but not SFTP.

    Same scope as prune_remote_backups (dated run folders in the base path),
    without the protection of each website's newest archive: that needs the
    listing SFTP gives. Empty when retention is off.
    """
    days = remote_backup_retention_days(retention_days)
    base = remote_backup_base(base_path)
    if days <= 0 or base is None:
        return []
    if base.startswith('-'):
        base = './' + base
    quoted_base = shlex.quote(base)
    run_glob = '[0-9][0-9].[0-9][0-9].[0-9][0-9][0-9][0-9]_*'
    remove_files = 'find %s -mindepth 2 -maxdepth 2 -type f -path %s -mtime +%d -exec rm -f {} \\;' % (
        quoted_base, shlex.quote('*/%s/*' % run_glob), days)
    remove_folders = 'find %s -mindepth 1 -maxdepth 1 -type d -empty -name %s -mmin +1440' % (
        quoted_base, shlex.quote(run_glob))
    if current_run:
        remove_folders += ' ! -name %s' % shlex.quote(current_run)
    remove_folders += ' -delete'
    return [remove_files, remove_folders]


def remote_command_was_refused(exit_status, error_text):
    """True when the destination did not run a command (SFTP-only accounts).
    Exit status 0 with text on stderr, such as a banner, is not a refusal."""
    text = (error_text or '').lower()
    return exit_status != 0 or 'not allowed' in text or 'channel closed' in text


def remote_folder_exists(sftp, path):
    try:
        mode = sftp.stat(path).st_mode
    except (IOError, OSError):
        return False
    return mode is None or stat.S_ISDIR(mode)


def sftp_makedirs(sftp, path):
    """Create a folder and its missing parents over SFTP. An absolute path
    stays absolute; a relative one is relative to the account's start folder."""
    current = '/' if path.startswith('/') else ''
    for part in path.split('/'):
        if not part or part == '.':
            continue
        if current:
            current = '%s/%s' % (current.rstrip('/'), part)
        else:
            current = part
        if remote_folder_exists(sftp, current):
            continue
        try:
            sftp.mkdir(current)
        except (IOError, OSError):
            # Left to the caller's check of the final folder.
            pass


def ssh_transport_is_active(ssh):
    try:
        transport = ssh.get_transport()
        return bool(transport is not None and transport.is_active())
    except Exception:
        return False


def connect_backup_destination(ssh, destination_config, private_key, keepalive_seconds=30):
    """Connect (or reconnect) to an SFTP destination and keep the connection
    alive while long local work, such as building the next archive, goes on."""
    ssh.connect(destination_config['ip'], port=int(destination_config['port']),
                username=destination_config['username'], pkey=private_key)
    transport = ssh.get_transport()
    if transport is not None:
        transport.set_keepalive(keepalive_seconds)


def scp_upload_arguments(local_path, destination_config, remote_folder,
                         key_path='/root/.ssh/cyberpanel'):
    """scp argument list for one archive. The trailing slash makes scp fail
    when the folder is missing instead of writing a file with its name."""
    return [
        'scp', '-o', 'StrictHostKeyChecking=no', '-o', 'BatchMode=yes',
        '-o', 'ConnectTimeout=30',
        '-P', str(destination_config['port']), '-i', key_path, local_path,
        '%s@%s:%s/' % (destination_config['username'], destination_config['ip'],
                       remote_folder.rstrip('/')),
    ]


def run_upload_command(arguments):
    """Run an upload command without a shell. Returns (exit status, stderr)."""
    try:
        process = subprocess.Popen(arguments, stdin=subprocess.DEVNULL,
                                   stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
    except OSError as error:
        return 127, str(error)
    errors = process.communicate()[1]
    return process.returncode, (errors or b'').decode('utf-8', 'replace').strip()


def upload_backup_archive(run_scp, put_over_sftp, scp_allowed=True, log=None):
    """Upload one archive: scp first, SFTP only when scp really failed.

    run_scp() returns (exit status, stderr); put_over_sftp() raises on failure.
    Returns (uploaded, method, detail). detail carries what failed.
    """
    detail = ''
    if scp_allowed:
        try:
            exit_status, errors = run_scp()
        except Exception as error:
            exit_status, errors = -1, str(error)
        if exit_status == 0:
            return True, 'scp', ''
        detail = 'scp exited with status %s' % exit_status
        if errors:
            detail = '%s: %s' % (detail, errors[-500:])
        if log is not None:
            log('%s. Trying SFTP.' % detail)

    try:
        put_over_sftp()
    except Exception as error:
        failure = 'SFTP upload failed: %s' % error
        if detail:
            failure = '%s; %s' % (detail, failure)
        return False, 'sftp', failure
    return True, 'sftp', detail


def domains_without_backup(domains, remote_files, minimum_size=1024):
    """Domains with no archive of their own in a run folder.

    remote_files maps file names to sizes (None when the size is unknown).
    An archive is backup-<domain>-<run time>.tar.gz of at least minimum_size.
    """
    missing = []
    for domain in domains:
        pattern = re.compile(
            r'^backup-%s-\d{2}\.\d{2}\.\d{4}_\d{2}-\d{2}-\d{2}\.tar\.gz$' % re.escape(domain))
        found = False
        for name, size in remote_files.items():
            if pattern.match(name) and (size is None or size >= minimum_size):
                found = True
                break
        if not found:
            missing.append(domain)
    return missing


def backup_failure_detail(logged_error, returned=None):
    """The reason a local backup failed, for the job log and the email."""
    for candidate in (logged_error, returned):
        if not isinstance(candidate, str):
            continue
        text = candidate.strip()
        # createLocalBackup returns the working path on some failures.
        if text and not text.startswith('/'):
            return text[:1000]
    return ''


def combined_failure_reason(domains, reasons, limit=1200):
    """One short text with the reason for each failed website, for the notice.
    Empty when the job knows no reason for any of them."""
    lines = []
    known = False
    for domain in domains:
        reason = reasons.get(domain) or ''
        reason = ' '.join(reason.split())
        if reason:
            known = True
        else:
            reason = 'the backup file was not found on the remote server after the backup job completed.'
        if len(reason) > 300:
            reason = reason[:300].rstrip() + ' ...'
        lines.append('%s: %s' % (domain, reason))
    if not known:
        return ''
    text = '\n'.join(lines)
    if len(text) > limit:
        text = text[:limit].rstrip() + ' ...'
    return text


def remove_empty_remote_folder(sftp, path):
    """Remove a folder if it is empty. Never recursive: SFTP refuses to remove
    a folder that holds anything. True when the folder was removed."""
    try:
        sftp.rmdir(path)
    except (IOError, OSError):
        return False
    return True


def backup_failure_notice(domains, server_ip, reason=''):
    """Subject and message of the one notice a job run sends to the platform."""
    domains = list(domains)
    if len(domains) == 1:
        subject = 'Backup Failed for %s on %s' % (domains[0], server_ip)
        opening = 'Failed to create backup for %s on %s.' % (domains[0], server_ip)
    elif domains:
        subject = 'Backup Failed for %d websites on %s' % (len(domains), server_ip)
        opening = 'Failed to create backups for these websites on %s:\n%s' % (
            server_ip, '\n'.join('- %s' % domain for domain in domains))
    else:
        subject = 'Backup Failed on %s' % server_ip
        opening = 'The scheduled backup on %s did not run.' % server_ip
    if not reason:
        reason = ('Backup was scheduled but the backup file was not found on the remote server '
                  'after the backup job completed.')
    message = ('Hi,\n\n%s\n\n%s\n\nPlease check your server logs for more details or contact '
               'support at: https://platform.cyberpersons.com\n\nThank you.' % (opening, reason))
    return subject, message
