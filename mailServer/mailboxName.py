"""Mailbox names, and the saved sending limits that are listed by mailbox address."""
import re

LIMITS_MAP = '/etc/rspamd/badusers.map'

# The part before the @: letters, digits and the punctuation mail addresses use.
# It is also a folder below /home/vmail and a word of commands and of lookup files.
MAILBOX_NAME = re.compile(r'\w[\w.+=~-]{0,63}')
DURATION = re.compile(r'[0-9]{1,6}[smhd]')


def mailbox_name_problem(name):
    """Why name can not be the part of a mailbox before the @, or None."""
    if isinstance(name, str) and MAILBOX_NAME.fullmatch(name):
        return None
    return ('The mailbox name may have letters, digits and . _ - + = ~ only, starts with a letter, a digit or _, '
            'and has up to 64 characters.')


def limit_count(value):
    """The number of mails of a sending limit as a whole number; anything else is a ValueError."""
    if isinstance(value, str) and re.fullmatch('[0-9]{1,9}', value):
        value = int(value)
    if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value < 10 ** 9:
        raise ValueError('The number of emails must be a whole number.')
    return value


def limit_duration(value):
    """The period of a sending limit, such as 5m, 1h or 30d; anything else is a ValueError."""
    if not isinstance(value, str) or not DURATION.fullmatch(value):
        raise ValueError('The duration must be a number followed by s, m, h or d, for example 5m, 1h or 30d.')
    return value


def saved_limits(text):
    """{address: (number, period)} for every readable line of the limits map."""
    limits = {}
    for line in text.splitlines():
        words = line.split()
        if len(words) < 2 or '@' not in words[0]:
            continue
        number, separator, period = words[1].partition('/')
        try:
            limits.setdefault(words[0], (limit_count(number), limit_duration(period)))
        except ValueError:
            pass
    return limits


def with_limit(lines, entry):
    """The lines of the limits map with entry in place of the line of the same address, or added."""
    address, result, placed = entry.split()[0], [], False
    for line in lines:
        if line.split()[:1] != [address]:
            result.append(line if line.endswith('\n') else line + '\n')
        elif not placed:
            result.append(entry)
            placed = True
    return result if placed else result + [entry]
