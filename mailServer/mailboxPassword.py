"""The stored form of a mailbox password.

Dovecot, and Postfix through it, read ``e_users.password``.  The panel writes
it as ``{CRYPT}`` followed by a bcrypt hash.  Every place that gives a mailbox
a password takes the stored form from here (creating a mailbox, the panel's
Change Password page, ``cyberpanel changeEmailPassword`` and webmail's own
password change), so there is one format and one piece of hashing code.
"""

import re

import bcrypt

SCHEME = '{CRYPT}'
# bcrypt reads the first 72 bytes of a password and nothing after them.
LONGEST = 72
# The panel writes cost 12.  Each step doubles the time one check takes (14 is
# about a second); a stored value asking for more is not checked here.
COSTLIEST = 14
# A whole bcrypt hash: the version, the cost, then 22 characters of salt and 31
# of hash.
_BCRYPT = re.compile(r'\$2[aby]\$(\d\d)\$[./A-Za-z0-9]{53}\Z')


def stored_form(password):
    """password as it is written to ``e_users.password``."""
    # The cut is the one bcrypt has always made itself; newer releases of the
    # library refuse a longer input instead.
    hashed = bcrypt.hashpw(password.encode('utf-8')[:LONGEST], bcrypt.gensalt())
    return '%s%s' % (SCHEME, hashed.decode())


def store(mailbox, password):
    """Give mailbox (an ``EUsers`` row) this password.

    Only the password is written: nothing else about the mailbox is put back,
    and a mailbox deleted in the meantime is not created again.
    """
    mailbox.password = stored_form(password)
    mailbox.save(update_fields=['password'])


def is_panel_form(stored):
    """Whether a stored value has the form the panel writes."""
    return isinstance(stored, str) and stored.startswith(SCHEME + '$2')


def matches(stored, password):
    """Whether password is the one behind a stored value this panel wrote.

    True or False for ``{CRYPT}`` with a bcrypt hash, the only form the panel
    writes.  None for anything else (a hash carried over from another system
    by an import, for example): this module cannot read those, Dovecot can.
    None also for a bcrypt value that is damaged or asks for more work than
    COSTLIEST.
    """
    if not is_panel_form(stored) or not isinstance(password, str):
        return None
    digest = stored[len(SCHEME):]
    # Only a whole hash is handed to the library: some releases of it stop the
    # program on a cut-off one instead of refusing it.
    whole = _BCRYPT.match(digest)
    if not whole or not 4 <= int(whole.group(1)) <= COSTLIEST:
        return None
    if '\x00' in password:
        # bcrypt takes no such password, so none is stored.
        return False
    try:
        # Only the first 72 bytes went into the hash; newer bcrypt releases
        # refuse a longer input instead of cutting it themselves.
        return bool(bcrypt.checkpw(password.encode('utf-8')[:LONGEST], digest.encode('ascii')))
    except (ValueError, UnicodeError):
        return None
