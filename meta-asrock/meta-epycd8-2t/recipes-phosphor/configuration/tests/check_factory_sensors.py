#!/usr/bin/env python3
"""Optional offline comparison against extracted, hash-pinned EPYCD8 02.20.00 data.

This test uses an ARM emulator. All I2C transfers terminate in Python and
ADC samples come from a counter. No firmware is installed or distributed.
"""
import argparse
from hashlib import sha256
import json
from pathlib import Path
import struct
import sys

from unicorn import Uc, UC_ARCH_ARM, UC_MODE_ARM, UC_HOOK_CODE
from unicorn.arm_const import UC_ARM_REG_LR, UC_ARM_REG_PC, UC_ARM_REG_R0, UC_ARM_REG_R4, UC_ARM_REG_SP

HERE = Path(__file__).resolve().parent
EM = HERE.parent / 'entity-manager'
sys.path.insert(0, str(EM))
import board_sensors

# ELF file offsets of .dynsym, .dynstr, .rel.plt, end of .rel.plt and .plt
# for the two plain-board libraries. The .text section uses a zero bias.
PROFILES = {
    'ami': ('e2effe917f8841cf23a672fcc96b625e02702f33224f04da2d5b8957a764c681',
            '31cb075a7c6bedd3cd52623f78ae2f835568c682b954a566c4811d366deff008',
            0x1430, 0x40f0, 0xab98, 0xb558, 0xb564),
    'X550': ('945c1acf2cfd094ae7143cc763d1f198beb21aff28980fc97e408e99c6e166f4',
             '3bb84e3670add0ee93b9b596019f37ea9ad831afcd7d993de82490de60c2aabf',
             0x1494, 0x42e4, 0xb12c, 0xbb4c, 0xbb58),
}
REQUEST, SAMPLE, PAYLOAD, STACK, DONE = 0x110000, 0x110100, 0x110200, 0x1fe000, 0x1ff000


def require(ok, label):
    if not ok:
        raise ValueError(f'Unexpected {label}')


def pinned(path, digest):
    data = path.read_bytes()
    require(sha256(data).hexdigest() == digest, path)
    return data


def sdr_records(data):
    records = {}
    pos = 16
    while pos < len(data):
        marker, size, _, _, kind, length = struct.unpack_from('<BBHBBB', data, pos)
        require(marker == 0x5a and size >= 7 + length, 'SDR wrapper')
        if kind == 1:
            body = data[pos + 7:pos + 7 + length]
            name = body[43:43 + (body[42] & 31)].decode('ascii').replace(' ', '_')
            records[name] = body
        pos += size
    return records


