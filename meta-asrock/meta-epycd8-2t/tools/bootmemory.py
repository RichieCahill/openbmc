"""Check the EPYCD8 board lab's ASPEED ECC and Linux handoff on the last boot."""
import hashlib
import re
import struct

import pincheck


MIB = 1 << 20
BASE = 0x80000000
CAPACITY = 256
VGA = 64  # The QEMU AST2500 SDMC model hardwires this aperture.
USABLE = min(210, (CAPACITY - VGA) * 8 // 9)


# SHA-256 of the four timing tables and the pre-training initialization
# sequence (including both M-PLL choices) in the supplied AMI 02.20.00.
TABLES = '202702831ec2ef2e92ccb1ae2e549e226f9de8030fa946a4703d1498a28cea23'
PRETRAIN = '469bbdcf92705c07ea4c245eb95ca809395c839e87801dcb31734f35b7cc54b2'


def verify_uboot(raw):
    """Check the linked bootloader, independently of QEMU skipping DRAM training."""
    # The SDK places the four 17-word tables immediately before lowlevel_init.
    # Locate the first table without relying on its final link address.
    first = struct.pack('<II', 0x53503c37, 0xf858d47f)
    start = raw.find(first)
    if start < 0 or start % 4 or raw.count(first) != 1:
        raise RuntimeError('Missing or ambiguous EPYCD8 timing tables')
    end = start + 4 * 17 * 4
    if hashlib.sha256(raw[start:end]).hexdigest() != TABLES:
        raise RuntimeError('EPYCD8 DDR timing or termination mismatch')
    # The factory has an extra instruction saving LR before this region.
    # It ends immediately before the first table-relative ADRL instruction.
    if hashlib.sha256(raw[end:end + (0xf44 - 0x474)]).hexdigest() != PRETRAIN:
        raise RuntimeError('EPYCD8 pre-training or M-PLL selection mismatch')
    return {'factory_profile': '02.20.00', 'timing_tables_matched': 4,
            'pre_training_matched': True}


def _one(pattern, log, label):
    matches = re.findall(pattern, log, re.MULTILINE)
    if len(matches) != 1:
        raise RuntimeError(f'Expected one {label} on the current EPYCD8 boot')
    return matches[0]


def verify(log, hardware=False):
    """Require a fresh U-Boot report and check Linux and video memory bounds."""
    _, marker, boot = log.rpartition(b'U-Boot 20')
    start, handoff, linux = boot.partition(b'Starting kernel')
    if not marker or not handoff or b'EPYCD8 ECC initialization failed' in boot:
        raise RuntimeError('Missing successful EPYCD8 board memory initialization')
    model = b'hardware trial' if hardware else b'board lab'
    if (_one(rb'^Model: (.+?)\r*$', start, 'board model')
            != b'ASRock Rack EPYCD8-2T (' + model + b')'):
        raise RuntimeError('Unexpected EPYCD8 board model')
    dram = _one(rb'^DRAM:\s+(.+?)\r*$', start, 'DRAM report')
    expected = (f'{USABLE} MiB (capacity:{CAPACITY} MiB, VGA:{VGA} MiB, '
                f'ECC:on, ECC size:{USABLE} MiB)')
    if dram != expected.encode():
        raise RuntimeError('Unexpected ASPEED DRAM capacity, VGA aperture or ECC range')

    limit = BASE + USABLE * MIB
    regions = []
    for name in (b'Ramdisk', b'Device Tree'):
        bounds = _one(rb'Loading ' + name + rb' to ([0-9a-f]+), end ([0-9a-f]+) \.\.\. OK',
                      start, name.decode())
        low, end = (int(address, 16) for address in bounds)
        if not BASE <= low < end <= limit:
            raise RuntimeError(f'{name.decode()} outside protected memory')
        regions.append((low, end))

    total = _one(rb'Memory: [0-9]+K/([0-9]+)K available', linux, 'Linux memory report')
    if int(total) != USABLE * 1024:
        raise RuntimeError('Linux memory size differs from the protected RAM budget')
    pool = _one(rb'OF: reserved mem: (0x[0-9a-f]+)\.\.(0x[0-9a-f]+) '
                rb'\(40960 KiB\) map reusable jpegbuffer', linux, 'video CMA pool')
    low, last = (int(address, 16) for address in pool)
    if (low % (16 * MIB) or last + 1 - low != 40 * MIB
            or not BASE <= low < last < limit):
        raise RuntimeError('Invalid ASPEED video CMA range')
    regions.append((low, last + 1))
    regions.sort()
    if any(a[1] > b[0] for a, b in zip(regions, regions[1:])):
        raise RuntimeError('Overlapping boot payload and video memory ranges')
    _one(rb'aspeed-video 1e700000\.video: assigned reserved memory node jpegbuffer',
         linux, 'ASPEED video pool binding')
    return {'capacity_mib': CAPACITY, 'vga_mib': VGA, 'ecc_enabled': True,
            'linux_mib': USABLE, 'video_cma_mib': 40, 'video_cma_start': hex(low),
            'physical_dram_tested': False}


def verify_controller(stream):
    """Check current AST2500 register state over the private QEMU monitor."""
    def reg(offset):
        return pincheck.read32(stream, 0x1e6e0000 + offset)

    config = reg(0x04)
    # MCR04 bits 1:0 specify 256 MiB, bits 3:2 the 64 MiB VGA aperture.
    # Bit 7 enables ECC and bit 11 controls the cache address range.
    if config & 0x88f != 0x88d or reg(0x54) != (USABLE - 1) * MIB:
        raise RuntimeError('Unexpected AST2500 ECC configuration or range')
    # MCR70 bits 13:12 are fail/done, bit 10 enables automatic scrubbing.
    # The startup test (bit 0) must have stopped before Linux loaded.
    if reg(0x70) & 0x3401 != 0x1400:
        raise RuntimeError('Unexpected AST2500 ECC scrub state')
    if reg(0x00):
        raise RuntimeError('AST2500 SDRAM controller left unlocked')
    return {'sdmc_locked': True, 'ecc_scrub_enabled': True,
            'ecc_range_mib': USABLE}
