"""Host-side checks for Redfish and serial evidence from the simulated host."""
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

import fullpower as power


BOOT = b'U-Boot 2026.01\r\nEPYCD8_OPENBMC_LAB\r\nEPYCD8_SIM_HOST ready\r\n'
SIGNALS = {
    'On': b'EPYCD8_SIM_POWER on\r\nEPYCD8_SIM_POST_COMPLETE\r\n',
    'ForceRestart': b'EPYCD8_SIM_RESET\nEPYCD8_SIM_POST_COMPLETE\n',
    'ForceOff': b'EPYCD8_SIM_POWER off\n',
}


class FullPowerTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.work = Path(temp.name)
        self.serial = self.work / 'serial.log'
        self.serial.write_bytes(BOOT)
        clock = patch.object(power, 'time')
        self.clock = clock.start()
        self.addCleanup(clock.stop)
        self.clock.monotonic.side_effect = range(0, 1000, 20)
        self.client = Mock()
        self.client.request.side_effect = self.act
        self.client.get.side_effect = [
            {'PowerState': state} for state in ('Off', 'On', 'On', 'Off')]
        self.signals = SIGNALS.copy()
        self.requests = []

    def act(self, path, body):
        self.assertEqual(path, '/redfish/v1/Systems/system/Actions/ComputerSystem.Reset')
        action = json.loads(body)['ResetType']
        self.requests.append(action)
        with self.serial.open('ab') as stream:
            stream.write(self.signals[action])
        return 204, {}

    def exercise(self):
        return power.exercise_power(self.client, self.work)

    def test_lag_and_host_reset(self):
        self.client.get.side_effect = [{}] + [
            {'PowerState': state} for state in
            ('Off', 'PoweringOn', 'On', 'On', 'PoweringOff', 'Off')]
        result = self.exercise()
        self.assertEqual(self.requests, ['On', 'ForceRestart', 'ForceOff'])
        self.assertEqual(result['power_states'], ['Off', 'On', 'On', 'Off'])
        self.assertFalse(result['physical_hardware_tested'])
        self.assertEqual(self.clock.sleep.call_count, 3)
        self.assertTrue(all(call.args == (power.SYSTEM,) for call in self.client.get.call_args_list))
        json.dumps(result)

    def test_missing_or_stale_ready_marker_never_contacts_client(self):
        for log in (b'', power.LAB, power.READY + b'\n', BOOT + b'U-Boot 2026\n' + power.LAB,
                    BOOT.replace(b'ready', b'readyish'), BOOT + b'Kernel panic'):
            self.serial.write_bytes(log)
            with self.assertRaises(RuntimeError):
                self.exercise()
        self.assertEqual(self.client.mock_calls, [])

    def test_wait_for_serial_after_http_success(self):
        self.signals['On'] = b'EPYCD8_SIM_POWER on\r\n'
        self.client.get.side_effect = [
            {'PowerState': state} for state in ('Off', 'On', 'On', 'On', 'Off')]

        def finish_post(_):
            with self.serial.open('ab') as stream:
                stream.write(b'EPYCD8_SIM_POST_COMPLETE\r\n')

        self.clock.sleep.side_effect = finish_post
        self.exercise()
        self.clock.sleep.assert_called_once()

    def test_refuse_unexpected_initial_state(self):
        self.client.get.side_effect = [{'PowerState': 'On'}]
        with self.assertRaisesRegex(RuntimeError, 'newly booted'):
            self.exercise()
        self.client.request.assert_not_called()

    def test_redfish_rejection_is_fatal(self):
        self.client.request.side_effect = None
        self.client.request.return_value = (403, {})
        with self.assertRaisesRegex(RuntimeError, 'HTTP 403'):
            self.exercise()
        self.client.request.assert_called_once()

    def test_success_and_stale_console_do_not_count_as_reset(self):
        self.serial.write_bytes(BOOT + SIGNALS['ForceRestart'])
        self.signals['ForceRestart'] = b''
        self.client.get.side_effect = [{'PowerState': 'Off'}] + [{'PowerState': 'On'}] * 6
        with self.assertRaisesRegex(RuntimeError, 'No confirmation for ForceRestart'):
            self.exercise()

    def test_wrong_order_or_new_boot_fails(self):
        self.signals['On'] = SIGNALS['ForceRestart']
        with self.assertRaisesRegex(RuntimeError, 'Unexpected simulated events'):
            self.exercise()
        self.signals['On'] = BOOT + SIGNALS['On']
        self.client.get.side_effect = [{'PowerState': 'Off'}, {'PowerState': 'On'}]
        with self.assertRaisesRegex(RuntimeError, 'restarted'):
            self.exercise()

    def test_correct_console_requires_matching_redfish(self):
        self.client.get.side_effect = None
        self.client.get.return_value = {'PowerState': 'Off'}
        with self.assertRaisesRegex(RuntimeError, 'No confirmation for On'):
            self.exercise()
