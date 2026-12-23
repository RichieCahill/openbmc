"""Verify the host-side KCS3 state machine with simulated bridge replies."""
import unittest
from unittest.mock import Mock, patch

import kcscheck as kcs


RESPONSE = bytes([0x1c, 1, 0, 19, 1, 0x85, 0x10, 2, 0xbf, 1, 2, 3, 4, 5, 6, 7, 8, 9])


class KcsCheckTests(unittest.TestCase):
    def setUp(self):
        self.stream = object()
        self.io = Mock()
        self.io.readline.return_value = b'OK\n'
        self.io.write.side_effect = self.select
        self.now = 0
        self.commands = []
        self.reply = list(RESPONSE)
        self.next_command = 0
        self.status = 4  # preserve SMS_ATN across the transaction
        self.clocks = self.mock(kcs, 'time')
        self.clocks.monotonic.side_effect = lambda: self.now
        self.clocks.sleep.side_effect = self.tick
        self.registers = {0x1e789000: 0x80, 0x1e789010: 4, 0x1e789008: 8,
                          0x1e789014: 12, 0x1e789018: 0xa2}
        self.mock(kcs.pincheck, 'read32').side_effect = lambda _, addr: self.registers[addr]
        self.monitor = self.mock(kcs.bootcheck, 'qmp')
        self.monitor.side_effect = self.qmp

    def mock(self, owner, attr):
        change = patch.object(owner, attr)
        self.addCleanup(change.stop)
        return change.start()

    def tick(self, seconds):
        self.now += max(1, seconds)

    def select(self, data):
        self.assertEqual(data, f'writel 0x1e789044 {self.status ^ 8:#x}\n'.encode())
        self.status ^= 8

    def qmp(self, stream, method, *, path, property, value=None):
        self.assertIs(stream, self.stream)
        self.assertEqual(path, '/machine/soc/lpc')
        if method == 'qom-get':
            if property == 'str3':
                return self.status
            self.assertEqual(property, 'odr3')
            self.assertEqual(self.status & 3, 1)
            self.status &= ~1
            return self.byte
        self.assertEqual((method, property), ('qom-set', 'idr3'))
        self.assertFalse(self.status & 3)
        self.commands.append((bool(self.status & 8), value))
        self.next_command += 1
        if self.next_command < 4:
            self.byte = 0
            self.status = 0x85 | (self.status & 8)
        elif self.reply:
            self.status = 0x45
            self.byte = self.reply.pop(0)
        else:
            self.status = 5
            self.byte = 0

    def test_get_device_id_only(self):
        result = kcs.verify(self.stream, self.io)
        self.assertEqual(result['device_id'], 19)
        self.assertEqual(result['completion_code'], 0)
        self.assertFalse(result['bmc_available'])
        self.assertFalse(result['physical_host_interface_tested'])
        self.assertEqual(self.commands, [(True, 0x61), (False, 0x18), (True, 0x62), (False, 1)]
                         + [(False, 0x68)] * len(RESPONSE))
        self.assertEqual(self.io.write.call_count, 4)
        self.assertEqual(self.status, 4)

    def test_disabled_channel_or_wrong_address_never_sends(self):
        for address in self.registers:
            with self.subTest(address=address), patch.dict(self.registers, {address: 0}):
                with self.assertRaises((RuntimeError, TimeoutError)):
                    kcs.verify(self.stream, self.io)
                self.monitor.assert_not_called()

    def test_failed_command_select_never_sends(self):
        self.io.write.side_effect = None
        with self.assertRaisesRegex(RuntimeError, 'selection failed'):
            kcs.verify(self.stream, self.io)
        self.assertFalse(self.commands)

    def test_reject_busy_or_invalid_status(self):
        for status in (0x81, 0x42, 0x02, 0xc0, 0x100, True):
            with self.subTest(status=status), self.assertRaises(RuntimeError):
                self.status = status
                kcs.verify(self.stream, self.io)
        self.assertFalse(self.commands)

    def test_error_and_reply_timeout(self):
        for state, error in [(0xc0, RuntimeError), (0x82, TimeoutError)]:
            self.monitor.side_effect = [0, 8, {}, *([state] * 40)]
            self.status = 0
            with self.subTest(state=state), self.assertRaises(error):
                kcs.verify(self.stream, self.io)

    def test_bad_device_replies(self):
        for response, why in ((b'\x1c\x01\xc1', 'completion code 0xc1'),
                              (b'\x1c\x01\x00', 'payload'), (RESPONSE[1:], 'header'),
                              (RESPONSE + b'\0', 'Oversized'),
                              (RESPONSE[:7] + b'\x51' + RESPONSE[8:], 'IPMI version')):
            self.status = 4
            self.next_command = 0
            self.reply = list(response)
            with self.subTest(why=why), self.assertRaisesRegex(RuntimeError, why):
                kcs.verify(self.stream, self.io)


if __name__ == '__main__':
    unittest.main()
