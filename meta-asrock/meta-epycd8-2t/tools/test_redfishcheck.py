"""Tests for the evidence required by the loopback Redfish harness."""
from email.parser import BytesParser
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock

import redfishcheck as rf


class RedfishTests(unittest.TestCase):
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
        link = {'LinkStatus': 'LinkUp', 'IPv4Addresses': [
            {'AddressOrigin': 'DHCP', 'Address': '10.0.2.15'}]}
        service = {'ServiceEnabled': True, 'FirmwareInventory': {'@odata.id': '/inventory'}}
        inventory = {'Members': [{'@odata.id': '/inventory/a'}]}
        entry = {'Version': 'new', 'Updateable': True}
        client.get.side_effect = [link, service, inventory, entry]
        self.assertEqual(rf.inspect_manager(client, 'new'), service)
        client.request.assert_called_with(rf.UPDATE, auth=False)
        client.get.side_effect = [link, service, inventory, entry]
        with self.assertRaisesRegex(RuntimeError, 'inventory'):
            rf.inspect_manager(client, 'old')
        client.request.return_value = (200, {})
        with self.assertRaisesRegex(RuntimeError, '401'):
            rf.inspect_manager(client, 'new')
