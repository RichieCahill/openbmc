"""Offline provisioning boundaries and read-only IPMI tests for the board VM."""
import hashlib
import json
import os
from pathlib import Path
import socket
import stat
import tempfile
import unittest
from unittest.mock import Mock, patch

import boardcheck
import boardprovision as provision
import labidentity
import sizecheck


SHADOW = b'root:!:1:0:99999:7:::\nbmcadmin:!:1:0:99999:7:::\ndaemon:*:1:0:99999:7:::\n'


class ProvisionTests(unittest.TestCase):
    def test_locked_root_unique_hashes(self):
        password = 'Example_for_testing12345'
        a = provision.personalize_shadow(SHADOW, password)
        b = provision.personalize_shadow(SHADOW, password)
        self.assertNotEqual(a, b)
        self.assertNotIn(password.encode(), a)
        self.assertIn(b'bmcadmin:$6$', a)
        self.assertEqual(a.splitlines()[::2], SHADOW.splitlines()[::2])

    def test_only_a_known_locked_base(self):
        for shadow in (SHADOW.replace(b'root:!', b'root:'), SHADOW + SHADOW,
                       SHADOW.replace(b'daemon:*', b'daemon:hash'), b'root:!:1:0:99999:7:::\n',
                       SHADOW.replace(b'bmcadmin:', b'labadmin:'), SHADOW + b'bad\n'):
            with self.subTest(shadow=shadow), self.assertRaises(ValueError):
                provision.personalize_shadow(shadow, 'test')

    def test_per_image_fallback_requires_firmware_marker(self):
        with tempfile.TemporaryDirectory() as d:
            first, second = Path(d) / 'a', Path(d) / 'b'
            mac = provision.install_fallback(first)
            self.assertRegex(mac, r'^02(:[0-9a-f]{2}){5}$')
            self.assertNotEqual(mac, provision.install_fallback(second))
            link = first / 'systemd/network/10-epycd8-fallback.link'
            self.assertIn('KernelCommandLine=epycd8.mac_fallback=1\n', link.read_text())
            self.assertIn(f'MACAddress={mac}\n', link.read_text())
            with self.assertRaises(FileExistsError):
                provision.install_fallback(first)

    def test_hardware_release(self):
        release = provision.updatecheck.release
        self.assertLess(release('1.9.1'), release('1.10.0'))
        self.assertEqual(release('4294967295.0.0'), (0xffffffff, 0, 0))
        for value in ('01.2.3', '1..3', '1.2.4294967296', '1.2.3b', '1.2.3\n', '1.2', '1.-1.0'):
            with self.assertRaises(ValueError):
                release(value)

    def test_certificate_san(self):
        self.assertEqual(provision.subject('10.1.2.3'), 'IP:10.1.2.3')
        self.assertEqual(provision.subject('::1'), 'IP:::1')
        self.assertEqual(provision.subject('bmc.home.arpa'), 'DNS:bmc.home.arpa')
        for name in ('', '.foo', 'a..b', 'x,DNS:a', 'a\nb', '-foo', '::1%lo'):
            with self.subTest(name=name), self.assertRaises(ValueError):
                provision.subject(name)

    def test_reject_nonblank_and_overflow(self):
        base = {'image-' + key: b'' for key in sizecheck.COMPONENTS}
        with self.assertRaises(ValueError):
            provision.assemble({**base, 'image-rwfs': b'foo'}, b'\x85\x19')
        with self.assertRaises(ValueError):
            provision.assemble(base, b'\x85\x19' + bytes(4 << 20))
        with self.assertRaises(ValueError):
            provision.assemble(base, b'bad')

    @patch.object(provision.updatecheck, 'check')
    def test_wrong_profile_cannot_create_output(self, verify):
        verify.side_effect = ValueError('wrong profile')
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / 'private'
            with self.assertRaisesRegex(ValueError, 'profile'):
                provision.create('source', 'trusted', path)
            self.assertFalse(path.exists())
            verify.assert_called_once_with('source', 'trusted', 'board')

    @patch.object(provision.updatecheck, 'read_members')
    @patch.object(provision.updatecheck, 'check')
    def test_private_assembly_and_no_overwrite(self, verify, members):
        with tempfile.TemporaryDirectory() as d:
            archive = Path(d) / 'signed'
            archive.write_bytes(b'fixture')
            digest = hashlib.sha256(b'fixture').hexdigest()
            verify.return_value = {'profile': 'board', 'version': 'test', 'sha256': digest}
            members.return_value = {'image-rwfs': b'', 'image-rofs': b'rofs',
                                    'image-u-boot': b'boot', 'image-kernel': b'kernel'}
            check_output = provision.subprocess.check_output

            def extract(argv, **kwargs):
                if argv[0] == 'unsquashfs':
                    return SHADOW
                return check_output(argv, **kwargs)

            output = Path(d) / 'admin'
            with patch.object(provision.subprocess, 'check_output', side_effect=extract):
                result = provision.create(archive, 'trusted', output)
                with self.assertRaises(FileExistsError):
                    provision.create(archive, 'trusted', output)
            image = output / provision.IMAGE
            self.assertEqual(stat.S_IMODE(output.stat().st_mode), 0o700)
            self.assertEqual(stat.S_IMODE(image.stat().st_mode), 0o600)
            raw = image.read_bytes()
            self.assertEqual(len(raw), sizecheck.FLASH_BYTES)
            self.assertEqual(hashlib.sha256(raw).hexdigest(), result['sha256'])
            self.assertEqual(raw[:5], b'boot\xff')
            self.assertEqual(raw[0x80000:0x80006], b'kernel')
            self.assertEqual(raw[0x4c0000:0x4c0004], b'rofs')
            self.assertEqual(raw[0x1c00000:0x1c00002], b'\x85\x19')
            password = labidentity.load(output / provision.LOGIN, result['sha256'])
            self.assertNotIn(password.encode(), raw)
            self.assertNotIn(password, json.dumps(result))
            self.assertEqual(set(p.name for p in output.iterdir()),
                             {provision.CERT, provision.IMAGE, provision.LOGIN})


