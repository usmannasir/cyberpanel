"""What a panel sign-in is bound to: the address it was made from and the state of its account."""
import ipaddress


from plogical.clientIP import get_client_ip


def session_ip_key(address):
    """Bind IPv4 exactly and IPv6 to its /48, regardless of text notation."""
    try:
        parsed = ipaddress.ip_address(address)
    except (TypeError, ValueError):
        return None
    if isinstance(parsed, ipaddress.IPv6Address):
        if parsed.ipv4_mapped:
            return str(parsed.ipv4_mapped)
        return str(ipaddress.ip_network('%s/48' % parsed, strict=False))
    return str(parsed)


def session_ip_matches(stored, address):
    current = session_ip_key(address)
    if not stored or not current:
        return False
    if stored == current:
        return True
    # Pre-upgrade sessions stored only the first three colon-separated pieces.
    # Accept an unambiguous, complete three-hextet prefix. Compressed legacy
    # prefixes (notably ::ffff) lost information: require a fresh login.
    pieces = stored.split(':')
    if len(pieces) == 3 and all(pieces) and '/' not in stored:
        return session_ip_key(stored + '::') == current
    return False


# Where a session keeps the stamp of the account it was made with.
ACCOUNT_STAMP = 'accountStamp'

SUSPENDED = 'Account currently suspended.'
ENDED = 'Your session has ended. Please sign in again.'


def account_stamp(admin):
    """A value that changes with the account's password and tells nothing about it, or None."""
    from django.utils.crypto import salted_hmac
    password = getattr(admin, 'password', None)
    if not isinstance(password, str) or not password:
        return None
    return salted_hmac('CyberCP.sessionSecurity', '%s:%s' % (getattr(admin, 'pk', ''), password)).hexdigest()


def login_ended(session, admin):
    """Why the panel sign-in in this session no longer counts, or None.

    admin is the account it was made with, None when that account is gone. A
    sign-in from before stamps were kept has none and is judged by the rest. A
    sign-in through the controller (Multi-Server) carries a stamp of its own.
    """
    from django.utils.crypto import constant_time_compare
    if admin is None:
        return ENDED
    if getattr(admin, 'state', 'ACTIVE') == 'SUSPENDED':
        return SUSPENDED
    kept = session.get(ACCOUNT_STAMP)
    if kept is not None and 'ms_managed' not in session:
        if not constant_time_compare(str(kept), str(account_stamp(admin))):
            return ENDED
    return None


def remember_account(session, admin):
    """Bind the sign-in in this session to the password its account has now."""
    stamp = account_stamp(admin)
    if stamp is not None and 'ms_managed' not in session:
        session[ACCOUNT_STAMP] = stamp


def end_account_sessions(accounts, keep=None):
    """Remove the stored sessions of these accounts (their numbers), except the one with the key keep.

    What cannot be removed is written to the panel log: the account's change
    itself stands, and login_ended refuses such a session as well.
    """
    from importlib import import_module
    from django.conf import settings
    from django.utils import timezone
    from plogical.CyberCPLogFileWriter import CyberCPLogFileWriter as logging
    try:
        store = import_module(settings.SESSION_ENGINE).SessionStore
        if not hasattr(store, 'get_model_class'):
            return 0
        rows = store.get_model_class().objects
        ended = [row.session_key for row in rows.filter(expire_date__gt=timezone.now()).iterator()
                 if row.session_key != keep and row.get_decoded().get('userID') in accounts]
        for start in range(0, len(ended), 500):
            rows.filter(session_key__in=ended[start:start + 500]).delete()
        return len(ended)
    except Exception as error:
        logging.writeToFile('Panel sessions were not removed: %s [end_account_sessions]' % error)
        return 0


def password_changed(request, admin):
    """End the sign-ins made with the account's former password.

    The one in which the account's own user changed it goes on, under a new
    session key. request is what the caller has: also a dictionary, from the
    command line, or None.
    """
    session = getattr(request, 'session', None)
    own = session is not None and session.get('userID') == admin.pk
    if own:
        if 'ms_managed' not in session:
            session.cycle_key()
        remember_account(session, admin)
    end_account_sessions([admin.pk], keep=session.session_key if own else None)
