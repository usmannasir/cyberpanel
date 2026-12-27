"""Postfix entries of the forwardings to a program ("Pipe to program").

One mailbox with such a forwarding has two entries:

/etc/postfix/script_filter   <mailbox> FILTER <service>:dummy
/etc/postfix/master.cf       <service> unix - n n - - pipe flags=Rq user=<website's user> argv=<program> ...

Only root can write there. The panel saves the forwarding and starts this file
through its root helper with the mailbox address as the only value; the program
is read from the database here and is checked again, because it may have been
saved by an earlier release. Both files are changed as text, line by line, and
only the entries of this one mailbox are touched.

The service has a name of its own for every mailbox. Earlier releases named it
after the part before the @ alone, so two domains with an "info" mailbox shared
one service; such entries are still recognised and removed.
"""
import fcntl
import hashlib
import json
import os
import re
import stat
import subprocess
import sys
import tempfile

FILTER_MAP = '/etc/postfix/script_filter'
MASTER_CF = '/etc/postfix/master.cf'
HELPER = '/usr/local/CyberCP/bin/python /usr/local/CyberCP/plogical/pipeForwarding.py'
RESULT_MARK = 'PIPE_FORWARDING_RESULT '

MAX_PROGRAM_LENGTH = 500
# A full path, then its words. Postfix has no quoting here: a blank separates words.
PROGRAM = re.compile(r'/[A-Za-z0-9/._+=,@%:~-]+(?: +[A-Za-z0-9/._+=,@%:~-]+)*')
ADDRESS = re.compile(r'[A-Za-z0-9_][A-Za-z0-9._+=~-]{0,63}@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+')
TARGET = re.compile(r'([^\s#].*?)[ \t]+FILTER[ \t]+(\S.*?):dummy\s*', re.IGNORECASE)
SYSTEM_USER = re.compile(r'[A-Za-z0-9_][A-Za-z0-9_.-]{0,63}')


class PipeError(Exception):
    """A forwarding that can not be used, with the reason to show."""


def program_problem(program):
    """Why Postfix can not be given this program, or None."""
    if not isinstance(program, str) or not PROGRAM.fullmatch(program) or len(program) > MAX_PROGRAM_LENGTH:
        return ('Enter the full path of the program and its options on one line, for example '
                '/usr/bin/php -q /home/example.com/public_html/pipe.php. Letters, digits, blanks and '
                '/ . _ - + = , @ % : ~ can be used.')
    return None


def address_problem(address):
    """Why this mailbox can not have a forwarding to a program, or None."""
    if not isinstance(address, str) or not ADDRESS.fullmatch(address):
        return 'Mail of a mailbox with this name can not be forwarded to a program.'
    return None


def user_problem(user):
    if not isinstance(user, str) or not SYSTEM_USER.fullmatch(user) or user in ('root', 'postfix'):
        return "The program can only run as the website's own user."
    return None


def service_name(address):
    return 'cyberpanel-pipe-' + hashlib.sha256(address.lower().encode('utf-8')).hexdigest()[:20]


def entries(address, program, user):
    """(line of script_filter, line of master.cf) of a forwarding."""
    for problem in (address_problem(address), program_problem(program), user_problem(user)):
        if problem:
            raise PipeError(problem)
    service = service_name(address)
    return ('%s FILTER %s:dummy\n' % (address, service),
            '%s unix - n n - - pipe flags=Rq user=%s argv=%s -f $(sender) -- $(recipient)\n' % (
                service, user, program))


def _logical_lines(text):
    """The text in pieces of one entry each: a line and the lines that continue it.

    A line that starts with a blank continues the entry above it, also across
    comments and empty lines, which then stay with that entry.
    """
    pieces, entry = [], None
    for line in text.splitlines(True):
        if not line.strip() or line.startswith('#'):
            pieces.append(line)
        elif line[0] in ' \t' and entry is not None:
            pieces[entry:] = [''.join(pieces[entry:]) + line]
        else:
            entry = len(pieces)
            pieces.append(line)
    return pieces


def _target(piece):
    """(mailbox, service) of an entry of script_filter that names a service, else (None, None)."""
    found = TARGET.fullmatch(piece)
    return (found.group(1).lower(), found.group(2)) if found else (None, None)


def _pipe(piece):
    """(service, user) of an entry of master.cf that hands mail to a program, else (None, None)."""
    words = piece.split()
    if len(words) < 9 or piece.startswith('#') or words[1] != 'unix' or words[7] != 'pipe':
        return None, None
    users = [word[len('user='):] for word in words[8:] if word.startswith('user=')]
    return words[0], users[0] if users else None


