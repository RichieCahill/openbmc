"""Offline update fixtures with a disposable RSA key and synthetic partitions."""
from hashlib import sha256
import io
from pathlib import Path
import struct
import subprocess
import tarfile
import tempfile
import unittest

import updatecheck


def openssl(*args, data=b''):
    return subprocess.run(['openssl', *args], input=data, capture_output=True, check=True).stdout


class UpdateCheckTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        folder = tempfile.TemporaryDirectory()
        cls.addClassCleanup(folder.cleanup)
        cls.archive = Path(folder.name) / 'test.static.mtd.tar'
        cls.private = Path(folder.name) / 'test.priv'
        cls.trusted = Path(folder.name) / 'test.pem'
        openssl('genpkey', '-algorithm', 'RSA', '-pkeyopt', 'rsa_keygen_bits:2048',
                '-out', cls.private)
        openssl('pkey', '-in', cls.private, '-pubout', '-out', cls.trusted)
        tags = b'kernel-1\0ramdisk-1\0fdt-aspeed-bmc-asrock-epycd8-2t.dtb\0'
        fs = bytearray(96)
        fs[:4], fs[20], fs[40] = b'hsqs', 4, 96
        cls.fixture = {
            'image-u-boot': b'U-Boot test',
            'image-kernel': struct.pack('>II', 0xd00dfeed, 40 + len(tags)) + bytes(32) + tags,
            'image-rofs': bytes(fs),
            'image-rwfs': b'',
            'MANIFEST': (b'purpose=xyz.openbmc_project.Software.Version.VersionPurpose.BMC\n'
                         b'version=1.0.0-lab2\nBuildId=123\nKeyType=Test\nHashType=RSA-SHA256\n'
                         b'MachineName=epycd8-2t\n'
                         b'CompatibleName=org.openbmc.EPYCD8.QEMU.Full.Static32V1\n'),
            'publickey': cls.trusted.read_bytes(),
        }
        for name in list(cls.fixture):
            cls.fixture[name + '.sig'] = cls.sign(cls.fixture[name])
        cls.fixture['image-full.sig'] = cls.aggregate(cls.fixture)

    @classmethod
    def sign(cls, data):
        return openssl('dgst', '-sha256', '-sign', cls.private, data=data)

    @classmethod
    def aggregate(cls, files):
        # Independent of archive order, as in the software manager.
        order = ['image-kernel', 'image-rofs', 'image-rwfs', 'image-u-boot',
                 'MANIFEST', 'publickey']
        return cls.sign(b''.join(files[name + '.sig'] for name in order))

    def write(self, files, extra=None):
        with tarfile.open(self.archive, 'w') as tar:
            for name, data in files.items():
                entry = tarfile.TarInfo(name)
                entry.size = len(data)
                tar.addfile(entry, io.BytesIO(data))
            if extra is not None:
                tar.addfile(extra)

    def test_signed_archive_and_independent_trust(self):
        self.write(self.fixture)
        result = updatecheck.check(self.archive, self.trusted)
        self.assertEqual(result, {'machine': 'epycd8-2t', 'version': '1.0.0-lab2', 'profile': 'full',
                                  'size_bytes': self.archive.stat().st_size,
                                  'sha256': sha256(self.archive.read_bytes()).hexdigest()})
        other = self.trusted.with_name('other.pem')
        openssl('pkey', '-pubout', '-out', other, data=openssl('genpkey', '-algorithm', 'RSA'))
        with self.assertRaisesRegex(ValueError, 'trusted'):
            updatecheck.check(self.archive, other)

    def test_profile_is_mandatory_unique_and_signed(self):
        manifest, tag = self.fixture['MANIFEST'].split(b'CompatibleName=')
        tag = b'CompatibleName=' + tag
        self.write({**self.fixture, 'MANIFEST': manifest + tag.replace(b'.Full.', b'.Network.')})
        with self.assertRaisesRegex(ValueError, 'signature for MANIFEST'):
            updatecheck.check(self.archive, self.trusted, 'network')
        for tags in (b'', tag * 2, tag.replace(b'QEMU', b'Hardware'),
                     tag.replace(b'Static32V1', b'Static64V1'), tag.replace(b'.Full.', b'.Network.')):
            data = manifest + tags
            files = {**self.fixture, 'MANIFEST': data, 'MANIFEST.sig': self.sign(data)}
            files['image-full.sig'] = self.aggregate(files)
            self.write(files)
            with self.subTest(tags=tags), self.assertRaisesRegex(ValueError, 'profile|duplicate'):
                updatecheck.check(self.archive, self.trusted, 'full')
        self.assertEqual(updatecheck.check(self.archive, self.trusted, 'network')['profile'], 'network')

    def test_hardware_requires_dedicated_profile_and_numeric_release(self):
        data = self.fixture['MANIFEST'].replace(b'.QEMU.Full.', b'.Hardware.')
        for version in (b'1.0.0-lab2', b'1.0.0'):
            manifest = data.replace(b'1.0.0-lab2', version)
            files = {**self.fixture, 'MANIFEST': manifest, 'MANIFEST.sig': self.sign(manifest)}
            files['image-full.sig'] = self.aggregate(files)
            self.write(files)
            with self.assertRaisesRegex(ValueError, 'profile'):
                updatecheck.check(self.archive, self.trusted, 'board')
            if version == b'1.0.0':
                result = updatecheck.check(self.archive, self.trusted, 'hardware')
                self.assertEqual(result['version'], '1.0.0')
                self.assertEqual(result['uboot_sha256'], sha256(files['image-u-boot']).hexdigest())
            else:
                with self.assertRaisesRegex(ValueError, 'hardware release'):
                    updatecheck.check(self.archive, self.trusted, 'hardware')

    def test_panel_has_separate_signed_compatibility(self):
        data = self.fixture['MANIFEST'].replace(b'.Full.', b'.Panel.')
        files = {**self.fixture, 'MANIFEST': data, 'MANIFEST.sig': self.sign(data)}
        files['image-full.sig'] = self.aggregate(files)
        self.write(files)
        self.assertEqual(updatecheck.check(self.archive, self.trusted, 'panel')['profile'], 'panel')
        for other in ('network', 'full', 'board'):
            with self.assertRaisesRegex(ValueError, 'profile'):
                updatecheck.check(self.archive, self.trusted, other)
        self.write(self.fixture)
        with self.assertRaisesRegex(ValueError, 'profile'):
            updatecheck.check(self.archive, self.trusted, 'panel')

    def test_board_signed_compatibility(self):
        data = self.fixture['MANIFEST'].replace(b'.Full.', b'.Board.')
        files = {**self.fixture, 'MANIFEST': data, 'MANIFEST.sig': self.sign(data)}
        files['image-full.sig'] = self.aggregate(files)
        self.write(files)
        self.assertEqual(updatecheck.check(self.archive, self.trusted, 'board')['profile'], 'board')
        for other in ('network', 'full', 'panel'):
            with self.assertRaisesRegex(ValueError, 'profile'):
                updatecheck.check(self.archive, self.trusted, other)

    def test_individual_and_aggregate_signatures(self):
        for name in ('image-u-boot', 'image-kernel', 'image-rofs', 'image-rwfs.sig',
                     'MANIFEST', 'publickey.sig', 'image-full.sig'):
            error = 'signature for ' + name.removesuffix('.sig')
            with self.subTest(name=name), self.assertRaisesRegex(ValueError, error):
                self.write({**self.fixture, name: b'!' + self.fixture[name]})
                updatecheck.check(self.archive, self.trusted)

    def test_signed_but_incompatible_update(self):
        manifest = self.fixture['MANIFEST']
        for name, data, error in [
                ('MANIFEST', manifest.replace(b'epycd8-2t', b'another-board'), 'MachineName'),
                ('MANIFEST', manifest.replace(b'.BMC', b'.Host'), 'purpose'),
                ('MANIFEST', manifest.replace(b'RSA-SHA256', b'other'), 'HashType'),
                ('MANIFEST', manifest.replace(b'1.0.0-lab2', b''), 'version'),
                ('MANIFEST', manifest + b'version=other\n', 'duplicate'),
                ('image-kernel', b'unknown', 'FIT'),
                ('image-rwfs', b'\x85\x19', 'empty image-rwfs')]:
            with self.subTest(error=error), self.assertRaisesRegex(ValueError, error):
                files = {**self.fixture, name: data, name + '.sig': self.sign(data)}
                files['image-full.sig'] = self.aggregate(files)
                self.write(files)
                updatecheck.check(self.archive, self.trusted)

    def test_member_layout_and_size(self):
        missing = self.fixture.copy()
        del missing['image-rwfs']
        linked = tarfile.TarInfo('image-rwfs')
        linked.type, linked.linkname = tarfile.SYMTYPE, 'image-kernel'
        for files, extra, reason in [
                (missing, None, 'missing'),
                (missing, linked, 'unexpected'),
                (self.fixture, tarfile.TarInfo('image-kernel'), 'unexpected'),
                (self.fixture, tarfile.TarInfo('../extra'), 'unexpected'),
                ({**self.fixture, 'image-u-boot': bytes(384 * 1024 + 1)}, None, 'size budget')]:
            with self.subTest(extra=extra), self.assertRaisesRegex(ValueError, reason):
                self.write(files, extra)
                updatecheck.check(self.archive, self.trusted)

    def test_invalid_trailing_or_oversized_tar(self):
        self.archive.write_bytes(b'invalid')
        with self.assertRaisesRegex(ValueError, 'invalid update tar'):
            updatecheck.check(self.archive, self.trusted)
        self.write(self.fixture)
        with self.archive.open('ab') as stream:
            stream.write(b'nonzero')
        with self.assertRaisesRegex(ValueError, 'trailing'):
            updatecheck.check(self.archive, self.trusted)
        with self.archive.open('r+b') as stream:
            stream.truncate((30 << 20) + 1)
        with self.assertRaisesRegex(ValueError, '30 MiB'):
            updatecheck.check(self.archive, self.trusted)
