"""Checks a panel password or verification code, and counts the wrong ones.

The panel runs several workers, so the count is kept in the database. A panel
whose table is not there yet counts in each worker's memory instead: the count
must never be the reason that nobody can sign in.

An account is limited per address, so that nobody can keep its owner out by
typing wrong passwords. Wrong verification codes are counted for the account
alone: only somebody who has its password gets that far.
"""
import hashlib
import ipaddress
import time

from CyberCP.sessionSecurity import get_client_ip, session_ip_key
from plogical import hashPassword
from plogical.securityUtils import record_rate_limit_failure

WINDOW = 15 * 60
PASSWORDS_PER_ACCOUNT = 10
PASSWORDS_PER_ADDRESS = 50
# A web server in front of the panel on this server: all its visitors have one address.
PASSWORDS_THROUGH_THIS_SERVER = 100
CODES_PER_ACCOUNT = 10
TOO_MANY = 'Too many failed attempts. Please wait 15 minutes and try again.'
# The password of an account that does not exist: checking takes as long as for one that does.
NOBODY = '$2b$12$eYM.ZlsJkQi5esNqA6PSj.26R7yG3VlgetcNrB5FevC3Xs0MUQ/La'


class TooManyAttempts(Exception):
    def __init__(self):
        super().__init__(TOO_MANY)


class Attempt:
    """One check. It counts as a wrong one until succeeded() says otherwise.

    It is counted before the check, so that many checks at the same moment
    all see each other.
    """

    def __init__(self, *limits):
        limits = [(hashlib.sha256('\0'.join(map(str, what)).encode('utf-8', 'replace')).hexdigest(), limit)
                  for what, limit in limits]
        self.first = limits[0][0]
        self.rows = None
        try:
            self.allowed = self._count_in_database(limits)
        except Exception:
            self.rows = None
            self.allowed = self._count_in_memory(limits)

    def _count_in_database(self, limits):
        from loginSystem.models import SignInAttempt
        now = int(time.time())
        attempts = SignInAttempt.objects
        try:
            attempts.filter(moment__lt=now - WINDOW).delete()
        except Exception:
            pass  # another worker is clearing up at this moment
        self.rows = [attempts.create(counted_for=key, moment=now).pk for key, _ in limits]
        allowed = all(attempts.filter(counted_for=key, moment__gte=now - WINDOW).count() <= limit
                      for key, limit in limits)
        if not allowed:
            # A refused attempt does not make the wait longer.
            attempts.filter(pk__in=self.rows).delete()
        return allowed

    @staticmethod
    def _count_in_memory(limits):
        from django.core.cache import cache
        allowed = True
        for key, limit in limits:
            record_rate_limit_failure(cache, 'cp_sign_in_' + key, WINDOW)
            allowed = allowed and cache.get('cp_sign_in_' + key, 0) <= limit
        return allowed

    def succeeded(self):
        """Forget this attempt, and the wrong ones for the first of its limits."""
        try:
            if self.rows is None:
                from django.core.cache import cache
                cache.delete('cp_sign_in_' + self.first)
            else:
                from loginSystem.models import SignInAttempt
                SignInAttempt.objects.filter(counted_for=self.first).delete()
                SignInAttempt.objects.filter(pk__in=self.rows).delete()
        except Exception:
            pass  # it only leaves the count higher


def password_is_right(request, account, username, password):
    """Check the password sent for a name; account is None when nobody has that name.

    Raises TooManyAttempts without looking at the password once there were too
    many wrong ones.
    """
    address = get_client_ip(request)
    client = session_ip_key(address) or 'unknown'
    name = account.pk if account is not None else 'name ' + str(username).strip().casefold()
    if address and ipaddress.ip_address(address).is_loopback:
        limits = [(('password', name, client), PASSWORDS_THROUGH_THIS_SERVER)]
    else:
        limits = [(('password', name, client), PASSWORDS_PER_ACCOUNT), (('address', client), PASSWORDS_PER_ADDRESS)]
    attempt = Attempt(*limits)
    if not attempt.allowed:
        raise TooManyAttempts()
    right = hashPassword.check_password(NOBODY if account is None else account.password, password)
    if not right or account is None:
        return False
    attempt.succeeded()
    return True


def code_attempt(account):
    """One verification code sent with the right password of an account."""
    return Attempt((('code', account.pk), CODES_PER_ACCOUNT))
