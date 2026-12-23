"""Verify the board overlay against factory routes and the pinned hwmon driver."""
import copy
import json
import os
from pathlib import Path
import shlex
import subprocess
import sys
import tempfile
import unittest

HERE = Path(__file__).resolve().parent
EM = HERE.parent / 'entity-manager'
PATCH = HERE.parents[2] / 'recipes-kernel/linux/linux-aspeed/0007-EPYCD8-board-sensors.patch'
sys.path.insert(0, str(EM))
import board_sensors


class BoardSensors(unittest.TestCase):
    def setUp(self):
        self.full = json.loads((EM / 'epycd8-2t-full.json').read_text())
        self.board = board_sensors.board(copy.deepcopy(self.full))
        self.entries = self.board['Exposes']

    def test_hardware_omits_only_simulated_client(self):
        hw = board_sensors.board(copy.deepcopy(self.full), hardware=True)
        self.assertEqual(hw['Name'], 'EPYCD8_2T')
        self.assertEqual(hw['Exposes'], [e for e in self.entries if e.get('Name') != 'QEMU_TMP105'])
        self.assertFalse(any(e.get('Bus') == 7 for e in hw['Exposes']))
        for extra in ({'Bus': 7}, {'Type': 'LM75A'}):
            config = copy.deepcopy(self.full)
            config['Exposes'].append(extra)
            with self.assertRaises(ValueError):
                board_sensors.board(config, hardware=True)

    def test_full_fans_policy_and_lab_fixture_unchanged(self):
        def other_entries(config):
            return [entry for entry in config['Exposes'] if entry['Type'] not in ('ADC', 'NCT6779')]

        self.assertEqual(other_entries(self.full), other_entries(self.board))
        self.assertEqual(self.full['Name'], self.board['Name'])
        self.assertEqual(self.board['Probe'], 'TRUE')
        self.assertFalse(any(entry['Type'] == 'JC42' for entry in self.entries))

    def test_no_guessed_index_or_bus(self):
        for key, value, kind in [('Name', 'ADC7_Input', 'ADC'), ('Index', 4, 'ADC'),
                                 ('Bus', 7, 'NCT6779'), ('Address', '0x2e', 'NCT6779')]:
            config = copy.deepcopy(self.full)
            next(entry for entry in config['Exposes'] if entry['Type'] == kind)[key] = value
            with self.subTest(key=key), self.assertRaises(ValueError):
                board_sensors.board(config)
        self.full['Exposes'].pop(3)
        with self.assertRaises(ValueError):
            board_sensors.board(self.full)

    def test_converted_rails(self):
        # Independent examples in mV at the ADC pad. Compare converted
        # voltages with one set of Jeeves readings to within 1 IPMI count.
        rails = [
            ('3VSB', 1345, 3.38, 3.06, 3.74), ('5VSB', 1336, 4.98, 4.50, 5.49),
            ('VCPU', 765, 1.02, 0.55, 1.35), ('VSOC', 698, 0.93, 0.63, 1.21),
            ('VCCM_ABCD', 1210, 1.21, 1.08, 1.32), ('VCCM_EFGH', 1210, 1.21, 1.08, 1.32),
            ('BAT', 1053, 3.16, 2.70, 3.40), ('3V', 1305, 3.28, 3.06, 3.74),
            ('5V', 1680, 5.04, 4.50, 5.49), ('12V', 992, 11.90, 10.80, 13.20),
        ]
        adc = [entry for entry in self.entries if entry['Type'] == 'ADC']
        self.assertEqual(len(adc), len(rails))
        for index, (name, mv, nominal, low, high) in enumerate(rails):
            item = adc[index]
            self.assertEqual((item['Name'], item['Index']), (name, index))
            self.assertAlmostEqual(mv / 1000 / item['ScaleFactor'], nominal, delta=0.005)
            self.assertEqual(item['PowerState'], 'Always' if index in (0, 1, 6) else 'On')
            self.assertEqual([(t['Direction'], t['Severity'], t['Value']) for t in item['Thresholds']],
                             [('less than', 1, low), ('greater than', 1, high)])

    def test_exact_labels_and_alerts(self):
        nct, = [entry for entry in self.entries if entry['Type'] == 'NCT6779']
        self.assertEqual((nct['Bus'], nct['Address']), (1, '0x2d'))
        self.assertTrue(all('Name' + str(i) in nct for i in range(1, 24)))
        self.assertEqual(nct['Labels'], ['EPYCD8_CARD_SIDE', 'EPYCD8_MB', 'EPYCD8_CPU', 'EPYCD8_TR1'])
        self.assertEqual([nct['Name' + str(i)] for i in range(20, 24)],
                         ['Card_Side_Temp', 'MB_Temp', 'CPU_Temp', 'NCT6779_AUXTIN0'])
        self.assertEqual([(t['Index'], t['Severity'], t['Value']) for t in nct['Thresholds']],
                         [(21, 0, 65), (22, 0, 50), (23, 0, 95)])
        patch = PATCH.read_text()
        for i in range(4):
            for field in ('input', 'label'):
                self.assertIn(f'SENSOR_DEVICE_ATTR_RO(temp{21+i}_{field}, epycd8_'
                              f'{"temp" if field == "input" else "label"}, {i})', patch)
                self.assertIn(f'&sensor_dev_attr_temp{21+i}_{field}.dev_attr.attr,', patch)
        self.assertNotIn('nct6775_write_value', patch)
        self.assertNotIn('i2c_smbus_write', patch)

    def test_driver_reads(self):
        source = PATCH.read_text().split('+++ b/drivers/hwmon/nct6775-i2c.c\n', 1)[1]
        code = ''.join(line[1:] for line in source.splitlines(True) if line.startswith('+'))
        with tempfile.TemporaryDirectory() as folder:
            (Path(folder) / 'temps.inc').write_text(code[:code.index('static_assert(')])
            subprocess.run([*shlex.split(os.getenv('CC', 'cc')), '-std=gnu11', '-Wall', '-Werror',
                            '-I.', HERE / 'check_board_temps.c', '-o', 'temps'], cwd=folder, check=True)
            subprocess.run(['./temps'], cwd=folder, check=True, timeout=5)


if __name__ == '__main__':
    unittest.main()
