import json
import ast
import os
import os.path
import sys
import argparse
import pwd
import grp
import re

sys.path.append('/usr/local/CyberCP')
from cyberpanel_firewall_migration import CSF_UPGRADE_MESSAGE, requireCSFMigration, preserving_csf


# Reject direct command-line upgrades before loading database recovery code.
if __name__ == '__main__':
    requireCSFMigration()


os.environ.setdefault("DJANGO_SETTINGS_MODULE", "CyberCP.settings")
import shlex
import subprocess
import shutil
import time
import MySQLdb as mysql
import random
import secrets
import string
import tempfile
from cyberpanel_version import BUILD, VERSION
from lscpd_binary import select_lscpd_binary

from contextlib import contextmanager


def load_ols_security_assets():
    """Use the helper paired with this upgrader, before replacing installed code."""
    import importlib.util
    helper = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'olsSecurityAssets.py')
    spec = importlib.util.spec_from_file_location('cyberpanel_upgrade_ols_assets', helper)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    for name in ('SecurityAssetsTransaction', 'restore_security_assets',
                 'SECURITY_ASSETS_URL', 'SECURITY_ASSETS_SHA256'):
        if not hasattr(module, name):
            raise ImportError('Incomplete OLS security helper: ' + helper + ' (missing ' + name + ')')
    return module


class OLSUpgradeFailure(RuntimeError):
    """The current OLS state or bundle failed validation or installation."""


class DatabaseServerRefused(RuntimeError):
    """The Django this release installs would refuse the panel's database server."""


def release_django_database_needs(version_id, python_version):
    """The oldest database servers the Django of this release accepts, or None.

    requirments.txt, which serves the systems whose VERSION_ID starts with 22,
    24, 26, 9 or 10 (as in cyberpanel_upgrade.sh and plogical/panelRuntime.py),
    installs Django 5.2 on Python 3.10 and later. Django 5.2 refuses MariaDB
    before 10.5 and MySQL before 8.0.11 when it connects
    (django/db/backends/mysql/features.py). None: the panel keeps a Django that
    accepts the database server it already has.
    plogical/test_database_version_gate.py keeps this in step with requirments.txt.
    """
    if version_id[:2].replace('.', '') not in ('22', '24', '26', '9', '10'):
        return None
    if tuple(python_version[:2]) < (3, 10):
        return None
    return {'MariaDB': (10, 5), 'MySQL': (8, 0, 11)}


def database_server_refusal(server_version, needs):
    """Why to stop for a server whose SELECT VERSION() is server_version, or None."""
    found = re.match(r'\s*(\d+)\.(\d+)\.(\d+)', server_version or '')
    if not found:
        raise ValueError('unrecognised version %r' % (server_version or '')[:60])
    name = 'MariaDB' if 'mariadb' in server_version.lower() else 'MySQL'
    have = tuple(int(part) for part in found.groups())
    if have >= needs[name]:
        return None
    return ('Upgrade stopped before any change: this CyberPanel release moves the panel to Django 5.2, '
            'which needs MariaDB 10.5 or MySQL 8.0.11 or later. The panel database server runs %s %s. '
            'Upgrade the database server first, then run this upgrade again. The server keeps its '
            'current CyberPanel version.' % (name, '.'.join(str(part) for part in have)))


class OLSNewWebsiteFault(OLSUpgradeFailure):
    """The configuration check was refused only for websites that gained an error during this run.

    Every error line is confined to a website and the exit status is the one
    such errors account for; the websites just had no error when the run
    began. That stops the upgrade like any other refusal. OpenLiteSpeed
    itself runs with such errors and serves every other website, which is all
    the bundle transaction uses this for: it starts the previous bundle again
    after putting it back, instead of leaving every website down.
    """


@contextmanager
def ols_upgrade_lock(root='/usr/local/lsws'):
    """Serialize preflight and replacement with the standalone bundle installer."""
    import fcntl
    descriptor = os.open(os.path.join(root, '.ols-bundle-install.lock'),
                         os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
    try:
        try:
            fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as error:
            raise OLSUpgradeFailure('Another OpenLiteSpeed bundle transaction is in progress.') from error
        yield
    finally:
        os.close(descriptor)


# Where this script and the helpers staged beside it are. Before Python 3.9 a
# script started by a relative name has a relative __file__, so the folder is
# taken once, here, before the upgrade changes its working directory.
try:
    UPGRADE_SCRIPT_DIRECTORY = os.path.dirname(os.path.abspath(__file__))
except NameError:  # run from text, without a file name
    UPGRADE_SCRIPT_DIRECTORY = None


def load_ols_diagnostic_helper(filename):
    import importlib.util
    folder = globals().get('UPGRADE_SCRIPT_DIRECTORY') or os.path.dirname(os.path.abspath(__file__))
    path = os.path.join(folder, filename)
    spec = importlib.util.spec_from_file_location('upgrade_' + filename[:-3], path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def validate_ols_configuration(binary='/usr/local/lsws/bin/openlitespeed', split=None):
    """Validate the installed OpenLiteSpeed state or raise OLSUpgradeFailure.

    A vendor core beside a self-disabled CyberPanel module (a package update
    replaced only the core) is refused unless `split` allows it: True returns
    the baseline of a state the bundle transaction may repair, and a baseline
    accepts only that same state again, as the rollback target. The same holds
    for a vendor core whose configuration declares a CyberPanel module that was
    never installed (olsStockClassifier.stale_module_stanza).

    Errors that OpenLiteSpeed confines to one website do not refuse an
    upgrade: the server runs with them and they were there before it. The
    first validation of a run records which websites have them; after that an
    error in any other website was caused by the run and is refused.
    """
    try:
        lifecycle = load_ols_diagnostic_helper('olsServiceControl.py')
        validator = load_ols_diagnostic_helper('olsNativeValidation.py')
        try:
            lifecycle.OLSService(os.path.dirname(os.path.dirname(binary))).verify_stock_recovery_policy()
        except Exception:
            # A vendor core cannot enforce an existing recovery policy. The bundle
            # transaction requires its candidate to do so before changing anything.
            if split is None or validator.custom_core(binary):
                raise
        result = validator.validate(binary)
    except Exception as error:
        raise OLSUpgradeFailure('Cannot verify OpenLiteSpeed configuration: ' + str(error)) from error
    output = (result.stdout or '') + (result.stderr or '')
    known = getattr(validate_ols_configuration, 'site_errors', None)
    try:
        classifier = load_ols_diagnostic_helper('olsStockClassifier.py')
        blocking = classifier.blocking_errors(output, known)
        refused = bool(blocking) or classifier.status_refused(result.returncode, output)
        found = classifier.site_errors(output)
        # Refused only because websites that were clean when the run began have
        # errors now: nothing else is wrong, in the lines or in the status.
        websites_only = (known is not None and bool(blocking) and not classifier.blocking_errors(output)
                         and not classifier.status_refused(result.returncode, output))
    except Exception:
        # Without the classifier every error stops the upgrade.
        blocking = [line for line in output.splitlines() if any(
            level in line for level in ('[ERROR]', '[FATAL]', 'incompatible OpenLiteSpeed core ABI'))]
        refused = bool(blocking) or result.returncode not in (0, 1)
        found = {}
        websites_only = False

    def accepted(value):
        if known is None:
            validate_ols_configuration.site_errors = found
        return value

    if split is not None:
        baseline = stock = None
        if 'incompatible OpenLiteSpeed core ABI' in output:
            try:
                stock = load_ols_diagnostic_helper('olsStockClassifier.py')
                baseline = stock.split_state(binary, result.returncode, output,
                                             load_ols_diagnostic_helper('olsParserRecovery.py'))
            except Exception as error:
                if stock is not None and isinstance(error, getattr(stock, 'SplitStateRefused', ())):
                    raise OLSUpgradeFailure(str(error)) from error
                baseline = None  # A broken helper never waives the refusal below.
        elif 'Failed to load module [cyberpanel_ols]' in output:
            try:
                baseline = load_ols_diagnostic_helper('olsStockClassifier.py').stale_module_stanza(
                    binary, result.returncode, output)
            except Exception:
                baseline = None  # A broken helper never waives the refusal below.
        if baseline is not None and split in (True, baseline):
            return accepted(baseline)
        if split is not True:
            raise OLSUpgradeFailure('The vendor OpenLiteSpeed state recorded before the repair is no longer '
                                    'present; no further changes were made: ' + output)
    if refused:
        hint = ''
        try:
            parser = load_ols_diagnostic_helper('olsParserRecovery.py')
            if 'incompatible OpenLiteSpeed core ABI' in output:
                stock = load_ols_diagnostic_helper('olsStockClassifier.py')
                known = stock.stock_recovery_hint(binary, result.returncode, output, parser)
                mode = '--repair-stock-module'
            else:
                known = parser.recovery_hint(binary, result.returncode, output)
                mode = '--repair-webadmin-parser'
            if known:
                if mode == '--repair-stock-module':
                    wrapper = 'install-module-2.5.7-jammy-r1.sh'
                    checksum = 'ca12625c2b33cf9e70fb9c88c91e13fbe60ec77240f6ea8a5a48a8b27efb7481'
                else:
                    wrapper = 'install-module-2.5.7-r9.sh'
                    checksum = '45390adf477eff7cc0ff1a9d03c98f7fe88b45758708aa0243196e855e1699e9'
                hint = (' Download https://cyberpanel.net/%s and verify SHA256 %s. '
                        'Then run bash %s %s and retry the upgrade.') % (wrapper, checksum, wrapper, mode)
        except Exception:
            pass  # Diagnostic helpers must never waive the original failure.
        failure = OLSNewWebsiteFault if websites_only else OLSUpgradeFailure
        raise failure('OpenLiteSpeed configuration validation failed; resolve the errors before restarting: '
                      + ('\n'.join(blocking) or output)[-2000:] + hint)
    return accepted(None)


def remove_stale_module_stanza(baseline, binary='/usr/local/lsws/bin/openlitespeed'):
    """Remove the declaration of a CyberPanel module that this server never received.

    Only for a server that keeps the vendor core: an earlier CyberPanel version
    declared the module although no CyberPanel build was installed. The vendor
    core cannot load the missing file, so the running server does not use the
    declaration and nothing is reloaded. The block is the only change. The
    configuration test must then pass, or the previous file is put back.
    Returns the path of the copy of the previous file.
    """
    import stat
    import tempfile
    import time
    classifier = load_ols_diagnostic_helper('olsStockClassifier.py')
    validator = load_ols_diagnostic_helper('olsNativeValidation.py')
    config = os.path.join(os.path.dirname(os.path.dirname(binary)), 'conf', 'httpd_config.conf')
    try:
        result = validator.validate(binary)
    except Exception as error:
        raise OLSUpgradeFailure('Cannot verify OpenLiteSpeed configuration: ' + str(error)) from error
    output = (result.stdout or '') + (result.stderr or '')
    if classifier.stale_module_stanza(binary, result.returncode, output) != baseline:
        raise OLSUpgradeFailure('The OpenLiteSpeed configuration changed during the upgrade; the declaration '
                                'of the CyberPanel module was not removed:\n' + output[-2000:])
    with open(config, 'rb') as source:
        original = source.read()
    text = original.decode('utf-8')
    span = classifier.module_stanza(text)
    if span is None:
        raise OLSUpgradeFailure('The declaration of the CyberPanel module could not be located again; '
                                'nothing was changed.')
    updated = classifier.without_module_stanza(text, span).encode('utf-8')
    backup = '%s.cyberpanel-%s.before-module-removal' % (config, time.strftime('%Y%m%d-%H%M%S'))
    Upgrade.copyOLSBackup(config, backup)
    with open(backup, 'rb') as copy:
        if copy.read() != original:
            raise OLSUpgradeFailure('The copy of the OpenLiteSpeed configuration does not match; nothing was changed.')
    info = os.lstat(config)

    def replace(data):
        descriptor, temporary = tempfile.mkstemp(prefix='.httpd_config.', dir=os.path.dirname(config))
        try:
            with os.fdopen(descriptor, 'wb') as target:
                target.write(data)
                target.flush()
                os.fsync(target.fileno())
            os.chmod(temporary, stat.S_IMODE(info.st_mode))
            os.chown(temporary, info.st_uid, info.st_gid)
            os.replace(temporary, config)
        except BaseException:
            if os.path.lexists(temporary):
                os.remove(temporary)
            raise

    try:
        replace(updated)
        check = validator.validate(binary)
        after = (check.stdout or '') + (check.stderr or '')
        blocking = classifier.blocking_errors(after, classifier.site_errors(output))
        if blocking or classifier.status_refused(check.returncode, after):
            raise OLSUpgradeFailure('\n'.join(blocking) or ('exit status %s: %s' % (check.returncode, after[-2000:])))
    except Exception as error:
        if not isinstance(error, OLSUpgradeFailure):
            # The file was not replaced, or the test could not run.
            with open(config, 'rb') as current:
                if current.read() == original:
                    raise OLSUpgradeFailure('The declaration of the CyberPanel module was not removed: %s' % error) from error
        try:
            replace(original)
            with open(config, 'rb') as current:
                restored = current.read() == original
        except Exception:
            restored = False
        if not restored:
            raise OLSUpgradeFailure('Removing the declaration of the CyberPanel module failed and the previous '
                                    'configuration could not be put back; it is kept in %s: %s' % (backup, error)) from error
        raise OLSUpgradeFailure('Removing the declaration of the CyberPanel module failed validation; the previous '
                                'configuration was restored (copy: %s): %s' % (backup, error)) from error
    Upgrade.stdOut('Removed the declaration of the CyberPanel OpenLiteSpeed module, which this server does not '
                   'have; the previous configuration is kept in ' + backup, 0)
    return backup


def ols_site_error_notice():
    """Tell the administrator which websites had errors before the upgrade began."""
    known = getattr(validate_ols_configuration, 'site_errors', None)
    if not known or not isinstance(known, dict):
        return ''
    lines = [line for scope in sorted(known) for line in known[scope]]
    text = ['OpenLiteSpeed reports errors in the configuration of %d website(s). They were there before '
            'this upgrade and affect only those websites, so the upgrade continues:' % len(known)]
    text += ['  ' + line for line in lines[:40]]
    if len(lines) > 40:
        text.append('  ... and %d more; /usr/local/lsws/bin/openlitespeed -t lists all of them.' % (len(lines) - 40))
    if any('invalid path' in line and '/bin/lsphp' in line for line in lines):
        text.append('An invalid lsphp path means the PHP version chosen for that website is not installed. '
                    'Choose an installed version for it under Websites > List Websites > Manage.')
    if any("'{' and '}' do not match" in line or "parseline found" in line for line in lines):
        text.append("Braces that do not match mean that the named vhost.conf opens a block with '{' and never closes "
                    "it with '}', or closes one once too often. This upgrade does not change that file. Correct it "
                    'under Websites > List Websites > Manage > vHost Conf; /usr/local/lsws/bin/openlitespeed -t '
                    'no longer lists the file once it is right.')
    text.append('Correct these when convenient.')
    return '\n'.join(text)


OLS_BUNDLE_FAILED = 'Custom OLS bundle installation failed; upgrade stopped before further service changes.'
# The upgrade page of an installed panel keeps 900 characters of the error an
# upgrade ends with and cuts the middle out of a longer one. That page belongs
# to the release being replaced, so the error itself stays below its limit.
OLS_BUNDLE_FAILURE_LIMIT = 860


def shortened(text, limit):
    """`text` in at most `limit` characters: its beginning and its end, ' ... ' between them."""
    if len(text) <= limit:
        return text
    kept = max(limit - 5, 3)
    return text[:kept - kept // 3] + ' ... ' + text[len(text) - kept // 3:]


def ols_bundle_failure(said):
    """The error an upgrade ends with after the OpenLiteSpeed bundle step gave up.

    `said` is what that step wrote to the log. The error box of the upgrade
    page, the summary of an automatic update and the last lines in a terminal
    show this error and not the log, so it repeats the step's own words from
    its first error on: the reason, and what the step did about it (previous
    bundle restored, a rollback that needs attention). Each message gets the
    same share of the room; a longer one loses its middle, which is in the log.
    """
    said = [str(message) for message in said]
    first = next((index for index, message in enumerate(said) if message.startswith('ERROR: ')), None)
    parts = [] if first is None else [
        ' '.join((message[len('ERROR: '):] if message.startswith('ERROR: ') else message).split())
        for message in said[first:]]
    parts = [part for part in parts if part]
    if not parts:
        return OLS_BUNDLE_FAILED + ' Check the upgrade log and any rollback diagnostics.'
    if len(parts) > 6:
        parts = parts[:3] + ['...'] + parts[-2:]
    share = (OLS_BUNDLE_FAILURE_LIMIT - len(OLS_BUNDLE_FAILED)) // len(parts) - 2
    text = OLS_BUNDLE_FAILED
    for part in parts:
        text += (' ' if text.endswith(('.', ':', ';', '?', '!')) else '. ') + shortened(part, share)
    return text


def apply_ols_config_changes(changes):
    if not changes:
        return
    try:
        with ols_upgrade_lock():
            helper = load_ols_diagnostic_helper('olsServiceControl.py')
            service = helper.OLSService()
            service.verify_stock_recovery_policy()
            service.authorize_recovered_jammy_controller()
            helper.apply_config_changes(changes, validate_ols_configuration, service)
    except Exception as error:
        raise OLSUpgradeFailure('OpenLiteSpeed configuration migration failed: ' + str(error)) from error


def ols_service_running():
    """Whether OpenLiteSpeed is running, established the way the configuration migrations do.

    Only a query: it never ends anything. A live master beside an earlier
    generation that is still draining is running.
    """
    helper = load_ols_diagnostic_helper('olsServiceControl.py')
    try:
        return bool(helper.OLSService().settled_state(retire_previous=False))
    except helper.OLSPreviousGeneration:
        return True


def stagger_renewal_cron(data):
    """Move the stock weekly renewal slot, preserving customized schedules."""
    return re.sub(
        r'(?m)^0 0 \* \* 4 (?=/usr/local/CyberCP/bin/python /usr/local/CyberCP/plogical/renew\.py(?:[ \t]|$))',
        '45 4 * * 4 ', data)


def install_binary_atomically(source, destination):
    """Keep the installed executable if a release artifact cannot be copied."""
    if not os.path.isfile(source) or os.path.getsize(source) == 0:
        raise RuntimeError('Required executable is missing or empty: %s' % source)
    descriptor, temporary = tempfile.mkstemp(
        prefix='.' + os.path.basename(destination) + '.upgrade-',
        dir=os.path.dirname(destination))
    os.close(descriptor)
    try:
        shutil.copyfile(source, temporary)
        os.chmod(temporary, 0o755)
        os.replace(temporary, destination)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def _copy_path(source, destination):
    if os.path.lexists(destination):
        if os.path.isdir(destination) and not os.path.islink(destination):
            shutil.rmtree(destination)
        else:
            os.unlink(destination)
    os.makedirs(os.path.dirname(destination), exist_ok=True)
    if os.path.islink(source):
        os.symlink(os.readlink(source), destination)
    elif os.path.isdir(source):
        shutil.copytree(source, destination, symlinks=True)
    else:
        shutil.copy2(source, destination)
        # Private settings must remain readable by the panel service account.
        if os.geteuid() == 0:
            source_stat = os.stat(source)
            os.chown(destination, source_stat.st_uid, source_stat.st_gid)


def preserve_installation_state(current, staged, backed_up_files):
    """Copy only runtime components and explicitly backed-up private state.

    Some installs keep the venv in CyberCP itself; others use a separate
    /usr/local/CyberPanel venv (possibly reached through symlinks). Preserve
    links verbatim so neither the external runtime nor its targets are copied.
    """
    embedded_runtime = os.path.isfile(os.path.join(current, 'pyvenv.cfg')) or (
        os.path.isfile(os.path.join(current, 'bin', 'activate')) and
        any(os.path.lexists(os.path.join(current, 'bin', executable))
            for executable in ('python', 'python3', 'python2'))
    )
    if embedded_runtime:
        for name in ('bin', 'lib', 'lib64', 'include', 'share', 'pyvenv.cfg'):
            source = os.path.join(current, name)
            if os.path.lexists(source):
                _copy_path(source, os.path.join(staged, name))

    for original, backup in backed_up_files.items():
        relative = os.path.relpath(original, current)
        if relative == '..' or relative.startswith('..' + os.sep):
            continue  # External service configuration is not being replaced.
        if relative == os.path.join('CyberCP', 'settings.py'):
            continue  # Caller merges credentials into the new settings module.
        _copy_path(backup, os.path.join(staged, relative))


def restore_legacy_suspension_page(root, vhost_root):
    """Give websites that CyberPanel 3.0.7 or older suspended their page back.

    Those releases wrote websiteFunctions/suspension.html into the panel's
    directory the first time a website was suspended, and pointed the
    website's vhost.conf at it. The file is not part of the source; it is
    carried across with the other private state (backupCriticalFiles). An
    upgrade that did not do so left such a website answering 404 until it
    was suspended or restored again. Where the page is missing from the
    panel tree `root` and a website in vhost_root still names it, the tree's
    own default page (3.0.8 and later) is put there. Returns True when it
    did that.
    """
    page = os.path.join(root, 'websiteFunctions', 'suspension.html')
    default = os.path.join(root, 'websiteFunctions', 'suspension-default.html')
    if os.path.lexists(page) or not os.path.isfile(default):
        return False
    named = re.compile(r'^[ \t]*location[ \t]+/usr/local/CyberCP/websiteFunctions/'
                       r'suspension\.html[ \t]*$', re.M)
    try:
        names = sorted(os.listdir(vhost_root))
    except FileNotFoundError:
        return False
    for name in names:
        config = os.path.join(vhost_root, name, 'vhost.conf')
        if not os.path.isfile(config):
            continue
        with open(config, encoding='utf-8', errors='replace') as stream:
            if named.search(stream.read()):
                break
    else:
        return False
    shutil.copyfile(default, page)
    os.chmod(page, 0o644)
    return True


def _literal_cookie_hardening(source, label):
    """Read supported cookie flags without executing existing settings code."""
    names = {'SESSION_COOKIE_SECURE', 'CSRF_COOKIE_SECURE',
             'SESSION_COOKIE_HTTPONLY'}
    tree = ast.parse(source, filename=label)
    values = {}
    accepted_targets = set()
    for statement in tree.body:
        targets = statement.targets if isinstance(statement, ast.Assign) else (
            [statement.target] if isinstance(statement, ast.AnnAssign) else [])
        for target in targets:
            if not isinstance(target, ast.Name) or target.id not in names:
                continue
            value = statement.value
            # Before Python 3.8 (the panel's Python on AlmaLinux 8 is 3.6) True and
            # False are parsed as NameConstant, not Constant.
            if (len(targets) != 1 or target.id in values or
                    not isinstance(value, (ast.Constant, getattr(ast, 'NameConstant', ast.Constant))) or
                    type(value.value) is not bool):
                raise RuntimeError('Cannot safely preserve ' + target.id + ' in ' + label +
                                   ': use one top-level literal True or False assignment')
            values[target.id] = value
            accepted_targets.add(id(target))
    # Conditional, unpacked, augmented or nested assignments are ambiguous.
    # Reject rebinding by imports/function/class definitions as well.
    for node in ast.walk(tree):
        name = None
        if isinstance(node, ast.Name) and isinstance(node.ctx, (ast.Store, ast.Del)):
            if id(node) not in accepted_targets:
                name = node.id
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            name = node.name
        elif isinstance(node, ast.alias):
            name = node.asname or node.name.split('.')[0]
        if name in names:
            raise RuntimeError('Cannot safely preserve ' + name + ' in ' + label +
                               ': use one top-level literal True or False assignment')
    return values


def merge_cookie_hardening(previous_source, new_source):
    """Carry explicit True flags forward without copying old defaults or apps."""
    previous = _literal_cookie_hardening(previous_source, 'existing settings.py')
    current = _literal_cookie_hardening(new_source, 'new settings.py')
    # AST offsets are UTF-8 byte columns, including on non-ASCII source lines.
    encoded = new_source.encode('utf-8')
    lines = encoded.splitlines(keepends=True)
    edits = []
    additions = []
    for name, value in sorted(previous.items()):
        if value.value is not True:
            continue  # Never carry a local False over a stronger release default.
        if name not in current:
            additions.append(name + ' = True')
        elif current[name].value is False:
            node = current[name]
            start = sum(map(len, lines[:node.lineno - 1])) + node.col_offset
            # The node is the literal False; its end is not recorded before Python 3.8.
            end = start + len(b'False')
            assert encoded[start:end] == b'False', name
            edits.append((start, end))
    for start, end in sorted(set(edits), reverse=True):
        encoded = encoded[:start] + b'True' + encoded[end:]
    merged = encoded.decode('utf-8')
    if additions:
        merged += '\n# Explicit cookie hardening preserved from the previous installation.\n'
        merged += '\n'.join(additions) + '\n'
    return merged


def _literal_installed_apps(path):
    """Read app names without importing a settings module or plugin code."""
    with open(path) as source:
        tree = ast.parse(source.read(), filename=path)
    apps = None
    for node in tree.body:
        if isinstance(node, ast.Assign) and any(
                isinstance(target, ast.Name) and target.id == 'INSTALLED_APPS'
                for target in node.targets):
            apps = ast.literal_eval(node.value)
        elif isinstance(node, ast.AugAssign) and isinstance(node.target, ast.Name) and (
                node.target.id == 'INSTALLED_APPS') and isinstance(node.op, ast.Add):
            apps = apps + ast.literal_eval(node.value)
    if isinstance(apps, (list, tuple)) and all(isinstance(app, str) for app in apps):
        return apps
    raise RuntimeError('Cannot safely read INSTALLED_APPS in ' + path)


def preserve_installed_plugins(current, staged, registry='/home/cyberpanel/plugins'):
    """Carry registered local plugins into staging without running install hooks.

    Only pluginInstaller's explicit registry and existing activation entries are
    carried forward. Never merge the old core settings or overwrite release code.
    Missing or conflicting plugin files stop the source swap for review.
    """
    if not os.path.lexists(registry):
        return []
    if os.path.islink(registry) or not os.path.isdir(registry):
        raise RuntimeError('Plugin registry must be a directory: ' + registry)
    plugins = sorted(os.listdir(registry))
    if not plugins:
        return []
    settings_relative = os.path.join('CyberCP', 'settings.py')
    old_apps = _literal_installed_apps(os.path.join(current, settings_relative))
    new_apps = _literal_installed_apps(os.path.join(staged, settings_relative))
    with open(os.path.join(current, 'CyberCP', 'urls.py')) as source:
        old_urls = source.read().splitlines()
    enabled_apps, enabled_routes = [], []
    for plugin in plugins:
        marker = os.path.join(registry, plugin)
        if not re.fullmatch(r'[A-Za-z_][A-Za-z0-9_]*', plugin) or (
                os.path.islink(marker) or not os.path.isfile(marker)):
            raise RuntimeError('Invalid plugin registry entry: ' + plugin)
        source = os.path.join(current, plugin)
        destination = os.path.join(staged, plugin)
        if os.path.islink(source) or not os.path.isdir(source):
            raise RuntimeError('Registered plugin files missing or linked: ' + plugin +
                               '. Restore the plugin from a trusted backup before upgrading.')
        if os.path.lexists(destination):
            raise RuntimeError('Registered plugin conflicts with release source: ' + plugin)
        _copy_path(source, destination)
        if plugin == 'configservercsf' and preserving_csf():
            # copytree preserves modes but does not preserve ownership.
            for directory, names, files in os.walk(source, followlinks=False):
                for original in [directory] + [os.path.join(directory, name) for name in names + files]:
                    copied = os.path.join(destination, os.path.relpath(original, source))
                    info = os.lstat(original)
                    os.chown(copied, info.st_uid, info.st_gid, follow_symlinks=False)
        if plugin in old_apps and plugin not in new_apps:
            enabled_apps.append(plugin)
        # These are the current and legacy routes written by pluginInstaller.
        escaped = re.escape(plugin)
        route = re.compile(
            r'^\s*(?:path|url)\(\s*r?([\'\"])\^?%s/(?:\$)?\1\s*,\s*'
            r'include\(\s*([\'\"])%s\.urls\2\s*\)\s*\)\s*,?\s*$'
            % (escaped, escaped))
        if any(route.match(line) for line in old_urls):
            enabled_routes.append(plugin)
        elif any(plugin + '.urls' in line for line in old_urls):
            raise RuntimeError('Custom plugin route needs review before upgrade: ' + plugin)
    if enabled_apps:
        additions = tuple(enabled_apps) if isinstance(new_apps, tuple) else enabled_apps
        with open(os.path.join(staged, settings_relative), 'a') as output:
            output.write('\n# Preserve registered plugin applications during upgrades.\n'
                         'INSTALLED_APPS += ' + repr(additions) + '\n')
    if enabled_routes:
        with open(os.path.join(staged, 'CyberCP', 'urls.py'), 'a') as output:
            output.write('\n# Preserve registered plugin routes during upgrades.\n'
                         'urlpatterns += [\n')
            for plugin in enabled_routes:
                output.write('    path(%r, include(%r)),\n' % (plugin + '/', plugin + '.urls'))
            output.write(']\n')
    return plugins


def protect_private_files(staged, panel_uid, panel_gid):
    """Apply service-readable secret permissions before the panel uses them."""
    for relative, uid, gid, mode in (
        ('CyberCP/settings.py', 0, panel_gid, 0o640),
        ('.env', 0, panel_gid, 0o640),
        ('secret_key', 0, panel_gid, 0o640),
        ('.env.backup', 0, 0, 0o600),
        ('terminal_jwt_secret', panel_uid, panel_gid, 0o600),
    ):
        path = os.path.join(staged, relative)
        if os.path.exists(path):
            os.chown(path, uid, gid)
            os.chmod(path, mode)


@contextmanager
def activate_source(current, staged):
    """Activate a prepared tree, retaining the entire old tree for rollback.

    All copies happen before this step. Both paths must be on the same volume;
    a failed rename or post-activation preparation restores the original tree.
    """
    if os.path.islink(current) or not os.path.isdir(current):
        raise RuntimeError('Expected an existing CyberPanel installation directory')
    previous_parent = tempfile.mkdtemp(prefix='.cyberpanel-previous-',
                                      dir=os.path.dirname(current))
    previous = os.path.join(previous_parent, 'CyberCP')
    moved_old = False
    activated = False
    try:
        os.rename(current, previous)
        moved_old = True
        os.rename(staged, current)
        activated = True
        yield previous
    except BaseException:
        # The caller may be collecting static files inside the new tree.
        os.chdir(os.path.dirname(current))
        if activated:
            os.rename(current, staged)
        if moved_old:
            os.rename(previous, current)
        os.rmdir(previous_parent)
        raise


def prune_previous_installations(current, keep):
    """Remove superseded source rollback trees after a successful upgrade.

    ``activate_source`` keeps the installation it replaced so an administrator
    has one known-good source tree available for rollback.  Older successful
    upgrades used to leave every ``.cyberpanel-previous-*`` directory behind,
    allowing full copies of CyberCP to accumulate without bound.

    Only directories created beside ``current`` with the expected layout are
    eligible.  The rollback tree from the current upgrade, symlinks and
    unrelated paths are always preserved.  Cleanup errors are returned to the
    caller so they can be logged without turning a completed upgrade into a
    failure.
    """
    parent = os.path.dirname(os.path.abspath(current))
    keep_parent = os.path.abspath(os.path.dirname(keep))
    removed = []
    failures = []

    try:
        entries = os.listdir(parent)
    except OSError as error:
        return removed, [(parent, str(error))]

    for name in entries:
        if not name.startswith('.cyberpanel-previous-'):
            continue
        candidate = os.path.abspath(os.path.join(parent, name))
        if candidate == keep_parent or os.path.islink(candidate):
            continue
        previous_tree = os.path.join(candidate, 'CyberCP')
        if not os.path.isdir(previous_tree) or os.path.islink(previous_tree):
            continue
        try:
            shutil.rmtree(candidate)
            removed.append(candidate)
        except OSError as error:
            failures.append((candidate, str(error)))

    return removed, failures


def update_all_config_files_with_password(new_password):
    """
    Update all configuration files that use the cyberpanel database password.
    This includes FTP, PowerDNS, Postfix, Dovecot configurations.
    """
    config_updates = [
        # Django settings
        {
            'path': '/usr/local/CyberCP/CyberCP/settings.py',
            'updates': [
                (r"('cyberpanel'[^}]+?'PASSWORD':\s*')[^']+'", r"\1%s'" % new_password)
            ]
        },
        # FTP configurations
        {
            'path': '/etc/pure-ftpd/pureftpd-mysql.conf',
            'updates': [
                (r'^MYSQLPassword\s+.*$', 'MYSQLPassword %s' % new_password)
            ]
        },
        {
            'path': '/etc/pure-ftpd/db/mysql.conf',  # Ubuntu specific
            'updates': [
                (r'^MYSQLPassword\s+.*$', 'MYSQLPassword %s' % new_password)
            ]
        },
        # PowerDNS configurations
        {
            'path': '/etc/pdns/pdns.conf',  # CentOS/RHEL
            'updates': [
                (r'^gmysql-password=.*$', 'gmysql-password=%s' % new_password)
            ]
        },
        {
            'path': '/etc/powerdns/pdns.conf',  # Ubuntu/Debian
            'updates': [
                (r'^gmysql-password=.*$', 'gmysql-password=%s' % new_password)
            ]
        },
        # Postfix MySQL configurations
        {
            'path': '/etc/postfix/mysql-virtual_domains.cf',
            'updates': [
                (r'^password\s*=.*$', 'password = %s' % new_password)
            ]
        },
        {
            'path': '/etc/postfix/mysql-virtual_forwardings.cf',
            'updates': [
                (r'^password\s*=.*$', 'password = %s' % new_password)
            ]
        },
        {
            'path': '/etc/postfix/mysql-virtual_mailboxes.cf',
            'updates': [
                (r'^password\s*=.*$', 'password = %s' % new_password)
            ]
        },
        {
            'path': '/etc/postfix/mysql-virtual_email2email.cf',
            'updates': [
                (r'^password\s*=.*$', 'password = %s' % new_password)
            ]
        },
        # Dovecot MySQL configuration
        {
            'path': '/etc/dovecot/dovecot-sql.conf.ext',
            'updates': [
                (r'^connect\s*=.*$', lambda m: update_dovecot_connect_string(m.group(0), new_password))
            ]
        }
    ]
    
    for config in config_updates:
        if not os.path.exists(config['path']):
            continue
            
        try:
            with open(config['path'], 'r') as f:
                content = f.read()
            
            original_content = content
            for pattern, replacement in config['updates']:
                if callable(replacement):
                    # For complex replacements like dovecot connect string
                    content = re.sub(pattern, replacement, content, flags=re.MULTILINE)
                else:
                    content = re.sub(pattern, replacement, content, flags=re.MULTILINE)
            
            if content != original_content:
                with open(config['path'], 'w') as f:
                    f.write(content)
                print("[RECOVERY] Updated password in: %s" % config['path'])
        except Exception as e:
            print("[RECOVERY] Warning: Could not update %s: %s" % (config['path'], str(e)))

def update_dovecot_connect_string(connect_line, new_password):
    """
    Update the password in dovecot's connect string.
    Format: connect = host=localhost dbname=cyberpanel user=cyberpanel password=oldpass
    """
    # Replace the password part in the connect string
    updated = re.sub(r'password=\S+', 'password=%s' % new_password, connect_line)
    return updated

def restart_affected_services():
    """
    Restart services that use the cyberpanel database password.
    """
    services_to_restart = [
        'pure-ftpd',      # FTP service
        'postfix',        # Mail transfer agent
        'dovecot',        # IMAP/POP3 server
        'pdns',           # PowerDNS (CentOS/RHEL)
        'powerdns',       # PowerDNS (Ubuntu/Debian)
    ]
    
    for service in services_to_restart:
        try:
            # Try systemctl first (systemd)
            result = subprocess.run(['systemctl', 'restart', service], 
                                  stdout=subprocess.PIPE, stderr=subprocess.PIPE, universal_newlines=True)
            if result.returncode == 0:
                print("[RECOVERY] Restarted service: %s" % service)
            elif 'Unit' in result.stderr and 'not found' in result.stderr:
                # Service doesn't exist, skip
                pass
            else:
                # Try service command (older systems)
                result = subprocess.run(['service', service, 'restart'],
                                      stdout=subprocess.PIPE, stderr=subprocess.PIPE, universal_newlines=True)
                if result.returncode == 0:
                    print("[RECOVERY] Restarted service: %s" % service)
        except Exception as e:
            print("[RECOVERY] Warning: Could not restart %s: %s" % (service, str(e)))

# Try to import settings, but handle case where CyberCP directory is damaged
try:
    from CyberCP import settings
except ImportError:
    print("WARNING: Cannot import CyberCP settings. Attempting recovery...")
    
    def recover_database_credentials():
        """Attempt to recover or reset database credentials"""
        
        # First, ensure we have root MySQL password
        if not os.path.exists('/etc/cyberpanel/mysqlPassword'):
            print("FATAL: Cannot find MySQL root password file at /etc/cyberpanel/mysqlPassword")
            print("Manual intervention required.")
            sys.exit(1)
        
        root_password = open('/etc/cyberpanel/mysqlPassword', 'r').read().strip()
        # Remote configuration must never enter the local-account recovery path.
        # Keep its identities/grants untouched and require restoration of settings.
        if root_password.lstrip().startswith(('{', '[')):
            raise RuntimeError('Remote MySQL settings could not be loaded. Restore CyberCP/settings.py and .env before upgrading; no database accounts were changed.')
        cyberpanel_password = None
        
        # Try to read existing settings.py to get cyberpanel password
        settings_path = '/usr/local/CyberCP/CyberCP/settings.py'
        if os.path.exists(settings_path):
            try:
                with open(settings_path, 'r') as f:
                    settings_content = f.read()
                
                import re
                # Extract cyberpanel database password
                db_pattern = r"'default':[^}]*'USER':\s*'cyberpanel'[^}]*'PASSWORD':\s*'([^']+)'"
                match = re.search(db_pattern, settings_content, re.DOTALL)
                
                if match:
                    cyberpanel_password = match.group(1)
                    print("Found existing cyberpanel password in settings.py")
                    
                    # Test if this password actually works
                    try:
                        test_conn = mysql.connect(host='localhost', user='cyberpanel', 
                                                passwd=cyberpanel_password, db='cyberpanel')
                        test_conn.close()
                        print("Verified cyberpanel database credentials are valid")
                    except:
                        print("Found password in settings.py but it doesn't work, will reset")
                        cyberpanel_password = None
            except Exception as e:
                print("Could not extract password from settings.py: %s" % str(e))
        
        # If we couldn't get a working password, we need to reset it
        if cyberpanel_password is None:
            print("Resetting cyberpanel database user password...")
            
            # Check if we're on Ubuntu or CentOS
            # On Ubuntu, cyberpanel uses root password; on CentOS, it uses a separate password
            if os.path.exists('/etc/lsb-release'):
                # Ubuntu - use root password
                cyberpanel_password = root_password
                reset_to_root = True
            else:
                # CentOS/others - generate new password
                chars = string.ascii_letters + string.digits
                cyberpanel_password = ''.join(secrets.choice(chars) for _ in range(14))
                reset_to_root = False
            
            try:
                # Connect as root and reset cyberpanel user
                conn = mysql.connect(host='localhost', user='root', passwd=root_password)
                cursor = conn.cursor()
                
                # Check if cyberpanel database exists
                cursor.execute("SHOW DATABASES LIKE 'cyberpanel'")
                if not cursor.fetchone():
                    print("Creating cyberpanel database...")
                    cursor.execute("CREATE DATABASE IF NOT EXISTS cyberpanel")
                
                # Reset cyberpanel user - drop and recreate to ensure clean state
                cursor.execute("DROP USER IF EXISTS 'cyberpanel'@'localhost'")
                cursor.execute("CREATE USER 'cyberpanel'@'localhost' IDENTIFIED BY '%s'" % cyberpanel_password)
                cursor.execute("GRANT ALL PRIVILEGES ON cyberpanel.* TO 'cyberpanel'@'localhost'")
                cursor.execute("FLUSH PRIVILEGES")
                
                conn.close()
                
                if reset_to_root:
                    print("Reset cyberpanel user password to match root password (Ubuntu style)")
                else:
                    print("Reset cyberpanel user with new generated password (CentOS style)")
                
                # Update all configuration files with the new password
                print("Updating all service configuration files with new password...")
                update_all_config_files_with_password(cyberpanel_password)
                
                # Restart affected services to pick up new configuration
                print("Restarting affected services...")
                restart_affected_services()
                
                # Save the password to a temporary file for the upgrade process
                temp_pass_file = '/tmp/cyberpanel_recovered_password'
                with open(temp_pass_file, 'w') as f:
                    f.write(cyberpanel_password)
                os.chmod(temp_pass_file, 0o600)
                print("Saved recovered password to temporary file")
                
            except Exception as e:
                print("Failed to reset cyberpanel database user: %s" % str(e))
                print("Manual intervention required. Please run:")
                print("  mysql -u root -p")
                print("  CREATE DATABASE IF NOT EXISTS cyberpanel;")
                print("  GRANT ALL PRIVILEGES ON cyberpanel.* TO 'cyberpanel'@'localhost' IDENTIFIED BY 'your_password';")
                print("  FLUSH PRIVILEGES;")
                sys.exit(1)
        
        return cyberpanel_password, root_password
    
    # Perform recovery
    cyberpanel_password, root_password = recover_database_credentials()
    
    # Create a minimal settings object for recovery
    class MinimalSettings:
        DATABASES = {
            'default': {
                'NAME': 'cyberpanel',
                'USER': 'cyberpanel',
                'PASSWORD': cyberpanel_password,
                'HOST': 'localhost',
                'PORT': '3306'
            },
            'rootdb': {
                'NAME': 'mysql',
                'USER': 'root',
                'PASSWORD': root_password,
                'HOST': 'localhost',
                'PORT': '3306'
            }
        }
    
    settings = MinimalSettings()
    print("Recovery complete. Continuing with upgrade...")

CENTOS7 = 0
CENTOS8 = 1
Ubuntu18 = 2
Ubuntu20 = 3
CloudLinux7 = 4
CloudLinux8 = 5
openEuler20 = 6
openEuler22 = 7
Ubuntu22 = 8
Ubuntu24 = 9
Ubuntu26 = 10


class Upgrade:
    logPath = "/usr/local/lscp/logs/upgradeLog"
    cdn = 'cdn.cyberpanel.sh'
    installedOutput = ''
    CentOSPath = '/etc/redhat-release'
    UbuntuPath = '/etc/lsb-release'
    openEulerPath = '/etc/openEuler-release'
    FromCloud = 0
    LogPathNew = '/home/cyberpanel/upgrade_logs'
    SoftUpgrade = 0
    # Steps of this run that did not complete although the upgrade went on.
    Incomplete = []
    # What the OpenLiteSpeed bundle step writes while it runs, for the error the upgrade
    # ends with when that step gives up (see ols_bundle_failure). None at any other time:
    # messages of other steps are not kept.
    Said = None

    AdminACL = '{"adminStatus":1, "versionManagement": 1, "createNewUser": 1, "listUsers": 1, "deleteUser":1 , "resellerCenter": 1, ' \
               '"changeUserACL": 1, "createWebsite": 1, "modifyWebsite": 1, "suspendWebsite": 1, "deleteWebsite": 1, ' \
               '"createPackage": 1, "listPackages": 1, "deletePackage": 1, "modifyPackage": 1, "createDatabase": 1, "deleteDatabase": 1, ' \
               '"listDatabases": 1, "createNameServer": 1, "createDNSZone": 1, "deleteZone": 1, "addDeleteRecords": 1, ' \
               '"createEmail": 1, "listEmails": 1, "deleteEmail": 1, "emailForwarding": 1, "changeEmailPassword": 1, ' \
               '"dkimManager": 1, "createFTPAccount": 1, "deleteFTPAccount": 1, "listFTPAccounts": 1, "createBackup": 1,' \
               ' "restoreBackup": 1, "addDeleteDestinations": 1, "scheduleBackups": 1, "remoteBackups": 1, "googleDriveBackups": 1, "manageSSL": 1, ' \
               '"hostnameSSL": 1, "mailServerSSL": 1 }'

    ResellerACL = '{"adminStatus":0, "versionManagement": 1, "createNewUser": 1, "listUsers": 1, "deleteUser": 1 , "resellerCenter": 1, ' \
                  '"changeUserACL": 0, "createWebsite": 1, "modifyWebsite": 1, "suspendWebsite": 1, "deleteWebsite": 1, ' \
                  '"createPackage": 1, "listPackages": 1, "deletePackage": 1, "modifyPackage": 1, "createDatabase": 1, "deleteDatabase": 1, ' \
                  '"listDatabases": 1, "createNameServer": 1, "createDNSZone": 1, "deleteZone": 1, "addDeleteRecords": 1, ' \
                  '"createEmail": 1, "listEmails": 1, "deleteEmail": 1, "emailForwarding": 1, "changeEmailPassword": 1, ' \
                  '"dkimManager": 1, "createFTPAccount": 1, "deleteFTPAccount": 1, "listFTPAccounts": 1, "createBackup": 1,' \
                  ' "restoreBackup": 1, "addDeleteDestinations": 0, "scheduleBackups": 0, "remoteBackups": 0, "googleDriveBackups": 1, "manageSSL": 1, ' \
                  '"hostnameSSL": 0, "mailServerSSL": 0 }'

    UserACL = '{"adminStatus":0, "versionManagement": 1, "createNewUser": 0, "listUsers": 0, "deleteUser": 0 , "resellerCenter": 0, ' \
              '"changeUserACL": 0, "createWebsite": 0, "modifyWebsite": 0, "suspendWebsite": 0, "deleteWebsite": 0, ' \
              '"createPackage": 0, "listPackages": 0, "deletePackage": 0, "modifyPackage": 0, "createDatabase": 1, "deleteDatabase": 1, ' \
              '"listDatabases": 1, "createNameServer": 0, "createDNSZone": 1, "deleteZone": 1, "addDeleteRecords": 1, ' \
              '"createEmail": 1, "listEmails": 1, "deleteEmail": 1, "emailForwarding": 1, "changeEmailPassword": 1, ' \
              '"dkimManager": 1, "createFTPAccount": 1, "deleteFTPAccount": 1, "listFTPAccounts": 1, "createBackup": 1,' \
              ' "restoreBackup": 0, "addDeleteDestinations": 0, "scheduleBackups": 0, "remoteBackups": 0, "googleDriveBackups": 1, "manageSSL": 1, ' \
              '"hostnameSSL": 0, "mailServerSSL": 0 }'

    @staticmethod
    def FetchCloudLinuxAlmaVersionVersion():
        if os.path.exists('/etc/os-release'):
            data = open('/etc/os-release', 'r').read()
            if (data.find('CloudLinux') > -1 or data.find('cloudlinux') > -1) and (
                    data.find('8.9') > -1 or data.find('Anatoly Levchenko') > -1 or data.find('VERSION="8.') > -1):
                return 'cl-89'
            elif (data.find('CloudLinux') > -1 or data.find('cloudlinux') > -1) and (
                    data.find('8.8') > -1 or data.find('Anatoly Filipchenko') > -1):
                return 'cl-88'
            elif (data.find('CloudLinux') > -1 or data.find('cloudlinux') > -1) and (
                    data.find('9.4') > -1 or data.find('VERSION="9.') > -1):
                return 'cl-88'
            elif (data.find('AlmaLinux') > -1 or data.find('almalinux') > -1) and (
                    data.find('8.9') > -1 or data.find('Midnight Oncilla') > -1 or data.find('VERSION="8.') > -1):
                return 'al-88'
            elif (data.find('AlmaLinux') > -1 or data.find('almalinux') > -1) and (
                    data.find('8.7') > -1 or data.find('Stone Smilodon') > -1):
                return 'al-87'
            elif (data.find('AlmaLinux') > -1 or data.find('almalinux') > -1) and (
                    data.find('9.4') > -1 or data.find('9.3') > -1 or data.find('Shamrock Pampas') > -1 or data.find(
                    'Seafoam Ocelot') > -1 or data.find('VERSION="9.') > -1):
                return 'al-93'
        return None

    @staticmethod
    def decideCentosVersion():

        if open(Upgrade.CentOSPath, 'r').read().find('CentOS Linux release 8') > -1:
            return CENTOS8
        else:
            return CENTOS7

    @staticmethod
    def FindOperatingSytem():

        if os.path.exists(Upgrade.CentOSPath):
            result = open(Upgrade.CentOSPath, 'r').read()

            if result.find('CentOS Linux release 8') > -1 or result.find('CloudLinux release 8') > -1:
                return CENTOS8
            else:
                return CENTOS7

        elif os.path.exists(Upgrade.openEulerPath):
            result = open(Upgrade.openEulerPath, 'r').read()

            if result.find('20.03') > -1:
                return openEuler20
            elif result.find('22.03') > -1:
                return openEuler22

        else:
            result = open(Upgrade.UbuntuPath, 'r').read()

            if result.find('20.04') > -1:
                return Ubuntu20
            elif result.find('22.04') > -1:
                return Ubuntu22
            elif result.find('24.04') > -1:
                return Ubuntu24
            elif result.find('26.04') > -1:
                return Ubuntu26
            else:
                return Ubuntu18

    @staticmethod
    def stdOut(message, do_exit=0):
        if Upgrade.Said is not None:
            Upgrade.Said.append(message)
        print("\n\n")
        print(("[" + time.strftime(
            "%m.%d.%Y_%H-%M-%S") + "] #########################################################################\n"))
        print(("[" + time.strftime("%m.%d.%Y_%H-%M-%S") + "] " + message + "\n"))
        print(("[" + time.strftime(
            "%m.%d.%Y_%H-%M-%S") + "] #########################################################################\n"))

        WriteToFile = open(Upgrade.LogPathNew, 'a')
        WriteToFile.write(("[" + time.strftime(
            "%m.%d.%Y_%H-%M-%S") + "] #########################################################################\n"))
        WriteToFile.write(("[" + time.strftime("%m.%d.%Y_%H-%M-%S") + "] " + message + "\n"))
        WriteToFile.write(("[" + time.strftime(
            "%m.%d.%Y_%H-%M-%S") + "] #########################################################################\n"))
        WriteToFile.close()

        if do_exit:

            # The log is kept: after a failure it is what the upgrade page shows.

            if Upgrade.FromCloud == 0:
                os._exit(1)

    @staticmethod
    def warn(message):
        """A step that did not complete; the upgrade goes on and names it when it ends."""
        Upgrade.Incomplete.append(message)
        Upgrade.stdOut('WARNING: ' + message, 0)

    @staticmethod
    def reportIncomplete():
        """Name the steps that did not complete, at the end of the log and for the launcher.

        Without this the upgrade page and the automatic update report a plain
        success. A launcher that wants the list names a file in
        CYBERPANEL_UPGRADE_REPORT; with an older launcher it is in the log only.
        """
        if Upgrade.Incomplete:
            Upgrade.stdOut('The upgrade finished, but %d step(s) did not complete:\n- %s'
                           % (len(Upgrade.Incomplete), '\n- '.join(Upgrade.Incomplete)), 0)
        else:
            Upgrade.stdOut('The upgrade finished and every step completed.', 0)
        report = os.environ.get('CYBERPANEL_UPGRADE_REPORT')
        if report:
            descriptor = os.open(report, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
            with os.fdopen(descriptor, 'w') as output:
                json.dump({'incomplete': Upgrade.Incomplete}, output)

    @staticmethod
    def executioner(command, component, do_exit=0, shell=False, detach_output=False):
        try:
            count = 0
            while True:
                if detach_output:
                    # Service launchers can leave stdout open in daemon children.
                    # A regular file retains startup diagnostics without allowing
                    # those children to hold the upgrade's tee pipe open forever.
                    with tempfile.TemporaryFile() as output:
                        arguments = command if shell else shlex.split(command)
                        res = subprocess.call(arguments, stdout=output,
                                              stderr=subprocess.STDOUT, shell=shell)
                        output.seek(0)
                        sys.stdout.write(output.read().decode('utf-8', errors='replace'))
                        sys.stdout.flush()
                elif shell == False:
                    res = subprocess.call(shlex.split(command), stderr=subprocess.STDOUT)
                else:
                    res = subprocess.call(command, stderr=subprocess.STDOUT, shell=True)
                if res != 0:
                    count = count + 1
                    Upgrade.stdOut(component + ' failed, trying again, try number: ' + str(count), 0)
                    if count == 3:
                        Upgrade.stdOut(component + ' failed.', do_exit)
                        return False
                else:
                    Upgrade.stdOut(component + ' successful.', 0)
                    break
            return True
        except:
            return False
    
    @staticmethod
    def executioner_silent(command, component, do_exit=0, shell=False):
        """Silent version of executioner that suppresses all output"""
        try:
            FNULL = open(os.devnull, 'w')
            count = 0
            while True:
                if shell == False:
                    res = subprocess.call(shlex.split(command), stdout=FNULL, stderr=FNULL)
                else:
                    res = subprocess.call(command, stdout=FNULL, stderr=FNULL, shell=True)
                if res != 0:
                    count = count + 1
                    if count == 3:
                        FNULL.close()
                        return False
                else:
                    FNULL.close()
                    return True
        except:
            return False

    @staticmethod
    def updateRepoURL():
        command = "sed -i 's|sgp.cyberpanel.sh|cdn.cyberpanel.sh|g' /etc/yum.repos.d/MariaDB.repo"
        Upgrade.executioner(command, command, 0)

        command = "sed -i 's|lax.cyberpanel.sh|cdn.cyberpanel.sh|g' /etc/yum.repos.d/MariaDB.repo"
        Upgrade.executioner(command, command, 0)

        command = "sed -i 's|fra.cyberpanel.sh|cdn.cyberpanel.sh|g' /etc/yum.repos.d/MariaDB.repo"
        Upgrade.executioner(command, command, 0)

        command = "sed -i 's|mirror.cyberpanel.net|cdn.cyberpanel.sh|g' /etc/yum.repos.d/MariaDB.repo"
        Upgrade.executioner(command, command, 0)

        command = "sed -i 's|sgp.cyberpanel.sh|cdn.cyberpanel.sh|g' /etc/yum.repos.d/litespeed.repo"
        Upgrade.executioner(command, command, 0)

        command = "sed -i 's|lax.cyberpanel.sh|cdn.cyberpanel.sh|g' /etc/yum.repos.d/litespeed.repo"
        Upgrade.executioner(command, command, 0)

        command = "sed -i 's|fra.cyberpanel.sh|cdn.cyberpanel.sh|g' /etc/yum.repos.d/litespeed.repo"
        Upgrade.executioner(command, command, 0)

        command = "sed -i 's|mirror.cyberpanel.net|cdn.cyberpanel.sh|g' /etc/yum.repos.d/litespeed.repo"
        Upgrade.executioner(command, command, 0)

    @staticmethod
    def mountTemp():
        try:

            if os.path.exists("/usr/.tempdisk"):
                return 0

            command = "dd if=/dev/zero of=/usr/.tempdisk bs=100M count=15"
            Upgrade.executioner(command, 'mountTemp', 0)

            command = "mkfs.ext4 -F /usr/.tempdisk"
            Upgrade.executioner(command, 'mountTemp', 0)

            command = "mkdir -p /usr/.tmpbak/"
            Upgrade.executioner(command, 'mountTemp', 0)

            command = "cp -pr /tmp/* /usr/.tmpbak/"
            subprocess.call(command, shell=True)

            command = "mount -o loop,rw,nodev,nosuid,noexec,nofail /usr/.tempdisk /tmp"
            Upgrade.executioner(command, 'mountTemp', 0)

            command = "chmod 1777 /tmp"
            Upgrade.executioner(command, 'mountTemp', 0)

            command = "cp -pr /usr/.tmpbak/* /tmp/"
            subprocess.call(command, shell=True)

            command = "rm -rf /usr/.tmpbak"
            Upgrade.executioner(command, 'mountTemp', 0)

            command = "mount --bind /tmp /var/tmp"
            Upgrade.executioner(command, 'mountTemp', 0)

            tmp = "/usr/.tempdisk /tmp ext4 loop,rw,noexec,nosuid,nodev,nofail 0 0\n"
            varTmp = "/tmp /var/tmp none bind 0 0\n"

            fstab = "/etc/fstab"
            writeToFile = open(fstab, "a")
            writeToFile.writelines(tmp)
            writeToFile.writelines(varTmp)
            writeToFile.close()

        except BaseException as msg:
            Upgrade.stdOut(str(msg) + " [mountTemp]", 0)

    @staticmethod
    def dockerUsers():
        ### Docker User/group
        try:
            pwd.getpwnam('docker')
        except KeyError:
            command = "adduser docker"
            Upgrade.executioner(command, 'adduser docker', 0)

        try:
            grp.getgrnam('docker')
        except KeyError:
            command = 'groupadd docker'
            Upgrade.executioner(command, 'adduser docker', 0)

        command = 'usermod -aG docker docker'
        Upgrade.executioner(command, 'adduser docker', 0)

        command = 'usermod -aG docker cyberpanel'
        Upgrade.executioner(command, 'adduser docker', 0)

        ###

    @staticmethod
    def fixSudoers():
        try:
            distroPath = '/etc/lsb-release'

            if os.path.exists(distroPath):
                fileName = '/etc/sudoers'
                data = open(fileName, 'r').readlines()

                writeDataToFile = open(fileName, 'w')
                for line in data:
                    if line.find("%sudo ALL=(ALL:ALL)") > -1:
                        continue
                    else:
                        writeDataToFile.write(line)
                writeDataToFile.close()

            else:
                try:
                    path = "/etc/sudoers"

                    data = open(path, 'r').readlines()

                    writeToFile = open(path, 'w')

                    for items in data:
                        if items.find("wheel") > -1 and items.find("ALL=(ALL)"):
                            continue
                        elif items.find("root") > -1 and items.find("ALL=(ALL)") > -1 and items[0] != '#':
                            writeToFile.writelines('root	ALL=(ALL:ALL) 	ALL\n')
                        else:
                            writeToFile.writelines(items)

                    writeToFile.close()
                except:
                    pass

            command = "chsh -s /bin/false cyberpanel"
            Upgrade.executioner(command, 0)
        except IOError as err:
            pass

    @staticmethod
    def detectArchitecture():
        """Detect system architecture - custom binaries only for x86_64"""
        try:
            import platform
            arch = platform.machine()
            return arch == "x86_64"
        except Exception as msg:
            Upgrade.stdOut(str(msg) + " [detectArchitecture]", 0)
            return False

    @staticmethod
    def detectPlatform():
        """Detect OS platform for binary selection."""
        try:
            # Check for Ubuntu
            if os.path.exists('/etc/lsb-release'):
                with open('/etc/lsb-release', 'r') as f:
                    content = f.read()
                    if 'Ubuntu' in content or 'ubuntu' in content:
                        # The 'ubuntu' artifact is built on 22.04 (needs GLIBC_2.34) and
                        # does NOT run on anything older, e.g. 20.04 = glibc 2.31
                        # (ticket #OXHTOK7AH). Skip the overlay there and keep stock OLS.
                        release = re.search(r'DISTRIB_RELEASE=(\d+)\.(\d+)', content)
                        if release and (int(release.group(1)), int(release.group(2))) < (22, 4):
                            Upgrade.stdOut(f"Ubuntu {release.group(1)}.{release.group(2)} detected: custom OLS binary requires GLIBC_2.34 (Ubuntu 22.04+); keeping stock OLS", 0)
                            return 'skip'
                        if release and (int(release.group(1)), int(release.group(2))) == (22, 4):
                            return 'ubuntu22'
                        if release and int(release.group(1)) == 26:
                            return 'ubuntu26'
                        return 'ubuntu'

            # Check for RHEL-based distributions
            if os.path.exists('/etc/os-release'):
                with open('/etc/os-release', 'r') as f:
                    content = f.read().lower()

                    # Check for version 8.x (RHEL, AlmaLinux, Rocky, CloudLinux, CentOS 8)
                    if 'version="8.' in content or 'version_id="8.' in content:
                        if any(distro in content for distro in ['red hat', 'almalinux', 'rocky', 'cloudlinux', 'centos']):
                            return 'rhel8'

                    # Check for version 9.x
                    if 'version="9.' in content or 'version_id="9.' in content:
                        if any(distro in content for distro in ['red hat', 'almalinux', 'rocky', 'cloudlinux', 'centos']):
                            return 'rhel9'

                    # EL10 has a dedicated build because its compiler, crypto stack,
                    # and OpenLiteSpeed module ABI differ from the EL9 release set.
                    if 'version="10.' in content or 'version_id="10.' in content:
                        if any(distro in content for distro in ['red hat', 'almalinux', 'rocky', 'cloudlinux', 'centos']):
                            return 'rhel10'

            # Default to rhel9 if can't detect (safer default for newer systems)
            Upgrade.stdOut("WARNING: Could not detect platform, defaulting to rhel9", 0)
            return 'rhel9'

        except Exception as msg:
            Upgrade.stdOut(f"ERROR detecting platform: {msg}, defaulting to rhel9", 0)
            return 'rhel9'

    @staticmethod
    def downloadCustomBinary(url, destination):
        """Download custom binary file"""
        try:
            Upgrade.stdOut(f"Downloading {os.path.basename(destination)}...", 0)

            # Browser upgrades inherit an output socket that may not be drained.
            # Wget progress can fill it and block the download indefinitely.
            # Bound both network retries and total runtime, and keep output out
            # of that socket; report the checked result through the status log.
            result = subprocess.run(
                ['wget', '-q', '--timeout=30', '--tries=3', '-O', destination, '--', url],
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=600)
            if result.returncode != 0:
                Upgrade.stdOut(f"ERROR: Download failed (wget exit {result.returncode})", 0)
                return False

            # A failed transfer can leave a large partial file. Only inspect size
            # after wget succeeds; the caller still verifies the published SHA256.
            if os.path.exists(destination):
                file_size = os.path.getsize(destination)
                # Verify file size is reasonable (at least 10KB to avoid error pages/empty files)
                if file_size > 10240:  # 10KB
                    if file_size > 1048576:  # 1MB
                        Upgrade.stdOut(f"Downloaded successfully ({file_size / (1024*1024):.2f} MB)", 0)
                    else:
                        Upgrade.stdOut(f"Downloaded successfully ({file_size / 1024:.2f} KB)", 0)

                    return True
                else:
                    Upgrade.stdOut(f"ERROR: Downloaded file too small ({file_size} bytes)", 0)
                    return False
            else:
                Upgrade.stdOut("ERROR: Download failed - file not found", 0)
                return False

        except Exception as msg:
            Upgrade.stdOut(f"ERROR: {msg} [downloadCustomBinary]", 0)
            return False

    @staticmethod
    def verifyChecksum(file_path, expected_sha256):
        """Require a published SHA256 before accepting a release artifact."""
        if not expected_sha256 or not re.fullmatch(r'[0-9a-fA-F]{64}', expected_sha256):
            return False
        try:
            import hashlib
            h = hashlib.sha256()
            with open(file_path, 'rb') as f:
                for chunk in iter(lambda: f.read(1024 * 1024), b''):
                    h.update(chunk)
            actual = h.hexdigest()
            if actual.lower() == expected_sha256.lower():
                Upgrade.stdOut(f"SHA256 verified: {os.path.basename(file_path)}", 0)
                return True
            Upgrade.stdOut(f"ERROR: SHA256 mismatch for {os.path.basename(file_path)}", 0)
            Upgrade.stdOut(f"  expected: {expected_sha256}", 0)
            Upgrade.stdOut(f"  actual:   {actual}", 0)
            return False
        except Exception as msg:
            Upgrade.stdOut(f"ERROR: {msg} [verifyChecksum]", 0)
            return False

    @staticmethod
    def checkGlibcCompat(binary_path):
        """All pinned release cores and modules are dynamic ELF files."""
        try:
            result = subprocess.run(['ldd', binary_path], stdout=subprocess.PIPE,
                                    stderr=subprocess.PIPE, universal_newlines=True, timeout=15)
        except (OSError, subprocess.SubprocessError) as error:
            Upgrade.stdOut('ERROR: Could not verify the OLS runtime libraries: ' + str(error), 0)
            return False
        output = (result.stdout or '') + (result.stderr or '')
        if result.returncode or 'not found' in output or '=>' not in output:
            Upgrade.stdOut('ERROR: OLS runtime libraries did not validate: ' + output[-2000:], 0)
            return False
        return True

    @staticmethod
    def copyOLSBackup(source, destination):
        # Package-owned symlinks and owners are part of the rollback state.
        info = os.lstat(source)
        shutil.copy2(source, destination, follow_symlinks=False)
        os.chown(destination, info.st_uid, info.st_gid, follow_symlinks=False)

    @staticmethod
    def installCustomOLSBinaries(split=None, accepted=None):
        """Install custom OpenLiteSpeed binaries with PHP config support

        `split` is the baseline returned by validate_ols_configuration(split=True)
        when a package update left a vendor core beside the CyberPanel module.
        `accepted` is the baseline of another state that the existing files may
        be in and be restored to: a vendor core whose configuration declares the
        CyberPanel module that was never installed.
        """
        recorded = split if split is not None else accepted
        try:
            Upgrade.stdOut("Installing Custom OpenLiteSpeed Binaries", 0)
            Upgrade.stdOut("=" * 50, 0)
            if split is not None:
                Upgrade.stdOut("A vendor OpenLiteSpeed core is installed beside the CyberPanel module; "
                               "restoring the CyberPanel OpenLiteSpeed bundle", 0)

            # Check architecture
            if not Upgrade.detectArchitecture():
                Upgrade.stdOut("WARNING: Custom binaries only available for x86_64", 0)
                Upgrade.stdOut("Skipping custom binary installation", 0)
                Upgrade.stdOut("Standard OLS will be used", 0)
                return None  # Intentionally keep the installed bundle.

            # Detect platform
            platform = Upgrade.detectPlatform()
            Upgrade.stdOut(f"Detected platform: {platform}", 0)

            # Some platforms intentionally skip the custom overlay (e.g. Ubuntu 20.04,
            # where the binary's GLIBC requirement isn't met) and keep stock OLS.
            if platform == 'skip':
                Upgrade.stdOut("Custom binary installation skipped for this platform; using standard OLS", 0)
                return None  # Intentionally keep the installed bundle.

            # Paired security core 2.5.8 and paid module 2.7.8 release artifacts.
            # Core 2.5.8 (December 2026): the 2.5.7 core with the upstream OpenLiteSpeed 1.9.5
            # security fixes and its HTTP/3 library 4.12.1; same module ABI, so module 2.7.8
            # and ModSecurity 3.0.18 are unchanged. Ubuntu 22.04 gets 2.5.8-jammy.
            # Module 2.7.8 (December 2026) checks the licence outside of requests: with
            # 2.7.7 a licensed server whose licence service was unreachable made every
            # visit wait for it. Cores and ModSecurity are unchanged.
            # 2.5.7-pq (December 2026): the same 2.5.7 core sources rebuilt against BoringSSL
            # 8b43ff0f, which adds X25519MLKEM768 post-quantum key exchange; module and
            # ModSecurity unchanged. Ubuntu 22.04 gets 2.5.7-jammy-pq, the same rebuild of its
            # own core; servers with the stock-recovery policy accept it and jammy-r1
            # (olsServiceControl.RECOVERED_JAMMY_BUNDLES, cyberpanel_upgrade.sh).
            # Includes: PHPConfig API, Origin Header Forwarding, ReadApacheConf (with Portmap), Auto-SSL (ACME v2), ModSecurity ABI Compatibility
            # Core v2.5.1: HttpReq::getDocRoot NULL-vhost hardening — no module can crash the worker on unmatched-Host 4xx responses
            # The ABI marker prevents incompatible stock-core loading.
            #   Cloudflare 520 storms); adds a real `ls_enabled 0` kill-switch. NEVER ship 2.7.0-2.7.3 again.
            # EL10 uses its dedicated ABI-matched release set. Existing platform
            # mappings use the same release with native runtime dependencies.
            BINARY_CONFIGS = {'rhel8': {'url': 'https://cyberpanel.net/openlitespeed-2.5.8-x86_64-rhel8',
                       'module_url': 'https://cyberpanel.net/cyberpanel_ols-2.7.8-x86_64-rhel8.so',
                       'modsec_url': 'https://cyberpanel.net/mod_security-3.0.18-x86_64-rhel8.so',
                       'sha256': {'binary': '7e4e05830ee934a75ae03234aa00f7730512cd0e51b2a47e234cf95824898341',
                                  'module': 'a4495c80084c438d9b5f1d2d4d2d537ba66b8b943d872078a14f85a3f95cc80e',
                                  'modsec': '334031c8ff71b8e4a0a33a0adcacce78e26ee2e306ba1141ee28e675c1808382'}},
             'rhel9': {'url': 'https://cyberpanel.net/openlitespeed-2.5.8-crs-scopes-x86_64-rhel9',
                       'module_url': 'https://cyberpanel.net/cyberpanel_ols-2.7.8-x86_64-rhel9.so',
                       'modsec_url': 'https://cyberpanel.net/mod_security-3.0.18-crs-x86_64-rhel9.so',
                       'sha256': {'binary': '5939c7e1be46f875158e8a2aad70f3e4ceed17872eb2a891c9c703deade0fb43',
                                  'module': '1f0496d2f215b17bd112bf0726b3b46bdcca5c18bf7c60a6b51fb864b0d881ff',
                                  'modsec': '80d5bf95560f611600a39740309ecebbe63516a3d4d44108ebdbc91de864f070'}},
             'rhel10': {'url': 'https://cyberpanel.net/openlitespeed-2.5.8-x86_64-rhel10',
                        'module_url': 'https://cyberpanel.net/cyberpanel_ols-2.7.8-x86_64-rhel10.so',
                        'modsec_url': 'https://cyberpanel.net/mod_security-3.0.18-x86_64-rhel10.so',
                        'sha256': {'binary': '5ca855133e96f1fd1062939c9d97686e431a137e4fd22a901bfecb0546510e45',
                                   'module': '9c1618427656ff4cb8054ca6e5e71797dc56ad862e22f339afc287006441e389',
                                   'modsec': '35df338c6084034c50433310df277f954cf7d85052b04121e996d9f4ef804e67'}},
             'ubuntu': {'url': 'https://cyberpanel.net/openlitespeed-2.5.8-crs-scopes-x86_64-ubuntu',
                        'module_url': 'https://cyberpanel.net/cyberpanel_ols-2.7.8-x86_64-ubuntu.so',
                        'modsec_url': 'https://cyberpanel.net/mod_security-3.0.18-crs-x86_64-ubuntu.so',
                        'sha256': {'binary': 'f2f20c9bd50bc24dc241a78461f02118eb14cbd171f93236e5f4fa936be0129f',
                                   'module': 'fbaed61e46f327e98d78c58e58bf0ee1abed7cf7f4863ac884de033536ddcc7f',
                                   'modsec': 'a4e65b63574dd18dc59f8ea7a5e2247edcd0ec2f603415b00ab3f7216c6f6f37'}},
             'ubuntu22': {'url': 'https://cyberpanel.net/openlitespeed-2.5.8-jammy-x86_64-ubuntu',
                        'module_url': 'https://cyberpanel.net/cyberpanel_ols-2.7.8-x86_64-ubuntu.so',
                        'modsec_url': 'https://cyberpanel.net/mod_security-3.0.18-crs-x86_64-ubuntu.so',
                        'sha256': {'binary': '348fe4e7f962556270eece2e7e4657e8dbb2608e729f814d2a28087788ad019d',
                                   'module': 'fbaed61e46f327e98d78c58e58bf0ee1abed7cf7f4863ac884de033536ddcc7f',
                                   'modsec': 'a4e65b63574dd18dc59f8ea7a5e2247edcd0ec2f603415b00ab3f7216c6f6f37'}},
             'ubuntu26': {'url': 'https://cyberpanel.net/openlitespeed-2.5.8-crs-scopes-x86_64-ubuntu',
                          'module_url': 'https://cyberpanel.net/cyberpanel_ols-2.7.8-x86_64-ubuntu.so',
                          'modsec_url': 'https://cyberpanel.net/mod_security-3.0.18-crs-x86_64-ubuntu26.so',
                          'sha256': {'binary': 'f2f20c9bd50bc24dc241a78461f02118eb14cbd171f93236e5f4fa936be0129f',
                                     'module': 'fbaed61e46f327e98d78c58e58bf0ee1abed7cf7f4863ac884de033536ddcc7f',
                                     'modsec': 'c1b3b8f6ec1f6f4444496407d8bee8ae3a06db4f852e21e2c2010becf3d44164'}}}

            config = BINARY_CONFIGS.get(platform)
            if not config:
                Upgrade.stdOut(f"ERROR: No binaries available for platform {platform}", 0)
                Upgrade.stdOut("Skipping custom binary installation", 0)
                return None  # No compatible overlay.

            assets_module = load_ols_security_assets()

            if platform == 'rhel10':
                Upgrade.stdOut(
                    "Installing AlmaLinux 10 OpenLiteSpeed runtime dependency...",
                    0,
                )
                if subprocess.call(['dnf', 'install', '-y', 'udns']) != 0:
                    Upgrade.stdOut(
                        "ERROR: Could not install the OpenLiteSpeed udns dependency; "
                        "keeping stock OLS",
                        0,
                    )
                    return False
            elif platform == 'ubuntu26':
                Upgrade.stdOut(
                    "Installing Ubuntu 26 ModSecurity runtime dependencies...",
                    0,
                )
                if subprocess.call([
                    'apt-get', 'install', '-y', 'libxml2-16',
                    'libcurl3t64-gnutls', 'libyajl2', 'libgeoip1t64',
                    'liblmdb0', 'libpcre2-8-0',
                ]) != 0:
                    Upgrade.stdOut(
                        "ERROR: Could not install Ubuntu 26 ModSecurity "
                        "runtime dependencies; keeping the existing OLS set",
                        0,
                    )
                    return False

            OLS_BINARY_PATH = "/usr/local/lsws/bin/openlitespeed"
            MODULE_PATH = "/usr/local/lsws/modules/cyberpanel_ols.so"
            MODSEC_PATH = "/usr/local/lsws/modules/mod_security.so"
            lifecycle = load_ols_diagnostic_helper('olsServiceControl.py')
            service = lifecycle.OLSService()
            service.verify_stock_recovery_policy(config['sha256']['binary'])
            policy = None
            if split is not None and lifecycle.jammy_platform():
                # The vendor core does not run native AutoSSL. Keep that behavior, as
                # the published Jammy recovery does, instead of starting issuance.
                policy = lifecycle.RecoveryPolicy(service.root)
                service.bind_recovery_policy(policy, lifecycle.digest(service.binary),
                                             config['sha256']['binary'])
            # A vendor core being repaired is no recovered bundle yet; the policy bound
            # above is what admits the reviewed controller for exactly this exchange.
            service.authorize_recovered_jammy_controller(
                tuple(config['sha256'][kind] for kind in ('binary', 'module', 'modsec')),
                repairing=policy is not None)
            initial_state = service.prepare_state()
            # Keep the core and both modules on the same verified release, including
            # upgrades from installations that did not previously have ModSecurity.
            required = [
                ('binary', config.get('url'), OLS_BINARY_PATH, 0o755, 'openlitespeed.backup'),
                ('module', config.get('module_url'), MODULE_PATH, 0o644, 'cyberpanel_ols.so.backup'),
                ('modsec', config.get('modsec_url'), MODSEC_PATH, 0o644, 'mod_security.so.backup'),
            ]

            import tempfile
            import re

            # Keep downloads private and validate the complete required set before
            # stopping the service or replacing any live bundle file.
            with tempfile.TemporaryDirectory(prefix='.cyberpanel-ols-stage-', dir='/usr/local/lsws') as staging:
                downloads = {}
                for kind, url, target, mode, backup_name in required:
                    candidate = os.path.join(staging, kind)
                    if (not url or not Upgrade.downloadCustomBinary(url, candidate) or
                            not Upgrade.verifyChecksum(candidate, config['sha256'].get(kind)) or
                            not Upgrade.checkGlibcCompat(candidate)):
                        Upgrade.stdOut('ERROR: Required %s failed download, checksum or ABI verification; keeping the existing OLS bundle' % kind, 0)
                        return False
                    downloads[kind] = candidate

                import json
                security_archive = os.path.join(staging, 'security-assets.tar.gz')
                if not Upgrade.downloadCustomBinary(assets_module.SECURITY_ASSETS_URL, security_archive):
                    Upgrade.stdOut('ERROR: Security assets download failed; keeping the existing OLS bundle', 0)
                    return False
                security_assets = assets_module.SecurityAssetsTransaction(
                    security_archive, assets_module.SECURITY_ASSETS_SHA256, fresh_install=False,
                    webadmin_policy='preserve')

                # Backups and replacement files share the installation filesystem,
                # so a successful backup is mandatory and every replacement is atomic.
                from datetime import datetime
                backup_dir = tempfile.mkdtemp(
                    prefix='backup-' + datetime.now().strftime('%Y%m%d-%H%M%S-'),
                    dir='/usr/local/lsws')
                previous = {}
                for kind, url, target, mode, backup_name in required:
                    previous[target] = os.path.lexists(target)
                    if previous[target]:
                        Upgrade.copyOLSBackup(target, os.path.join(backup_dir, backup_name))
                    else:
                        with open(os.path.join(backup_dir, backup_name + '.absent'), 'w'):
                            pass
                    candidate = os.path.join(backup_dir, kind + '.new')
                    shutil.copy2(downloads[kind], candidate)
                    os.chmod(candidate, mode)

                originals, candidates = lifecycle.bundle_records(required, backup_dir, config['sha256'], security_assets)
                with open(os.path.join(backup_dir, 'security_assets_backup.json'), 'w') as receipt:
                    json.dump({'backup_dir': security_assets.backup_dir,
                               'was_running': bool(initial_state), 'unit': service.unit,
                               'split': recorded}, receipt)
                    receipt.flush()
                    os.fsync(receipt.fileno())

                if service.state() != initial_state:
                    raise RuntimeError('OpenLiteSpeed service changed during staging')
                # Downloads and PHP verification can take minutes. Ensure the
                # on-disk original remains a valid rollback before stopping it.
                validate_ols_configuration(OLS_BINARY_PATH, recorded)
                lifecycle.verify_originals(originals)
                stopped = False
                start_attempted = False
                touched = []
                try:
                    if initial_state:
                        stopped = True
                        service.change('stop', initial_state)
                    if service.state():
                        raise RuntimeError('OLS started outside this transaction before replacement')
                    if policy is not None:
                        policy.apply()
                    security_assets.apply()
                    for kind, url, target, mode, backup_name in required:
                        os.makedirs(os.path.dirname(target), exist_ok=True)
                        touched.append((target, backup_name))
                        os.replace(os.path.join(backup_dir, kind + '.new'), target)
                    result = subprocess.run([OLS_BINARY_PATH, '-v'], stdout=subprocess.PIPE,
                                            stderr=subprocess.PIPE, universal_newlines=True, timeout=10)
                    if result.returncode != 0 or 'LiteSpeed' not in ((result.stdout or '') + (result.stderr or '')):
                        raise RuntimeError('The new OpenLiteSpeed binary failed its version check')
                    lifecycle.verify_installed(candidates)
                    validate_ols_configuration(OLS_BINARY_PATH)
                    if initial_state:
                        start_attempted = True
                        service.change('start', None)
                    elif service.state() is not None:
                        raise RuntimeError('Previously stopped OpenLiteSpeed started unexpectedly')
                    Upgrade.stdOut('Custom OLS bundle installed; backup: ' + backup_dir, 0)
                    return True
                except Exception as error:
                    Upgrade.stdOut('ERROR: %s; restoring the previous OLS bundle' % error, 0)
                    try:
                        # A start or stop job of the unit may still run (see OLSStartedDuringStop).
                        service.wait_for_unit()
                        current = service.settled_state()
                        if touched or security_assets.touched or (policy is not None and policy.created is not None):
                            if current:
                                if not start_attempted or current == initial_state:
                                    raise RuntimeError('Unrequested live process; no rollback writes attempted')
                                service.change('stop', current)
                            if service.state():
                                raise RuntimeError('Cannot prove OLS stopped; no rollback writes attempted')
                            errors = []
                            try:
                                security_assets.rollback()
                            except Exception as asset_error:
                                errors.append(str(asset_error))
                            for target, backup_name in reversed(touched):
                                try:
                                    if previous[target]:
                                        restored = os.path.join(backup_dir, backup_name + '.restore')
                                        Upgrade.copyOLSBackup(os.path.join(backup_dir, backup_name), restored)
                                        os.replace(restored, target)
                                    elif os.path.lexists(target):
                                        os.remove(target)
                                except Exception as file_error:
                                    errors.append(str(file_error))
                            if policy is not None:
                                try:
                                    policy.rollback()
                                except Exception as policy_error:
                                    errors.append(str(policy_error))
                            if errors:
                                raise RuntimeError('Incomplete restoration: ' + ', '.join(errors))
                        lifecycle.verify_originals(originals)
                        if initial_state and stopped and not service.state():
                            # A restored vendor core is restarted only in the exact
                            # state recorded before the repair began.
                            website_fault = None
                            try:
                                validate_ols_configuration(OLS_BINARY_PATH, recorded)
                            except OLSNewWebsiteFault as refusal:
                                # The bundle on disk is the one that ran before, byte for
                                # byte (verify_originals), and the only thing wrong is in
                                # websites whose own configuration gained an error while
                                # the server was stopped. OpenLiteSpeed runs with that and
                                # serves every other website; staying down would not.
                                website_fault = str(refusal)
                            service.change('start', None)
                            if website_fault:
                                Upgrade.stdOut('The previous OpenLiteSpeed bundle is back in place, unchanged, and '
                                               'OpenLiteSpeed runs again. The upgrade stops because the '
                                               'configuration of a website gained an error while it ran; correct '
                                               'that website, then run the upgrade again: %s' % website_fault, 0)
                    except Exception as rollback_error:
                        Upgrade.stdOut('ERROR: OLS rollback requires attention: %s; backup: %s' %
                                      (rollback_error, backup_dir), 0)
                    return False
        except Exception as error:
            Upgrade.stdOut('ERROR: Custom OLS overlay aborted: %s' % error, 0)
            return False

    @staticmethod
    def rollbackOLSBinary(backup_dir, binary_path, module_path=None):
        """Rollback OpenLiteSpeed binary to previous version from backup"""
        try:
            Upgrade.stdOut("Rolling back to previous binary...", 0)

            backup_binary = os.path.join(backup_dir, "openlitespeed.backup")

            if os.path.lexists(backup_binary):
                # Resolve support code before stopping the running service.
                assets_receipt = os.path.join(backup_dir, 'security_assets_backup.json')
                assets_module = load_ols_security_assets() if os.path.exists(assets_receipt) else None
                receipt = {}
                if assets_module:
                    import json
                    with open(assets_receipt) as source:
                        receipt = json.load(source)
                lifecycle = load_ols_diagnostic_helper('olsServiceControl.py')
                service = lifecycle.OLSService(os.path.dirname(os.path.dirname(binary_path)), unit=receipt.get('unit'))
                policy = service.verify_stock_recovery_policy()
                restore = None
                if policy:
                    from pathlib import Path
                    backup_core = Path(backup_binary)
                    if backup_core.is_symlink() or not backup_core.is_file():
                        raise RuntimeError('Policy-aware rollback requires a regular core backup')
                    service.verify_stock_recovery_policy(lifecycle.digest(backup_core))
                    # The recovered bundle this rollback puts back (jammy-r1 or jammy-pq).
                    backups = [Path(backup_dir) / name for name in
                               ('openlitespeed.backup', 'cyberpanel_ols.so.backup', 'mod_security.so.backup')]
                    if all(path.is_file() and not path.is_symlink() for path in backups):
                        restore = tuple(lifecycle.digest(path) for path in backups)
                service.authorize_recovered_jammy_controller(restore)
                originals = {}
                if assets_module:
                    with open(os.path.join(receipt['backup_dir'], 'rollback.json')) as source:
                        assets_state = json.load(source)
                    originals.update({entry['target']: assets_state['previous'][entry['path']]
                                      for entry in assets_state['entries']})
                bundle = [('openlitespeed.backup', binary_path),
                          ('cyberpanel_ols.so.backup', module_path or '/usr/local/lsws/modules/cyberpanel_ols.so'),
                          ('mod_security.so.backup', '/usr/local/lsws/modules/mod_security.so')]
                for backup_name, target in bundle:
                    backup_file = os.path.join(backup_dir, backup_name)
                    exists = os.path.lexists(backup_file)
                    absent = os.path.exists(backup_file + '.absent')
                    if exists == absent:
                        raise RuntimeError('Incomplete or contradictory OLS rollback receipt: ' + backup_name)
                    originals[target] = lifecycle.original_record(backup_file)

                current = service.state()
                restore_running = receipt.get('was_running', bool(current))
                if current:
                    service.change('stop', current)
                if service.state():
                    raise RuntimeError('Cannot establish a stopped service before rollback')
                if assets_module:
                    assets_module.restore_security_assets(receipt['backup_dir'])

                # Restore links as links and use a same-filesystem atomic swap.
                for backup_name, target in bundle:
                    backup_file = os.path.join(backup_dir, backup_name)
                    if os.path.lexists(backup_file):
                        with tempfile.TemporaryDirectory(prefix='.restore-', dir=backup_dir) as temporary:
                            restored = os.path.join(temporary, 'file')
                            Upgrade.copyOLSBackup(backup_file, restored)
                            os.replace(restored, target)
                    elif os.path.exists(backup_file + '.absent') and os.path.lexists(target):
                        os.remove(target)

                lifecycle.verify_originals(originals)
                if restore_running:
                    validate_ols_configuration(binary_path, receipt.get('split'))
                    service.change('start', None)
                elif service.state():
                    raise RuntimeError('Previously stopped service started during rollback')
                Upgrade.stdOut('Restored OLS bundle and prior service state', 0)
                return True

            else:
                Upgrade.stdOut(f"ERROR: Backup not found at {backup_binary}", 0)
                return False

        except Exception as e:
            Upgrade.stdOut(f"ERROR during rollback: {e}", 0)
            return False

    @staticmethod
    def configureCustomModule():
        """Configure CyberPanel module in OpenLiteSpeed config"""
        try:
            Upgrade.stdOut("Configuring CyberPanel module...", 0)

            # A declaration without the CyberPanel core and module makes every
            # configuration test fail and stops every later upgrade.
            if not load_ols_diagnostic_helper('olsStockClassifier.py').module_declarable():
                Upgrade.stdOut("The CyberPanel OpenLiteSpeed build is not installed; "
                               "the CyberPanel module is not declared", 0)
                return True

            CONFIG_FILE = "/usr/local/lsws/conf/httpd_config.conf"

            if not os.path.exists(CONFIG_FILE):
                Upgrade.stdOut("WARNING: Config file not found", 0)
                Upgrade.stdOut("Module will be auto-loaded", 0)
                return True

            # Check if module is already configured
            with open(CONFIG_FILE, 'r') as f:
                content = f.read()
            if 'cyberpanel_ols' in content:
                # Module present - make sure it isn't disabled. A stray
                # 'ls_enabled 0' inside the block silently turns off LSCache
                # and every .htaccess feature, so flip it back on.
                import re
                new_content = re.sub(
                    r'(module\s+cyberpanel_ols\s*\{.*?\})',
                    lambda m: re.sub(r'ls_enabled\s+0', 'ls_enabled          1', m.group(0)),
                    content,
                    flags=re.DOTALL,
                )
                if new_content != content:
                    shutil.copy2(CONFIG_FILE, f"{CONFIG_FILE}.backup")
                    with open(CONFIG_FILE, 'w') as f:
                        f.write(new_content)
                    Upgrade.stdOut("Module was disabled (ls_enabled 0); re-enabled LSCache module", 0)
                else:
                    Upgrade.stdOut("Module already configured", 0)
                return True

            # Add module configuration
            module_config = """
module cyberpanel_ols {
  ls_enabled          1
}
"""
            # Backup config
            shutil.copy2(CONFIG_FILE, f"{CONFIG_FILE}.backup")

            # Append module config
            with open(CONFIG_FILE, 'a') as f:
                f.write(module_config)

            Upgrade.stdOut("Module configured successfully", 0)
            return True

        except Exception as msg:
            Upgrade.stdOut(f"WARNING: Module configuration failed: {msg}", 0)
            Upgrade.stdOut("Module may still work via auto-load", 0)
            return True  # Non-fatal

    @staticmethod
    def unpackPhpMyAdmin(public, archive='/usr/local/CyberCP/phpmyadmin.zip',
                         url='https://github.com/usmannasir/cyberpanel/raw/stable/phpmyadmin.zip'):
        """Put the release's phpMyAdmin in place of the installed one, or raise.

        The release's own tree carries the archive, so GitHub is asked only when
        it is missing. The installed copy is replaced by a complete one only:
        before, it was deleted first, and a download that failed while GitHub
        was unreachable left the panel without phpMyAdmin after a "successful"
        upgrade.
        """
        staging = tempfile.mkdtemp(prefix='.phpmyadmin-', dir=public)
        try:
            if not os.path.isfile(archive):
                archive = os.path.join(staging, 'phpmyadmin.zip')
                command = 'wget -q --timeout=30 --tries=3 -O %s %s' % (shlex.quote(archive), url)
                if not Upgrade.executioner_silent(command, 'Download phpMyAdmin'):
                    raise RuntimeError('the release has no phpMyAdmin archive and it could not be downloaded')
            command = 'unzip -q %s -d %s' % (shlex.quote(archive), shlex.quote(staging))
            if not Upgrade.executioner_silent(command, 'Extract phpMyAdmin'):
                raise RuntimeError('the phpMyAdmin archive could not be unpacked')
            unpacked = [os.path.join(staging, name) for name in os.listdir(staging)
                        if name.startswith('phpMyAdmin-') and name.endswith('-all-languages')]
            if len(unpacked) != 1 or not os.path.isfile(os.path.join(unpacked[0], 'config.sample.inc.php')):
                raise RuntimeError('the phpMyAdmin archive does not hold one phpMyAdmin release')
            target = os.path.join(public, 'phpmyadmin')
            if os.path.isdir(target) and not os.path.islink(target):
                shutil.rmtree(target)
            elif os.path.lexists(target):
                os.unlink(target)
            os.rename(unpacked[0], target)
        finally:
            shutil.rmtree(staging, ignore_errors=True)

    @staticmethod
    def download_install_phpmyadmin():
        from install.proxy_identity import ensure_pma_peer_key
        ensure_pma_peer_key()
        try:
            cwd = os.getcwd()

            if not os.path.exists("/usr/local/CyberCP/public"):
                os.mkdir("/usr/local/CyberCP/public")

            Upgrade.stdOut("Installing phpMyAdmin...", 0)
            Upgrade.unpackPhpMyAdmin('/usr/local/CyberCP/public')

            Upgrade.stdOut("phpMyAdmin installation completed.", 0)

            ## Write secret phrase

            rString = ''.join([secrets.choice(string.ascii_letters + string.digits) for n in range(32)])

            data = open('/usr/local/CyberCP/public/phpmyadmin/config.sample.inc.php', 'r').readlines()

            writeToFile = open('/usr/local/CyberCP/public/phpmyadmin/config.inc.php', 'w')

            writeE = 1

            phpMyAdminContent = """
$cfg['Servers'][$i]['AllowNoPassword'] = false;
$cfg['Servers'][$i]['auth_type'] = 'signon';
$cfg['Servers'][$i]['SignonSession'] = 'SignonSession';
$cfg['Servers'][$i]['SignonScript'] = __DIR__ . '/phpmyadminsession.php';
$cfg['Servers'][$i]['SignonURL'] = 'phpmyadminsignin.php';
$cfg['Servers'][$i]['LogoutURL'] = 'phpmyadminsignin.php?logout';
"""

            for items in data:
                if items.find('blowfish_secret') > -1:
                    writeToFile.writelines(
                        "$cfg['blowfish_secret'] = '" + rString + "'; /* YOU MUST FILL IN THIS FOR COOKIE AUTH! */\n")
                elif items.find('/* Authentication type */') > -1:
                    writeToFile.writelines(items)
                    writeToFile.write(phpMyAdminContent)
                    writeE = 0
                elif items.find("$cfg['Servers'][$i]['AllowNoPassword']") > -1:
                    writeE = 1
                else:
                    if writeE:
                        writeToFile.writelines(items)

            writeToFile.writelines("$cfg['TempDir'] = '/usr/local/CyberCP/public/phpmyadmin/tmp';\n")

            writeToFile.close()

            os.mkdir('/usr/local/CyberCP/public/phpmyadmin/tmp')

            command = 'cp /usr/local/CyberCP/plogical/phpmyadminsignin.php /usr/local/CyberCP/public/phpmyadmin/phpmyadminsignin.php'
            Upgrade.executioner(command, 0)
            command = 'cp /usr/local/CyberCP/plogical/phpmyadminsession.php /usr/local/CyberCP/public/phpmyadmin/phpmyadminsession.php'
            Upgrade.executioner(command, 0)

            passFile = "/etc/cyberpanel/mysqlPassword"

            try:
                import json
                from install.database_consumers import configure_phpmyadmin_signon
                jsonData = json.loads(open(passFile, 'r').read())

                mysqluser = jsonData['mysqluser']
                mysqlpassword = jsonData['mysqlpassword']
                mysqlport = jsonData['mysqlport']
                mysqlhost = jsonData['mysqlhost']

                configure_phpmyadmin_signon(
                    '/usr/local/CyberCP/public/phpmyadmin/phpmyadminsignin.php',
                    mysqlhost,
                    mysqlport,
                )

            except:
                pass

            os.chdir(cwd)

        except BaseException as msg:
            Upgrade.warn('The phpMyAdmin setup did not complete: %s. Run the upgrade again.' % msg)

    @staticmethod
    def setupComposer():

        if os.path.exists('composer.sh'):
            os.remove('composer.sh')

        command = "wget https://cyberpanel.sh/composer.sh"
        Upgrade.executioner(command, 0)

        command = "chmod +x composer.sh"
        Upgrade.executioner(command, 0)

        command = "./composer.sh"
        Upgrade.executioner(command, 0)

    @staticmethod
    def downloadLink():
        try:
            version_number = VERSION
            version_build = BUILD

            try:
                Content = {"version":version_number,"build":version_build}
                path = "/usr/local/CyberCP/version.txt"
                writeToFile = open(path, 'w')
                writeToFile.write(json.dumps(Content))
                writeToFile.close()
            except:
                pass

            return (version_number + "." + str(version_build) + ".tar.gz")
        except BaseException as msg:
            Upgrade.stdOut(str(msg) + ' [downloadLink]')
            os._exit(0)

    @staticmethod
    def setupCLI():
        try:

            command = "ln -s /usr/local/CyberCP/cli/cyberPanel.py /usr/bin/cyberpanel"
            Upgrade.executioner(command, 'CLI Symlink', 0)

            command = "chmod +x /usr/local/CyberCP/cli/cyberPanel.py"
            Upgrade.executioner(command, 'CLI Permissions', 0)

        except OSError as msg:
            Upgrade.stdOut(str(msg) + " [setupCLI]")
            return 0

    @staticmethod
    def staticContent():

        command = "rm -rf /usr/local/CyberCP/public/static"
        Upgrade.executioner(command, 'Remove old static content', 0)

        ##

        if not os.path.exists("/usr/local/CyberCP/public"):
            os.mkdir("/usr/local/CyberCP/public")

        cwd = os.getcwd()

        os.chdir('/usr/local/CyberCP')

        command = '/usr/local/CyberPanel/bin/python manage.py collectstatic --noinput --clear'
        if not Upgrade.executioner(command, 'Collect static content', 0):
            os.chdir(cwd)
            raise RuntimeError('Unable to collect static content')

        os.chdir(cwd)

        shutil.move("/usr/local/CyberCP/static", "/usr/local/CyberCP/public/")
        Upgrade.normalizeStaticPermissions('/usr/local/CyberCP/public/static')

    @staticmethod
    def normalizeStaticPermissions(static_root):
        """Make collected assets readable before the final upgrade repair."""
        if not os.path.isdir(static_root):
            raise RuntimeError('Static content directory is missing: %s' % static_root)

        for current_root, directories, files in os.walk(static_root):
            if not os.path.islink(current_root):
                os.chmod(current_root, 0o755)

            for directory in directories:
                path = os.path.join(current_root, directory)
                if not os.path.islink(path):
                    os.chmod(path, 0o755)

            for filename in files:
                path = os.path.join(current_root, filename)
                if not os.path.islink(path):
                    os.chmod(path, 0o644)

    @staticmethod
    def addPostfixLoopbackNetworks(config):
        """Add missing IPv6 loopbacks to an explicit Postfix mynetworks line."""
        required_networks = ('[::ffff:127.0.0.0]/104', '[::1]/128')
        updated_lines = []
        changed = False

        for line in config.splitlines(True):
            match = re.match(r'^(\s*mynetworks\s*=\s*)([^\r\n]*)(\r?\n)?$', line, re.IGNORECASE)
            if not match or match.group(1).lstrip().startswith('#'):
                updated_lines.append(line)
                continue

            value = match.group(2)
            setting_value, comment_marker, comment = value.partition('#')
            configured_networks = set(filter(None, re.split(r'[\s,]+', setting_value.strip())))
            missing_networks = [network for network in required_networks if network not in configured_networks]

            if missing_networks:
                trailing_space = setting_value[len(setting_value.rstrip()):]
                setting_value = setting_value.rstrip()
                separator = '' if not setting_value or setting_value.endswith(',') else ' '
                setting_value = setting_value + separator + ' '.join(missing_networks) + trailing_space
                value = setting_value + (comment_marker + comment if comment_marker else '')
                changed = True

            updated_lines.append(match.group(1) + value + (match.group(3) or ''))

        return ''.join(updated_lines), changed

    @staticmethod
    def normalizePostfixDomainLookup(config):
        """Remove the obsolete alias that is reserved by newer MariaDB releases."""
        pattern = (
            r"^([ \t]*query[ \t]*=[ \t]*)SELECT\s+domain\s+AS\s+`?virtual`?\s+"
            r"FROM\s+e_domains\s+WHERE\s+domain\s*=\s*'%s'[ \t]*$"
        )
        replacement = r"\1SELECT domain FROM e_domains WHERE domain='%s'"
        return re.subn(pattern, replacement, config, flags=re.IGNORECASE | re.MULTILINE)

    @staticmethod
    def normalizeDovecot24SqlInclude(config):
        """Allow an unprivileged LDA to skip the protected SQL settings."""
        pattern = (
            r'^([ \t]*)!include[ \t]+'
            r'/etc/dovecot/dovecot-sql-2\.4\.conf[ \t]*$'
        )
        replacement = (
            r'\1!include_try /etc/dovecot/dovecot-sql-2.4.conf'
        )
        return re.subn(pattern, replacement, config, flags=re.MULTILINE)

    @staticmethod
    def _atomicConfigWrite(path, content, metadata):
        directory = os.path.dirname(path)
        descriptor, temporary_path = tempfile.mkstemp(prefix='.%s.' % os.path.basename(path), dir=directory)
        try:
            with os.fdopen(descriptor, 'w') as temporary_file:
                temporary_file.write(content)
                temporary_file.flush()
                os.fsync(temporary_file.fileno())
            os.chmod(temporary_path, metadata.st_mode & 0o7777)
            os.chown(temporary_path, metadata.st_uid, metadata.st_gid)
            os.replace(temporary_path, path)
        finally:
            if os.path.exists(temporary_path):
                os.remove(temporary_path)

    @staticmethod
    def ensurePostfixLoopbackNetworks(path='/etc/postfix/main.cf'):
        """Safely repair upgraded Postfix configs that trust IPv4 loopback only."""
        if not os.path.exists(path):
            return 1

        try:
            metadata = os.stat(path)
            with open(path, 'r') as postfix_config:
                original_content = postfix_config.read()

            updated_content, changed = Upgrade.addPostfixLoopbackNetworks(original_content)
            if not changed:
                return 1

            Upgrade._atomicConfigWrite(path, updated_content, metadata)

            if subprocess.call(['postfix', 'check']) != 0:
                Upgrade._atomicConfigWrite(path, original_content, metadata)
                Upgrade.stdOut('Postfix loopback update failed validation and was reverted.', 0)
                return 0

            if subprocess.call(['systemctl', 'is-active', '--quiet', 'postfix']) == 0:
                subprocess.call(['systemctl', 'reload', 'postfix'])

            Upgrade.stdOut('Postfix IPv6 loopback trust is configured.', 0)
            return 1
        except Exception as msg:
            Upgrade.stdOut('Unable to update Postfix loopback trust: %s' % msg, 0)
            return 0

    @staticmethod
    def ensurePostfixDomainLookup(path='/etc/postfix/mysql-virtual_domains.cf'):
        """Repair and validate the virtual-domain query used by Postfix."""
        if not os.path.exists(path):
            return 1

        try:
            if os.path.islink(path):
                raise RuntimeError('refusing to replace a symbolic link')

            metadata = os.stat(path)
            with open(path, 'r') as postfix_config:
                original_content = postfix_config.read()

            updated_content, replacements = Upgrade.normalizePostfixDomainLookup(
                original_content
            )
            if replacements == 0:
                return 1

            Upgrade._atomicConfigWrite(path, updated_content, metadata)
            validation = subprocess.run(
                [
                    'postmap', '-q', '__cyberpanel_config_check__',
                    'mysql:%s' % path,
                ],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                universal_newlines=True,
            )
            if validation.returncode not in (0, 1) or validation.stderr.strip():
                Upgrade._atomicConfigWrite(path, original_content, metadata)
                Upgrade.stdOut(
                    'Postfix domain lookup update failed validation and was reverted.',
                    0,
                )
                return 0

            if subprocess.call(
                    ['systemctl', 'is-active', '--quiet', 'postfix']) == 0:
                subprocess.call(['systemctl', 'reload', 'postfix'])

            Upgrade.stdOut('Postfix domain lookup is compatible with MariaDB.', 0)
            return 1
        except Exception as msg:
            Upgrade.stdOut('Unable to update Postfix domain lookup: %s' % msg, 0)
            return 0

    @staticmethod
    def ensureDovecot24LdaConfig(path='/etc/dovecot/dovecot.conf'):
        """Keep SQL credentials protected while permitting Dovecot LDA startup."""
        if not os.path.exists(path):
            return 1

        try:
            if os.path.islink(path):
                raise RuntimeError('refusing to replace a symbolic link')

            metadata = os.stat(path)
            with open(path, 'r') as dovecot_config:
                original_content = dovecot_config.read()

            updated_content, replacements = Upgrade.normalizeDovecot24SqlInclude(
                original_content
            )
            if replacements == 0:
                return 1

            Upgrade._atomicConfigWrite(path, updated_content, metadata)
            validation_commands = (
                ['doveconf', '-c', path, '-n'],
                ['runuser', '-u', 'vmail', '--', 'doveconf', '-c', path, '-n'],
            )
            for command in validation_commands:
                validation = subprocess.run(
                    command,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    universal_newlines=True,
                )
                if validation.returncode != 0:
                    Upgrade._atomicConfigWrite(path, original_content, metadata)
                    Upgrade.stdOut(
                        'Dovecot 2.4 LDA update failed validation and was reverted.',
                        0,
                    )
                    return 0

            if subprocess.call(
                    ['systemctl', 'is-active', '--quiet', 'dovecot']) == 0:
                subprocess.call(['systemctl', 'reload', 'dovecot'])

            Upgrade.stdOut('Dovecot 2.4 LDA can load its protected configuration.', 0)
            return 1
        except Exception as msg:
            Upgrade.stdOut('Unable to update Dovecot 2.4 LDA configuration: %s' % msg, 0)
            return 0

    @staticmethod
    def upgradeVersion():
        try:

            import django
            os.environ.setdefault("DJANGO_SETTINGS_MODULE", "CyberCP.settings")
            django.setup()
            from baseTemplate.models import version

            vers = version.objects.get(pk=1)
            vers.currentVersion = VERSION
            vers.build = str(BUILD)
            vers.save()
        except:
            pass

    @staticmethod
    def rotateInvalidAPITokens():
        try:
            import django
            os.environ.setdefault("DJANGO_SETTINGS_MODULE", "CyberCP.settings")
            django.setup()
            from loginSystem.models import Administrator
            from plogical.securityUtils import ensure_api_token

            rotated = 0
            for account in Administrator.objects.exclude(api=0).only('id', 'token'):
                if ensure_api_token(account):
                    rotated += 1
            if rotated:
                Upgrade.stdOut('Rotated %s invalid API access token(s).' % rotated, 0)
        except Exception as msg:
            Upgrade.stdOut('Unable to rotate invalid API access tokens: %s' % msg, 0)

    @staticmethod
    def repairDatabaseGrants():
        """Make the database grants of earlier releases name their own database only.

        Earlier releases granted a database user its database under a name the
        database server reads as a pattern (see the helper, which the new
        source provides). A failure is reported and never stops the upgrade.
        """
        try:
            from plogical.databaseGrantRepair import run as repair_database_grants
            Upgrade.stdOut('Database grants: ' + repair_database_grants(
                connect=Upgrade.setupConnection, log=Upgrade.stdOut), 0)
        except Exception as error:
            Upgrade.warn('Database grants were not checked: ' + str(error))

    @staticmethod
    def relocateScannerBackups():
        """Move the AI Scanner's backups of earlier releases out of the folders the web server serves.

        Earlier releases kept them inside the site directory (see the helper,
        which the new source provides); they go to the website's private
        folder in its home. A failure is reported and never stops the upgrade.
        """
        try:
            from plogical.scannerBackupRelocation import run as relocate_scanner_backups
            Upgrade.stdOut('AI Scanner backups: ' + relocate_scanner_backups(
                connect=Upgrade.setupConnection, log=Upgrade.stdOut), 0)
        except Exception as error:
            Upgrade.warn('AI Scanner backups of earlier releases were not looked for: ' + str(error))

    @staticmethod
    def removeStaleBackupStaging():
        """Remove the work folders that WordPress backups of earlier releases left behind.

        Each held a full copy of a site, its database dump and its
        wp-config.php, readable by every local account (see the helper,
        which the new source provides, for what counts as one). A failure
        is reported and never stops the upgrade.
        """
        try:
            from plogical.backupStaging import remove_stale_staging
            remove_stale_staging(log=lambda message: Upgrade.stdOut(message, 0))
        except Exception as error:
            Upgrade.warn('Backup work folders of earlier releases were not looked for: ' + str(error))

    @staticmethod
    def removeLoggedPasswords():
        """Take the WordPress administrator passwords of earlier installations out of the panel logs.

        A failure is reported and never stops the upgrade.
        """
        try:
            from plogical.panelLogCleanup import remove_logged_arguments
            if remove_logged_arguments():
                Upgrade.stdOut('Blanked the arguments of earlier WordPress installations in the panel logs.', 0)
        except Exception as error:
            Upgrade.warn('The panel logs were not cleaned of earlier WordPress installation arguments: ' + str(error))

    @staticmethod
    def reportN8NSites():
        """Name the n8n Docker sites that still run the way earlier releases set them up.

        Nothing is changed on any site: the administrator is told which sites
        to look at. The check belongs to the new source and runs as a command
        of its own with a time limit, so that nothing about Docker can hold
        the upgrade up. A server without such a site, or without Docker, gets
        no line at all, and a failure never stops the upgrade.
        """
        command = ['/usr/local/CyberCP/bin/python', '/usr/local/CyberCP/plogical/DockerSites.py', 'CheckN8NSites']
        try:
            check = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                     stdin=subprocess.DEVNULL, universal_newlines=True, cwd='/usr/local/CyberCP')
            try:
                output = check.communicate(timeout=120)[0]
            except subprocess.TimeoutExpired:
                check.kill()
                check.communicate()
                Upgrade.warn('The n8n sites were not checked: the check did not end within two minutes. '
                             'To run it by hand: ' + ' '.join(command))
                return

            # Only the lines of the report; anything else the command prints is not for the administrator.
            lines = [line.strip() for line in (output or '').splitlines() if line.strip().startswith('n8n site ')]

            for line in lines:
                Upgrade.stdOut('NOTICE: ' + line, 0)

            if lines:
                Upgrade.stdOut('NOTICE: The upgrade changed nothing on these n8n sites. To see this list again, '
                               'run: ' + ' '.join(command), 0)
        except Exception as error:
            try:
                Upgrade.warn('The n8n sites were not checked: ' + str(error))
            except Exception:
                pass

    @staticmethod
    def setupConnection(db=None):
        try:
            passFile = "/etc/cyberpanel/mysqlPassword"

            with open(passFile) as password_file:
                data = password_file.read()

            try:
                admin_connection = json.loads(data)
            except (TypeError, ValueError):
                admin_connection = None

            if isinstance(admin_connection, dict):
                connection_options = {
                    'host': admin_connection['mysqlhost'],
                    'port': int(admin_connection.get('mysqlport') or 3306),
                    'user': admin_connection['mysqluser'],
                    'passwd': admin_connection['mysqlpassword'],
                }
                if db is not None:
                    connection_options['db'] = db
                conn = mysql.connect(**connection_options)
            else:
                # Preserve the legacy local-database connection order for
                # existing installations whose password file is plain text.
                password = data.split('\n', 1)[0]

                if db == None:
                    conn = mysql.connect(user='root', passwd=password)
                else:
                    try:
                        conn = mysql.connect(db=db, user='root', passwd=password)
                    except:
                        try:
                            conn = mysql.connect(host='127.0.0.1', port=3307, db=db, user='root', passwd=password)
                        except:
                            dbUser = settings.DATABASES['default']['USER']
                            password = settings.DATABASES['default']['PASSWORD']
                            host = settings.DATABASES['default']['HOST']
                            port = settings.DATABASES['default']['PORT']

                            if port == '':
                                conn = mysql.connect(host=host, port=3306, db=db, user=dbUser, passwd=password)
                            else:
                                conn = mysql.connect(host=host, port=int(port), db=db, user=dbUser, passwd=password)

            cursor = conn.cursor()
            return conn, cursor

        except BaseException as msg:
            Upgrade.stdOut(str(msg))
            return 0, 0

    @staticmethod
    def checkDatabaseServerForDjango(os_release='/etc/os-release', python='/usr/local/CyberCP/bin/python'):
        """Stop before anything changes when this release's Django would refuse the database server.

        The panel would not start after such an upgrade. A server that keeps
        its Django is not checked; for one that would get Django 5.2, a database
        server whose version cannot be read stops the upgrade too.
        """
        version_id = ''
        try:
            with open(os_release) as source:
                for line in source:
                    if line.startswith('VERSION_ID='):
                        version_id = line.split('=', 1)[1].strip().strip('"\'')
                        break
        except OSError:
            pass
        # The interpreter that receives the release's requirements on an upgrade from the panel.
        try:
            answer = subprocess.run([python, '-I', '-c', 'import sys; print(sys.version_info[0], sys.version_info[1])'],
                                    stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                    universal_newlines=True, timeout=60, check=True).stdout.split()
            python_version = (int(answer[0]), int(answer[1]))
        except Exception:
            python_version = tuple(sys.version_info[:2])
        needs = release_django_database_needs(version_id, python_version)
        if needs is None:
            return None
        connection, cursor = Upgrade.setupConnection()
        if connection == 0:
            server_version = None
            reason = 'no connection with the account in /etc/cyberpanel/mysqlPassword'
        else:
            try:
                cursor.execute('SELECT VERSION()')
                server_version = str(cursor.fetchone()[0])
                reason = None
            except Exception as error:
                server_version, reason = None, str(error).splitlines()[0][:200] if str(error) else type(error).__name__
            finally:
                try:
                    connection.close()
                except Exception:
                    pass
        if server_version is not None:
            try:
                refusal = database_server_refusal(server_version, needs)
            except ValueError as error:
                reason = str(error)
            else:
                if refusal:
                    raise DatabaseServerRefused(refusal)
                Upgrade.stdOut('Database server %s accepted by the Django of this release.' % server_version, 0)
                return server_version
        raise DatabaseServerRefused(
            'Upgrade stopped before any change: this CyberPanel release moves the panel to Django 5.2, which '
            'needs MariaDB 10.5 or MySQL 8.0.11 or later, and the version of the panel database server could '
            'not be read (%s). Make sure the database server is running and reachable with the account in '
            '/etc/cyberpanel/mysqlPassword, then run this upgrade again. The server keeps its current '
            'CyberPanel version.' % reason)

    @staticmethod
    def waitForDatabaseReady(attempts=30, delay=2):
        """Wait for MariaDB before running post-upgrade database migrations."""
        for attempt in range(attempts):
            connection = None
            cursor = None

            try:
                connection, cursor = Upgrade.setupConnection()
                if connection != 0:
                    cursor.execute('SELECT 1')
                    cursor.fetchone()
                    Upgrade.stdOut('MariaDB is ready for post-upgrade migrations.', 0)
                    return 1
            except Exception:
                pass
            finally:
                if cursor not in (None, 0):
                    try:
                        cursor.close()
                    except Exception:
                        pass
                if connection not in (None, 0):
                    try:
                        connection.close()
                    except Exception:
                        pass

            if attempt + 1 < attempts:
                if attempt == 0:
                    Upgrade.stdOut('Waiting for MariaDB to accept connections...', 0)
                time.sleep(delay)

        Upgrade.stdOut(
            'MariaDB did not become ready; post-upgrade migrations were not run.',
            0,
        )
        return 0

    @staticmethod
    def getMachineIP():
        try:
            with open('/etc/cyberpanel/machineIP', 'r') as ip_file:
                return ip_file.readline().strip()
        except Exception:
            return ''

    @staticmethod
    def localCyberPanelDatabaseAccountHosts(database_host, machine_ip):
        """Return the MySQL accounts used by a local panel database."""
        if database_host in ('', 'localhost', '127.0.0.1', '::1'):
            # The installer creates both accounts so socket and TCP connections
            # keep working when a local service uses a different connection mode.
            return ('localhost', '127.0.0.1')
        if machine_ip and database_host == machine_ip:
            return (machine_ip,)
        return ()

    @staticmethod
    def repairLocalCyberPanelDatabaseAccess():
        """Restore the configured credentials for a local panel database."""
        connection = None

        try:
            database = settings.DATABASES['default']
            database_host = str(database.get('HOST') or '').strip()
            machine_ip = Upgrade.getMachineIP()
            account_hosts = Upgrade.localCyberPanelDatabaseAccountHosts(
                database_host, machine_ip,
            )

            if (database.get('NAME') != 'cyberpanel' or
                    database.get('USER') != 'cyberpanel' or
                    not database.get('PASSWORD') or not account_hosts):
                return 0

            connection, cursor = Upgrade.setupConnection()
            if connection == 0:
                return 0

            for account_host in account_hosts:
                cursor.execute(
                    'SELECT 1 FROM mysql.user WHERE User = %s AND Host = %s',
                    ('cyberpanel', account_host),
                )

                if cursor.fetchone():
                    cursor.execute(
                        'ALTER USER %s@%s IDENTIFIED BY %s',
                        ('cyberpanel', account_host, database['PASSWORD']),
                    )
                else:
                    cursor.execute(
                        'CREATE USER %s@%s IDENTIFIED BY %s',
                        ('cyberpanel', account_host, database['PASSWORD']),
                    )

                cursor.execute(
                    'GRANT ALL PRIVILEGES ON `cyberpanel`.* TO %s@%s',
                    ('cyberpanel', account_host),
                )
            cursor.execute('FLUSH PRIVILEGES')
            connection.close()
            return 1
        except Exception:
            if connection:
                try:
                    connection.close()
                except Exception:
                    pass
            Upgrade.stdOut(
                'Unable to verify the local CyberPanel database account during upgrade.',
                0,
            )
            return 0

    @staticmethod
    def applyFirewallMigrations():
        # Firewall source addresses must work even when mail services are absent.
        command = ('/usr/local/CyberPanel/bin/python /usr/local/CyberCP/manage.py '
                   'migrate firewall --noinput')
        return Upgrade.executioner(command, 'Firewall database migrations', 0)

    @staticmethod
    def applyLoginSystemMigrations():
        try:

            connection, cursor = Upgrade.setupConnection('cyberpanel')

            try:
                cursor.execute(
                    'CREATE TABLE `baseTemplate_cyberpanelcosmetic` (`id` integer AUTO_INCREMENT NOT NULL PRIMARY KEY, `MainDashboardCSS` longtext NOT NULL)')
            except:
                pass

            # AI Scanner Tables
            try:
                cursor.execute('''
                    CREATE TABLE `ai_scanner_settings` (
                        `id` integer AUTO_INCREMENT NOT NULL PRIMARY KEY,
                        `admin_id` integer NOT NULL UNIQUE,
                        `api_key` varchar(255) DEFAULT NULL,
                        `balance` decimal(10,4) NOT NULL DEFAULT 0.0000,
                        `is_payment_configured` bool NOT NULL DEFAULT 0,
                        `created_at` datetime(6) NOT NULL,
                        `updated_at` datetime(6) NOT NULL,
                        KEY `ai_scanner_settings_admin_id_idx` (`admin_id`),
                        CONSTRAINT `ai_scanner_settings_admin_id_fk` FOREIGN KEY (`admin_id`) 
                        REFERENCES `loginSystem_administrator` (`id`) ON DELETE CASCADE
                    )
                ''')
            except:
                pass

            try:
                cursor.execute('''
                    CREATE TABLE `ai_scanner_history` (
                        `id` integer AUTO_INCREMENT NOT NULL PRIMARY KEY,
                        `admin_id` integer NOT NULL,
                        `scan_id` varchar(100) NOT NULL UNIQUE,
                        `domain` varchar(255) NOT NULL,
                        `scan_type` varchar(20) NOT NULL DEFAULT 'full',
                        `status` varchar(20) NOT NULL DEFAULT 'pending',
                        `cost_usd` decimal(10,6) DEFAULT NULL,
                        `files_scanned` integer NOT NULL DEFAULT 0,
                        `issues_found` integer NOT NULL DEFAULT 0,
                        `findings_json` longtext DEFAULT NULL,
                        `summary_json` longtext DEFAULT NULL,
                        `error_message` longtext DEFAULT NULL,
                        `started_at` datetime(6) NOT NULL,
                        `completed_at` datetime(6) DEFAULT NULL,
                        KEY `ai_scanner_history_admin_id_idx` (`admin_id`),
                        KEY `ai_scanner_history_scan_id_idx` (`scan_id`),
                        KEY `ai_scanner_history_started_at_idx` (`started_at`),
                        CONSTRAINT `ai_scanner_history_admin_id_fk` FOREIGN KEY (`admin_id`) 
                        REFERENCES `loginSystem_administrator` (`id`) ON DELETE CASCADE
                    )
                ''')
            except:
                pass

            try:
                cursor.execute('''
                    CREATE TABLE `ai_scanner_file_tokens` (
                        `id` integer AUTO_INCREMENT NOT NULL PRIMARY KEY,
                        `token` varchar(100) NOT NULL UNIQUE,
                        `scan_history_id` integer NOT NULL,
                        `domain` varchar(255) NOT NULL,
                        `wp_path` varchar(500) NOT NULL,
                        `expires_at` datetime(6) NOT NULL,
                        `created_at` datetime(6) NOT NULL,
                        `is_active` bool NOT NULL DEFAULT 1,
                        KEY `ai_scanner_file_tokens_scan_history_id_idx` (`scan_history_id`),
                        KEY `ai_scanner_file_tokens_token_idx` (`token`),
                        CONSTRAINT `ai_scanner_file_tokens_scan_history_id_fk` FOREIGN KEY (`scan_history_id`) 
                        REFERENCES `ai_scanner_history` (`id`) ON DELETE CASCADE
                    )
                ''')
            except:
                pass

            try:
                cursor.execute('''
                    CREATE TABLE `ai_scanner_status_updates` (
                        `scan_id` varchar(100) NOT NULL PRIMARY KEY,
                        `phase` varchar(50) NOT NULL,
                        `progress` integer NOT NULL DEFAULT 0,
                        `current_file` longtext DEFAULT NULL,
                        `files_discovered` integer NOT NULL DEFAULT 0,
                        `files_scanned` integer NOT NULL DEFAULT 0,
                        `files_remaining` integer NOT NULL DEFAULT 0,
                        `threats_found` integer NOT NULL DEFAULT 0,
                        `critical_threats` integer NOT NULL DEFAULT 0,
                        `high_threats` integer NOT NULL DEFAULT 0,
                        `activity_description` longtext DEFAULT NULL,
                        `last_updated` datetime(6) NOT NULL,
                        `created_at` datetime(6) NOT NULL,
                        KEY `ai_scanner_status_updates_scan_id_last_updated_idx` (`scan_id`, `last_updated` DESC)
                    )
                ''')
            except:
                pass

            # AI Scanner Scheduled Scans Tables
            try:
                cursor.execute('''
                    CREATE TABLE `ai_scanner_scheduled_scans` (
                        `id` integer AUTO_INCREMENT NOT NULL PRIMARY KEY,
                        `admin_id` integer NOT NULL,
                        `name` varchar(200) NOT NULL,
                        `domains` longtext NOT NULL,
                        `frequency` varchar(20) NOT NULL DEFAULT 'weekly',
                        `scan_type` varchar(20) NOT NULL DEFAULT 'full',
                        `time_of_day` time NOT NULL,
                        `day_of_week` integer DEFAULT NULL,
                        `day_of_month` integer DEFAULT NULL,
                        `status` varchar(20) NOT NULL DEFAULT 'active',
                        `last_run` datetime(6) DEFAULT NULL,
                        `next_run` datetime(6) DEFAULT NULL,
                        `created_at` datetime(6) NOT NULL,
                        `updated_at` datetime(6) NOT NULL,
                        `email_notifications` bool NOT NULL DEFAULT 1,
                        `notification_emails` longtext NOT NULL DEFAULT '',
                        `notify_on_threats` bool NOT NULL DEFAULT 1,
                        `notify_on_completion` bool NOT NULL DEFAULT 0,
                        `notify_on_failure` bool NOT NULL DEFAULT 1,
                        KEY `ai_scanner_scheduled_scans_admin_id_idx` (`admin_id`),
                        KEY `ai_scanner_scheduled_scans_status_next_run_idx` (`status`, `next_run`),
                        CONSTRAINT `ai_scanner_scheduled_scans_admin_id_fk` FOREIGN KEY (`admin_id`) 
                        REFERENCES `loginSystem_administrator` (`id`) ON DELETE CASCADE
                    )
                ''')
            except:
                pass

            try:
                cursor.execute('''
                    CREATE TABLE `ai_scanner_scheduled_executions` (
                        `id` integer AUTO_INCREMENT NOT NULL PRIMARY KEY,
                        `scheduled_scan_id` integer NOT NULL,
                        `execution_time` datetime(6) NOT NULL,
                        `status` varchar(20) NOT NULL DEFAULT 'pending',
                        `domains_scanned` longtext NOT NULL DEFAULT '',
                        `total_scans` integer NOT NULL DEFAULT 0,
                        `successful_scans` integer NOT NULL DEFAULT 0,
                        `failed_scans` integer NOT NULL DEFAULT 0,
                        `total_cost` decimal(10,6) NOT NULL DEFAULT 0.000000,
                        `scan_ids` longtext NOT NULL DEFAULT '',
                        `error_message` longtext DEFAULT NULL,
                        `started_at` datetime(6) DEFAULT NULL,
                        `completed_at` datetime(6) DEFAULT NULL,
                        KEY `ai_scanner_scheduled_executions_scheduled_scan_id_idx` (`scheduled_scan_id`),
                        KEY `ai_scanner_scheduled_executions_execution_time_idx` (`execution_time` DESC),
                        CONSTRAINT `ai_scanner_scheduled_executions_scheduled_scan_id_fk` FOREIGN KEY (`scheduled_scan_id`)
                        REFERENCES `ai_scanner_scheduled_scans` (`id`) ON DELETE CASCADE
                    )
                ''')
            except:
                pass

            # AI Scanner File Operation Audit Tables
            try:
                cursor.execute('''
                    CREATE TABLE `scanner_file_operations` (
                        `id` integer AUTO_INCREMENT NOT NULL PRIMARY KEY,
                        `scan_id` varchar(255) NOT NULL,
                        `operation` varchar(20) NOT NULL,
                        `file_path` varchar(500) NOT NULL,
                        `backup_path` varchar(500) DEFAULT NULL,
                        `success` bool NOT NULL DEFAULT 0,
                        `error_message` longtext DEFAULT NULL,
                        `ip_address` varchar(45) DEFAULT NULL,
                        `user_agent` varchar(255) DEFAULT NULL,
                        `created_at` datetime(6) NOT NULL,
                        KEY `scanner_file_operations_scan_id_idx` (`scan_id`),
                        KEY `scanner_file_operations_created_at_idx` (`created_at`),
                        KEY `scanner_file_operations_scan_created_idx` (`scan_id`, `created_at`)
                    )
                ''')
            except:
                pass

            try:
                cursor.execute('''
                    CREATE TABLE `scanner_api_rate_limits` (
                        `id` integer AUTO_INCREMENT NOT NULL PRIMARY KEY,
                        `scan_id` varchar(255) NOT NULL,
                        `endpoint` varchar(100) NOT NULL,
                        `request_count` integer NOT NULL DEFAULT 0,
                        `last_request_at` datetime(6) NOT NULL,
                        UNIQUE KEY `scanner_api_rate_limits_scan_endpoint_unique` (`scan_id`, `endpoint`),
                        KEY `scanner_api_rate_limits_scan_endpoint_idx` (`scan_id`, `endpoint`)
                    )
                ''')
            except:
                pass

            # CyberMail Email Delivery Tables
            try:
                cursor.execute('''
                    CREATE TABLE `cybermail_accounts` (
                        `id` integer AUTO_INCREMENT NOT NULL PRIMARY KEY,
                        `admin_id` integer NOT NULL UNIQUE,
                        `platform_account_id` integer DEFAULT NULL,
                        `api_key` varchar(255) NOT NULL DEFAULT '',
                        `email` varchar(255) NOT NULL DEFAULT '',
                        `plan_name` varchar(100) NOT NULL DEFAULT 'Free',
                        `plan_slug` varchar(50) NOT NULL DEFAULT 'free',
                        `emails_per_month` integer NOT NULL DEFAULT 15000,
                        `is_connected` bool NOT NULL DEFAULT 0,
                        `relay_enabled` bool NOT NULL DEFAULT 0,
                        `smtp_credential_id` integer DEFAULT NULL,
                        `smtp_username` varchar(255) NOT NULL DEFAULT '',
                        `smtp_host` varchar(255) NOT NULL DEFAULT 'mail.cyberpersons.com',
                        `smtp_port` integer NOT NULL DEFAULT 587,
                        `created_at` datetime(6) NOT NULL,
                        `updated_at` datetime(6) NOT NULL,
                        CONSTRAINT `cybermail_accounts_admin_id_fk` FOREIGN KEY (`admin_id`)
                        REFERENCES `loginSystem_administrator` (`id`) ON DELETE CASCADE
                    )
                ''')
            except:
                pass

            try:
                cursor.execute('''
                    CREATE TABLE `cybermail_domains` (
                        `id` integer AUTO_INCREMENT NOT NULL PRIMARY KEY,
                        `account_id` integer NOT NULL,
                        `domain` varchar(255) NOT NULL DEFAULT '',
                        `platform_domain_id` integer DEFAULT NULL,
                        `status` varchar(50) NOT NULL DEFAULT 'pending',
                        `spf_verified` bool NOT NULL DEFAULT 0,
                        `dkim_verified` bool NOT NULL DEFAULT 0,
                        `dmarc_verified` bool NOT NULL DEFAULT 0,
                        `dns_configured` bool NOT NULL DEFAULT 0,
                        `created_at` datetime(6) NOT NULL,
                        KEY `cybermail_domains_account_id_idx` (`account_id`),
                        CONSTRAINT `cybermail_domains_account_id_fk` FOREIGN KEY (`account_id`)
                        REFERENCES `cybermail_accounts` (`id`) ON DELETE CASCADE
                    )
                ''')
            except:
                pass

            try:
                cursor.execute(
                    'CREATE TABLE `loginSystem_acl` (`id` integer AUTO_INCREMENT NOT NULL PRIMARY KEY, `name` varchar(50) NOT NULL UNIQUE, `adminStatus` integer NOT NULL DEFAULT 0, `versionManagement` integer NOT NULL DEFAULT 0, `createNewUser` integer NOT NULL DEFAULT 0, `deleteUser` integer NOT NULL DEFAULT 0, `resellerCenter` integer NOT NULL DEFAULT 0, `changeUserACL` integer NOT NULL DEFAULT 0, `createWebsite` integer NOT NULL DEFAULT 0, `modifyWebsite` integer NOT NULL DEFAULT 0, `suspendWebsite` integer NOT NULL DEFAULT 0, `deleteWebsite` integer NOT NULL DEFAULT 0, `createPackage` integer NOT NULL DEFAULT 0, `deletePackage` integer NOT NULL DEFAULT 0, `modifyPackage` integer NOT NULL DEFAULT 0, `createDatabase` integer NOT NULL DEFAULT 0, `deleteDatabase` integer NOT NULL DEFAULT 0, `listDatabases` integer NOT NULL DEFAULT 0, `createNameServer` integer NOT NULL DEFAULT 0, `createDNSZone` integer NOT NULL DEFAULT 0, `deleteZone` integer NOT NULL DEFAULT 0, `addDeleteRecords` integer NOT NULL DEFAULT 0, `createEmail` integer NOT NULL DEFAULT 0, `deleteEmail` integer NOT NULL DEFAULT 0, `emailForwarding` integer NOT NULL DEFAULT 0, `changeEmailPassword` integer NOT NULL DEFAULT 0, `dkimManager` integer NOT NULL DEFAULT 0, `createFTPAccount` integer NOT NULL DEFAULT 0, `deleteFTPAccount` integer NOT NULL DEFAULT 0, `listFTPAccounts` integer NOT NULL DEFAULT 0, `createBackup` integer NOT NULL DEFAULT 0, `restoreBackup` integer NOT NULL DEFAULT 0, `addDeleteDestinations` integer NOT NULL DEFAULT 0, `scheduleBackups` integer NOT NULL DEFAULT 0, `remoteBackups` integer NOT NULL DEFAULT 0, `manageSSL` integer NOT NULL DEFAULT 0, `hostnameSSL` integer NOT NULL DEFAULT 0, `mailServerSSL` integer NOT NULL DEFAULT 0)')
            except:
                pass

            try:
                cursor.execute('ALTER TABLE loginSystem_administrator ADD token varchar(500)')
            except:
                pass

            try:
                cursor.execute("ALTER TABLE loginSystem_administrator ADD secretKey varchar(50) DEFAULT 'None'")
            except:
                pass

            try:
                cursor.execute('alter table databases_databases drop index dbUser;')
            except:
                pass

            try:
                cursor.execute("ALTER TABLE loginSystem_administrator ADD state varchar(15) DEFAULT 'ACTIVE'")
            except:
                pass

            try:
                cursor.execute('ALTER TABLE loginSystem_administrator ADD securityLevel integer DEFAULT 1')
            except:
                pass

            Upgrade.ensureAdministratorDefaultSiteColumn(connection, cursor)
            from plogical.schemaMigration import ensure_child_domain_state
            ensure_child_domain_state(connection, cursor)

            try:
                cursor.execute('ALTER TABLE loginSystem_administrator ADD twoFA integer DEFAULT 0')
            except:
                pass

            try:
                cursor.execute('ALTER TABLE loginSystem_administrator ADD api integer')
            except:
                pass

            try:
                cursor.execute('ALTER TABLE loginSystem_administrator ADD acl_id integer')
            except:
                pass
            try:
                cursor.execute(
                    'ALTER TABLE loginSystem_administrator ADD FOREIGN KEY (acl_id) REFERENCES loginSystem_acl(id)')
            except:
                pass

            try:
                cursor.execute("insert into loginSystem_acl (id, name, adminStatus) values (1,'admin',1)")
            except:
                pass

            try:
                cursor.execute(
                    "insert into loginSystem_acl (id, name, adminStatus, createNewUser, deleteUser, createWebsite, resellerCenter, modifyWebsite, suspendWebsite, deleteWebsite, createPackage, deletePackage, modifyPackage, createNameServer, restoreBackup) values (2,'reseller',0,1,1,1,1,1,1,1,1,1,1,1,1)")
            except:
                pass
            try:
                cursor.execute(
                    "insert into loginSystem_acl (id, name, createDatabase, deleteDatabase, listDatabases, createDNSZone, deleteZone, addDeleteRecords, createEmail, deleteEmail, emailForwarding, changeEmailPassword, dkimManager, createFTPAccount, deleteFTPAccount, listFTPAccounts, createBackup, manageSSL) values (3,'user', 1,1,1,1,1,1,1,1,1,1,1,1,1,1,1,1)")
            except:
                pass

            try:
                cursor.execute("UPDATE loginSystem_administrator SET  acl_id = 1 where userName = 'admin'")
            except:
                pass

            try:
                cursor.execute('ALTER TABLE loginSystem_acl ADD config longtext')
            except:
                pass

            try:
                cursor.execute("UPDATE loginSystem_acl SET config = '%s' where name = 'admin'" % (Upgrade.AdminACL))
            except BaseException as msg:
                print(str(msg))
                try:
                    import sleep
                except:
                    from time import sleep
                from time import sleep
                sleep(10)

            try:
                cursor.execute(
                    "UPDATE loginSystem_acl SET config = '%s' where name = 'reseller'" % (Upgrade.ResellerACL))
            except:
                pass

            try:
                cursor.execute("UPDATE loginSystem_acl SET config = '%s' where name = 'user'" % (Upgrade.UserACL))
            except:
                pass

            try:
                cursor.execute("alter table loginSystem_administrator drop initUserAccountsLimit")
            except:
                pass

            try:
                cursor.execute(
                    "CREATE TABLE `websiteFunctions_aliasdomains` (`id` integer AUTO_INCREMENT NOT NULL PRIMARY KEY, `aliasDomain` varchar(75) NOT NULL)")
            except:
                pass
            try:
                cursor.execute("ALTER TABLE `websiteFunctions_aliasdomains` ADD COLUMN `master_id` integer NOT NULL")
            except:
                pass
            try:
                cursor.execute(
                    "ALTER TABLE `websiteFunctions_aliasdomains` ADD CONSTRAINT `websiteFunctions_ali_master_id_726c433d_fk_websiteFu` FOREIGN KEY (`master_id`) REFERENCES `websiteFunctions_websites` (`id`)")
            except:
                pass

            try:
                cursor.execute('ALTER TABLE websiteFunctions_websites ADD config longtext')
            except:
                pass

            try:
                cursor.execute("ALTER TABLE websiteFunctions_websites MODIFY externalApp varchar(30)")
            except:
                pass

            try:
                cursor.execute("ALTER TABLE emailMarketing_smtphosts MODIFY userName varchar(200)")
            except:
                pass

            try:
                cursor.execute("ALTER TABLE emailMarketing_smtphosts MODIFY password varchar(200)")
            except:
                pass

            try:
                cursor.execute("ALTER TABLE websiteFunctions_backups MODIFY fileName varchar(200)")
            except:
                pass

            try:
                cursor.execute("ALTER TABLE loginSystem_acl ADD COLUMN listUsers INT DEFAULT 0;")
            except:
                pass

            try:
                cursor.execute("ALTER TABLE loginSystem_acl ADD COLUMN listEmails INT DEFAULT 1;")
            except:
                pass

            try:
                cursor.execute("ALTER TABLE loginSystem_acl ADD COLUMN listPackages INT DEFAULT 0;")
            except:
                pass

            query = """CREATE TABLE `websiteFunctions_normalbackupdests` (
  `id` int(11) NOT NULL AUTO_INCREMENT,
  `name` varchar(25) NOT NULL,
  `config` longtext NOT NULL,
  PRIMARY KEY (`id`)
)"""
            try:
                cursor.execute(query)
            except:
                pass

            query = """CREATE TABLE `cloudAPI_wpdeployments` (
  `id` int(11) NOT NULL AUTO_INCREMENT,
  `config` longtext NOT NULL,
  `owner_id` int(11) NOT NULL,
  PRIMARY KEY (`id`),
  KEY `cloudAPI_wpdeploymen_owner_id_506ddf01_fk_websiteFu` (`owner_id`),
  CONSTRAINT `cloudAPI_wpdeploymen_owner_id_506ddf01_fk_websiteFu` FOREIGN KEY (`owner_id`) REFERENCES `websiteFunctions_websites` (`id`)
)"""

            try:
                cursor.execute(query)
            except:
                pass

            query = """CREATE TABLE `websiteFunctions_normalbackupjobs` (
  `id` int(11) NOT NULL AUTO_INCREMENT,
  `name` varchar(25) NOT NULL,
  `config` longtext NOT NULL,
  `owner_id` int(11) NOT NULL,
  PRIMARY KEY (`id`),
  KEY `websiteFunctions_nor_owner_id_3a7a13db_fk_websiteFu` (`owner_id`),
  CONSTRAINT `websiteFunctions_nor_owner_id_3a7a13db_fk_websiteFu` FOREIGN KEY (`owner_id`) REFERENCES `websiteFunctions_normalbackupdests` (`id`)
)"""

            try:
                cursor.execute(query)
            except:
                pass

            query = """CREATE TABLE `websiteFunctions_normalbackupsites` (
  `id` int(11) NOT NULL AUTO_INCREMENT,
  `domain_id` int(11) NOT NULL,
  `owner_id` int(11) NOT NULL,
  PRIMARY KEY (`id`),
  KEY `websiteFunctions_nor_domain_id_c03362bc_fk_websiteFu` (`domain_id`),
  KEY `websiteFunctions_nor_owner_id_c6ece6cc_fk_websiteFu` (`owner_id`),
  CONSTRAINT `websiteFunctions_nor_domain_id_c03362bc_fk_websiteFu` FOREIGN KEY (`domain_id`) REFERENCES `websiteFunctions_websites` (`id`),
  CONSTRAINT `websiteFunctions_nor_owner_id_c6ece6cc_fk_websiteFu` FOREIGN KEY (`owner_id`) REFERENCES `websiteFunctions_normalbackupjobs` (`id`)
)"""

            try:
                cursor.execute(query)
            except:
                pass

            query = """CREATE TABLE `websiteFunctions_normalbackupjoblogs` (
  `id` int(11) NOT NULL AUTO_INCREMENT,
  `status` int(11) NOT NULL,
  `message` longtext NOT NULL,
  `owner_id` int(11) NOT NULL,
  PRIMARY KEY (`id`),
  KEY `websiteFunctions_nor_owner_id_69403e73_fk_websiteFu` (`owner_id`),
  CONSTRAINT `websiteFunctions_nor_owner_id_69403e73_fk_websiteFu` FOREIGN KEY (`owner_id`) REFERENCES `websiteFunctions_normalbackupjobs` (`id`)
)"""

            try:
                cursor.execute(query)
            except:
                pass

            try:
                cursor.execute('ALTER TABLE e_users ADD DiskUsage varchar(200)')
            except:
                pass

            try:
                cursor.execute(
                    'CREATE TABLE `websiteFunctions_wpplugins` (`id` integer AUTO_INCREMENT NOT NULL PRIMARY KEY, `Name` varchar(255) NOT NULL, `config` longtext NOT NULL, `owner_id` integer NOT NULL)')
            except:
                pass

            try:
                cursor.execute(
                    'ALTER TABLE `websiteFunctions_wpplugins` ADD CONSTRAINT `websiteFunctions_wpp_owner_id_493a02c7_fk_loginSyst` FOREIGN KEY (`owner_id`) REFERENCES `loginSystem_administrator` (`id`)')
            except:
                pass

            try:
                cursor.execute(
                    'CREATE TABLE `websiteFunctions_wpsites` (`id` integer AUTO_INCREMENT NOT NULL PRIMARY KEY, `title` varchar(255) NOT NULL, `path` varchar(255) NOT NULL, `FinalURL` varchar(255) NOT NULL, `AutoUpdates` varchar(100) NOT NULL, `PluginUpdates` varchar(15) NOT NULL, `ThemeUpdates` varchar(15) NOT NULL, `date` datetime(6) NOT NULL, `WPLockState` integer NOT NULL, `owner_id` integer NOT NULL)')
            except:
                pass

            try:
                cursor.execute(
                    'ALTER TABLE `websiteFunctions_wpsites` ADD CONSTRAINT `websiteFunctions_wps_owner_id_6d67df2a_fk_websiteFu` FOREIGN KEY (`owner_id`) REFERENCES `websiteFunctions_websites` (`id`)')
            except:
                pass

            try:
                cursor.execute(
                    'CREATE TABLE `websiteFunctions_wpstaging` (`id` integer AUTO_INCREMENT NOT NULL PRIMARY KEY, `owner_id` integer NOT NULL, `wpsite_id` integer NOT NULL)')
            except:
                pass

            try:
                cursor.execute(
                    'ALTER TABLE `websiteFunctions_wpstaging` ADD CONSTRAINT `websiteFunctions_wps_owner_id_543d8aec_fk_websiteFu` FOREIGN KEY (`owner_id`) REFERENCES `websiteFunctions_wpsites` (`id`);')
            except:
                pass

            try:
                cursor.execute(
                    'ALTER TABLE `websiteFunctions_wpstaging` ADD CONSTRAINT `websiteFunctions_wps_wpsite_id_82843593_fk_websiteFu` FOREIGN KEY (`wpsite_id`) REFERENCES `websiteFunctions_wpsites` (`id`)')
            except:
                pass

            try:
                cursor.execute(
                    "CREATE TABLE `websiteFunctions_wpsitesbackup` (`id` integer AUTO_INCREMENT NOT NULL PRIMARY KEY, `WPSiteID` integer NOT NULL, `WebsiteID` integer NOT NULL, `config` longtext NOT NULL, `owner_id` integer NOT NULL); ")
            except:
                pass

            try:
                cursor.execute(
                    "ALTER TABLE `websiteFunctions_wpsitesbackup` ADD CONSTRAINT `websiteFunctions_wps_owner_id_8a8dd0c5_fk_loginSyst` FOREIGN KEY (`owner_id`) REFERENCES `loginSystem_administrator` (`id`); ")
            except:
                pass

            query = """CREATE TABLE `websiteFunctions_remotebackupconfig` (
  `id` int(11) NOT NULL AUTO_INCREMENT,
  `configtype` varchar(255) NOT NULL,
  `config` longtext NOT NULL,
  `owner_id` int(11) NOT NULL,
  PRIMARY KEY (`id`)
)"""
            try:
                cursor.execute(query)
            except:
                pass

            query = """CREATE TABLE `websiteFunctions_remotebackupschedule` (
  `id` int(11) NOT NULL AUTO_INCREMENT,
  `Name` varchar(255) NOT NULL,
  `timeintervel` varchar(200) NOT NULL,
  `fileretention` varchar(200) NOT NULL,
  `lastrun` varchar(200) NOT NULL,
  `config` longtext NOT NULL,
  `RemoteBackupConfig_id` int(11) NOT NULL,
  PRIMARY KEY (`id`),
  KEY `websiteFunctions_rem_RemoteBackupConfig_i_224c46fb_fk_websiteFu` (`RemoteBackupConfig_id`),
  CONSTRAINT `websiteFunctions_rem_RemoteBackupConfig_i_224c46fb_fk_websiteFu` FOREIGN KEY (`RemoteBackupConfig_id`) REFERENCES `websiteFunctions_remotebackupconfig` (`id`)
)"""
            try:
                cursor.execute(query)
            except:
                pass

            query = """CREATE TABLE `websiteFunctions_remotebackupsites` (
  `id` int(11) NOT NULL AUTO_INCREMENT,
  `WPsites` int(11) DEFAULT NULL,
  `database` int(11) DEFAULT NULL,
  `owner_id` int(11) NOT NULL,
  PRIMARY KEY (`id`),
  KEY `websiteFunctions_rem_owner_id_d6c4475a_fk_websiteFu` (`owner_id`),
  CONSTRAINT `websiteFunctions_rem_owner_id_d6c4475a_fk_websiteFu` FOREIGN KEY (`owner_id`) REFERENCES `websiteFunctions_remotebackupschedule` (`id`)
)"""
            try:
                cursor.execute(query)
            except:
                pass

            query = """
CREATE TABLE `websiteFunctions_backupsv2` (`id` integer AUTO_INCREMENT NOT NULL PRIMARY KEY, `fileName` varchar(255) NOT NULL, `status` integer NOT NULL, `timeStamp` varchar(255) NOT NULL, `BasePath` longtext NOT NULL, `website_id` integer NOT NULL);            
"""
            try:
                cursor.execute(query)
            except:
                pass

            query = "ALTER TABLE `websiteFunctions_backupsv2` ADD CONSTRAINT `websiteFunctions_bac_website_id_3a777e68_fk_websiteFu` FOREIGN KEY (`website_id`) REFERENCES `websiteFunctions_websites` (`id`);"

            try:
                cursor.execute(query)
            except:
                pass

            query = "ALTER TABLE `websiteFunctions_backupslogsv2` ADD CONSTRAINT `websiteFunctions_bac_owner_id_9e884ff9_fk_websiteFu` FOREIGN KEY (`owner_id`) REFERENCES `websiteFunctions_backupsv2` (`id`);"

            try:
                cursor.execute(query)
            except:
                pass

            query = "CREATE TABLE `websiteFunctions_backupslogsv2` (`id` integer AUTO_INCREMENT NOT NULL PRIMARY KEY, `timeStamp` varchar(255) NOT NULL, `message` longtext NOT NULL, `owner_id` integer NOT NULL);"

            try:
                cursor.execute(query)
            except:
                pass

            query = "ALTER TABLE `websiteFunctions_backupslogsv2` ADD CONSTRAINT `websiteFunctions_bac_owner_id_9e884ff9_fk_websiteFu` FOREIGN KEY (`owner_id`) REFERENCES `websiteFunctions_backupsv2` (`id`);"

            try:
                cursor.execute(query)
            except:
                pass

            try:
                cursor.execute("ALTER TABLE websiteFunctions_websites ADD COLUMN BackupLock INT DEFAULT 0;")
            except:
                pass

            ### update ftp issue for ubuntu 22

            try:
                cursor.execute(
                    'ALTER TABLE `users` CHANGE `Password` `Password` VARCHAR(255) CHARACTER SET utf8mb3 COLLATE utf8mb3_general_ci NOT NULL; ')
            except:
                pass

            query = "CREATE TABLE `IncBackups_oneclickbackups` (`id` integer AUTO_INCREMENT NOT NULL PRIMARY KEY, `planName` varchar(100) NOT NULL, `months` varchar(100) NOT NULL, `price` varchar(100) NOT NULL, `customer` varchar(255) NOT NULL, `subscription` varchar(255) NOT NULL UNIQUE, `sftpUser` varchar(100) NOT NULL, `config` longtext NOT NULL, `date` datetime(6) NOT NULL, `state` integer NOT NULL, `owner_id` integer NOT NULL);"
            try:
                cursor.execute(query)
            except:
                pass

            query = 'ALTER TABLE `IncBackups_oneclickbackups` ADD CONSTRAINT `IncBackups_oneclickb_owner_id_7b4250a4_fk_loginSyst` FOREIGN KEY (`owner_id`) REFERENCES `loginSystem_administrator` (`id`);'
            try:
                cursor.execute(query)
            except:
                pass

            if Upgrade.FindOperatingSytem() in (Ubuntu22, Ubuntu24, Ubuntu26):
                ### If ftp not installed then upgrade will fail so this command should not do exit

                command = "sed -i 's/MYSQLCrypt md5/MYSQLCrypt crypt/g' /etc/pure-ftpd/db/mysql.conf"
                Upgrade.executioner(command, command, 0)

                command = "systemctl restart pure-ftpd-mysql.service"
                Upgrade.executioner(command, command, 0)

            # FTP passwords are stored as SHA-512 crypt hashes on AlmaLinux 9 and later too,
            # and "Reset FTP" left "MYSQLCrypt md5" there: Pure-FTPd refused every FTP login.
            # The line was corrected here for AlmaLinux 9 only and without a restart, so a
            # running Pure-FTPd went on refusing them. Now it is corrected wherever such
            # hashes are stored, and Pure-FTPd is restarted only when the line changed.
            try:
                from plogical.processUtilities import ProcessUtilities
                from plogical.ftpConfiguration import match_password_setting, stores_crypt_passwords
                match_password_setting(stores_crypt_passwords(ProcessUtilities),
                                       log=lambda message: Upgrade.stdOut(message, 0))
            except Exception as error:
                Upgrade.warn('The FTP password setting was not checked: ' + str(error))

            try:
                connection.close()
            except:
                pass

        except OSError as msg:
            Upgrade.stdOut(str(msg) + " [applyLoginSystemMigrations]")

    @staticmethod
    def s3BackupMigrations():
        try:

            connection, cursor = Upgrade.setupConnection('cyberpanel')

            query = """CREATE TABLE `s3Backups_backupplan` (
  `id` int(11) NOT NULL AUTO_INCREMENT,
  `name` varchar(50) NOT NULL,
  `bucket` varchar(50) NOT NULL,
  `freq` varchar(50) NOT NULL,
  `retention` int(11) NOT NULL,
  `type` varchar(5) NOT NULL,
  `lastRun` varchar(50) NOT NULL,
  `owner_id` int(11) NOT NULL,
  PRIMARY KEY (`id`),
  UNIQUE KEY `name` (`name`),
  KEY `s3Backups_backupplan_owner_id_7d058ced_fk_loginSyst` (`owner_id`),
  CONSTRAINT `s3Backups_backupplan_owner_id_7d058ced_fk_loginSyst` FOREIGN KEY (`owner_id`) REFERENCES `loginSystem_administrator` (`id`)
)"""

            try:
                cursor.execute(query)
            except:
                pass

            try:
                cursor.execute('ALTER TABLE s3Backups_backupplan ADD config longtext')
            except:
                pass

            query = """CREATE TABLE `s3Backups_websitesinplan` (
  `id` int(11) NOT NULL AUTO_INCREMENT,
  `domain` varchar(100) NOT NULL,
  `owner_id` int(11) NOT NULL,
  PRIMARY KEY (`id`),
  KEY `s3Backups_websitesin_owner_id_0e9a4fe3_fk_s3Backups` (`owner_id`),
  CONSTRAINT `s3Backups_websitesin_owner_id_0e9a4fe3_fk_s3Backups` FOREIGN KEY (`owner_id`) REFERENCES `s3Backups_backupplan` (`id`)
)"""

            try:
                cursor.execute(query)
            except:
                pass

            query = """CREATE TABLE `s3Backups_backuplogs` (
  `id` int(11) NOT NULL AUTO_INCREMENT,
  `timeStamp` varchar(200) NOT NULL,
  `level` varchar(5) NOT NULL,
  `msg` varchar(500) NOT NULL,
  `owner_id` int(11) NOT NULL,
  PRIMARY KEY (`id`),
  KEY `s3Backups_backuplogs_owner_id_7b4653af_fk_s3Backups` (`owner_id`),
  CONSTRAINT `s3Backups_backuplogs_owner_id_7b4653af_fk_s3Backups` FOREIGN KEY (`owner_id`) REFERENCES `s3Backups_backupplan` (`id`)
)"""

            try:
                cursor.execute(query)
            except:
                pass

            query = """CREATE TABLE `s3Backups_backupplando` (
  `id` int(11) NOT NULL AUTO_INCREMENT,
  `name` varchar(50) NOT NULL,
  `bucket` varchar(50) NOT NULL,
  `freq` varchar(50) NOT NULL,
  `retention` int(11) NOT NULL,
  `type` varchar(5) NOT NULL,
  `region` varchar(5) NOT NULL,
  `lastRun` varchar(50) NOT NULL,
  `owner_id` int(11) NOT NULL,
  PRIMARY KEY (`id`),
  UNIQUE KEY `name` (`name`),
  KEY `s3Backups_backupplan_owner_id_1a3ec86d_fk_loginSyst` (`owner_id`),
  CONSTRAINT `s3Backups_backupplan_owner_id_1a3ec86d_fk_loginSyst` FOREIGN KEY (`owner_id`) REFERENCES `loginSystem_administrator` (`id`)
)"""

            try:
                cursor.execute(query)
            except:
                pass

            query = """CREATE TABLE `s3Backups_websitesinplando` (
  `id` int(11) NOT NULL AUTO_INCREMENT,
  `domain` varchar(100) NOT NULL,
  `owner_id` int(11) NOT NULL,
  PRIMARY KEY (`id`),
  KEY `s3Backups_websitesin_owner_id_cef3ea04_fk_s3Backups` (`owner_id`),
  CONSTRAINT `s3Backups_websitesin_owner_id_cef3ea04_fk_s3Backups` FOREIGN KEY (`owner_id`) REFERENCES `s3Backups_backupplando` (`id`)
)"""

            try:
                cursor.execute(query)
            except:
                pass

            query = """CREATE TABLE `s3Backups_backuplogsdo` (
  `id` int(11) NOT NULL AUTO_INCREMENT,
  `timeStamp` varchar(200) NOT NULL,
  `level` varchar(5) NOT NULL,
  `msg` varchar(500) NOT NULL,
  `owner_id` int(11) NOT NULL,
  PRIMARY KEY (`id`),
  KEY `s3Backups_backuplogs_owner_id_c7cb5872_fk_s3Backups` (`owner_id`),
  CONSTRAINT `s3Backups_backuplogs_owner_id_c7cb5872_fk_s3Backups` FOREIGN KEY (`owner_id`) REFERENCES `s3Backups_backupplando` (`id`)
)"""

            try:
                cursor.execute(query)
            except:
                pass

            ##

            query = """CREATE TABLE `s3Backups_minionodes` (
  `id` int(11) NOT NULL AUTO_INCREMENT,
  `endPointURL` varchar(200) NOT NULL,
  `accessKey` varchar(200) NOT NULL,
  `secretKey` varchar(200) NOT NULL,
  `owner_id` int(11) NOT NULL,
  PRIMARY KEY (`id`),
  UNIQUE KEY `endPointURL` (`endPointURL`),
  UNIQUE KEY `accessKey` (`accessKey`),
  KEY `s3Backups_minionodes_owner_id_e50993d9_fk_loginSyst` (`owner_id`),
  CONSTRAINT `s3Backups_minionodes_owner_id_e50993d9_fk_loginSyst` FOREIGN KEY (`owner_id`) REFERENCES `loginSystem_administrator` (`id`)
)"""

            try:
                cursor.execute(query)
            except:
                pass

            query = """CREATE TABLE `s3Backups_backupplanminio` (
  `id` int(11) NOT NULL AUTO_INCREMENT,
  `name` varchar(50) NOT NULL,
  `freq` varchar(50) NOT NULL,
  `retention` int(11) NOT NULL,
  `lastRun` varchar(50) NOT NULL,
  `minioNode_id` int(11) NOT NULL,
  `owner_id` int(11) NOT NULL,
  PRIMARY KEY (`id`),
  UNIQUE KEY `name` (`name`),
  KEY `s3Backups_backupplan_minioNode_id_a4eaf917_fk_s3Backups` (`minioNode_id`),
  KEY `s3Backups_backupplan_owner_id_d6830e67_fk_loginSyst` (`owner_id`),
  CONSTRAINT `s3Backups_backupplan_minioNode_id_a4eaf917_fk_s3Backups` FOREIGN KEY (`minioNode_id`) REFERENCES `s3Backups_minionodes` (`id`),
  CONSTRAINT `s3Backups_backupplan_owner_id_d6830e67_fk_loginSyst` FOREIGN KEY (`owner_id`) REFERENCES `loginSystem_administrator` (`id`)
)"""

            try:
                cursor.execute(query)
            except:
                pass

            query = """CREATE TABLE `s3Backups_websitesinplanminio` (
  `id` int(11) NOT NULL AUTO_INCREMENT,
  `domain` varchar(100) NOT NULL,
  `owner_id` int(11) NOT NULL,
  PRIMARY KEY (`id`),
  KEY `s3Backups_websitesin_owner_id_224ce049_fk_s3Backups` (`owner_id`),
  CONSTRAINT `s3Backups_websitesin_owner_id_224ce049_fk_s3Backups` FOREIGN KEY (`owner_id`) REFERENCES `s3Backups_backupplanminio` (`id`)
)"""

            try:
                cursor.execute(query)
            except:
                pass

            query = """CREATE TABLE `s3Backups_backuplogsminio` (
  `id` int(11) NOT NULL AUTO_INCREMENT,
  `timeStamp` varchar(200) NOT NULL,
  `level` varchar(5) NOT NULL,
  `msg` varchar(500) NOT NULL,
  `owner_id` int(11) NOT NULL,
  PRIMARY KEY (`id`),
  KEY `s3Backups_backuplogs_owner_id_f19e1736_fk_s3Backups` (`owner_id`),
  CONSTRAINT `s3Backups_backuplogs_owner_id_f19e1736_fk_s3Backups` FOREIGN KEY (`owner_id`) REFERENCES `s3Backups_backupplanminio` (`id`)
)"""

            try:
                cursor.execute(query)
            except:
                pass

            try:
                connection.close()
            except:
                pass

        except OSError as msg:
            Upgrade.stdOut(str(msg) + " [applyLoginSystemMigrations]")

    @staticmethod
    def mailServerMigrations():
        try:
            connection, cursor = Upgrade.setupConnection('cyberpanel')

            try:
                cursor.execute(
                    'ALTER TABLE `e_domains` ADD COLUMN `childOwner_id` integer')
            except:
                pass

            try:
                cursor.execute(
                    'ALTER TABLE e_users ADD mail varchar(200)')
            except:
                pass

            try:
                cursor.execute(
                    'ALTER TABLE e_users MODIFY password varchar(200)')
            except:
                pass

            try:
                cursor.execute(
                    'ALTER TABLE e_forwardings DROP PRIMARY KEY;ALTER TABLE e_forwardings ADD id INT AUTO_INCREMENT PRIMARY KEY')
            except:
                pass

            query = """CREATE TABLE `emailPremium_domainlimits` (
  `id` int(11) NOT NULL AUTO_INCREMENT,
  `limitStatus` int(11) NOT NULL,
  `monthlyLimit` int(11) NOT NULL,
  `monthlyUsed` int(11) NOT NULL,
  `domain_id` varchar(50) NOT NULL,
  PRIMARY KEY (`id`),
  KEY `emailPremium_domainlimits_domain_id_303ab297_fk_e_domains_domain` (`domain_id`),
  CONSTRAINT `emailPremium_domainlimits_domain_id_303ab297_fk_e_domains_domain` FOREIGN KEY (`domain_id`) REFERENCES `e_domains` (`domain`)
)"""
            try:
                cursor.execute(query)
            except:
                pass

            query = """CREATE TABLE `emailPremium_emaillimits` (
  `id` int(11) NOT NULL AUTO_INCREMENT,
  `limitStatus` int(11) NOT NULL,
  `monthlyLimits` int(11) NOT NULL,
  `monthlyUsed` int(11) NOT NULL,
  `hourlyLimit` int(11) NOT NULL,
  `hourlyUsed` int(11) NOT NULL,
  `emailLogs` int(11) NOT NULL,
  `email_id` varchar(80) NOT NULL,
  PRIMARY KEY (`id`),
  KEY `emailPremium_emaillimits_email_id_1c111df5_fk_e_users_email` (`email_id`),
  CONSTRAINT `emailPremium_emaillimits_email_id_1c111df5_fk_e_users_email` FOREIGN KEY (`email_id`) REFERENCES `e_users` (`email`)
)"""
            try:
                cursor.execute(query)
            except:
                pass

            query = """CREATE TABLE `emailPremium_emaillogs` (
  `id` int(11) NOT NULL AUTO_INCREMENT,
  `destination` varchar(200) NOT NULL,
  `timeStamp` varchar(200) NOT NULL,
  `email_id` varchar(80) NOT NULL,
  PRIMARY KEY (`id`),
  KEY `emailPremium_emaillogs_email_id_9ef49552_fk_e_users_email` (`email_id`),
  CONSTRAINT `emailPremium_emaillogs_email_id_9ef49552_fk_e_users_email` FOREIGN KEY (`email_id`) REFERENCES `e_users` (`email`)
)"""
            try:
                cursor.execute(query)
            except:
                pass

            from plogical.schemaMigration import ensure_email_filter_tables
            ensure_email_filter_tables(connection, cursor)

            try:
                connection.close()
            except:
                pass
            return 1
        except BaseException as msg:
            Upgrade.stdOut('Mail-server database migration failed: %s' % msg, 0)
            return 0

    @staticmethod
    def ensureAdministratorDefaultSiteColumn(connection, cursor):
        from plogical.schemaMigration import ensure_administrator_default_site
        ensure_administrator_default_site(connection, cursor)

    @staticmethod
    def emailMarketingMigrationsa():
        try:
            connection, cursor = Upgrade.setupConnection('cyberpanel')

            query = """CREATE TABLE `emailMarketing_emailmarketing` (
  `id` int(11) NOT NULL AUTO_INCREMENT,
  `userName` varchar(50) NOT NULL,
  PRIMARY KEY (`id`),
  UNIQUE KEY `userName` (`userName`)
)"""
            try:
                cursor.execute(query)
            except:
                pass

            query = """CREATE TABLE `emailMarketing_emaillists` (
  `id` int(11) NOT NULL AUTO_INCREMENT,
  `listName` varchar(50) NOT NULL,
  `dateCreated` varchar(200) NOT NULL,
  `owner_id` int(11) NOT NULL,
  PRIMARY KEY (`id`),
  UNIQUE KEY `listName` (`listName`),
  KEY `emailMarketing_email_owner_id_bf1b4530_fk_websiteFu` (`owner_id`),
  CONSTRAINT `emailMarketing_email_owner_id_bf1b4530_fk_websiteFu` FOREIGN KEY (`owner_id`) REFERENCES `websiteFunctions_websites` (`id`)
)"""
            try:
                cursor.execute(query)
            except:
                pass

            query = 'ALTER TABLE emailMarketing_emaillists ADD COLUMN verified INT DEFAULT 0'

            try:
                cursor.execute(query)
            except:
                pass

            query = 'ALTER TABLE emailMarketing_emaillists ADD COLUMN notVerified INT DEFAULT 0'

            try:
                cursor.execute(query)
            except:
                pass

            query = """CREATE TABLE `emailMarketing_emailsinlist` (
  `id` int(11) NOT NULL AUTO_INCREMENT,
  `email` varchar(50) NOT NULL,
  `firstName` varchar(20) NOT NULL,
  `lastName` varchar(20) NOT NULL,
  `verificationStatus` varchar(100) NOT NULL,
  `dateCreated` varchar(200) NOT NULL,
  `owner_id` int(11) NOT NULL,
  PRIMARY KEY (`id`),
  KEY `emailMarketing_email_owner_id_c5c27005_fk_emailMark` (`owner_id`),
  CONSTRAINT `emailMarketing_email_owner_id_c5c27005_fk_emailMark` FOREIGN KEY (`owner_id`) REFERENCES `emailMarketing_emaillists` (`id`)
)"""

            try:
                cursor.execute(query)
            except:
                pass

            query = """CREATE TABLE `emailMarketing_smtphosts` (
  `id` int(11) NOT NULL AUTO_INCREMENT,
  `host` varchar(150) NOT NULL,
  `port` varchar(10) NOT NULL,
  `userName` varchar(50) NOT NULL,
  `password` varchar(50) NOT NULL,
  `owner_id` int(11) NOT NULL,
  PRIMARY KEY (`id`),
  UNIQUE KEY `host` (`host`),
  KEY `emailMarketing_smtph_owner_id_8b2d4ac7_fk_loginSyst` (`owner_id`),
  CONSTRAINT `emailMarketing_smtph_owner_id_8b2d4ac7_fk_loginSyst` FOREIGN KEY (`owner_id`) REFERENCES `loginSystem_administrator` (`id`)
)"""

            try:
                cursor.execute(query)
            except:
                pass

            query = """CREATE TABLE `emailMarketing_emailtemplate` (
  `id` int(11) NOT NULL AUTO_INCREMENT,
  `name` varchar(100) NOT NULL,
  `subject` varchar(1000) NOT NULL,
  `fromName` varchar(100) NOT NULL,
  `fromEmail` varchar(150) NOT NULL,
  `replyTo` varchar(150) NOT NULL,
  `emailMessage` varchar(30000) NOT NULL,
  `owner_id` int(11) NOT NULL,
  PRIMARY KEY (`id`),
  UNIQUE KEY `name` (`name`),
  KEY `emailMarketing_email_owner_id_d27e1d00_fk_loginSyst` (`owner_id`),
  CONSTRAINT `emailMarketing_email_owner_id_d27e1d00_fk_loginSyst` FOREIGN KEY (`owner_id`) REFERENCES `loginSystem_administrator` (`id`)
)"""

            try:
                cursor.execute(query)
            except:
                pass

            query = """CREATE TABLE `emailMarketing_emailjobs` (
  `id` int(11) NOT NULL AUTO_INCREMENT,
  `date` varchar(200) NOT NULL,
  `host` varchar(1000) NOT NULL,
  `totalEmails` int(11) NOT NULL,
  `sent` int(11) NOT NULL,
  `failed` int(11) NOT NULL,
  `owner_id` int(11) NOT NULL,
  PRIMARY KEY (`id`),
  KEY `emailMarketing_email_owner_id_73ee4827_fk_emailMark` (`owner_id`),
  CONSTRAINT `emailMarketing_email_owner_id_73ee4827_fk_emailMark` FOREIGN KEY (`owner_id`) REFERENCES `emailMarketing_emailtemplate` (`id`)
)"""

            try:
                cursor.execute(query)
            except:
                pass

            query = """CREATE TABLE `mailServer_pipeprograms` (
  `id` int(11) NOT NULL AUTO_INCREMENT,
  `source` varchar(80) NOT NULL,
  `destination` longtext NOT NULL,
  PRIMARY KEY (`id`)
)"""

            try:
                cursor.execute(query)
            except:
                pass

            query = """CREATE TABLE `emailMarketing_validationlog` (
  `id` int(11) NOT NULL AUTO_INCREMENT,
  `status` int(11) NOT NULL,
  `message` longtext NOT NULL,
  `owner_id` int(11) NOT NULL,
  PRIMARY KEY (`id`),
  KEY `emailMarketing_valid_owner_id_240ad36e_fk_emailMark` (`owner_id`),
  CONSTRAINT `emailMarketing_valid_owner_id_240ad36e_fk_emailMark` FOREIGN KEY (`owner_id`) REFERENCES `emailMarketing_emaillists` (`id`)
)"""

            try:
                cursor.execute(query)
            except:
                pass

            try:
                connection.close()
            except:
                pass
        except:
            pass

    @staticmethod
    def dockerMigrations():
        try:
            connection, cursor = Upgrade.setupConnection('cyberpanel')

            query = """CREATE TABLE `dockerManager_containers` (
  `id` int(11) NOT NULL AUTO_INCREMENT,
  `name` varchar(50) NOT NULL,
  `cid` varchar(64) NOT NULL,
  `image` varchar(50) NOT NULL,
  `tag` varchar(50) NOT NULL,
  `memory` int(11) NOT NULL,
  `ports` longtext NOT NULL,
  `env` longtext NOT NULL,
  `startOnReboot` int(11) NOT NULL,
  `admin_id` int(11) NOT NULL,
  PRIMARY KEY (`id`),
  UNIQUE KEY `name` (`name`),
  KEY `dockerManager_contai_admin_id_58fb62b7_fk_loginSyst` (`admin_id`),
  CONSTRAINT `dockerManager_contai_admin_id_58fb62b7_fk_loginSyst` FOREIGN KEY (`admin_id`) REFERENCES `loginSystem_administrator` (`id`)
)"""
            try:
                cursor.execute(query)
            except:
                pass

            try:
                cursor.execute('ALTER TABLE loginSystem_administrator ADD config longtext')
            except:
                pass

            try:
                cursor.execute('ALTER TABLE loginSystem_acl ADD config longtext')
            except:
                pass

            try:
                cursor.execute('ALTER TABLE dockerManager_containers ADD volumes longtext')
            except:
                pass

            try:
                cursor.execute('ALTER TABLE dockerManager_containers MODIFY COLUMN name VARCHAR(150);')
            except:
                pass

            try:
                connection.close()
            except:
                pass
        except:
            pass

    @staticmethod
    def containerMigrations():
        try:
            connection, cursor = Upgrade.setupConnection('cyberpanel')

            query = """CREATE TABLE `containerization_containerlimits` (
  `id` int(11) NOT NULL AUTO_INCREMENT,
  `cpuPers` varchar(10) NOT NULL,
  `IO` varchar(10) NOT NULL,
  `IOPS` varchar(10) NOT NULL,
  `memory` varchar(10) NOT NULL,
  `networkSpeed` varchar(10) NOT NULL,
  `networkHexValue` varchar(10) NOT NULL,
  `enforce` int(11) NOT NULL,
  `owner_id` int(11) NOT NULL,
  PRIMARY KEY (`id`),
  KEY `containerization_con_owner_id_494eb637_fk_websiteFu` (`owner_id`),
  CONSTRAINT `containerization_con_owner_id_494eb637_fk_websiteFu` FOREIGN KEY (`owner_id`) REFERENCES `websiteFunctions_websites` (`id`)
)"""
            try:
                cursor.execute(query)
            except:
                pass

            query = """CREATE TABLE `websiteFunctions_dockerpackages` (`id` integer AUTO_INCREMENT NOT NULL PRIMARY KEY, `Name` varchar(100) NOT NULL, `CPUs` integer NOT NULL, `Ram` integer NOT NULL, `Bandwidth` longtext NOT NULL, `DiskSpace` longtext NOT NULL, `config` longtext NOT NULL);"""
            try:
                cursor.execute(query)
            except:
                pass

            query = """CREATE TABLE `websiteFunctions_dockersites` (`id` integer AUTO_INCREMENT NOT NULL PRIMARY KEY, `ComposePath` longtext NOT NULL, `SitePath` longtext NOT NULL, `MySQLPath` longtext NOT NULL, `state` integer NOT NULL, `SiteType` integer NOT NULL, `MySQLDBName` varchar(100) NOT NULL, `MySQLDBNUser` varchar(100) NOT NULL, `CPUsMySQL` varchar(100) NOT NULL, `MemoryMySQL` varchar(100) NOT NULL, `port` varchar(100) NOT NULL, `CPUsSite` varchar(100) NOT NULL, `MemorySite` varchar(100) NOT NULL, `SiteName` varchar(255) NOT NULL UNIQUE, `finalURL` longtext NOT NULL, `blogTitle` longtext NOT NULL, `adminUser` varchar(100) NOT NULL, `adminEmail` varchar(100) NOT NULL, `admin_id` integer NOT NULL);"""
            try:
                cursor.execute(query)
            except:
                pass

            query = "ALTER TABLE `websiteFunctions_dockersites` ADD CONSTRAINT `websiteFunctions_doc_admin_id_88f5cb6d_fk_websiteFu` FOREIGN KEY (`admin_id`) REFERENCES `websiteFunctions_websites` (`id`);"
            try:
                cursor.execute(query)
            except:
                pass

            query = "CREATE TABLE `websiteFunctions_packageassignment` (`id` integer AUTO_INCREMENT NOT NULL PRIMARY KEY, `package_id` integer NOT NULL, `user_id` integer NOT NULL);"
            try:
                cursor.execute(query)
            except:
                pass


            query = """ALTER TABLE `websiteFunctions_packageassignment` ADD CONSTRAINT `websiteFunctions_pac_package_id_420b6aff_fk_websiteFu` FOREIGN KEY (`package_id`) REFERENCES `websiteFunctions_dockerpackages` (`id`);"""
            try:
                cursor.execute(query)
            except:
                pass

            query = "ALTER TABLE `websiteFunctions_packageassignment` ADD CONSTRAINT `websiteFunctions_pac_user_id_864958ce_fk_loginSyst` FOREIGN KEY (`user_id`) REFERENCES `loginSystem_administrator` (`id`);"
            try:
                cursor.execute(query)
            except:
                pass

            query = """ALTER TABLE `websiteFunctions_dockersites` ADD CONSTRAINT `websiteFunctions_doc_admin_id_88f5cb6d_fk_websiteFu` FOREIGN KEY (`admin_id`) REFERENCES `websiteFunctions_websites` (`id`);"""
            try:
                cursor.execute(query)
            except:
                pass

            try:
                connection.close()
            except:
                pass
        except:
            pass

    @staticmethod
    def CLMigrations():
        try:
            connection, cursor = Upgrade.setupConnection('cyberpanel')

            query = """CREATE TABLE `CLManager_clpackages` (
  `id` int(11) NOT NULL AUTO_INCREMENT,
  `name` varchar(50) NOT NULL,
  `speed` varchar(50) NOT NULL,
  `vmem` varchar(50) NOT NULL,
  `pmem` varchar(50) NOT NULL,
  `io` varchar(50) NOT NULL,
  `iops` varchar(50) NOT NULL,
  `ep` varchar(50) NOT NULL,
  `nproc` varchar(50) NOT NULL,
  `inodessoft` varchar(50) NOT NULL,
  `inodeshard` varchar(50) NOT NULL,
  `owner_id` int(11) NOT NULL,
  PRIMARY KEY (`id`),
  UNIQUE KEY `name` (`name`),
  KEY `CLManager_clpackages_owner_id_9898c1e8_fk_packages_package_id` (`owner_id`),
  CONSTRAINT `CLManager_clpackages_owner_id_9898c1e8_fk_packages_package_id` FOREIGN KEY (`owner_id`) REFERENCES `packages_package` (`id`)
)"""
            try:
                cursor.execute(query)
            except:
                pass

            query = "ALTER TABLE packages_package ADD COLUMN allowFullDomain INT DEFAULT 1;"
            try:
                cursor.execute(query)
            except:
                pass

            query = "ALTER TABLE packages_package ADD COLUMN enforceDiskLimits INT DEFAULT 0;"
            try:
                cursor.execute(query)
            except:
                pass

            ## Resource Limits columns for cgroups v2 integration
            query = "ALTER TABLE packages_package ADD COLUMN memoryLimitMB INT DEFAULT 1024;"
            try:
                cursor.execute(query)
            except:
                pass

            query = "ALTER TABLE packages_package ADD COLUMN cpuCores INT DEFAULT 1;"
            try:
                cursor.execute(query)
            except:
                pass

            query = "ALTER TABLE packages_package ADD COLUMN ioLimitMBPS INT DEFAULT 10;"
            try:
                cursor.execute(query)
            except:
                pass

            query = "ALTER TABLE packages_package ADD COLUMN inodeLimit INT DEFAULT 400000;"
            try:
                cursor.execute(query)
            except:
                pass

            query = "ALTER TABLE packages_package ADD COLUMN maxConnections INT DEFAULT 10;"
            try:
                cursor.execute(query)
            except:
                pass

            query = "ALTER TABLE packages_package ADD COLUMN procSoftLimit INT DEFAULT 400;"
            try:
                cursor.execute(query)
            except:
                pass

            query = "ALTER TABLE packages_package ADD COLUMN procHardLimit INT DEFAULT 500;"
            try:
                cursor.execute(query)
            except:
                pass

            try:
                connection.close()
            except:
                pass
        except:
            pass

    @staticmethod
    def setupSieve():
        """Enable Sieve plugin and ManageSieve for email filtering (idempotent)"""
        checkpoint = None
        try:
            if not os.path.exists('/etc/dovecot/dovecot.conf'):
                Upgrade.stdOut("Dovecot not installed, skipping Sieve setup.", 0)
                return

            from plogical.sieveUpgrade import (prepare_sieve_upgrade,
                                               SieveConfigCheckpoint,
                                               activate_sieve_config)
            if not prepare_sieve_upgrade(Upgrade.stdOut):
                return
            checkpoint = SieveConfigCheckpoint([
                '/etc/dovecot/dovecot.conf',
                '/etc/dovecot/dovecot-sql.conf.ext',
                '/etc/dovecot/conf.d/20-managesieve.conf',
            ])

            ## Ensure cyrus-sasl-plain is installed (needed for SMTP relay on RHEL/Alma/CentOS)
            if os.path.exists('/etc/redhat-release'):
                command = 'dnf install -y cyrus-sasl-plain'
                Upgrade.executioner(command, 'Install Cyrus SASL PLAIN', 0)

            import re

            dovecot_conf = '/etc/dovecot/dovecot.conf'
            with open(dovecot_conf, 'r') as f:
                content = f.read()

            changed = False

            # Add sieve to protocols if missing
            protocols_match = re.search(r'^protocols\s*=\s*(.+)$', content, re.MULTILINE)
            if protocols_match and 'sieve' not in protocols_match.group(1):
                content = content.replace(protocols_match.group(0),
                    protocols_match.group(0) + ' sieve')
                changed = True

            # Add sieve plugin to protocol lda mail_plugins if missing
            lda_match = re.search(r'(protocol lda\s*\{[^}]*mail_plugins\s*=\s*)([^\n]+)', content)
            if lda_match and 'sieve' not in lda_match.group(2):
                content = content.replace(lda_match.group(0),
                    lda_match.group(1) + lda_match.group(2).rstrip() + ' sieve')
                changed = True

            # Add lda_mailbox_autocreate/autosubscribe for sieve fileinto
            if 'lda_mailbox_autocreate' not in content:
                lda_plugins = re.search(r'(protocol lda\s*\{[^}]*mail_plugins\s*=[^\n]+\n)', content)
                if lda_plugins:
                    content = content.replace(lda_plugins.group(0),
                        lda_plugins.group(0) +
                        '    lda_mailbox_autocreate = yes\n    lda_mailbox_autosubscribe = yes\n')
                    changed = True

            # Add sieve storage settings to plugin section
            if 'sieve_dir' not in content:
                plugin_match = re.search(r'(plugin\s*\{[^}]*)(})', content)
                if plugin_match:
                    content = content.replace(plugin_match.group(0),
                        plugin_match.group(1) +
                        '\n  sieve = ~/sieve/.dovecot.sieve\n  sieve_dir = ~/sieve\n\n' +
                        plugin_match.group(2))
                    changed = True

            if changed:
                with open(dovecot_conf, 'w') as f:
                    f.write(content)

            # Fix dovecot-sql.conf.ext to include home directory for sieve storage
            sql_conf = '/etc/dovecot/dovecot-sql.conf.ext'
            if os.path.exists(sql_conf):
                with open(sql_conf, 'r') as f:
                    sql_content = f.read()
                if 'as home' not in sql_content and 'user_query' in sql_content:
                    sql_content = re.sub(
                        r"(user_query\s*=\s*SELECT\s+'5000'\s+as\s+uid,\s+'5000'\s+as\s+gid,\s+mail)\s+(FROM\s+e_users\s+WHERE\s+email='%u';)",
                        r"\1, CONCAT('/home/vmail/', SUBSTRING_INDEX(email, '@', -1), '/', SUBSTRING_INDEX(email, '@', 1)) as home \2",
                        sql_content)
                    with open(sql_conf, 'w') as f:
                        f.write(sql_content)

            # Write ManageSieve config if not properly configured
            managesieve_conf = '/etc/dovecot/conf.d/20-managesieve.conf'
            write_managesieve = True
            if os.path.exists(managesieve_conf):
                with open(managesieve_conf, 'r') as f:
                    existing = f.read()
                if 'inet_listener sieve' in existing and 'service managesieve' in existing:
                    write_managesieve = False

            if write_managesieve:
                os.makedirs('/etc/dovecot/conf.d', exist_ok=True)
                with open(managesieve_conf, 'w') as f:
                    f.write("""protocols = $protocols sieve

service managesieve-login {
  inet_listener sieve {
    port = 4190
  }
}

service managesieve {
  process_limit = 256
}

protocol sieve {
  managesieve_notify_capability = mailto
  managesieve_sieve_capability = fileinto reject envelope encoded-character vacation subaddress comparator-i;ascii-numeric relational regex imap4flags copy include variables body enotify environment mailbox date index ihave duplicate mime foreverypart extracttext
}
""")

            if not activate_sieve_config(checkpoint, Upgrade.stdOut):
                return

            # Existing installations retain the administrator's Sieve access policy.
            Upgrade.stdOut("Sieve setup complete!", 0)

        except BaseException as msg:
            if checkpoint is not None:
                checkpoint.restore()
            Upgrade.stdOut("setupSieve error: " + str(msg), 0)

    @staticmethod
    def setupWebmail():
        """Set up Dovecot master user and webmail config for SSO (idempotent)"""
        try:
            # Skip if no mail server installed
            if not os.path.exists('/etc/dovecot/dovecot.conf'):
                Upgrade.stdOut("Dovecot not installed, skipping webmail setup.", 0)
                return

            # Always run migrations and dovecot.conf patching even if conf exists
            already_configured = os.path.exists('/etc/cyberpanel/webmail.conf') and \
                                 os.path.exists('/etc/dovecot/master-users')

            if not already_configured:
                Upgrade.stdOut("Setting up webmail master user for SSO...", 0)

                from plogical.randomPassword import generate_pass

                master_password = generate_pass(32)

                # Hash the password using doveadm
                result = subprocess.run(
                    ['doveadm', 'pw', '-s', 'SHA512-CRYPT', '-p', master_password],
                    stdout=subprocess.PIPE, stderr=subprocess.PIPE, universal_newlines=True
                )
                if result.returncode != 0:
                    Upgrade.stdOut("doveadm pw failed: " + result.stderr, 0)
                    return

                password_hash = result.stdout.strip()

                # Write /etc/dovecot/master-users
                with open('/etc/dovecot/master-users', 'w') as f:
                    f.write('cyberpanel_master:' + password_hash + '\n')
                os.chmod('/etc/dovecot/master-users', 0o600)
                subprocess.call(['chown', 'dovecot:dovecot', '/etc/dovecot/master-users'])

                # Write /etc/cyberpanel/webmail.conf
                webmail_conf = {
                    'master_user': 'cyberpanel_master',
                    'master_password': master_password
                }
                with open('/etc/cyberpanel/webmail.conf', 'w') as f:
                    json.dump(webmail_conf, f)
                os.chmod('/etc/cyberpanel/webmail.conf', 0o600)
                subprocess.call(['chown', 'cyberpanel:cyberpanel', '/etc/cyberpanel/webmail.conf'])

            # Patch dovecot.conf if master user config not present
            dovecot_conf_path = '/etc/dovecot/dovecot.conf'
            with open(dovecot_conf_path, 'r') as f:
                dovecot_content = f.read()

            if 'auth_master_user_separator' not in dovecot_content:
                master_block = """auth_master_user_separator = *

passdb {
    driver = passwd-file
    master = yes
    args = /etc/dovecot/master-users
    result_success = continue
}

"""
                dovecot_content = dovecot_content.replace(
                    'passdb {',
                    master_block + 'passdb {',
                    1  # Only replace the first occurrence
                )
                with open(dovecot_conf_path, 'w') as f:
                    f.write(dovecot_content)

            # Run webmail migrations
            Upgrade.executioner(
                '/usr/local/CyberPanel/bin/python /usr/local/CyberCP/manage.py makemigrations webmail',
                'Webmail makemigrations', shell=True
            )
            Upgrade.executioner(
                '/usr/local/CyberPanel/bin/python /usr/local/CyberCP/manage.py migrate',
                'Webmail migrate', shell=True
            )

            # Fix webmail.conf ownership for lscpd (may be wrong on existing installs)
            if os.path.exists('/etc/cyberpanel/webmail.conf'):
                subprocess.call(['chown', 'cyberpanel:cyberpanel', '/etc/cyberpanel/webmail.conf'])
                os.chmod('/etc/cyberpanel/webmail.conf', 0o600)

            # Restart Dovecot
            subprocess.call(['systemctl', 'restart', 'dovecot'])

            Upgrade.stdOut("Webmail master user setup complete!", 0)

        except BaseException as msg:
            Upgrade.stdOut("setupWebmail error: " + str(msg), 0)

    @staticmethod
    def fixMailTLS():
        """Ensure Postfix/Dovecot TLS cert files exist at expected paths.

        On Ubuntu, the install creates dirs at /etc/pki/dovecot/ but never
        copies the self-signed certs there. This breaks STARTTLS and prevents
        external mail servers (Gmail, etc.) from delivering inbound mail.
        """
        try:
            cert_path = '/etc/pki/dovecot/certs/dovecot.pem'
            key_path = '/etc/pki/dovecot/private/dovecot.pem'

            # Skip if certs already exist
            if os.path.exists(cert_path) and os.path.exists(key_path):
                return

            # Skip if no mail server
            if not os.path.exists('/etc/dovecot/dovecot.conf'):
                return

            Upgrade.stdOut("Fixing mail TLS certificates...", 0)

            os.makedirs('/etc/pki/dovecot/certs', exist_ok=True)
            os.makedirs('/etc/pki/dovecot/private', exist_ok=True)

            # Prefer existing Dovecot self-signed certs
            if os.path.exists('/etc/dovecot/cert.pem') and os.path.exists('/etc/dovecot/key.pem'):
                import shutil
                shutil.copy2('/etc/dovecot/cert.pem', cert_path)
                shutil.copy2('/etc/dovecot/key.pem', key_path)
            else:
                # Generate a new self-signed cert
                hostname = ProcessUtilities.outputExecutioner(
                    'hostname').strip() or 'localhost'
                subprocess.call([
                    'openssl', 'req', '-x509', '-nodes', '-days', '3650',
                    '-newkey', 'rsa:2048',
                    '-subj', '/CN=%s' % hostname,
                    '-keyout', key_path,
                    '-out', cert_path
                ])

            os.chmod(cert_path, 0o644)
            os.chmod(key_path, 0o600)

            # Restart Postfix to pick up the certs
            subprocess.call(['systemctl', 'restart', 'postfix'])

            Upgrade.stdOut("Mail TLS certificates fixed.", 0)

        except BaseException as msg:
            Upgrade.stdOut("fixMailTLS error: " + str(msg), 0)

    @staticmethod
    def repairDovecot24SNIPaths():
        dovecot_conf = '/etc/dovecot/dovecot.conf'
        if not os.path.isfile(dovecot_conf):
            return

        with open(dovecot_conf, 'r') as conf_file:
            content = conf_file.read()

        if 'dovecot_config_version = 2.4.0' not in content:
            return

        from plogical.virtualHostUtilities import virtualHostUtilities
        normalized = virtualHostUtilities.normalizeDovecotSNIPaths(content)

        if normalized != content:
            conf_stat = os.stat(dovecot_conf)
            temporary_conf = dovecot_conf + '.cyberpanel-sni.tmp'
            try:
                with open(temporary_conf, 'w') as conf_file:
                    conf_file.write(normalized)
                    conf_file.flush()
                    os.fsync(conf_file.fileno())
                os.chmod(temporary_conf, conf_stat.st_mode & 0o7777)
                os.chown(temporary_conf, conf_stat.st_uid, conf_stat.st_gid)
                os.replace(temporary_conf, dovecot_conf)
                Upgrade.stdOut("Updated Dovecot 2.4 SNI certificate paths.", 0)
            finally:
                if os.path.exists(temporary_conf):
                    os.remove(temporary_conf)

        validation = subprocess.run(
            ['doveconf', '-n'],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            universal_newlines=True,
        )
        if validation.returncode != 0:
            raise RuntimeError(
                'Dovecot configuration validation failed after SNI path repair.'
            )

    @staticmethod
    def manageServiceMigrations():
        try:
            connection, cursor = Upgrade.setupConnection('cyberpanel')

            query = """CREATE TABLE `manageServices_pdnsstatus` (
  `id` int(11) NOT NULL AUTO_INCREMENT,
  `serverStatus` int(11) NOT NULL,
  `type` varchar(6) NOT NULL,
  PRIMARY KEY (`id`)
)"""
            try:
                cursor.execute(query)
            except:
                pass

            try:
                cursor.execute('alter table manageServices_pdnsstatus add masterServer varchar(200)')
            except:
                pass

            try:
                cursor.execute('alter table manageServices_pdnsstatus add masterIP varchar(200)')
            except:
                pass

            try:
                cursor.execute('ALTER TABLE `manageServices_pdnsstatus` CHANGE `type` `type` VARCHAR(10) NULL;')
            except:
                pass

            query = '''CREATE TABLE `databases_dbmeta` (
  `id` int(11) NOT NULL AUTO_INCREMENT,
  `key` varchar(200) NOT NULL,
  `value` longtext NOT NULL,
  `database_id` int(11) NOT NULL,
  PRIMARY KEY (`id`),
  KEY `databases_dbmeta_database_id_777997bc_fk_databases_databases_id` (`database_id`),
  CONSTRAINT `databases_dbmeta_database_id_777997bc_fk_databases_databases_id` FOREIGN KEY (`database_id`) REFERENCES `databases_databases` (`id`)
)'''

            try:
                cursor.execute(query)
            except:
                pass

            query = """CREATE TABLE `filemanager_trash` (
  `id` int(11) NOT NULL AUTO_INCREMENT,
  `originalPath` varchar(500) NOT NULL,
  `fileName` varchar(200) NOT NULL,
  `website_id` int(11) NOT NULL,
  PRIMARY KEY (`id`),
  KEY `filemanager_trash_website_id_e2762f3c_fk_websiteFu` (`website_id`),
  CONSTRAINT `filemanager_trash_website_id_e2762f3c_fk_websiteFu` FOREIGN KEY (`website_id`) REFERENCES `websiteFunctions_websites` (`id`)
)"""

            try:
                cursor.execute(query)
            except:
                pass

            query = """CREATE TABLE `databases_globaluserdb` (
  `id` int(11) NOT NULL AUTO_INCREMENT,
  `username` varchar(200) NOT NULL,
  `password` varchar(500) NOT NULL,
  `token` varchar(20) NOT NULL,
  PRIMARY KEY (`id`)
)"""

            try:
                cursor.execute(query)
            except:
                pass

            query = "CREATE TABLE `databases_databasesusers` (`id` integer AUTO_INCREMENT NOT NULL PRIMARY KEY, `username` varchar(50) NOT NULL UNIQUE, `owner_id` integer NOT NULL)"

            try:
                cursor.execute(query)
            except:
                pass

            query = "ALTER TABLE `databases_databasesusers` ADD CONSTRAINT `databases_databasesu_owner_id_908fc638_fk_databases` FOREIGN KEY (`owner_id`) REFERENCES `databases_databases` (`id`);"

            try:
                cursor.execute(query)
            except:
                pass

            try:
                connection.close()
            except:
                pass
        except:
            pass

    @staticmethod
    def GeneralMigrations():
        try:

            cwd = os.getcwd()
            os.chdir('/usr/local/CyberCP')

            command = '/usr/local/CyberPanel/bin/python manage.py makemigrations'
            Upgrade.executioner(command, 'python manage.py makemigrations', 0)

            command = '/usr/local/CyberPanel/bin/python manage.py makemigrations'
            Upgrade.executioner(command, '/usr/local/CyberPanel/bin/python manage.py migrate', 0)

            os.chdir(cwd)

        except:
            pass

    @staticmethod
    def sensitiveFileProtectionMigration():
        if not os.path.exists('/usr/local/lsws/bin/openlitespeed'):
            return

        try:
            from plogical.sensitiveFileProtection import protect_vhost_tree
            changes = {}
            results = protect_vhost_tree(changes=changes)
            apply_ols_config_changes(changes)
            Upgrade.stdOut(
                'Sensitive-file protection: examined=%s updated=%s skipped=%s errors=%s' % (
                    results['examined'], results['updated'], results['skipped'], results['errors']),
                0,
            )
        except OLSUpgradeFailure:
            raise
        except BaseException as msg:
            Upgrade.stdOut('Sensitive-file protection migration error: ' + str(msg), 0)

    @staticmethod
    def reconcileHTTPSListenerMaps():
        """Map every website that has a certificate on the IPv4 and the IPv6 HTTPS listener.

        A website mapped on one of the two only answers the other address
        family with another website's certificate. A change that was refused
        and left the files and the service as they were is reported and does
        not stop the upgrade. One the server could not be brought back from
        stops it, as for every other OpenLiteSpeed configuration migration.
        """
        if not os.path.exists('/usr/local/lsws/bin/openlitespeed'):
            return

        notes = []
        try:
            from plogical.httpsListenerMapping import ChangeRefused, holds_original, repair_https_listeners

            def apply(changes):
                running = ols_service_running()
                try:
                    apply_ols_config_changes(changes)
                except OLSUpgradeFailure as error:
                    try:
                        restored = holds_original(changes) and ols_service_running() == running
                    except Exception:
                        restored = False
                    if not restored:
                        raise
                    raise ChangeRefused(str(error))

            completed, blocks = repair_https_listeners(apply, notes.append)
            Upgrade.stdOut(
                'HTTPS listener maps: %s mapping(s) completed, %s website(s) given their own certificate block%s%s' % (
                    len(completed), len(blocks),
                    ''.join('\n  %s: %s' % pair for pair in completed),
                    ''.join('\n  ' + note for note in notes)),
                0,
            )
        except OLSUpgradeFailure:
            raise
        except Exception as msg:
            Upgrade.warn('HTTPS listener maps were not reconciled: ' + str(msg)
                         + ''.join('\n  ' + note for note in notes))

    @staticmethod
    def pdnsSchemaMigrations():
        """
        Bring the PowerDNS gmysql schema up to PDNS 4.7+/5.x expectations.
        Customers can otherwise hit a total DNS outage when an unrelated
        `dnf update` pulls in PDNS 5.x and the new binary fails with
        `Unknown column 'domains.catalog' in 'SELECT'`. Idempotent.
        """
        try:
            from plogical.pdnsSchemaMigration import migrate_pdns_schema
            results = migrate_pdns_schema(restart_service=True)
            if results.get('applied'):
                Upgrade.stdOut(
                    'PDNS schema migration applied: ' +
                    ', '.join(results['applied']), 0)
            if results.get('errors'):
                Upgrade.stdOut(
                    'PDNS schema migration errors: ' + str(results['errors']),
                    0)
        except BaseException as msg:
            Upgrade.stdOut('pdnsSchemaMigrations error: ' + str(msg), 0)

    @staticmethod
    def multiServerMigrations():
        """Create the Multi-Server Manager tables. The upgrade never depends on the outcome."""
        try:
            from plogical.schemaMigration import ensure_multiserver_tables
            return ensure_multiserver_tables(lambda: Upgrade.setupConnection('cyberpanel'),
                                             lambda message: Upgrade.stdOut(message, 0))
        except Exception as error:
            Upgrade.warn('The Multi-Server Manager tables were not created: %s. The upgrade '
                         'continues without them and the feature stays off on this server.' % error)
            return False

    @staticmethod
    def IncBackupMigrations():
        try:
            connection, cursor = Upgrade.setupConnection('cyberpanel')

            query = """CREATE TABLE `IncBackups_backupjob` (
  `id` int(11) NOT NULL AUTO_INCREMENT,
  `destination` varchar(300) NOT NULL,
  `frequency` varchar(50) NOT NULL,
  `websiteData` int(11) NOT NULL,
  `websiteDatabases` int(11) NOT NULL,
  `websiteDataEmails` int(11) NOT NULL,
  PRIMARY KEY (`id`)
)"""
            try:
                cursor.execute(query)
            except:
                pass

            query = 'ALTER TABLE IncBackups_backupjob ADD retention integer DEFAULT 0'

            try:
                cursor.execute(query)
            except:
                pass

            query = """CREATE TABLE `IncBackups_incjob` (
  `id` int(11) NOT NULL AUTO_INCREMENT,
  `date` datetime(6) NOT NULL,
  `website_id` int(11) NOT NULL,
  PRIMARY KEY (`id`),
  KEY `IncBackups_incjob_website_id_aad31bf6_fk_websiteFu` (`website_id`),
  CONSTRAINT `IncBackups_incjob_website_id_aad31bf6_fk_websiteFu` FOREIGN KEY (`website_id`) REFERENCES `websiteFunctions_websites` (`id`)
)"""
            try:
                cursor.execute(query)
            except:
                pass

            query = """CREATE TABLE `IncBackups_jobsites` (
  `id` int(11) NOT NULL AUTO_INCREMENT,
  `website` varchar(300) NOT NULL,
  `job_id` int(11) NOT NULL,
  PRIMARY KEY (`id`),
  KEY `IncBackups_jobsites_job_id_494a1f69_fk_IncBackups_backupjob_id` (`job_id`),
  CONSTRAINT `IncBackups_jobsites_job_id_494a1f69_fk_IncBackups_backupjob_id` FOREIGN KEY (`job_id`) REFERENCES `IncBackups_backupjob` (`id`)
)"""
            try:
                cursor.execute(query)
            except:
                pass

            query = """CREATE TABLE `IncBackups_jobsnapshots` (
  `id` int(11) NOT NULL AUTO_INCREMENT,
  `type` varchar(300) NOT NULL,
  `snapshotid` varchar(50) NOT NULL,
  `job_id` int(11) NOT NULL,
  `destination` varchar(200) NOT NULL,
  PRIMARY KEY (`id`),
  KEY `IncBackups_jobsnapshots_job_id_a8237ca8_fk_IncBackups_incjob_id` (`job_id`),
  CONSTRAINT `IncBackups_jobsnapshots_job_id_a8237ca8_fk_IncBackups_incjob_id` FOREIGN KEY (`job_id`) REFERENCES `IncBackups_incjob` (`id`)
)"""
            try:
                cursor.execute(query)
            except:
                pass

            query = """CREATE TABLE `websiteFunctions_gitlogs` (
  `id` int(11) NOT NULL AUTO_INCREMENT,
  `date` datetime(6) NOT NULL,
  `type` varchar(5) NOT NULL,
  `message` longtext NOT NULL,
  `owner_id` int(11) NOT NULL,
  PRIMARY KEY (`id`),
  KEY `websiteFunctions_git_owner_id_ce74c7de_fk_websiteFu` (`owner_id`),
  CONSTRAINT `websiteFunctions_git_owner_id_ce74c7de_fk_websiteFu` FOREIGN KEY (`owner_id`) REFERENCES `websiteFunctions_websites` (`id`)
)"""

            try:
                cursor.execute(query)
            except:
                pass

            query = """CREATE TABLE `websiteFunctions_backupjob` (
  `id` int(11) NOT NULL AUTO_INCREMENT,
  `logFile` varchar(1000) NOT NULL,
  `ipAddress` varchar(50) NOT NULL,
  `port` varchar(15) NOT NULL,
  `jobFailedSites` int(11) NOT NULL,
  `jobSuccessSites` int(11) NOT NULL,
  `location` int(11) NOT NULL,
  PRIMARY KEY (`id`)
)"""
            try:
                cursor.execute(query)
            except:
                pass

            query = """CREATE TABLE `websiteFunctions_backupjoblogs` (
  `id` int(11) NOT NULL AUTO_INCREMENT,
  `message` longtext NOT NULL,
  `owner_id` int(11) NOT NULL,
  `status` int(11) NOT NULL,
  PRIMARY KEY (`id`),
  KEY `websiteFunctions_bac_owner_id_af3d15f9_fk_websiteFu` (`owner_id`),
  CONSTRAINT `websiteFunctions_bac_owner_id_af3d15f9_fk_websiteFu` FOREIGN KEY (`owner_id`) REFERENCES `websiteFunctions_backupjob` (`id`)
)"""

            try:
                cursor.execute(query)
            except:
                pass

            query = """CREATE TABLE `websiteFunctions_gdrive` (
  `id` int(11) NOT NULL AUTO_INCREMENT,
  `name` varchar(50) NOT NULL,
  `auth` longtext NOT NULL,
  `runTime` varchar(20) NOT NULL,
  `owner_id` int(11) NOT NULL,
  PRIMARY KEY (`id`),
  UNIQUE KEY `name` (`name`),
  KEY `websiteFunctions_gdr_owner_id_b5b1e86f_fk_loginSyst` (`owner_id`),
  CONSTRAINT `websiteFunctions_gdr_owner_id_b5b1e86f_fk_loginSyst` FOREIGN KEY (`owner_id`) REFERENCES `loginSystem_administrator` (`id`)
)"""

            try:
                cursor.execute(query)
            except:
                pass

            query = """CREATE TABLE `websiteFunctions_gdrivesites` (
  `id` int(11) NOT NULL AUTO_INCREMENT,
  `domain` varchar(200) NOT NULL,
  `owner_id` int(11) NOT NULL,
  PRIMARY KEY (`id`),
  KEY `websiteFunctions_gdr_owner_id_ff78b305_fk_websiteFu` (`owner_id`),
  CONSTRAINT `websiteFunctions_gdr_owner_id_ff78b305_fk_websiteFu` FOREIGN KEY (`owner_id`) REFERENCES `websiteFunctions_gdrive` (`id`)
)"""

            try:
                cursor.execute(query)
            except:
                pass

            query = """CREATE TABLE `websiteFunctions_gdrivejoblogs` (
  `id` int(11) NOT NULL AUTO_INCREMENT,
  `status` int(11) NOT NULL,
  `message` longtext NOT NULL,
  `owner_id` int(11) NOT NULL,
  PRIMARY KEY (`id`),
  KEY `websiteFunctions_gdr_owner_id_4cf7983e_fk_websiteFu` (`owner_id`),
  CONSTRAINT `websiteFunctions_gdr_owner_id_4cf7983e_fk_websiteFu` FOREIGN KEY (`owner_id`) REFERENCES `websiteFunctions_gdrive` (`id`)
)"""

            try:
                cursor.execute(query)
            except:
                pass

            query = "ALTER TABLE `websiteFunctions_childdomains` ADD `alais` INT NOT NULL DEFAULT '0' AFTER `master_id`; "
            try:
                cursor.execute(query)
            except:
                pass


            try:
                connection.close()
            except:
                pass
        except:
            pass

    @staticmethod
    def enableServices(service_root='/home/cyberpanel'):
        """Reflect installed optional services without inventing a full install."""
        try:
            services = (
                ('powerdns', 'pdns_server', ('/etc/pdns/pdns.conf', '/etc/powerdns/pdns.conf')),
                ('postfix', 'postfix', ('/etc/postfix/main.cf',)),
                ('pureftpd', 'pure-ftpd', ('/etc/pure-ftpd/pureftpd-mysql.conf',
                                          '/etc/pure-ftpd/db/mysql.conf')),
            )
            for name, binary, configs in services:
                marker = os.path.join(service_root, name)
                if os.path.exists(marker):
                    continue  # Preserve existing selection/state, never truncate it.
                if shutil.which(binary) and any(os.path.isfile(path) for path in configs):
                    with open(marker, 'a'):
                        pass
                else:
                    Upgrade.stdOut('Optional service %s is not installed; its marker was not enabled.' % name, 0)
        except Exception as msg:
            Upgrade.stdOut('Unable to record optional service state: %s' % msg, 0)

    @staticmethod
    def restoreLegacySuspensionPage(root):
        """restore_legacy_suspension_page for the panel tree `root`; reported, never fatal."""
        try:
            if restore_legacy_suspension_page(root, '/usr/local/lsws/conf/vhosts'):
                Upgrade.stdOut('Restored the suspension page that websites suspended by '
                               'CyberPanel 3.0.7 or older show.', 0)
        except Exception as error:
            Upgrade.warn('The suspension page of websites suspended by CyberPanel 3.0.7 or older '
                         'was not restored: %s. Such a website answers 404 until it is suspended '
                         'or un-suspended again.' % error)

    @staticmethod
    def backupCriticalFiles():
        """Backup all critical configuration files before upgrade"""
        import tempfile
        backup_dir = tempfile.mkdtemp(prefix='cyberpanel_backup_')
        
        critical_files = [
            '/usr/local/CyberCP/CyberCP/settings.py',
            '/usr/local/CyberCP/.git/config',  # Git configuration
            '/usr/local/CyberCP/.env',
            '/usr/local/CyberCP/.env.backup',
            '/usr/local/CyberCP/secret_key',
            '/usr/local/CyberCP/terminal_jwt_secret',
        ]
        
        # Also backup any custom configurations
        custom_configs = [
            '/usr/local/CyberCP/baseTemplate/static/baseTemplate/custom/',
            '/usr/local/CyberCP/public/phpmyadmin/config.inc.php',
            '/usr/local/CyberCP/rainloop/data/_data_/',
            # Written by 3.0.7 and older at the first suspension, shown by the
            # websites they suspended, possibly edited by the administrator.
            '/usr/local/CyberCP/websiteFunctions/suspension.html',
        ]
        
        # Backup Imunify360 directories and configuration
        imunify_paths = [
            '/usr/local/CyberCP/public/imunify',
            '/usr/local/CyberCP/public/imunifyav',
            '/etc/sysconfig/imunify360/integration.conf',
        ]

        backed_up_files = {}
        for source_path in critical_files + custom_configs + imunify_paths:
            source_path = os.path.normpath(source_path)
            if not os.path.exists(source_path):
                continue
            try:
                # Keep full paths under the private backup directory: two
                # configurations named "config" must never overwrite each other.
                backup_path = os.path.join(backup_dir, source_path.lstrip(os.sep))
                os.makedirs(os.path.dirname(backup_path), exist_ok=True)
                if os.path.isdir(source_path):
                    shutil.copytree(source_path, backup_path, symlinks=True)
                else:
                    shutil.copy2(source_path, backup_path)
                backed_up_files[source_path] = backup_path
                Upgrade.stdOut(f"Backed up {source_path}")
            except Exception as e:
                raise RuntimeError(f"Failed to backup {source_path}: {str(e)}") from e

        return backup_dir, backed_up_files
    
    @staticmethod
    def restoreCriticalFiles(backup_dir, backed_up_files):
        """Restore critical configuration files after upgrade"""
        for original_path, backup_path in backed_up_files.items():
            # Skip settings.py - we'll handle it separately to preserve INSTALLED_APPS
            if 'settings.py' in original_path:
                Upgrade.stdOut(f"Skipping {original_path} - will be handled separately")
                continue
            
            try:
                if os.path.isdir(backup_path):
                    if os.path.exists(original_path):
                        shutil.rmtree(original_path)
                    shutil.copytree(backup_path, original_path)
                else:
                    # Create directory if it doesn't exist
                    os.makedirs(os.path.dirname(original_path), exist_ok=True)
                    shutil.copy2(backup_path, original_path)
                Upgrade.stdOut(f"Restored {original_path}")
            except Exception as e:
                Upgrade.stdOut(f"Failed to restore {original_path}: {str(e)}")
    
    @staticmethod
    def downloadAndUpgrade(versionNumbring, branch):
        try:
            requireCSFMigration()
        except SystemExit:
            return 0, CSF_UPGRADE_MESSAGE

        try:
            ## Download latest version.

            ## Backup all critical files
            Upgrade.stdOut("Backing up critical configuration files...")
            backup_dir, backed_up_files = Upgrade.backupCriticalFiles()

            Upgrade.stdOut("Critical files backed up to: " + backup_dir)

            # Prepare source, runtime and private state before replacing the live
            # installation. CyberCP can itself be the Python virtualenv.
            installation = '/usr/local/CyberCP'
            with tempfile.TemporaryDirectory(prefix='.cyberpanel-upgrade-',
                                             dir='/usr/local') as staging_dir:
                staged = os.path.join(staging_dir, 'CyberCP')
                Upgrade.stdOut("Cloning fresh CyberPanel repository into staging...")
                command = 'git clone -- https://github.com/usmannasir/cyberpanel %s' % shlex.quote(staged)
                if not Upgrade.executioner(command, 'Clone CyberPanel source', 0):
                    return 0, 'Failed to clone CyberPanel repository'

                command = 'git -C %s checkout %s --' % (shlex.quote(staged), shlex.quote(branch))
                if not Upgrade.executioner(command, 'Checkout requested CyberPanel branch', 0):
                    return 0, 'Failed to checkout CyberPanel branch %s' % branch

                # A server that updates itself installs the one commit CyberPanel
                # signed, not whatever the branch holds by now. git names objects
                # by their content, so this checkout cannot be anything else.
                pinned = os.environ.get('CYBERPANEL_UPGRADE_COMMIT')
                if pinned:
                    if not re.fullmatch(r'[0-9a-f]{40}', pinned):
                        return 0, 'Invalid signed release commit'
                    revision = ['git', '-C', staged, 'rev-parse', 'HEAD']
                    if subprocess.check_output(revision).decode().strip() != pinned:
                        command = 'git -C %s checkout --detach %s --' % (shlex.quote(staged), pinned)
                        if not Upgrade.executioner(command, 'Checkout the signed release commit', 0):
                            return 0, 'The signed release commit is not in the release branch'
                    if subprocess.check_output(revision).decode().strip() != pinned:
                        return 0, 'The staged source is not the signed release commit'
                    Upgrade.stdOut('Installing the signed release commit ' + pinned, 0)

                preserve_installation_state(installation, staged, backed_up_files)
                # Only where the installed tree had no default page to restore it from.
                Upgrade.restoreLegacySuspensionPage(staged)
                preserved_plugins = preserve_installed_plugins(installation, staged)
                if preserved_plugins:
                    Upgrade.stdOut('Preserved registered plugins: ' + ', '.join(preserved_plugins))
                staged_settings = os.path.join(staged, 'CyberCP', 'settings.py')
                with open(staged_settings) as settings_file:
                    settingsData = settings_file.read()

                # Keep new applications/defaults while preserving DB credentials.
                database_pattern = r'DATABASES\s*=\s*\{[^}]*\{[^}]*\}[^}]*\{[^}]*\}[^}]*\}'
                import pprint
                database_config = 'DATABASES = ' + pprint.pformat(dict(settings.DATABASES))
                settingsData, replacements = re.subn(
                    database_pattern, lambda match: database_config, settingsData,
                    count=1, flags=re.DOTALL)
                if replacements != 1:
                    raise RuntimeError('Unable to locate database settings in new source')
                original_settings = os.path.join(installation, 'CyberCP', 'settings.py')
                settings_backup = backed_up_files.get(original_settings)
                if settings_backup:
                    with open(settings_backup) as settings_file:
                        settingsData = merge_cookie_hardening(settings_file.read(), settingsData)
                with open(staged_settings, 'w') as settings_file:
                    settings_file.write(settingsData)
                panel_user = pwd.getpwnam('cyberpanel')
                protect_private_files(staged, panel_user.pw_uid,
                                      grp.getgrnam('cyberpanel').gr_gid)

                peer_key_setup = os.path.join(staged, 'install', 'proxy_identity.py')
                if os.path.isfile(peer_key_setup):
                    subprocess.check_call([sys.executable, peer_key_setup, "--staged-root", staged, "--current-root", installation])

                os.chdir('/usr/local')
                with activate_source(installation, staged) as previous:
                    os.chdir(installation)
                    # The launcher can be a standalone upgrader running against an older panel,
                    # so the identity code is run from the selected checkout. Only the key
                    # directory is prepared here. It needs no database, and the upgrade does
                    # not depend on it: without it the feature stays off. The tables are
                    # created with the other schema work, once the database has answered.
                    multiserver_identity = os.path.join(installation, 'install', 'multiserver_identity.py')
                    if os.path.isfile(multiserver_identity):
                        try:
                            subprocess.check_call([sys.executable, multiserver_identity], cwd=installation)
                        except Exception as error:
                            Upgrade.warn('The Multi-Server Manager key directory was not prepared: %s. '
                                         'The upgrade continues without it and the feature stays off on '
                                         'this server.' % error)
                    Upgrade.staticContent()
                Upgrade.stdOut('Previous installation retained at: ' + previous)

            Upgrade.ensurePostfixLoopbackNetworks()
            Upgrade.ensurePostfixDomainLookup()
            Upgrade.ensureDovecot24LdaConfig()

            # Restore Imunify360 after upgrade
            Upgrade.restoreImunify360()

            # FINAL STEP: Ensure Imunify360 execute permissions are set
            Upgrade.finalImunifyPermissions()

            removed, cleanup_failures = prune_previous_installations(
                installation, previous)
            for removed_path in removed:
                Upgrade.stdOut('Removed superseded rollback installation: ' + removed_path)
            for failed_path, error in cleanup_failures:
                Upgrade.warn('Could not remove superseded rollback '
                             'installation %s: %s' % (failed_path, error))

            return 1, None

        except BaseException as msg:
            return 0, str(msg)

    @staticmethod
    def installLSCPD(branch):
        if Upgrade.SoftUpgrade:
            # The command-line branch below stops the panel for this. In an
            # upgrade started from the panel the binary is changed only when it
            # differs, and the panel restarts on it at once (see the helper).
            try:
                from plogical.panelRuntime import install_panel_server
                result = install_panel_server(select_lscpd_binary(), install_binary_atomically)
                Upgrade.stdOut('Panel server binary %s: %s' % (result['binary'], result['state']), 0)
            except Exception as error:
                Upgrade.warn('The panel server binary was not replaced; the installed one stays in use: '
                             + str(error))
            return
        try:

            if Upgrade.SoftUpgrade == 0:

                Upgrade.stdOut("Starting LSCPD installation..")

                cwd = os.getcwd()

                os.chdir('/usr/local')

                command = 'yum -y install gcc gcc-c++ make autoconf glibc rcs'
                Upgrade.executioner(command, 'LSCPD Pre-reqs [one]', 0)

                ##

                lscpdPath = '/usr/local/lscp/bin/lscpd'

                lscpdSelection = select_lscpd_binary()

                install_binary_atomically(
                    '/usr/local/CyberCP/' + lscpdSelection, lscpdPath)

                command = 'yum -y install pcre-devel openssl-devel expat-devel geoip-devel zlib-devel udns-devel which curl'
                Upgrade.executioner(command, 'LSCPD Pre-reqs [two]', 0)

                try:
                    pwd.getpwnam('lscpd')
                except KeyError:
                    command = 'adduser lscpd -M -d /usr/local/lscp'
                    Upgrade.executioner(command, 'Add user LSCPD', 0)

                try:
                    grp.getgrnam('lscpd')
                except KeyError:
                    command = 'groupadd lscpd'
                    Upgrade.executioner(command, 'Add group LSCPD', 0)

                command = 'usermod -a -G lscpd lscpd'
                Upgrade.executioner(command, 'Add group LSCPD', 0)

                command = 'usermod -a -G lsadm lscpd'
                Upgrade.executioner(command, 'Add group LSCPD', 0)

                command = 'systemctl daemon-reload'
                Upgrade.executioner(command, 'daemon-reload LSCPD', 0)

                command = 'systemctl restart lscpd'
                Upgrade.executioner(command, 'Restart LSCPD', 0)

                os.chdir(cwd)

                Upgrade.stdOut("LSCPD successfully installed!")

        except BaseException as msg:
            Upgrade.stdOut(str(msg) + " [installLSCPD]")
            raise

    ### disable dkim signing in rspamd in ref to https://github.com/usmannasir/cyberpanel/issues/1176
    @staticmethod
    def FixRSPAMDConfig():
        RSPAMDConf = '/etc/rspamd'
        postfixConf = '/etc/postfix/main.cf'

        if os.path.exists(RSPAMDConf):
            DKIMPath = '/etc/rspamd/local.d/dkim_signing.conf'

            WriteToFile = open(DKIMPath, 'w')
            WriteToFile.write('enabled = false;\n')
            WriteToFile.close()

            if os.path.exists(postfixConf):
                appendpath = "/etc/postfix/main.cf"

                lines = open(appendpath, 'r').readlines()

                WriteToFile = open(appendpath, 'w')

                for line in lines:

                    if line.find('smtpd_milters') > -1:
                        continue
                    elif line.find('non_smtpd_milters') > -1:
                        continue
                    elif line.find('milter_default_action') > -1:
                        continue
                    else:
                        WriteToFile.write(line)

                RSPAMDConfContent = '''
### Please do not edit this line, editing this line could break configurations
smtpd_milters = inet:127.0.0.1:8891, inet:127.0.0.1:11332
non_smtpd_milters = $smtpd_milters
milter_default_action = accept
'''
                WriteToFile.write(RSPAMDConfContent)

                WriteToFile.close()

                command = 'systemctl restart postfix && systemctl restart rspamd'
                Upgrade.executioner(command, 'postfix and rspamd restart', 0, True)

    #### if you update this function needs to update this function on plogical.acl.py as well
    @staticmethod
    def fixPermissions():
        try:

            Upgrade.stdOut("Fixing permissions..")

            command = "usermod -G lscpd,lsadm,nobody lscpd"
            Upgrade.executioner(command, 'chown core code', 0)

            command = "usermod -G lscpd,lsadm,nogroup lscpd"
            Upgrade.executioner(command, 'chown core code', 0)

            ###### fix Core CyberPanel permissions

            source_find = "find /usr/local/CyberCP"
            if preserving_csf():
                source_find += " -path /usr/local/CyberCP/configservercsf -prune -o"
            command = source_find + " -type d -exec chmod 0755 {} \\;"
            Upgrade.executioner(command, 'chown core code', 0)

            command = source_find + " -type f -exec chmod 0644 {} \\;"
            Upgrade.executioner(command, 'chown core code', 0)

            command = "chmod -R 755 /usr/local/CyberCP/bin"
            Upgrade.executioner(command, 'chown core code', 0)

            ## change owner

            command = source_find + " -exec chown -h root:root {} +"
            Upgrade.executioner(command, 'chown core code', 0)

            terminalSecretPath = '/usr/local/CyberCP/terminal_jwt_secret'
            if os.path.exists(terminalSecretPath):
                command = "chown cyberpanel:cyberpanel %s" % terminalSecretPath
                Upgrade.executioner(command, 'chown terminal secret', 0)
                command = "chmod 600 %s" % terminalSecretPath
                Upgrade.executioner(command, 'chmod terminal secret', 0)

            ########### Fix LSCPD

            command = "find /usr/local/lscp -type d -exec chmod 0755 {} \\;"
            Upgrade.executioner(command, 'chown core code', 0)

            command = "find /usr/local/lscp -type f -exec chmod 0644 {} \\;"
            Upgrade.executioner(command, 'chown core code', 0)

            command = "chmod -R 755 /usr/local/lscp/bin"
            Upgrade.executioner(command, 'chown core code', 0)

            command = "chmod -R 755 /usr/local/lscp/fcgi-bin"
            Upgrade.executioner(command, 'chown core code', 0)

            command = "chown -R lscpd:lscpd /usr/local/CyberCP/public/phpmyadmin/tmp"
            Upgrade.executioner(command, 'chown core code', 0)

            ## change owner

            command = "chown -R root:root /usr/local/lscp"
            Upgrade.executioner(command, 'chown core code', 0)

            from plogical.legacyWebmail import legacy_data_permission_commands
            for command in legacy_data_permission_commands():
                Upgrade.executioner(command, 'protect legacy webmail data', 0)

            command = "chmod 700 /usr/local/CyberCP/cli/cyberPanel.py"
            Upgrade.executioner(command, 'chown core code', 0)

            command = "chmod 700 /usr/local/CyberCP/plogical/upgradeCritical.py"
            Upgrade.executioner(command, 'chown core code', 0)

            command = "chmod 755 /usr/local/CyberCP/postfixSenderPolicy/client.py"
            Upgrade.executioner(command, 'chown core code', 0)

            command = "chmod 640 /usr/local/CyberCP/CyberCP/settings.py"
            Upgrade.executioner(command, 'chown core code', 0)

            command = "chown root:cyberpanel /usr/local/CyberCP/CyberCP/settings.py"
            Upgrade.executioner(command, 'chown core code', 0)

            # Website users run the panel's helper scripts with this
            # interpreter (their cron jobs, for example), so its configuration
            # must be readable by everyone. It holds no secret.
            if os.path.exists('/usr/local/CyberCP/pyvenv.cfg'):
                command = "chmod 644 /usr/local/CyberCP/pyvenv.cfg"
                Upgrade.executioner(command, 'chmod runtime configuration', 0)

            for path in ('/usr/local/CyberCP/.env', '/usr/local/CyberCP/secret_key'):
                if os.path.exists(path):
                    command = "chown root:cyberpanel %s" % path
                    Upgrade.executioner(command, 'chown panel secrets', 0)
                    command = "chmod 640 %s" % path
                    Upgrade.executioner(command, 'chmod panel secrets', 0)

            backup_env = '/usr/local/CyberCP/.env.backup'
            if os.path.exists(backup_env):
                command = "chown root:root %s" % backup_env
                Upgrade.executioner(command, 'chown environment backup', 0)
                command = "chmod 600 %s" % backup_env
                Upgrade.executioner(command, 'chmod environment backup', 0)

            command = 'chmod +x /usr/local/CyberCP/CLManager/CLPackages.py'
            Upgrade.executioner(command, 'chmod CLPackages', 0)

            files = ['/etc/yum.repos.d/MariaDB.repo', '/etc/pdns/pdns.conf', '/etc/systemd/system/lscpd.service',
                     '/etc/pure-ftpd/pure-ftpd.conf', '/etc/pure-ftpd/pureftpd-pgsql.conf',
                     '/etc/pure-ftpd/pureftpd-mysql.conf', '/etc/pure-ftpd/pureftpd-ldap.conf',
                     '/etc/dovecot/dovecot.conf', '/usr/local/lsws/conf/httpd_config.xml',
                     '/usr/local/lsws/conf/modsec.conf', '/usr/local/lsws/conf/httpd.conf']

            for items in files:
                command = 'chmod 644 %s' % (items)
                Upgrade.executioner(command, 'chown core code', 0)

            impFile = ['/etc/pure-ftpd/pure-ftpd.conf', '/etc/pure-ftpd/pureftpd-pgsql.conf',
                       '/etc/pure-ftpd/pureftpd-mysql.conf', '/etc/pure-ftpd/pureftpd-ldap.conf',
                       '/etc/dovecot/dovecot.conf', '/etc/pdns/pdns.conf', '/etc/pure-ftpd/db/mysql.conf',
                       '/etc/powerdns/pdns.conf']

            for items in impFile:
                command = 'chmod 600 %s' % (items)
                Upgrade.executioner(command, 'chown core code', 0)

            command = 'chmod 640 /etc/postfix/*.cf'
            subprocess.call(command, shell=True)

            command = 'chmod 640 /etc/dovecot/*.conf'
            subprocess.call(command, shell=True)

            command = 'chmod 640 /etc/dovecot/dovecot-sql.conf.ext'
            subprocess.call(command, shell=True)

            fileM = ['/usr/local/lsws/FileManager/', '/usr/local/CyberCP/install/FileManager',
                     '/usr/local/CyberCP/serverStatus/litespeed/FileManager',
                     '/usr/local/lsws/Example/html/FileManager']

            for items in fileM:
                try:
                    shutil.rmtree(items)
                except:
                    pass

            command = 'chmod 755 /etc/pure-ftpd/'
            subprocess.call(command, shell=True)

            command = 'chmod 644 /etc/dovecot/dovecot.conf'
            subprocess.call(command, shell=True)

            command = 'chmod 644 /etc/postfix/main.cf'
            subprocess.call(command, shell=True)

            command = 'chmod 644 /etc/postfix/dynamicmaps.cf'
            subprocess.call(command, shell=True)

            command = 'chmod +x /usr/local/CyberCP/plogical/renew.py'
            Upgrade.executioner(command, command, 0)

            command = 'chmod +x /usr/local/CyberCP/CLManager/CLPackages.py'
            Upgrade.executioner(command, command, 0)

            clScripts = ['/usr/local/CyberCP/CLScript/panel_info.py',
                         '/usr/local/CyberCP/CLScript/CloudLinuxPackages.py',
                         '/usr/local/CyberCP/CLScript/CloudLinuxUsers.py',
                         '/usr/local/CyberCP/CLScript/CloudLinuxDomains.py'
                , '/usr/local/CyberCP/CLScript/CloudLinuxResellers.py',
                         '/usr/local/CyberCP/CLScript/CloudLinuxAdmins.py',
                         '/usr/local/CyberCP/CLScript/CloudLinuxDB.py', '/usr/local/CyberCP/CLScript/UserInfo.py']

            for items in clScripts:
                command = 'chmod +x %s' % (items)
                Upgrade.executioner(command, 0)

            command = 'chmod 600 /usr/local/CyberCP/plogical/adminPass.py'
            Upgrade.executioner(command, 0)

            command = 'chmod 600 /etc/cagefs/exclude/cyberpanelexclude'
            Upgrade.executioner(command, 0)

            command = "find /usr/local/CyberCP/ -name '*.pyc' -delete"
            Upgrade.executioner(command, 0)

            if os.path.exists(Upgrade.CentOSPath) or os.path.exists(Upgrade.openEulerPath):
                command = 'chown root:pdns /etc/pdns/pdns.conf'
                Upgrade.executioner(command, 0)

                command = 'chmod 640 /etc/pdns/pdns.conf'
                Upgrade.executioner(command, 0)
            else:
                command = 'chown root:pdns /etc/powerdns/pdns.conf'
                Upgrade.executioner(command, 0)

                command = 'chmod 640 /etc/powerdns/pdns.conf'
                Upgrade.executioner(command, 0)

            command = 'chmod 640 /usr/local/lscp/cyberpanel/logs/access.log'
            Upgrade.executioner(command, 0)

            ###

            WriteToFile = open('/etc/fstab', 'a')
            WriteToFile.write('proc    /proc        proc        defaults,hidepid=2    0 0\n')
            WriteToFile.close()

            command = 'mount -o remount,rw,hidepid=2 /proc'
            Upgrade.executioner(command, 0)

            ###

            CentOSPath = '/etc/redhat-release'
            openEulerPath = '/etc/openEuler-release'

            if not os.path.exists(CentOSPath) or not os.path.exists(openEulerPath):
                group = 'nobody'
            else:
                group = 'nogroup'

            command = 'chown root:%s /usr/local/lsws/logs' % (group)
            Upgrade.executioner(command, 0)

            command = 'chmod 750 /usr/local/lsws/logs'
            Upgrade.executioner(command, 0)

            ## symlink protection

            writeToFile = open('/usr/lib/sysctl.d/50-default.conf', 'a')
            writeToFile.writelines('fs.protected_hardlinks = 1\n')
            writeToFile.writelines('fs.protected_symlinks = 1\n')
            writeToFile.close()

            command = 'sysctl --system'
            Upgrade.executioner(command, 0)

            command = 'chmod 700 %s' % ('/home/cyberpanel')
            Upgrade.executioner(command, 0)

            destPrivKey = "/usr/local/lscp/conf/key.pem"

            command = 'chmod 600 %s' % (destPrivKey)
            Upgrade.executioner(command, 0)

            Upgrade.stdOut("Permissions updated.")

        except BaseException as msg:
            Upgrade.stdOut(str(msg) + " [fixPermissions]")

    @staticmethod
    def AutoUpgradeAcme():
        command = '/root/.acme.sh/acme.sh --upgrade --auto-upgrade'
        Upgrade.executioner(command, command, 0)
        command = '/root/.acme.sh/acme.sh --set-default-ca  --server  letsencrypt'
        Upgrade.executioner(command, command, 0)

    @staticmethod
    def installPHP73():
        # Retain this entry point for callers, but preserve the operator's PHP
        # branch selection. Required panel PHP is handled by setupPHPSymlink.
        from plogical.phpPackageUpgrade import upgrade_installed_php
        command = upgrade_installed_php(log=Upgrade.stdOut)
        Upgrade.stdOut('Updated installed PHP packages.' if command else
                       'No packaged PHP runtimes found; preserving the existing selection.')

    @staticmethod
    def someDirectories():
        command = "mkdir -p /usr/local/lscpd/admin/"
        Upgrade.executioner(command, 0)

        command = "mkdir -p /usr/local/lscp/cyberpanel/logs"
        Upgrade.executioner(command, 0)

    @staticmethod
    def upgradeDovecot():
        try:
            Upgrade.stdOut("Upgrading Dovecot..")
            CentOSPath = '/etc/redhat-release'
            openEulerPath = '/etc/openEuler-release'

            dovecotConfPath = '/etc/dovecot/'
            postfixConfPath = '/etc/postfix/'

            ## Take backup of configurations

            configbackups = '/home/cyberpanel/configbackups'

            command = 'mkdir %s' % (configbackups)
            Upgrade.executioner(command, 0)

            command = 'cp -pR %s %s' % (dovecotConfPath, configbackups)
            Upgrade.executioner(command, 0)

            command = 'cp -pR %s %s' % (postfixConfPath, configbackups)
            Upgrade.executioner(command, 0)

            if Upgrade.FindOperatingSytem() == CENTOS8 or Upgrade.FindOperatingSytem() == CENTOS7 or Upgrade.FindOperatingSytem() == openEuler22 or Upgrade.FindOperatingSytem() == openEuler20:

                command = "yum makecache -y"
                Upgrade.executioner(command, 0)

                command = "yum update -y"
                Upgrade.executioner(command, 0)

                if Upgrade.FindOperatingSytem() == CENTOS8:
                    command = 'dnf remove dovecot23 dovecot23-mysql -y'
                    Upgrade.executioner(command, 0)

                    command = 'dnf install --enablerepo=gf-plus dovecot23 dovecot23-mysql -y'
                    Upgrade.executioner(command, 0)

                import django
                os.environ.setdefault("DJANGO_SETTINGS_MODULE", "CyberCP.settings")
                django.setup()
                from mailServer.models import EUsers

                Upgrade.stdOut("Upgrading passwords...")
                for items in EUsers.objects.all():
                    if items.password.find('CRYPT') > -1:
                        continue
                    command = 'doveadm pw -p %s' % (items.password)
                    try:
                        items.password = subprocess.check_output(shlex.split(command)).decode("utf-8").strip('\n')
                    except Exception as e:
                        Upgrade.stdOut(f"Error hashing password for {items.email}: {str(e)}")
                        continue
                    items.save()

                command = "systemctl restart dovecot"
                Upgrade.executioner(command, 0)

                ### Postfix Upgrade

                command = 'yum remove postfix -y'
                Upgrade.executioner(command, 0)

                command = 'yum clean all'
                Upgrade.executioner(command, 0)

                if Upgrade.FindOperatingSytem() == CENTOS7:
                    command = 'yum makecache fast'
                else:
                    command = 'yum makecache -y'

                Upgrade.executioner(command, 0)

                if Upgrade.FindOperatingSytem() == CENTOS7:
                    command = 'yum install --enablerepo=gf-plus -y postfix3 postfix3-ldap postfix3-mysql postfix3-pcre'
                else:
                    command = 'dnf install --enablerepo=gf-plus postfix3 postfix3-mysql -y'

                Upgrade.executioner(command, 0)

                ### Restore dovecot/postfix conf

                command = 'cp -pR %s/dovecot/ /etc/' % (configbackups)
                Upgrade.executioner(command, 0)

                command = 'cp -pR %s/postfix/ /etc/' % (configbackups)
                Upgrade.executioner(command, 0)

                ## Restored

                command = 'systemctl restart postfix'
                Upgrade.executioner(command, 0)
            elif Upgrade.FindOperatingSytem() == Ubuntu20 or Upgrade.FindOperatingSytem() == Ubuntu22 or Upgrade.FindOperatingSytem() == Ubuntu24:

                debPath = '/etc/apt/sources.list.d/dovecot.list'
                # writeToFile = open(debPath, 'w')
                # writeToFile.write('deb https://repo.dovecot.org/ce-2.3-latest/ubuntu/focal focal main\n')
                # writeToFile.close()
                #
                # command = "apt update -y"
                # Upgrade.executioner(command, command)
                #
                # command = 'dpkg --configure -a'
                # subprocess.call(command, shell=True)
                #
                # command = 'apt --fix-broken install -y'
                # subprocess.call(command, shell=True)
                #
                # command = 'DEBIAN_FRONTEND=noninteractive DEBIAN_PRIORITY=critical apt -o Dpkg::Options::="--force-confdef" -o Dpkg::Options::="--force-confold" upgrade -y'
                # subprocess.call(command, shell=True)

            dovecotConf = '/etc/dovecot/dovecot.conf'

            try:
                dovecotContent = open(dovecotConf, 'r').read()
            except Exception as e:
                Upgrade.stdOut(f"Error reading dovecot config: {str(e)}")
                dovecotContent = ""

            if dovecotContent and dovecotContent.find('service stats') == -1:
                writeToFile = open(dovecotConf, 'a')

                content = """\nservice stats {
    unix_listener stats-reader {
        user = vmail
        group = vmail
        mode = 0660
    }
    unix_listener stats-writer {
        user = vmail
        group = vmail
        mode = 0660
    }
}\n"""

                writeToFile.write(content)
                writeToFile.close()

            # Fix mailbox auto-creation issue
            if dovecotContent and dovecotContent.find('lda_mailbox_autocreate') == -1:
                Upgrade.stdOut("Enabling mailbox auto-creation in dovecot...")
                
                # Add mailbox auto-creation settings to protocol lda section
                try:
                    dovecotContent = open(dovecotConf, 'r').read()
                except Exception as e:
                    Upgrade.stdOut(f"Error reading dovecot config: {str(e)}")
                    dovecotContent = ""
                
                if dovecotContent and dovecotContent.find('protocol lda') > -1:
                    # Update existing protocol lda section
                    import re
                    pattern = r'(protocol lda\s*{[^}]*)'
                    replacement = r'\1\n    lda_mailbox_autocreate = yes\n    lda_mailbox_autosubscribe = yes'
                    if isinstance(dovecotContent, str):
                        dovecotContent = re.sub(pattern, replacement, dovecotContent)
                    
                    writeToFile = open(dovecotConf, 'w')
                    writeToFile.write(dovecotContent)
                    writeToFile.close()
                else:
                    # Add new protocol lda section
                    writeToFile = open(dovecotConf, 'a')
                    content = """\nprotocol lda {
    lda_mailbox_autocreate = yes
    lda_mailbox_autosubscribe = yes
}\n"""
                    writeToFile.write(content)
                    writeToFile.close()

                command = 'systemctl restart dovecot'
                Upgrade.executioner(command, command, 0)

                command = 'rm -rf %s' % (configbackups)
                Upgrade.executioner(command, command, 0)

            Upgrade.stdOut("Dovecot upgraded.")

        except BaseException as msg:
            Upgrade.stdOut(str(msg) + " [upgradeDovecot]")

    @staticmethod
    def installRestic():
        CentOSPath = '/etc/redhat-release'
        openEulerPath = '/etc/openEuler-release'

        if os.path.exists(CentOSPath) or os.path.exists(openEulerPath):
            if Upgrade.installedOutput.find('restic') == -1:
                command = 'yum install restic -y'
                Upgrade.executioner(command, 'Install Restic')
                command = 'restic self-update'
                Upgrade.executioner(command, 'Install Restic')
        else:

            if Upgrade.installedOutput.find('restic/bionic,now 0.8') == -1:
                command = 'apt-get update -y'
                Upgrade.executioner(command, 'Install Restic')

                command = 'apt-get install restic -y'
                Upgrade.executioner(command, 'Install Restic')

                command = 'restic self-update'
                Upgrade.executioner(command, 'Install Restic')

    @staticmethod
    def UpdateMaxSSLCons():
        command = "sed -i 's|<maxConnections>2000</maxConnections>|<maxConnections>10000</maxConnections>|g' /usr/local/lsws/conf/httpd_config.xml"
        Upgrade.executioner(command, 0)

        command = "sed -i 's|<maxSSLConnections>200</maxSSLConnections>|<maxSSLConnections>10000</maxSSLConnections>|g' /usr/local/lsws/conf/httpd_config.xml"
        Upgrade.executioner(command, 0)

    @staticmethod
    def installCLScripts():
        try:

            CentOSPath = '/etc/redhat-release'
            openEulerPath = '/etc/openEuler-release'

            if os.path.exists(CentOSPath) or os.path.exists(openEulerPath):
                command = 'mkdir -p /opt/cpvendor/etc/'
                Upgrade.executioner(command, 0)

                content = """[integration_scripts]

panel_info = /usr/local/CyberCP/CLScript/panel_info.py
packages = /usr/local/CyberCP/CLScript/CloudLinuxPackages.py
users = /usr/local/CyberCP/CLScript/CloudLinuxUsers.py
domains = /usr/local/CyberCP/CLScript/CloudLinuxDomains.py
resellers = /usr/local/CyberCP/CLScript/CloudLinuxResellers.py
admins = /usr/local/CyberCP/CLScript/CloudLinuxAdmins.py
db_info = /usr/local/CyberCP/CLScript/CloudLinuxDB.py

[lvemanager_config]
ui_user_info = /usr/local/CyberCP/CLScript/UserInfo.py
base_path = /usr/local/lvemanager
run_service = 1
service_port = 9000
"""

                if not os.path.exists('/opt/cpvendor/etc/integration.ini'):
                    writeToFile = open('/opt/cpvendor/etc/integration.ini', 'w')
                    writeToFile.write(content)
                    writeToFile.close()

                command = 'mkdir -p /etc/cagefs/exclude'
                Upgrade.executioner(command, command, 0)

                content = """cyberpanel
docker
ftpuser
lscpd
opendkim
pdns
vmail
"""

                writeToFile = open('/etc/cagefs/exclude/cyberpanelexclude', 'w')
                writeToFile.write(content)
                writeToFile.close()

        except:
            pass

    @staticmethod
    def runSomeImportantBash():
        # upgrade.py bootstraps against the OLD installed tree. This phase runs
        # only after downloadAndUpgrade has activated the requested new source.
        from plogical.olsHtaccessReload import migrate_cron

        # Remove invalid crons from /etc/crontab Reference: https://github.com/usmannasir/cyberpanel/issues/216
        command = """sed -i '/CyberCP/d' /etc/crontab"""
        Upgrade.executioner(command, command, 0, True)

        # Ensure log directory exists for scheduled scans
        if not os.path.exists('/usr/local/lscp/logs'):
            try:
                os.makedirs('/usr/local/lscp/logs', mode=0o755)
            except:
                pass

        if os.path.exists('/usr/local/lsws/conf/httpd.conf'):
            # Setup /usr/local/lsws/conf/httpd.conf to use new Logformat standard for better stats and accesslogs
            command = """sed -i "s|^LogFormat.*|LogFormat '%h %l %u %t \"%r\" %>s %b \"%{Referer}i\" \"%{User-Agent}i\"' combined|g" /usr/local/lsws/conf/httpd.conf"""
            Upgrade.executioner(command, command, 0, True)

        # Fix all existing vhost confs to use new Logformat standard for better stats and accesslogs
        command = """find /usr/local/lsws/conf/vhosts/ -type f -name 'vhost.conf' -exec sed -i "s/.*CustomLog.*/    LogFormat '%h %l %u %t \"%r\" %>s %b \"%{Referer}i\" \"%{User-Agent}i\"' combined\n&/g" {} \\;"""
        Upgrade.executioner(command, command, 0, True)

        # Install any Cyberpanel missing crons to root crontab so its visible to users via crontab -l as root user

        # Install findBWUsage cron if missing

        CentOSPath = '/etc/redhat-release'
        openEulerPath = '/etc/openEuler-release'

        if os.path.exists(CentOSPath) or os.path.exists(openEulerPath):
            cronPath = '/var/spool/cron/root'
        else:
            cronPath = '/var/spool/cron/crontabs/root'

        if os.path.exists(cronPath):
            with open(cronPath, 'r') as cron_file:
                data = cron_file.read()
            updated = migrate_cron(stagger_renewal_cron(data),
                                   os.path.exists('/usr/local/lsws/bin/openlitespeed'))
            if updated != data:
                with open(cronPath, 'w') as cron_file:
                    cron_file.write(updated)
                data = updated

            if data.find('findBWUsage') == -1:
                content = """
0 * * * * /usr/local/CyberCP/bin/python /usr/local/CyberCP/plogical/findBWUsage.py >/dev/null 2>&1
0 * * * * /usr/local/CyberCP/bin/python /usr/local/CyberCP/postfixSenderPolicy/client.py hourlyCleanup >/dev/null 2>&1
0 0 1 * * /usr/local/CyberCP/bin/python /usr/local/CyberCP/postfixSenderPolicy/client.py monthlyCleanup >/dev/null 2>&1
0 2 * * * /usr/local/CyberCP/bin/python /usr/local/CyberCP/plogical/upgradeCritical.py >/dev/null 2>&1
45 4 * * 4 /usr/local/CyberCP/bin/python /usr/local/CyberCP/plogical/renew.py >/dev/null 2>&1
7 0 * * * "/root/.acme.sh"/acme.sh --cron --home "/root/.acme.sh" > /dev/null

* * * * * /usr/local/CyberCP/bin/python /usr/local/CyberCP/manage.py run_scheduled_scans >/usr/local/lscp/logs/scheduled_scans.log 2>&1
"""

                writeToFile = open(cronPath, 'a')
                writeToFile.write(content)
                writeToFile.close()

            if data.find('IncScheduler.py') == -1:
                content = """
0 12 * * * /usr/local/CyberCP/bin/python /usr/local/CyberCP/IncBackups/IncScheduler.py Daily
0 0 * * 0 /usr/local/CyberCP/bin/python /usr/local/CyberCP/IncBackups/IncScheduler.py Weekly
"""
                writeToFile = open(cronPath, 'a')
                writeToFile.write(content)
                writeToFile.close()

            if data.find("IncScheduler.py '30 Minutes'") == -1:
                content = """
*/30 * * * * /usr/local/CyberCP/bin/python /usr/local/CyberCP/IncBackups/IncScheduler.py '30 Minutes'
0 * * * * /usr/local/CyberCP/bin/python /usr/local/CyberCP/IncBackups/IncScheduler.py '1 Hour'
0 */6 * * * /usr/local/CyberCP/bin/python /usr/local/CyberCP/IncBackups/IncScheduler.py '6 Hours'
0 */12 * * * /usr/local/CyberCP/bin/python /usr/local/CyberCP/IncBackups/IncScheduler.py '12 Hours'
0 1 * * * /usr/local/CyberCP/bin/python /usr/local/CyberCP/IncBackups/IncScheduler.py '1 Day'
0 0 */3 * * /usr/local/CyberCP/bin/python /usr/local/CyberCP/IncBackups/IncScheduler.py '3 Days'
0 0 * * 0 /usr/local/CyberCP/bin/python /usr/local/CyberCP/IncBackups/IncScheduler.py '1 Week'
"""
                writeToFile = open(cronPath, 'a')
                writeToFile.write(content)
                writeToFile.close()

            # Add AI Scanner scheduled scans cron job if missing
            if data.find('run_scheduled_scans') == -1:
                content = """
* * * * * /usr/local/CyberCP/bin/python /usr/local/CyberCP/manage.py run_scheduled_scans >/usr/local/lscp/logs/scheduled_scans.log 2>&1
"""
                writeToFile = open(cronPath, 'a')
                writeToFile.write(content)
                writeToFile.close()

            # PDNS service watchdog (catalog-zone schema bug + general
            # restart-loop detector). See plogical/pdnsHealthCheck.py.
            if data.find('pdnsHealthCheck.py') == -1:
                content = """
*/5 * * * * /usr/local/CyberCP/bin/python /usr/local/CyberCP/plogical/pdnsHealthCheck.py >/dev/null 2>&1
"""
                writeToFile = open(cronPath, 'a')
                writeToFile.write(content)
                writeToFile.close()


        else:
            content = """
0 * * * * /usr/local/CyberCP/bin/python /usr/local/CyberCP/plogical/findBWUsage.py >/dev/null 2>&1
0 * * * * /usr/local/CyberCP/bin/python /usr/local/CyberCP/postfixSenderPolicy/client.py hourlyCleanup >/dev/null 2>&1
0 0 1 * * /usr/local/CyberCP/bin/python /usr/local/CyberCP/postfixSenderPolicy/client.py monthlyCleanup >/dev/null 2>&1
0 2 * * * /usr/local/CyberCP/bin/python /usr/local/CyberCP/plogical/upgradeCritical.py >/dev/null 2>&1
45 4 * * 4 /usr/local/CyberCP/bin/python /usr/local/CyberCP/plogical/renew.py >/dev/null 2>&1
7 0 * * * "/root/.acme.sh"/acme.sh --cron --home "/root/.acme.sh" > /dev/null
0 0 * * * /usr/local/CyberCP/bin/python /usr/local/CyberCP/IncBackups/IncScheduler.py Daily
0 0 * * 0 /usr/local/CyberCP/bin/python /usr/local/CyberCP/IncBackups/IncScheduler.py Weekly
* * * * * /usr/local/CyberCP/bin/python /usr/local/CyberCP/manage.py run_scheduled_scans >/usr/local/lscp/logs/scheduled_scans.log 2>&1
*/5 * * * * /usr/local/CyberCP/bin/python /usr/local/CyberCP/plogical/pdnsHealthCheck.py >/dev/null 2>&1
"""
            content = migrate_cron(content, os.path.exists('/usr/local/lsws/bin/openlitespeed'))
            writeToFile = open(cronPath, 'w')
            writeToFile.write(content)
            writeToFile.close()

        if not os.path.exists(CentOSPath) or not os.path.exists(openEulerPath):
            command = 'chmod 600 %s' % (cronPath)
            Upgrade.executioner(command, 0)

    @staticmethod
    def UpdateConfigOfCustomACL():
        sys.path.append('/usr/local/CyberCP')
        os.environ.setdefault("DJANGO_SETTINGS_MODULE", "CyberCP.settings")
        import django
        django.setup()
        from loginSystem.models import ACL
        for acl in ACL.objects.all():
            if acl.name == 'admin' or acl.name == 'reseller' or acl.name == 'user':
                continue
            elif acl.config == '{}':
                acl.config = '{"adminStatus":%s, "versionManagement": %s, "createNewUser": %s, "listUsers": %s, "deleteUser": %s, "resellerCenter": %s, "changeUserACL": %s, "createWebsite": %s, "modifyWebsite": %s, "suspendWebsite": %s, "deleteWebsite": %s, "createPackage": %s, "listPackages": %s, "deletePackage": %s, "modifyPackage": %s, "createDatabase": %s, "deleteDatabase": %s, "listDatabases": %s, "createNameServer": %s, "createDNSZone": %s, "deleteZone": %s, "addDeleteRecords": %s, "createEmail": %s, "listEmails": %s, "deleteEmail": %s, "emailForwarding": %s, "changeEmailPassword": %s, "dkimManager": %s, "createFTPAccount": %s, "deleteFTPAccount": %s, "listFTPAccounts": %s, "createBackup": %s, "restoreBackup": %s, "addDeleteDestinations": %s, "scheduleBackups": %s, "remoteBackups": %s, "googleDriveBackups": %s, "manageSSL": %s, "hostnameSSL": %s, "mailServerSSL": %s }' \
                             % (str(acl.adminStatus), str(acl.versionManagement), str(acl.createNewUser),
                                str(acl.listUsers), str(acl.deleteUser), str(acl.resellerCenter),
                                str(acl.changeUserACL),
                                str(acl.createWebsite), str(acl.modifyWebsite), str(acl.suspendWebsite),
                                str(acl.deleteWebsite),
                                str(acl.createPackage), str(acl.listPackages), str(acl.deletePackage),
                                str(acl.modifyPackage),
                                str(acl.createDatabase), str(acl.deleteDatabase), str(acl.listDatabases),
                                str(acl.createNameServer),
                                str(acl.createDNSZone), str(acl.deleteZone), str(acl.addDeleteRecords),
                                str(acl.createEmail),
                                str(acl.listEmails), str(acl.deleteEmail), str(acl.emailForwarding),
                                str(acl.changeEmailPassword),
                                str(acl.dkimManager), str(acl.createFTPAccount), str(acl.deleteFTPAccount),
                                str(acl.listFTPAccounts),
                                str(acl.createBackup), str(acl.restoreBackup), str(acl.addDeleteDestinations),
                                str(acl.scheduleBackups), str(acl.remoteBackups), '1',
                                str(acl.manageSSL), str(acl.hostnameSSL), str(acl.mailServerSSL))
            try:
                effective_admin_status = int(json.loads(acl.config).get('adminStatus', 0) or 0)
            except (TypeError, ValueError, json.JSONDecodeError):
                effective_admin_status = 0
            if acl.adminStatus != effective_admin_status:
                acl.adminStatus = effective_admin_status
            acl.save()

    @staticmethod
    def CreateMissingPoolsforFPM():
        ##### apache configs

        CentOSPath = '/etc/redhat-release'

        if os.path.exists(CentOSPath):

            serverRootPath = '/etc/httpd'
            configBasePath = '/etc/httpd/conf.d/'
            php54Path = '/opt/remi/php54/root/etc/php-fpm.d/'
            php55Path = '/opt/remi/php55/root/etc/php-fpm.d/'
            php56Path = '/etc/opt/remi/php56/php-fpm.d/'
            php70Path = '/etc/opt/remi/php70/php-fpm.d/'
            php71Path = '/etc/opt/remi/php71/php-fpm.d/'
            php72Path = '/etc/opt/remi/php72/php-fpm.d/'
            php73Path = '/etc/opt/remi/php73/php-fpm.d/'

            php74Path = '/etc/opt/remi/php74/php-fpm.d/'

            php80Path = '/etc/opt/remi/php80/php-fpm.d/'
            php81Path = '/etc/opt/remi/php81/php-fpm.d/'
            php82Path = '/etc/opt/remi/php82/php-fpm.d/'

            php83Path = '/etc/opt/remi/php83/php-fpm.d/'
            php84Path = '/etc/opt/remi/php84/php-fpm.d/'
            php85Path = '/etc/opt/remi/php85/php-fpm.d/'

            serviceName = 'httpd'
            sockPath = '/var/run/php-fpm/'
            runAsUser = 'apache'
        else:
            serverRootPath = '/etc/apache2'
            configBasePath = '/etc/apache2/sites-enabled/'

            php54Path = '/etc/php/5.4/fpm/pool.d/'
            php55Path = '/etc/php/5.5/fpm/pool.d/'
            php56Path = '/etc/php/5.6/fpm/pool.d/'
            php70Path = '/etc/php/7.0/fpm/pool.d/'
            php71Path = '/etc/php/7.1/fpm/pool.d/'
            php72Path = '/etc/php/7.2/fpm/pool.d/'
            php73Path = '/etc/php/7.3/fpm/pool.d/'

            php74Path = '/etc/php/7.4/fpm/pool.d/'
            php80Path = '/etc/php/8.0/fpm/pool.d/'
            php81Path = '/etc/php/8.1/fpm/pool.d/'
            php82Path = '/etc/php/8.2/fpm/pool.d/'
            php83Path = '/etc/php/8.3/fpm/pool.d/'
            php84Path = '/etc/php/8.4/fpm/pool.d/'
            php85Path = '/etc/php/8.5/fpm/pool.d/'

            serviceName = 'apache2'
            sockPath = '/var/run/php/'
            runAsUser = 'www-data'

        #####

        if not os.path.exists(serverRootPath):
            return 1

        if os.path.exists(php54Path):
            content = f"""
[php54default]
user = {runAsUser}
group = {runAsUser}
listen ={sockPath}php5.4-fpm.sock
listen.owner = {runAsUser}
listen.group = {runAsUser}
pm = dynamic
pm.max_children = 5
pm.start_servers = 2
pm.min_spare_servers = 1
pm.max_spare_servers = 3
"""
            WriteToFile = open(f'{php54Path}www.conf', 'w')
            WriteToFile.write(content)
            WriteToFile.close()

        if os.path.exists(php55Path):
            content = f'''
[php55default]
user = {runAsUser}
group = {runAsUser}
listen ={sockPath}php5.5-fpm.sock
listen.owner = {runAsUser}
listen.group = {runAsUser}
pm = dynamic
pm.max_children = 5
pm.start_servers = 2
pm.min_spare_servers = 1
pm.max_spare_servers = 3
'''
            WriteToFile = open(f'{php55Path}www.conf', 'w')
            WriteToFile.write(content)
            WriteToFile.close()

        if os.path.exists(php56Path):
            content = f'''
[php56default]
user = {runAsUser}
group = {runAsUser}
listen ={sockPath}php5.6-fpm.sock
listen.owner = {runAsUser}
listen.group = {runAsUser}
pm = dynamic
pm.max_children = 5
pm.start_servers = 2
pm.min_spare_servers = 1
pm.max_spare_servers = 3
'''
            WriteToFile = open(f'{php56Path}www.conf', 'w')
            WriteToFile.write(content)
            WriteToFile.close()

        if os.path.exists(php70Path):
            content = f'''
[php70default]
user = {runAsUser}
group = {runAsUser}
listen ={sockPath}php7.0-fpm.sock
listen.owner = {runAsUser}
listen.group = {runAsUser}
pm = dynamic
pm.max_children = 5
pm.start_servers = 2
pm.min_spare_servers = 1
pm.max_spare_servers = 3
'''
            WriteToFile = open(f'{php70Path}www.conf', 'w')
            WriteToFile.write(content)
            WriteToFile.close()

        if os.path.exists(php71Path):
            content = f'''
[php71default]
user = {runAsUser}
group = {runAsUser}
listen ={sockPath}php7.1-fpm.sock
listen.owner = {runAsUser}
listen.group = {runAsUser}
pm = dynamic
pm.max_children = 5
pm.start_servers = 2
pm.min_spare_servers = 1
pm.max_spare_servers = 3
'''
            WriteToFile = open(f'{php71Path}www.conf', 'w')
            WriteToFile.write(content)
            WriteToFile.close()

        if os.path.exists(php72Path):
            content = f'''
[php72default]
user = {runAsUser}
group = {runAsUser}
listen ={sockPath}php7.2-fpm.sock
listen.owner = {runAsUser}
listen.group = {runAsUser}
pm = dynamic
pm.max_children = 5
pm.start_servers = 2
pm.min_spare_servers = 1
pm.max_spare_servers = 3
'''
            WriteToFile = open(f'{php72Path}www.conf', 'w')
            WriteToFile.write(content)
            WriteToFile.close()

        if os.path.exists(php73Path):
            content = f'''
[php73default]
user = {runAsUser}
group = {runAsUser}
listen ={sockPath}php7.3-fpm.sock
listen.owner = {runAsUser}
listen.group = {runAsUser}
pm = dynamic
pm.max_children = 5
pm.start_servers = 2
pm.min_spare_servers = 1
pm.max_spare_servers = 3
'''
            WriteToFile = open(f'{php73Path}www.conf', 'w')
            WriteToFile.write(content)
            WriteToFile.close()

        if os.path.exists(php74Path):
            content = f'''
[php74default]
user = {runAsUser}
group = {runAsUser}
listen ={sockPath}php7.4-fpm.sock
listen.owner = {runAsUser}
listen.group = {runAsUser}
pm = dynamic
pm.max_children = 5
pm.start_servers = 2
pm.min_spare_servers = 1
pm.max_spare_servers = 3
'''
            WriteToFile = open(f'{php74Path}www.conf', 'w')
            WriteToFile.write(content)
            WriteToFile.close()

        if os.path.exists(php80Path):
            content = f'''
[php80default]
user = {runAsUser}
group = {runAsUser}
listen ={sockPath}php8.0-fpm.sock
listen.owner = {runAsUser}
listen.group = {runAsUser}
pm = dynamic
pm.max_children = 5
pm.start_servers = 2
pm.min_spare_servers = 1
pm.max_spare_servers = 3

'''
            WriteToFile = open(f'{php80Path}www.conf', 'w')
            WriteToFile.write(content)
            WriteToFile.close()

        if os.path.exists(php81Path):
            content = f'''
[php81default]
user = {runAsUser}
group = {runAsUser}
listen ={sockPath}php8.1-fpm.sock
listen.owner = {runAsUser}
listen.group = {runAsUser}
pm = dynamic
pm.max_children = 5
pm.start_servers = 2
pm.min_spare_servers = 1
pm.max_spare_servers = 3

'''
            WriteToFile = open(f'{php81Path}www.conf', 'w')
            WriteToFile.write(content)
            WriteToFile.close()
        if os.path.exists(php82Path):
            content = f'''
[php82default]
user = {runAsUser}
group = {runAsUser}
listen ={sockPath}php8.2-fpm.sock
listen.owner = {runAsUser}
listen.group = {runAsUser}
pm = dynamic
pm.max_children = 5
pm.start_servers = 2
pm.min_spare_servers = 1
pm.max_spare_servers = 3
            
'''
            WriteToFile = open(f'{php82Path}www.conf', 'w')
            WriteToFile.write(content)
            WriteToFile.close()

        if os.path.exists(php83Path):
            content = f'''
[php83default]
user = {runAsUser}
group = {runAsUser}
listen ={sockPath}php8.3-fpm.sock
listen.owner = {runAsUser}
listen.group = {runAsUser}
pm = dynamic
pm.max_children = 5
pm.start_servers = 2
pm.min_spare_servers = 1
pm.max_spare_servers = 3
'''
            WriteToFile = open(f'{php83Path}www.conf', 'w')
            WriteToFile.write(content)
            WriteToFile.close()

        if os.path.exists(php84Path):
            content = f'''
[php84default]
user = {runAsUser}
group = {runAsUser}
listen ={sockPath}php8.4-fpm.sock
listen.owner = {runAsUser}
listen.group = {runAsUser}
pm = dynamic
pm.max_children = 5
pm.start_servers = 2
pm.min_spare_servers = 1
pm.max_spare_servers = 3
'''
            WriteToFile = open(f'{php84Path}www.conf', 'w')
            WriteToFile.write(content)
            WriteToFile.close()

        if os.path.exists(php85Path):
            content = f'''
[php85default]
user = {runAsUser}
group = {runAsUser}
listen ={sockPath}php8.5-fpm.sock
listen.owner = {runAsUser}
listen.group = {runAsUser}
pm = dynamic
pm.max_children = 5
pm.start_servers = 2
pm.min_spare_servers = 1
pm.max_spare_servers = 3
'''
            WriteToFile = open(f'{php85Path}www.conf', 'w')
            WriteToFile.write(content)
            WriteToFile.close()

    @staticmethod
    def setupPHPSymlink():
        try:
            # Check if PHP 8.3 exists
            if not os.path.exists('/usr/local/lsws/lsphp83/bin/php'):
                Upgrade.stdOut("PHP 8.3 not found, installing it first...")
                
                # Install PHP 8.3 based on OS
                if os.path.exists(Upgrade.CentOSPath) or os.path.exists(Upgrade.openEulerPath):
                    command = 'yum install lsphp83 lsphp83-* -y'
                    Upgrade.executioner(command, 'Install PHP 8.3', 0)
                else:
                    Upgrade.executioner(
                        'env DEBIAN_FRONTEND=noninteractive apt-get update',
                        'Update package index for PHP 8.3',
                        0,
                    )
                    Upgrade.executioner(
                        'env DEBIAN_FRONTEND=noninteractive apt-get -y install lsphp83 lsphp83-*',
                        'Install PHP 8.3',
                        0,
                    )
                
                # Verify installation
                if not os.path.exists('/usr/local/lsws/lsphp83/bin/php'):
                    Upgrade.stdOut('[ERROR] Failed to install PHP 8.3')
                    return 0
            
            # Remove existing PHP symlink if it exists (os.path.lexists catches broken symlinks too)
            if os.path.lexists('/usr/bin/php'):
                os.remove('/usr/bin/php')

            # Create symlink to PHP 8.3
            command = 'ln -s /usr/local/lsws/lsphp83/bin/php /usr/bin/php'
            Upgrade.executioner(command, 'Setup PHP Symlink to 8.3', 0)

            Upgrade.stdOut("PHP symlink updated to PHP 8.3 successfully.")

        except BaseException as msg:
            Upgrade.stdOut('[ERROR] ' + str(msg) + " [setupPHPSymlink]")
            return 0

        return 1

    @staticmethod
    def installPanelPHP():
        destination = '/usr/local/lscp/fcgi-bin/lsphp'
        for version in ('83', '84', '85', '82', '81', '80', '74'):
            source = '/usr/local/lsws/lsphp%s/bin/lsphp' % version
            if os.path.isfile(source) and os.access(source, os.X_OK):
                install_binary_atomically(source, destination)
                return
        if os.path.isfile(destination) and os.access(destination, os.X_OK) \
                and os.path.getsize(destination):
            Upgrade.stdOut('Keeping the existing panel PHP executable.')
            return
        raise RuntimeError('No usable LSAPI PHP executable is available for the panel')

    @staticmethod
    def startPanelUpgradeLog():
        """Begin the log the upgrade page shows.

        Lines of an earlier run would be shown as if they belonged to this
        one. The log can hold details of this server, so only the panel's own
        account may read it.
        """
        try:
            descriptor = os.open(Upgrade.LogPathNew,
                                 os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
            try:
                panel_user = pwd.getpwnam('cyberpanel')
                os.fchown(descriptor, panel_user.pw_uid, panel_user.pw_gid)
                os.fchmod(descriptor, 0o600)
            finally:
                os.close(descriptor)
        except (OSError, KeyError):
            pass

    @staticmethod
    def upgrade(branch):
        requireCSFMigration()
        if branch.find('SoftUpgrade') > -1:
            Upgrade.startPanelUpgradeLog()
            # Upgrades from the panel and automatic updates; cyberpanel_upgrade.sh
            # checks the same before a command-line upgrade changes anything.
            Upgrade.checkDatabaseServerForDjango()
        # git waits on a stalled HTTPS transfer for as long as the connection
        # stays open. When GitHub accepts connections but sends nothing, a
        # transfer below 1 KB/s for a minute now fails like an unreachable
        # host, and the clone's retries end in a reported failure.
        os.environ.setdefault('GIT_HTTP_LOW_SPEED_LIMIT', '1000')
        os.environ.setdefault('GIT_HTTP_LOW_SPEED_TIME', '60')
        os.environ.setdefault('GIT_TERMINAL_PROMPT', '0')
        has_ols = os.path.exists('/usr/local/lsws/bin/openlitespeed')
        if has_ols:
            # Before the bundle step restarts OpenLiteSpeed: a page put back
            # after it would not be served until the next restart.
            Upgrade.restoreLegacySuspensionPage('/usr/local/CyberCP')
            with ols_upgrade_lock():
                # A vendor core left beside our module by a package update is
                # repaired by the bundle transaction; any other invalid state stops here.
                split = validate_ols_configuration(split=True)
                # An earlier version declared the CyberPanel module on a server that
                # never received it. The bundle transaction supplies the module
                # where a CyberPanel build exists; elsewhere the declaration goes.
                stale = None
                if isinstance(split, dict) and split.get('state') == 'stale-module-stanza':
                    stale, split = split, None
                    Upgrade.stdOut('An earlier CyberPanel version declared the CyberPanel OpenLiteSpeed module '
                                   'on this server, but the module was never installed. This upgrade installs '
                                   'it where a CyberPanel OpenLiteSpeed build exists for this system, and '
                                   'otherwise removes the declaration.')
                notice = ols_site_error_notice()
                if notice:
                    Upgrade.stdOut(notice)
                # The transaction owns validation, rollback and service state.
                # Preserve administrator-selected module and AutoSSL settings.
                Upgrade.Said = []
                try:
                    installed = Upgrade.installCustomOLSBinaries(split, accepted=stale)
                finally:
                    said, Upgrade.Said = Upgrade.Said, None
                if installed is False:
                    raise OLSUpgradeFailure(ols_bundle_failure(said))
                if split is not None and installed is None:
                    raise OLSUpgradeFailure("A vendor OpenLiteSpeed core is installed beside a disabled CyberPanel module and no CyberPanel OpenLiteSpeed bundle is available for this platform; nothing was changed.")
                if stale is not None and installed is None:
                    remove_stale_module_stanza(stale)
            # Upload swap folders left by the vendor package's worker account
            # make every large request body fail on a core that runs its
            # workers as "user".
            try:
                # Loaded beside this upgrader: the installed panel code is still
                # the previous release at this point.
                repaired = load_ols_diagnostic_helper('olsSwapRepair.py').repair()
                if repaired:
                    Upgrade.stdOut('OpenLiteSpeed upload swap folders: owner corrected on %d entries.' % repaired)
            except Exception as swap_error:
                Upgrade.stdOut('WARNING: OpenLiteSpeed upload swap folders were not checked: %s' % swap_error)

        if branch.find('SoftUpgrade') > -1:
            Upgrade.SoftUpgrade = 1
            branch = branch.split(',')[1]

        # Upgrade.stdOut("Upgrades are currently disabled")
        # return 0

        if os.path.exists(Upgrade.CentOSPath) or os.path.exists(Upgrade.openEulerPath):
            command = 'yum list installed'
            try:
                Upgrade.installedOutput = subprocess.check_output(shlex.split(command)).decode()
            except Exception as e:
                Upgrade.stdOut(f"Error getting installed packages: {str(e)}")
                Upgrade.installedOutput = ""
        else:
            command = 'apt list'
            try:
                Upgrade.installedOutput = subprocess.check_output(shlex.split(command)).decode()
            except Exception as e:
                Upgrade.stdOut(f"Error getting installed packages: {str(e)}")
                Upgrade.installedOutput = ""

        # command = 'systemctl stop cpssh'
        # Upgrade.executioner(command, 'fix csf if there', 0)

        ## Add LSPHP7.4 TO LSWS Ent configs

        if not has_ols:
            # This is Enterprise LSWS
            if os.path.exists('httpd_config.xml'):
                os.remove('httpd_config.xml')

            command = 'wget https://raw.githubusercontent.com/usmannasir/cyberpanel/stable/install/litespeed/httpd_config.xml'
            Upgrade.executioner(command, command, 0)
            # os.remove('/usr/local/lsws/conf/httpd_config.xml')
            # shutil.copy('httpd_config.xml', '/usr/local/lsws/conf/httpd_config.xml')
        Upgrade.updateRepoURL()

        os.chdir("/usr/local")

        if os.path.exists(Upgrade.CentOSPath) or os.path.exists(Upgrade.openEulerPath):
            command = 'yum remove yum-plugin-priorities -y'
            Upgrade.executioner(command, 'remove yum-plugin-priorities', 0)

        ## Current Version

        ### if this is a soft upgrade from front end do not stop lscpd, as lscpd is controlling the front end

        if Upgrade.SoftUpgrade == 0:
            command = "systemctl stop lscpd"
            Upgrade.executioner(command, 'stop lscpd', 0)

        Upgrade.fixSudoers()
        # Upgrade.mountTemp()

        ### fix a temp issue causing upgrade problem

        fstab = "/etc/fstab"

        if open(fstab, 'r').read().find('/usr/.tempdisk')>-1:
            command = 'umount -l /tmp'
            Upgrade.executioner(command, 'tmp adjustment', 0)

            command = 'mount -t tmpfs -o size=2G tmpfs /tmp'
            Upgrade.executioner(command, 'tmp adjustment', 0)

        Upgrade.dockerUsers()
        Upgrade.setupPHPSymlink()
        Upgrade.setupComposer()

        ##

        versionNumbring = Upgrade.downloadLink()

        if os.path.exists('/usr/local/CyberPanel.' + versionNumbring):
            os.remove('/usr/local/CyberPanel.' + versionNumbring)

        ##

        # execPath = "sudo /usr/local/CyberCP/bin/python /usr/local/CyberCP/plogical/csf.py"
        # execPath = execPath + " removeCSF"
        # Upgrade.executioner(execPath, 'fix csf if there', 0)

        Upgrade.repairLocalCyberPanelDatabaseAccess()

        download_status, download_error = Upgrade.downloadAndUpgrade(
            versionNumbring, branch,
        )
        if download_status != 1:
            raise RuntimeError(
                'Unable to prepare upgraded CyberPanel source: %s' %
                (download_error or 'unknown error')
            )

        # cyberpanel_upgrade.sh installs the release's Python requirements in a
        # command-line upgrade. One started from the panel does it here, before
        # the migrations run the new code. A release the panel's interpreter
        # cannot run must not stay live: a failure ends the upgrade, and the
        # launcher puts the previous installation back.
        if Upgrade.SoftUpgrade:
            from plogical.panelRuntime import install_requirements, requirements_summary
            requirements = install_requirements(log=Upgrade.stdOut)
            Upgrade.stdOut(requirements_summary(requirements), 0)
            if requirements.get('unconfirmed'):
                Upgrade.warn('pip reported success, but these Python requirements still look unmet: '
                             + ', '.join(requirements['unconfirmed']))

        # Retire only the exact shipped global session purge. Application-specific
        # expiry cannot be inferred from global PHP settings; preserve all sessions.
        from plogical.phpSessionSafety import report_retirement
        report_retirement(log=Upgrade.stdOut)

        # The new source provides this helper, including on older installations.
        # WebAdmin package assets are separate from the custom OLS core overlay.
        try:
            from plogical.olsWebAdmin import patch_webadmin_release_notice
            notice = patch_webadmin_release_notice()
            Upgrade.stdOut('WebAdmin release notice: ' + notice['status'], 0)
        except Exception as error:
            Upgrade.warn('WebAdmin release notice was not updated: ' + str(error))

        # The new source provides this helper as well. The vendor package still
        # owns the files of the CyberPanel OpenLiteSpeed bundle, so without a
        # lasting hold the next operating-system update restores the stock core.
        if has_ols:
            try:
                from plogical.olsPackageProtection import protect
                guard = protect()
                if guard['state'] in ('refused', 'failed'):
                    Upgrade.warn('OpenLiteSpeed package protection was not applied (%s): %s '
                                 'A system package update can replace the CyberPanel OpenLiteSpeed build.'
                                 % (guard['state'], guard['reason']))
                else:
                    Upgrade.stdOut('OpenLiteSpeed package protection: %s %s'
                                   % (guard['state'], ' '.join(guard['packages'])), 0)
            except Exception as error:
                Upgrade.warn('OpenLiteSpeed package protection was not applied: ' + str(error))

        if Upgrade.waitForDatabaseReady() != 1:
            raise RuntimeError(
                'MariaDB is unavailable; refusing to run post-upgrade migrations.'
            )

        versionNumbring = Upgrade.downloadLink()
        Upgrade.download_install_phpmyadmin()

        ##

        ##

        if Upgrade.mailServerMigrations() != 1:
            raise RuntimeError('Required mail-server database migrations failed')
        Upgrade.emailMarketingMigrationsa()
        Upgrade.dockerMigrations()
        Upgrade.CLMigrations()
        Upgrade.IncBackupMigrations()
        Upgrade.multiServerMigrations()
        Upgrade.installRestic()

        ##

        # Upgrade.setupVirtualEnv()

        ##

        Upgrade.applyLoginSystemMigrations()
        if not Upgrade.applyFirewallMigrations():
            raise RuntimeError('Required firewall database migrations failed')
        Upgrade.rotateInvalidAPITokens()

        Upgrade.repairDatabaseGrants()
        Upgrade.reportN8NSites()

        Upgrade.relocateScannerBackups()
        Upgrade.removeStaleBackupStaging()
        Upgrade.removeLoggedPasswords()

        ## Put function here to update custom ACLs

        Upgrade.UpdateConfigOfCustomACL()

        Upgrade.s3BackupMigrations()
        Upgrade.containerMigrations()
        Upgrade.manageServiceMigrations()
        Upgrade.pdnsSchemaMigrations()
        Upgrade.repairDovecot24SNIPaths()
        Upgrade.fixMailTLS()
        Upgrade.setupWebmail()
        # An RPM server whose Dovecot came from the distribution without its
        # MySQL driver cannot check any mailbox password (see the helper).
        try:
            from plogical.dovecotSqlDriver import repair as repair_dovecot_sql_driver
            repair_dovecot_sql_driver(log=Upgrade.stdOut)
        except Exception as error:
            Upgrade.warn('The Dovecot MySQL driver check did not run: ' + str(error))
        # Earlier releases saved pattern forwarding rules without writing the
        # map Postfix reads them from (see the helper). A server without such
        # rules is left as it is.
        try:
            from plogical.patternForwardingMap import upgrade as apply_pattern_forwarding
            apply_pattern_forwarding(connect=Upgrade.setupConnection, log=Upgrade.stdOut)
        except Exception as error:
            Upgrade.warn('Pattern forwarding rules were not applied to Postfix: ' + str(error))
        Upgrade.setupSieve()
        Upgrade.enableServices()

        Upgrade.installPHP73()
        Upgrade.setupCLI()
        Upgrade.someDirectories()
        Upgrade.installLSCPD(branch)
        Upgrade.FixCurrentQuoatasSystem()

        # Accounts created before the panel set a swap limit keep a memory limit
        # without one (see the helper). Never stops the upgrade.
        try:
            Upgrade.applyAccountSwapLimits()
        except Exception as error:
            Upgrade.warn('Account swap limits were not applied: ' + str(error))

        # On kernels older than 5 with ext3/ext4, an account held back by its
        # write limit holds up every other account (see the helper).
        try:
            Upgrade.liftAccountWriteLimits()
        except Exception as error:
            Upgrade.warn('Account write limits were not lifted: ' + str(error))

        # A website's virtual host or PHP-FPM pool that names a system account
        # which does not exist keeps Apache, or that PHP-FPM version, from
        # starting for every website on the Apache backend (see the helper).
        # Only the files of the websites and child domains the panel knows
        # are changed; anything else is reported.
        try:
            from ApachController.apacheConfigCheck import repair as repair_apache_backend
            from websiteFunctions.models import Websites, ChildDomains
            panel_domains = list(Websites.objects.values_list('domain', flat=True)) \
                + list(ChildDomains.objects.values_list('domain', flat=True))
            repair_apache_backend(panel_domains, log=Upgrade.stdOut)
        except Exception as error:
            Upgrade.warn('The Apache backend check did not run: ' + str(error))

        # Earlier releases added the two Apache backends to OpenLiteSpeed's
        # main configuration again for every Apache website, and an earlier
        # upgrade could write them with the two ports exchanged.
        # A change OpenLiteSpeed refuses is undone and only logged; a failure
        # that left the configuration changed or OpenLiteSpeed stopped ends
        # the upgrade, as in the other steps that change its configuration.
        try:
            from ApachController.apacheConfigCheck import correct_proxy_backends_on_upgrade, ols_running
            from plogical.vhostConfs import vhostConfs
            main_configuration = '/usr/local/lsws/conf/httpd_config.conf'
            if os.path.exists('/usr/local/lsws/bin/openlitespeed') and os.path.exists(main_configuration):
                correct_proxy_backends_on_upgrade(
                    main_configuration, (vhostConfs.proxyApacheBackend, vhostConfs.proxyApacheBackendSSL),
                    apply_ols_config_changes, ols_running, log=Upgrade.stdOut)
        except OLSUpgradeFailure:
            raise
        except Exception as error:
            Upgrade.warn('The Apache backends of OpenLiteSpeed were not corrected: ' + str(error))

        ## Fix Apache configuration issues after upgrade
        Upgrade.fixApacheConfiguration()

        ## Websites with a certificate answer with it on IPv4 and on IPv6
        Upgrade.reconcileHTTPSListenerMaps()

        ### General migrations are not needed any more

        # Upgrade.GeneralMigrations()

        # Upgrade.p3()

        ## Also disable email service upgrade

        # if os.path.exists(postfixPath):
        #     Upgrade.upgradeDovecot()

        ## Upgrade version

        Upgrade.fixPermissions()
        # The panel service reads this credential for the admin phpMyAdmin handoff.
        # Keep errors outside fixPermissions' legacy broad exception handler.
        from plogical.mysqlPasswordPermissions import repair as repair_mysql_password_permissions
        repair_mysql_password_permissions()
        from plogical.roundcubeSudo import provision as provision_roundcube_sudo
        provision_roundcube_sudo()
        from plogical.gdriveSudo import provision as provision_gdrive_sudo
        provision_gdrive_sudo()
        from plogical.cloudflareSudo import provision as provision_cloudflare_sudo
        provision_cloudflare_sudo()

        # Pure-FTPd showed FTP clients a self-signed certificate even on a server
        # with a hostname certificate. Nothing changes on a server without one.
        try:
            from plogical.ftpConfiguration import refresh_ftp_certificate
            refresh_ftp_certificate(log=lambda message: Upgrade.stdOut(message, 0))
        except Exception as error:
            Upgrade.warn('The FTP server certificate was not checked: ' + str(error))

        # From 3.0.9 to 3.0.15 a delete in the File Manager made the website's
        # whole home immutable; uploads and the website's own writes failed.
        try:
            from plogical.fileManagerLockRepair import repair as repair_file_manager_locks
            unlocked, failed = repair_file_manager_locks()
            for home in unlocked:
                Upgrade.stdOut('Unlocked %s: its home folder was immutable, as a File Manager delete in 3.0.9 '
                               'to 3.0.15 left it.' % home, 0)
            for home in failed:
                Upgrade.warn('%s is immutable and could not be fully unlocked; run '
                             '"find -P %s \\( -type f -o -type d \\) -exec chattr -i {} +".' % (home, home))
        except Exception as error:
            Upgrade.warn('Website homes locked by the File Manager were not checked: ' + str(error))

        ##

        Upgrade.upgradeVersion()

        Upgrade.UpdateMaxSSLCons()

        # Use an installed LSAPI PHP executable and replace it only after a
        # complete copy. PHP 8.0 is absent on many supported installations.
        Upgrade.installPanelPHP()

        # A command-line upgrade rebuilds the panel's web worker in
        # cyberpanel_upgrade.sh. One started from the panel runs only this
        # file, so the worker is rebuilt here and the caller restarts the panel
        # afterwards. On any failure the installed worker stays in use.
        if Upgrade.SoftUpgrade:
            try:
                from plogical.panelWorkerBuild import rebuild as rebuild_panel_worker
                Upgrade.stdOut('Panel web worker rebuilt: ' + rebuild_panel_worker()['sha256'], 0)
            except Exception as error:
                Upgrade.warn('The panel web worker was not rebuilt; the installed one stays in use: '
                             + str(error))

        # Automatic updates stay off until an administrator turns them on. Where
        # they are on, keep the timer's unit files in step with this release.
        try:
            from plogical.autoUpdate import Updater as AutomaticUpdate
            automatic = AutomaticUpdate()
            if automatic.settings()['mode'] != 'off':
                automatic.schedule()
        except Exception as error:
            Upgrade.warn('The automatic update timer was not refreshed: ' + str(error))

        if Upgrade.SoftUpgrade == 0:
            try:
                command = "systemctl start lscpd"
                Upgrade.executioner(command, 'Start LSCPD', 0)
            except:
                pass

        command = 'systemctl stop cpssh'
        Upgrade.executioner(command, 'fix csf if there', 0)
        Upgrade.AutoUpgradeAcme()
        Upgrade.installCLScripts()
        Upgrade.runSomeImportantBash()
        Upgrade.FixRSPAMDConfig()
        Upgrade.CreateMissingPoolsforFPM()

                # ## Handle ImunifyAV and Imunify360 separately

        # Both products use the same config file, so we need to read its content to determine which product
        integrationConfig = '/etc/sysconfig/imunify360/integration.conf'

        if preserving_csf():
            Upgrade.stdOut('Preserving CSF; automatic Imunify integration repair was skipped.')
        elif os.path.exists(integrationConfig):
            try:
                with open(integrationConfig, 'r', encoding='utf-8', errors='surrogateescape') as f:
                    configContent = f.read()

                from plogical.imunify_integration import (
                    IMUNIFY_AV_UI,
                    chmod_imunify_execute_files,
                    detect_imunify_product,
                    ensure_clscripts_executable,
                    installed_imunify_product,
                    integration_conf_needs_repair,
                    repair_integration_conf,
                )

                product = detect_imunify_product(configContent)
                if product and integration_conf_needs_repair(integrationConfig):
                    if repair_integration_conf(integrationConfig) is None:
                        Upgrade.stdOut("%s holds an administrator's own settings and was left as it is."
                                       % integrationConfig)
                ensure_clscripts_executable()

                # The file names an interface folder, not the product: a server that went from
                # ImunifyAV to Imunify360 keeps the ImunifyAV folder in it.
                installed = installed_imunify_product()
                if installed == '360' and product != '360':
                    Upgrade.stdOut("Imunify360 is installed; it is kept with its own interface folder.")
                    if product == 'av':
                        chmod_imunify_execute_files(IMUNIFY_AV_UI)

                elif product == 'av':
                    # This is ImunifyAV configuration
                    Upgrade.stdOut("Detected ImunifyAV configuration, reconfiguring...")
                    imunifyAVPath = '/usr/local/CyberCP/public/imunifyav'

                    if os.path.exists(imunifyAVPath):
                        Upgrade.reinstallImunifyAV()

                        # Set permissions on ImunifyAV execute file
                        imunifyAVExecute = '/usr/local/CyberCP/public/imunifyav/bin/execute.py'
                        if os.path.exists(imunifyAVExecute):
                            command = 'chmod +x ' + imunifyAVExecute
                            Upgrade.executioner(command, command, 1)
                            Upgrade.stdOut("ImunifyAV execute permissions set")
                        else:
                            Upgrade.stdOut("ImunifyAV execute.py file not found")
                    else:
                        Upgrade.stdOut("ImunifyAV directory not found despite config file existing")

                elif product == '360':
                    # This is Imunify360 configuration
                    Upgrade.stdOut("Detected Imunify360 configuration, checking system installation...")
                    imunify360Path = '/usr/local/CyberCP/public/imunify'

                    if os.path.exists(imunify360Path):
                        if installed == '360':
                            Upgrade.stdOut("Imunify360 directory found and system is installed, ensuring proper integration...")
                            # Reinstall Imunify360 firewall to ensure integration
                            command = "yum reinstall imunify360-firewall-generic -y" if os.path.exists(Upgrade.CentOSPath) else "apt install --reinstall imunify360-firewall-generic -y"
                            Upgrade.executioner(command, command, 1)
                        else:
                            Upgrade.stdOut("Imunify360 directory found but system not installed - manual installation may be needed")

                        # Set permissions on Imunify360 execute file
                        imunify360Execute = '/usr/local/CyberCP/public/imunify/bin/execute.py'
                        if os.path.exists(imunify360Execute):
                            command = f'chmod +x {imunify360Execute}'
                            Upgrade.executioner(command, f'Setting execute permissions on Imunify360 file', 0)
                            Upgrade.stdOut("Imunify360 execute permissions set")
                        else:
                            Upgrade.stdOut("Imunify360 execute.py file not found")
                    else:
                        Upgrade.stdOut("Imunify360 directory not found despite config file existing")

                else:
                    Upgrade.stdOut(f"Unknown product in integration config file. Config content: {configContent[:200]}...")

            except Exception as e:
                Upgrade.stdOut(f"Error reading integration config file: {str(e)}")
        else:
            Upgrade.stdOut("No Imunify integration config file found")

        # The CLI wrapper also verifies after its own final service work. Keep
        # direct Python entrypoints from declaring success after policy drift.
        requireCSFMigration()
        Upgrade.reportIncomplete()

    @staticmethod
    def reinstallImunifyAV():
        """Run the panel's ImunifyAV installer again, never on a server that has Imunify360."""
        from plogical.imunify_integration import imunifyav_reinstall_refusal
        refusal = imunifyav_reinstall_refusal()
        if refusal:
            Upgrade.stdOut(refusal)
            return False
        execPath = "/usr/local/CyberCP/bin/python /usr/local/CyberCP/CLManager/CageFS.py"
        command = execPath + " --function submitinstallImunifyAV"
        return Upgrade.executioner(command, command, 1)

    @staticmethod
    def restoreImunify360():
        """Restore and reconfigure Imunify360 after upgrade"""
        if preserving_csf():
            Upgrade.stdOut('Preserving CSF; Imunify firewall reinstallation was skipped.')
            return
        try:
            Upgrade.stdOut("=== STARTING IMUNIFY360 RESTORATION ===")
            Upgrade.stdOut("Checking for Imunify360 restoration...")

            # Check if Imunify360 directories were restored
            imunifyPath = '/usr/local/CyberCP/public/imunify'
            imunifyAVPath = '/usr/local/CyberCP/public/imunifyav'
            configPath = '/etc/sysconfig/imunify360/integration.conf'

            Upgrade.stdOut(f"Checking if Imunify360 path exists: {imunifyPath}")
            Upgrade.stdOut(f"Path exists: {os.path.exists(imunifyPath)}")

            restored = False

            from plogical.imunify_integration import installed_imunify_product

            # Handle main Imunify360 firewall
            if os.path.exists(imunifyPath):
                Upgrade.stdOut("Imunify360 directory found, checking if reinstallation is needed...")
                # ImunifyAV keeps files in /opt/imunify360 too, so the package decides.
                if installed_imunify_product() == '360':
                    Upgrade.stdOut("Imunify360 appears to be installed on system, ensuring proper integration...")
                    # Reinstall to ensure proper integration
                    command = "yum reinstall imunify360-firewall-generic -y" if os.path.exists(Upgrade.CentOSPath) else "apt install --reinstall imunify360-firewall-generic -y"
                    if Upgrade.executioner(command, command, 1):
                        Upgrade.stdOut("Imunify360 firewall reinstalled successfully")
                        restored = True
                    else:
                        Upgrade.stdOut("Warning: Failed to reinstall Imunify360 firewall")
                else:
                    Upgrade.stdOut("Imunify360 not found on system, skipping firewall reinstallation")

            # Handle ImunifyAV
            if os.path.exists(imunifyAVPath):
                Upgrade.stdOut("ImunifyAV directory found, reconfiguring...")
                if os.path.exists(configPath):
                    if Upgrade.reinstallImunifyAV():
                        Upgrade.stdOut("ImunifyAV reconfigured successfully")
                        restored = True

                    # Ensure execute permissions
                    executePath = '/usr/local/CyberCP/public/imunifyav/bin/execute.py'
                    if os.path.exists(executePath):
                        command = f'chmod +x {executePath}'
                        Upgrade.executioner(command, command, 1)

            # Handle main Imunify execute permissions - comprehensive solution for missing files
            if os.path.exists(imunifyPath):
                # First, check if the bin directory and execute.py file exist
                binDir = '/usr/local/CyberCP/public/imunify/bin'
                executeFile = '/usr/local/CyberCP/public/imunify/bin/execute.py'

                if not os.path.exists(binDir):
                    Upgrade.stdOut(f"Warning: Imunify360 bin directory missing at {binDir}")
                    # Try to find if execute.py exists elsewhere
                    findCommand = f'find {imunifyPath} -name "execute.py" -type f 2>/dev/null'
                    Upgrade.stdOut(f"Searching for execute.py files with command: {findCommand}")
                    findResult = subprocess.getstatusoutput(findCommand)
                    Upgrade.stdOut(f"Find command result: exit_code={findResult[0]}, output='{findResult[1]}'")

                    if findResult[0] == 0 and findResult[1].strip():
                        Upgrade.stdOut(f"Found execute.py files: {findResult[1]}")
                        # Set permissions on all found execute.py files
                        command = f'find {imunifyPath} -name "execute.py" -type f -exec chmod +x {{}} \\; 2>/dev/null || true'
                        Upgrade.executioner(command, 'Setting execute permissions on found execute.py files', 0)
                    else:
                        Upgrade.stdOut("No execute.py files found in Imunify360 directory - installation may be incomplete")
                else:
                    # Bin directory exists, try the direct approach
                    Upgrade.stdOut(f"Bin directory exists at {binDir}, attempting to set execute permissions")
                    Upgrade.stdOut(f"Checking if execute.py exists: {executeFile}")
                    Upgrade.stdOut(f"File exists: {os.path.exists(executeFile)}")

                    # Try direct chmod command first
                    if os.path.exists(executeFile):
                        Upgrade.stdOut("File exists, trying direct chmod command")
                        command = f'chmod +x {executeFile}'
                        Upgrade.stdOut(f"Executing direct command: {command}")
                        directResult = Upgrade.executioner(command, f'Direct chmod on {executeFile}', 0)
                        Upgrade.stdOut(f"Direct command result: {directResult}")

                        if directResult:
                            Upgrade.stdOut("SUCCESS: Direct chmod worked!")
                            restored = True
                        else:
                            Upgrade.stdOut("FAILED: Direct chmod failed, trying alternative")

                            # Try the community method as fallback
                            command = f'cd {imunifyPath} && chmod +x ./bin/execute.py 2>/dev/null || true'
                            Upgrade.stdOut(f"Trying community method: {command}")
                            communityResult = Upgrade.executioner(command, 'Community method chmod', 0)
                            Upgrade.stdOut(f"Community method result: {communityResult}")

                            if communityResult:
                                Upgrade.stdOut("SUCCESS: Community method worked!")
                                restored = True
                            else:
                                Upgrade.stdOut("FAILED: Both methods failed")
                    else:
                        Upgrade.stdOut(f"ERROR: execute.py file not found at {executeFile}")

                    # Try find method as final fallback
                    Upgrade.stdOut("Trying find method as final fallback")
                    command = f'find {imunifyPath} -name "execute.py" -type f -exec chmod +x {{}} \\; 2>/dev/null || true'
                    Upgrade.stdOut(f"Find command: {command}")
                    findResult = Upgrade.executioner(command, 'Find method chmod', 0)
                    Upgrade.stdOut(f"Find result: {findResult}")

                    if findResult and not restored:
                        Upgrade.stdOut("SUCCESS: Find method worked!")
                        restored = True

                restored = True  # Mark as restored even if files are missing, to indicate we processed it

            if restored:
                Upgrade.stdOut("Imunify360 restoration completed successfully")
            else:
                Upgrade.stdOut("No Imunify360 components found to restore")

        except Exception as e:
            Upgrade.stdOut(f"Error during Imunify360 restoration: {str(e)}")

    @staticmethod
    def finalImunifyPermissions():
        """FINAL STEP: Ensure Imunify360 execute permissions are set after everything else is complete"""
        try:
            Upgrade.stdOut("=== FINAL STEP: Setting Imunify360 Execute Permissions ===")

            executeFile = '/usr/local/CyberCP/public/imunify/bin/execute.py'

            if os.path.exists(executeFile):
                Upgrade.stdOut(f"Setting execute permissions on: {executeFile}")
                # Use the simplest, most reliable command
                command = f'chmod +x {executeFile}'
                result = Upgrade.executioner(command, f'Final chmod +x on {executeFile}', 0)

                if result:
                    Upgrade.stdOut("✅ SUCCESS: Imunify360 execute permissions set successfully!")
                else:
                    Upgrade.stdOut("❌ FAILED: Could not set Imunify360 execute permissions")

                # Verify the permissions were set
                try:
                    import stat
                    file_stat = os.stat(executeFile)
                    if file_stat.st_mode & stat.S_IXUSR:
                        Upgrade.stdOut("✅ VERIFIED: Execute permission confirmed on Imunify360 file")
                    else:
                        Upgrade.stdOut("❌ VERIFICATION FAILED: Execute permission not set")
                except Exception as verify_error:
                    Upgrade.stdOut(f"⚠️  Could not verify permissions: {str(verify_error)}")
            else:
                Upgrade.stdOut(f"⚠️  Imunify360 execute file not found: {executeFile}")

            Upgrade.stdOut("=== FINAL STEP COMPLETE ===")

        except Exception as e:
            Upgrade.stdOut(f"❌ ERROR in final permission setting: {str(e)}")

        Upgrade.installDNS_CyberPanelACMEFile()

        try:
            from plogical.securityUtils import (
                DEFAULT_TERMINAL_JWT_SECRET_FILE,
                TERMINAL_JWT_SECRET_FILE_ENV,
                get_terminal_jwt_secret,
            )
            get_terminal_jwt_secret(create_if_missing=True)
            secret_path = os.environ.get(
                TERMINAL_JWT_SECRET_FILE_ENV,
                DEFAULT_TERMINAL_JWT_SECRET_FILE,
            )
            if os.path.exists(secret_path):
                shutil.chown(secret_path, user='cyberpanel', group='cyberpanel')
                os.chmod(secret_path, 0o600)

            from plogical.terminalService import configure_terminal_service
            terminal_outcome, terminal_note = configure_terminal_service()
            if terminal_note:
                Upgrade.stdOut(terminal_note)
        except Exception as error:
            Upgrade.stdOut(
                "Warning: Web Terminal authentication could not be configured: %s" % error,
                0,
            )


        # The log stays for the upgrade page to show its end; a run started
        # from the panel begins with a fresh one (startPanelUpgradeLog).
        Upgrade.stdOut("Upgrade Completed.")

    @staticmethod
    def installQuota():
        try:

            if Upgrade.FindOperatingSytem() == CENTOS7 or Upgrade.FindOperatingSytem() == CENTOS8\
                    or Upgrade.FindOperatingSytem() == openEuler20 or Upgrade.FindOperatingSytem() == openEuler22:
                command = "yum install quota -y"
                Upgrade.executioner(command, command, 0, True)

                if Upgrade.edit_fstab('/', '/') == 0:
                    print("Quotas will not be abled as we failed to modify fstab file.")
                    return 0


                command = 'mount -o remount /'
                try:
                    mResult = subprocess.run(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE, universal_newlines=True, shell=True)
                except:
                    mResult = subprocess.run(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                            universal_newlines=True, shell=True)

                if mResult.returncode != 0:
                    fstab_path = '/etc/fstab'
                    backup_path = fstab_path + '.bak'
                    if os.path.exists(fstab_path):
                        os.remove(fstab_path)
                    shutil.copy(backup_path, fstab_path)

                    print("Re-mount failed, restoring original FSTab and existing quota setup.")
                    return 0

            ##

            if Upgrade.FindOperatingSytem() == Ubuntu22 or Upgrade.FindOperatingSytem() == Ubuntu24 or Upgrade.FindOperatingSytem() == Ubuntu18 \
                    or Upgrade.FindOperatingSytem() == Ubuntu20:

                print("Install Quota on Ubuntu")
                command = 'apt update -y'
                Upgrade.executioner(command, command, 0, True)

                command = 'apt install quota -y'
                Upgrade.executioner(command, command, 0, True)

                command = "find /lib/modules/ -type f -name '*quota_v*.ko*'"

                try:
                    output = subprocess.check_output(command, shell=True)
                    if output and output.decode("utf-8").find("quota/") == -1:
                        # No sudo: the upgrade runs as root, and sudo would drop APT_CONFIG.
                        command = "apt install linux-image-extra-virtual -y"
                        Upgrade.executioner(command, command, 0, True)
                except Exception as e:
                    Upgrade.stdOut(f"Error checking quota modules: {str(e)}")

                if Upgrade.edit_fstab('/', '/') == 0:
                    print("Quotas will not be abled as we are are failed to modify fstab file.")
                    return 0

                command = 'mount -o remount /'
                try:
                    mResult = subprocess.run(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE, universal_newlines=True, shell=True)
                except:
                    mResult = subprocess.run(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                             universal_newlines=True, shell=True)
                if mResult.returncode != 0:
                    fstab_path = '/etc/fstab'
                    backup_path = fstab_path + '.bak'
                    if os.path.exists(fstab_path):
                        os.remove(fstab_path)
                    shutil.copy(backup_path, fstab_path)

                    print("Re-mount failed, restoring original FSTab and existing quota setup.")
                    return 0

                command = 'quotacheck -ugm /'
                try:
                    mResult = subprocess.run(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE, universal_newlines=True, shell=True)
                except:
                    mResult = subprocess.run(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                             universal_newlines=True, shell=True)
                if mResult.returncode != 0:
                    fstab_path = '/etc/fstab'
                    backup_path = fstab_path + '.bak'
                    if os.path.exists(fstab_path):
                        os.remove(fstab_path)
                    shutil.copy(backup_path, fstab_path)

                    print("Re-mount failed, restoring original FSTab and existing quota setup.")
                    return 0

                ####

                command = "find /lib/modules/ -type f -name '*quota_v*.ko*'"
                try:
                    iResult = subprocess.run(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE, universal_newlines=True, shell=True)
                except:
                    iResult = subprocess.run(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                             universal_newlines=True, shell=True)
                print(repr(iResult.stdout))

                # Only if the first command works, run the rest

                if iResult.returncode == 0:
                    command = "echo '{}' | sed -n 's|/lib/modules/\\([^/]*\\)/.*|\\1|p' | sort -u".format(iResult.stdout)
                    try:
                        result = subprocess.run(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE, universal_newlines=True, shell=True)
                    except:
                        result = subprocess.run(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                                 universal_newlines=True, shell=True)
                    fResult = result.stdout.rstrip('\n')
                    print(repr(result.stdout.rstrip('\n')))

                    command  = 'uname -r'
                    try:
                        ffResult = subprocess.run(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE, universal_newlines=True, shell=True)
                    except:
                        ffResult = subprocess.run(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                                universal_newlines=True, shell=True)
                    ffResult = ffResult.stdout.rstrip('\n')

                    command = f"apt-get install linux-modules-extra-{ffResult}"
                    Upgrade.executioner(command, command, 0, True)

                ###

                    command = f'modprobe quota_v1 -S {ffResult}'
                    try:
                        mResult = subprocess.run(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE, universal_newlines=True, shell=True)
                    except:
                        mResult = subprocess.run(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                                  universal_newlines=True, shell=True)
                    if mResult.returncode != 0:
                        fstab_path = '/etc/fstab'
                        backup_path = fstab_path + '.bak'
                        if os.path.exists(fstab_path):
                            os.remove(fstab_path)
                        shutil.copy(backup_path, fstab_path)

                        print("Re-mount failed, restoring original FSTab and existing quota setup.")
                        return 0

                    command = f'modprobe quota_v2 -S {ffResult}'
                    try:
                        mResult = subprocess.run(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE, universal_newlines=True, shell=True)
                    except:
                        mResult = subprocess.run(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                                 universal_newlines=True, shell=True)
                    if mResult.returncode != 0:
                        fstab_path = '/etc/fstab'
                        backup_path = fstab_path + '.bak'
                        if os.path.exists(fstab_path):
                            os.remove(fstab_path)
                        shutil.copy(backup_path, fstab_path)

                        print("Re-mount failed, restoring original FSTab and existing quota setup.")
                        return 0

            command = f'quotacheck -ugm /'
            try:
                mResult = subprocess.run(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE, universal_newlines=True, shell=True)
            except:
                mResult = subprocess.run(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                         universal_newlines=True, shell=True)
            if mResult.returncode != 0:
                fstab_path = '/etc/fstab'
                backup_path = fstab_path + '.bak'
                if os.path.exists(fstab_path):
                    os.remove(fstab_path)
                shutil.copy(backup_path, fstab_path)

                print("Re-mount failed, restoring original FSTab and existing quota setup.")
                return 0

            command = f'quotaon -v /'
            try:
                mResult = subprocess.run(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE, universal_newlines=True, shell=True)
            except:
                mResult = subprocess.run(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                         universal_newlines=True, shell=True)
            if mResult.returncode != 0:
                fstab_path = '/etc/fstab'
                backup_path = fstab_path + '.bak'
                if os.path.exists(fstab_path):
                    os.remove(fstab_path)
                shutil.copy(backup_path, fstab_path)

                print("Re-mount failed, restoring original FSTab and existing quota setup.")
                return 0

            return 1

        except BaseException as msg:
            print("[ERROR] installQuota. " + str(msg))
            return 0

    @staticmethod
    def edit_fstab(mount_point, options_to_add):
        try:
            retValue = 1
            # Backup the original fstab file
            fstab_path = '/etc/fstab'
            backup_path = fstab_path + '.bak'

            rData = open(fstab_path, 'r').read()

            if rData.find('xfs') > -1:
                options_to_add = 'uquota'
            else:
                options_to_add = 'usrquota,grpquota'

            if not os.path.exists(backup_path):
                shutil.copy(fstab_path, backup_path)

            # Read the fstab file
            with open(fstab_path, 'r') as file:
                lines = file.readlines()

            # Modify the appropriate line
            WriteToFile = open(fstab_path, 'w')
            for i, line in enumerate(lines):

                if line.find('\t') > -1:
                    parts = line.split('\t')
                else:
                    parts = line.split(' ')

                print(parts)
                try:
                    if parts[1] == '/' and parts[3].find(options_to_add) == -1 and len(parts[3]) > 4:

                        parts[3] = f'{parts[3]},{options_to_add}'
                        tempParts = [item for item in parts if item.strip()]
                        finalString = '\t'.join(tempParts)
                        print(finalString)
                        WriteToFile.write(finalString)

                    elif parts[1] == '/':

                        for ii, p in enumerate(parts):
                            if p.find('defaults') > -1 or p.find('discard') > -1 or p.find('errors=') > -1:
                                parts[ii] = f'{parts[ii]},{options_to_add}'
                                tempParts = [item for item in parts if item.strip()]
                                finalString = '\t'.join(tempParts)
                                print(finalString)
                                WriteToFile.write(finalString)
                    else:
                        WriteToFile.write(line)
                except:
                    WriteToFile.write(line)

            WriteToFile.close()

            return retValue
        except:
            return 0


    @staticmethod
    def FixCurrentQuoatasSystem():
        fstab_path = '/etc/fstab'

        data = open(fstab_path, 'r').read()

        if data.find("usrquota,grpquota") > -1 or data.find("uquota") > -1:
            print("Quotas already enabled.")


        if Upgrade.installQuota() == 1:

            print("We will attempt to bring new Quota system to old websites.")
            from websiteFunctions.models import Websites
            for website in Websites.objects.all():

                command = 'chattr -R -i /home/%s/' % (website.domain)
                Upgrade.executioner(command, command, 0, True)

                if website.package.enforceDiskLimits:
                    spaceString = f'{website.package.diskSpace}M {website.package.diskSpace}M'
                    command = f'setquota -u {website.externalApp} {spaceString} 0 0 /'
                    Upgrade.executioner(command, command, 0, True)

        else:
            print("Quotas can not be enabled continue to use chhtr.")

    @staticmethod
    def applyAccountSwapLimits(base='/etc/systemd/system.control'):
        """Give every account that has a memory limit a swap limit of zero.

        The panel sets an account's memory limit through lscgctl, which has no
        option for swap. An account that passed its memory limit was then moved
        to swap instead of having its largest process ended, and that swap
        traffic was held back by the account's own I/O limit: its processes
        stalled for minutes and the whole server slowed down. An account whose
        swap limit is already set, by hand or by the panel, is left alone.
        Returns the number of accounts changed.
        """
        try:
            names = sorted(os.listdir(base))
        except OSError:
            return 0

        changed = 0
        for name in names:
            found = re.match(r'^user-(\d+)\.slice\.d$', name)
            if not found:
                continue
            folder = os.path.join(base, name)
            if os.path.exists(os.path.join(folder, '50-MemorySwapMax.conf')):
                continue
            try:
                with open(os.path.join(folder, '50-MemoryMax.conf')) as handle:
                    limits = re.findall(r'^MemoryMax=(\S+)[ \t]*$', handle.read(), re.M)
            except (OSError, UnicodeDecodeError):
                continue
            if not limits or limits[-1] == 'infinity':
                continue

            unit = 'user-%s.slice' % found.group(1)
            try:
                result = subprocess.run(
                    ['systemctl', 'set-property', unit, 'MemorySwapMax=0'],
                    stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                    universal_newlines=True, timeout=20)
            except (OSError, subprocess.SubprocessError) as error:
                Upgrade.warn('Swap limit was not set for %s: %s' % (unit, error))
                continue
            if result.returncode == 0:
                changed += 1
            else:
                Upgrade.warn('Swap limit was not set for %s: %s'
                             % (unit, (result.stderr or result.stdout or '').strip()))

        if changed:
            print('Swap limit set for %d account(s) that have a memory limit.' % changed)
        return changed

    @staticmethod
    def liftAccountWriteLimits(base='/etc/systemd/system.control', mounts='/proc/mounts', release=None):
        """Remove accounts' write limits where one would hold up the whole server.

        On kernels older than 5 (the 4.18 kernel of AlmaLinux 8 and its relatives)
        an account held back by its write limit keeps an ext3/ext4 journal waiting,
        and with it every program on the server that saves a file safely. Servers
        with a newer kernel, or without ext3/ext4, keep their write limits. Read
        limits are never changed. Returns the number of accounts changed.
        """
        try:
            if int((release or os.uname().release).split('.')[0]) >= 5:
                return 0
            with open(mounts) as handle:
                if not any(len(fields) > 2 and fields[2] in ('ext3', 'ext4')
                           for fields in (line.split() for line in handle)):
                    return 0
            names = sorted(os.listdir(base))
        except (OSError, ValueError, IndexError):
            return 0

        changed = 0
        for name in names:
            found = re.match(r'^user-(\d+)\.slice\.d$', name)
            if not found:
                continue
            settings = []
            for conf in ('50-IOWriteBandwidthMax.conf', '50-IOWriteIOPSMax.conf'):
                try:
                    with open(os.path.join(base, name, conf)) as handle:
                        content = handle.read()
                except (OSError, UnicodeDecodeError):
                    continue
                for prop, device, value in re.findall(
                        r'^(IOWrite(?:Bandwidth|IOPS)Max)=(\S+)[ \t]+(\S+)[ \t]*$', content, re.M):
                    setting = '%s=%s infinity' % (prop, device)
                    if value != 'infinity' and setting not in settings:
                        settings.append(setting)
            if not settings:
                continue

            unit = 'user-%s.slice' % found.group(1)
            try:
                result = subprocess.run(
                    ['systemctl', 'set-property', unit] + settings,
                    stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                    universal_newlines=True, timeout=20)
            except (OSError, subprocess.SubprocessError) as error:
                Upgrade.warn('Write limit was not lifted for %s: %s' % (unit, error))
                continue
            if result.returncode == 0:
                changed += 1
            else:
                Upgrade.warn('Write limit was not lifted for %s: %s'
                             % (unit, (result.stderr or result.stdout or '').strip()))

        if changed:
            print('Write limit lifted for %d account(s); it would hold up other accounts on this kernel.' % changed)
        return changed

    @staticmethod
    def installDNS_CyberPanelACMEFile():
        filePath = '/root/.acme.sh/dns_cyberpanel.sh'
        if os.path.exists(filePath):
            os.remove(filePath)
        shutil.copy('/usr/local/CyberCP/install/dns_cyberpanel.sh', filePath)

        command = f'chmod +x {filePath}'
        Upgrade.executioner(command, command, 0, True)

    @staticmethod
    def fixApacheConfiguration():
        """
        Fix Apache configuration issues after upgrade, particularly for 503 errors
        when Apache is used as reverse proxy to OpenLiteSpeed
        """
        try:
            print("Starting Apache configuration fix...")
            
            # Check if Apache is installed
            osType = Upgrade.FindOperatingSytem()
            if osType in [CENTOS7, CENTOS8, CloudLinux7, CloudLinux8]:
                configBasePath = '/etc/httpd/conf.d/'
                serviceName = 'httpd'
            else:
                configBasePath = '/etc/apache2/sites-enabled/'
                serviceName = 'apache2'
            
            if not os.path.exists(configBasePath):
                print("Apache not installed, skipping Apache fixes.")
                return
            
            # Import required modules
            from websiteFunctions.models import Websites
            import re
            
            # Fix 1: Update Apache proxy configurations for domains actually using Apache
            print("Fixing Apache proxy configurations...")
            fixed_count = 0
            apache_domains = []
            
            # First, identify which domains are using Apache by checking for Apache vhost configs
            for config_file in os.listdir(configBasePath):
                if config_file.endswith('.conf'):
                    # Extract domain name from config file
                    domain_name = config_file.replace('.conf', '')
                    config_path = os.path.join(configBasePath, config_file)
                    
                    try:
                        # Read the configuration to verify it's an Apache proxy setup
                        with open(config_path, 'r') as f:
                            content = f.read()
                        
                        # Check if this is actually an Apache proxy configuration
                        # Look for common Apache proxy indicators
                        is_apache_proxy = False
                        if 'ProxyPass' in content and ('127.0.0.1:8082' in content or '127.0.0.1:8083' in content):
                            is_apache_proxy = True
                        elif 'RewriteRule' in content and 'apachebackend' in content:
                            is_apache_proxy = True
                        elif '<FilesMatch' in content and 'SetHandler' in content and 'proxy:unix:' in content:
                            is_apache_proxy = True
                        
                        if is_apache_proxy:
                            apache_domains.append(domain_name)
                            modified = False
                            
                            # Fix the proxy rewrite rules - add missing HTTPS condition
                            if 'RewriteRule ^/(.*)$ http://apachebackend/$1 [P,L]' in content and 'RewriteCond %{HTTPS} off' not in content:
                                # Find the RewriteRule for HTTP proxy
                                lines = content.split('\n')
                                new_lines = []
                                i = 0
                                while i < len(lines):
                                    line = lines[i]
                                    if 'RewriteRule ^/(.*)$ http://apachebackend/$1 [P,L]' in line:
                                        # Add the missing HTTPS condition before the rule
                                        indent = len(line) - len(line.lstrip())
                                        new_lines.append(' ' * indent + 'RewriteCond %{HTTPS} off')
                                        new_lines.append(line)
                                        modified = True
                                    else:
                                        new_lines.append(line)
                                    i += 1
                                
                                if modified:
                                    content = '\n'.join(new_lines)
                            
                            # Write back if modified
                            if modified:
                                with open(config_path, 'w') as f:
                                    f.write(content)
                                fixed_count += 1
                                print(f"Fixed Apache configuration for: {config_file}")
                    
                    except Exception as e:
                        print(f"Error processing {config_file}: {str(e)}")
            
            print(f"Found {len(apache_domains)} domains using Apache")
            print(f"Fixed {fixed_count} Apache configurations.")
            
            # If no domains are using Apache, skip the rest of the fixes
            if len(apache_domains) == 0:
                print("No domains found using Apache as reverse proxy. Skipping remaining Apache fixes.")
                return
            
            # Fix 2: Ensure Apache proxy backends are configured in OLS/LSWS
            print("Checking OpenLiteSpeed proxy backend configurations...")
            lsws_config = "/usr/local/lsws/conf/httpd_config.conf"
            is_ols = os.path.exists('/usr/local/lsws/bin/openlitespeed')
            ols_changes = {}
            
            if os.path.exists(lsws_config):
                with open(lsws_config, 'r') as f:
                    lsws_content = f.read()
                original_lsws_content = lsws_content
                
                # The two backends as the panel defines them for a website:
                # Apache listens on 8083 without SSL and on 8082 with it.
                import locale
                from ApachController.apacheConfigCheck import with_proxy_backends, UnreadableBackends
                from plogical.vhostConfs import vhostConfs
                config_encoding = locale.getpreferredencoding(False)
                try:
                    corrected_content, removed_backends = with_proxy_backends(
                        lsws_content.encode(config_encoding), vhostConfs.proxyApacheBackend,
                        vhostConfs.proxyApacheBackendSSL)
                    lsws_content = corrected_content.decode(config_encoding)
                    for backend_name, backend_address in removed_backends:
                        print('Removing the extprocessor %s block with the address %s: Apache listens for '
                              'that backend on another port.' % (backend_name, backend_address or 'none'))
                except UnreadableBackends as error:
                    print('The Apache backends were left as they are: the extprocessor block %s is not '
                          'laid out as expected.' % error)
                modified = lsws_content != original_lsws_content

                if modified:
                    if is_ols:
                        ols_changes[lsws_config] = original_lsws_content, lsws_content
                    else:
                        with open(lsws_config, 'w') as f:
                            f.write(lsws_content)
                    print("Updated OpenLiteSpeed configuration with Apache proxy backends")
            
            # Fix 3: Create/Update .htaccess files ONLY for domains actually using Apache
            print("Creating/Updating .htaccess files for Apache domains...")
            htaccess_fixed = 0
            htaccess_created = 0
            
            # Only process domains that we confirmed are using Apache
            for domain in apache_domains:
                try:
                    htaccess_path = f'/home/{domain}/public_html/.htaccess'
                    
                    # Check if .htaccess exists
                    if os.path.exists(htaccess_path):
                        with open(htaccess_path, 'r') as f:
                            htaccess_content = f.read()
                        
                        # Check if it's an Apache proxy configuration (case insensitive)
                        if 'apachebackend' in htaccess_content.lower():
                            # Check if it has proper HTTP/HTTPS handling
                            needs_update = False
                            
                            # Check for old style single rule
                            if 'REWRITERULE ^(.*)$ HTTP://apachebackend/$1 [P]' in htaccess_content:
                                needs_update = True
                            # Check if missing HTTPS conditions
                            elif 'RewriteCond %{HTTPS} off' not in htaccess_content or 'proxyApacheBackendSSL' not in htaccess_content:
                                needs_update = True
                            
                            if needs_update:
                                # Create proper .htaccess with both HTTP and HTTPS handling
                                new_htaccess = '''RewriteEngine On

# HTTP to backend
RewriteCond %{HTTPS} off
RewriteRule ^(.*)$ http://apachebackend/$1 [P,L]

# HTTPS to SSL backend  
RewriteCond %{HTTPS} on
RewriteRule ^(.*)$ https://proxyApacheBackendSSL/$1 [P,L]
'''
                                with open(htaccess_path, 'w') as f:
                                    f.write(new_htaccess)
                                htaccess_fixed += 1
                                print(f"Fixed .htaccess for: {domain}")
                    else:
                        # .htaccess doesn't exist - this domain might be missing it!
                        # Create the proper .htaccess file
                        print(f"Creating missing .htaccess for Apache domain: {domain}")
                        
                        # Ensure public_html exists
                        public_html_path = f'/home/{domain}/public_html'
                        if os.path.exists(public_html_path):
                            new_htaccess = '''RewriteEngine On

# HTTP to backend
RewriteCond %{HTTPS} off
RewriteRule ^(.*)$ http://apachebackend/$1 [P,L]

# HTTPS to SSL backend  
RewriteCond %{HTTPS} on
RewriteRule ^(.*)$ https://proxyApacheBackendSSL/$1 [P,L]
'''
                            with open(htaccess_path, 'w') as f:
                                f.write(new_htaccess)
                            
                            # Set proper permissions
                            try:
                                website = Websites.objects.get(domain=domain)
                                command = f'chown {website.externalApp}:{website.externalApp} {htaccess_path}'
                                Upgrade.executioner(command, command, 0, True)
                            except:
                                pass
                            
                            htaccess_created += 1
                            print(f"Created .htaccess for: {domain}")
                        else:
                            print(f"Warning: public_html not found for domain: {domain}")
                            
                except Exception as e:
                    print(f"Error updating .htaccess for {domain}: {str(e)}")
            
            print(f"Fixed {htaccess_fixed} .htaccess files.")
            print(f"Created {htaccess_created} missing .htaccess files.")
            
            # Fix 3b: Also fix OpenLiteSpeed vhost configurations that might have incorrect rewrite rules
            print("Fixing OpenLiteSpeed vhost configurations for Apache domains...")
            ols_fixed = 0
            
            for domain in apache_domains:
                try:
                    ols_vhost_path = f'/usr/local/lsws/conf/vhosts/{domain}/vhost.conf'
                    
                    if os.path.exists(ols_vhost_path):
                        with open(ols_vhost_path, 'r') as f:
                            vhost_content = f.read()
                        
                        # Check if it has the incorrect rewrite rules
                        if 'RewriteCond %{HTTPS}  !=on' in vhost_content and 'HTTP://proxyApacheBackendSSL' in vhost_content:
                            # This has the buggy configuration where HTTPS rule doesn't have proper condition
                            modified = False
                            
                            # Replace the buggy rewrite section
                            buggy_pattern = r'rewrite\s*{\s*enable\s*1\s*rules\s*<<<END_rules\s*RewriteEngine On\s*RewriteCond %{HTTPS}\s*!=on\s*REWRITERULE \^\(\.\*\)\$ HTTP://apachebackend/\$1 \[P,L\]\s*REWRITERULE \^\(\.\*\)\$ HTTP://proxyApacheBackendSSL/\$1 \[P,L\]\s*END_rules\s*}'
                            
                            correct_rewrite = '''rewrite  {
  enable                  1
  rules                   <<<END_rules
RewriteEngine On
RewriteCond %{HTTPS} off
RewriteRule ^(.*)$ http://apachebackend/$1 [P,L]
RewriteCond %{HTTPS} on
RewriteRule ^(.*)$ https://proxyApacheBackendSSL/$1 [P,L]
  END_rules
}'''
                            
                            # Use a simpler approach - find and replace the section
                            import re
                            if isinstance(vhost_content, str) and vhost_content:
                                new_content = re.sub(
                                    r'rewrite\s*{[^}]+}',
                                    correct_rewrite,
                                    vhost_content,
                                    count=1
                                )
                            else:
                                new_content = vhost_content
                            
                            if new_content != vhost_content:
                                if is_ols:
                                    ols_changes[ols_vhost_path] = vhost_content, new_content
                                else:
                                    with open(ols_vhost_path, 'w') as f:
                                        f.write(new_content)
                                ols_fixed += 1
                                print(f"Fixed OLS vhost configuration for: {domain}")
                        
                except Exception as e:
                    print(f"Error fixing OLS vhost for {domain}: {str(e)}")
            
            if ols_fixed > 0:
                print(f"Fixed {ols_fixed} OpenLiteSpeed vhost configurations.")
            
            # Fix 4: Ensure Apache is listening on correct ports
            if osType in [CENTOS7, CENTOS8, CloudLinux7, CloudLinux8]:
                apache_conf = '/etc/httpd/conf/httpd.conf'
            else:
                ports_conf = '/etc/apache2/ports.conf'
                apache_conf = ports_conf if os.path.exists(ports_conf) else '/etc/apache2/apache2.conf'
            
            if os.path.exists(apache_conf):
                with open(apache_conf, 'r') as f:
                    conf_content = f.read()
                
                # Check if Apache is configured to listen on 8082 and 8083
                if 'Listen 8082' not in conf_content or 'Listen 8083' not in conf_content:
                    print("Fixing Apache listen ports...")
                    
                    # For Ubuntu/Debian, update ports.conf
                    if osType not in [CENTOS7, CENTOS8, CloudLinux7, CloudLinux8]:
                        if os.path.exists('/etc/apache2/ports.conf'):
                            with open('/etc/apache2/ports.conf', 'w') as f:
                                f.write('Listen 8082\nListen 8083\n')
                    else:
                        # For CentOS, update httpd.conf
                        lines = conf_content.split('\n')
                        new_lines = []
                        listen_added = False
                        
                        for line in lines:
                            if line.strip().startswith('Listen') and '80' in line and not listen_added:
                                new_lines.append('Listen 8082')
                                new_lines.append('Listen 8083')
                                listen_added = True
                            elif 'Listen 8082' not in line and 'Listen 8083' not in line:
                                new_lines.append(line)
                        
                        with open(apache_conf, 'w') as f:
                            f.write('\n'.join(new_lines))
                    
                    print("Fixed Apache listen ports")

            # Fix 4b: A mod_ssl package update recreates conf.d/ssl.conf with "Listen 443".
            # LiteSpeed owns 80/443 and Apache only ever runs as a backend on 8082/8083 here,
            # so that bind collides and httpd fails to start, 503ing every proxied vhost.
            if osType in [CENTOS7, CENTOS8, CloudLinux7, CloudLinux8] \
                    and os.path.exists('/usr/local/lsws/bin/lswsctrl'):
                ssl_conf = '/etc/httpd/conf.d/ssl.conf'

                if os.path.exists(ssl_conf) and os.path.exists(apache_conf):
                    with open(apache_conf, 'r') as f:
                        backend_conf = f.read()

                    # Only touch servers where Apache is actually a backend.
                    if 'Listen 8082' in backend_conf or 'Listen 8083' in backend_conf:
                        with open(ssl_conf, 'r') as f:
                            ssl_lines = f.read().split('\n')

                        listenSSL = re.compile(r'^(\s*)(Listen\s+443\b.*)$')
                        new_ssl_lines = []
                        disabled = False

                        for line in ssl_lines:
                            matched = listenSSL.match(line)
                            if matched:
                                new_ssl_lines.append('%s# %s  # disabled by CyberPanel: LiteSpeed owns 443'
                                                     % (matched.group(1), matched.group(2)))
                                disabled = True
                            else:
                                new_ssl_lines.append(line)

                        if disabled:
                            with open(ssl_conf, 'w') as f:
                                f.write('\n'.join(new_ssl_lines))
                            print("Disabled Apache 'Listen 443' in ssl.conf, LiteSpeed owns port 443.")

            # Fix 5: Fix PHP-FPM socket permissions
            print("Fixing PHP-FPM socket permissions...")
            if osType in [CENTOS7, CENTOS8, CloudLinux7, CloudLinux8]:
                sock_path = '/var/run/php-fpm/'
            else:
                sock_path = '/var/run/php/'
            
            if os.path.exists(sock_path):
                # Set proper permissions
                command = f'chmod 755 {sock_path}'
                Upgrade.executioner(command, command, 0, True)
                
                # Fix ownership
                command = f'chown apache:apache {sock_path}' if osType in [CENTOS7, CENTOS8, CloudLinux7, CloudLinux8] else f'chown www-data:www-data {sock_path}'
                Upgrade.executioner(command, command, 0, True)
            
            # Restart services
            print("Restarting services...")
            
            # Restart Apache, unless it refuses its configuration: a running
            # Apache then keeps serving with what it loaded.
            from ApachController.apacheConfigCheck import config_test, config_test_command, installed_family, said
            apache_family = installed_family()
            passed, output = (False, '') if apache_family is None else config_test(config_test_command(apache_family))
            if passed:
                command = f'systemctl restart {serviceName}'
                Upgrade.executioner(command, command, 0, True)
            elif apache_family is not None:
                Upgrade.warn('Apache was not restarted because it refuses its configuration: '
                             + said(output))

            # Restart OpenLiteSpeed
            if is_ols:
                apply_ols_config_changes(ols_changes)
            else:
                command = 'systemctl restart lsws'
                Upgrade.executioner(command, command, 0, True)
            
            # Restart PHP-FPM services
            if osType in [CENTOS7, CENTOS8, CloudLinux7, CloudLinux8]:
                for version in ['54', '55', '56', '70', '71', '72', '73', '74', '80', '81', '82', '83', '84']:
                    command = f'systemctl restart php{version}-php-fpm'
                    Upgrade.executioner(command, command, 0, True)
            else:
                for version in ['5.6', '7.0', '7.1', '7.2', '7.3', '7.4', '8.0', '8.1', '8.2', '8.3']:
                    command = f'systemctl restart php{version}-fpm'
                    Upgrade.executioner(command, command, 0, True)
            
            print("Apache configuration fix completed successfully!")
            
        except OLSUpgradeFailure:
            raise
        except Exception as e:
            print(f"Error during Apache configuration fix: {str(e)}")



def keep_changed_package_config_files(config='/etc/cyberpanel/upgrade-apt.conf'):
    """Every apt command of this upgrade keeps configuration files the administrator changed.

    Without a terminal, dpkg's question about such a file fails the package after its
    maintainer script stopped the service (MariaDB stayed stopped). The terminal upgrade
    sets this up before its own package steps (cyberpanel_upgrade.sh,
    Keep_Changed_Package_Config_Files); an upgrade from the panel page or an automatic
    update starts here.
    """
    if os.environ.get('APT_CONFIG') or not (shutil.which('apt-get') and shutil.which('dpkg')):
        return
    try:
        with open(config + '.new', 'w') as output:
            output.write('// Read only by the CyberPanel upgrade (APT_CONFIG): keep changed configuration files.\n'
                         'Dpkg::Options { "--force-confdef"; "--force-confold"; };\n')
        os.replace(config + '.new', config)
    except OSError as error:
        print('WARNING: cannot write %s (%s); package updates may stop at configuration questions'
              % (config, error), file=sys.stderr)
        return
    os.environ['APT_CONFIG'] = config


def main():
    parser = argparse.ArgumentParser(description='CyberPanel Installer')
    parser.add_argument('branch', help='Install from branch name.')

    args = parser.parse_args()
    keep_changed_package_config_files()

    try:
        Upgrade.upgrade(args.branch)
    except OLSUpgradeFailure as error:
        print(str(error), file=sys.stderr)
        sys.exit(78)  # EX_CONFIG: another Python environment cannot repair the OLS installation.
    except DatabaseServerRefused as error:
        print(str(error), file=sys.stderr)
        sys.exit(69)  # EX_UNAVAILABLE: the database server must be upgraded first.


if __name__ == "__main__":
    main()
