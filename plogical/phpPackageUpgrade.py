"""Upgrade existing optional PHP packages without reinstalling removed branches."""
import os
import re
import shutil
import subprocess


_PACKAGE = re.compile(r'^lsphp[0-9]{2}(?:-[A-Za-z0-9+_.-]+)?$')


def installed_php_upgrade_plan(manager=None):
    """Exact installed-package transaction and the PHP branches it leaves as they are.

    Returns (command, kept): command is empty when there is nothing to upgrade; kept maps
    a branch (``lsphp80``) to its packages the administrator keeps from updates
    (``apt-mark hold``, or dnf ``exclude``/``excludepkgs``).
    """
    manager = manager or ('apt-get' if shutil.which('apt-get') else
                          'dnf' if shutil.which('dnf') else
                          'yum' if shutil.which('yum') else None)
    held = []
    if manager == 'apt-get':
        output = subprocess.check_output(
            ['dpkg-query', '-W', '-f=${Package}\t${db:Status-Status}\t${db:Status-Want}\n'],
            universal_newlines=True)
        packages = []
        for line in output.splitlines():
            fields = line.split('\t')
            if len(fields) == 3 and fields[1] == 'installed' and _PACKAGE.fullmatch(fields[0]):
                packages.append(fields[0])
                if fields[2] == 'hold':
                    held.append(fields[0])
        prefix = ['apt-get', '-y', '--no-remove', '--only-upgrade', 'install']
    elif manager in ('dnf', 'yum'):
        output = subprocess.check_output(['rpm', '-qa', '--qf', '%{NAME}\n'],
                                         universal_newlines=True)
        packages = [name for name in output.splitlines() if _PACKAGE.fullmatch(name)]
        prefix = [manager, '-y', 'update']
        if manager == 'dnf' and packages:
            held = _dnf_excluded(packages)
    else:
        raise RuntimeError('No supported package manager found for installed PHP updates.')
    # A leftover extension/development package must not pull a removed runtime
    # back in through a newly introduced package dependency.
    bases = {name for name in packages if re.fullmatch(r'lsphp[0-9]{2}', name)}
    # A held package of a branch keeps the whole branch as it is: apt-get refuses a
    # transaction that names a held package, and the branch's other packages can
    # depend on the exact version of the held one.
    kept = {}
    for name in sorted(set(held)):
        kept.setdefault(name.split('-', 1)[0], []).append(name)
    packages = sorted({name for name in packages
                       if name.split('-', 1)[0] in bases and name.split('-', 1)[0] not in kept})
    return (prefix + packages if packages else []), kept


def _dnf_excluded(installed):
    """Installed PHP packages that dnf's exclude/excludepkgs settings keep from every repository."""
    query = ['repoquery', '--available', '--qf', '%{name}', 'lsphp*']
    offered = set(subprocess.check_output(['dnf', '-q'] + query, universal_newlines=True).split())
    unfiltered = set(subprocess.check_output(['dnf', '-q', '--disableexcludes=all'] + query,
                                             universal_newlines=True).split())
    return sorted((unfiltered - offered) & set(installed))


def installed_php_upgrade_command(manager=None):
    """Build an exact installed-package transaction; do not expand branch globs."""
    return installed_php_upgrade_plan(manager)[0]


def upgrade_installed_php(log=None):
    command, kept = installed_php_upgrade_plan()
    for branch, names in sorted(kept.items()):
        if log:
            log('PHP %s left as it is: %s kept from updates on this server '
                '(package hold or dnf exclude).' % (branch, ', '.join(names)))
    if command:
        environment = os.environ.copy()
        environment['DEBIAN_FRONTEND'] = 'noninteractive'
        subprocess.run(command, check=True, env=environment)
    return command