def run(root, tag):
    elf_hash, sdr_hash, sym, strings, rel, end, plt = PROFILES[tag]
    folder = 'ast2500evb_' + tag
    elf = pinned(root / 'usr/local/lib/ipmi' / folder / 'libipmipar.so.2.22.0', elf_hash)
    sdr = sdr_records(pinned(root / 'etc/defconfig/BMC1' / folder / 'SDR.dat', sdr_hash))
    symbols = {}
    targets = {}
    for index, (_, info) in enumerate(struct.iter_unpack('<II', elf[rel:end])):
        name, address = struct.unpack_from('<II', elf, sym + 16 * (info >> 8))
        start = strings + name
        name = elf[start:elf.index(b'\0', start)].decode('ascii')
        symbols[name] = address
        targets[plt + 20 + 12 * index] = (name, address)

    arm = Uc(UC_ARCH_ARM, UC_MODE_ARM)
    arm.mem_map(0, 0x200000)
    arm.mem_write(0, elf)
    arm.mem_write(REQUEST + 8, struct.pack('<I', SAMPLE))
    arm.mem_write(REQUEST + 16, struct.pack('<I', PAYLOAD))
    overlay = board_sensors.board(json.loads((EM / 'epycd8-2t-full.json').read_text()))
    entries = overlay['Exposes']
    adcs = [entry for entry in entries if entry['Type'] == 'ADC']
    for adc, (channel, name, num, den, step, low, high) in zip(adcs, board_sensors.RAILS, strict=True):
        record = sdr[name]
        number = record[2]
        require(number == channel + 1 and record[13:15] == bytes((0x36, 0x36)), name + ' SDR mask')
        require(record[16:19] == bytes((4, 0, 0)) and not any(record[20:24]), name + ' SDR units')
        exponent = ((record[24] >> 4) ^ 8) - 8
        require(step == record[19] * 10 ** (3 + exponent), name + ' count size')
        require((low, high) == (record[35], record[32]), name + ' critical thresholds')
        wrapper = symbols[f'dev_asrr_voltage_v0dot1_{number}_0_32_read_device']
        branch, = struct.unpack_from('<I', elf, wrapper + 8)
        target = wrapper + 16 + 4 * (((branch & 0xffffff) ^ 0x800000) - 0x800000)
        require(targets[target][0] == f'dev_ast2500_adc_{channel}_read', name + ' ADC source')
        require(adc['Name'] == name and adc['ScaleFactor'] == num / den, name + ' divider')
        # Start at the return from the ADC read. Set up the saved frame and
        # register containing the request. Only ARM soft-float arithmetic runs.
        for raw in range(1024):
            arm.mem_write(SAMPLE, struct.pack('<H', raw))
            arm.mem_write(STACK - 8, struct.pack('<II', 0, DONE))
            arm.reg_write(UC_ARM_REG_SP, STACK - 8)
            arm.reg_write(UC_ARM_REG_R4, REQUEST)
            arm.emu_start(wrapper + 12, DONE, count=2500)
            require(arm.reg_read(UC_ARM_REG_PC) == DONE, name + ' conversion return')
            count, = struct.unpack('<H', arm.mem_read(SAMPLE, 2))
            expected = int((raw + 1) * 1.8 / 1024 * den / num / (step / 1000))
            require(count == expected, f'{name} conversion for code {raw}')

    # Resolve only internal ARM PLT calls. Substitute both HAL I2C functions.
    trace = []

    def link(uc, pc, size, unused):
        name, target = targets[pc]
        if target:
            require(name.startswith(('dev_ast2500_i2c_', 'dev_nct6779d_',
                                     'dev_asrr_pca9545_', 'dev_dimm_device_')), name)
            uc.reg_write(UC_ARM_REG_PC, target)
            return
        require(name in ('i2c_write_reg', 'i2c_read_reg'), name)
        bus, addr, reg = uc.mem_read(REQUEST + 0x2c, 3)
        if name == 'i2c_write_reg' and reg == 0x4e:
            reg = (reg, uc.mem_read(PAYLOAD, 1)[0])
        trace.append((name == 'i2c_read_reg', bus, addr >> 1, reg))
        uc.reg_write(UC_ARM_REG_R0, 0)
        uc.reg_write(UC_ARM_REG_PC, uc.reg_read(UC_ARM_REG_LR))

    arm.hook_add(UC_HOOK_CODE, link, begin=plt + 20, end=max(targets))

    def read(label, expected):
        trace.clear()
        arm.reg_write(UC_ARM_REG_SP, STACK)
        arm.reg_write(UC_ARM_REG_LR, DONE)
        arm.reg_write(UC_ARM_REG_R0, REQUEST)
        arm.mem_write(SAMPLE, b'\x02\xf0')
        number = sdr[label][2]
        arm.emu_start(symbols[f'dev_asrr_temp_v0dot1_{number}_0_32_read_device'], DONE, count=3000)
        require(arm.reg_read(UC_ARM_REG_PC) == DONE and trace == expected, f'{label} route {trace}')

    for (_, label, warning), (bank, reg) in zip(board_sensors.TEMPS,
                                                [(0, 0x27), (4, 0x94), (4, 9), (4, 0x92)],
                                                strict=True):
        if warning is None:
            label = 'TR1_Temp'
        else:
            require(sdr[label][13] == 8 and sdr[label][33] == warning, label + ' warning')
        read(label, [(False, 1, 0x2d, (0x4e, bank)), (True, 1, 0x2d, reg)])
    for i, slot in enumerate('ABCDEFGH'):
        # The parent opens and closes around *each* child write, read or
        # disconnect. This is an offline trace, never a probe procedure.
        expected = []
        for event in [(False, 7, 0x70, 1 << (i // 4)), (True, 7, 0x18 + (i % 4) * 2, 5),
                      (False, 7, 0x70, 0)]:
            expected.extend([(False, 7, 0x71, 8), event, (False, 7, 0x71, 0)])
        read(f'DDR4_{slot}_Temp', expected)
    print(f'{tag} passed 10240 ADC conversions, 4 NCT6779D and 8 DIMM routes')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('root', type=Path, help='Extracted 02.20.00 root with etc/ and usr/')
    args = parser.parse_args()
    for profile in PROFILES:
        run(args.root, profile)
