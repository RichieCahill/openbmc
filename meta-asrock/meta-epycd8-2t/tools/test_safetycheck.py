"""Check the evidence accepted by the disposable hardware-update tests."""
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

import safetycheck as sc


class SafetyChecks(unittest.TestCase):
    def test_first_boot_only_allows_environment_and_writable_data(self):
        layout = {'flash_bytes': 12, 'partitions': {
            'u-boot-env': {'offset_bytes': 2}, 'kernel': {'offset_bytes': 4},
            'rwfs': {'offset_bytes': 10}}}
        with patch.object(sc.sizecheck, 'layout', return_value=layout):
            original = bytes(12)
            self.assertFalse(sc.check_first_boot(original, original))
            for i in range(12):
                running = bytearray(original)
                running[i] = 1
                if i in (2, 3, 10, 11):
                    self.assertEqual(sc.check_first_boot(original, running), i in (2, 3))
                else:
                    with self.assertRaisesRegex(RuntimeError, 'First boot'):
                        sc.check_first_boot(original, running)
            with self.assertRaisesRegex(RuntimeError, 'First boot'):
                sc.check_first_boot(original, original[:-1])

    def test_expected_rejection_must_be_unique_and_specific(self):
        vm, client = Mock(), Mock()
        vm.poll.return_value = None
        client.request.return_value = 200, {'FirmwareVersion': '1.5.99'}
        boot = b'U-Boot 20\nEPYCD8_PANEL ready\nEPYCD8_THERMAL supervising\n'
        reason = b'ERROR: EPYCD8_UPDATE host not off or panel busy\n'
        failed = b'Flash update failed to flash these images:\n'
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)

            def check(lines, expected=True, reboot=True, hardware=True):
                (work / 'serial.log').write_bytes(boot + lines + boot)
                return sc.rf.wait_boot(vm, work, client, '1.5.99', reboot, hardware,
                                       expect_blocked_flash=expected)

            self.assertIn(reason, check(reason + failed))
            for lines in (b'', reason, failed, reason * 2 + failed, reason + failed * 2,
                          reason + failed + b'Kernel panic'):
                with self.assertRaises(RuntimeError):
                    check(lines)
            for key in ('expected', 'hardware', 'reboot'):
                with self.assertRaises(RuntimeError):
                    check(reason + failed, **{key: False})

    def test_manager_flags_and_action_targets_must_match(self):
        client = Mock()
        info = {'ThermalTrip': True, 'UpdatePending': False, 'ShutdownUnconfirmed': False}
        actions = {'#EPYCD8.' + name: {'target': sc.rf.MANAGER + '/Actions/Oem/EPYCD8.' + name}
                   for name in sc.ACTIONS}
        client.get.return_value = {'Oem': {'EPYCD8': info}, 'Actions': {'Oem': actions}}
        sc.status(client, False, True)
        for key in info:
            info[key] = not info[key]
            with self.assertRaisesRegex(RuntimeError, 'Unexpected safety state'):
                sc.status(client, False, True)
            info[key] = not info[key]
        actions['#EPYCD8.CancelUpdate']['target'] = '/wrong'
        with self.assertRaisesRegex(RuntimeError, 'Missing maintenance action'):
            sc.status(client, False, True)


if __name__ == '__main__':
    unittest.main()
