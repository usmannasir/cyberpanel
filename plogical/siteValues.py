"""What the values of a website may be before a privileged step uses them.

The name of a website, the folder of a child domain and the contact address of
a website end up in commands and configuration files that root runs or reads.
They do not only arrive through the pages: a restore takes them from a backup,
and the rebuild of a website from a file in the website's own folder. The rules
are therefore here, and every one of these ways uses them.
"""
import os
import re
import shlex

HOME = '/home'

# One mailbox at one domain. Quotes, blanks and the signs of a shell are not needed for it.
SITE_EMAIL = re.compile(r'[A-Za-z0-9_][A-Za-z0-9._+=~-]{0,63}@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+')

# Letters and digits of any language, and an underscore: earlier releases accepted such names.
STORED_NAME = re.compile(r'\w(?:[\w.-]*\w)?')

# What no folder of a child domain has: it would end a value in a command or in
# the configuration of the web server.
NOT_IN_A_FOLDER = set('"\'`$;&|<>\\(){}[]')


def is_site_email(value):
    return isinstance(value, str) and len(value) <= 254 and SITE_EMAIL.fullmatch(value) is not None


def site_name(value):
    """The name of a website, a child domain or an alias as one plain word, or ValueError."""
    if not isinstance(value, str) or len(value) > 253 or not STORED_NAME.fullmatch(value) or '..' in value:
        raise ValueError('Invalid domain name: %r' % (value if value is None else str(value)[:80]))
    return value


def site_home(website):
    return '%s/%s' % (HOME, site_name(website))


def usable_email(value, website):
    """The stored contact address of a website, or admin@<website> when it is not an address."""
    return value if is_site_email(value) else 'admin@' + website


def _inside_the_home(path, website):
    home = site_home(website)
    if (not isinstance(path, str) or '..' in path.split('/')
            or not os.path.normpath(path).startswith(home + '/')):
        raise ValueError('The folder of a child domain must be inside %s: %r' % (home, str(path)[:120]))
    return path


def child_folder(path, website):
    """The folder of a child domain, which lies in the home of its website, or ValueError."""
    _inside_the_home(path, website)
    if any(sign in NOT_IN_A_FOLDER or not sign.isprintable() for sign in path):
        raise ValueError('The folder of a child domain has a sign that is not allowed there: %r' % path[:120])
    return path


def install_folder(value):
    """The folder below a website in which an application is installed, or ValueError."""
    if not isinstance(value, str) or not re.fullmatch(r'[A-Za-z0-9_.][A-Za-z0-9._/-]{0,200}', value) \
            or '..' in value or '//' in value or '/-' in value:
        raise ValueError('The folder may contain letters, digits, and the signs . _ - and / only.')
    return value.rstrip('/')


def in_the_folder(path, website, action, missing=1):
    """A command for root that acts on one entry of a website's home, and on nothing that lies elsewhere.

    The home belongs to the website, so any folder on the way to the entry can
    be a link to another place, and can become one at any moment. The shell
    therefore enters the entry's folder first, looks where it really is, and
    `action` names the entry as "$entry", relative to that place. `missing` is
    the exit status when the folder is not there.
    """
    path = os.path.normpath(_inside_the_home(path, website))
    script = (
        'home=$(cd -P -- {home} 2>/dev/null && pwd -P) || exit {missing}; '
        'cd -P -- {parent} 2>/dev/null || exit {missing}; '
        'case "$(pwd -P)/" in "$home"/*) ;; *) '
        'echo "The folder of the child domain leads out of the home of the website."; exit 1;; esac; '
        'entry=./{name}; {action}'
    ).format(home=shlex.quote(site_home(website)), parent=shlex.quote(os.path.dirname(path)), missing=int(missing),
             name=shlex.quote(os.path.basename(path)), action=action)
    return '/bin/sh -c %s' % shlex.quote(script)


def checked_backup_metadata(root, website=None):
    """Refuse the metadata of a backup when it names what no website of the panel is.

    Called right after the metadata was read and before anything is created or
    changed. With `website`, the metadata may only be that website's own.
    Returns the name of the website.
    """
    main = site_name(root.findtext('masterDomain'))
    if website is not None and main.lower() != website.lower():
        raise ValueError('This backup belongs to another website: %s' % main)
    for child in root.findall('ChildDomains/domain'):
        site_name(child.findtext('domain'))
        child_folder(child.findtext('path'), main)
    for alias in root.findall('Aliases/alias'):
        site_name(alias.text)
    return main
