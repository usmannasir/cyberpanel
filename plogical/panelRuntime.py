"""Bring the panel's own runtime up to the release during an upgrade started from the panel.

A command-line upgrade installs the release's Python requirements and the
panel server (lscpd) in cyberpanel_upgrade.sh. An upgrade started from the
Version Management page runs only the Python upgrader, so a server upgraded
there kept the packages and the server binary it was installed with. An x86
server with glibc 2.25 or later installed before 20 Oct 2026, for instance,
still ran lscpd 0.3.1, which ends large phpMyAdmin exports early.

Both steps leave a server that is already up to date alone: they then change
nothing and need no network.
"""
import hashlib
import json
import os
import re
import subprocess
import tempfile
import time

ROOT = '/usr/local/CyberCP'
PYTHON = ROOT + '/bin/python'
SERVER = '/usr/local/lscp/bin/lscpd'
SYSTEMCTL = '/usr/bin/systemctl'

# Shared by the scripts below, which the panel's own interpreter runs on a
# requirements file. Python 3.6 (AlmaLinux 8) has no importlib.metadata.
COMMON = r'''
import json, os, re, sys

def key(name):
    return re.sub(r'[-_.]+', '-', name or '').lower()

def copies():
    # Every installed copy of every project, in the order an import finds them:
    # {key: [(version, site directory)]}. A metadata directory reached through two
    # sys.path entries is one copy: RHEL-family virtualenvs link lib64 to lib and
    # put both on sys.path (AlmaLinux 9, 3 Dec 2026).
    found, seen = {}, set()

    def once(metadata):
        if metadata is None:
            return True
        metadata = os.path.realpath(str(metadata))
        if metadata in seen:
            return False
        seen.add(metadata)
        return True

    try:
        from importlib.metadata import distributions
        for item in distributions():
            if once(getattr(item, '_path', None)):
                found.setdefault(key(item.metadata['Name']), []).append(
                    (item.version, os.path.realpath(str(item.locate_file('')))))
    except ImportError:
        import pkg_resources
        for entry in sys.path:
            for item in pkg_resources.find_distributions(entry):
                if once(getattr(getattr(item, '_provider', None), 'egg_info', None)):
                    found.setdefault(key(item.project_name), []).append(
                        (item.version, os.path.realpath(item.location)))
    return found

def several(entries):
    # More than one copy where the first one is: pip install --ignore-installed
    # leaves the old copy's metadata beside the new, and which one pip and this
    # check read first need not be the one whose files are there.
    return sum(1 for entry in entries if entry[1] == entries[0][1])

try:
    from packaging.markers import Marker
    from packaging.specifiers import SpecifierSet
except ImportError:
    Marker = SpecifierSet = None

PYTHON_VERSION = re.compile(r"\s*python_version\s*(<=|>=|==|!=|<|>)\s*[\x22']([0-9]+)\.([0-9]+)[\x22']\s*$")

def applies(marker):
    if Marker is not None:
        return Marker(marker).evaluate()
    # Without packaging only the python_version form the release files use
    # is read (requirments.txt pins Django by Python version).
    match = PYTHON_VERSION.match(marker)
    if not match:
        raise ValueError('unreadable marker: ' + marker)
    have, limit = sys.version_info[:2], (int(match.group(2)), int(match.group(3)))
    return {'<': have < limit, '<=': have <= limit, '>': have > limit,
            '>=': have >= limit, '==': have == limit, '!=': have != limit}[match.group(1)]

def requirements(path):
    # (line, project key, version specifier) for every line that applies to this
    # Python; a line that cannot be read comes with no key.
    with open(path, encoding='utf-8') as source:
        for raw in source:
            line = raw.split('#', 1)[0].strip()
            if not line or line.startswith('-'):
                continue
            requirement, _, marker = line.partition(';')
            match = re.match(r'([A-Za-z0-9][A-Za-z0-9._-]*)\s*(\[[^\]]*\])?\s*(.*)$', requirement.strip())
            try:
                if marker.strip() and not applies(marker.strip()):
                    continue
            except Exception:
                match = None
            if match:
                yield line, key(match.group(1)), match.group(3).strip()
            else:
                yield line, None, ''
'''

