import base64
import os
import re
import socket
import stat
import subprocess
import tempfile


def pure_ftpd_service_name(distro, ubuntu_distros):
    if distro in ubuntu_distros:
        return 'pure-ftpd-mysql'
    return 'pure-ftpd'


def write_chroot_everyone(config_directory):
    os.makedirs(config_directory, exist_ok=True)
    config_path = os.path.join(config_directory, 'ChrootEveryone')
    with open(config_path, 'w') as handle:
        handle.write('yes\n')
    return config_path


def ftp_user_name_prefix(panel_user_name):
    """What the panel puts before the FTP user name typed into its Create FTP Account form."""
    return panel_user_name + '_'


def stored_ftp_user_name(panel_user_name, requested_name, api):
    """The FTP user name that is stored, and signs in, for a requested one.

    The panel's own form sends no ``api`` value and reaches the creation as '0': the name goes
    behind the prefix of the panel user creating the account. The command line, and a request
    that carries another ``api`` value, name the whole account themselves.
    """
    if api == '0':
        return ftp_user_name_prefix(panel_user_name) + requested_name
    return requested_name


PURE_FTPD_SERVICES = ('pure-ftpd-mysql', 'pure-ftpd')
# OpenSSL ignores text before the first PEM block. This text marks the copy the panel wrote.
FTP_CERTIFICATE_MARK = b'# Written by CyberPanel'
FTP_CERTIFICATE_NOTE = (FTP_CERTIFICATE_MARK + b": a copy of the certificate of this server's hostname.\n"
                        b"# It is replaced when that certificate is renewed.\n")


def _openssl_x509(path, *arguments):
    """What "openssl x509" prints about the first certificate of a file; '' when it cannot be asked."""
    try:
        # The exit code of these checks differs between OpenSSL versions; their text does not.
        result = subprocess.run(('openssl', 'x509', '-in', path, '-noout') + arguments, stdin=subprocess.DEVNULL,
                                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=60,
                                env=dict(os.environ, LC_ALL='C'))
    except (OSError, subprocess.TimeoutExpired):
        return ''
    return result.stdout.decode('utf-8', 'replace')


def _issued_by_an_authority(path):
    """Whether the first certificate of a file can be read and is not self-signed.

    AlmaLinux and Rocky Linux packages make theirs with sscg, which signs it with an authority
    made up for that one certificate ("OU=ca-" and a number). That counts as self-signed too.
    """
    names = dict(re.findall(r'(?m)^(subject|issuer)=(.*)$', _openssl_x509(path, '-subject', '-issuer')))
    return (len(names) == 2 and names['subject'].strip() != names['issuer'].strip()
            and re.search(r'O ?= ?Unspecified, OU ?= ?ca-[0-9]+', names['issuer']) is None)


def _valid_for(path, hostname):
    """Whether an authority issued this certificate for the name, and it has not expired."""
    return (_issued_by_an_authority(path)
            and '(STAGING)' not in _openssl_x509(path, '-issuer')
            and 'Certificate will not expire' in _openssl_x509(path, '-checkend', '0')
            and 'does match certificate' in _openssl_x509(path, '-checkhost', hostname))


def server_hostname():
    """The full name of this server in small letters, or None when it has none."""
    name = socket.gethostname()
    if '.' not in name:
        full = socket.getfqdn(name)
        name = full if full.lower().startswith(name.lower() + '.') else ''
    name = name.lower()
    return name if re.fullmatch(r'(?:[a-z0-9](?:[a-z0-9-]*[a-z0-9])?\.)+[a-z0-9-]*[a-z0-9]', name) else None


def _panel_certificate(root):
    """The files the panel's own certificate and key are linked to under /etc/letsencrypt/live, or None."""
    live = os.path.join(root, 'etc/letsencrypt/live')
    files = []
    for link, name in (('usr/local/lscp/conf/cert.pem', 'fullchain.pem'),
                       ('usr/local/lscp/conf/key.pem', 'privkey.pem')):
        link = os.path.join(root, link)
        if not os.path.islink(link):
            return None
        target = os.path.normpath(os.path.join(os.path.dirname(link), os.readlink(link)))
        if (os.path.dirname(os.path.dirname(target)) != live or os.path.basename(target) != name
                or not os.path.isfile(target)):
            return None
        files.append(target)
    if os.path.dirname(files[0]) != os.path.dirname(files[1]):
        return None
    return files[0], files[1]


