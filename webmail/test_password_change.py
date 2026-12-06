"""A mailbox user changing their own password from inside webmail.

These tests use no database: the mailbox rows are stood in for, sessions are
kept in a memory store, and every request is judged one after the other in
one process.  What only a server shows is checked on real servers before a
release: the row lock that counts attempts sent side by side, the single
statement that stores the new password, how the database compares addresses,
sessions kept in the database, and the panel's own pages and command.
"""
import contextlib
import imaplib
import json
from pathlib import Path
from unittest import mock

import bcrypt
from django.conf import settings
from django.contrib.sessions.backends.base import UpdateError
from django.contrib.sessions.backends.cache import SessionStore
from django.core.cache import cache
from django.http import HttpResponse
from django.template import Context, Engine
from django.test import Client, RequestFactory, SimpleTestCase, override_settings

from CyberCP.secMiddleware import secMiddleware
from mailServer import mailboxPassword
from webmail import mailbox_secret, password_change, views
from webmail.webmailManager import NEED_SESSION, NotThisSessionsMailbox, WebmailManager

ADDRESS = 'user@example.com'
OTHER = 'other@example.com'
OLD = 'old password 1'
OTHERS = 'other password 3'
NEW = 'new-password 2'
URL = '/webmail/api/changePassword'
LIMIT = password_change.FAILURE_LIMIT
WINDOW = password_change.FAILURE_WINDOW
QUICK_SALT = bcrypt.gensalt


def quick_salt():
    return QUICK_SALT(rounds=4)


class Mailbox:
    """Stands in for the mailbox's row in e_users."""

    def __init__(self, email=ADDRESS, password=OLD, stored=None):
        self.email = self.pk = email
        self.password = stored or mailboxPassword.stored_form(password)
        self.writes = []

    def save(self, **options):
        # The panel's own Change Password page (mailboxPassword.store).
        self.writes.append(self.password)

    def as_read(self):
        """What a request reads from the database: its own copy of the row."""
        return Mailbox(self.email, stored=self.password)


def form(current=OLD, new=NEW, again=None, **more):
    body = {'currentPassword': current, 'newPassword': new,
            'confirmPassword': new if again is None else again}
    body.update(more)
    return body


def posted(body=None, path=URL):
    return RequestFactory().post(
        path, data=json.dumps(form() if body is None else body), content_type='application/json')


@contextlib.contextmanager
def no_lock(address):
    yield


def refuses():
    """Dovecot refusing a sign-in."""
    return mock.Mock(side_effect=imaplib.IMAP4.error('refused'))


@override_settings(
    SESSION_ENGINE='django.contrib.sessions.backends.cache',
    CACHES={'default': {
        'BACKEND': 'django.core.cache.backends.locmem.LocMemCache',
        'LOCATION': 'webmail-password-change-tests'}})
class PasswordChangeCase(SimpleTestCase):

    def setUp(self):
        cache.clear()
        self.mailbox = self.other = None
        for target, stand_in in (
            ('mailServer.mailboxPassword.bcrypt.gensalt', quick_salt),
            # The lock is a row lock in the panel's database; these tests have none.
            ('webmail.password_change.one_at_a_time', no_lock),
            ('webmail.password_change.mailbox_row', self.read_row),
            ('webmail.password_change._replace_stored', self.replace_stored),
            # What the session check reads: the same rows.
            ('webmail.mailbox_secret._read_stored', self.stored_password),
        ):
            patcher = mock.patch(target, side_effect=stand_in)
            patcher.start()
            self.addCleanup(patcher.stop)
        patcher = mock.patch('plogical.CyberCPLogFileWriter.CyberCPLogFileWriter.writeToFile')
        self.log = patcher.start()
        self.addCleanup(patcher.stop)
        self.mailbox = Mailbox()
        self.other = Mailbox(email=OTHER, password=OTHERS)
        self.rows = {ADDRESS: self.mailbox, OTHER: self.other}
        self.rows_read = []
        self.dovecot = mock.Mock()

    # The database, as far as these tests need one.

    def read_row(self, email):
        self.rows_read.append(email)
        row = self.rows.get(email)
        return row and row.as_read()

    def replace_stored(self, mailbox, stored):
        row = self.rows.get(mailbox.email)
        if row is None or row.password != mailbox.password:
            return False
        row.password = stored
        row.writes.append(stored)
        return True

    def stored_password(self, email):
        return getattr(self.rows.get(email), 'password', None)

    # Browsers.

    def signed_in(self, body=None, address=ADDRESS, password=OLD):
        """A request from a browser that has just signed in to webmail as address."""
        request = posted(body)
        request.session = SessionStore()
        request.session['webmail_standalone'] = True
        request.session['webmail_email'] = address
        mailbox_secret.store(request, HttpResponse(), password)
        mailbox_secret.remember_stored(request, self.stored_password(address))
        request.session.save()
        request.session.modified = False
        return request

    def again(self, earlier, body=None, path=URL):
        """Another request of the same browser, with its own copy of the session."""
        request = posted(body, path)
        request.session = SessionStore(earlier.session.session_key)
        request.session.get('webmail_email')       # read now, as a request does
        request.COOKIES[mailbox_secret.COOKIE_NAME] = earlier.COOKIES[mailbox_secret.COOKIE_NAME]
        return request

    def attempt(self, request, now=1000.0):
        return password_change.attempt(
            request, json.loads(request.body), self.dovecot, now=now)

    def counted(self, address=ADDRESS):
        """What the store holds as the attempts on a mailbox."""
        return password_change._attempts_record(address).get(password_change.ATTEMPTS_KEY)

    def assertUnchanged(self, mailbox=None, password=OLD):
        mailbox = mailbox or self.mailbox
        self.assertEqual([], mailbox.writes)
        self.assertIs(True, mailboxPassword.matches(mailbox.password, password))

    def assertNothingTypedIsLogged(self, *typed):
        for call in self.log.call_args_list:
            for secret in typed:
                self.assertNotIn(secret, str(call))


class AttemptTests(PasswordChangeCase):

    def test_right_current_password_stores_the_new_one(self):
        request = self.signed_in()

        outcome = self.attempt(request)

        self.assertEqual(password_change.CHANGED, outcome)
        self.assertIs(True, mailboxPassword.matches(self.mailbox.password, NEW))
        self.assertIs(False, mailboxPassword.matches(self.mailbox.password, OLD))
        self.assertEqual([self.mailbox.password], self.mailbox.writes)
        self.assertTrue(self.mailbox.password.startswith('{CRYPT}$2'))
        self.dovecot.assert_not_called()

    def test_wrong_current_password_changes_nothing(self):
        request = self.signed_in(form(current='not the password'))

        self.assertEqual('wrong', self.attempt(request))
        self.assertUnchanged()

    def test_the_session_alone_is_not_enough(self):
        # Signed in, and the session holds the right password: the form's
        # current password is still what is judged.
        request = self.signed_in(form(current='x'))

        self.assertEqual('wrong', self.attempt(request))
        self.assertUnchanged()

    def test_two_different_new_passwords_are_refused(self):
        request = self.signed_in(form(again=NEW + 'x'))

        self.assertEqual('mismatch', self.attempt(request))
        self.assertUnchanged()
        self.assertEqual([], self.rows_read)

    def test_weak_new_passwords_are_refused(self):
        cases = {
            'short': ['a', 'seven77', 'x' * (password_change.SHORTEST - 1)],
            'characters': ['pässwörd-12345', 'tab\tinside-it', 'line\nbreak-in', 'null\x00inside',
                           '密码密码密码密码'],
            'long': ['x' * (mailboxPassword.LONGEST + 1), 'x' * 500],
        }
        for expected, passwords in cases.items():
            for new in passwords:
                request = self.signed_in(form(new=new))
                self.assertEqual(expected, self.attempt(request), repr(new))
        self.assertUnchanged()
        self.assertEqual([], self.rows_read)

    def test_shortest_longest_and_symbol_passwords_are_accepted(self):
        for new in ('x' * password_change.SHORTEST, 'y' * mailboxPassword.LONGEST,
                    'p"a\\ss w$o\'r;d&%{}', ' leading and trailing ', ';rm -rf /|&`$(id)`'):
            self.rows[ADDRESS] = self.mailbox = Mailbox()
            request = self.signed_in(form(new=new))
            self.assertEqual(password_change.CHANGED, self.attempt(request), repr(new))
            self.assertIs(True, mailboxPassword.matches(self.mailbox.password, new))

    def test_missing_or_malformed_fields_are_refused(self):
        bodies = [
            {}, form(current=''), form(new='', again=''), form(again=''),
            form(current=None), form(new=['a' * 10], again=['a' * 10]),
            form(current={'$ne': ''}), form(new=12345678, again=12345678),
            {'currentPassword': OLD},
        ]
        for body in bodies:
            self.assertEqual('missing', self.attempt(self.signed_in(body)), body)
        for data in ([], 'text', None, 7):
            self.assertEqual('missing', password_change.attempt(self.signed_in(), data, self.dovecot))
        self.assertUnchanged()
        self.assertEqual([], self.rows_read)

    def test_new_password_equal_to_the_current_one_is_refused(self):
        request = self.signed_in(form(new=OLD))

        self.assertEqual('same', self.attempt(request))
        self.assertUnchanged()
        self.assertIsNone(self.counted())

    def test_a_mailbox_that_no_longer_exists_must_sign_in_again(self):
        request = self.signed_in()
        del self.rows[ADDRESS]

        self.assertEqual('signin', self.attempt(request))

    def test_a_database_failure_is_reported_without_detail(self):
        with mock.patch('webmail.password_change.mailbox_row',
                        side_effect=RuntimeError('db says: ' + OLD)):
            self.assertEqual('failed', self.attempt(self.signed_in()))
        with mock.patch('webmail.password_change._replace_stored',
                        side_effect=RuntimeError('db says: ' + NEW)):
            self.assertEqual('failed', self.attempt(self.signed_in()))

        self.assertUnchanged()
        self.assertTrue(self.log.call_args_list)
        self.assertNothingTypedIsLogged(OLD, NEW)

    def test_a_change_made_elsewhere_while_this_one_is_checked_wins(self):
        check = password_change.current_matches

        def checked_then_changed_in_the_panel(mailbox, typed, sign_in):
            right = check(mailbox, typed, sign_in)
            mailboxPassword.store(self.mailbox, 'set by the administrator')
            return right

        with mock.patch('webmail.password_change.current_matches',
                        side_effect=checked_then_changed_in_the_panel):
            outcome = self.attempt(self.signed_in())

        self.assertEqual('failed', outcome)
        self.assertIs(True, mailboxPassword.matches(self.mailbox.password, 'set by the administrator'))
        self.assertEqual(1, len(self.mailbox.writes))

    def test_a_mailbox_removed_while_this_one_is_checked_gets_no_password(self):
        check = password_change.current_matches

        def checked_then_removed(mailbox, typed, sign_in):
            right = check(mailbox, typed, sign_in)
            del self.rows[ADDRESS]
            return right

        with mock.patch('webmail.password_change.current_matches', side_effect=checked_then_removed):
            outcome = self.attempt(self.signed_in())

        self.assertEqual('failed', outcome)
        self.assertEqual([], self.mailbox.writes)


