"""The account name a website gets when it is created from a backup file."""
import unittest

from plogical.websiteAccount import restored_name


def never(name):
    return False


class RestoredAccountNameTests(unittest.TestCase):
    def test_a_free_name_is_kept(self):
        self.assertEqual(restored_name('examp1234', 'example.com', never, debian=True), 'examp1234')
        self.assertEqual(restored_name('Examp1234', 'example.com', never, debian=False), 'Examp1234')

    def test_a_name_in_use_on_this_server_is_never_handed_to_the_website(self):
        # A backup file can say anything, also the name of a system account
        # or of another website's account.
        in_use = {'root', 'cyberpanel', 'lscpd', 'nobody', 'other5678'}
        for debian in (True, False):
            for name in sorted(in_use):
                got = restored_name(name, 'example.com', in_use.__contains__, debian=debian)
                self.assertNotIn(got, in_use, name)
                self.assertRegex(got, r'^examp[0-9]{4}[0-9]*$', name)

    def test_the_new_name_is_free_too(self):
        seen = []

        def taken(name):
            seen.append(name)
            return name in ('root', 'examp5000')

        got = restored_name('root', 'example.com', taken, debian=True)
        self.assertNotIn(got, ('root', 'examp5000'))
        self.assertEqual(seen[0], 'root')

    def test_a_name_the_server_tool_refuses_is_replaced_without_asking_whether_it_is_in_use(self):
        asked = []

        def taken(name):
            asked.append(name)
            return False

        got = restored_name('Examp1234', 'example.com', taken, debian=True)
        self.assertRegex(got, r'^examp[0-9]{4}$')
        self.assertNotIn('Examp1234', asked)

    def test_a_value_that_is_no_name_is_replaced(self):
        for stored in (None, '', 7, 'a b', '../x', 'x' * 33):
            self.assertRegex(restored_name(stored, 'example.com', never, debian=False), r'^examp[0-9]{4}$', repr(stored))


if __name__ == '__main__':
    unittest.main()
