"""The three values of the cloud backup settings.

They are kept in a file in the panel's own folder and end up in commands that
root runs. Whoever wrote the file, a value is used only when it is a whole
number inside its range; with anything else in the file the settings count as
not set, and the defaults apply.
"""
import json
import os
import re

PATH = '/home/cyberpanel/CloudBackup.json'

# name: (lowest, highest, default)
VALUES = {
    'nice': (-20, 19, 10),    # priority of the copy and archive commands
    'cpu': (1, 1000, 1000),   # the backup waits while the processors are busier than this many percent
    'time': (1, 3600, 10),    # seconds of each such wait
}
WHOLE_NUMBER = re.compile(r'-?[0-9]{1,6}')


def whole_number(name, value):
    """`value` as an int when it is a whole number inside the range of `name`, or ValueError."""
    lowest, highest, _ = VALUES[name]
    text = None
    if isinstance(value, int) and not isinstance(value, bool):
        text = str(value)
    elif isinstance(value, str):
        text = value.strip()
    if text is None or not WHOLE_NUMBER.fullmatch(text) or not lowest <= int(text) <= highest:
        raise ValueError('The value "%s" must be a whole number from %d to %d.' % (name, lowest, highest))
    return int(text)


def defaults():
    return dict((name, default) for name, (_, _, default) in VALUES.items())


def checked(data):
    """The three values of `data` as whole numbers, or ValueError. Nothing else of `data` is kept."""
    if not isinstance(data, dict):
        raise ValueError('The cloud backup settings are not valid.')
    return dict((name, whole_number(name, data.get(name))) for name in sorted(VALUES))


def read(path=None):
    """The stored settings. The defaults when there is no file, or when it holds anything else."""
    try:
        with open(path or PATH, 'r') as source:
            return checked(json.loads(source.read(4096)))
    except (OSError, ValueError, TypeError):
        return defaults()


def write(data, path=None):
    """Store the three values of `data` and nothing else. ValueError, and no change, when one is not valid."""
    values = checked(data)
    descriptor = os.open(path or PATH, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | getattr(os, 'O_NOFOLLOW', 0), 0o600)
    with os.fdopen(descriptor, 'w') as target:
        target.write(json.dumps(values, sort_keys=True))
    return values