# Prints the lines of a requirements file the interpreter does not satisfy.
CHECK = COMMON + r'''
installed = copies()
unmet = []
for line, name, wanted in requirements(sys.argv[1]):
    entries = installed.get(name) if name else None
    try:
        if not entries or several(entries) > 1:
            met = False
        elif not wanted:
            met = True
        elif SpecifierSet is not None:
            met = SpecifierSet(wanted).contains(entries[0][0], prereleases=True)
        else:
            met = not wanted.startswith('==') or wanted[2:].strip() == entries[0][0]
    except Exception:
        met = False
    if not met:
        unmet.append(line)
print(json.dumps(unmet))
'''

# Prints the required projects that have more than one installed copy.
DUPLICATES = COMMON + r'''
installed = copies()
print(json.dumps([{'line': line, 'name': name, 'copies': several(installed[name])}
                  for line, name, wanted in requirements(sys.argv[1])
                  if name and installed.get(name) and several(installed[name]) > 1]))
'''

# Prints the Django the file pins for this interpreter and the one it imports.
DJANGO = COMMON + r'''
pin = next((wanted[2:].strip() for line, name, wanted in requirements(sys.argv[1])
            if name == 'django' and wanted.startswith('==')), None)
try:
    import django
    loaded = django.get_version()
except Exception as error:
    loaded = 'none (%s)' % error
print(json.dumps({'pin': pin, 'loaded': loaded}))
'''


def requirements_name(os_release='/etc/os-release'):
    """The requirements file cyberpanel_upgrade.sh installs on this system."""
    version = ''
    with open(os_release) as source:
        for line in source:
            if 'VERSION_ID' in line:
                version = line.split('=', 1)[-1].strip().replace('"', '')
                break
    # As Download_Requirement: the first two characters of VERSION_ID without dots.
    return 'requirments.txt' if version[:2].replace('.', '') in ('22', '24', '26', '9', '10') \
        else 'requirments-old.txt'


def clean_environment():
    # The panel service sets PYTHONHOME for its worker; these commands must not inherit it.
    environment = {name: value for name, value in os.environ.items()
                   if name not in ('PYTHONHOME', 'PYTHONPATH')}
    environment['PIP_DISABLE_PIP_VERSION_CHECK'] = '1'
    return environment


def ask(script, requirements, python=PYTHON, timeout=180):
    result = subprocess.run([python, '-I', '-c', script, requirements], env=clean_environment(),
                            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                            universal_newlines=True, timeout=timeout)
    if result.returncode:
        raise RuntimeError('the Python requirements of the release could not be checked: '
                           + result.stderr.strip()[-300:])
    try:
        return json.loads(result.stdout)
    except ValueError:
        raise RuntimeError('the Python requirements check gave an unexpected answer')


def unmet_requirements(requirements, python=PYTHON, timeout=180):
    unmet = ask(CHECK, requirements, python, timeout)
    if not isinstance(unmet, list) or not all(isinstance(line, str) for line in unmet):
        raise RuntimeError('the Python requirements check gave an unexpected answer')
    return unmet


def duplicate_copies(requirements, python=PYTHON):
    """Required projects with more than one installed copy: [{'line', 'name', 'copies'}]."""
    found = ask(DUPLICATES, requirements, python)
    if not isinstance(found, list) or not all(
            isinstance(entry, dict) and isinstance(entry.get('line'), str) and isinstance(entry.get('name'), str)
            and isinstance(entry.get('copies'), int) for entry in found):
        raise RuntimeError('the Python requirements check gave an unexpected answer')
    return found


def loaded_django(requirements, python=PYTHON):
    """{'pin': the Django the file pins for that interpreter, 'loaded': the one it imports}."""
    answer = ask(DJANGO, requirements, python)
    if not isinstance(answer, dict):
        raise RuntimeError('the Python requirements check gave an unexpected answer')
    return answer


