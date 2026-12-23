"""Check the QEMU panel verifier against both good and broken guest traces."""
from concurrent.futures import Future
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, call, patch

import panelcheck as panel


BOOT = b'U-Boot 2019.04\r\n[ 0.97] EPYCD8_PANEL ready\r\nEPYCD8_OPENBMC_LAB\r\n'


def reply(status=204):
    request = Future()
    request.set_result((status, {}))
    return request


class PanelCheckTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.work = Path(tmp.name)
        self.console = self.work / 'serial.log'
        self.console.write_bytes(BOOT)
        self.now = 0.0
        self.clock = self.patch(panel, 'time')
        self.clock.monotonic.side_effect = lambda: self.now
        self.clock.sleep.side_effect = self.advance
        self.client = Mock()
        self.stream = object()

    def advance(self, seconds):
        self.now += seconds

    def patch(self, module, name):
        changer = patch.object(module, name)
        self.addCleanup(changer.stop)
        return changer.start()

    def test_held_boot_requires_low_input_and_disconnected_pairs(self):
        vm, stream = Mock(), Mock()
        vm.poll.return_value = None
        stream.readline.return_value = b'{"QMP": {}}'
        self.patch(panel.bootcheck, 'qmp')
        registers = {0x1e6e2090: 0, 0x1e6e2070: 0, 0x1e6e208c: 0,
                     0x1e780004: 0, 0x1e780000: 0}
        self.patch(panel.pincheck, 'read32').side_effect = lambda _, addr: registers[addr]
        self.console.write_bytes(b'Hit any key to stop autoboot\nStarting kernel\n'
                                 b'EPYCD8_PANEL unsafe initial route\n')
        for held, other in [('D0', 4), ('D2', 1)]:
            with self.subTest(held=held):
                registers[0x1e780000] = other << 24
                samples = panel.pincheck.inspect(vm, stream, self.console, held)
                self.assertEqual(samples['panel_refused'], samples['reset'])
                registers[0x1e780000] = 5 << 24
                with self.assertRaisesRegex(RuntimeError, 'expected a held'):
                    panel.pincheck.inspect(vm, stream, self.console, held)
        registers[0x1e6e208c] = 0x300
        with self.assertRaisesRegex(RuntimeError, 'disconnected pairs'):
            panel.pincheck.inspect(vm, stream, self.console, 'D2')

    def test_only_seed_qemu_panel_inputs(self):
        qmp = self.patch(panel.bootcheck, 'qmp')
        qmp.side_effect = [{}, True, {}, True, {}, False]
        panel.inputs(self.stream)
        expected = []
        for name, value in [('gpioD0', True), ('gpioD2', True), ('gpioAB1', False)]:
            expected.extend([call(self.stream, 'qom-set', path=panel.GPIO, property=name, value=value),
                             call(self.stream, 'qom-get', path=panel.GPIO, property=name)])
        self.assertEqual(qmp.call_args_list, expected)
        qmp.side_effect = [{}, False]
        with self.assertRaisesRegex(RuntimeError, 'gpioD0'):
            panel.inputs(self.stream)

    def test_reapply_buttons_only_in_second_bootloader(self):
        vm = Mock()
        vm.poll.return_value = None
        seed = self.patch(panel, 'inputs')
        log = self.patch(panel.fullpower, '_serial')
        log.side_effect = [BOOT, BOOT + b'U-Boot 2019.04']
        panel.reseed(vm, self.work, self.stream)
        seed.assert_called_once_with(self.stream)
        log.side_effect = [BOOT + b'U-Boot 2019.04\nStarting kernel']
        with self.assertRaisesRegex(RuntimeError, 'Missed U-Boot'):
            panel.reseed(vm, self.work, self.stream)
        seed.assert_called_once_with(self.stream)

    def test_wrong_guest_or_stale_marker_never_contacts_redfish(self):
        for boot in (b'', BOOT + b'U-Boot 2019.04\n', BOOT + panel.fullpower.READY,
                     BOOT.replace(b'ready', b'readyish'), BOOT + b'Kernel panic'):
            with self.subTest(boot=boot), self.assertRaises(RuntimeError):
                self.console.write_bytes(boot)
                panel.exercise(self.client, self.work, self.stream)
        self.assertFalse(self.client.mock_calls)

    def test_register_decoding_and_mux_guards(self):
        registers = {0x1e6e2090: 0, 0x1e6e2070: 0, 0x1e6e208c: 0xf00,
                     0x1e780004: 0, 0x1e780000: 0x05000000, 0x1e7801e4: 0}
        self.patch(panel.pincheck, 'read32').side_effect = lambda _, addr: registers[addr]
        panel._idle(self.stream)
        for reg, invalid in [(0x1e6e2090, 2), (0x1e6e2070, 1 << 21),
                             (0x1e6e208c, 0x100), (0x1e780004, 1 << 25), (0x1e780000, 0),
                             (0x1e7801e4, 1 << 25), (0x1e7801e4, 1 << 27)]:
            with self.subTest(reg=reg), patch.dict(registers, {reg: invalid}):
                with self.assertRaises(RuntimeError):
                    panel._idle(self.stream)

    def test_bad_pulses_fail_even_with_http_success(self):
        read = self.patch(panel, '_snapshot')
        for changed in ((3, 0, 5), (1, 8, 5), (2, 8, 5), (2, 2, 7), (3, 2, 5),
                        (2, 2, 5), (0, 2, 5)):
            with self.subTest(changed=changed), self.assertRaises(RuntimeError):
                read.return_value = changed
                panel._pulse(self.stream, reply(), 'On')
        read.side_effect = [(2, 2, 5), (3, 0, 5)]
        with self.assertRaisesRegex(RuntimeError, 'length'):
            panel._pulse(self.stream, reply(), 'On')
        read.side_effect = [(2, 2, 5)] * 50 + [(3, 0, 5)]
        with self.assertRaisesRegex(RuntimeError, 'drive high'):
            panel._pulse(self.stream, reply(), 'On')
        with self.assertRaisesRegex(RuntimeError, 'HTTP 403'):
            panel._pulse(self.stream, reply(403), 'On')

    def test_release_requires_restored_route_and_no_output(self):
        read = self.patch(panel, '_snapshot')
        for final in ((2, 0, 5), (3, 2, 7), (2, 2, 7)):
            start = self.now
            read.side_effect = lambda _: (2, 2, 5) if self.now - start < 1 else final
            with self.subTest(final=final), self.assertRaisesRegex(RuntimeError, 'handoff'):
                panel._pulse(self.stream, reply(), 'On')

    def test_force_off_must_wait_for_and_act_on_power_good(self):
        inject = self.patch(panel, '_inject')
        read = self.patch(panel, '_snapshot')
        for duration in (1, 10):
            start = self.now
            read.side_effect = lambda _: (2, 2, 5) if self.now - start < duration else (3, 0, 7)
            with self.subTest(duration=duration), self.assertRaisesRegex(RuntimeError, 'length'):
                panel._pulse(self.stream, reply(), 'ForceOff')
        inject.assert_called_once_with(self.stream, 'gpioAB1', False)

    def test_no_host_response_requires_ten_second_limit(self):
        inject = self.patch(panel, '_inject')
        good = self.patch(panel.bootcheck, 'qmp')
        good.return_value = True
        read = self.patch(panel, '_snapshot')
        for duration in (6, 12):
            start = self.now
            read.side_effect = lambda _: (2, 2, 5) if self.now - start < duration else (3, 0, 7)
            with self.subTest(duration=duration), self.assertRaises(RuntimeError):
                panel._pulse(self.stream, reply(), 'ForceOff', no_response=True)
        good.return_value = False
        with self.assertRaisesRegex(RuntimeError, 'loss of power-good'):
            panel._pulse(self.stream, reply(), 'ForceOff', no_response=True)
        inject.assert_not_called()

    def test_observe_low_while_redfish_is_pending(self):
        request = Future()
        read = self.patch(panel, '_snapshot')
        read.side_effect = [(2, 0, 5)] + [(2, 2, 5)] * 50 + [(2, 0, 7), (3, 0, 7)]
        self.assertEqual(panel._pulse(self.stream, request, 'On'), 1)
        self.assertFalse(request.done())

    def test_held_button_must_stay_routed_and_be_released_on_error(self):
        inject = self.patch(panel, '_inject')
        self.patch(panel, '_post').return_value = reply()
        self.patch(panel, '_snapshot').side_effect = [(3, 0, 4), (2, 2, 4)]
        with self.assertRaisesRegex(RuntimeError, 'pass-through'):
            panel._held_button(None, self.client, self.stream)
        self.assertEqual(inject.call_args_list, [call(self.stream, 'gpioD0', False),
                                                 call(self.stream, 'gpioD0', True)])

    def test_held_button_requires_explicit_conflict(self):
        self.patch(panel, '_inject')
        self.patch(panel, '_snapshot').return_value = (3, 0, 4)
        post = self.patch(panel, '_post')
        for status in (200, 204, 403, 500):
            post.return_value = reply(status)
            with self.subTest(status=status), self.assertRaisesRegex(RuntimeError, 'conflict'):
                panel._held_button(None, self.client, self.stream)

    def test_complete_power_cycle_with_host_feedback(self):
        inject = self.patch(panel, '_inject')
        self.patch(panel.bootcheck, 'qmp').return_value = True
        request = self.patch(panel, '_post')
        action = None
        began = 0
        force_attempts = 0

        def post(pool, client, name):
            nonlocal action, began, force_attempts
            if name == 'ForceOff':
                if force_attempts:
                    self.assertGreaterEqual(self.now - began, 12)
                force_attempts += 1
            action, began = name, self.now
            return reply(409 if request.call_count == len(panel.ACTIONS) + 1 else 204)

        def sample(stream, held=False):
            if held:
                return 3, 0, 4
            force_duration = 10 if force_attempts == 1 else 7
            if action and self.now - began < (force_duration if action == 'ForceOff' else 1):
                return (1, 8, 5) if action == 'ForceRestart' else (2, 2, 5)
            return 3, 0, 15

        request.side_effect = post
        self.patch(panel, '_snapshot').side_effect = sample
        states = ['Off', 'On', 'On', 'Off', 'On', 'On', 'Off']
        self.client.get.side_effect = [{'PowerState': state} for state in [None, *states, 'Off']]
        result = panel.exercise(self.client, self.work, self.stream)
        self.assertEqual(result['power_states'], states)
        self.assertEqual(result['actions'], ['On', 'ForceRestart', 'GracefulShutdown', 'On',
                                            'ForceOff', 'ForceOff'])
        self.assertFalse(result['physical_hardware_tested'])
        self.assertTrue(result['held_button_no_pulse'])
        self.assertEqual([c.args[2] for c in inject.call_args_list if c.args[1] == 'gpioAB1'],
                         [True, False, True, False])
        self.assertAlmostEqual(result['pulses'][-2]['observed_low_seconds'], 10, delta=0.03)
        self.assertTrue(result['pulses'][-2]['host_unresponsive'])
        self.assertAlmostEqual(result['pulses'][-1]['observed_low_seconds'], 7, delta=0.03)
        json.dumps(result)

    def test_hardware_refuses_start_and_cycle_but_allows_shutdown(self):
        off = b'EPYCD8_THERMAL power=0 pwm=0 ready=0 cpu_mC=-1 missing_tach=0 stalled=0 faults=0x2'
        running = b'EPYCD8_THERMAL power=1 pwm=0 ready=0 cpu_mC=-1 missing_tach=0xf stalled=0 faults=0xe'
        self.console.write_bytes(BOOT + off + b'\n' + running)
        self.patch(panel, '_idle')
        self.patch(panel, '_wait_state')
        self.patch(panel, '_inject')
        self.patch(panel, '_pulse').return_value = 1.01
        post = self.patch(panel, '_post')
        post.side_effect = [reply(409), reply(409), reply()]
        result = panel.interlock(self.client, self.work, self.stream)
        self.assertEqual(result['cycle_with_missing_feedback_http'], 409)
        self.assertEqual([c.args[-1] for c in post.call_args_list],
                         ['On', 'PowerCycle', 'GracefulShutdown'])
        self.console.write_bytes(BOOT + off + b'\nU-Boot 2019.04\n' + running)
        with self.assertRaisesRegex(RuntimeError, 'supervisor'):
            panel.interlock(self.client, self.work, self.stream)
        self.assertEqual(post.call_count, 3)
