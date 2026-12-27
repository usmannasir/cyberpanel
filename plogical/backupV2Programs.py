"""The two programs Backup V2 runs: rustic and rclone.

Each is installed in one fixed version. Its archive is downloaded from the
project's own release site and is used only when it has the size and the
SHA-256 recorded here, and when the program in it starts on this server and
names that version. The archive is never unpacked as a whole: only the
program is read out of it. The new file is put in place in one step, after
all checks, so a download that fails or is refused changes nothing.

A program that is already installed and starts is left as it is, whatever its
version; only its file is given to root when it belongs to another account
(earlier versions unpacked rustic with the owner the release archive names).
It is replaced only when the administrator asks for it:

    /usr/local/CyberCP/bin/python /usr/local/CyberCP/plogical/backupV2Programs.py status
    /usr/local/CyberCP/bin/python /usr/local/CyberCP/plogical/backupV2Programs.py install
    /usr/local/CyberCP/bin/python /usr/local/CyberCP/plogical/backupV2Programs.py install --replace

`install` is what the panel runs, with privilege, when a program is missing.
It takes nothing from a request.

The checksums are the ones the projects publish with their releases
(rustic: the .sha256 file beside each archive on its GitHub release page;
rclone: SHA256SUMS on downloads.rclone.org and on its GitHub release page).
To move to a newer version, change the version, the address, the size and the
checksum of every processor type together.
"""
import hashlib
import os
import re
import shutil
import stat
import subprocess
import sys
import tarfile
import tempfile
import time
import zipfile

PYTHON = '/usr/local/CyberCP/bin/python'
PROGRAM = '/usr/local/CyberCP/plogical/backupV2Programs.py'
SEARCH_PATH = '/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin'

OUTCOME_MARK = '[backup-v2-programs]'
KEPT = 'kept'
INSTALLED = 'installed'
FAILED = 'failed'

# A program file larger than this is not written.
LARGEST_PROGRAM = 512 * 1024 * 1024
# A download that takes longer than this is given up.
DOWNLOAD_SECONDS = 900

RUSTIC = {
    'name': 'rustic',
    'version': '0.12.0',
    'path': '/usr/bin/rustic',
    'archives': {
        'x86_64': {
            'url': 'https://github.com/rustic-rs/rustic/releases/download/v0.12.0/'
                   'rustic-v0.12.0-x86_64-unknown-linux-musl.tar.gz',
            'size': 12844391,
            'sha256': 'c7dc0772bb6e81f9acdcd7c2642c076c99455b20e3a57b2dfc1b7caee0035184',
            'member': 'rustic',
        },
        'aarch64': {
            'url': 'https://github.com/rustic-rs/rustic/releases/download/v0.12.0/'
                   'rustic-v0.12.0-aarch64-unknown-linux-gnu.tar.gz',
            'size': 11807294,
            'sha256': '4c8383304c3082213c7ffa5ffe15b7d5b989ef30a18b8913d67e2653967372dd',
            'member': 'rustic',
        },
    },
}

RCLONE = {
    'name': 'rclone',
    'version': '1.76.1',
    'path': '/usr/bin/rclone',
    'archives': {
        'x86_64': {
            'url': 'https://downloads.rclone.org/v1.76.1/rclone-v1.76.1-linux-amd64.zip',
            'size': 31742532,
            'sha256': '76e009a1d5d9325eeec3f9e0f6140c48f7b06a8cc66cec4d8ce8f1024ffa6c31',
            'member': 'rclone-v1.76.1-linux-amd64/rclone',
        },
        'aarch64': {
            'url': 'https://downloads.rclone.org/v1.76.1/rclone-v1.76.1-linux-arm64.zip',
            'size': 28776577,
            'sha256': '3eef4b7ed3f71f9d8c37ab63939caafb35f61441819bb91c53b4ce5c1181c698',
            'member': 'rclone-v1.76.1-linux-arm64/rclone',
        },
    },
}

PROGRAMS = (RUSTIC, RCLONE)


class Refused(Exception):
    """A file or a program that is not used. The message says why."""


def machine(name=None):
    """The processor type of this server, as the archives are named after it."""
    name = os.uname()[4] if name is None else name
    return {'amd64': 'x86_64', 'arm64': 'aarch64'}.get(name, name)


def archive_for(program, kind=None):
    kind = machine(kind)
    try:
        return program['archives'][kind]
    except KeyError:
        raise Refused('Backup V2 has no %s for this type of processor (%s)' % (program['name'], kind))


def version_in(name, text):
    """The version a program's `--version` answer names, or None when it names none."""
    lines = (text or '').strip().splitlines()
    found = re.match(r'%s v?([0-9]+(?:\.[0-9]+)+[0-9A-Za-z.+~-]*)(?:\s|\Z)' % re.escape(name),
                     lines[0].strip() if lines else '')
    return found.group(1) if found else None