class StoredValueTests(PasswordChangeCase):
    """A stored value in the panel's form that is not worked out here (a cost
    or a variant the panel never writes): Dovecot judges the password."""

    COSTLY = '{CRYPT}$2b$31$' + 'x' * 53
    UNREADABLE = (COSTLY, '{CRYPT}$2x$12$' + 'x' * 53, '{CRYPT}$2b$not-a-hash',
                  '{CRYPT}$2b$12$tooshort', '{CRYPT}$2')

    def stored(self, value, body=None):
        self.rows[ADDRESS] = self.mailbox = Mailbox(stored=value)
        return self.signed_in(body)

    def test_a_hash_asking_for_far_more_work_than_the_panel_writes_is_not_run_here(self):
        with mock.patch('mailServer.mailboxPassword.bcrypt.checkpw') as run:
            outcome = self.attempt(self.stored(self.COSTLY))

        run.assert_not_called()
        self.dovecot.assert_called_once_with(ADDRESS, OLD)
        self.assertEqual(password_change.CHANGED, outcome)
        self.assertIs(True, mailboxPassword.matches(self.mailbox.password, NEW))

    def test_dovecots_answer_is_taken_whatever_the_value(self):
        # Dovecot is stood in for: this shows that its answer is what counts,
        # not that a real Dovecot accepts any of these (a damaged value it
        # refuses, and then nobody is signed in to that mailbox either).
        for value in self.UNREADABLE:
            self.dovecot = mock.Mock()

            self.assertEqual(password_change.CHANGED, self.attempt(self.stored(value)), value)

            self.dovecot.assert_called_once_with(ADDRESS, OLD)
            self.assertIs(True, mailboxPassword.matches(self.mailbox.password, NEW))
            self.assertIsNone(self.counted())

    def test_dovecot_refusing_it_is_a_wrong_password(self):
        self.dovecot = refuses()
        with mock.patch('mailServer.mailboxPassword.bcrypt.checkpw') as run:
            for value in self.UNREADABLE:
                cache.clear()
                self.assertEqual('wrong', self.attempt(self.stored(value)), value)
                self.assertEqual(value, self.mailbox.password)
                self.assertEqual([1, 1000.0], self.counted())
        run.assert_not_called()

    def test_such_a_value_does_not_lock_the_owner_out_with_the_right_password(self):
        # Before, every try answered "a problem on the server", was counted,
        # and the fifth locked the form for the wait.
        browser = self.stored(self.COSTLY)
        self.dovecot = mock.Mock(side_effect=OSError('connection refused'))

        for _ in range(LIMIT + 2):
            self.assertEqual('failed', self.attempt(self.again(browser)))
        self.assertIsNone(self.counted())

        self.dovecot = mock.Mock()
        self.assertEqual(password_change.CHANGED, self.attempt(self.again(browser)))

    def test_a_typed_password_no_hash_can_hold_is_simply_wrong(self):
        request = self.signed_in(form(current='old\x00password 1'))

        self.assertEqual('wrong', self.attempt(request))
        self.assertUnchanged()
        self.dovecot.assert_not_called()


class OwnMailboxOnlyTests(PasswordChangeCase):

    def test_an_address_in_the_request_does_not_choose_the_mailbox(self):
        body = form(email=OTHER, account=OTHER, mailbox=OTHER, webmail_email=OTHER, user=OTHER)

        self.assertEqual(password_change.CHANGED, self.attempt(self.signed_in(body)))

        self.assertEqual([ADDRESS], self.rows_read)
        self.assertIs(True, mailboxPassword.matches(self.mailbox.password, NEW))
        self.assertUnchanged(self.other, OTHERS)

    def test_the_page_names_the_mailbox_it_shows(self):
        # As the page sends it; capitals are the same mailbox.
        body = form(fromAccount=ADDRESS.upper())

        self.assertEqual(password_change.CHANGED, self.attempt(self.signed_in(body)))

        self.assertIs(True, mailboxPassword.matches(self.mailbox.password, NEW))

    def test_a_page_showing_another_mailbox_changes_nothing(self):
        # A page left open from another sign-in of this browser: with the right
        # password of either mailbox, and with a guess.
        for named in (OTHER, [ADDRESS], {'is': ADDRESS}, 7):
            for current in (OLD, OTHERS, 'a guess'):
                body = form(current=current, fromAccount=named)

                self.assertEqual('signin', self.attempt(self.signed_in(body)), (named, current))

        self.assertEqual([], self.rows_read)
        self.assertIsNone(self.counted())
        self.assertIsNone(self.counted(OTHER))
        self.dovecot.assert_not_called()
        self.assertUnchanged()
        self.assertUnchanged(self.other, OTHERS)

    def test_knowing_another_mailboxes_password_does_not_help(self):
        body = form(current=OTHERS, email=OTHER)

        self.assertEqual('wrong', self.attempt(self.signed_in(body)))

        self.assertUnchanged()
        self.assertUnchanged(self.other, OTHERS)

    def test_a_panel_session_cannot_change_a_mailbox_password_here(self):
        # A panel user reading a mailbox through the panel (no mailbox sign-in).
        request = self.signed_in(form(fromAccount=ADDRESS))
        del request.session['webmail_standalone']
        request.session['userID'] = 1

        self.assertEqual('signin', self.attempt(request))
        self.assertUnchanged()
        self.assertEqual([], self.rows_read)

    def test_a_session_that_cannot_open_the_mailbox_is_refused(self):
        without_key = self.signed_in()
        del without_key.COOKIES[mailbox_secret.COOKIE_NAME]
        without_address = self.signed_in()
        del without_address.session['webmail_email']
        anonymous = posted()
        anonymous.session = SessionStore()
        anonymous.session.save()

        for request in (without_key, without_address, anonymous):
            self.assertEqual('signin', self.attempt(request))
        self.assertUnchanged()
        self.assertEqual([], self.rows_read)

    def test_a_session_from_before_the_password_was_changed_is_refused(self):
        request = self.signed_in()
        mailboxPassword.store(self.mailbox, 'set by the administrator')
        request._body = json.dumps(form(current='set by the administrator')).encode()

        self.assertEqual('signin', self.attempt(request))
        self.assertEqual([], self.rows_read)
        self.assertIsNone(self.counted())

    def test_a_sign_in_name_that_is_no_mailbox_has_no_form(self):
        # A name Dovecot accepts from somewhere else than the panel's mailboxes.
        request = self.signed_in(address='postmaster', password='its password')

        self.assertNotIn(mailbox_secret.STORED_KEY, request.session)
        self.assertTrue(mailbox_secret.still_current(request))
        self.assertEqual('signin', self.attempt(request))