def pip(run, python, arguments, purpose, timeout=3600):
    # pip's own output goes to the upgrade output, so the launcher sees it working.
    result = run([python, '-m', 'pip'] + arguments, env=clean_environment(),
                 stdin=subprocess.DEVNULL, timeout=timeout)
    if result.returncode:
        raise RuntimeError('pip ended with status %d while %s' % (result.returncode, purpose))


def missing_wheels(directory, lines):
    """The requirement lines with no wheel in directory: of that version for name==version,
    of that project for an unpinned line (mysqlclient, filelock<4), where pip wheel chose it."""
    def normal(text):
        return re.sub(r'[-_.]+', '-', text).lower()
    built = set()
    for name in os.listdir(directory):
        if name.endswith('.whl') and name.count('-') >= 4:
            project, version = name.split('-')[:2]
            built.add((normal(project), version.lower()))
    missing = []
    for line in lines:
        match = re.match(r'\s*([A-Za-z0-9][A-Za-z0-9._-]*)\s*(?:\[[^\]]*\])?\s*(==\s*([^\s;,*]+)\s*(?:;|$))?', line)
        if not match:
            missing.append(line)
        elif match.group(3):
            if (normal(match.group(1)), match.group(3).lower()) not in built:
                missing.append(line)
        elif normal(match.group(1)) not in {project for project, _ in built}:
            missing.append(line)
    return missing


def remove_duplicate_copies(requirements, python=PYTHON, log=print, run=subprocess.run):
    """Leave exactly one copy of each required project that has several.

    An upgrade that ran pip install --ignore-installed (cyberpanel_upgrade.sh
    did until this release) leaves the old copy's metadata and files beside
    the new. pip and the requirements check read whichever metadata comes
    first, which can name the pinned version while the files are another one.
    Wheels of the pinned distributions are prepared first, so a failed download
    or build changes nothing; then every copy is removed and the wheels are
    installed. pip wheel builds a wheel from a release published only as source
    (cloudflare 2.20.0), whose build needs setuptools from the package index; the
    offline install of a source release could not get it (u22, 3 Dec 2026).
    """
    found = duplicate_copies(requirements, python)
    if not found:
        return []
    names = [entry['name'] for entry in found]
    log('More than one copy is installed of: %s. Replacing them with the versions of this release.'
        % ', '.join(names))
    lines = [entry['line'] for entry in found]
    with tempfile.TemporaryDirectory(prefix='cyberpanel-requirements-') as downloads:
        pip(run, python, ['wheel', '--default-timeout=120', '--retries=3', '--no-deps',
                          '--wheel-dir', downloads] + lines, 'preparing wheels of ' + ', '.join(lines))
        # Nothing is removed unless every replacement is ready to install offline.
        missing = missing_wheels(downloads, lines)
        if missing:
            raise RuntimeError('no wheel was prepared for: ' + ', '.join(missing))
        for entry in found:
            for _ in range(entry['copies']):
                pip(run, python, ['uninstall', '--yes', entry['name']], 'removing ' + entry['name'])
        pip(run, python, ['install', '--no-index', '--find-links', downloads, '--no-deps',
                          '--force-reinstall'] + lines, 'installing ' + ', '.join(lines))
    left = duplicate_copies(requirements, python)
    if left:
        raise RuntimeError('more than one copy is still installed of: '
                           + ', '.join(entry['name'] for entry in left))
    return names


def require_pinned_django(requirements, python=PYTHON):
    """The panel's interpreter must import the Django the release pins for it.

    The same assertion as Validate_Python_Requirements in cyberpanel_upgrade.sh:
    an upgrade does not report success while the panel runs another Django.
    """
    answer = loaded_django(requirements, python)
    if answer.get('pin') and answer.get('loaded') != answer['pin']:
        raise RuntimeError("the panel's Python loads Django %s; this release requires Django %s"
                           % (answer.get('loaded'), answer['pin']))
    return answer


