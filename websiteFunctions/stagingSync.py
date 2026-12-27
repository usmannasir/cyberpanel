"""Checked WordPress staging deployment with a private recovery point.

Everything that reads, runs or changes a site's own files goes through `site`,
as the website's own user: WP-CLI loads the site's wp-config.php, and the
content belongs to that user. The privileged `runner` only keeps the recovery
backup and the folder through which a database passes.
"""
import fcntl
import hashlib
import os
import shlex
import stat
import uuid
from urllib.parse import urlsplit

from plogical.securityUtils import is_safe_system_user
from plogical.wordpressInstallerUtilities import out_of_quota
from websiteFunctions.stagingClone import import_failure


class StagingSync:
    def __init__(self, runner, status, backup_root='/var/lib/cyberpanel/sync-backups', wp_cli='/usr/bin/wp',
                 lock_root='/home/cyberpanel', site=None, user=None, repair=None,
                 work_root='/usr/local/CyberCP/tmp'):
        """site(command, withErrors) runs a command line as `user`, the website's own
        user, and answers (1 when it exited with status 0, else 0; what it printed).
        repair() gives the website's files back to that user."""
        self.wp_cli = wp_cli
        self.runner = runner
        self.status = status
        self.backup_root = backup_root
        self.lock_root = lock_root
        self.site = site
        self.user = user
        self.repair = repair
        self.work_root = work_root
        self.backup = None

    def run_command(self, args, ok):
        # sendCommand otherwise omits sudo for commands containing 'export'.
        if os.geteuid() != 0:
            args = ('sudo',) + tuple(args)
        return self.runner(' '.join(shlex.quote(str(arg)) for arg in args),
                           shell=False, retRequired=True, okStatuses=ok)

    def command(self, *args, ok=(0,)):
        """Run one command; ok lists the exit statuses that are its normal end."""
        result = self.run_command(args, ok)
        if not result or result[0] != 1:
            self.failed(args)
        return result[1].strip()

    def failed(self, args, output=''):
        # Command output can contain SQL or credentials; keep it out of status files.
        raise RuntimeError('Sync command failed (%s%s). Recovery backup: %s' % (
            os.path.basename(str(args[0])),
            ': the disk quota of this website is used up' if out_of_quota(output) else '',
            self.backup or 'not created'))

    def site_command(self, *args, **options):
        """Run one command as the website's user and return what it printed.

        errors: read its error output too. before, after: fixed shell text around the
        command. failure(succeeded, output): why the step failed, None when it did not.
        """
        errors = options.get('errors', False)
        line = options.get('before', '') + ' '.join(shlex.quote(str(arg)) for arg in args) + options.get('after', '')
        succeeded, output = self.site(line, errors)
        output = str(output if output is not None else '')
        failure = options.get('failure')
        if succeeded != 1 or (failure is not None and failure(succeeded, output) is not None):
            self.failed(args, output)
        return output.strip()

    def probe(self, *args):
        return self.site(' '.join(shlex.quote(str(arg)) for arg in args), False)[0] == 1

    def take_dump(self, work, path):
        """Move the database the site's user exported into the recovery backup.

        The folder is taken from that user first, so the file that is looked at is the
        file that is moved.
        """
        name = os.path.join(work, os.path.basename(path))
        self.command('chown', 'root:root', work)
        self.stored(name)
        self.command('mv', '-T', '--', name, path)
        self.command('chown', 'root:root', path)
        self.command('chmod', '600', path)

    def stored(self, path):
        """Stop unless path is a plain file with content and no second name."""
        found = self.command('stat', '-c', '%f:%h:%s', path).split(':')
        try:
            mode, names, size = int(found[0], 16), int(found[1]), int(found[2])
        except (IndexError, ValueError):
            mode, names, size = 0, 0, 0
        if not stat.S_ISREG(mode) or names != 1 or size < 1:
            raise RuntimeError('The recovery backup is incomplete; sync stopped before any change. '
                               'Recovery backup: %s' % self.backup)

    def own_content(self, *folders):
        """Whether everything in these folders belongs to the website's user."""
        for folder in folders:
            succeeded, output = self.site(' '.join(shlex.quote(word) for word in (
                'find', folder, '!', '-user', self.user, '-print', '-quit')), True)
            if succeeded != 1 or str(output or '').strip():
                return False
        return True

    def lock(self, target):
        """Hold one deployment per production site. The lock belongs to this
        process: it ends with the process, so a worker that died cannot leave
        a lock behind that blocks every later deployment."""
        path = os.path.join(self.lock_root, 'staging-sync-%s.lock' % hashlib.sha256(target.encode()).hexdigest())
        descriptor = os.open(path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
        try:
            fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            os.close(descriptor)
            raise RuntimeError('Another deployment to this website is still running. Try again when it has finished.')
        return descriptor

    def run(self, source, target, php, copy_all=False, database=False, copy_changed=False):
        if not any((copy_all, database, copy_changed)) or (copy_all and copy_changed):
            raise ValueError('Choose a database or content sync mode; select only one content mode.')
        if (self.site is None or not is_safe_system_user(self.user) or self.user == 'root'
                or self.user.startswith('-')):
            raise ValueError('The website has no system user of its own; sync stopped.')
        source, target = (self.site_command('readlink', '-f', path) for path in (source, target))
        if not all(os.path.isabs(path) for path in (source, target)):
            raise ValueError('WordPress paths could not be resolved.')
        if source == target:
            raise ValueError('Staging and production paths must differ.')
        for path in (source, target):
            # WordPress also reads wp-config.php from the folder above its root.
            if not any(self.probe('test', '-f', os.path.join(folder, 'wp-config.php'))
                       for folder in (path, os.path.dirname(path))):
                raise ValueError('wp-config.php was not found in %s or the folder above it.' % path)

        if copy_all or copy_changed:
            source_content = os.path.join(source, 'wp-content')
            target_content = os.path.join(target, 'wp-content')
            if os.path.commonpath([source_content, target_content]) in (source_content, target_content):
                raise ValueError('Staging and production content paths must not overlap.')
            for path in (source, target):
                content = os.path.join(path, 'wp-content')
                if self.site_command('readlink', '-f', content) != content:
                    raise ValueError('Symlinked WordPress content needs a manual deployment.')
                if not self.probe('test', '-d', content):
                    raise ValueError('wp-content was not found in %s.' % path)

        def wp(path, *args, **options):
            return self.site_command(php, '-d', 'error_reporting=0', self.wp_cli,
                                     '--skip-plugins', '--skip-themes', '--path=' + path, *args, **options)

        def export(path, dump):
            # umask 077: the dump is readable by the site's user alone.
            wp(path, 'db', 'export', dump, '--single-transaction', before='umask 077 && ', errors=True)

        self.command('install', '-d', '-m', '700', self.backup_root)
        lock = self.lock(target)
        # A database passes from one step to the next in a folder of this run that only
        # the site's user can enter. One left by a run that was stopped goes a day later.
        work = os.path.join(self.work_root, 'staging-sync-' + uuid.uuid4().hex)
        try:
            self.backup = os.path.join(self.backup_root, uuid.uuid4().hex)
            self.command('mkdir', '-m', '700', self.backup)
            self.status('Backing up production files and database..,5')
            archive = os.path.join(self.backup, 'production.tar.gz')
            sql = os.path.join(self.backup, 'production.sql')
            # A live site changes while it is archived: GNU tar then ends with 1
            # ("file changed as we read it"). The listing below checks the archive.
            self.command('tar', '-czpf', archive, '-C', target, '.', ok=(0, 1))
            self.command('tar', '-tzf', archive)
            self.stored(archive)
            self.command('chmod', '600', archive)
            self.command('find', self.work_root, '-mindepth', '1', '-maxdepth', '1', '-type', 'd',
                         '-name', 'staging-sync-*', '-mmin', '+1440', '-exec', 'rm', '-rf', '--', '{}', '+')
            self.command('mkdir', '-m', '700', work)
            self.command('chown', self.user + ':', work)
            export(target, os.path.join(work, os.path.basename(sql)))
            self.take_dump(work, sql)
            self.status('Recovery backup: %s,15' % self.backup)

            if database:
                urls = {}
                for option in ('home', 'siteurl'):
                    urls[option] = wp(target, 'option', 'get', option)
                    parsed = urlsplit(urls[option])
                    if parsed.scheme not in ('http', 'https') or not parsed.netloc:
                        raise ValueError('Production WordPress URL is invalid; sync stopped.')
                stage_urls = [wp(source, 'option', 'get', option) for option in ('siteurl', 'home')]
                for value in stage_urls:
                    parsed = urlsplit(value)
                    if parsed.scheme not in ('http', 'https') or not parsed.netloc:
                        raise ValueError('Staging WordPress URL is invalid; sync stopped.')
                if stage_urls[0] == stage_urls[1] and urls['siteurl'] != urls['home']:
                    raise ValueError('Staging and production URL layouts differ; use a manual deployment.')
                if wp(source, 'config', 'get', 'table_prefix') != wp(target, 'config', 'get', 'table_prefix'):
                    raise ValueError('WordPress table prefixes differ; use a manual deployment.')
                stage_sql = os.path.join(work, 'staging.sql')
                self.command('chown', self.user + ':', work)
                export(source, stage_sql)
                self.site_command('test', '-s', stage_sql)
                self.status('Syncing database..,35')
                wp(target, 'db', 'import', stage_sql, errors=True, failure=import_failure)
                # Replace full URLs, longest first, so a subdirectory is not replaced twice.
                replacements = dict(zip(stage_urls, (urls['siteurl'], urls['home'])))
                for before, after in sorted(replacements.items(), key=lambda item: -len(item[0])):
                    parsed = urlsplit(before)
                    if parsed.scheme not in ('http', 'https') or not parsed.netloc:
                        raise ValueError('Staging WordPress URL is invalid.')
                    suffix = before.split('://', 1)[1]
                    for scheme in ('https://', 'http://'):
                        wp(target, 'search-replace', scheme + suffix, after, '--all-tables-with-prefix', '--precise')
                for option, value in urls.items():
                    wp(target, 'option', 'update', option, value)

            if copy_all or copy_changed:
                self.status('Syncing WordPress content..,65')
                # Files of another user (left by an earlier job that ran as root) would stop
                # the copy, which runs as the site's user. That repair also resets the modes
                # of the website's files, so it runs only when there are such files.
                if self.repair is not None and not self.own_content(source + '/wp-content', target + '/wp-content'):
                    self.repair()
                # What the copy creates belongs to the site's user.
                args = ['rsync', '-a', '--no-owner', '--no-group']
                if copy_all:
                    args.append('--delete')
                # Keep production wp-config.php, rewrite rules and server configuration.
                args.extend([source + '/wp-content/', target + '/wp-content/'])
                # 24: a source file vanished during the transfer (a cache file).
                self.site_command(*args, after=' || [ $? -eq 24 ]')
        finally:
            self.run_command(('rm', '-rf', '--', work), (0,))
            os.close(lock)
        self.status('Completed. Recovery backup: %s,[200]' % self.backup)
        return self.backup
