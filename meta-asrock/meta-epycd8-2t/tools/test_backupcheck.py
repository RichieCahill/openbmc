"""Synthetic AMI reads for the offline comparison tool. No hardware required."""
from hashlib import sha256
import json
import os
from pathlib import Path
import struct
import tempfile
import unittest
from unittest.mock import patch
import zlib

import backupcheck as backup


def uimage():
    body = b'mock filesystem or kernel'
    header = bytearray(64)
    struct.pack_into('>7I', header, 0, 0x27051956, 0, 0, len(body), 0, 0, zlib.crc32(body))
    struct.pack_into('>I', header, 4, zlib.crc32(header))
    return header + body


def fixture():
    image = bytearray(32 << 20)
    config = bytearray(0xf0000)
    struct.pack_into('<HHI', config, 12, 0x1985, 0xe001, 48)
    crc = zlib.crc32(config[12:20], 0xffffffff) ^ 0xffffffff
    struct.pack_into('<I', config, 20, crc)
    config[48:55] = b'private'
    for offset, name, start, payload in (
        (0x3ff00, b'boot', 0, b'U-Boot test'),
        (0x50000, b'conf', 0x60000, config),
        (0x150000, b'conf', 0x160000, config),
        (0x250000, b'root', 0x260000, uimage()),
        (0x1560000, b'osimage', 0x1560040, uimage()),
        (0x1800000, b'www', 0x1810000, b'\x45\x3d\xcd\x28'),
        (0x1ff0000, b'ast2500e', 0x1ff0040, b'FW_VERSION'),
    ):
        header = bytearray(64)
        struct.pack_into('<8sBBH', header, 0, b'$MODULE$', 1, 8, 64)
        struct.pack_into('<8s', header, 24, name)
        struct.pack_into('<II', header, 36, start, len(payload))
        header[62:] = b'\xaa\x55'
        header[23] = -sum(header) & 255
        image[offset:offset + 64] = header
        image[start:start + len(payload)] = payload
    return image


class BackupTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name)
        self.a, self.b = self.path / 'one', self.path / 'two'

    def test_comparison_discloses_no_contents_or_recovery_claim(self):
        data = fixture()
        self.a.write_bytes(data)
        self.b.write_bytes(data)
        result = backup.check(self.a, self.b)
        self.assertEqual(result['sha256'], sha256(data).hexdigest())
        self.assertEqual([c['offset_bytes'] for c in result['configuration_regions']],
                         [0x60000, 0x160000])
        self.assertFalse(result['independent_reads_verified'])
        self.assertFalse(result['board_identity_verified'])
        self.assertFalse(result['restore_tested'])
        self.assertNotIn('private', json.dumps(result))
        self.assertEqual(self.a.read_bytes(), data)
        self.assertEqual(self.b.read_bytes(), data)
        with self.b.open('r+b') as out:
            out.seek(-1, 2)
            out.write(b'x')
        with self.assertRaisesRegex(ValueError, 'differ'):
            backup.check(self.a, self.b)

    def test_reject_same_inode_nonregular_and_wrong_size_before_open(self):
        with self.a.open('wb') as stream:
            stream.truncate(32 << 20)
        self.b.hardlink_to(self.a)
        with patch.object(backup, '_read') as reader:
            for second in (self.a, self.b):
                with self.assertRaisesRegex(ValueError, 'separate'):
                    backup.check(self.a, second)
            self.b.unlink()
            self.b.symlink_to(self.a)
            with self.assertRaisesRegex(ValueError, 'separate'):
                backup.check(self.a, self.b)
            self.b.unlink()
            os.mkfifo(self.b)
            for second in (self.path, self.b):
                with self.assertRaisesRegex(ValueError, 'regular'):
                    backup.check(self.a, second)
            self.b.unlink()
            self.b.write_bytes(b'partial')
            with self.assertRaisesRegex(ValueError, '32 MiB'):
                backup.check(self.a, self.b)
            reader.assert_not_called()

    def test_reject_changed_file(self):
        for path in (self.a, self.b):
            with path.open('wb') as stream:
                stream.truncate(32 << 20)
        with patch.object(backup, '_read') as reader:
            def mutate(path, _):
                if path == self.b:
                    self.a.write_bytes(b'changed')
                return b'same'
            reader.side_effect = mutate
            with self.assertRaisesRegex(ValueError, '32 MiB|changed'):
                backup.check(self.a, self.b)

    def test_reject_repeated_data_and_lab_layout(self):
        for pattern in (b'\x00', b'\xff', bytes(range(256))):
            with self.assertRaisesRegex(ValueError, 'Repeated'):
                backup._inspect(pattern * ((32 << 20) // len(pattern)))
        image = fixture()
        image[0x80000:0x80004] = bytes.fromhex('d00dfeed')
        image[0x4c0000:0x4c0004] = b'hsqs'
        with self.assertRaisesRegex(ValueError, 'OpenBMC'):
            backup._inspect(image)

    def test_reject_factory_and_flag_vendor_default_regions(self):
        image = fixture()
        with patch.object(backup, 'VENDOR_SHA256', sha256(image).hexdigest()):
            with self.assertRaisesRegex(ValueError, 'distribution'):
                backup._inspect(image)
        with patch.object(backup, 'VENDOR_CONF', sha256(image[0x60000:0x150000]).hexdigest()):
            image[0x160030] ^= 1
            result = backup._inspect(image)
            self.assertIn('vendor update', result['warning'])
            regions = result['configuration_regions']
            self.assertEqual([region['matches_vendor_defaults'] for region in regions], [True, False])

    def test_reject_damage_in_either_read_even_when_both_match(self):
        image = fixture()
        for offset, error in [(0x50017, 'header'), (0x15003f, 'header'),
                              (0x60014, 'JFFS2'), (0x160014, 'JFFS2'),
                              (0x260004, 'uImage'), (0x1560080, 'uImage'),
                              (0x1810000, 'www'), (0x1ff0040, 'ast2500e')]:
            with self.subTest(offset=offset), self.assertRaisesRegex(ValueError, error):
                image[offset] ^= 1
                backup._inspect(image)
            image[offset] ^= 1


if __name__ == '__main__':
    unittest.main()
