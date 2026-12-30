"""Owner and mode of the panel's own files.

The panel resets them after an upgrade and when DNS, FTP or the mail services
are reset. Everything is readable by every account of the server except the
files that hold the panel's passwords and keys: these are left out of the
commands for all files, so that no account can read them in between either.
"""
import os

PANEL = '/usr/local/CyberCP'

# path, owner, mode
PRIVATE_FILES = (
    ('CyberCP/settings.py', 'root:cyberpanel', '640'),
    ('.env', 'root:cyberpanel', '640'),
    ('secret_key', 'root:cyberpanel', '640'),
    ('.env.backup', 'root:root', '600'),
    ('terminal_jwt_secret', 'cyberpanel:cyberpanel', '600'),
)


def without_private_files():
    """The part of a find command that leaves the private files out."""
    return ' '.join('-not -path %s/%s' % (PANEL, name) for name, _, _ in PRIVATE_FILES)


def private_file_commands():
    commands = []
    for name, owner, mode in PRIVATE_FILES:
        path = '%s/%s' % (PANEL, name)
        if os.path.exists(path):
            commands += ['chown %s %s' % (owner, path), 'chmod %s %s' % (mode, path)]
    return commands


def source_commands(left_out=''):
    """The commands for the whole panel folder. left_out: a find expression for a folder to skip."""
    find = 'find %s %s' % (PANEL, left_out + ' ' if left_out else '')
    return private_file_commands() + [
        find + '-type d -exec chmod 0755 {} +',
        find + '-type f %s -exec chmod 0644 {} +' % without_private_files(),
        'chmod -R 755 %s/bin' % PANEL,
        find + '%s -exec chown -h root:root {} +' % without_private_files(),
    ]