class PanelLoginInTheSameBrowserTests(PasswordChangeCase):
    """One browser signed in to the panel and, with its password, to a mailbox:
    the panel user manages other mailboxes too."""

    def setUp(self):
        super().setUp()
        patcher = mock.patch.object(
            WebmailManager, '_get_managed_accounts', return_value=[ADDRESS, OTHER])
        patcher.start()
        self.addCleanup(patcher.stop)

    def both(self, body=None):
        request = self.signed_in(body)
        request.session['userID'] = 1
        request.session.save()
        request.session.modified = False
        return request

    def test_its_own_mailbox_can_be_changed(self):
        self.assertEqual(password_change.CHANGED, self.attempt(self.both()))
        self.assertIs(True, mailboxPassword.matches(self.mailbox.password, NEW))

    def test_a_call_naming_another_mailbox_is_refused(self):
        # Also one the panel user manages: the mailbox sign-in is its own
        # mailbox and no other.
        request = self.both({'fromAccount': OTHER, 'folder': 'INBOX'})

        with self.assertRaises(NotThisSessionsMailbox):
            WebmailManager(request)._get_email()
        with mock.patch('webmail.webmailManager.IMAPClient') as opened:
            answer = json.loads(WebmailManager(request).apiListFolders().content)

        self.assertEqual({'status': 0, 'error_message': NEED_SESSION}, answer)
        opened.assert_not_called()
        self.assertEqual(ADDRESS, request.session['webmail_email'])
        self.assertFalse(request.session.modified)

    def test_a_call_naming_its_own_mailbox_is_taken(self):
        for named in (ADDRESS, ADDRESS.upper()):
            request = self.both({'fromAccount': named, 'folder': 'INBOX'})

            self.assertEqual(ADDRESS, WebmailManager(request)._get_email(), named)
            self.assertFalse(request.session.modified)

    def test_the_mailbox_cannot_be_switched(self):
        request = self.both({'email': OTHER})

        answer = json.loads(WebmailManager(request).apiSwitchAccount().content)

        self.assertEqual(0, answer['status'])
        self.assertEqual(ADDRESS, request.session['webmail_email'])

    def test_sending_cannot_switch_it_either(self):
        request = RequestFactory().post(
            '/webmail/api/sendMessage',
            data={'fromAccount': OTHER, 'to': 'someone@example.net', 'subject': 's', 'body': 'b'})
        earlier = self.both()
        request.session = earlier.session
        request.COOKIES[mailbox_secret.COOKIE_NAME] = earlier.COOKIES[mailbox_secret.COOKIE_NAME]

        manager = WebmailManager(request)
        with mock.patch.object(manager, '_get_smtp') as smtp:
            answer = json.loads(manager.apiSendMessage().content)

        self.assertEqual({'status': 0, 'error_message': NEED_SESSION}, answer)
        smtp.assert_not_called()
        self.assertEqual(ADDRESS, request.session['webmail_email'])

    def test_sending_as_itself_goes_on(self):
        request = RequestFactory().post('/webmail/api/sendMessage', data={'fromAccount': ADDRESS})
        earlier = self.both()
        request.session = earlier.session
        request.COOKIES[mailbox_secret.COOKIE_NAME] = earlier.COOKIES[mailbox_secret.COOKIE_NAME]

        answer = json.loads(WebmailManager(request).apiSendMessage().content)

        self.assertEqual('At least one recipient is required.', answer['error_message'])
        self.assertEqual(ADDRESS, request.session['webmail_email'])

    def test_a_form_naming_another_mailbox_is_refused(self):
        # The attachment download is a form, not JSON.
        request = RequestFactory().post(
            '/webmail/api/getAttachment', data='fromAccount=other%40example.com&folder=INBOX&uid=1',
            content_type='application/x-www-form-urlencoded')
        earlier = self.both()
        request.session = earlier.session
        request.COOKIES[mailbox_secret.COOKIE_NAME] = earlier.COOKIES[mailbox_secret.COOKIE_NAME]

        with mock.patch('webmail.webmailManager.IMAPClient') as opened:
            answer = json.loads(WebmailManager(request).apiGetAttachment().content)

        self.assertEqual({'status': 0, 'error_message': NEED_SESSION}, answer)
        opened.assert_not_called()

    def test_nothing_is_read_or_written_for_a_page_showing_another_mailbox(self):
        # Contacts, rules and settings are kept per mailbox in the panel's database.
        names = ('Contact', 'ContactGroup', 'SieveRule', 'WebmailSettings')
        for view in (views.apiListContacts, views.apiCreateContact, views.apiUpdateContact,
                     views.apiDeleteContact, views.apiSearchContacts,
                     views.apiListContactGroups, views.apiCreateContactGroup,
                     views.apiDeleteContactGroup, views.apiListRules, views.apiCreateRule,
                     views.apiUpdateRule, views.apiDeleteRule, views.apiActivateRules,
                     views.apiGetSettings, views.apiSaveSettings):
            request = self.both({'fromAccount': OTHER, 'id': 1, 'name': 'n', 'query': 'someone'})
            with contextlib.ExitStack() as stack:
                models = [stack.enter_context(mock.patch('webmail.webmailManager.' + name))
                          for name in names]
                sieve = stack.enter_context(mock.patch.object(WebmailManager, '_sync_sieve_rules'))
                answer = json.loads(view(request).content)

            self.assertEqual({'status': 0, 'error_message': NEED_SESSION}, answer, view.__name__)
            self.assertEqual([[]] * len(models), [model.mock_calls for model in models], view.__name__)
            sieve.assert_not_called()

    def test_a_session_pointed_at_another_mailbox_cannot_guess_its_password(self):
        # What a release before this one let the panel login do to the session.
        for guess in ('a guess', OTHERS):
            request = self.both(form(current=guess))
            request.session['webmail_email'] = OTHER

            self.assertEqual('signin', self.attempt(request), guess)

        self.assertEqual([], self.rows_read)
        self.assertIsNone(self.counted(OTHER))
        self.assertUnchanged(self.other, OTHERS)
        self.assertUnchanged()

    def test_the_change_goes_through_the_whole_address_too(self):
        refused = self.both(form(email=OTHER, fromAccount=OTHER))
        request = self.both(form(email=OTHER, fromAccount=ADDRESS))

        first = json.loads(WebmailManager(refused).apiChangePassword().content)
        self.assertEqual('signin', first['code'])
        self.assertUnchanged()
        answer = json.loads(WebmailManager(request).apiChangePassword().content)

        self.assertEqual('changed', answer['code'])
        self.assertIs(True, mailboxPassword.matches(self.mailbox.password, NEW))
        self.assertUnchanged(self.other, OTHERS)


