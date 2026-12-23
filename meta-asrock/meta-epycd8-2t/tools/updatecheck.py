#!/usr/bin/env python3
"""Check an EPYCD8-2T signed partition update offline, without extracting it."""
import argparse
from hashlib import sha256
import io
import json
from pathlib import Path
import re
import subprocess
import tarfile
import tempfile

import sizecheck


# Signature::verifyFullImage in phosphor-software-manager uses this exact
# order for split images, independent of tar order and the host's locale.
SIGNED = ('image-kernel', 'image-rofs', 'image-rwfs', 'image-u-boot', 'MANIFEST', 'publickey')
MEMBERS = set(SIGNED) | {name + '.sig' for name in SIGNED} | {'image-full.sig'}
MAX_BYTES = 30 << 20  # bmcweb request body limit
PROFILES = {'hardware': 'org.openbmc.EPYCD8.Hardware.Static32V1',
            'board': 'org.openbmc.EPYCD8.QEMU.Board.Static32V1',
            'panel': 'org.openbmc.EPYCD8.QEMU.Panel.Static32V1',
            'full': 'org.openbmc.EPYCD8.QEMU.Full.Static32V1',
            'network': 'org.openbmc.EPYCD8.QEMU.Network.Static32V1'}


def read_members(raw, partitions):
    files = {}
    budgets = {'image-' + name: partitions[name]['capacity_bytes'] for name in sizecheck.COMPONENTS}
    try:
        with tarfile.open(fileobj=io.BytesIO(raw), mode='r:') as tar:
            for member in tar:
                name = member.name
                if (name not in MEMBERS or name in files or member.type != tarfile.REGTYPE
                        or member.offset_data != member.offset + tarfile.BLOCKSIZE):
                    raise ValueError(f'unexpected update member: {name!r}')
                # Allow up to 16 KiB each for metadata and signatures.
                if not 0 <= member.size <= budgets.get(name, 16384):
                    raise ValueError(f'{name} exceeds its size budget')
                files[name] = tar.extractfile(member).read()
            if len(raw) - tar.offset < 1024 or any(raw[tar.offset:]) or len(raw) % 512:
                raise ValueError('truncated or trailing data in update tar')
    except tarfile.TarError as exc:
        raise ValueError(f'invalid update tar: {exc}') from exc
    if MEMBERS - files.keys():
        raise ValueError('missing update members: ' + ', '.join(sorted(MEMBERS - files.keys())))
    if files['image-rwfs']:
        raise ValueError('expected an empty image-rwfs')
    return files


def verify_signatures(files, trusted_key):
    # This port uses the same RSA key for the manifest and the partitions.
    # Pin the independently supplied key before checking any signatures.
    public = subprocess.run(['openssl', 'rsa', '-pubin', '-in', trusted_key, '-pubout'],
                            capture_output=True, stdin=subprocess.DEVNULL)
    if public.returncode or public.stdout != files['publickey']:
        raise ValueError('expected a matching trusted RSA public key')
    with tempfile.TemporaryDirectory() as folder:
        key = Path(folder) / 'trusted.pem'
        key.write_bytes(public.stdout)
        signature = Path(folder) / 'signature'
        aggregate = b''.join(files[name + '.sig'] for name in SIGNED)
        for name in (*SIGNED, 'image-full'):
            signature.write_bytes(files[name + '.sig'])
            verify = subprocess.run(['openssl', 'dgst', '-sha256', '-verify', key,
                                     '-signature', signature], input=files.get(name, aggregate),
                                    capture_output=True)
            if verify.returncode:
                raise ValueError(f'invalid signature for {name}')


def release(version):
    """Mirror the hardware updater's canonical three unsigned components."""
    values = version.split('.')
    if (len(values) != 3 or any(not re.fullmatch(r'0|[1-9][0-9]{0,9}', value)
                                 or int(value) > 0xffffffff for value in values)):
        raise ValueError('Expected an EPYCD8 hardware release X.Y.Z')
    return tuple(map(int, values))


def check(archive: Path, trusted_key: Path, expected_profile=None) -> dict:
    layout = sizecheck.layout()
    if not archive.is_file() or archive.stat().st_size > MAX_BYTES:
        raise ValueError('expected a regular update tar within the 30 MiB limit')
    with archive.open('rb') as stream:
        raw = stream.read(MAX_BYTES + 1)
    if len(raw) > MAX_BYTES:
        raise ValueError('update exceeds 30 MiB')
    files = read_members(raw, layout['partitions'])
    verify_signatures(files, trusted_key)
    for component in sizecheck.COMPONENTS:
        sizecheck.check_header(component, files['image-' + component])

    fields = {}
    # Match Version::getValue's LF/CRLF parsing on the BMC.
    for line in files['MANIFEST'].decode('utf-8').removesuffix('\n').split('\n'):
        line = line.removesuffix('\r')
        key, sep, value = line.partition('=')
        if not sep or not key or not line.isprintable() or key in fields:
            raise ValueError(f'invalid or duplicate MANIFEST field: {key!r}')
        fields[key] = value
    for key, expected in [('MachineName', layout['machine']), ('HashType', 'RSA-SHA256'),
                          ('purpose', 'xyz.openbmc_project.Software.Version.VersionPurpose.BMC')]:
        if fields.get(key) != expected:
            raise ValueError(f'unexpected MANIFEST {key}')
    for key in ('version', 'KeyType'):
        value = fields.get(key, '')
        if not value or value.strip() != value:
            raise ValueError(f'invalid MANIFEST {key}')
    profile = next((p for p, name in PROFILES.items() if fields.get('CompatibleName') == name), None)
    if profile is None or (expected_profile is not None and profile != expected_profile):
        raise ValueError('Missing or incompatible EPYCD8 update profile')
    result = {'version': fields['version'], 'machine': fields['MachineName'], 'profile': profile,
              'size_bytes': len(raw), 'sha256': sha256(raw).hexdigest()}
    if profile == 'hardware':
        release(fields['version'])
        result['uboot_sha256'] = sha256(files['image-u-boot']).hexdigest()
    return result


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('archive', type=Path, help='signed .static.mtd.tar')
    parser.add_argument('trusted_key', type=Path,
                        help='independently obtained RSA public key (PEM)')
    parser.add_argument('--profile', choices=PROFILES, help='require this signed profile')
    args = parser.parse_args()
    try:
        print(json.dumps(check(args.archive, args.trusted_key, args.profile), indent=2))
    except (OSError, ValueError) as exc:
        parser.error(str(exc))
