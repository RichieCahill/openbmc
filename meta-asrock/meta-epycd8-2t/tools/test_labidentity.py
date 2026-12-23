"""Check the private, opt-in VM credential file without launching a guest."""
import json
import os
from pathlib import Path
import secrets
import stat
import tempfile
import unittest
from unittest.mock import patch

import labidentity as login


class LabIdentityTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.root.chmod(0o700)
        self.path = self.root / 'account.json'
        self.password = secrets.token_urlsafe(18)
        self.binding = 'a1' * 32

    def save(self):
        login.save(self.path, self.password, self.binding)

    def test_round_trip_and_no_overwrite(self):
        self.save()
        self.assertEqual(stat.S_IMODE(self.path.stat().st_mode), 0o600)
        self.assertEqual(login.load(self.path, self.binding.upper()), self.password)
        with self.assertRaises(FileExistsError):
            login.save(self.path, secrets.token_urlsafe(18), self.binding)
        self.assertEqual(login.load(self.path, self.binding), self.password)
        with self.assertRaisesRegex(ValueError, 'different source'):
            login.load(self.path, '00' * 32)

    def test_invalid_input_cannot_create_file(self):
        for bad in (None, self.password + '\n', self.password[:-1], '/' * 24, 1, 'é' * 24):
            with self.assertRaises(ValueError):
                login.save(self.path, bad, self.binding)
        for bad in (None, 'x' * 64, '0' * 63, self.binding + '\n'):
            with self.assertRaises(ValueError):
                login.save(self.path, self.password, bad)
        self.assertFalse(self.path.exists())

    def test_mode_and_ownership(self):
        self.root.chmod(0o750)
        with self.assertRaisesRegex(ValueError, '0700'):
            self.save()
        self.root.chmod(0o700)
        self.save()
        self.root.chmod(0o755)
        with self.assertRaisesRegex(ValueError, '0700'):
            login.load(self.path, self.binding)
        self.root.chmod(0o700)
        with patch.object(login.os, 'geteuid', return_value=os.geteuid() + 1):
            with self.assertRaisesRegex(ValueError, '0700'):
                login.load(self.path, self.binding)
        with patch.object(login.os, 'geteuid', side_effect=[os.geteuid(), os.geteuid() + 1]):
            with self.assertRaisesRegex(ValueError, '0600'):
                login.load(self.path, self.binding)
        for mode in (0o640, 0o604, 0o700, 0o4600):
            self.path.chmod(mode)
            with self.assertRaisesRegex(ValueError, '0600'):
                login.load(self.path, self.binding)

    def test_no_links_or_special_files(self):
        self.save()
        alias = self.root / 'alias'
        alias.symlink_to(self.path)
        with self.assertRaises(ValueError):
            login.load(alias, self.binding)
        with self.assertRaises(FileExistsError):
            login.save(alias, self.password, self.binding)
        alias.unlink()
        alias.hardlink_to(self.path)
        with self.assertRaises(ValueError):
            login.load(self.path, self.binding)
        alias.unlink()
        os.mkfifo(alias, mode=0o600)
        with self.assertRaises(ValueError):
            login.load(alias, self.binding)
        alias.unlink()
        alias.symlink_to(self.root, target_is_directory=True)
        with self.assertRaises(ValueError):
            login.load(alias / self.path.name, self.binding)
        with self.assertRaises(ValueError):
            login.save(alias / 'new', self.password, self.binding)
        self.assertFalse((self.root / 'new').exists())

    def test_reject_malformed_data_without_leaks(self):
        self.save()
        record = json.loads(self.path.read_text())
        duplicate = json.dumps(record)[:-1] + ', "password": "' + self.password + '"}'
        for bad in [b'', b'[]', b'\xff', b'x' * 513, duplicate.encode(),
                    json.dumps({'password': self.password}).encode(),
                    json.dumps(dict(record, password=self.password + '!')).encode(),
                    json.dumps(dict(record, binding='invalid')).encode(),
                    json.dumps(dict(record, extra=self.password)).encode()]:
            self.path.write_bytes(bad)
            with self.assertRaises(ValueError) as raised:
                login.load(self.path, self.binding)
            self.assertNotIn(self.password, str(raised.exception))
            self.assertNotIn(self.binding, str(raised.exception))


if __name__ == '__main__':
    unittest.main()