class PanelLoginNamesAMailboxTests(PasswordChangeCase):
    """A panel login without a mailbox sign-in, whose page names the mailbox
    each call is for."""

    STRANGER = 'stranger@example.com'

    def setUp(self):
        super().setUp()
        patcher = mock.patch.object(
            WebmailManager, '_get_managed_accounts', return_value=[ADDRESS, OTHER])
        self.managed = patcher.start()
        self.addCleanup(patcher.stop)

    def panel(self, request):
        request.session = SessionStore()
        request.session['userID'] = 1
        request.session['webmail_email'] = ADDRESS
        request.session.save()
        request.session.modified = False
        return request

    def call(self, body):
        return self.panel(posted(body, '/webmail/api/listFolders'))

    def test_a_mailbox_it_manages_is_taken(self):
        request = self.call({'fromAccount': OTHER})

        self.assertEqual(OTHER, WebmailManager(request)._get_email())
        self.assertEqual(OTHER, request.session['webmail_email'])

    def test_without_a_name_the_one_picked_before_stays(self):
        request = self.call({'folder': 'INBOX'})

        self.assertEqual(ADDRESS, WebmailManager(request)._get_email())
        self.assertFalse(request.session.modified)

    def test_a_mailbox_it_does_not_manage_is_not_answered_for_another_one(self):
        # A page left open from a mailbox sign-in that has ended still names
        # that mailbox.
        for named in (self.STRANGER, [OTHER], {'$ne': ''}, 7):
            request = self.call({'fromAccount': named})

            with self.assertRaises(NotThisSessionsMailbox):
                WebmailManager(request)._get_email()
            self.assertEqual(ADDRESS, request.session['webmail_email'])
            self.assertFalse(request.session.modified)

        with mock.patch('webmail.webmailManager.IMAPClient') as opened:
            answer = json.loads(WebmailManager(self.call({'fromAccount': self.STRANGER}))
                                .apiListFolders().content)
        # What the panel answers a call without a session: the page then asks
        # for the sign-in.
        self.assertEqual({'status': 0, 'error_message': NEED_SESSION}, answer)
        opened.assert_not_called()

    def test_when_what_it_manages_cannot_be_read_nothing_is_answered(self):
        self.managed.side_effect = RuntimeError('database gone')

        for body in ({'fromAccount': OTHER}, {'folder': 'INBOX'}):
            with self.assertRaises(NotThisSessionsMailbox):
                WebmailManager(self.call(body))._get_email()

    def left_behind(self, request):
        """The session still holds the mailbox another panel login of this
        browser was reading before this one (or one this user managed once)."""
        request.session['webmail_email'] = self.STRANGER
        request.session.save()
        request.session.modified = False
        return request

    def test_without_a_name_a_mailbox_it_does_not_manage_is_not_read(self):
        request = self.left_behind(self.call({'folder': 'INBOX'}))

        with mock.patch('webmail.webmailManager.IMAPClient') as opened:
            answer = json.loads(WebmailManager(request).apiListFolders().content)

        self.assertEqual({'status': 0, 'error_message': NEED_SESSION}, answer)
        opened.assert_not_called()
        # Nor by the next call: it is out of the session.
        self.assertNotIn('webmail_email', request.session)
        self.assertIsNone(WebmailManager(self.call_again(request, {}))._get_email())

    def call_again(self, earlier, body):
        request = posted(body, '/webmail/api/listFolders')
        request.session = earlier.session
        return request

    def test_nothing_is_kept_or_sent_for_it_either(self):
        for view in (views.apiSaveDraft, views.apiGetSettings, views.apiListContacts,
                     views.apiListRules, views.apiGetAttachment):
            request = self.left_behind(self.call({'folder': 'INBOX', 'uid': '7', 'partId': '0'}))
            with mock.patch('webmail.webmailManager.IMAPClient') as opened, \
                    mock.patch('webmail.webmailManager.Contact') as contacts, \
                    mock.patch('webmail.webmailManager.SieveRule') as rules, \
                    mock.patch('webmail.webmailManager.WebmailSettings') as kept:
                answer = json.loads(view(request).content)

            self.assertEqual({'status': 0, 'error_message': NEED_SESSION}, answer, view.__name__)
            opened.assert_not_called()
            self.assertEqual([[], [], []], [m.mock_calls for m in (contacts, rules, kept)],
                             view.__name__)

        request = self.left_behind(self.panel(RequestFactory().post(
            '/webmail/api/sendMessage',
            data={'to': 'someone@example.net', 'subject': 's', 'body': 'b'})))
        manager = WebmailManager(request)
        with mock.patch.object(manager, '_get_smtp') as smtp:
            answer = json.loads(manager.apiSendMessage().content)

        self.assertEqual({'status': 0, 'error_message': NEED_SESSION}, answer)
        smtp.assert_not_called()

    def test_signing_on_replaces_a_mailbox_left_behind(self):
        request = self.left_behind(self.call({}))

        answer = json.loads(WebmailManager(request).apiSSO().content)

        self.assertEqual({'status': 1, 'email': ADDRESS, 'accounts': [ADDRESS, OTHER]}, answer)
        self.assertEqual(ADDRESS, request.session['webmail_email'])

    def test_signing_on_with_no_mailbox_to_manage_forgets_it(self):
        self.managed.return_value = []
        request = self.left_behind(self.call({}))

        answer = json.loads(WebmailManager(request).apiSSO().content)

        self.assertEqual(0, answer['status'])
        self.assertNotIn('webmail_email', request.session)

    def page_shown(self, request):
        """What the panel's webmail page is rendered with."""
        with mock.patch('plogical.httpProc.httpProc') as proc:
            WebmailManager(request).loadWebmail()
        return proc.call_args[0][2]

    def test_the_page_does_not_open_on_a_mailbox_left_behind(self):
        request = self.left_behind(self.panel(RequestFactory().get('/webmail/')))

        shown = self.page_shown(request)

        # Two to choose from: none is picked for the page (its sign-on then
        # takes the first).
        self.assertEqual({'accounts': json.dumps([ADDRESS, OTHER]), 'show_picker': True}, shown)
        self.assertNotIn('webmail_email', request.session)

    def test_the_page_is_for_the_sessions_mailbox_whatever_the_request_names(self):
        for named in (self.STRANGER, OTHER):
            request = self.panel(posted({'fromAccount': named}, '/webmail/'))

            shown = self.page_shown(request)

            self.assertEqual(ADDRESS, shown['email'], named)
            self.assertEqual(ADDRESS, request.session['webmail_email'])
            self.assertFalse(request.session.modified)

    def test_an_image_is_fetched_without_reading_what_it_manages(self):
        # A message can hold many images: none of them costs that lookup.
        request = self.panel(RequestFactory().get('/webmail/api/proxyImage', {'url': 'eA=='}))

        with mock.patch('webmail.webmailManager.image_proxy.fetch_image',
                        return_value=(b'the image', 'image/png')) as fetched:
            response = WebmailManager(request).apiProxyImage()

        fetched.assert_called_once_with('x')
        self.assertEqual(b'the image', response.content)
        self.managed.assert_not_called()

    def test_a_message_is_not_sent_from_another_mailbox_in_its_place(self):
        request = self.panel(RequestFactory().post(
            '/webmail/api/sendMessage',
            data={'fromAccount': self.STRANGER, 'to': 'someone@example.net', 'subject': 's', 'body': 'b'}))
        manager = WebmailManager(request)

        with mock.patch.object(manager, '_get_smtp') as smtp:
            answer = json.loads(manager.apiSendMessage().content)

        self.assertEqual({'status': 0, 'error_message': NEED_SESSION}, answer)
        smtp.assert_not_called()
        self.assertEqual(ADDRESS, request.session['webmail_email'])


