"""Reject stale boot diagnostics, unexpected pin routing and unsafe watchdog setup."""

from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import coolingcheck


BOOT = (b'U-Boot 2019.04\nEPYCD8_COOLING early PWM unconfirmed\nStarting kernel ...\n'
        b'EPYCD8_COOLING PWM0-3 register guard active\n'
        b'EPYCD8_COOLING PWM readback unavailable, retry in 30 s\n'
        b'Watchdog running with a hardware timeout of 2min.\n')


class CoolingCheckTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.work = Path(directory.name)
        self.serial = self.work / 'serial.log'
        self.serial.write_bytes(BOOT)
        self.regs = {0x1e6e2004: 0xff0ea4d8, 0x1e6e2088: 0xc300000f, 0x1e6e2090: 0x210005,
                     0x1e6e2094: 0x4000, 0x1e785004: 120_000_000, 0x1e78500c: 0x13}
        reader = patch.object(coolingcheck.pincheck, 'read32')
        self.addCleanup(reader.stop)
        reader.start().side_effect = lambda stream, addr: self.regs[addr]

    def test_expected_settings_and_missing_hardware(self):
        result = coolingcheck.verify(self.work, None)
        self.assertTrue(result['kernel_register_guard'])
        self.assertEqual(result['watchdog_timeout_seconds'], 120)
        self.assertFalse(result['pwm_readback_available'])
        self.assertFalse(result['physical_cooling_tested'])

    def test_reject_stale_or_repeated_diagnostics(self):
        for bad in (b'U-Boot 2019.04\n', BOOT.replace(b'early PWM', b'early FAN'),
                    BOOT.replace(b'guard active', b'off'), BOOT.replace(b'2min', b'1min'),
                    BOOT + b'EPYCD8_COOLING PWM readback unavailable, retry in 30 s\n'):
            self.serial.write_bytes(BOOT + bad)
            with self.assertRaises(RuntimeError):
                coolingcheck.verify(self.work, None)

    def test_bad_mux_or_watchdog(self):
        for address, invalid in [(0x1e6e2004, 1 << 9), (0x1e6e2088, 14), (0x1e6e2090, 32),
                                 (0x1e6e2094, 1), (0x1e785004, 15_000_000),
                                 (0x1e78500c, 0x12), (0x1e78500c, 0x33), (0x1e78500c, 0x1b)]:
            with self.subTest(address=address, invalid=invalid), patch.dict(self.regs, {address: invalid}):
                with self.assertRaises(RuntimeError):
                    coolingcheck.verify(self.work, None)


if __name__ == '__main__':
    unittest.main()
