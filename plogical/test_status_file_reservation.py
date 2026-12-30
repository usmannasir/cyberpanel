import json
from pathlib import Path
import stat
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from plogical.statusUtilities import create_status_file, status_number, valid_status_path
from plogical.test_child_domain_conversion import load_method


class StatusFileReservationTests(unittest.TestCase):
    def test_existing_success_and_symlink_are_not_reused(self):
        with tempfile.TemporaryDirectory() as directory:
            old = Path(directory, '1000')
            old.write_text('Website successfully created. [200]')
            Path(directory, '1001').symlink_to(old)
            with patch('plogical.statusUtilities.secrets.randbits', side_effect=[1000, 1001, 1002]):
                path = Path(create_status_file(directory))
            self.assertEqual('1002', path.name)
            self.assertEqual('Starting..,0', path.read_text())
            self.assertEqual(0o600, stat.S_IMODE(path.stat().st_mode))
            self.assertEqual('Website successfully created. [200]', old.read_text())

    def test_the_name_of_a_progress_file_cannot_be_guessed(self):
        names = {status_number() for _ in range(200)}
        self.assertEqual(200, len(names))
        for name in names:
            self.assertTrue(valid_status_path('/home/cyberpanel/' + name))
        root = Path(__file__).resolve().parents[1]
        short = [str(path.relative_to(root)) for path in root.rglob('*.py') if not path.name.startswith('test')
                 and any('home/cyberpanel' in line and 'randint(' in line and not line.lstrip().startswith('#')
                         for line in path.read_text(encoding='utf-8', errors='replace').splitlines())]
        self.assertEqual([], short)

    def test_conversion_reserves_pending_status_before_starting_worker(self):
        with tempfile.TemporaryDirectory() as directory:
            reserved = []
            def start_worker(kind, args):
                self.assertEqual('convertDomainToSite', kind)
                path = Path(args['tempStatusPath'])
                self.assertEqual('Starting..,0', path.read_text())
                self.assertTrue(path.name.isdigit())
                reserved.append(path)
                return Mock()
            launch = load_method('websiteFunctions/website.py', 'WebsiteManager',
                                 'convertDomainToSite', dict(
                json=json, ApplicationInstaller=start_worker,
                HttpResponse=lambda content: SimpleNamespace(content=content.encode())))
            with patch('plogical.statusUtilities.create_status_file',
                       side_effect=lambda: create_status_file(directory)):
                first = json.loads(launch(None, request=Mock()).content)
                second = json.loads(launch(None, request=Mock()).content)
            self.assertNotEqual(first['tempStatusPath'], second['tempStatusPath'])
            self.assertEqual(2, len(reserved))
