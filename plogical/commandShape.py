"""Tell whether a shell would run exactly one command from a command line.

The privileged helper hands every command line to a shell. A command that
starts by switching to a website's account is meant to run one program as
that account; if a value written into it ends that command, the shell runs
whatever follows with the helper's own privilege.
"""

import re
import shlex

STDERR_DISCARD = ' 2>/dev/null'


def command_as_account(command, account, shell):
    """The argument list with which root runs `command` as `account`, all of it.

    The command line belongs to the account: only the account's own shell may
    read it. It is therefore one argument, never text behind a "sudo -u" that
    a root shell reads. Without a shell it is split into words, as before.

    Some commands are written with a sudo of their own. For the account they
    are meant for it is dropped; it never decides who runs the command.
    """
    if not isinstance(account, str) or not account or account[0] in '-#' or '\x00' in account:
        raise ValueError('not an account to run a command as')
    prefix = ['sudo', '-u', account, '--']
    if isinstance(command, (list, tuple)):
        return prefix + list(command)
    if account != 'root':
        command = re.sub(r'\A\s*sudo\s+(?:-u\s+%s\s+)?(?!-)' % re.escape(account), '', command)
    return prefix + (['sh', '-c', command] if shell else shlex.split(command))


def runs_one_command(command, quoted_lines=False):
    """True when the shell would run one simple command and nothing else.

    Quoting is followed the way the shell follows it, so separators inside
    quotes are ordinary text. Discarding error output at the end of the line
    is the one redirection accepted. With quoted_lines a value inside quotes
    may have several lines.
    """
    if not isinstance(command, str) or any(char in command for char in ('\x00' if quoted_lines else '\n\r\x00')):
        return False
    text = command.rstrip()
    if text.endswith(STDERR_DISCARD):
        text = text[:-len(STDERR_DISCARD)]

    quote = None
    index = 0
    while index < len(text):
        char = text[index]
        if quote == "'":
            if char == "'":
                quote = None
        elif char == '\\':
            index += 1
            if index >= len(text):
                return False
        elif char == '`' or text.startswith('$(', index):
            return False
        elif quote == '"':
            if char == '"':
                quote = None
        elif char in '\'"':
            quote = char
        elif char in ';&|<>()\n\r':
            return False
        index += 1
    return quote is None


def leaves_its_account(command):
    """True for a line that switches to another account but runs more than that one command."""
    return (isinstance(command, str) and command.lstrip().startswith('sudo -u ')
            and not runs_one_command(command))


# The panel's own programs, which it starts through the privileged helper with
# values of a request behind them. No such line joins commands on purpose.
OWN_PROGRAM = re.compile(r'\s*(?:sudo\s+)?/usr/local/(?:CyberCP|CyberPanel)/bin/python[0-9.]*\s')


def runs_too_much(command):
    """True for a line that must be one command and would be more: one for a
    website's account, or one that starts a program of the panel."""
    return leaves_its_account(command) or (
        isinstance(command, str) and OWN_PROGRAM.match(command) is not None
        and not runs_one_command(command, quoted_lines=True))