class WrongAttemptLimitTests(PasswordChangeCase):

    def setUp(self):
        super().setUp()
        self.browser = self.signed_in()

    def wrong(self, now=1000.0, browser=None):
        return self.attempt(
            self.again(browser or self.browser, form(current='a wrong guess')), now=now)

    def right(self, now=1000.0, browser=None):
        return self.attempt(self.again(browser or self.browser), now=now)

    def test_repeated_wrong_current_passwords_lock_the_form(self):
        outcomes = [self.wrong() for _ in range(LIMIT)]

        self.assertEqual(['wrong'] * (LIMIT - 1) + ['locked'], outcomes)
        # Locked means locked: the right password is not looked at either.
        self.assertEqual('locked', self.right(now=1001.0))
        self.assertUnchanged()

    def test_the_lock_ends_when_the_wait_is_over(self):
        for _ in range(LIMIT):
            self.wrong()

        self.assertEqual('locked', self.right(now=1000.0 + WINDOW - 1))
        self.assertEqual(password_change.CHANGED, self.right(now=1000.0 + WINDOW))

    def test_the_wait_starts_at_the_attempt_that_reaches_the_limit(self):
        for number in range(LIMIT):
            self.wrong(now=1000.0 + 100 * number)
        reached = 1000.0 + 100 * (LIMIT - 1)

        self.assertEqual([LIMIT, reached], self.counted())
        self.assertEqual('locked', self.right(now=reached + WINDOW - 1))
        self.assertEqual(password_change.CHANGED, self.right(now=reached + WINDOW))

    def test_a_count_below_the_limit_runs_out(self):
        for _ in range(LIMIT - 1):
            self.wrong()

        self.assertEqual('wrong', self.wrong(now=1000.0 + WINDOW))
        self.assertEqual([1, 1000.0 + WINDOW], self.counted())

    def test_a_right_password_clears_the_count(self):
        for _ in range(LIMIT - 1):
            self.wrong()
        self.assertEqual([LIMIT - 1, 1000.0], self.counted())

        self.assertEqual(password_change.CHANGED, self.right())

        self.assertIsNone(self.counted())

    def test_refusals_that_never_look_at_the_password_are_not_counted(self):
        for body in (form(again='different-new-1'), form(new='tiny'), {}):
            self.attempt(self.again(self.browser, body))

        self.assertIsNone(self.counted())

    def test_the_attempt_is_counted_before_the_password_is_looked_at(self):
        seen = []
        with mock.patch('webmail.password_change.current_matches',
                        side_effect=lambda *args: seen.append(self.counted()) or False):
            self.wrong()

        self.assertEqual([[1, 1000.0]], seen)

    def test_the_count_is_not_in_the_browsers_session(self):
        for _ in range(LIMIT + 1):
            request = self.again(self.browser, form(current='a wrong guess'))
            self.attempt(request)
            self.assertFalse(request.session.modified)
            self.assertNotIn(password_change.ATTEMPTS_KEY, request.session)

    def test_a_slow_request_of_the_same_browser_cannot_put_an_old_count_back(self):
        # It read the session before the guesses and writes all of it back
        # after them (a refused panel sign-in does that).
        slow = self.again(self.browser)
        slow.session['twofa'] = 0

        for _ in range(LIMIT):
            self.wrong()
        slow.session.save()

        self.assertEqual('locked', self.right())
        self.assertEqual(LIMIT, self.counted()[0])

    def test_signing_in_again_does_not_start_a_new_count(self):
        for _ in range(LIMIT):
            self.wrong()

        elsewhere = self.signed_in()

        self.assertEqual('locked', self.right(browser=elsewhere))
        self.assertEqual('locked', self.wrong(browser=elsewhere))
        self.assertUnchanged()

    def test_each_mailbox_has_its_own_count(self):
        for _ in range(LIMIT):
            self.wrong()
        neighbour = self.signed_in(address=OTHER, password=OTHERS)

        outcome = self.attempt(self.again(neighbour, form(current=OTHERS)))

        self.assertEqual(password_change.CHANGED, outcome)
        self.assertIsNone(self.counted(OTHER))
        self.assertEqual(LIMIT, self.counted()[0])

    def test_capitals_in_the_address_do_not_make_another_count(self):
        self.wrong()

        self.assertEqual([1, 1000.0], self.counted('User@Example.COM'))

    def test_a_value_that_is_no_count_does_not_break_the_form(self):
        for value in ('many', [1], [1, 2, 3], {'count': 9}, [-4, 1000.0], ['x', 'y'], 7):
            password_change._keep_count(ADDRESS, value)
            self.assertEqual('wrong', self.wrong(), value)
            self.assertEqual([1, 1000.0], self.counted())

    def test_a_lock_stamped_later_than_this_requests_clock_holds(self):
        # A request that read its clock a moment earlier than the one that
        # reached the limit, or a server clock that was set back.
        for stamp in (1000.5, 1000.0 + WINDOW, 9999999999.0):
            password_change._keep_count(ADDRESS, [LIMIT, stamp])

            self.assertEqual('locked', self.wrong(now=1000.0), stamp)
            self.assertEqual('locked', self.right(now=1000.0), stamp)
            self.assertEqual([LIMIT, stamp], self.counted())
        self.assertUnchanged()

    def test_a_lock_stamped_later_still_holds_when_only_the_count_reads_it(self):
        # The look at the count before the form is read is not what holds it.
        password_change._keep_count(ADDRESS, [LIMIT, 1000.5])

        self.assertIsNone(password_change._count_attempt(ADDRESS, lambda: 1000.0))
        self.assertEqual([LIMIT, 1000.5], self.counted())

    def test_a_count_stamped_later_than_this_requests_clock_stands(self):
        password_change._keep_count(ADDRESS, [LIMIT - 2, 1000.5])

        self.assertEqual('wrong', self.wrong(now=1000.0))
        self.assertEqual([LIMIT - 1, 1000.0], self.counted())
        self.assertEqual('locked', self.wrong(now=1000.0))
        self.assertEqual('locked', self.right(now=1000.0))

    def test_a_later_stamp_does_not_keep_a_count_for_ever(self):
        password_change._keep_count(ADDRESS, [LIMIT, 2000.0])

        self.assertEqual('locked', self.right(now=2000.0 + WINDOW - 1))
        self.assertEqual(password_change.CHANGED, self.right(now=2000.0 + WINDOW))

    def test_the_count_is_stamped_with_a_clock_read_while_the_mailbox_is_held(self):
        # The hold is stood in for; the row lock itself is a check on real servers.
        held = []
        readings = []

        @contextlib.contextmanager
        def lock(address):
            held.append(address)
            try:
                yield
            finally:
                held.pop()

        def clock():
            readings.append((1000.0 + len(readings), list(held)))
            return readings[-1][0]

        with mock.patch('webmail.password_change.one_at_a_time', lock):
            counts = [password_change._count_attempt(ADDRESS, clock) for _ in range(LIMIT + 1)]
        counts = [counted and counted[0] for counted in counts]

        self.assertEqual(list(range(1, LIMIT + 1)) + [None], counts)
        self.assertEqual([[ADDRESS]] * (LIMIT + 1), [mailboxes for _, mailboxes in readings])
        self.assertEqual([LIMIT, 1000.0 + LIMIT - 1], self.counted())

    def test_an_attempt_hands_the_count_a_clock_not_a_reading(self):
        with mock.patch('webmail.password_change._count_attempt', return_value=None) as counting:
            self.assertEqual('locked', self.wrong())

        (address, clock), _ = counting.call_args
        self.assertEqual(ADDRESS, address)
        self.assertEqual(1000.0, clock())

    def test_requests_that_took_their_session_before_any_guess_share_one_count(self):
        # Every request took its copy of the session before any guess was
        # judged; here they are judged one after the other.  Guesses that are
        # really sent side by side are a check on real servers.
        guesses = [self.again(self.browser, form(current='guess %d' % number))
                   for number in range(LIMIT + 3)]
        right = self.again(self.browser)

        outcomes = [self.attempt(request) for request in guesses]

        self.assertEqual(['wrong'] * (LIMIT - 1) + ['locked'] * 4, outcomes)
        self.assertEqual('locked', self.attempt(right))
        self.assertUnchanged()
        self.assertEqual(LIMIT, self.counted()[0])

    def test_the_count_is_read_and_written_in_one_hold_and_judged_after_it(self):
        # The hold is stood in for; the row lock itself is a check on real servers.
        held = []

        @contextlib.contextmanager
        def lock(address):
            held.append(address)
            try:
                yield
            finally:
                held.append('released')

        keep = password_change._keep_count

        def kept_under_the_lock(address, value):
            self.assertEqual([ADDRESS], held)
            return keep(address, value)

        with mock.patch('webmail.password_change.one_at_a_time', lock), \
                mock.patch('webmail.password_change._keep_count', side_effect=kept_under_the_lock), \
                mock.patch('webmail.password_change.current_matches',
                           side_effect=lambda *args: self.assertEqual([ADDRESS, 'released'], held)):
            self.wrong()

        self.assertEqual([ADDRESS, 'released'], held)

    def test_when_the_attempt_cannot_be_counted_nothing_is_judged(self):
        @contextlib.contextmanager
        def no_database(address):
            raise RuntimeError('database gone')
            yield

        for broken in (
            mock.patch('webmail.password_change.one_at_a_time', no_database),
            mock.patch('webmail.password_change._keep_count', side_effect=UpdateError()),
            mock.patch('webmail.password_change._counted', side_effect=RuntimeError('store gone')),
        ):
            with broken, mock.patch('webmail.password_change.current_matches') as judged:
                outcome = self.right()

            self.assertEqual('failed', outcome)
            judged.assert_not_called()
        self.assertUnchanged()

    def test_a_count_is_written_again_after_its_entry_is_gone(self):
        # The store no longer has the entry of an earlier wait.  (A database
        # keeps a row whose time is up; that is a check on real servers.)
        for _ in range(LIMIT):
            self.wrong()
        password_change._attempts_record(ADDRESS).delete()

        self.assertEqual('wrong', self.wrong(now=5000.0))
        self.assertEqual([1, 5000.0], self.counted())

    def test_a_try_that_could_not_be_judged_is_taken_back(self):
        for _ in range(2):
            self.wrong()
        with mock.patch('webmail.password_change.current_matches',
                        side_effect=RuntimeError('mail server gone')):
            for _ in range(LIMIT + 1):
                self.assertEqual('failed', self.right(now=1200.0))

        self.assertEqual([2, 1000.0], self.counted())
        self.assertEqual(password_change.CHANGED, self.right(now=1200.0))

    def test_taking_one_back_puts_the_count_back_as_it_was(self):
        for _ in range(LIMIT - 1):
            self.wrong()
        with mock.patch('webmail.password_change.current_matches',
                        side_effect=RuntimeError('mail server gone')):
            # Counted as the one that reaches the limit, then taken back.
            self.assertEqual('failed', self.right(now=1100.0))

        # The guesses that were judged keep their count and their window.
        self.assertEqual([LIMIT - 1, 1000.0], self.counted())
        self.assertEqual('locked', self.wrong(now=1100.0))
        self.assertEqual('locked', self.right(now=1100.0))

    def test_a_try_is_not_taken_back_once_another_was_counted_after_it(self):
        self.wrong()

        def another_is_counted_meanwhile(*args):
            password_change._count_attempt(ADDRESS, lambda: 1100.0)
            raise RuntimeError('mail server gone')

        with mock.patch('webmail.password_change.current_matches',
                        side_effect=another_is_counted_meanwhile):
            self.assertEqual('failed', self.right(now=1100.0))

        self.assertEqual([3, 1000.0], self.counted())

    def test_a_try_is_not_taken_back_from_a_count_begun_after_it(self):
        # While it waited for the mail server the count was cleared (the right
        # password, or the wait over) and somebody else's guess was counted.
        self.wrong()

        def cleared_and_begun_again(*args):
            password_change._keep_count(ADDRESS, None)
            password_change._count_attempt(ADDRESS, lambda: 1150.0)
            raise RuntimeError('mail server gone')

        with mock.patch('webmail.password_change.current_matches',
                        side_effect=cleared_and_begun_again):
            self.assertEqual('failed', self.right(now=1100.0))

        self.assertEqual([1, 1150.0], self.counted())

    def test_a_current_password_nobody_could_have_typed_is_not_looked_at(self):
        endless = 'x' * (password_change.LONGEST_TYPED + 1)
        with mock.patch('webmail.password_change.current_matches') as judged:
            outcome = self.attempt(self.again(self.browser, form(current=endless)))

        self.assertEqual('wrong', outcome)
        judged.assert_not_called()
        self.assertEqual([], self.rows_read)
        self.assertIsNone(self.counted())
        # The longest one that is looked at.
        longest = 'x' * password_change.LONGEST_TYPED
        self.assertEqual('wrong', self.attempt(self.again(self.browser, form(current=longest))))
        self.assertEqual([1, 1000.0], self.counted())

    def test_when_it_cannot_be_taken_back_the_answer_is_the_same(self):
        with mock.patch('webmail.password_change.current_matches',
                        side_effect=RuntimeError('mail server gone')), \
                mock.patch('webmail.password_change._uncount_attempt',
                           side_effect=RuntimeError('database gone')):
            self.assertEqual('failed', self.right())

        self.assertEqual([1, 1000.0], self.counted())
        self.assertUnchanged()

    def test_every_wrong_guess_is_logged_with_its_number_and_no_password(self):
        for _ in range(LIMIT):
            self.wrong()

        logged = [str(call) for call in self.log.call_args_list]
        for number in range(1, LIMIT):
            self.assertEqual(1, sum('wrong current password (%d of %d' % (number, LIMIT) in line
                                    for line in logged), number)
        self.assertEqual(1, sum('locked for' in line for line in logged))
        self.assertTrue(all(ADDRESS in line for line in logged))
        self.assertNothingTypedIsLogged('a wrong guess', OLD, NEW)


