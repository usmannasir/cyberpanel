"""Rebuild the panel's web worker (lswsgi) during an upgrade started from the panel.

A command-line upgrade builds the worker in cyberpanel_upgrade.sh. An upgrade
started from the panel's own page runs only the Python upgrader, so without
this step such a server keeps the worker it was installed with.

Nobody is at a shell during that upgrade. The installed worker is therefore
replaced only by a complete build of the source this release ships that starts;
in every other case it is left exactly as it is.
"""
import hashlib
import os
import shutil
import subprocess
import tempfile
from urllib.request import Request, urlopen

DIRECTORY = 'wsgi-lsapi-2.1'
PYTHON = '/usr/local/CyberCP/bin/python'
WORKER = '/usr/local/CyberCP/bin/lswsgi'
PREPARE = '/usr/local/CyberCP/install/panel_worker_source.py'
ARCHIVE_LIMIT = 4 * 1024 * 1024
SEARCH_PATH = '/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin'


def download(url, limit=ARCHIVE_LIMIT, timeout=60):
    request = Request(url, headers={'User-Agent': 'CyberPanel-Upgrade', 'Accept-Encoding': 'identity'})
    with urlopen(request, timeout=timeout) as response:
        if not response.geturl().startswith('https://'):
            raise RuntimeError('the file was not served over HTTPS')
        archive = response.read(limit + 1)
    if len(archive) > limit:
        raise RuntimeError('the file is larger than expected')
    return archive


def run(arguments, directory, timeout):
    # The panel service sets PYTHONHOME for its worker; a build must not inherit it.
    environment = {name: value for name, value in os.environ.items()
                   if name not in ('PYTHONHOME', 'PYTHONPATH')}
    environment.setdefault('PATH', SEARCH_PATH)
    result = subprocess.run(arguments, cwd=directory, env=environment, timeout=timeout,
                            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                            stderr=subprocess.STDOUT, universal_newlines=True, errors='replace')
    if result.returncode:
        raise RuntimeError('%s ended with status %d: %s' % (
            os.path.basename(arguments[0]), result.returncode, result.stdout[-400:].strip()))
    return result.stdout


def starts(worker):
    """True when the built worker loads its libraries and reports itself."""
    result = subprocess.run([worker, '-v'], timeout=30, stdin=subprocess.DEVNULL,
                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                            universal_newlines=True, errors='replace')
    return result.stdout.startswith('lswsgi version ')


def rebuild(python=PYTHON, worker=WORKER, prepare=PREPARE):
    """Build the worker and put it in place of the installed one, or raise."""
    with tempfile.TemporaryDirectory(prefix='cyberpanel-lswsgi.') as directory:
        # A source without the changes of this release would only give the
        # worker that is already installed, so it is not built at all.
        run([python, '-I', prepare, directory], directory, 60)
        source = os.path.join(directory, DIRECTORY)
        run([python, './configure.py'], source, 120)
        run(['make'], source, 900)
        # Temporary directories may forbid execution; test the copy that will be installed.
        descriptor, staged = tempfile.mkstemp(dir=os.path.dirname(worker), prefix='lswsgi.upgrade.')
        try:
            with os.fdopen(descriptor, 'wb') as output, open(os.path.join(source, 'lswsgi'), 'rb') as built:
                shutil.copyfileobj(built, output)
                os.fchmod(output.fileno(), 0o755)
                try:
                    installed = os.stat(worker)
                    os.fchown(output.fileno(), installed.st_uid, installed.st_gid)
                except FileNotFoundError:
                    pass
            if not starts(staged):
                raise RuntimeError('the rebuilt worker did not start')
            with open(staged, 'rb') as content:
                digest = hashlib.sha256(content.read()).hexdigest()
            os.replace(staged, worker)
        finally:
            try:
                os.unlink(staged)
            except FileNotFoundError:
                pass
    return {'state': 'rebuilt', 'sha256': digest}