def without(filter_text, master_text, address, user):
    """Both texts without the entries of this mailbox. Every other line stays as it is."""
    address = address.lower()
    kept, services = [], {service_name(address), address.split('@')[0] + 'pipe'}
    for piece in _logical_lines(filter_text):
        mailbox, service = _target(piece)
        if mailbox == address:
            services.add(service)
        else:
            kept.append(piece)
    in_use = {_target(piece)[1] for piece in kept}

    pieces = _logical_lines(master_text)
    pipes = [_pipe(piece) for piece in pieces]

    def belongs(service, owner):
        if service not in services or (user is not None and owner != user):
            return False
        # A name shared with a mailbox of another website goes only where that website keeps its own entry.
        return service not in in_use or (
            user is not None and any(name == service and other != user for name, other in pipes))

    return ''.join(kept), ''.join(piece for piece, (service, owner) in zip(pieces, pipes)
                                  if not belongs(service, owner))


def _read(path):
    try:
        with open(path, encoding='utf-8', errors='surrogateescape', newline='') as handle:
            return handle.read()
    except FileNotFoundError:
        return None


def _write(path, text):
    """Put text in place of the file at once, with the owner and mode the file had."""
    path = os.path.realpath(path)
    try:
        before = os.stat(path)
        mode, owner = stat.S_IMODE(before.st_mode), (before.st_uid, before.st_gid)
    except FileNotFoundError:
        mode, owner = 0o644, None
    descriptor, temporary = tempfile.mkstemp(prefix='.%s.' % os.path.basename(path), dir=os.path.dirname(path))
    try:
        with os.fdopen(descriptor, 'w', encoding='utf-8', errors='surrogateescape', newline='') as handle:
            handle.write(text)
            handle.flush()
            if owner:
                os.fchown(handle.fileno(), *owner)
            os.fchmod(handle.fileno(), mode)
            os.fsync(handle.fileno())
        os.replace(temporary, path)
    except BaseException:
        os.remove(temporary)
        raise


def _run(command):
    process = subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                               universal_newlines=True)
    return process.communicate(timeout=60)[0], process.returncode


def _with_line(text, line):
    return text + ('' if not text or text.endswith('\n') else '\n') + line


def apply(address, program, user, run=_run, filter_map=FILTER_MAP, master_cf=MASTER_CF):
    """Give Postfix the forwarding of this mailbox to `program`, or none where program is None.

    Returns True when a file changed. The files are put back when Postfix's
    own tool does not accept the new list.
    """
    additions = ('', '') if program is None else entries(address, program, user)
    lock = os.open(os.path.dirname(master_cf), os.O_RDONLY)
    try:
        # One writer at a time; the pattern forwarding map uses the same lock.
        fcntl.flock(lock, fcntl.LOCK_EX)
        filter_text, master_text = _read(filter_map), _read(master_cf)
        if master_text is None:
            raise PipeError('The mail server is not installed.')
        new_filter, new_master = without(filter_text or '', master_text, address, user)
        if additions[0]:
            new_filter = _with_line(new_filter, additions[0])
            new_master = _with_line(new_master, additions[1])
        if (new_filter, new_master) == (filter_text or '', master_text):
            return False
        try:
            _write(master_cf, new_master)
            _write(filter_map, new_filter)
            output, status = run(['postmap', filter_map])
            if status != 0:
                raise PipeError('Postfix did not accept the list of forwardings: %s' % output.strip()[:300])
        except BaseException:
            _write(master_cf, master_text)
            if filter_text is None:
                if os.path.exists(filter_map):
                    os.remove(filter_map)
            else:
                _write(filter_map, filter_text)
            raise
        return True
    finally:
        os.close(lock)


def apply_saved(address):
    """Make both files hold what the panel has saved for this mailbox. The root half."""
    from mailServer.models import Pipeprograms
    from websiteFunctions.models import Websites
    website = Websites.objects.filter(domain=address.rpartition('@')[2]).first()
    user = website.externalApp if website else None
    left_out = None
    for saved in Pipeprograms.objects.filter(source=address).order_by('id'):
        # Postfix uses one program for a mailbox: the first one saved.
        left_out = address_problem(address) or program_problem(saved.destination) or user_problem(user)
        if not left_out:
            return {'status': 1, 'changed': apply(address, saved.destination, user), 'program': saved.destination}
    return {'status': 1, 'changed': apply(address, None, user), 'program': None, 'left_out': left_out}


def parse_result(output):
    for line in (output or '').splitlines():
        if line.startswith(RESULT_MARK):
            try:
                # Whatever the command channel adds after the result is not part of it.
                result = json.JSONDecoder().raw_decode(line[len(RESULT_MARK):])[0]
            except ValueError:
                break
            if isinstance(result, dict) and 'status' in result:
                return result
            break
    return {'status': 0, 'error_message': 'The mail server helper did not report a result.'}


def main():
    try:
        sys.path.append('/usr/local/CyberCP')
        os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'CyberCP.settings')
        import django
        django.setup()
        result = apply_saved(sys.argv[1])
    except BaseException as error:
        result = {'status': 0, 'error_message': str(error)}
    print(RESULT_MARK + json.dumps(result))


if __name__ == '__main__':
    main()