def started_version(path, name):
    """The version of the program at `path`; None when it is not there or does not start."""
    if not os.path.isfile(path):
        return None
    try:
        done = subprocess.run([path, '--version'], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                              stderr=subprocess.DEVNULL, timeout=60, cwd='/',
                              env={'PATH': SEARCH_PATH, 'LC_ALL': 'C', 'HOME': os.environ.get('HOME', '/root')})
    except (OSError, subprocess.SubprocessError):
        return None
    if done.returncode != 0:
        return None
    return version_in(name, done.stdout.decode('utf-8', 'replace'))


def owner_is_root(path):
    """Whether the program file at `path` belongs to root and only root may write it.

    A link is not judged: where it leads is the administrator's choice.
    """
    try:
        if os.path.islink(path):
            return True
        state = os.stat(path)
    except OSError:
        return False
    return state.st_uid == 0 and not state.st_mode & 0o022


def give_to_root(path):
    """Give an installed program file to root; True when that changed it. Its content is not touched."""
    if os.geteuid() != 0 or os.path.islink(path) or owner_is_root(path):
        return False
    state = os.stat(path)
    os.chown(path, 0, 0)
    os.chmod(path, stat.S_IMODE(state.st_mode) & 0o755)
    return True


def present():
    """Whether both programs are in place as files of root. Cheap: nothing is started."""
    return all(os.path.isfile(program['path']) and os.access(program['path'], os.X_OK)
               and owner_is_root(program['path']) for program in PROGRAMS)


def download(url, size, path):
    """Write what `url` gives into the new file `path`: `size` bytes, and never more than one above it.

    The connection is HTTPS with the certificate checked. Raises OSError when
    the download fails and Refused when it has another size.
    """
    try:
        import requests
    except ImportError:
        requests = None
    deadline = time.time() + DOWNLOAD_SECONDS
    received = 0
    with open(path, 'xb') as target:
        if requests is not None:
            answer = requests.get(url, stream=True, timeout=(30, 120))
            try:
                answer.raise_for_status()
                blocks = answer.iter_content(1 << 16)
                received = _copy(blocks, target, size, deadline)
            finally:
                answer.close()
        else:
            from urllib.request import urlopen
            answer = urlopen(url, timeout=120)
            try:
                received = _copy(iter(lambda: answer.read(1 << 16), b''), target, size, deadline)
            finally:
                answer.close()
    if received != size:
        raise Refused('the download has %d bytes, the released file has %d' % (received, size))


def _copy(blocks, target, size, deadline):
    received = 0
    for block in blocks:
        received += len(block)
        if received > size:
            raise Refused('the download is larger than the released file (%d bytes)' % size)
        if time.time() > deadline:
            raise OSError('the download took longer than %d seconds' % DOWNLOAD_SECONDS)
        target.write(block)
    return received


def sha256_of(path):
    digest = hashlib.sha256()
    with open(path, 'rb') as source:
        for block in iter(lambda: source.read(1 << 20), b''):
            digest.update(block)
    return digest.hexdigest()


def write_program(packed, member, target):
    """Write the one file `member` of the archive `packed` into the open file `target`."""
    if packed.endswith('.zip'):
        with zipfile.ZipFile(packed) as pack:
            try:
                info = pack.getinfo(member)
            except KeyError:
                raise Refused('the archive does not hold %s' % member)
            if member.endswith('/') or info.file_size > LARGEST_PROGRAM:
                raise Refused('%s in the archive is not a program file' % member)
            with pack.open(info) as source:
                shutil.copyfileobj(source, target)
    else:
        with tarfile.open(packed, 'r:gz') as pack:
            try:
                info = pack.getmember(member)
            except KeyError:
                raise Refused('the archive does not hold %s' % member)
            if not info.isreg() or info.size > LARGEST_PROGRAM:
                raise Refused('%s in the archive is not a program file' % member)
            source = pack.extractfile(info)
            try:
                shutil.copyfileobj(source, target)
            finally:
                source.close()