class BoardTests(unittest.TestCase):
    @patch.object(boardcheck, 'command')
    def test_repository_must_be_populated_on_first_request(self, command):
        command.return_value = 'Record Count : 2\n'
        with self.assertRaisesRegex(RuntimeError, 'first SDR'):
            boardcheck.check_repository(39001, 'test')
        command.assert_called_once_with(39001, 'test', 'sdr', 'info')
        names = [*boardcheck.fullcheck.RAILS, *(f'PWM{i}' for i in range(4))]
        names += [fan + suffix for fan in boardcheck.fullcheck.FANS for suffix in ('', '_2')]
        rows = ''.join(f'{name} | 01h | ns | 0.1 | No Reading\n' for name in names)
        command.side_effect = ['Record Count : 24', rows]
        self.assertEqual(boardcheck.check_repository(39001, 'test', hardware=True), 24)
        rows += 'QEMU_TMP105 | 0Ch | ok | 0.1 | 0 degrees C\n'
        command.side_effect = ['Record Count : 25', rows]
        with self.assertRaisesRegex(RuntimeError, 'Simulated'):
            boardcheck.check_repository(39001, 'test', hardware=True)
        for listing in (rows.replace('REAR_FAN2_2', 'unknown'), rows.replace('0 degrees', '5 degrees')):
            command.side_effect = ['Record Count : 25', listing]
            with self.assertRaises(RuntimeError):
                boardcheck.check_repository(39001, 'test')
        command.side_effect = ['Record Count : 25', rows]
        self.assertEqual(boardcheck.check_repository(39001, 'test'), 25)

    @patch.object(boardcheck.socket, 'if_nameindex', return_value=[(1, 'lo'), (2, 'eth0')])
    def test_lanplus_requires_loopback_only(self, interfaces):
        with self.assertRaisesRegex(RuntimeError, 'loopback-only'):
            boardcheck.require_loopback()
        interfaces.return_value = [(1, 'lo')]
        boardcheck.require_loopback()

    @patch.object(boardcheck.socket, 'if_nameindex', return_value=[(1, 'lo')])
    def test_interactive_https_relay(self, _interfaces):
        with socket.socket() as vm, boardcheck.browser_listener() as host:
            vm.bind(('127.0.0.1', 0))
            vm.settimeout(5)
            vm.listen()
            self.assertEqual(host.getsockname()[0], '127.0.0.1')
            with boardcheck.forward_browser(host, vm.getsockname()[1]) as port:
                with socket.create_connection(('127.0.0.1', port), timeout=5) as client:
                    peer, _ = vm.accept()
                    with peer:
                        peer.settimeout(5)
                        client.sendall(b'hello')
                        self.assertEqual(peer.recv(5, socket.MSG_WAITALL), b'hello')
                        peer.sendall(b'world')
                        self.assertEqual(client.recv(5, socket.MSG_WAITALL), b'world')

    @patch.object(boardcheck.subprocess, 'run')
    def test_ipmi_loopback_and_secret_pipe(self, run):
        password = boardcheck.ipmi_password()
        self.assertEqual(len(password), 20)

        def check(argv, **kwargs):
            self.assertNotIn(password, ' '.join(argv))
            self.assertNotIn('env', kwargs)
            self.assertEqual(argv[argv.index('-H') + 1], '127.0.0.1')
            self.assertEqual(argv[argv.index('-C') + 1], '17')
            self.assertEqual(argv[argv.index('-L') + 1], 'OPERATOR')
            fd, = kwargs['pass_fds']
            self.assertEqual(os.read(fd, 64), password.encode() + b'\n')
            return Mock(returncode=0, stdout='ok')

        run.side_effect = check
        self.assertEqual(boardcheck.command(39001, password, 'mc', 'info'), 'ok')
        with self.assertRaises(ValueError):
            boardcheck.command(623, password, 'mc', 'info')
        run.assert_called_once()

    def test_ipmi_is_separate_and_restricted(self):
        client = Mock()
        client.request.return_value = (201, {})
        password = boardcheck.ipmi_password()
        boardcheck.create_account(client, password)
        address, post = client.request.call_args.args
        self.assertEqual(address, boardcheck.ACCOUNTS)
        account = json.loads(post)
        self.assertEqual(account['AccountTypes'], ['IPMI'])
        self.assertNotEqual(account['UserName'], provision.ADMIN)
        self.assertEqual(account['RoleId'], 'Operator')
        client.request.return_value = (403, {'message': password})
        with self.assertRaisesRegex(RuntimeError, '403') as error:
            boardcheck.create_account(client, password)
        self.assertNotIn(password, str(error.exception))


if __name__ == '__main__':
    unittest.main()
