"""Attaching a Git repository to a website folder.

The decisions are kept here, away from the request handling, so they can be
tested with a stand-in for the command runner: where existing content may be
replaced, when a clone counts as successful, and how the existing folder is
kept when its content is replaced.
"""
import posixpath
import shlex
import time


KEPT_COPY_MARK = '.pre-git-'
TEMPORARY_CLONE_MARK = '.git-clone-'


def _normalized(path):
    if not isinstance(path, str) or not path.startswith('/') or '\x00' in path:
        return None
    if '..' in path.split('/'):
        return None
    return posixpath.normpath(path)


def _inside(path, parent):
    return path.startswith(parent.rstrip('/') + '/')


def override_refusal(folder, master_domain, document_roots):
    """Why the content of folder may not be replaced, or '' when it may.

    Replacing is offered only for a website's own document tree: the main
    website's public_html, or a child domain's folder, and folders below
    them. The site's home folder, mail storage and database folders hold
    much more than a website's files and are refused.
    """
    target = _normalized(folder)
    site_home = _normalized('/home/%s' % master_domain) if master_domain else None
    if target is None or site_home is None or site_home == '/home':
        return 'Replacing existing content is not available for this folder.'

    for root in document_roots:
        root = _normalized(root)
        # A document root is a folder inside the site's home, never the home itself.
        if root is None or not _inside(root, site_home):
            continue
        if target == root or _inside(target, root):
            return ''

    return ('Replacing existing content is only available for a website folder such as '
            '/home/%s/public_html. %s was left as it is.' % (master_domain, target))


def kept_copy_path(folder, stamp):
    return '%s%s%s' % (folder.rstrip('/'), KEPT_COPY_MARK, stamp)


def temporary_clone_path(folder, stamp):
    return '%s%s%s' % (folder.rstrip('/'), TEMPORARY_CLONE_MARK, stamp)


def clone_reported_success(ok, output):
    """git clone ended with status 0 and printed no fatal error."""
    if not ok:
        return False
    for line in (output or '').splitlines():
        if line.strip().startswith('fatal:'):
            return False
    return True


def repository_is_usable(ok, output):
    """`git rev-parse --git-dir` answered with a Git directory."""
    if not ok:
        return False
    lines = [line.strip() for line in (output or '').splitlines() if line.strip()]
    return bool(lines) and (lines[-1] == '.git' or lines[-1].endswith('/.git'))


def clone_error(output):
    """The line of git's output that says what went wrong."""
    lines = [line.strip() for line in (output or '').splitlines() if line.strip()]
    for line in lines:
        if line.startswith('fatal:') or line.startswith('error:'):
            return line
    return lines[-1] if lines else 'git did not report a reason.'


def attach_repository(folder, clone_url, override, run, stamp=None):
    """Clone clone_url into folder.

    run(command) executes one command as the site's user and returns
    (ok, output). Returns a dict: status 1 or 0, output (git's own), and
    error or message; kept names the folder the previous content was moved to.

    Without override the clone goes straight into the folder, and git itself
    refuses a folder that is not empty. With override the clone goes into a
    temporary folder beside it first; only a usable clone is put in place,
    and the existing folder is renamed, never deleted.
    """
    folder = folder.rstrip('/') or folder

    if not override:
        ok, output = run('git clone %s %s' % (shlex.quote(clone_url), shlex.quote(folder)))
        usable = False
        if clone_reported_success(ok, output):
            usable = repository_is_usable(*run('git -C %s rev-parse --git-dir' % shlex.quote(folder)))
        if usable:
            return {'status': 1, 'output': output, 'message': '', 'kept': ''}
        return {'status': 0, 'output': output, 'kept': '',
                'error': 'Failed to clone: %s' % clone_error(output)}

    stamp = stamp or time.strftime('%Y%m%d-%H%M%S')
    temporary = temporary_clone_path(folder, stamp)
    kept = kept_copy_path(folder, stamp)

    for path in (temporary, kept):
        if run('test -e %s' % shlex.quote(path))[0] or run('test -L %s' % shlex.quote(path))[0]:
            return {'status': 0, 'output': '', 'kept': '',
                    'error': '%s already exists. Nothing was changed; please try again.' % path}

    ok, output = run('git clone %s %s' % (shlex.quote(clone_url), shlex.quote(temporary)))
    usable = False
    if clone_reported_success(ok, output):
        usable = repository_is_usable(*run('git -C %s rev-parse --git-dir' % shlex.quote(temporary)))

    if not usable:
        run('rm -rf -- %s' % shlex.quote(temporary))
        return {'status': 0, 'output': output, 'kept': '',
                'error': 'Failed to clone: %s The existing folder was left as it is.' % clone_error(output)}

    existed = bool(run('test -e %s' % shlex.quote(folder))[0] or run('test -L %s' % shlex.quote(folder))[0])

    if existed:
        ok, moveOutput = run('mv -T -- %s %s' % (shlex.quote(folder), shlex.quote(kept)))
        if not ok:
            run('rm -rf -- %s' % shlex.quote(temporary))
            return {'status': 0, 'output': output, 'kept': '',
                    'error': 'The existing folder could not be set aside (%s). Nothing was changed.' % (
                        (moveOutput or '').strip() or 'mv failed')}

    ok, moveOutput = run('mv -T -- %s %s' % (shlex.quote(temporary), shlex.quote(folder)))
    if not ok:
        restored = True
        if existed:
            restored = bool(run('mv -T -- %s %s' % (shlex.quote(kept), shlex.quote(folder)))[0])
        run('rm -rf -- %s' % shlex.quote(temporary))
        if restored:
            error = 'The repository could not be put in place (%s). The existing folder was left as it is.' % (
                (moveOutput or '').strip() or 'mv failed')
        else:
            error = 'The repository could not be put in place (%s). The previous content is in %s.' % (
                (moveOutput or '').strip() or 'mv failed', kept)
        return {'status': 0, 'output': output, 'kept': '' if restored else kept, 'error': error}

    if not existed:
        return {'status': 1, 'output': output, 'message': '', 'kept': ''}

    # Give the new folder the group and mode of the one it replaces, as far as
    # the site's user may. The mode is only copied together with the group: a
    # folder closed to others must keep the group that lets the web server in.
    if run('chgrp --reference=%s %s' % (shlex.quote(kept), shlex.quote(folder)))[0]:
        run('chmod --reference=%s %s' % (shlex.quote(kept), shlex.quote(folder)))

    return {'status': 1, 'output': output, 'kept': kept,
            'message': 'The previous content of %s was kept as %s.' % (folder, kept)}
