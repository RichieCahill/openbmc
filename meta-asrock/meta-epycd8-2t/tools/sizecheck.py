#!/usr/bin/env python3
"""Check this EPYCD8-2T OpenBMC port's 32 MiB static image, without opening devices."""
import argparse
from hashlib import sha256
import json
from pathlib import Path
import stat


# meta-phosphor/classes/image_types_phosphor.bbclass, do_generate_static,
# plus the matching 32 MiB openbmc-flash-layout.dtsi. All boundaries in KiB.
PARTITIONS = (
    ('u-boot', 0, 384),
    ('u-boot-env', 384, 512),
    ('kernel', 512, 4864),
    ('rofs', 4864, 28672),
    ('rwfs', 28672, 32768),
)
FLASH_BYTES = 32768 * 1024
COMPONENTS = ('u-boot', 'kernel', 'rofs', 'rwfs')


def layout():
    return {
        'machine': 'epycd8-2t',
        'layout': 'OpenBMC static NOR',
        'flash_bytes': FLASH_BYTES,
        'result': 'budget_only',
        'image_verified': False,
        'partitions': {
            name: {'offset_bytes': start * 1024, 'capacity_bytes': (end - start) * 1024}
            for name, start, end in PARTITIONS
        },
    }


def read_artifact(path, entry):
    metadata = path.stat()
    if not stat.S_ISREG(metadata.st_mode):
        raise ValueError('expected a regular build artifact')
    size = metadata.st_size
    margin = entry['capacity_bytes'] - size
    entry.update(size_bytes=size, headroom_bytes=margin)
    if margin < 0:
        raise ValueError(f'{-margin} B over budget')
    with path.open('rb') as stream:
        data = stream.read(size + 1)
    if len(data) != size:
        raise ValueError('file changed during verification')
    entry['sha256'] = sha256(data).hexdigest()
    return data


def check_header(name, data):
    # Sanity checks only. These do not replace a boot test or authenticate the image.
    if name == 'u-boot' and b'U-Boot ' not in data:
        raise ValueError('missing U-Boot identification')
    if name == 'kernel':
        length = int.from_bytes(data[4:8], 'big')
        tags = (b'kernel-1\0', b'ramdisk-1\0', b'aspeed-bmc-asrock-epycd8-2t.dtb\0')
        if (data[:4] != b'\xd0\x0d\xfe\xed' or not 40 <= length <= len(data)
                or not all(tag in data[:length] for tag in tags)):
            raise ValueError('expected a FIT with kernel, initramfs and EPYCD8-2T DTB')
    if name == 'rofs':
        used = int.from_bytes(data[40:48], 'little')
        if data[:4] != b'hsqs' or data[20:22] != b'\x04\0' or not 96 <= used <= len(data):
            raise ValueError('expected an XZ-compressed SquashFS within the artifact')
    # Upstream runs mkfs.jffs2 against an empty directory. A zero-length
    # artifact is valid only here. Its whole partition must then be erased.
    if name == 'rwfs' and data and not data.startswith(b'\x85\x19'):
        raise ValueError('unexpected JFFS2 magic')


def verify(paths, image=None):
    report = layout()
    errors = report['errors'] = []
    raw = None
    if image is not None:
        info = report['image'] = {'capacity_bytes': FLASH_BYTES}
        try:
            raw = read_artifact(image, info)
            if len(raw) != FLASH_BYTES:
                raise ValueError('expected exactly 32 MiB')
        except (OSError, ValueError) as exc:
            errors.append(f'image-bmc: {exc}')
            raw = None

    for name, entry in report['partitions'].items():
        start, limit = entry['offset_bytes'], entry['capacity_bytes']
        try:
            data = b''
            if name != 'u-boot-env':
                data = read_artifact(paths[name], entry)
                check_header(name, data)
            if raw is not None:
                if raw[start:start + len(data)] != data:
                    raise ValueError('deployed bytes differ from component')
                if raw.count(b'\xff', start + len(data), start + limit) != limit - len(data):
                    raise ValueError('expected erased 0xff padding')
        except (OSError, ValueError) as exc:
            errors.append(f'{name}: {exc}')

    report['image_verified'] = raw is not None and not errors
    report['result'] = 'failed' if errors else ('image_fits' if raw is not None else 'components_fit')
    return report


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument('--layout', action='store_true', help='Print partition budgets without checking a build')
    group.add_argument('--components', type=Path, nargs=4, metavar=('UBOOT', 'FIT', 'SQUASHFS', 'JFFS2'),
                       help='Check individual artifacts before assembly')
    group.add_argument('deploy', type=Path, nargs='?', help='OpenBMC deployment directory containing image-*')
    args = parser.parse_args(argv)
    if args.layout:
        report = layout()
    elif args.components:
        report = verify(dict(zip(COMPONENTS, args.components)))
    else:
        report = verify({name: args.deploy / ('image-' + name) for name in COMPONENTS}, args.deploy / 'image-bmc')
    print(json.dumps(report, indent=2))
    return int(report['result'] == 'failed')


if __name__ == '__main__':
    raise SystemExit(main())
