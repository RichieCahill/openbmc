"""Require actual browser authentication, RFB and complete sensor evidence."""
import base64
import hashlib
import io
import unittest
from unittest.mock import Mock, patch

import fullcheck as full


class FullTests(unittest.TestCase):
    @patch.object(full.subprocess, 'check_output')
    def test_board_does_not_ship_shared_ipmi_credentials(self, listing):
        for filename in ('ipmi_pass', 'key_file'):
            listing.return_value = f'-rw------- root/root squashfs-root/etc/{filename}\n'
            with self.assertRaisesRegex(ValueError, 'shared IPMI'):
                full.check_units('image-rofs', board=True)

    @patch.object(full.subprocess, 'check_output')
    def test_installed_but_masked_or_unlinked_controller(self, listing):
        listing.return_value = ('lrwx squashfs-root/etc/systemd/system/multi-user.target.wants/'
                                'phosphor-pid-control.service -> /usr/lib/systemd/system/'
                                'phosphor-pid-control.service\n')
        with self.assertRaisesRegex(ValueError, 'Missing.*obmc-ikvm'):
            full.check_units('image-rofs')
        listing.return_value += ('lrwx squashfs-root/etc/systemd/system/'
                                 'phosphor-pid-control.service -> /dev/null\n')
        with self.assertRaisesRegex(ValueError, 'Masked.*pid-control'):
            full.check_units('image-rofs')

    @patch.object(full, '_https')
    def test_login_requires_protected_session_cookies(self, connect):
        response = connect.return_value.getresponse.return_value
        response.status = 201
        response.getheader.return_value = full.SESSION + '/abc'
        response.getheaders.return_value = [('Set-Cookie', 'XSRF-TOKEN=test; Secure'),
                                           ('Set-Cookie', 'BMCWEB-SESSION=abc; Secure; HttpOnly')]
        self.assertEqual(full._login(Mock(), 'dummy'), (full.SESSION + '/abc', 'abc', 'test'))
        response.getheaders.return_value[1] = ('Set-Cookie', 'BMCWEB-SESSION=abc; Secure')
        with self.assertRaisesRegex(RuntimeError, 'session creation'):
            full._login(Mock(), 'dummy')
        response.getheader.return_value = '/redfish/v1/Systems/system'
        with self.assertRaisesRegex(RuntimeError, 'session creation'):
            full._login(Mock(), 'dummy')

    @patch.object(full, '_https')
    def test_authenticated_websocket_must_reach_kvm(self, connect):
        conn = connect.return_value
        response = conn.getresponse.return_value
        response.status = 101

        def header(name, default=None):
            key = conn.request.call_args.kwargs['headers']['Sec-WebSocket-Key']
            accept = base64.b64encode(hashlib.sha1((key + full.WS_GUID).encode()).digest()).decode()
            return {'Sec-WebSocket-Accept': accept, 'Sec-WebSocket-Protocol': 'token',
                    'Upgrade': 'websocket'}.get(name, default)

        response.getheader.side_effect = header
        response.fp = io.BytesIO(b'\x82\x0cRFB 003.008\n')
        self.assertEqual(full._kvm(Mock(), 'session', 'token'), 'RFB 003.008')
        self.assertEqual(conn.request.call_args.args, ('GET', '/kvm/0'))
        self.assertEqual(conn.request.call_args.kwargs['headers']['Cookie'], 'BMCWEB-SESSION=session')
        for bad in (b'', b'\x88\x00', b'\x82\x0cRFB', b'\x82\x0cNOT 003.008\n'):
            response.fp = io.BytesIO(bad)
            with self.assertRaisesRegex(RuntimeError, 'KVM'):
                full._kvm(Mock(), 'session', 'token')
        response.status = 401
        with self.assertRaisesRegex(RuntimeError, 'HTTP 401'):
            full._kvm(Mock(), 'session', 'token')

    @patch.object(full, '_https')
    @patch.object(full, '_kvm', side_effect=RuntimeError('RFB failed'))
    @patch.object(full, '_login', return_value=(full.SESSION + '/abc', 'session', 'token'))
    @patch.object(full, '_asset', side_effect=[b'<div id="app"><script src="/js/app.js">', b'/kvm/0'])
    def test_kvm_failure_closes_web_session(self, asset, login, kvm, connect):
        conn = connect.return_value
        conn.getresponse.return_value.status = 204
        with self.assertRaisesRegex(RuntimeError, 'RFB failed'):
            full.dashboard(Mock(), 'dummy')
        self.assertEqual(conn.request.call_args.args, ('DELETE', full.SESSION + '/abc'))
        self.assertEqual(conn.request.call_args.kwargs['headers']['X-XSRF-TOKEN'], 'token')

    @patch.object(full, 'time')
    def test_sensors_require_all_headers_and_full_duty(self, clock):
        client = Mock()
        names = ['temperature_QEMU_TMP105'] + [f'fanpwm_PWM{i}' for i in range(4)]
        names += [f'voltage_ADC{i}_Input' for i in (0, 1, 2, 3, 4, 5, 11, 12, 13, 14)]
        names += ['fantach_' + f + suffix for f in ('CPU1_FAN1', 'REAR_FAN1', 'REAR_FAN2',
                                                    'FRNT_FAN1') for suffix in ('', '_2')]
        members = [{'@odata.id': full.SENSORS + '/' + name} for name in names]
        client.request.return_value = (200, {'Members': members})
        clock.monotonic.side_effect = range(0, 1000, 65)
        client.get.side_effect = [{'Reading': 100, 'ReadingUnits': '%'}] * 4 + [
            {'Reading': 0, 'ReadingUnits': 'Cel'}]
        self.assertEqual(full.sensors(client)['pwm_requests_percent'], [100] * 4)
        client.get.side_effect = [{'Reading': 30, 'ReadingUnits': '%'}]
        with self.assertRaisesRegex(RuntimeError, 'full duty'):
            full.sensors(client)
        members.pop()
        with self.assertRaisesRegex(RuntimeError, 'FRNT_FAN1_2'):
            full.sensors(client)

    @patch.object(full, 'time')
    def test_hardware_sensor_timeout_and_unexpected_lab_probe(self, clock):
        client = Mock()
        path = '/redfish/v1/Chassis/EPYCD8_2T/Sensors'
        names = [f'fanpwm_PWM{i}' for i in range(4)] + ['voltage_' + rail for rail in full.RAILS]
        names += ['fantach_' + f + suffix for f in full.FANS for suffix in ('', '_2')]
        members = [{'@odata.id': path + '/' + name} for name in names]
        valid = (200, {'Members': members})
        client.request.side_effect = [TimeoutError(), valid, valid, TimeoutError()]
        clock.monotonic.side_effect = [0, 15, 30, 35, 100]
        client.get.return_value = {'Reading': 100, 'ReadingUnits': '%'}
        self.assertFalse(full.sensors(client, True, True)['emulated_sensor_present'])
        client.request.assert_called_with(path)
        members.append({'@odata.id': path + '/temperature_QEMU_TMP105'})
        with self.assertRaisesRegex(RuntimeError, 'simulated'):
            full.sensors(client, True, True)
        with self.assertRaises(TimeoutError):
            full.sensors(client, True, True)
