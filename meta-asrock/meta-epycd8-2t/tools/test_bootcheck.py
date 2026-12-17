"""The boot harness must reject partial, stale and kernel-only evidence."""
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

import bootcheck


class BootTests(unittest.TestCase):
    def test_temperature_requires_complete_agreement(self):
        console = Mock()
        console.recv.side_effect = [b'EPYCD8_TEMP 31000 d 310\nEPYCD8_TEMP 31000 d 30\n',
                                    b'EPYCD8_TEMP 31000 d 31', b'.0\r\n']
        data = bootcheck.wait_reading(console, 31, 1)
        self.assertTrue(data.endswith(b'31.0\r\n'))
        self.assertEqual(console.recv.call_count, 3)
        for payload, exception in [(b'Kernel panic', RuntimeError), (b'', EOFError),
                                   (b'Failed to start D-Bus System Message Bus', RuntimeError),
                                   (b'Dependency failed for Hwmon Temp Sensor', RuntimeError),
                                   (b'a' * (4 * 1024 * 1024 + 1), RuntimeError)]:
            console.recv.side_effect = [payload]
            with self.assertRaises(exception):
                bootcheck.wait_reading(console, 31, 1)
        with self.assertRaises(TimeoutError):
            bootcheck.wait_reading(console, 31, 0)

    def test_only_checked_openbmc_package_set(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(bootcheck.sizecheck, 'verify') as verify:
            deploy = Path(tmp)
            verify.return_value = {'image_verified': False, 'errors': ['over budget']}
            with self.assertRaisesRegex(ValueError, 'budget'):
                bootcheck.check_deploy(deploy)
            verify.return_value = {'image_verified': True}
            name = 'obmc-phosphor-image-epycd8-2t'
            build = name + '-20261217010000'
            (deploy / 'image-bmc').symlink_to(build + '.static.mtd')
            file = deploy / (build + '.manifest')
            link = deploy / (name + '.manifest')
            link.symlink_to(file.name)
            file.write_text('epycd8-lab arm 1.0\n')
            with self.assertRaisesRegex(ValueError, 'dbus-sensors'):
                bootcheck.check_deploy(deploy)
            file.write_text(''.join(f'{name} arm 1.0\n' for name in bootcheck.PACKAGES))
            self.assertIn('obmc-ikvm', bootcheck.check_deploy(deploy)['checked_packages'])
            link.unlink()
            stale = deploy / (name + '-20261216010000.manifest')
            stale.write_bytes(file.read_bytes())
            link.symlink_to(stale.name)
            with self.assertRaisesRegex(ValueError, 'different builds'):
                bootcheck.check_deploy(deploy)

    def test_qmp_events_and_errors(self):
        stream = Mock()
        stream.readline.side_effect = [b'{"event":"RESET"}', b'{"return":31}', b'{"error":"bad"}']
        self.assertEqual(bootcheck.qmp(stream, 'get'), 31)
        with self.assertRaisesRegex(RuntimeError, 'bad'):
            bootcheck.qmp(stream, 'invalid')

    def test_milestones_and_readback(self):
        console = Mock()
        ctl = Mock()
        greeting = b'{"QMP":{"version":{"qemu":{"major":11}}}}\n'
        banner = b'U-Boot 2019.04 FIT Image at 20080000 Linux version EPYCD8_OPENBMC_LAB\n'
        hashes = b'Verifying Hash Integrity ... sha256+ OK\n'
        temperatures = [31, 42, 20, 0, -5, 65, 31]
        for stage in ('ok', 'mismatch', 'probe', 'partial-fit'):
            ctl.makefile.return_value = io.BytesIO(greeting)
            readings = [f'EPYCD8_TEMP {t * 1000} d {t}\n'.encode() for t in temperatures]
            readings[0] = ((b'' if stage == 'probe' else banner) +
                           hashes * (2 if stage == 'partial-fit' else 3) + readings[0])
            console.recv.side_effect = readings
            replies = [None, [{'name': 't', 'type': 'child<tmp105>'}], None, 31000, None]
            for t in temperatures[1:]:
                replies.extend([None, 31000 if stage == 'mismatch' else t * 1000])
            with patch.object(bootcheck, 'qmp', side_effect=replies) as qmp:
                if stage == 'ok':
                    result = bootcheck.exercise(ctl, console)
                    self.assertEqual(result['hwmon_and_dbus_celsius'], temperatures)
                    self.assertEqual([c.kwargs['value'] for c in qmp.call_args_list
                                      if c.args[1] == 'qom-set'], [t * 1000 for t in temperatures])
                    self.assertEqual(sum(c.args[1] == 'cont' for c in qmp.call_args_list), 1)
                else:
                    with self.assertRaises(RuntimeError):
                        bootcheck.exercise(ctl, console)

    def test_power_cycle_requires_the_same_machine_and_fresh_boot_ids(self):
        raw = b'boot' + b'\xff' * 8
        layout = {'partitions': {'rwfs': {'offset_bytes': 4}}}
        for case in ('ok', 'unchanged', 'outside', 'short', 'no-id', 'different', 'repeated'):
            seen = []

            def run(work, *, persistent):
                self.assertTrue(persistent)
                flash = work / 'flash'
                self.assertEqual(flash.read_bytes(), seen[-1] if seen else raw)
                n = len(seen) + 1
                current = raw[:-1] + bytes([n])
                seen.append(current)
                flash.write_bytes({'unchanged': raw, 'outside': b'x' + current[1:],
                                   'short': current[:-1]}.get(case, current))
                machine = n if case == 'different' else 1
                boot_id = 1 if case == 'repeated' else n
                marker = f';machineid={machine:032x};bootid={boot_id:032x};'
                (work / 'serial.log').write_text('' if case == 'no-id' else marker * 2)
                return {}

            with self.subTest(case=case), patch.object(bootcheck.sizecheck, 'layout', return_value=layout), \
                    patch.object(bootcheck, '_run_vm', side_effect=run):
                if case == 'ok':
                    result = bootcheck.power_cycle(raw)
                    self.assertEqual(len(result['boots']), 3)
                    self.assertTrue(result['only_rwfs_changed'])
                else:
                    with self.assertRaises(RuntimeError):
                        bootcheck.power_cycle(raw)

    def test_real_qemu_private_transport(self):
        # Boot no code. The virtual CPU remains stopped. Exercise the real
        # socket pairs, QMP property and the disposable MTD backend.
        def paused(ctl, console):
            ctl.settimeout(5)
            with ctl.makefile('rwb', buffering=0) as stream:
                self.assertIn('QMP', json.loads(stream.readline()))
                bootcheck.qmp(stream, 'qmp_capabilities')
                self.assertFalse(bootcheck.qmp(stream, 'query-status')['running'])
                devices = bootcheck.qmp(stream, 'qom-list', path='/machine/unattached')
                self.assertEqual(sum(item['type'] == 'child<tmp105>' for item in devices), 1)
                return True
        with patch.object(bootcheck, 'exercise', side_effect=paused):
            self.assertTrue(bootcheck.boot(b'\xff' * (32 << 20)))