def install(program, replace=False, fetch=None, kind=None, started=None, give=None):
    """Make sure one program is installed. Returns (KEPT, INSTALLED or FAILED, words).

    A program that starts is kept: always when it is the fixed version, and
    any other version unless `replace` is set. A kept program's file is given
    to root when it belongs to another account. Whatever fails, the program
    that is installed stays as it is.
    """
    fetch = download if fetch is None else fetch
    started = started_version if started is None else started
    give = give_to_root if give is None else give
    name, version, path = program['name'], program['version'], program['path']
    current = started(path, name)
    if current is not None and (current == version or not replace):
        words = '%s %s is installed' % (name, current)
        if current != version:
            words += ' and was left as it is; Backup V2 installs %s' % version
        try:
            if give(path):
                words += '. Its file was given to root; the program is unchanged'
        except OSError as error:
            words += '. Its file could not be given to root: %s' % error
        return KEPT, words

    folder = None
    new = None
    try:
        archive = archive_for(program, kind)
        folder = tempfile.mkdtemp(prefix='cyberpanel-backupv2-')
        packed = os.path.join(folder, archive['url'].rsplit('/', 1)[1])
        try:
            fetch(archive['url'], archive['size'], packed)
        except OSError as error:
            raise Refused('it could not be downloaded from %s: %s' % (archive['url'].split('/')[2], error))
        digest = sha256_of(packed)
        if digest != archive['sha256']:
            raise Refused('the downloaded file is not the released one (SHA-256 %s, released %s) and was not used'
                          % (digest, archive['sha256']))
        descriptor, new = tempfile.mkstemp(prefix='.%s-' % name, dir=os.path.dirname(path))
        with os.fdopen(descriptor, 'wb') as target:
            write_program(packed, archive['member'], target)
        os.chmod(new, 0o755)
        fresh = started(new, name)
        if fresh is None:
            raise Refused('the downloaded program does not start on this server')
        if fresh != version:
            raise Refused('the downloaded program is version %s' % fresh)
        os.replace(new, path)
        new = None
        if current is None:
            return INSTALLED, '%s %s was installed' % (name, version)
        return INSTALLED, '%s %s was installed in place of %s' % (name, version, current)
    except (Refused, OSError, tarfile.TarError, zipfile.BadZipFile) as error:
        words = '%s %s was not installed: %s' % (name, version, error)
        if current is not None:
            words += '. The installed %s %s was left as it is' % (name, current)
        return FAILED, words
    finally:
        if new is not None:
            try:
                os.remove(new)
            except OSError:
                pass
        if folder is not None:
            shutil.rmtree(folder, ignore_errors=True)


def install_command():
    """The command line the panel runs, with privilege, when a program is missing.

    -I: the installer loads nothing from the folder it lies in or from the
    environment of whoever starts it.
    """
    return '%s -I %s install' % (PYTHON, PROGRAM)


def one_line(text, limit=600):
    line = ' | '.join(''.join(char if char.isprintable() else '?' for char in part.strip())
                      for part in (text or '').splitlines() if part.strip())
    return line if len(line) <= limit else '... ' + line[-limit:]


def read_outcome(output):
    """(1, None) when `install` reported every program as kept or installed; else (0, why not)."""
    states = []
    failures = []
    for line in (output or '').splitlines():
        line = line.strip()
        if line.startswith(OUTCOME_MARK):
            words = line[len(OUTCOME_MARK):].strip().split(' ', 1)
            if words[0] in (KEPT, INSTALLED, FAILED):
                states.append(words[0])
                if words[0] == FAILED:
                    failures.append(words[1].strip() if len(words) > 1 else 'no reason was given')
    if failures:
        return 0, '; '.join(failures)
    if len(states) != len(PROGRAMS):
        said = one_line(output)
        return 0, 'The installer of rustic and rclone did not report a result%s' % (': ' + said if said else '.')
    return 1, None


def status_words(program, current):
    name, version, path = program['name'], program['version'], program['path']
    if current is None:
        state = 'not installed' if not os.path.isfile(path) else 'installed but does not start'
        return '%s: %s (%s). Backup V2 installs %s.' % (name, state, path, version)
    owner = '' if owner_is_root(path) else (' The file does not belong to root; the next Backup V2 job, or '
                                             '"install", gives it to root.')
    if current == version:
        return '%s: %s (%s), the version Backup V2 installs.%s' % (name, current, path, owner)
    return ('%s: %s (%s). Backup V2 installs %s; an installed version is left as it is. '
            '"install --replace" puts %s in its place.%s' % (name, current, path, version, version, owner))


def main(arguments=None):
    arguments = sys.argv[1:] if arguments is None else list(arguments)
    action = arguments[0] if arguments else 'status'
    options = arguments[1:]
    if action == 'status' and not options:
        for program in PROGRAMS:
            print(status_words(program, started_version(program['path'], program['name'])))
        return 0
    if action != 'install' or options not in ([], ['--replace']):
        print('Usage: backupV2Programs.py status | install [--replace]')
        return 2
    if os.geteuid() != 0:
        for program in PROGRAMS:
            print('%s %s %s was not looked at: installing needs the root account' % (
                OUTCOME_MARK, FAILED, program['name']))
        return 1
    result = 0
    for program in PROGRAMS:
        state, words = install(program, replace=bool(options))
        print('%s %s %s' % (OUTCOME_MARK, state, one_line(words)))
        sys.stdout.flush()
        if state == FAILED:
            result = 1
    return result


if __name__ == '__main__':
    sys.exit(main())
