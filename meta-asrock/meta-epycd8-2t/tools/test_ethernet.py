"""Guard against a late MAC override masking failed factory-slot selection."""
from pathlib import Path
import tempfile
import unittest

import ethernet
import pincheck


class EthernetTests(unittest.TestCase):
    def test_mac_source_and_decoys(self):
        for case in ethernet.CASES:
            with self.subTest(case=case), tempfile.TemporaryDirectory() as tmp:
                work = Path(tmp)
                cow = work / 'etc'
                mac = ethernet.provision(work, cow, case)
                self.assertEqual(int(mac[:2], 16) & 3, 2)
                link = cow / 'systemd/network/10-epycd8-lab.link'
                self.assertEqual(link.exists(), case != 'valid')
                if link.exists():
                    self.assertIn(f'MACAddress={mac}\n', link.read_text())
                args = ethernet.qemu_args(work)
                if case == 'absent':
                    self.assertFalse(args)
                    continue
                self.assertIn('writable=off', args[-1])
                self.assertIn('aspeed.i2c.bus.7,address=0x51', args[-1])
                self.assertIn('snapshot=on', args[1])
                data = (work / ethernet.EEPROM).read_bytes()
                self.assertEqual(len(data), 16384)
                self.assertNotEqual(mac, data[:6].hex(':'))
                self.assertNotEqual(mac, data[0x3f88:0x3f8e].hex(':'))
                slot = data[0x3f80:0x3f86]
                if case == 'valid':
                    self.assertEqual(mac, slot.hex(':'))
                elif case == 'erased':
                    self.assertEqual(slot, b'\xff' * 6)
                elif case == 'zero':
                    self.assertEqual(slot, bytes(6))
                else:
                    self.assertEqual(slot[0] & 1, 1)

    def test_evidence_must_come_from_current_boot(self):
        mac = '02:11:22:33:44:55'
        phy = (b'RTL8211E Gigabit Ethernet 1e660000.ethernet--1:00: attached PHY driver\r\n'
               b'EPYCD8: preserving RTL8211E strap delays\r\n')
        good = (b'U-Boot 2019\r\nEPYCD8_ETH0 eeprom\r\n'
                b'ftgmac100 1e660000.ethernet: Read MAC address ' + mac.encode() + b' from chip\r\n' + phy)
        fallback = (b'U-Boot 2019\r\nEPYCD8_ETH0 fallback\r\n'
                    b'ethernet@1e660000 (eth0) using random MAC address\r\n' + phy)
        ethernet.verify(good, 'valid', mac)
        ethernet.verify(fallback, 'erased', mac)
        for invalid in (good + fallback, good + b'U-Boot 2019\r\n', good.replace(b'44:55', b'44:56'),
                        good.replace(b'RTL8211E', b'generic'), good.replace(b'preserving', b'changing'),
                        good.replace(b'eeprom', b'fallback')):
            with self.assertRaises(RuntimeError):
                ethernet.verify(invalid, 'valid', mac)
        with self.assertRaises(RuntimeError):
            ethernet.verify(fallback + good, 'absent', mac)


class PanelTests(unittest.TestCase):
    def test_sd2_outputs_and_pass_through_changes_fail(self):
        original = {'sd2_selected': False, 'gpio_d0_d3_outputs': 0,
                    'bank_d_passthrough': False, 'pair_select_d0_d2': 0}
        pincheck.check_sample('boot', original.copy(), original)
        for key, value in [('sd2_selected', True), ('bank_d_passthrough', True),
                           ('pair_select_d0_d2', 1), ('pair_select_d0_d2', 2),
                           ('gpio_d0_d3_outputs', 2), ('gpio_d0_d3_outputs', 8)]:
            with self.subTest(key=key, value=value), self.assertRaises(RuntimeError):
                pincheck.check_sample('boot', {**original, key: value}, original)
