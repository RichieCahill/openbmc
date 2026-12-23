#!/usr/bin/env python3
"""Apply EPYCD8 02.20.00 sensor routing to the full Entity Manager record."""

import argparse
import json
from pathlib import Path

# Physical channel, factory label, divider numerator/denominator as used
# by dbus-sensors, IPMI count size in mV, lower/upper critical counts
# from the full SDR. Do not reinterpret nonrecoverable limits as shutdowns.
RAILS = (
    (0, '3VSB', 1150, 2890, 20, 153, 187),
    (1, '5VSB', 1100, 4100, 30, 150, 183),
    (2, 'VCPU', 3000, 4000, 10, 55, 135),
    (3, 'VSOC', 3000, 4000, 10, 63, 121),
    (4, 'VCCM_ABCD', 1, 1, 10, 108, 132),
    (5, 'VCCM_EFGH', 1, 1, 10, 108, 132),
    (11, 'BAT', 100000, 300000, 20, 135, 170),
    (12, '3V', 1150, 2890, 20, 153, 187),
    (13, '5V', 100000, 300000, 30, 150, 183),
    (14, '12V', 10000, 120000, 100, 108, 132),
)

# The optional TR1 input had no reading on Jeeves. Retain the existing
# diagnostic chip name. Do not treat it as a populated temperature probe.
TEMPS = (
    ('EPYCD8_CARD_SIDE', 'Card_Side_Temp', 65),
    ('EPYCD8_MB', 'MB_Temp', 50),
    ('EPYCD8_CPU', 'CPU_Temp', 95),
    ('EPYCD8_TR1', 'NCT6779_AUXTIN0', None),
)


def board(config, hardware=False):
    entries = config['Exposes']
    if hardware:
        # Refuse a changed fixture or an unreviewed bus 7 client. The LM75A
        # driver may write to the responding chip during its probe.
        fixture = {'Name': 'QEMU_TMP105', 'Bus': 7, 'Address': '0x4d',
                   'Type': 'LM75A', 'PowerState': 'Always'}
        entries.remove(fixture)
        if any(e.get('Bus') == 7 or e.get('Type') == 'LM75A' for e in entries):
            raise ValueError('Unexpected I2C7 or simulated sensor entry')
        config['Name'] = 'EPYCD8_2T'
    adcs = [entry for entry in entries if entry['Type'] == 'ADC']
    for index, (adc, rail) in enumerate(zip(adcs, RAILS, strict=True)):
        channel, name, numerator, denominator, step, *counts = rail
        if adc['Index'] != index or adc['Name'] != f'ADC{channel}_Input':
            raise ValueError(f'Unexpected ADC order at index {index}')
        adc.update(Name=name, ScaleFactor=numerator / denominator,
                   PowerState='Always' if channel in (0, 1, 11) else 'On',
                   Thresholds=[])
        for high, count in zip((False, True), counts, strict=True):
            label = 'upper critical' if high else 'lower critical'
            adc['Thresholds'].append({'Name': label, 'Severity': 1,
                                      'Direction': 'greater than' if high else 'less than',
                                      'Value': count * step / 1000})

    nct, = [entry for entry in entries if entry['Type'] == 'NCT6779']
    if nct['Bus'] != 1 or nct['Address'] != '0x2d':
        raise ValueError('Unexpected NCT6779 bus or address')
    # HwmonTempSensor walks consecutive Name fields and checks the matching
    # sysfs label against Labels. Skip the generic, source-dependent channels.
    nct.clear()
    nct.update(Type='NCT6779', Bus=1, Address='0x2d', PowerState='Always',
               Name='NCT6779', Labels=[], Thresholds=[])
    for index in range(1, 20):
        nct[f'Name{index}'] = f'NCT6779_temp{index + 1}'
    for index, (label, name, warning) in enumerate(TEMPS, start=21):
        nct[f'Name{index - 1}'] = name
        nct['Labels'].append(label)
        if warning is not None:
            nct['Thresholds'].append({'Index': index, 'Name': 'upper non critical',
                                      'Direction': 'greater than', 'Severity': 0,
                                      'Value': warning})
    return config


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('source', type=Path)
    parser.add_argument('output', type=Path)
    parser.add_argument('--hardware', action='store_true')
    args = parser.parse_args()
    data = board(json.loads(args.source.read_text()), args.hardware)
    args.output.write_text(json.dumps(data, indent=4, sort_keys=True) + '\n')