class ImportedPasswordTests(PasswordChangeCase):
    """A stored form another system wrote: only Dovecot can judge it."""

    IMPORTED = '{CRYPT}$6$saltsalt$' + 'h' * 86

    def setUp(self):
        super().setUp()
        self.rows[ADDRESS] = self.mailbox = Mailbox(stored=self.IMPORTED)

    def test_dovecot_accepting_the_current_password_allows_the_change(self):
        self.assertEqual(password_change.CHANGED, self.attempt(self.signed_in()))

        self.dovecot.assert_called_once_with(ADDRESS, OLD)
        self.dovecot.return_value.close.assert_called_once_with()
        self.assertIs(True, mailboxPassword.matches(self.mailbox.password, NEW))

    def test_dovecot_refusing_it_changes_nothing(self):
        self.dovecot = refuses()

        self.assertEqual('wrong', self.attempt(self.signed_in(form(current='a wrong guess'))))

        self.assertEqual(self.IMPORTED, self.mailbox.password)
        self.assertEqual([], self.mailbox.writes)

    def test_dovecot_not_answering_is_not_a_wrong_password(self):
        for trouble in (OSError('connection refused'), imaplib.IMAP4.abort('gone'), RuntimeError()):
            self.dovecot = mock.Mock(side_effect=trouble)

            self.assertEqual('failed', self.attempt(self.signed_in()), trouble)
            self.assertIsNone(self.counted(), trouble)

        self.assertEqual(self.IMPORTED, self.mailbox.password)
        self.assertNothingTypedIsLogged(OLD, NEW)

    def test_while_dovecot_does_not_answer_the_right_password_never_locks(self):
        browser = self.signed_in()
        self.dovecot = mock.Mock(side_effect=OSError('connection refused'))
        for _ in range(LIMIT + 2):
            self.assertEqual('failed', self.attempt(self.again(browser)))

        self.dovecot = mock.Mock()
        self.assertEqual(password_change.CHANGED, self.attempt(self.again(browser)))

    def test_only_keyboard_characters_are_handed_to_dovecot(self):
        for typed in ('old\r\nA1 LOGOUT', 'old\x00password', 'pässwörd-old', 'tab\there'):
            request = self.signed_in(form(current=typed))

            self.assertEqual('wrong', self.attempt(request), repr(typed))

        self.dovecot.assert_not_called()
        self.assertEqual(self.IMPORTED, self.mailbox.password)


class NothingTypedIsKeptTests(PasswordChangeCase):

    def test_no_password_reaches_the_log(self):
        browser = self.signed_in()
        for _ in range(LIMIT):
            self.attempt(self.again(browser, form(current='a wrong guess')))
        self.attempt(self.signed_in(address=OTHER, password=OTHERS,
                                    body=form(current=OTHERS)))

        self.assertTrue(self.log.call_args_list)
        self.assertNothingTypedIsLogged('a wrong guess', OLD, OTHERS, NEW)
        self.assertIn(OTHER, str(self.log.call_args_list[-1]))

    def test_no_password_stays_in_the_session_in_the_clear(self):
        request = self.signed_in()
        self.attempt(request)

        request.session.save()
        for held in (dict(request.session.items()), SessionStore(request.session.session_key).load()):
            stored = json.dumps(held)
            self.assertIn(mailbox_secret.SESSION_KEY, stored)
            self.assertNotIn(OLD, stored)
            self.assertNotIn(NEW, stored)
            self.assertNotIn(self.mailbox.password, stored)

    def test_the_count_holds_no_password_and_no_address(self):
        self.attempt(self.signed_in(form(current='a wrong guess')))

        record = password_change._attempts_record(ADDRESS)
        self.assertEqual([1, 1000.0], record.get(password_change.ATTEMPTS_KEY))
        self.assertNotIn('user', record.session_key)
        self.assertNotIn('a wrong guess', json.dumps(record.load()))


class AnswerTests(PasswordChangeCase):
    """What the browser gets back, and what its session can do afterwards."""

    def answer(self, request):
        response = WebmailManager(request).apiChangePassword()
        return response, json.loads(response.content)

    def test_success_keeps_this_browser_signed_in_with_the_new_password(self):
        request = self.signed_in()
        old_key = request.COOKIES[mailbox_secret.COOKIE_NAME]

        response, data = self.answer(request)

        self.assertEqual({'status': 1, 'code': 'changed', 'error_message': 'None',
                          'message': password_change.MESSAGES['changed']}, data)
        self.assertEqual(NEW, mailbox_secret.password(request))
        self.assertTrue(mailbox_secret.tied(request))
        new_key = response.cookies[mailbox_secret.COOKIE_NAME]
        self.assertNotEqual(old_key, new_key.value)
        self.assertTrue(new_key['httponly'])
        self.assertTrue(new_key['secure'])
        self.assertEqual(mailbox_secret.COOKIE_PATH, new_key['path'])
        # What the next request of this browser finds in the store.
        later = self.again(request)
        later.COOKIES[mailbox_secret.COOKIE_NAME] = new_key.value
        self.assertEqual(NEW, mailbox_secret.password(later))
        self.assertTrue(mailbox_secret.tied(later))
        # A copy of this browser's old cookies opens nothing any more.
        later.COOKIES[mailbox_secret.COOKIE_NAME] = old_key
        self.assertFalse(mailbox_secret.present(later))

    def test_refusal_leaves_the_session_as_it_was(self):
        request = self.signed_in(form(current='a wrong guess'))

        response, data = self.answer(request)

        self.assertEqual({'status': 0, 'code': 'wrong',
                          'error_message': password_change.MESSAGES['wrong']}, data)
        self.assertNotIn(mailbox_secret.COOKIE_NAME, response.cookies)
        self.assertEqual(OLD, mailbox_secret.password(request))
        self.assertFalse(request.session.modified)

    def test_a_change_whose_session_cannot_be_kept_says_so(self):
        # Signed out in another tab while the change was on its way.
        request = self.signed_in()
        SessionStore(request.session.session_key).delete()

        response, data = self.answer(request)

        self.assertEqual({'status': 1, 'code': 'relogin', 'error_message': 'None',
                          'message': password_change.MESSAGES['relogin']}, data)
        self.assertIs(True, mailboxPassword.matches(self.mailbox.password, NEW))
        self.assertNotIn(mailbox_secret.COOKIE_NAME, response.cookies)
        # Nothing is left for the end of the request to write (it would fail again).
        self.assertFalse(request.session.modified)
        self.assertNothingTypedIsLogged(OLD, NEW)

    def test_no_answer_repeats_a_password(self):
        bodies = [form(), form(current='a wrong guess'), form(again='different-new-1'),
                  form(new='tiny'), form(new=OLD), form(new='pässwörd-12345')]
        for body in bodies:
            self.rows[ADDRESS] = self.mailbox = Mailbox()
            response, _ = self.answer(self.signed_in(body))
            text = response.content.decode() + str(response.cookies)
            for typed in set(body.values()):
                self.assertNotIn(typed, text)
                self.assertNotIn(json.dumps(typed)[1:-1], text)

    def test_an_unexpected_error_is_answered_without_detail(self):
        request = self.signed_in()
        with mock.patch('webmail.webmailManager.password_change.attempt',
                        side_effect=RuntimeError('boom ' + NEW)):
            response, data = self.answer(request)

        self.assertEqual({'status': 0, 'code': 'failed',
                          'error_message': password_change.MESSAGES['failed']}, data)
        self.assertNothingTypedIsLogged(NEW)
        self.assertUnchanged()

    def test_the_view_answers_the_same_way_when_the_manager_breaks(self):
        request = self.signed_in()
        with mock.patch('webmail.views.WebmailManager', side_effect=RuntimeError('boom ' + NEW)):
            response = views.apiChangePassword(request)

        self.assertEqual({'status': 0, 'code': 'failed',
                          'error_message': password_change.MESSAGES['failed']},
                         json.loads(response.content))

    def test_every_outcome_has_a_sentence(self):
        for code in ('changed', 'relogin', 'signin', 'missing', 'mismatch', 'short', 'long',
                     'characters', 'locked', 'wrong', 'same', 'failed'):
            self.assertTrue(password_change.MESSAGES[code].endswith('.'), code)


