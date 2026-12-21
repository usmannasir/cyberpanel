"""Atomic isolated configuration tests; no shell, real credentials or customer files."""
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest import mock

from plogical import gdriveConfig
from plogical.gdriveConfig import parse_expiry, write_remote
from plogical.isoTime import parse_iso_datetime


class Python36Datetime:
    """What the helper sees on Python 3.6: no datetime.fromisoformat()."""
    strptime = staticmethod(datetime.strptime)
    now = staticmethod(datetime.now)


class ExpiryTests(unittest.TestCase):
    """AlmaLinux and CloudLinux 8 panels run Python 3.6, which has no datetime.fromisoformat()."""
    MOMENT = datetime(2026, 12, 21, 10, 15, 7, 123456, tzinfo=timezone.utc)

    def samples(self):
        whole = self.MOMENT.replace(microsecond=0)
        return {
            # The setup service sends isoformat() with a trailing Z.
            self.MOMENT.isoformat().replace('+00:00', 'Z'): self.MOMENT,
            whole.isoformat().replace('+00:00', 'Z'): whole,
            self.MOMENT.isoformat(): self.MOMENT,
            whole.astimezone(timezone(timedelta(hours=5, minutes=30))).isoformat(): whole,
        }

    def test_python_36_path_reads_the_same_time(self):
        for text, expected in self.samples().items():
            with self.subTest(text=text):
                old = parse_expiry(text, _native=False)
                self.assertEqual(old, expected)
                self.assertEqual(old.utcoffset(), parse_expiry(text).utcoffset())
                self.assertEqual(old, parse_iso_datetime(text.replace('Z', '+00:00'), _native=False))

    def test_python_36_path_keeps_a_time_without_zone_naive(self):
        self.assertIsNone(parse_expiry('2026-12-21T10:15:07', _native=False).tzinfo)
        self.assertIsNone(parse_expiry('2026-12-21T10:15:07.5', _native=False).tzinfo)

    def test_python_36_path_rejects_what_is_not_a_time(self):
        for text in ('', 'bad', '2026-12-21', '2026-12-21T10:15:07+0000Z', '2026-13-41T10:15:07Z'):
            with self.subTest(text=text), self.assertRaises(ValueError):
                parse_expiry(text, _native=False)

    def test_helper_does_not_need_fromisoformat(self):
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory).resolve()
            credentials = {'token': 'SYNTHETIC-ACCESS', 'refresh_token': 'SYNTHETIC-REFRESH',
                           'client_id': 'synthetic.apps.googleusercontent.com',
                           'client_secret': 'SYNTHETIC-CLIENT',
                           'expiry': (datetime.now(timezone.utc) + timedelta(minutes=59)).isoformat().replace('+00:00', 'Z')}
            with mock.patch.object(gdriveConfig, 'datetime', Python36Datetime):
                write_remote(home, 'drive', credentials)
                for expiry in ('2024-04-08T21:53:00Z', '2026-12-21T10:15:07', 'bad'):
                    with self.subTest(expiry=expiry), self.assertRaises(ValueError):
                        write_remote(home, 'second-drive', dict(credentials, expiry=expiry))
            data = (home / '.config/rclone/rclone.conf').read_bytes()
            self.assertIn(b'[drive]', data)
            self.assertNotIn(b'second-drive', data)

    def test_only_the_guarded_reader_names_fromisoformat(self):
        import ast
        folder = Path(__file__).resolve().parent
        for name, allowed in (('gdriveConfig.py', {'parse_expiry'}), ('gdriveRefresh.py', set())):
            tree = ast.parse((folder / name).read_text())
            users = {function.name for function in ast.walk(tree) if isinstance(function, ast.FunctionDef)
                     for node in ast.walk(function)
                     if isinstance(node, ast.Attribute) and node.attr == 'fromisoformat'}
            self.assertEqual(users, allowed, name)


class ConfigTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.home = Path(self.temp.name).resolve()
        self.credentials = {'token': 'SYNTHETIC-ACCESS', 'refresh_token': 'SYNTHETIC-REFRESH',
                            'client_id': 'synthetic.apps.googleusercontent.com',
                            'client_secret': 'SYNTHETIC-CLIENT',
                            'expiry': (datetime.now(timezone.utc)+timedelta(hours=1)).isoformat()}
        self.config = self.home / '.config/rclone/rclone.conf'

    def test_private_owned_config_preserves_existing_remote_verbatim(self):
        self.config.parent.mkdir(parents=True, mode=0o700)
        old = b'# preserve this comment\n[existing]\ntype = sftp\nhost = existing.example\n'
        self.config.write_bytes(old)
        self.config.chmod(0o600)
        write_remote(self.home, 'new-drive', self.credentials)
        data = self.config.read_bytes()
        self.assertTrue(data.startswith(old))
        self.assertEqual(self.config.stat().st_mode & 0o777, 0o600)
        self.assertIn(b'scope = drive.file', data)
        token = json.loads(data.split(b'token = ')[1])
        self.assertEqual(token['expiry'], self.credentials['expiry'])

    def test_existing_account_is_not_overwritten(self):
        write_remote(self.home, 'drive', self.credentials)
        old = self.config.read_bytes()
        with self.assertRaises(ValueError):
            write_remote(self.home, 'drive', self.credentials)
        self.assertEqual(self.config.read_bytes(), old)

    def test_malformed_secrets_or_name_cannot_inject_config(self):
        for field in ('account', 'client_id', 'client_secret', 'token', 'refresh_token'):
            credentials = self.credentials.copy()
            account = 'drive'
            if field == 'account': account = 'name\n[another]'
            else: credentials[field] = 'secret\n[another]'
            with self.subTest(field=field), self.assertRaises(ValueError):
                write_remote(self.home, account, credentials)
        self.assertFalse(self.config.exists())

    def test_symlinked_config_is_not_followed(self):
        self.config.parent.mkdir(parents=True, mode=0o700)
        victim = self.home / 'must-remain'
        victim.write_text('unchanged')
        self.config.symlink_to(victim)
        with self.assertRaises(OSError):
            write_remote(self.home, 'drive', self.credentials)
        self.assertEqual(victim.read_text(), 'unchanged')

    def test_symlinked_directory_is_not_followed(self):
        victim = self.home / 'must-remain'
        victim.mkdir()
        (self.home / '.config').symlink_to(victim, target_is_directory=True)
        with self.assertRaises(ValueError):
            write_remote(self.home, 'drive', self.credentials)
        self.assertEqual(list(victim.iterdir()), [])

    def test_expired_token_does_not_create_configuration(self):
        self.credentials['expiry'] = '2024-04-08T21:53:00Z'
        with self.assertRaises(ValueError):
            write_remote(self.home, 'drive', self.credentials)
        self.assertFalse(self.config.exists())

    def test_atomic_replace_failure_preserves_existing_file(self):
        write_remote(self.home, 'drive', self.credentials)
        old = self.config.read_bytes()
        with mock.patch('plogical.gdriveConfig.os.replace', side_effect=OSError()), self.assertRaises(OSError):
            write_remote(self.home, 'second-drive', self.credentials)
        self.assertEqual(self.config.read_bytes(), old)
        self.assertEqual(list(self.config.parent.glob('.gdrive-*')), [self.config.parent / '.gdrive-oauth.lock'])

    def test_concurrent_native_replacement_is_not_overwritten(self):
        write_remote(self.home, 'drive', self.credentials)
        native = b'[native-update]\ntype = local\n'
        original_fsync = os.fsync
        def edit(fd):
            original_fsync(fd)
            replacement = self.config.with_name('native.conf')
            replacement.write_bytes(native)
            replacement.chmod(0o600)
            os.replace(replacement, self.config)
        with mock.patch('plogical.gdriveConfig.os.fsync', side_effect=edit), self.assertRaises(ValueError):
            write_remote(self.home, 'second-drive', self.credentials)
        self.assertEqual(self.config.read_bytes(), native)

    def test_new_config_created_concurrently_is_not_overwritten(self):
        native = b'[native-update]\ntype = local\n'
        original_fsync = os.fsync
        def edit(fd):
            original_fsync(fd)
            self.config.write_bytes(native)
            self.config.chmod(0o600)
        with mock.patch('plogical.gdriveConfig.os.fsync', side_effect=edit), self.assertRaises(ValueError):
            write_remote(self.home, 'drive', self.credentials)
        self.assertEqual(self.config.read_bytes(), native)


if __name__ == '__main__':
    unittest.main()
