"""The stored form of a mailbox password, and the one place that makes it."""
import unittest
from pathlib import Path
from unittest import mock

import bcrypt

from mailServer import mailboxPassword

ROOT = Path(__file__).resolve().parent.parent
QUICK_SALT = bcrypt.gensalt


def quick_salt():
    return QUICK_SALT(rounds=4)


@mock.patch('mailServer.mailboxPassword.bcrypt.gensalt', quick_salt)
class StoredFormTests(unittest.TestCase):

    def test_stored_form_is_the_crypt_scheme_with_a_bcrypt_hash(self):
        stored = mailboxPassword.stored_form('correct horse 9')

        self.assertTrue(stored.startswith('{CRYPT}$2'))
        self.assertTrue(bcrypt.checkpw(b'correct horse 9', stored[len('{CRYPT}'):].encode()))
        self.assertNotIn('correct horse 9', stored)

    def test_the_same_password_is_stored_differently_each_time(self):
        self.assertNotEqual(
            mailboxPassword.stored_form('correct horse 9'),
            mailboxPassword.stored_form('correct horse 9'),
        )

    def test_matches_tells_the_right_password_from_a_wrong_one(self):
        stored = mailboxPassword.stored_form('correct horse 9')

        self.assertIs(True, mailboxPassword.matches(stored, 'correct horse 9'))
        self.assertIs(False, mailboxPassword.matches(stored, 'correct horse 8'))
        self.assertIs(False, mailboxPassword.matches(stored, ''))

    def test_symbols_and_other_alphabets_survive(self):
        for password in ('p"a\\ss w$o\'r;d&%{}', 'pässwörd-12345', '密码密码密码密码'):
            stored = mailboxPassword.stored_form(password)
            self.assertIs(True, mailboxPassword.matches(stored, password), password)
            self.assertIs(False, mailboxPassword.matches(stored, password + 'x'), password)

    def test_a_password_longer_than_bcrypt_reads_is_stored_and_matched(self):
        long_password = 'a' * 100

        stored = mailboxPassword.stored_form(long_password)

        self.assertIs(True, mailboxPassword.matches(stored, long_password))
        self.assertTrue(bcrypt.checkpw(b'a' * mailboxPassword.LONGEST, stored[len('{CRYPT}'):].encode()))
        self.assertIs(False, mailboxPassword.matches(stored, 'a' * 71))

    def test_older_bcrypt_prefixes_are_read(self):
        digest = bcrypt.hashpw(b'correct horse 9', quick_salt()).decode()
        for prefix in ('$2a$', '$2y$'):
            stored = '{CRYPT}' + prefix + digest[4:]
            self.assertIs(True, mailboxPassword.matches(stored, 'correct horse 9'), prefix)
            self.assertIs(False, mailboxPassword.matches(stored, 'something else'), prefix)

    def test_forms_the_panel_did_not_write_are_left_to_dovecot(self):
        for stored in (
            '{CRYPT}$6$saltsalt$' + 'x' * 86,
            '{SHA512-CRYPT}$6$saltsalt$' + 'x' * 86,
            '{BLF-CRYPT}$2y$05$' + 'x' * 53,
            '{PLAIN}correct horse 9',
            'correct horse 9',
            '{CRYPT}$2b$not-a-hash',
            '{CRYPT}$2b$12$tooshort',
            '{CRYPT}$2b$12$' + 'x' * 52,
            '{CRYPT}$2b$12$' + 'x' * 54,
            '{CRYPT}$2b$12$' + 'x' * 52 + '!',
            '{CRYPT}$2b$12$' + 'x' * 53 + '\n',
            '{CRYPT}$2b$03$' + 'x' * 53,
            '{CRYPT}$2z$12$' + 'x' * 53,
            '{CRYPT}$2',
            '',
            None,
            b'{CRYPT}$2b$',
        ):
            self.assertIsNone(mailboxPassword.matches(stored, 'correct horse 9'), stored)
        self.assertIsNone(mailboxPassword.matches(mailboxPassword.stored_form('x' * 8), None))

    def test_the_panels_form_is_told_from_the_others(self):
        self.assertIs(True, mailboxPassword.is_panel_form(mailboxPassword.stored_form('x' * 8)))
        self.assertIs(True, mailboxPassword.is_panel_form('{CRYPT}$2y$12$' + 'x' * 53))
        for stored in ('{CRYPT}$6$saltsalt$' + 'x' * 86, '{SHA512-CRYPT}$6$salt$' + 'x' * 86,
                       '{BLF-CRYPT}$2y$05$' + 'x' * 53, '{PLAIN}secret', '', None, b'{CRYPT}$2b$'):
            self.assertIs(False, mailboxPassword.is_panel_form(stored), stored)

    def test_only_a_whole_hash_reaches_the_library(self):
        # Some releases of the library stop the program on a cut-off hash.
        with mock.patch('mailServer.mailboxPassword.bcrypt.checkpw') as run:
            for stored in ('{CRYPT}$2b$12$tooshort', '{CRYPT}$2b$12$', '{CRYPT}$2b$', '{CRYPT}$2',
                           '{CRYPT}$2b$12$' + 'x' * 52, '{CRYPT}$2b$1$' + 'x' * 53,
                           '{CRYPT}$2b$12$' + 'x' * 53 + 'x'):
                self.assertIsNone(mailboxPassword.matches(stored, 'correct horse 9'), stored)
        run.assert_not_called()

    def test_a_hash_asking_for_more_work_than_the_bound_is_not_run(self):
        at_the_bound = '{CRYPT}$2b$%02d$' % mailboxPassword.COSTLIEST + 'x' * 53
        beyond = '{CRYPT}$2b$%02d$' % (mailboxPassword.COSTLIEST + 1) + 'x' * 53

        with mock.patch('mailServer.mailboxPassword.bcrypt.checkpw', return_value=False) as run:
            self.assertIs(False, mailboxPassword.matches(at_the_bound, 'correct horse 9'))
            self.assertEqual(1, run.call_count)
            for stored in (beyond, '{CRYPT}$2b$31$' + 'x' * 53, '{CRYPT}$2b$99999999$' + 'x' * 53):
                self.assertIsNone(mailboxPassword.matches(stored, 'correct horse 9'), stored)
            self.assertEqual(1, run.call_count)

    def test_the_panel_writes_well_below_the_bound(self):
        with mock.patch('mailServer.mailboxPassword.bcrypt.gensalt', QUICK_SALT):
            stored = mailboxPassword.stored_form('correct horse 9')

        self.assertLessEqual(int(stored.split('$')[2]), mailboxPassword.COSTLIEST)
        self.assertIs(True, mailboxPassword.matches(stored, 'correct horse 9'))

    def test_a_password_no_hash_can_hold_matches_nothing(self):
        stored = mailboxPassword.stored_form('correct horse 9')

        self.assertIs(False, mailboxPassword.matches(stored, 'correct\x00horse 9'))
        self.assertIs(False, mailboxPassword.matches(stored, '\x00'))

    def test_store_writes_the_password_and_nothing_else(self):
        mailbox = mock.Mock()
        mailbox.password = 'before'

        mailboxPassword.store(mailbox, 'correct horse 9')

        self.assertIs(True, mailboxPassword.matches(mailbox.password, 'correct horse 9'))
        mailbox.save.assert_called_once_with(update_fields=['password'])


class OnePlaceTests(unittest.TestCase):
    """Nothing but mailboxPassword hashes a mailbox password.

    These read the source text.  That the panel's Change Password page, the
    command and mailbox creation really store this form is checked on real
    servers before a release."""

    def source(self, name):
        return (ROOT / name).read_text(encoding='utf-8')

    def test_no_other_mail_code_hashes_a_password_itself(self):
        for name in (
            'mailServer/mailserverManager.py',
            'plogical/mailUtilities.py',
            'webmail/password_change.py',
            'webmail/webmailManager.py',
            'webmail/mailbox_secret.py',
        ):
            source = self.source(name)
            self.assertNotIn('hashpw', source, name)
            self.assertNotIn('import bcrypt', source, name)

    def test_the_panel_page_the_command_and_creation_use_it(self):
        panel = self.source('mailServer/mailserverManager.py')
        command = self.source('plogical/mailUtilities.py')

        self.assertIn('mailboxPassword.store(emailDB, password)', panel)
        self.assertIn('changePass.password = mailboxPassword.stored_form(newPassword)', command)
        self.assertEqual(2, command.count('password = mailboxPassword.stored_form(password)'))


if __name__ == '__main__':
    unittest.main()