def install_requirements(root=ROOT, python=PYTHON, name=None, log=print, run=subprocess.run):
    """Install what the release requires and the panel's interpreter lacks; raise when pip fails.

    pip runs only when something is missing or at another version, so an
    upgrade whose requirements did not change does not depend on PyPI. Either
    way the panel's interpreter must import the pinned Django at the end.
    """
    requirements = os.path.join(root, name or requirements_name())
    if not os.path.isfile(requirements):
        raise RuntimeError('the release has no %s' % os.path.basename(requirements))
    missing = unmet_requirements(requirements, python)
    if not missing:
        django = require_pinned_django(requirements, python)
        return {'state': 'current', 'file': os.path.basename(requirements), 'django': django}
    log('Installing the Python requirements of this release that the panel lacks: ' + ', '.join(missing))
    replaced = remove_duplicate_copies(requirements, python, log, run)
    pip(run, python, ['install', '--default-timeout=120', '--retries=3', '-r', requirements],
        'installing ' + ', '.join(missing))
    django = require_pinned_django(requirements, python)
    # pip is the authority on what it installed: a line this check still reads
    # as unmet after pip succeeded is reported, not made an upgrade failure.
    return {'state': 'installed', 'file': os.path.basename(requirements), 'installed': missing,
            'replaced': replaced, 'django': django, 'unconfirmed': unmet_requirements(requirements, python)}


def requirements_summary(result):
    """The upgrade log line for what install_requirements returned."""
    text = 'Python requirements of this release (%s): %s' % (result['file'], result['state'])
    if result.get('replaced'):
        text += '; one copy left of: ' + ', '.join(result['replaced'])
    django = result.get('django') or {}
    if django.get('loaded'):
        text += "; the panel's Python loads Django " + django['loaded']
        if django.get('pin') == django['loaded']:
            text += ', the version this release pins'
    return text


def digest(path):
    with open(path, 'rb') as source:
        return hashlib.sha256(source.read()).hexdigest()


def restart_panel():
    subprocess.run([SYSTEMCTL, 'restart', 'lscpd'], check=True, timeout=90,
                   stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE)


def wait_for_panel(probe=None, timeout=90, clock=time.monotonic, sleep=time.sleep):
    """Wait until the panel returns its login page over its own certificate."""
    if probe is None:
        from plogical.softUpgrade import probe_panel as probe
    deadline = clock() + timeout
    while True:
        try:
            return probe()
        except Exception as error:
            if clock() >= deadline:
                raise RuntimeError('the panel did not answer: %s' % error)
        sleep(1)


def install_panel_server(selection, install, root=ROOT, server=SERVER,
                         restart=restart_panel, ready=wait_for_panel):
    """Run the panel on the release's server binary for this host, or raise.

    `install(source, destination)` copies an executable atomically. The
    panel is restarted at once: the launcher of every release since 3.0.9
    checks that the running panel is the installed executable. If the panel
    does not answer on the new binary, the previous one is put back.
    """
    source = os.path.join(root, selection)
    wanted = digest(source)
    try:
        current = digest(server)
    except FileNotFoundError:
        current = None
    if current == wanted:
        return {'state': 'current', 'binary': selection}
    previous = None
    if current is not None:
        previous = os.path.join(os.path.dirname(server), '.' + os.path.basename(server) + '.previous')
        install(server, previous)
    try:
        install(source, server)
        try:
            restart()
            ready()
        except Exception as error:
            if previous is None:
                raise RuntimeError('the panel did not start on %s: %s' % (selection, error))
            install(previous, server)
            try:
                restart()
                ready()
            except Exception as second:
                raise RuntimeError('the panel did not start on %s (%s), nor on the previous binary '
                                   'that was put back (%s)' % (selection, error, second))
            raise RuntimeError('the panel did not start on %s (%s); the previous binary was put back '
                               'and the panel runs on it' % (selection, error))
    finally:
        if previous is not None and os.path.exists(previous):
            os.unlink(previous)
    return {'state': 'replaced', 'binary': selection, 'sha256': wanted}


if __name__ == '__main__':
    # cyberpanel_upgrade.sh: python -I plogical/panelRuntime.py remove-duplicates REQUIREMENTS
    import sys
    if len(sys.argv) != 3 or sys.argv[1] != 'remove-duplicates':
        sys.exit('usage: panelRuntime.py remove-duplicates REQUIREMENTS')
    remove_duplicate_copies(sys.argv[2], python=sys.executable)
