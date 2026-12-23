#!/usr/bin/env python3
"""Compare two existing EPYCD8 AMI 02.20.00 NOR reads offline.

Only regular files are accepted. Matching files cannot establish how they
were acquired, whether the machine's settings are present or that a restore
will work. Test recovery separately on a spare. Treat both files as private.
"""
import argparse
from hashlib import sha256
import json
import os
from pathlib import Path
import stat
import struct
import zlib

import sizecheck


# Observed in the vendor EPYCD8_P2.20.00.ima. Its two conf payloads match.
VENDOR_SHA256 = '37f3764a2a3e73d2892ed3f066ad3bbbb68acbf763aa9eb8909b017952cb896e'
VENDOR_CONF = '4febf0d094534149ee094d61c10acb142529e1036d2b8034893a90c7b28353a4'
# AMI FMH 1.8 header, module, absolute payload start and exclusive region end.
REGIONS = (
    (0x003ff00, 'boot',    0x0000000, 0x003ff00),
    (0x0050000, 'conf',    0x0060000, 0x0150000),
    (0x0150000, 'conf',    0x0160000, 0x0250000),
    (0x0250000, 'root',    0x0260000, 0x1560000),
    (0x1560000, 'osimage', 0x1560040, 0x1800000),
    (0x1800000, 'www',     0x1810000, 0x1ff0000),
    (0x1ff0000, 'ast2500e', 0x1ff0040, 0x2000000),
)


def _metadata(info):
    if not stat.S_ISREG(info.st_mode) or info.st_size != sizecheck.FLASH_BYTES:
        raise ValueError('Expected two regular files of exactly 32 MiB each')
    return info.st_dev, info.st_ino, info.st_mtime_ns, info.st_ctime_ns


def _read(path, expected):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, 'rb') as stream:
        if _metadata(os.fstat(fd)) != expected:
            raise ValueError('Backup file changed before reading')
        data = stream.read(sizecheck.FLASH_BYTES + 1)
        if len(data) != sizecheck.FLASH_BYTES or _metadata(os.fstat(fd)) != expected:
            raise ValueError('Backup file changed while reading')
        return data


def _check_uimage(payload):
    if len(payload) < 64 or payload[:4] != b'\x27\x05\x19\x56':
        raise ValueError('Missing AMI uImage header')
    crc, _, size, _, _, data_crc = struct.unpack_from('>6I', payload, 4)
    header = payload[:4] + bytes(4) + payload[8:64]
    if (not size or size + 64 != len(payload) or zlib.crc32(header) != crc
            or zlib.crc32(payload[64:]) != data_crc):
        raise ValueError('Invalid uImage length or CRC')


def _config_evidence(payload, start):
    # Seek an aligned JFFS2 dirent or inode with a valid node header CRC.
    # This is deliberately weaker than mounting or decoding a live filesystem.
    for offset in range(0, len(payload) - 11, 4):
        if payload[offset:offset + 4] not in (b'\x85\x19\x01\xe0', b'\x85\x19\x02\xe0'):
            continue
        size, crc = struct.unpack_from('<II', payload, offset + 4)
        minimum = 40 if payload[offset + 2] == 1 else 68
        if (minimum <= size <= 0x10000 - offset % 0x10000
                and (zlib.crc32(payload[offset:offset + 8], 0xffffffff) ^ 0xffffffff) == crc):
            return {'offset_bytes': start, 'jffs2_node_header': True,
                    'matches_vendor_defaults': sha256(payload).hexdigest() == VENDOR_CONF}
    raise ValueError(f'No JFFS2 inode or dirent header in AMI configuration at {start:#x}')


def _inspect(data):
    digest = sha256(data).hexdigest()
    if digest == VENDOR_SHA256:
        raise ValueError('Known ASRock 02.20.00 distribution image')
    if data.startswith(b'\xd0\x0d\xfe\xed', 0x80000) and data.startswith(b'hsqs', 0x4c0000):
        raise ValueError('OpenBMC lab FIT and SquashFS layout detected')
    if data[:len(data) // 2] == data[len(data) // 2:]:
        raise ValueError('Repeated flash halves, including possible erased or stuck reads')
    configs = []
    for offset, name, start, end in REGIONS:
        header = data[offset:offset + 64]
        address, size = struct.unpack_from('<II', header, 36)
        if (header[:12] != b'$MODULE$\x01\x08\x40\0' or header[62:] != b'\xaa\x55'
                or sum(header) % 256 or header[24:32].rstrip(b'\0') != name.encode()
                or address != start or not 0 < size <= end - start):
            raise ValueError(f'Unexpected AMI 02.20.00 {name} header at {offset:#x}')
        payload = data[start:start + size]
        if name == 'conf':
            if start + size != end:
                raise ValueError(f'Unexpected configuration size at {offset:#x}')
            configs.append(_config_evidence(payload, start))
        elif name in ('root', 'osimage'):
            _check_uimage(payload)
        elif ((name == 'boot' and b'U-Boot ' not in payload)
              or (name == 'www' and not payload.startswith(b'\x45\x3d\xcd\x28'))
              or (name == 'ast2500e' and not payload.startswith(b'FW_V'))):
            raise ValueError(f'Unexpected AMI {name} payload')
    warning = 'Matching files alone cannot prove a working backup. Test a restore on a spare.'
    if any(region['matches_vendor_defaults'] for region in configs):
        warning += ' At least one configuration region is identical to the vendor update.'
    return {'result': 'matching files with AMI 02.20.00 layout evidence',
            'size_bytes': len(data), 'sha256': digest, 'configuration_regions': configs,
            'independent_reads_verified': False, 'board_identity_verified': False,
            'restore_tested': False, 'warning': warning}


def check(first, second):
    paths = [Path(path).resolve(strict=True) for path in (first, second)]
    before = [_metadata(path.stat()) for path in paths]
    if before[0][:2] == before[1][:2]:
        raise ValueError('Expected two separate files from independent reads')
    data = _read(paths[0], before[0])
    if data != _read(paths[1], before[1]):
        raise ValueError('Backup files differ')
    if before != [_metadata(path.stat()) for path in paths]:
        raise ValueError('Backup file changed during comparison')
    return _inspect(data)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('first', type=Path)
    parser.add_argument('second', type=Path)
    args = parser.parse_args()
    try:
        print(json.dumps(check(args.first, args.second), indent=2))
    except OSError as exc:
        parser.error(f'Cannot read backup files ({exc.strerror})')
    except ValueError as exc:
        parser.error(str(exc))