def hostname_certificate(root='/', hostname=None):
    """Certificate chain and key files of the server's hostname certificate, or None.

    Issuing the hostname certificate links the panel's own certificate and key to
    /etc/letsencrypt/live/<hostname>/. Until then they are the installer's self-signed files,
    or links to them: server images made by hosting companies keep a self-signed placeholder
    in a folder there. A self-signed certificate is never taken for the hostname certificate.

    Without such links the certificate in the folder named like this server is taken, when an
    authority issued it for that name and it has not expired.
    """
    files = _panel_certificate(root)
    if files is not None and _issued_by_an_authority(files[0]):
        return files
    hostname = hostname or server_hostname()
    if not hostname:
        return None
    folder = os.path.join(root, 'etc/letsencrypt/live', hostname)
    files = os.path.join(folder, 'fullchain.pem'), os.path.join(folder, 'privkey.pem')
    if all(os.path.isfile(name) for name in files) and _valid_for(files[0], hostname):
        return files
    return None


def _first_certificate(pem):
    """The first certificate of a PEM file as DER bytes, or None."""
    found = re.search(b'-----BEGIN CERTIFICATE-----(.+?)-----END CERTIFICATE-----', pem, re.S)
    if not found:
        return None
    try:
        return base64.b64decode(found.group(1)) or None
    except ValueError:
        return None


def _panel_may_replace(existing, hostname_chain):
    """Whether a Pure-FTPd certificate file is the panel's to replace.

    It is when the panel wrote it, when it holds the self-signed certificate of the installer
    (and of "Reset FTP"), when it holds the hostname certificate itself, copied by hand, or
    when it holds no certificate at all. Any other certificate was put there by the
    administrator and stays.
    """
    if existing.startswith(FTP_CERTIFICATE_MARK):
        return True
    certificate = _first_certificate(existing)
    if certificate is None or certificate == _first_certificate(hostname_chain):
        return True
    return b'www.example.com' in certificate and b'Denial' in certificate


def _own_default_certificate(root, hostname_chain):
    """Whether an administrator replaced the certificate Pure-FTPd reads when pure-ftpd.conf names none.

    The package makes a self-signed one there. The hostname certificate itself, copied there by
    hand, is no other choice: the panel's copy of it is also renewed.
    """
    path = os.path.join(root, 'etc/pki/pure-ftpd/pure-ftpd.pem')
    if not os.path.isfile(path):
        return False
    with open(path, 'rb') as handle:
        certificate = _first_certificate(handle.read())
    if certificate is None or certificate == _first_certificate(hostname_chain):
        return False
    return _issued_by_an_authority(path)


def _certificate_setting(config):
    """The active CertFile or CertFileAndKey line of a pure-ftpd.conf: (keyword, value) or None."""
    for line in config.splitlines():
        words = line.strip().split(None, 1)
        if words and words[0].lower() in ('certfile', 'certfileandkey'):
            return words[0].lower(), (words[1].strip().strip('"\'') if len(words) > 1 else '')
    return None


def _with_certificate_setting(config, path):
    """The same pure-ftpd.conf with a CertFile line, placed after its TLS line."""
    setting = 'CertFile                    %s\n' % path
    lines = config.splitlines(True)
    for index, line in enumerate(lines):
        if line.split(None, 1)[:1] == ['TLS']:
            if not line.endswith('\n'):
                lines[index] = line + '\n'
            lines.insert(index + 1, setting)
            return ''.join(lines)
    if config and not config.endswith('\n'):
        config += '\n'
    return config + setting


def _write_whole_file(path, data, mode, owner=None, check=None):
    """Replace a file in one step, so that a reader never finds half of it."""
    descriptor, temporary = tempfile.mkstemp(prefix='.cyberpanel-', dir=os.path.dirname(path))
    try:
        with os.fdopen(descriptor, 'wb') as handle:
            os.fchmod(handle.fileno(), mode)
            if owner is not None:
                os.fchown(handle.fileno(), owner[0], owner[1])
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        if check is not None:
            check(temporary)
        os.replace(temporary, path)
    except BaseException:
        try:
            os.unlink(temporary)
        except OSError:
            pass
        raise


