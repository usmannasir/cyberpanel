"""The mailbox password of a standalone webmail login.

A standalone login (/webmail/login) opens IMAP, SMTP and ManageSieve
connections with the mailbox password on every request, so the password has
to be kept for the length of the session.  The server-side session is a row
in the panel database; it holds only the password encrypted with a key that
exists nowhere but in the browser's cookie.  The database, or a copy of it,
alone gives no mailbox password.

Releases up to 3.0.21 kept the password itself in the session under
LEGACY_SESSION_KEY; scrub_stored_passwords() removes it from every stored
session (it runs after each "manage.py migrate", which every upgrade runs).

A session also remembers which stored password it signed in with (a keyed
digest of the stored hash, under STORED_KEY).  Once the mailbox's password is
changed anywhere (webmail, the panel, the command line) the digest no longer
matches and every session that signed in before the change has ended.  So has
a session of a mailbox that carries no digest: it signed in before 3.0.22
remembered one, and signs in once more.
"""

from cryptography.fernet import Fernet, InvalidToken

SESSION_KEY = 'webmail_secret'
STORED_KEY = 'webmail_stored_password'
LEGACY_SESSION_KEY = 'webmail_password'
COOKIE_NAME = 'cyberpanel_webmail_key'
COOKIE_PATH = '/webmail'
LIFETIME = 43200


def store(request, response, password):
    """Keep password for this session; the key goes to the browser only."""
    key = Fernet.generate_key()
    token = Fernet(key).encrypt(password.encode('utf-8'))
    request.session.pop(LEGACY_SESSION_KEY, None)
    request.session[SESSION_KEY] = token.decode('ascii')
    # The rest of this request (and every later one) reads it from the cookie.
    request.COOKIES[COOKIE_NAME] = key.decode('ascii')
    response.set_cookie(
        COOKIE_NAME, key.decode('ascii'), max_age=LIFETIME, path=COOKIE_PATH,
        secure=True, httponly=True, samesite='Lax',
    )
    return response


def present(request):
    """True when this request can recover the session's mailbox password."""
    return bool(password(request))


def password(request):
    """The session's mailbox password, or '' when it cannot be recovered."""
    token = request.session.get(SESSION_KEY)
    key = request.COOKIES.get(COOKIE_NAME)
    if not token or not key:
        return ''
    try:
        return Fernet(key.encode('ascii')).decrypt(
            token.encode('ascii'), ttl=LIFETIME).decode('utf-8')
    except (InvalidToken, TypeError, ValueError):
        return ''


def _read_stored(email):
    """The mailbox's stored password hash, None when there is no such mailbox;
    raises when the panel database cannot be read."""
    from mailServer.models import EUsers
    return EUsers.objects.filter(email=email).values_list('password', flat=True).first()


def stored_password(email):
    """The mailbox's stored password hash; None when there is no such mailbox
    or it cannot be read."""
    try:
        return _read_stored(email)
    except Exception:
        return None


def mailbox_address(typed):
    """The address of the mailbox a sign-in name belongs to, as the panel
    stores it (Dovecot reads the name in lower case); the name itself when it
    is no mailbox's address."""
    try:
        from mailServer.models import EUsers
        for name in (typed, typed.lower()):
            found = EUsers.objects.filter(email=name).values_list('email', flat=True).first()
            if found:
                return found
    except Exception:
        pass
    return typed


def same_mailbox(named, address):
    """Whether the mailbox a page names is this address (Dovecot reads a
    sign-in name in lower case)."""
    return (isinstance(named, str) and isinstance(address, str)
            and named.lower() == address.lower())


def _digest(stored):
    from django.utils.crypto import salted_hmac
    return salted_hmac('cyberpanel.webmail.stored-mailbox-password', stored).hexdigest()


def remember_stored(request, stored):
    """Tie this session to the stored password it was opened with."""
    if stored:
        request.session[STORED_KEY] = _digest(stored)
    else:
        request.session.pop(STORED_KEY, None)


def tied(request):
    """True when this session signed in with the password its mailbox has now."""
    remembered = request.session.get(STORED_KEY)
    if not remembered:
        return False
    stored = stored_password(request.session.get('webmail_email'))
    if not stored:
        return False
    from django.utils.crypto import constant_time_compare
    return constant_time_compare(str(remembered), _digest(stored))


def still_current(request):
    """False once the mailbox's password was changed after this sign-in, the
    mailbox was removed, or the session was pointed at another mailbox.

    A session without a digest is current only when its sign-in name is no
    mailbox's address (nothing to compare with, as before 3.0.22): a mailbox's
    session without one is from an older release and signs in again.
    """
    if request.session.get(STORED_KEY):
        return tied(request)
    try:
        return _read_stored(request.session.get('webmail_email')) is None
    except Exception:
        # Whether it is a mailbox's session cannot be told now: not let through.
        return False


def end_sign_in(request):
    """Take the mailbox sign-in out of this session; a panel login in the same
    session stays."""
    for key in ('webmail_standalone', 'webmail_email', SESSION_KEY, STORED_KEY,
                LEGACY_SESSION_KEY):
        request.session.pop(key, None)


def forget(request, response):
    request.session.pop(SESSION_KEY, None)
    request.session.pop(STORED_KEY, None)
    request.session.pop(LEGACY_SESSION_KEY, None)
    response.delete_cookie(COOKIE_NAME, path=COOKIE_PATH)
    return response


def scrub_stored_passwords(session_model=None, store_class=None):
    """Remove plain mailbox passwords that older releases kept in sessions.

    Expired sessions are never deleted by the panel, so the rows stay in the
    database (and its backups): expired ones are deleted, live ones rewritten
    without the password.  Returns the number of live sessions changed;
    never raises.
    """
    try:
        if session_model is None:
            from django.contrib.sessions.models import Session as session_model
        if store_class is None:
            from django.contrib.sessions.backends.db import SessionStore as store_class
        try:
            # Expired sessions are never loaded again; this is what Django's
            # clearsessions does, and it leaves only live rows to decode.
            store_class.clear_expired()
        except Exception:
            pass
        codec = store_class()
        changed = 0
        rows = session_model.objects.only('session_key', 'session_data').iterator()
        for row in rows:
            try:
                data = codec.decode(row.session_data)
            except Exception:
                continue
            if not isinstance(data, dict) or LEGACY_SESSION_KEY not in data:
                continue
            data.pop(LEGACY_SESSION_KEY, None)
            session_model.objects.filter(session_key=row.session_key).update(
                session_data=codec.encode(data))
            changed += 1
        return changed
    except Exception as error:
        try:
            import plogical.CyberCPLogFileWriter as logging
            logging.CyberCPLogFileWriter.writeToFile(
                'Webmail session password scrub did not complete: %s' % type(error).__name__)
        except Exception:
            pass
        return 0
