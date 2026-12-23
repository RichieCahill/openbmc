"""Tests for the evidence required by the loopback Redfish harness."""
from email.parser import BytesParser
import io
import json
from pathlib import Path
import tarfile
import tempfile
import unittest
from unittest.mock import Mock, patch

import redfishcheck as rf


class RedfishTests(unittest.TestCase):
    def test_partition_actions_must_match_original_flash(self):
        raw = bytearray(0x4c0000 + 100)
        raw[:4] = b'boot'
        raw[0x80000:0x80006] = b'kernel'
        bundle = io.BytesIO()
        with tarfile.open(mode='w', fileobj=bundle) as tar:
            for part, body in [('u-boot', b'boot'), ('kernel', b'kernel'), ('rofs', b'rofs')]:
                entry = tarfile.TarInfo('image-' + part)
                entry.size = len(body)
                tar.addfile(entry, io.BytesIO(body))
        actions = rf.expected_actions(raw, bundle.getvalue())
        self.assertEqual(actions, {'u-boot': 'unchanged', 'kernel': 'unchanged', 'rofs': 'programmed'})
        with self.assertRaisesRegex(ValueError, 'rofs'):
            rf.compare_partitions(raw, bundle.getvalue())
        log = (b'EPYCD8_UPDATE unchanged kernel\r\nEPYCD8_UPDATE programmed rofs\r\n'
               b'EPYCD8_UPDATE unchanged u-boot\r\n')
        rf.check_actions(log, actions)
        for bad in (b'', log + log, log.replace(b'unchanged u-boot', b'programmed u-boot')):
            with self.assertRaisesRegex(RuntimeError, 'partition actions'):
                rf.check_actions(bad, actions)

    def test_wrong_profile_must_leave_flash_intact(self):
        client = Mock()
        client.request.return_value = (202, {})
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            flash = work / 'flash'
            flash.write_bytes(b'old')
            with (patch.object(rf, 'check_task') as task,
                  patch.object(rf, 'inspect_manager'),
                  patch.object(rf, 'wait_boot', return_value=b'boot') as boot):
                params = (client, work, Mock(), 'old', {}, ('new', b'signed'), False, True, 'mac')
                self.assertTrue(rf.exercise(*params)['unchanged_outside_rwfs'])
                client.upload.assert_called_once_with({}, b'signed')
                self.assertTrue(task.call_args.args[-1])
                boot.return_value = b'EPYCD8_UPDATE programmed rofs'
                with self.assertRaisesRegex(RuntimeError, 'attempted'):
                    rf.exercise(*params)
                boot.side_effect = lambda *a, **kw: flash.write_bytes(b'bad') and b'boot'
                with self.assertRaisesRegex(RuntimeError, 'changed after rejection'):
                    rf.exercise(*params)

    def test_hardware_requires_verified_rejection_on_older_or_equal(self):
        client = Mock()
        client.request.return_value = (202, {})
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            (work / 'flash').write_bytes(b'old')
            with (patch.object(rf, 'check_task') as task,
                  patch.object(rf, 'inspect_manager'),
                  patch.object(rf, 'wait_boot', return_value=b'boot') as boot):
                for version, outcome in (('1.9.0', 'downgrade'), ('1.10.0', 'same release')):
                    result = rf.exercise(client, work, Mock(), '1.10.0', {}, (version, b'signed'),
                                         False, False, 'mac', hardware=True)
                    self.assertEqual(result['update'], outcome + ' rejected')
                    self.assertTrue(task.call_args.args[-1])
                    self.assertEqual(boot.call_args.args[-1], '1.10.0')
                    self.assertTrue(result['unchanged_outside_rwfs'])

    def test_multipart(self):
        client = Mock()
        path = rf.UPDATE + '/update-multipart'
        service = {'MultipartHttpPushUri': path, 'MaxImageSizeBytes': 2048}
        rf.Client.upload(client, service, b'\x00binary\xff')
        uri, body, kind = client.request.call_args.args
        self.assertEqual(uri, path)
        parts = BytesParser().parsebytes(
            b'Content-Type: ' + kind.encode() + b'\r\n\r\n' + body).get_payload()
        self.assertEqual([p.get_param('name', header='Content-Disposition') for p in parts],
                         ['UpdateParameters', 'UpdateFile'])
        self.assertEqual(json.loads(parts[0].get_payload(decode=True)), {
            'Targets': [rf.MANAGER], '@Redfish.OperationApplyTime': 'OnReset'})
        self.assertEqual(parts[1].get_payload(decode=True), b'\x00binary\xff')
        service['MaxImageSizeBytes'] = len(body) - 1
        with self.assertRaisesRegex(ValueError, 'transfer limit'):
            rf.Client.upload(client, service, b'\x00binary\xff')
        service['MultipartHttpPushUri'] = 'https://example.org/'
        with self.assertRaisesRegex(ValueError, 'path'):
            rf.Client.upload(client, service, b'')
        client.request.assert_called_once()

    @patch.object(rf.time, 'sleep')
    def test_task_timeout_retries_only_the_get(self, sleep):
        client = Mock()
        path = '/redfish/v1/TaskService/Tasks/2'
        client.get.side_effect = [TimeoutError(), {'TaskState': 'Running'},
                                  {'TaskState': 'Completed', 'TaskStatus': 'OK'}]
        rf.check_task(client, (202, {'@odata.id': path}), False)
        self.assertEqual([c.args for c in client.get.call_args_list], [(path,)] * 3)
        client.upload.assert_not_called()
        client.request.assert_not_called()

    def test_task(self):
        client = Mock()
        accepted = (202, {'@odata.id': '/redfish/v1/TaskService/Tasks/3'})
        completed = {'TaskState': 'Completed', 'TaskStatus': 'OK'}
        aborted = {'TaskState': 'Exception', 'Messages': [{'MessageId': 'TaskEvent.1.0.TaskAborted'}]}
        for reject, expected, other in ((False, completed, aborted), (True, aborted, completed)):
            client.get.return_value = expected
            rf.check_task(client, accepted, reject)
            for bad in (other, {'TaskState': 'Exception'}, dict(completed, TaskStatus='Warning')):
                client.get.return_value = bad
                with self.assertRaises(RuntimeError):
                    rf.check_task(client, accepted, reject)
        for invalid in ((200, {}), (202, {}), (202, {'@odata.id': 'https://example.org/'})):
            with self.assertRaises(RuntimeError):
                rf.check_task(client, invalid, False)

    def test_reboot_requires_correct_version_and_clean_console(self):
        vm = Mock()
        vm.poll.return_value = None
        client = Mock()
        boot = b'EPYCD8_OPENBMC_LAB\r\n' * 2
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            serial = work / 'serial.log'
            serial.write_bytes(boot)
            client.request.return_value = (200, {'FirmwareVersion': 'old'})
            with self.assertRaisesRegex(RuntimeError, 'Unexpected running version'):
                rf.wait_boot(vm, work, client, 'new', reboot=True)
            client.request.return_value = (200, {'FirmwareVersion': 'new'})
            self.assertEqual(rf.wait_boot(vm, work, client, 'new', reboot=True), boot)
            for fault in (b'Kernel panic', b'Flash update failed', b'Failed to start D-Bus'):
                serial.write_bytes(boot + fault)
                with self.assertRaisesRegex(RuntimeError, 'Guest reported'):
                    rf.wait_boot(vm, work, client, 'new', reboot=True)

    def test_management_access(self):
        client = Mock()
        client.request.return_value = (401, {})
        mac = '02:ab:12:34:56:78'
        link = {'LinkStatus': 'LinkUp', 'MACAddress': mac.upper(), 'IPv4Addresses': [
            {'AddressOrigin': 'DHCP', 'Address': '10.0.2.15'}]}
        service = {'ServiceEnabled': True, 'FirmwareInventory': {'@odata.id': '/inventory'}}
        inventory = {'Members': [{'@odata.id': '/inventory/a'}]}
        entry = {'Version': 'new', 'Updateable': True}
        client.get.side_effect = [link, service, inventory, entry]
        self.assertEqual(rf.inspect_manager(client, 'new', mac), service)
        client.request.assert_called_with(rf.UPDATE, auth=False)
        client.get.side_effect = [link, service, inventory, entry]
        with self.assertRaisesRegex(RuntimeError, 'inventory'):
            rf.inspect_manager(client, 'old', mac)
        client.get.side_effect = [link]
        with self.assertRaisesRegex(RuntimeError, 'MAC address'):
            rf.inspect_manager(client, 'new', '02:00:00:00:00:01')
        client.request.return_value = (200, {})
        with self.assertRaisesRegex(RuntimeError, '401'):
            rf.inspect_manager(client, 'new', mac)
