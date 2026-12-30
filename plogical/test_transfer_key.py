"""The key of another server is accepted for one transfer only."""
import base64
import os
import stat
import struct
import tempfile
import unittest
from unittest import mock

from plogical import transferKey


def public_key(kind='ssh-ed25519', filler=b'a'):
    blob = struct.pack('>I', len(kind)) + kind.encode() + struct.pack('>I', 32) + filler * 32
    return '%s %s' % (kind, base64.b64encode(blob).decode())


class TransferKeyTests(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.path = os.path.join(scratch.name, '.ssh', 'authorized_keys')
        expiry = mock.patch.object(transferKey, '_knows_expiry', return_value=True)
        self.expiry = expiry.start()
        self.addCleanup(expiry.stop)

    def lines(self):
        with open(self.path) as file:
            return file.read().splitlines()

    def write(self, content):
        os.makedirs(os.path.dirname(self.path), exist_ok=True)
        with open(self.path, 'w') as file:
            file.write(content)

    def test_one_public_key_is_reduced_to_type_and_data(self):
        self.assertEqual(public_key(), transferKey.one_public_key(public_key() + ' root@other-server\n'))

    def test_anything_else_is_refused(self):
        for value in (None, '', 'no key', public_key() + '\n' + public_key(filler=b'b'), 'ssh-ed25519 AAAA',
                      'no-pty ' + public_key(), '# ' + public_key(), ['ssh-ed25519'],
                      public_key('ssh-ed25519-cert-v01@openssh.com')):
            with self.assertRaises(ValueError, msg=repr(value)):
                transferKey.allow(value, '192.0.2.10', self.path)
        self.assertFalse(os.path.exists(self.path))

    def test_the_key_is_written_without_further_rights_and_with_an_end(self):
        transferKey.allow(public_key() + ' root@other', '192.0.2.10', self.path)
        line, = self.lines()
        self.assertRegex(line, r'^restrict,expiry-time="\d{12}" ')
        self.assertTrue(line.endswith(public_key() + ' cyberpanel-transfer-192.0.2.10'), line)
        self.assertEqual(0o600, stat.S_IMODE(os.stat(self.path).st_mode))

    def test_an_older_ssh_server_gets_no_option_it_does_not_know(self):
        self.expiry.return_value = False
        transferKey.allow(public_key(), '192.0.2.10', self.path)
        self.assertTrue(self.lines()[0].startswith('restrict ssh-ed25519 '))

    def test_the_other_keys_stay_as_they_are(self):
        mine = public_key(filler=b'm') + ' me@laptop'
        self.write(mine)  # without a line end
        transferKey.allow(public_key(), '192.0.2.10', self.path)
        transferKey.allow(public_key(filler=b'c'), '192.0.2.11', self.path)
        self.assertEqual(mine, self.lines()[0])
        self.assertEqual(3, len(self.lines()))
        transferKey.revoke('192.0.2.10', self.path)
        self.assertEqual([mine], [line for line in self.lines() if '192.0.2.11' not in line])
        transferKey.revoke('192.0.2.11', self.path)
        self.assertEqual([mine], self.lines())

    def test_a_key_the_administrator_allowed_is_neither_repeated_nor_removed(self):
        self.write(public_key() + ' root@other\n')
        transferKey.allow(public_key(), '192.0.2.10', self.path)
        transferKey.revoke('192.0.2.10', self.path)
        self.assertEqual([public_key() + ' root@other'], self.lines())

    def test_a_second_transfer_from_the_same_server_replaces_the_key(self):
        transferKey.allow(public_key(), '192.0.2.10', self.path)
        transferKey.allow(public_key(filler=b'n'), '192.0.2.10', self.path)
        line, = self.lines()
        self.assertIn(public_key(filler=b'n'), line)

    def test_removing_without_a_file_is_quiet(self):
        transferKey.revoke('192.0.2.10', self.path)
        self.assertFalse(os.path.exists(self.path))


if __name__ == '__main__':
    unittest.main()