def _loads_in_openssl(path):
    """Raise unless OpenSSL, which Pure-FTPd uses too, loads the certificate with its key."""
    import ssl
    ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER).load_cert_chain(path)


def _systemctl(*arguments):
    try:
        return subprocess.call(('systemctl',) + arguments, stdout=subprocess.DEVNULL,
                               stderr=subprocess.DEVNULL, timeout=180)
    except (OSError, subprocess.TimeoutExpired):
        return 1


def refresh_ftp_certificate(log=None, run=None, root='/', hostname=None):
    """Give Pure-FTPd the certificate of the server's hostname; returns what happened.

    Pure-FTPd loads one file that holds the key and the certificate chain. The Debian and
    Ubuntu packages read /etc/ssl/private/pure-ftpd.pem and have no setting for another place.
    The AlmaLinux package reads a self-signed file of its own unless pure-ftpd.conf names one
    with CertFile. So the panel writes a copy of the hostname certificate to that first place
    and, where pure-ftpd.conf is read, points CertFile at it.

    Nothing changes on a server without a hostname certificate. Nothing the administrator set
    up is replaced: another CertFile or CertFileAndKey line, or another certificate already in
    the file or in the package's own place. A running server is restarted only when the file or
    the setting changed, and when it does not come back the previous file and setting are put
    back.
    """
    log = log or (lambda message: None)
    run = run or _systemctl
    files = hostname_certificate(root, hostname)
    if files is None:
        return 'no hostname certificate'
    hostname = os.path.basename(os.path.dirname(files[0]))
    with open(files[1], 'rb') as handle:
        key = handle.read().strip()
    with open(files[0], 'rb') as handle:
        chain = handle.read().strip()
    target = os.path.join(root, 'etc/ssl/private/pure-ftpd.pem')
    config_path = os.path.join(root, 'etc/pure-ftpd/pure-ftpd.conf')

    old_config = new_config = None
    if not os.path.exists(os.path.join(root, 'usr/sbin/pure-ftpd-wrapper')):
        # No Debian wrapper: the server is started with pure-ftpd.conf.
        if not os.path.isfile(config_path):
            return 'no FTP server'
        # Read as it is on disk, whatever the locale: the weekly run has none set.
        with open(config_path, encoding='utf-8', errors='surrogateescape', newline='') as handle:
            old_config = handle.read()
        setting = _certificate_setting(old_config)
        if setting is None:
            if _own_default_certificate(root, chain):
                log('Pure-FTPd keeps the certificate an administrator put in %s; the certificate of %s was not '
                    'given to it.' % (os.path.join(root, 'etc/pki/pure-ftpd/pure-ftpd.pem'), hostname))
                return 'own certificate kept'
            new_config = _with_certificate_setting(old_config, target)
        elif setting != ('certfile', target):
            log('Pure-FTPd keeps the certificate named in %s; the certificate of %s was not given to it.'
                % (config_path, hostname))
            return 'own certificate kept'

    bundle = FTP_CERTIFICATE_NOTE + key + b'\n' + chain + b'\n'
    old_bundle = None
    if os.path.lexists(target):
        if os.path.islink(target) or not os.path.isfile(target):
            log('Pure-FTPd keeps its certificate: %s is not a plain file.' % target)
            return 'own certificate kept'
        with open(target, 'rb') as handle:
            old_bundle = handle.read()
    if old_bundle == bundle and new_config is None:
        return 'unchanged'
    if old_bundle is not None and old_bundle != bundle and not _panel_may_replace(old_bundle, chain):
        log('Pure-FTPd keeps the certificate an administrator put in %s; the certificate of %s was not '
            'given to it.' % (target, hostname))
        return 'own certificate kept'

    if old_bundle != bundle:
        if not os.path.isdir(os.path.dirname(target)):
            os.makedirs(os.path.dirname(target), mode=0o700)
        try:
            _write_whole_file(target, bundle, 0o600, check=_loads_in_openssl)
        except (OSError, ValueError) as error:
            # ssl.SSLError is an OSError: the key and the certificate did not load together.
            log('The certificate of %s was not given to Pure-FTPd: %s' % (hostname, error))
            return 'hostname certificate not usable'
    if new_config is not None:
        found = os.stat(config_path)
        _write_whole_file(config_path, new_config.encode('utf-8', 'surrogateescape'),
                          stat.S_IMODE(found.st_mode), (found.st_uid, found.st_gid))

    service = next((name for name in PURE_FTPD_SERVICES if run('is-active', '--quiet', name) == 0), None)
    if service is not None and not (run('restart', service) == 0 and run('is-active', '--quiet', service) == 0):
        if old_bundle is None:
            os.unlink(target)
        elif old_bundle != bundle:
            _write_whole_file(target, old_bundle, 0o600)
        if new_config is not None:
            _write_whole_file(config_path, old_config.encode('utf-8', 'surrogateescape'),
                              stat.S_IMODE(found.st_mode), (found.st_uid, found.st_gid))
        run('restart', service)
        log('Pure-FTPd did not start with the certificate of %s; its previous certificate was put back.'
            % hostname)
        return 'previous certificate put back'
    log('Pure-FTPd uses the certificate of %s%s.'
        % (hostname, '' if service else ' from its next start (it is not running)'))
    return 'updated'


