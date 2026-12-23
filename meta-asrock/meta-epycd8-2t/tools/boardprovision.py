#!/usr/bin/env python3
"""Personalize a signed EPYCD8 board or hardware image offline, without opening devices."""
import argparse
import hashlib
import ipaddress
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import subprocess
import tempfile
import time

import labidentity
import sizecheck
import updatecheck


ADMIN = 'bmcadmin'
IMAGE = 'board-lab.mtd'
HARDWARE_IMAGE = 'EPYCD8-2T-EXPERIMENTAL.mtd'
LOGIN = 'admin.json'
CERT = 'cert.pem'


def subject(name):
    try:
        address = ipaddress.ip_address(name)
    except ValueError:
        if (len(name) > 253 or not re.fullmatch(r'[A-Za-z0-9.-]+', name)
                or not all(re.fullmatch(r'[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?', label)
                           for label in name.split('.'))):
            raise ValueError('Invalid management DNS name')
        return 'DNS:' + name
    if '%' in name:
        raise ValueError('Unexpected IPv6 scope')
    return 'IP:' + str(address)


def personalize_shadow(shadow, password):
    """Only unlock the named web administrator. Keep every other account locked."""
    seen = set()
    lines = []
    for line in shadow.splitlines():
        fields = line.split(b':')
        name = fields[0]
        if len(fields) != 9 or not name or name in seen or not fields[1].startswith((b'!', b'*')):
            raise ValueError('Malformed shadow entry or unlocked account in signed base')
        seen.add(name)
        if name == ADMIN.encode():
            hashed = subprocess.check_output(['openssl', 'passwd', '-6', '-stdin'],
                                             input=password.encode('ascii') + b'\n').strip()
            if not re.fullmatch(rb'\$6\$[./a-zA-Z0-9]{1,16}\$[./a-zA-Z0-9]{86}', hashed):
                raise ValueError('Unexpected password hash format')
            fields[1:3] = [hashed, str(int(time.time() // 86400)).encode()]
        lines.append(b':'.join(fields))
    if not {b'root', ADMIN.encode()} <= seen:
        raise ValueError('Expected locked root and board administrator')
    return b'\n'.join(lines) + b'\n'


def assemble(files, overlay):
    """Assemble a fresh NOR image. Allow customization only in the empty rwfs."""
    parts = sizecheck.layout()['partitions']
    if files['image-rwfs'] or not overlay.startswith(b'\x85\x19'):
        raise ValueError('A blank base and a JFFS2 overlay are required')
    image = bytearray(b'\xff' * sizecheck.FLASH_BYTES)
    for name in sizecheck.COMPONENTS:
        data = overlay if name == 'rwfs' else files['image-' + name]
        part = parts[name]
        if len(data) > part['capacity_bytes']:
            raise ValueError(f'{name} exceeds the partition limit')
        pos = part['offset_bytes']
        image[pos:pos + len(data)] = data
    return image


def install_fallback(cow):
    """Create one stable local unicast MAC, conditional on U-Boot's decision."""
    address = '02:' + secrets.token_bytes(5).hex(':')
    network = cow / 'systemd/network'
    network.mkdir(parents=True)
    network.parent.chmod(0o755)
    network.chmod(0o755)
    link = network / '10-epycd8-fallback.link'
    link.write_text('[Match]\nOriginalName=eth0\nKernelCommandLine=epycd8.mac_fallback=1\n'
                    f'\n[Link]\nMACAddressPolicy=none\nMACAddress={address}\n')
    link.chmod(0o644)
    return address


def create(archive, key, output, hostname='127.0.0.1', *, hardware=False):
    """Create a new private directory. No credentials are accepted on the CLI."""
    san = subject(hostname)
    report = updatecheck.check(archive, key, 'hardware' if hardware else 'board')
    filename = HARDWARE_IMAGE if hardware else IMAGE
    metadata = {}
    raw = archive.read_bytes()
    if hashlib.sha256(raw).hexdigest() != report['sha256']:
        raise ValueError('Archive changed after verification')
    files = updatecheck.read_members(raw, sizecheck.layout()['partitions'])
    password = secrets.token_urlsafe(18)
    # Do not reuse an output directory, even when it looks empty. Stage the
    # image in a private subdirectory, publish it last and never edit a device.
    # Check the parent before creating files or following any path components.
    with labidentity._directory(output) as parent:
        os.mkdir(output.name, mode=0o700, dir_fd=parent)
    try:
        with tempfile.TemporaryDirectory(dir=output) as tmp:
            work = Path(tmp).absolute()
            rofs = work / 'rofs'
            rofs.write_bytes(files['image-rofs'])
            shadow = subprocess.check_output(['unsquashfs', '-cat', rofs, 'etc/shadow'])
            cow = work / 'root/cow/etc'
            https = cow / 'ssl/certs/https'
            https.mkdir(parents=True)
            for folder in (work / 'root', cow.parent, cow, cow / 'ssl', https.parent, https):
                folder.chmod(0o755)
            (cow / 'shadow').write_bytes(personalize_shadow(shadow, password))
            (cow / 'shadow').chmod(0o600)
            # Both pam_ipmisave and phosphor-host-ipmid read an eight-byte
            # seed. The image omits their example store and shared seed.
            # PAM creates /etc/ipmi_pass when the first operator enrolls.
            (cow / 'key_file').write_bytes(secrets.token_bytes(8))
            (cow / 'key_file').chmod(0o600)
            if hardware:
                metadata['fallback_mac'] = install_fallback(cow)
            server = https / 'server.pem'
            cert = output / CERT
            subprocess.run(['openssl', 'req', '-x509', '-newkey', 'ec', '-nodes',
                            '-pkeyopt', 'ec_paramgen_curve:prime256v1', '-days', '365',
                            '-subj', '/CN=EPYCD8', '-addext', 'subjectAltName=' + san,
                            '-keyout', server, '-out', cert], check=True, stderr=subprocess.PIPE)
            with server.open('ab') as stream:
                stream.write(cert.read_bytes())
            server.chmod(0o600)
            subprocess.run(['mkfs.jffs2', '-r', 'root', '-o', 'overlay', '-l', '-e',
                            '0x10000', '-s', '0x1000', '-f', '-U'], cwd=work, check=True)
            image = assemble(files, (work / 'overlay').read_bytes())
            candidate = work / filename
            with candidate.open('xb') as f:
                os.fchmod(f.fileno(), 0o600)
                f.write(image)
                f.flush()
                os.fsync(f.fileno())
            digest = hashlib.sha256(image).hexdigest()
            labidentity.save(output / LOGIN, password, digest)
            candidate.rename(output / filename)
    except BaseException:
        shutil.rmtree(output)
        raise
    return {**metadata, 'profile': report['profile'], 'version': report['version'], 'user': ADMIN,
            'sha256': digest, 'source_sha256': report['sha256'],
            'physical_hardware_tested': False}


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('archive', type=Path, help='signed board .static.mtd.tar')
    parser.add_argument('trusted_key', type=Path, help='independent board public key')
    parser.add_argument('output', type=Path, help='new private directory outside the checkout')
    parser.add_argument('--hostname', default='127.0.0.1', help='TLS name or IP, default QEMU loopback')
    parser.add_argument('--hardware', action='store_true', help='require a signed hardware trial image')
    args = parser.parse_args()
    try:
        print(json.dumps(create(args.archive, args.trusted_key, args.output, args.hostname,
                                hardware=args.hardware), indent=2))
    except (ValueError, OSError, subprocess.CalledProcessError) as exc:
        parser.error(str(exc))
