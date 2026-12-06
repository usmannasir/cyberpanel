"""A mailbox user changing their own password from inside webmail.

Only the mailbox that signed in to webmail can be changed: it is read from the
server-side session and never from the request (a request that names another
mailbox is refused), and the session must be the one that signed in with the
password the mailbox has now.  The current
password is checked against the stored hash on every attempt, whatever the
session holds.  The new password is stored in the form the panel's Change
Password page stores (mailServer.mailboxPassword).

Neither password is logged or put into an answer.
"""

import contextlib
import imaplib
import time

import plogical.CyberCPLogFileWriter as logging
from mailServer import mailboxPassword

from . import mailbox_secret

# The panel's own pages call a mailbox password shorter than this weak.
SHORTEST = 8
# Nothing longer was typed as a password by anybody: it is not hashed and not
# handed to the mail server.
LONGEST_TYPED = 1024
FAILURE_LIMIT = 5
FAILURE_WINDOW = 900
ATTEMPTS_KEY = 'webmail_password_attempts'

CHANGED = 'changed'
# The password is changed, but this browser's session could not be carried over.
CHANGED_SIGN_IN = 'relogin'
# What the person is told.  The page shows its own translated text for each
# code; these go into the answer for anything else that calls the address.
MESSAGES = {
    CHANGED: 'Your password has been changed.',
    CHANGED_SIGN_IN: 'Your password has been changed. Sign in again with the new password.',
    'signin': 'Sign in to webmail with this mailbox\'s own password to change it.',
    'missing': 'Enter the current password and the new password twice.',
    'mismatch': 'The two new passwords are not the same.',
    'short': 'The new password is too short. Use at least %d characters.' % SHORTEST,
    'long': 'The new password is too long. Use %d characters at most.' % mailboxPassword.LONGEST,
    'characters': 'The new password can contain English letters, digits, spaces and '
                  'keyboard symbols only.',
    'locked': 'Too many wrong attempts. Wait %d minutes, then try again.' % (FAILURE_WINDOW // 60),
    'wrong': 'The current password is not correct.',
    'same': 'The new password is the same as the current one.',
    'failed': 'The password was not changed because of a problem on the server. Try again.',
}


def _typeable(text):
    """Only characters of the English keyboard (what a mail program signs in with)."""
    return all(' ' <= character <= '~' for character in text)


def weakness(password):
    """Why password is refused as a new mailbox password, or None.

    Webmail, like most mail programs, signs in with characters from the
    English keyboard only, so a password outside them would lock its owner out.
    """
    if len(password) < SHORTEST:
        return 'short'
    if not _typeable(password):
        return 'characters'
    if len(password) > mailboxPassword.LONGEST:
        return 'long'
    return None


def _window(value, now):
    """(attempts counted in the running window, when the window began)."""
    try:
        count, since = value
        count, since = int(count), float(since)
    except (TypeError, ValueError):
        return 0, now
    if count < 1:
        return 0, now
    # A stamp later than this clock reading was written by a request that read
    # its clock after this one did, or before the server's clock was set back.
    # The count stands; only a window that has really run out starts afresh.
    since = min(since, now)
    if now - since >= FAILURE_WINDOW:
        return 0, now
    return count, since


# Attempts are counted per mailbox, in an entry of the session store that
# belongs to no browser.  A browser's own session is no place for the count: a
# request holds its copy of the session from the moment it arrives and writes
# all of it back when it changes anything, so any slow request of that browser
# (a panel sign-in attempt is enough) would put an old count back over a newer
# one.  The session store is the one store all the panel's worker processes
# share, and an entry in it runs out by itself.

def _attempts_record(address):
    from importlib import import_module
    from django.conf import settings
    from django.utils.crypto import salted_hmac
    key = salted_hmac('cyberpanel.webmail.password-attempts', address.lower()).hexdigest()
    return import_module(settings.SESSION_ENGINE).SessionStore(key)


def _counted(address, now):
    """The attempts counted against this mailbox."""
    return _window(_attempts_record(address).get(ATTEMPTS_KEY), now)


def _keep_count(address, value):
    """Write the count (None: no count) at once."""
    record = _attempts_record(address)
    # Also an entry whose time is up: the store would not write to it again.
    record.delete()
    if value is None:
        return
    record.save(must_create=True)
    record[ATTEMPTS_KEY] = value
    record.set_expiry(FAILURE_WINDOW)
    record.save()


@contextlib.contextmanager
def one_at_a_time(address):
    """Hold the mailbox's row, so that attempts on it are counted one after the
    other whichever of the panel's worker processes they reach."""
    from django.db import transaction
    from mailServer.models import EUsers
    with transaction.atomic():
        list(EUsers.objects.select_for_update().filter(email=address).values_list('email'))
        yield


def _count_attempt(address, clock):
    """Count one more attempt before the password is looked at; a right
    password takes the count away again.  Returns (the count, what the entry
    holds now, what it held before), or None when the limit had already been
    reached.  The attempt that reaches the limit starts the wait.  The clock
    is read while the mailbox is held: a reading taken before the wait for it
    could be older than what the count was stamped with."""
    with one_at_a_time(address):
        now = clock()
        count, since = _counted(address, now)
        if count >= FAILURE_LIMIT:
            return None
        before = [count, since] if count else None
        count += 1
        written = [count, now if count >= FAILURE_LIMIT else since]
        _keep_count(address, written)
    return count, written, before


def _uncount_attempt(address, written, before):
    """Take back an attempt whose password could not be judged at all (the
    mail server did not answer).  Nothing was learned from it, so it does not
    bring the wait nearer: the entry is put back as it was before the attempt.
    Only while it still holds what the attempt wrote: once another attempt
    has been counted, or the count cleared, it is left as it is."""
    with one_at_a_time(address):
        if _attempts_record(address).get(ATTEMPTS_KEY) == written:
            _keep_count(address, before)


def _forget_attempts(address):
    with one_at_a_time(address):
        _keep_count(address, None)


def mailbox_row(email):
    from mailServer.models import EUsers
    return EUsers.objects.filter(email=email).first()


def _replace_stored(mailbox, stored):
    """One statement: the mailbox's row gets stored, if it still holds the
    password mailbox was read with.  True when it did."""
    from mailServer.models import EUsers
    return EUsers.objects.filter(
        pk=mailbox.pk, password=mailbox.password).update(password=stored) == 1


def store_if_unchanged(mailbox, new):
    """Give the mailbox its new password, unless its stored password is no
    longer the one that was just checked (changed in the panel meanwhile, or
    the mailbox removed).  True when it was stored."""
    stored = mailboxPassword.stored_form(new)
    if not _replace_stored(mailbox, stored):
        return False
    mailbox.password = stored
    return True


def current_matches(mailbox, typed, sign_in):
    """Whether typed is the mailbox's password, judged by what is stored.

    Raises when that cannot be told (the mail server not answering): no answer
    is not a wrong password.
    """
    known = mailboxPassword.matches(mailbox.password, typed)
    if known is not None:
        return known
    # A stored value this code does not work out itself: a form the panel did
    # not write (an imported hash), or the panel's form at a cost or in a
    # variant the panel never writes.  Dovecot reads every form it accepts at
    # sign-in, so let it check this password.  Nothing but keyboard characters
    # is handed to it: no mail program could have signed in with anything
    # else, and it is put into an IMAP command.
    if not _typeable(typed):
        return False
    try:
        opened = sign_in(mailbox.email, typed)
    except imaplib.IMAP4.abort:
        # The connection broke: that says nothing about the password.
        raise
    except imaplib.IMAP4.error:
        return False
    try:
        opened.close()
    except Exception:
        pass
    return True


def attempt(request, data, sign_in, now=None):
    """Change the signed-in mailbox's password; returns CHANGED or why not.

    data is the decoded request body.  sign_in(address, password) opens a
    mailbox session with Dovecot and raises imaplib's error when the password
    is refused.
    """
    clock = time.time if now is None else (lambda: now)
    session = request.session
    address = session.get('webmail_email')
    # The mailbox's own sign-in, still with the password it signed in with: a
    # panel session, or one whose mailbox was switched afterwards, is neither.
    if not (session.get('webmail_standalone') and address
            and mailbox_secret.present(request) and mailbox_secret.tied(request)):
        return 'signin'

    if not isinstance(data, dict):
        return 'missing'
    # The page says which mailbox it shows.  One left open from another
    # sign-in of this browser shows another mailbox than the one signed in
    # now: nothing is checked, counted or changed for it.
    named = data.get('fromAccount')
    if named and not mailbox_secret.same_mailbox(named, address):
        return 'signin'
    current = data.get('currentPassword')
    new = data.get('newPassword')
    repeated = data.get('confirmPassword')
    if not all(isinstance(value, str) and value for value in (current, new, repeated)):
        return 'missing'
    try:
        if _counted(address, clock())[0] >= FAILURE_LIMIT:
            return 'locked'
    except Exception as error:
        _log('could not read the attempt count (%s)' % type(error).__name__, address)
        return 'failed'
    if new != repeated:
        return 'mismatch'
    weak = weakness(new)
    if weak:
        return weak
    if len(current) > LONGEST_TYPED:
        return 'wrong'

    try:
        mailbox = mailbox_row(address)
    except Exception as error:
        _log('could not read the mailbox (%s)' % type(error).__name__, address)
        return 'failed'
    if mailbox is None:
        return 'signin'

    try:
        counted = _count_attempt(address, clock)
    except Exception as error:
        # Without a count nothing is judged.
        _log('could not count the attempt (%s)' % type(error).__name__, address)
        return 'failed'
    if counted is None:
        return 'locked'
    count, written, before = counted
    try:
        right = current_matches(mailbox, current, sign_in)
    except Exception as error:
        _log('could not check the current password (%s)' % type(error).__name__, address)
        try:
            _uncount_attempt(address, written, before)
        except Exception:
            pass
        return 'failed'
    if not right:
        if count >= FAILURE_LIMIT:
            _log('locked for %d minutes after %d wrong current passwords' % (
                FAILURE_WINDOW // 60, FAILURE_LIMIT), address)
            return 'locked'
        _log('wrong current password (%d of %d before the wait)' % (count, FAILURE_LIMIT), address)
        return 'wrong'
    try:
        _forget_attempts(address)
    except Exception:
        pass
    if new == current:
        return 'same'

    try:
        stored = store_if_unchanged(mailbox, new)
    except Exception as error:
        _log('could not store the new password (%s)' % type(error).__name__, address)
        return 'failed'
    if not stored:
        _log('not changed: the stored password changed while this one was checked', address)
        return 'failed'
    mailbox_secret.remember_stored(request, mailbox.password)
    _log('changed by the mailbox user', address)
    return CHANGED


def _log(what, address):
    try:
        logging.CyberCPLogFileWriter.writeToFile(
            'Webmail password change for %s: %s' % (address, what))
    except Exception:
        pass