def stores_crypt_passwords(process_utilities):
    """Whether the panel stores FTP passwords as SHA-512 crypt hashes on this system.

    It does where ProcessUtilities sets ubuntu22Check or alma9check: Ubuntu 22.04, 24.04 and
    26.04, AlmaLinux 9 and 10, Rocky Linux 9. Everywhere else it stores an MD5 digest. This is
    the rule of FTPUtilities.submitFTPCreation and changeFTPPassword;
    plogical/test_ftp_configuration.py keeps the two in step.
    """
    process_utilities.decideDistro()
    return bool(process_utilities.ubuntu22Check == 1 or process_utilities.alma9check)


def _mysql_settings_file(root):
    """The file that tells Pure-FTPd how to find and check FTP accounts in the panel's database."""
    if os.path.exists(os.path.join(root, 'usr/sbin/pure-ftpd-wrapper')):
        # The Debian wrapper starts the server with the file named in conf/MySQLConfigFile.
        return os.path.join(root, 'etc/pure-ftpd/db/mysql.conf')
    return os.path.join(root, 'etc/pure-ftpd/pureftpd-mysql.conf')


def match_password_setting(crypt_passwords, log=None, run=None, root='/'):
    """Let Pure-FTPd check FTP passwords in the form the panel stores them; returns what happened.

    The panel's own file for Pure-FTPd says "MYSQLCrypt md5". Where the panel stores SHA-512
    crypt hashes it has to say "MYSQLCrypt crypt", or Pure-FTPd refuses every FTP login. The
    installer changes the line there; "Reset FTP" wrote the file again and left the line as it
    was on AlmaLinux 9 and later.

    Only that line changes, in the file Pure-FTPd reads on this system, and only on a system
    that stores crypt hashes. Pure-FTPd reads the file when it starts, so a running server is
    restarted, and only when the line changed.
    """
    log = log or (lambda message: None)
    run = run or _systemctl
    if not crypt_passwords:
        return 'unchanged'
    config_path = _mysql_settings_file(root)
    if not os.path.isfile(config_path):
        return 'no FTP server'
    with open(config_path, encoding='utf-8', errors='surrogateescape', newline='') as handle:
        old_config = handle.read()
    new_config = re.sub(r'(?im)^([ \t]*MYSQLCrypt[ \t]+)md5(?=[ \t\r]*$)', r'\1crypt', old_config)
    if new_config == old_config:
        return 'unchanged'
    found = os.stat(config_path)
    _write_whole_file(config_path, new_config.encode('utf-8', 'surrogateescape'),
                      stat.S_IMODE(found.st_mode), (found.st_uid, found.st_gid))

    changed = ('%s now says "MYSQLCrypt crypt" instead of "MYSQLCrypt md5": FTP passwords are stored as '
               'crypt hashes on this system. ' % config_path)
    service = next((name for name in PURE_FTPD_SERVICES if run('is-active', '--quiet', name) == 0), None)
    if service is None:
        log(changed + 'Pure-FTPd reads the file at its next start (it is not running).')
    elif run('restart', service) == 0:
        log(changed + 'Pure-FTPd was restarted to read the file.')
    else:
        log(changed + 'Pure-FTPd did not restart: it refuses FTP logins until "systemctl restart %s" '
            'succeeds.' % service)
    return 'corrected'
