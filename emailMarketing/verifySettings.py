"""The e-mail verification settings of a website: where they are kept and what they hold.

One file per website in the panel's own folder. The file is named after the
website and nothing else, so a path is made only from a name that passes the
rule for website names. Whether the account may manage that website is the
caller's check.
"""
import json
import os

from plogical.siteValues import site_name

HOME = '/home/cyberpanel'
FOLDER = HOME + '/configureVerify'
FIELDS = ('rotation', 'delay', 'delayAfter', 'delayTime', 'ipv4', 'ipv6')
LONGEST_VALUE = 4096


def settings_path(domain):
    """The settings file of a website, or ValueError when `domain` is not the name of one."""
    return os.path.join(FOLDER, site_name(domain))


def status_path(domain, list_name):
    """The progress file of a verification run: one plain file name below the website's own folder."""
    if (not isinstance(list_name, str) or not list_name or list_name in ('.', '..')
            or '/' in list_name or '\x00' in list_name):
        raise ValueError('Invalid list name.')
    return os.path.join(HOME, site_name(domain), list_name)


def checked(domain, data):
    """The settings that are stored: the name of the website and the known fields, each one plain value."""
    if not isinstance(data, dict):
        raise ValueError('The verification settings are not valid.')
    kept = {'domain': site_name(domain)}
    for name in FIELDS:
        value = data.get(name)
        if value is None:
            continue
        if isinstance(value, bool) or not isinstance(value, (str, int, float)) or len(str(value)) > LONGEST_VALUE:
            raise ValueError('The value "%s" is not valid.' % name)
        kept[name] = value
    return kept


def save(domain, data):
    kept = checked(domain, data)
    if not os.path.isdir(FOLDER):
        os.mkdir(FOLDER, 0o700)
    descriptor = os.open(settings_path(domain),
                         os.O_WRONLY | os.O_CREAT | os.O_TRUNC | getattr(os, 'O_NOFOLLOW', 0), 0o600)
    with os.fdopen(descriptor, 'w') as target:
        target.write(json.dumps(kept))
    return kept


def load(domain):
    """The stored settings of a website, or None when there are none that can be read."""
    try:
        with open(settings_path(domain), 'r') as source:
            data = json.loads(source.read(1024 * 1024))
    except (OSError, ValueError, TypeError):
        return None
    return data if isinstance(data, dict) else None
