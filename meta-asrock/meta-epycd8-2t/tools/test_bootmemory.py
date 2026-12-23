"""Reject stale boot reports, inconsistent ECC and overlapping memory regions."""
import hashlib
import unittest
from unittest.mock import patch

import bootmemory


BOOT = b"""U-Boot 2019.04
Model: ASRock Rack EPYCD8-2T (board lab)
DRAM:  170 MiB (capacity:256 MiB, VGA:64 MiB, ECC:on, ECC size:170 MiB)
   Loading Ramdisk to 88862000, end 889951a4 ... OK
   Loading Device Tree to 88858000, end 88861d6b ... OK
Starting kernel ...
[    0.0] OF: reserved mem: 0x86000000..0x887fffff (40960 KiB) map reusable jpegbuffer
[    0.1] Memory: 119904K/174080K available (6144K kernel code)
[    1.2] aspeed-video 1e700000.video: assigned reserved memory node jpegbuffer
"""


class MemoryTests(unittest.TestCase):
    def test_bootloader_layout_and_mutations(self):
        # Exercise boundary checks without including a bootloader in the tests.
        header = bytes.fromhex('373c50537fd458f8')
        tables = header + bytes(4 * 17 * 4 - len(header))
        code = bytes(0xf44 - 0x474)
        raw = tables + code
        with (patch.object(bootmemory, 'TABLES', hashlib.sha256(tables).hexdigest()),
              patch.object(bootmemory, 'PRETRAIN', hashlib.sha256(code).hexdigest())):
            self.assertEqual(bootmemory.verify_uboot(b'1234' + raw)['timing_tables_matched'], 4)
            for invalid in (b'', raw + header, b'x' + raw, raw[:-1],
                            tables[:-1] + b'x' + code, tables + b'x' + code[1:]):
                with self.assertRaises(RuntimeError):
                    bootmemory.verify_uboot(invalid)

    def test_controller_readback(self):
        registers = {0: 0, 4: 0x1008088d, 0x54: 0xa900000, 0x70: 0x1400}
        with patch.object(bootmemory.pincheck, 'read32') as read:
            read.side_effect = lambda _, addr: registers[addr - 0x1e6e0000]
            self.assertEqual(bootmemory.verify_controller(None)['ecc_range_mib'], 170)
            for offset, bit in [(0, 0), (4, 0), (4, 3), (4, 7), (4, 11), (0x54, 20),
                                (0x70, 0), (0x70, 10), (0x70, 12), (0x70, 13)]:
                with (self.subTest(offset=offset, bit=bit), self.assertRaises(RuntimeError),
                      patch.dict(registers, {offset: registers[offset] ^ (1 << bit)})):
                    bootmemory.verify_controller(None)

    def test_only_current_boot(self):
        result = bootmemory.verify(b'U-Boot 2019.04\nDRAM: invalid\n' + BOOT.replace(b'\n', b'\r\n'))
        self.assertEqual(result['linux_mib'], 170)
        self.assertEqual(result['video_cma_start'], '0x86000000')
        self.assertFalse(result['physical_dram_tested'])
        for invalid in (b'U-Boot 2019.04', BOOT.replace(b'Starting kernel', b'missing'),
                        BOOT.replace(b'EPYCD8-2T', b'EVB'), BOOT + b'EPYCD8 ECC initialization failed'):
            with self.assertRaises(RuntimeError):
                bootmemory.verify(BOOT + invalid)
        with self.assertRaises(RuntimeError):
            bootmemory.verify(BOOT.split(b'\n', 1)[1])

    def test_reject_wrong_budget_or_video_binding(self):
        for key, wrong in [(b'ECC:on', b'ECC:off'), (b'size:170', b'size:169'),
                           (b'VGA:64', b'VGA:8'), (b'174080K', b'196608K'),
                           (b'assigned reserved', b'no reserved'), (b'40960 KiB', b'8192 KiB')]:
            with self.subTest(key=key), self.assertRaises(RuntimeError):
                bootmemory.verify(BOOT + BOOT.replace(key, wrong))

    def test_reject_overlapping_or_out_of_bounds_memory(self):
        for key, wrong in [(b'88862000', b'88861000'), (b'88858000', b'887ff000'),
                           (b'88858000', b'7ffff000'), (b'889951a4', b'8aa00001'),
                           (b'0x86000000..0x887fffff', b'0x89000000..0x8b7fffff'),
                           (b'0x86000000..0x887fffff', b'0x86001000..0x88800fff')]:
            with self.subTest(wrong=wrong), self.assertRaises(RuntimeError):
                bootmemory.verify(BOOT.replace(key, wrong))


if __name__ == '__main__':
    unittest.main()
