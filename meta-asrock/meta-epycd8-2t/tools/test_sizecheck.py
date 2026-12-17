"""Offline size checker tests. The synthetic components are never executed."""
from contextlib import redirect_stdout
import io
import json
from pathlib import Path
import runpy
import struct
import sys
import tempfile
import unittest
from unittest.mock import patch

import sizecheck


class SizeCheckTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.deploy = Path(folder.name)
        self.image = self.deploy / 'image-bmc'
        self.files = {name: self.deploy / ('image-' + name) for name in sizecheck.COMPONENTS}
        self.files['u-boot'].write_bytes(b'U-Boot test')
        tags = b'kernel-1\0ramdisk-1\0fdt-aspeed-bmc-asrock-epycd8-2t.dtb\0'
        self.files['kernel'].write_bytes(struct.pack('>II', 0xd00dfeed, 40 + len(tags)) + bytes(32) + tags)
        fs = bytearray(96)
        fs[:4], fs[20], fs[40] = b'hsqs', 4, 96
        self.files['rofs'].write_bytes(fs)
        self.files['rwfs'].write_bytes(b'')

    def assemble(self):
        # Independent offsets from openbmc-flash-layout.dtsi.
        with self.image.open('wb') as out:
            out.write(b'\xff' * (32 << 20))
            for name, offset in zip(sizecheck.COMPONENTS, [0, 0x80000, 0x4c0000, 0x1c00000]):
                out.seek(offset)
                out.write(self.files[name].read_bytes())

    def cli(self, *args, expected=0):
        with redirect_stdout(io.StringIO()) as out:
            self.assertEqual(sizecheck.main(list(map(str, args))), expected)
        return json.loads(out.getvalue())

    def test_layout_only_does_not_claim_fit(self):
        with (patch.object(sys, 'argv', ['sizecheck.py', '--layout']),
              redirect_stdout(io.StringIO()) as out, self.assertRaises(SystemExit) as exit_status):
            runpy.run_path(sizecheck.__file__, run_name='__main__')
        self.assertEqual(exit_status.exception.code, 0)
        result = json.loads(out.getvalue())
        self.assertEqual(result['result'], 'budget_only')
        self.assertFalse(result['image_verified'])
        self.assertEqual(result['flash_bytes'], 32 << 20)
        self.assertEqual([p['capacity_bytes'] // 1024 for p in result['partitions'].values()],
                         [384, 128, 4352, 23808, 4096])

    def test_legacy_links_and_pristine_overlay(self):
        self.assemble()
        target = self.image.rename(self.deploy / 'test.static.mtd')
        self.image.symlink_to(target.name)
        report = self.cli(self.deploy)
        self.assertEqual(report['result'], 'image_fits')
        self.assertTrue(report['image_verified'])
        self.assertEqual(report['partitions']['rwfs']['size_bytes'], 0)
        self.assertEqual(report['partitions']['rofs']['headroom_bytes'], 23808 * 1024 - 96)
        self.assertEqual(len(report['image']['sha256']), 64)

    def test_check_components_before_assembly_and_reject_one_byte_overflow(self):
        self.files['rwfs'].write_bytes(b'\x85\x19\x03\x20')
        with self.files['kernel'].open('r+b') as fit:
            fit.truncate(4352 * 1024)
        report = self.cli('--components', *self.files.values())
        self.assertEqual(report['result'], 'components_fit')
        self.assertFalse(report['image_verified'])
        self.assertEqual(report['partitions']['kernel']['headroom_bytes'], 0)
        for name, capacity in zip(self.files, [384, 4352, 23808, 4096]):
            with self.files[name].open('r+b') as f:
                f.truncate(capacity * 1024 + 1)
        report = self.cli('--components', *self.files.values(), expected=1)
        self.assertEqual(len(report['errors']), 4)
        for name in self.files:
            self.assertIn(f'{name}: 1 B over budget', report['errors'])

    def test_missing_artifacts_erased_image_and_unexpected_formats(self):
        self.image.write_bytes(b'\xff' * (32 << 20))
        report = self.cli(self.deploy, expected=1)
        self.assertFalse(report['image_verified'])
        self.assertIn('kernel: deployed bytes differ from component', report['errors'])
        self.files['rwfs'].unlink()
        self.image.write_bytes(b'short')
        self.files['kernel'].write_bytes(self.files['kernel'].read_bytes().replace(b'epycd8', b'xxxxxx'))
        self.files['u-boot'].write_bytes(b'')
        self.files['rofs'].write_bytes(self.files['rofs'].read_bytes()[:-1])
        report = self.cli(self.deploy, expected=1)
        self.assertEqual(len(report['errors']), 5)
        self.assertIn('image-bmc: expected exactly 32 MiB', report['errors'])
        with self.assertRaisesRegex(ValueError, 'JFFS2'):
            sizecheck.check_header('rwfs', b'\xff' * 128)

    def test_padding_environment_and_oversized_image(self):
        self.assemble()
        with self.image.open('r+b') as raw:
            for offset in [0x60000, 0x7ffff, 0x4bffff, 0x1bfffff, 0x1ffffff]:
                raw.seek(offset)
                raw.write(b'\0')
        report = self.cli(self.deploy, expected=1)
        self.assertEqual(len(report['errors']), 4)
        self.assertIn('u-boot-env: expected erased 0xff padding', report['errors'])
        with self.image.open('ab') as raw:
            raw.write(b'X')
        self.assertIn('image-bmc: 1 B over budget', self.cli(self.deploy, expected=1)['errors'])

    def test_nonregular_or_changing_artifact_is_rejected(self):
        with self.assertRaisesRegex(ValueError, 'regular'):
            sizecheck.read_artifact(self.deploy, {})
        with patch.object(Path, 'open', return_value=io.BytesIO(b'changed')):
            with self.assertRaisesRegex(ValueError, 'changed'):
                sizecheck.read_artifact(self.files['u-boot'], {'capacity_bytes': 384 * 1024})


if __name__ == '__main__':
    unittest.main()