class SignInTests(PasswordChangeCase):
    """What signing in to webmail leaves in the session."""

    def sign_in(self, typed=ADDRESS, password=OLD, session=None):
        request = posted({'email': typed, 'password': password}, '/webmail/api/login')
        request.session = SessionStore() if session is None else session
        with mock.patch('webmail.webmailManager.IMAPClient'):
            response = WebmailManager(request).apiLogin()
        self.assertEqual(1, json.loads(response.content)['status'])
        request.COOKIES[mailbox_secret.COOKIE_NAME] = response.cookies[mailbox_secret.COOKIE_NAME].value
        return request

    def test_the_session_is_tied_to_the_stored_password(self):
        request = self.sign_in()

        self.assertIn(mailbox_secret.STORED_KEY, request.session)
        self.assertNotIn(self.mailbox.password, json.dumps(dict(request.session.items())))
        self.assertTrue(mailbox_secret.tied(request))
        self.assertTrue(mailbox_secret.still_current(request))

    def test_the_session_holds_the_address_as_the_panel_stores_it(self):
        with mock.patch('webmail.mailbox_secret.mailbox_address', return_value=ADDRESS) as stored:
            request = self.sign_in('User@Example.COM')

        stored.assert_called_once_with('User@Example.COM')
        self.assertEqual(ADDRESS, request.session['webmail_email'])
        self.assertTrue(mailbox_secret.tied(request))
        request._body = json.dumps(form()).encode()
        self.assertEqual(password_change.CHANGED, self.attempt(request))

    def test_the_address_is_looked_up_as_typed_and_then_in_lower_case(self):
        # The rows here compare addresses letter for letter; how the panel's
        # database compares them is a check on real servers.
        from mailServer.models import EUsers

        class Rows:
            def filter(self, email):
                self.found = [name for name in (ADDRESS, 'Sales@Example.com') if name == email]
                return self

            def values_list(self, *fields, **options):
                return self

            def first(self):
                return self.found[0] if self.found else None

        with mock.patch.object(EUsers, 'objects', Rows()):
            self.assertEqual(ADDRESS, mailbox_secret.mailbox_address('User@Example.COM'))
            self.assertEqual(ADDRESS, mailbox_secret.mailbox_address(ADDRESS))
            self.assertEqual('Sales@Example.com', mailbox_secret.mailbox_address('Sales@Example.com'))
            self.assertEqual('nobody@example.com', mailbox_secret.mailbox_address('nobody@example.com'))
        with mock.patch.object(EUsers, 'objects', mock.Mock(filter=mock.Mock(side_effect=RuntimeError()))):
            self.assertEqual('User@Example.COM', mailbox_secret.mailbox_address('User@Example.COM'))

    def test_a_session_is_not_let_through_while_the_mailbox_cannot_be_read(self):
        tied = self.signed_in()
        older = self.signed_in()
        del older.session[mailbox_secret.STORED_KEY]
        no_mailbox = self.signed_in(address='postmaster', password='its password')

        with mock.patch('webmail.mailbox_secret._read_stored',
                        side_effect=RuntimeError('database gone')):
            for request in (tied, older, no_mailbox):
                self.assertFalse(mailbox_secret.still_current(request))
            self.assertIsNone(mailbox_secret.stored_password(ADDRESS))

        self.assertTrue(mailbox_secret.still_current(tied))
        self.assertTrue(mailbox_secret.still_current(no_mailbox))
        self.assertFalse(mailbox_secret.still_current(older))

    def test_signing_in_does_not_clear_the_count_of_wrong_attempts(self):
        browser = self.signed_in()
        for _ in range(LIMIT):
            self.attempt(self.again(browser, form(current='a wrong guess')))

        request = self.sign_in(session=browser.session)
        request._body = json.dumps(form()).encode()

        self.assertEqual('locked', self.attempt(request))


class OtherSessionsEndTests(PasswordChangeCase):
    """Sessions that signed in with the password before it was changed."""

    def setUp(self):
        super().setUp()
        self.middleware = secMiddleware(lambda request: HttpResponse('allowed'))

    def through_the_filter(self, request, path='/webmail/api/listFolders', method='post'):
        if method == 'post':
            probe = posted({'folder': 'INBOX'}, path)
        else:
            probe = RequestFactory().get(path)
        probe.session = request.session
        probe.COOKIES[mailbox_secret.COOKIE_NAME] = request.COOKIES[mailbox_secret.COOKIE_NAME]
        return self.middleware(probe)

    def allowed(self, request):
        return self.through_the_filter(request).content == b'allowed'

    def test_changing_the_password_ends_the_other_sessions_only(self):
        here = self.signed_in()
        phone = self.signed_in()
        neighbour = self.signed_in(address=OTHER, password=OTHERS)

        response = WebmailManager(here).apiChangePassword()

        self.assertEqual('changed', json.loads(response.content)['code'])
        here.COOKIES[mailbox_secret.COOKIE_NAME] = response.cookies[mailbox_secret.COOKIE_NAME].value
        self.assertTrue(self.allowed(here))
        self.assertFalse(self.allowed(phone))
        self.assertTrue(self.allowed(neighbour))

    def test_a_password_stored_by_the_panels_code_ends_webmail_sessions_too(self):
        # What the panel's Change Password page calls; the page itself is a
        # check on real servers.
        request = self.signed_in()
        page = self.signed_in()
        self.assertTrue(self.allowed(request))
        self.assertEqual(b'allowed', self.through_the_filter(page, '/webmail/', 'get').content)

        mailboxPassword.store(self.mailbox, 'set by the administrator')

        self.assertFalse(mailbox_secret.still_current(request))
        answer = self.through_the_filter(request)
        self.assertEqual('This request need session.', json.loads(answer.content)['error_message'])
        response = self.through_the_filter(page, '/webmail/', 'get')
        self.assertEqual((302, '/webmail/login'), (response.status_code, response['Location']))

    def test_an_ended_sign_in_goes_to_the_webmail_sign_in_page_every_time(self):
        request = self.signed_in()
        mailboxPassword.store(self.mailbox, 'set by the administrator')

        for _ in range(2):
            answer = self.through_the_filter(request)
            self.assertEqual('This request need session.',
                             json.loads(answer.content)['error_message'])
            response = self.through_the_filter(request, '/webmail/', 'get')
            self.assertEqual((302, '/webmail/login'), (response.status_code, response['Location']))

    STANDALONE_KEYS = ('webmail_standalone', 'webmail_email', mailbox_secret.SESSION_KEY,
                       mailbox_secret.STORED_KEY)

    def with_a_panel_login(self):
        request = self.signed_in()
        request.session['userID'] = 1
        request.session.save()
        request.session.modified = False
        return request

    def assertNeedsSession(self, response):
        self.assertEqual('This request need session.',
                         json.loads(response.content)['error_message'])

    def test_a_panel_login_in_the_same_browser_does_not_answer_its_webmail_calls(self):
        request = self.with_a_panel_login()
        mailboxPassword.store(self.mailbox, 'set by the administrator')

        for path in ('/webmail/api/listContacts', '/webmail/api/listFolders',
                     '/webmail/api/changePassword', '/webmail/api/switchAccount'):
            self.assertNeedsSession(self.through_the_filter(request, path))
        download = self.through_the_filter(request, '/webmail/api/getAttachment', 'get')
        self.assertEqual((302, '/webmail/login'), (download.status_code, download['Location']))

        # Nothing was written for it, and nothing taken out of the session.
        self.assertFalse(request.session.modified)
        for key in self.STANDALONE_KEYS:
            self.assertIn(key, request.session)
        self.assertEqual(1, request.session['userID'])

    def test_opening_webmail_with_a_panel_login_goes_on_as_the_panel_login(self):
        for path in ('/webmail/', '/webmail/roundcube'):
            request = self.with_a_panel_login()
            mailboxPassword.store(self.rows[ADDRESS], 'set by the administrator %s' % path)

            response = self.through_the_filter(request, path, 'get')

            # The view is reached as a panel login.  Nothing says which mailbox
            # any more; which one the panel's webmail then opens is a check on
            # real servers.
            self.assertEqual(b'allowed', response.content, path)
            self.assertEqual(1, request.session['userID'])
            for key in self.STANDALONE_KEYS:
                self.assertNotIn(key, request.session)
            self.assertTrue(request.session.modified)
            # Its webmail calls are the panel login's from then on.
            self.assertTrue(self.allowed(request))

    def test_a_call_that_only_looked_ended_does_not_cost_the_mailbox_sign_in(self):
        # It came without the key cookie.
        request = self.with_a_panel_login()
        key = request.COOKIES.pop(mailbox_secret.COOKIE_NAME)
        request.COOKIES[mailbox_secret.COOKIE_NAME] = ''

        self.assertNeedsSession(self.through_the_filter(request))

        self.assertFalse(request.session.modified)
        request.COOKIES[mailbox_secret.COOKIE_NAME] = key
        self.assertTrue(self.allowed(request))
        self.assertTrue(request.session['webmail_standalone'])
        self.assertEqual(OLD, mailbox_secret.password(request))

    def test_a_call_arriving_while_its_own_change_is_stored_leaves_the_session_alone(self):
        # The page asks for new mail every half minute.  Such a call can land
        # after the new password is stored and before the session of the
        # request that changed it is saved.  (What the page does with the
        # refusal is in test_password_change_ui.js.)
        for panel_login in (True, False):
            self.rows[ADDRESS] = self.mailbox = Mailbox()
            here = self.with_a_panel_login() if panel_login else self.signed_in()
            refresh = self.again(here, {'folder': 'INBOX'}, '/webmail/api/listMessages')
            answers = []
            store = password_change.store_if_unchanged

            def stored_then_the_refresh_arrives(mailbox, new):
                done = store(mailbox, new)
                answers.append(self.middleware(refresh))
                return done

            with mock.patch('webmail.password_change.store_if_unchanged',
                            side_effect=stored_then_the_refresh_arrives):
                response = WebmailManager(here).apiChangePassword()

            self.assertEqual('changed', json.loads(response.content)['code'])
            self.assertNeedsSession(answers[0])
            self.assertFalse(refresh.session.modified)
            # The browser goes on, signed in to the mailbox with the new password.
            later = self.again(here)
            later.COOKIES[mailbox_secret.COOKIE_NAME] = \
                response.cookies[mailbox_secret.COOKIE_NAME].value
            self.assertTrue(self.allowed(later), panel_login)
            self.assertTrue(later.session['webmail_standalone'])
            self.assertEqual(NEW, mailbox_secret.password(later))
            self.assertEqual(panel_login, 'userID' in later.session)

    def test_the_sign_in_and_sign_out_addresses_stay_open(self):
        request = self.signed_in()
        mailboxPassword.store(self.mailbox, 'set by the administrator')

        for path in secMiddleware.WEBMAIL_PUBLIC_PATHS:
            self.assertEqual(b'allowed', self.through_the_filter(request, path).content, path)
        self.assertIn('webmail_standalone', request.session)

    def test_a_deleted_mailbox_has_no_session(self):
        request = self.signed_in()
        del self.rows[ADDRESS]

        self.assertFalse(mailbox_secret.still_current(request))
        self.assertFalse(self.allowed(request))

    def test_a_session_from_before_this_release_signs_in_once_more(self):
        request = self.signed_in()
        del request.session[mailbox_secret.STORED_KEY]

        self.assertFalse(mailbox_secret.still_current(request))
        self.assertFalse(self.allowed(request))

    def test_a_session_pointed_at_another_mailbox_has_ended(self):
        request = self.signed_in()
        request.session['webmail_email'] = OTHER

        self.assertFalse(mailbox_secret.still_current(request))
        self.assertFalse(self.allowed(request))

    def test_sign_out_forgets_the_tie(self):
        request = self.signed_in()

        mailbox_secret.forget(request, HttpResponse())

        self.assertNotIn(mailbox_secret.STORED_KEY, request.session)


class CommandLineTests(PasswordChangeCase):
    """What `cyberpanel changeEmailPassword` calls stores the same form and
    ends sessions.  The command itself is run on real servers."""

    def test_the_function_behind_the_command_stores_the_panels_form(self):
        from mailServer.models import EUsers
        from plogical.mailUtilities import mailUtilities

        request = self.signed_in()
        rows = mock.Mock()
        rows.get.side_effect = lambda email: self.rows[email]
        with mock.patch.object(EUsers, 'objects', rows):
            result = mailUtilities.changeEmailPassword(ADDRESS, 'set on the command line')

        self.assertEqual((0, 'None'), tuple(result))
        rows.get.assert_called_once_with(email=ADDRESS)
        self.assertTrue(self.mailbox.password.startswith('{CRYPT}$2'))
        self.assertIs(True, mailboxPassword.matches(self.mailbox.password, 'set on the command line'))
        self.assertEqual([self.mailbox.password], self.mailbox.writes)
        self.assertFalse(mailbox_secret.still_current(request))
        self.assertNothingTypedIsLogged('set on the command line')


class RouteTests(PasswordChangeCase):
    """The address itself, through every middleware (sessions in memory, the
    mailbox rows stood in for, as everywhere in this file)."""

    def browser(self, **options):
        client = Client(**options)
        request = self.signed_in()
        client.cookies[settings.SESSION_COOKIE_NAME] = request.session.session_key
        client.cookies[mailbox_secret.COOKIE_NAME] = request.COOKIES[mailbox_secret.COOKIE_NAME]
        return client

    def with_token(self):
        client = self.browser(enforce_csrf_checks=True)
        with mock.patch('webmail.webmailManager.render', return_value=HttpResponse('login')):
            client.get('/webmail/login')
        return client, client.cookies['csrftoken'].value

    def post(self, client, body, **extra):
        return client.post(URL, data=json.dumps(body), content_type='application/json', **extra)

    def test_only_post_is_answered(self):
        self.assertEqual(405, self.browser().get(URL).status_code)
        self.assertUnchanged()

    def test_a_visitor_who_is_not_signed_in_is_turned_away(self):
        response = self.post(Client(), form())

        self.assertEqual('This request need session.',
                         json.loads(response.content)['error_message'])
        self.assertUnchanged()

    def test_a_request_without_the_csrf_token_is_refused(self):
        client = self.browser(enforce_csrf_checks=True)

        response = self.post(client, form())

        self.assertEqual(403, response.status_code)
        self.assertUnchanged()
        self.assertFalse(getattr(views.apiChangePassword, 'csrf_exempt', False))

    def test_a_request_with_a_wrong_csrf_token_is_refused(self):
        client, _ = self.with_token()

        response = self.post(client, form(), HTTP_X_CSRFTOKEN='a' * 64)

        self.assertEqual(403, response.status_code)
        self.assertUnchanged()

    def test_signed_in_with_the_token_the_password_changes_and_the_session_goes_on(self):
        client, token = self.with_token()

        first = self.post(client, form(email=OTHER, fromAccount=ADDRESS), HTTP_X_CSRFTOKEN=token)
        # The same browser goes on with the cookies it was just given.
        second = self.post(client, form(current=NEW, new='third password 4'),
                           HTTP_X_CSRFTOKEN=token)

        self.assertEqual('changed', json.loads(first.content).get('code'), first.content)
        self.assertEqual('changed', json.loads(second.content).get('code'), second.content)
        self.assertIs(True, mailboxPassword.matches(self.mailbox.password, 'third password 4'))
        self.assertUnchanged(self.other, OTHERS)

    def test_passwords_made_of_shell_characters_pass_and_are_not_logged(self):
        client, token = self.with_token()
        awkward = ';rm -rf /|&`$(id)` <>\'"\\'
        guess = '$(reboot);|& wrong'

        refused = self.post(client, form(current=guess, new=awkward), HTTP_X_CSRFTOKEN=token)
        changed = self.post(client, form(new=awkward), HTTP_X_CSRFTOKEN=token)

        self.assertEqual('wrong', json.loads(refused.content).get('code'), refused.content)
        self.assertEqual('changed', json.loads(changed.content).get('code'), changed.content)
        self.assertIs(True, mailboxPassword.matches(self.mailbox.password, awkward))
        self.assertNothingTypedIsLogged(awkward, guess, OLD)

    def test_the_limit_holds_through_the_address(self):
        client, token = self.with_token()

        codes = [json.loads(self.post(client, form(current='guess %d' % number),
                                      HTTP_X_CSRFTOKEN=token).content).get('code')
                 for number in range(LIMIT + 1)]
        right = self.post(client, form(), HTTP_X_CSRFTOKEN=token)

        self.assertEqual(['wrong'] * (LIMIT - 1) + ['locked'] * 2, codes)
        self.assertEqual('locked', json.loads(right.content).get('code'))
        self.assertUnchanged()


class PageTests(SimpleTestCase):

    def page(self, **context):
        root = Path(__file__).resolve().parent
        engine = Engine(dirs=[str(root / 'templates')], libraries={
            'static': 'django.templatetags.static', 'i18n': 'django.templatetags.i18n'})
        context.setdefault('webmail_base_template', 'webmail/base.html')
        context.setdefault('email', ADDRESS)
        return engine.get_template('webmail/index.html').render(Context(context))

    def test_a_mailbox_sign_in_gets_the_form(self):
        html = self.page(standalone_webmail=True)

        self.assertIn('ng-submit="changePassword()"', html)
        for field, kind in (('wm-current-password', 'current-password'),
                            ('wm-new-password', 'new-password'),
                            ('wm-confirm-password', 'new-password')):
            self.assertIn('for="%s"' % field, html)
            self.assertRegex(html, r'<input type="password" id="%s"[^>]*autocomplete="%s"' % (field, kind))
        self.assertIn('id="wm-change-password"', html)
        # The page is told that it is a mailbox sign-in, so that it can leave
        # when that has ended.  (That the page's script takes it from here is
        # seen in the browser test on real servers.)
        self.assertIn('ng-init="mailboxSignIn = true; init()"', html)
        self.assertEqual(1, html.count('id="wm-signin-ended" role="alert" ng-if="signInEnded"'))
        self.assertIn('<a href="/webmail/login" target="_blank" rel="noopener">'
                      'Sign in to this mailbox again in a new tab</a>, then come back to this page.', html)

    def test_a_panel_session_does_not_get_it(self):
        html = self.page(standalone_webmail=False)

        self.assertNotIn('changePassword()', html)
        self.assertNotIn('wm-current-password', html)
        self.assertIn('ng-init="init()"', html)
        self.assertNotIn('mailboxSignIn', html)
        # Its own notice for a message being written when the login has ended.
        self.assertEqual(1, html.count('id="wm-signin-ended" role="alert" ng-if="signInEnded"'))
        # Only a mailbox signed in to with its own password has that link: the
        # panel's own webmail page, on whichever mailbox, has nothing to sign out of.
        self.assertIn('<a href="/webmail/" target="_blank" rel="noopener">Open webmail in a new tab</a>. '
                      'Sign in there if asked. If the webmail there has a "Sign Out" link in its menu, '
                      'use it. Then come back to this page.', html)
        self.assertNotIn('logoutStandalone()', html)
        self.assertIn('ng-click="logoutStandalone()"', self.page(standalone_webmail=True))
        self.assertNotIn('/webmail/login', html)

    def test_the_page_says_what_the_server_enforces(self):
        html = self.page(standalone_webmail=True)

        self.assertIn('At least %d characters.' % password_change.SHORTEST, html)
        self.assertIn('Use at least %d characters.' % password_change.SHORTEST, html)
        self.assertIn('Use %d characters at most.' % mailboxPassword.LONGEST, html)
        self.assertIn('Wait %d minutes' % (WINDOW // 60), html)

    def test_every_outcome_has_its_own_sentence_on_the_page(self):
        html = self.page(standalone_webmail=True)

        for code in password_change.MESSAGES:
            if code == 'failed':
                continue
            self.assertIn('ng-switch-when="%s"' % code, html)
        self.assertIn('ng-switch-when="reload"', html)
        self.assertIn('ng-switch-default', html)
