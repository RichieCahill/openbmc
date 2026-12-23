"""Exercise the patched shutdown updater against ordinary files, without root.

Run with python3 test_update.py on a host with bash, patch and GNU coreutils.
"""

import fcntl
import hashlib
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import unittest


HERE = Path(__file__).resolve().parents[1]
UPSTREAM = HERE.parents[3] / 'meta-phosphor/recipes-phosphor/initrdscripts/files/obmc-update.sh'
PATCH = HERE / 'obmc-phosphor-initfs/0001-Skip-unchanged-EPYCD8-partitions.patch'
GUARD = HERE / 'obmc-phosphor-initfs/0002-Interlock-EPYCD8-hardware-flash.patch'
ACTIONS = HERE.parent / 'flash/phosphor-software-manager/epycd8-update'
PARTS = {'kernel': b'K' * 65536, 'rofs': b'R' * 65537, 'rwfs': b'', 'u-boot': b'boot\0'}
STUBS = """
mount() { exit 90; }
umount() { exit 91; }
file_flashcp() {
    test "$1" = -v && test -f "$2" && test -f "$3" || exit 92
    printf '%s\n' "${2##*/}" >> calls
    test "${2##*/}" != "image-$fail" || return 1
    cp "$2" "$3"
}
"""


class UpdateTests(unittest.TestCase):
    hardware = False

    @classmethod
    def setUpClass(cls):
        with tempfile.TemporaryDirectory() as tmp:
            script = Path(tmp) / UPSTREAM.name
            shutil.copyfile(UPSTREAM, script)
            subprocess.run(['patch', '-s', '--batch', '-p1', '--fuzz=0', '-i', PATCH],
                           cwd=tmp, check=True)
            if cls.hardware:
                subprocess.run(['patch', '-s', '--batch', '-p1', '--fuzz=0', '-i', GUARD],
                               cwd=tmp, check=True)
            recipe = (HERE / 'obmc-phosphor-initfs.bbappend').read_text()
            sed = re.search(r"sed -i '([^']+)' ", recipe).group(1)
            subprocess.run(['sed', '-i', sed, script], check=True)
            source = script.read_text()
        # Strip early filesystem setup. Use relative paths under the temporary
        # directory and replace both flashcp call sites before executing.
        source = source[:source.index('cd /\n')] + source[source.index('# mtd number'):]
        source = re.sub(r'/(dev|sys|proc|run)/', r'./\1/', source)
        source = source.replace('flashcp -v', 'file_flashcp -v')
        if re.search(r'(?<!\.)/(dev|sys|proc|run)/|\bflashcp\b', source):
            raise RuntimeError('Unsafe path or command in test fixture')
        cls.script = source

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.pending = self.root / 'run/initramfs/pending'
        self.pending.mkdir(parents=True)
        (self.root / 'proc').mkdir()
        (self.root / 'proc/mounts').touch()
        (self.root / 'dev').mkdir()
        self.devices = {}
        for index, (part, data) in enumerate(PARTS.items()):
            name = f'mtd{index}'
            mtd = self.root / 'sys/class/mtd' / name
            mtd.mkdir(parents=True)
            (mtd / 'name').write_text(part + '\n')
            (mtd / 'size').write_text('196608\n')
            self.devices[part] = self.root / 'dev' / name
            self.devices[part].write_bytes(data + b'untouched tail')
            (self.pending / f'image-{part}').write_bytes(data)

        if self.hardware:
            self.panel = self.root / 'sys/bus/platform/devices/epycd8-panel'
            self.panel.mkdir(parents=True)
            self.power = self.panel / 'power_good'
            self.power.write_text('0\n')
            self.lock = self.panel / 'update_lock'
            self.lock.write_text('0\n')
            self.approval = self.pending.parent / '.approve-uboot'
            self.release = self.pending.parent / 'ro/usr/lib/os-release'
            self.release.parent.mkdir(parents=True)
            self.release.write_text('VERSION_ID=1.6.3\n')
            self.digest = hashlib.sha256(PARTS['u-boot']).hexdigest()

    def authorize(self):
        if self.hardware:
            (self.pending / 'release').write_text('1.6.4\n')
            (self.pending / 'approved-uboot').write_text('1.6.4 ' + self.digest + '\n')

    def update(self, *flags, success=True, fail='', inject=''):
        result = subprocess.run(
            ['bash', '--posix', '-s', '--', '--no-save-files', '--no-restore-files', *flags],
            input=STUBS + inject + '\n' + self.script, cwd=self.root,
            env={'PATH': os.environ['PATH'], 'LC_ALL': 'C', 'fail': fail},
            text=True, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=10)
        self.assertEqual(result.returncode, 0 if success else 1, result.stdout)
        calls = self.root / 'calls'
        self.calls = calls.read_text().splitlines() if calls.exists() else []
        return result.stdout

    def test_identical_payloads_ignore_unused_tail(self):
        output = self.update()
        self.assertEqual(self.calls, [])
        for part in ('kernel', 'rofs', 'u-boot'):
            self.assertIn(f'EPYCD8_UPDATE unchanged {part}\n', output)
        self.assertNotIn('EPYCD8_UPDATE programmed', output)
        self.assertEqual(list(self.pending.iterdir()), [])
        self.assertEqual(self.devices['rwfs'].read_bytes(), b'untouched tail')

    def test_only_changed_rootfs_last_byte(self):
        (self.pending / 'image-rofs').write_bytes(PARTS['rofs'][:-1] + b'!')
        output = self.update()
        self.assertEqual(self.calls, ['image-rofs'])
        self.assertIn('EPYCD8_UPDATE programmed rofs\n', output)
        self.assertTrue(self.devices['rofs'].read_bytes().endswith(b'!'))

    def test_changed_kernel_and_bootloader_still_update(self):
        self.authorize()
        for part in ('kernel', 'u-boot'):
            self.devices[part].write_bytes(b'!' + PARTS[part][1:])
        output = self.update()
        self.assertEqual(self.calls, ['image-kernel', 'image-u-boot'])
        for part in ('kernel', 'u-boot'):
            self.assertIn(f'EPYCD8_UPDATE programmed {part}\n', output)
            self.assertEqual(self.devices[part].read_bytes(), PARTS[part])

    def test_late_short_read_stops_before_first_write(self):
        self.devices['kernel'].write_bytes(b'!' * 65536)
        self.devices['u-boot'].write_bytes(b'boot')
        self.assertIn('read failed u-boot', self.update(success=False))
        self.assertEqual(self.calls, [])
        self.assertEqual(len(list(self.pending.iterdir())), 4)

    def test_comparison_error_does_not_authorize_rewrite(self):
        self.assertIn('comparison failed kernel', self.update(
            success=False, inject='cmp() { return 2; }'))
        self.assertEqual(self.calls, [])

    def test_read_error_even_with_enough_bytes(self):
        self.devices['rofs'].write_bytes(b'!' * 65537)
        self.assertIn('read failed rofs', self.update(
            success=False, inject='dd() { command dd "$@"; return 1; }'))
        self.assertEqual(self.calls, [])

    def test_flash_failure_stops_before_bootloader(self):
        self.authorize()
        for part in ('kernel', 'rofs', 'u-boot'):
            self.devices[part].write_bytes(b'!' * len(PARTS[part]))
        output = self.update(success=False, fail='rofs')
        self.assertEqual(self.calls, ['image-kernel', 'image-rofs'])
        self.assertIn('EPYCD8_UPDATE flash failed rofs', output)
        self.assertNotIn('programmed rofs', output)
        self.assertTrue((self.pending / 'image-rofs').exists())
        self.assertTrue((self.pending / 'image-u-boot').exists())

    def test_partial_set_or_nonempty_rwfs_rejected(self):
        (self.pending / 'image-rwfs').unlink()
        self.update(success=False)
        self.assertEqual(self.calls, [])
        (self.pending / 'image-rwfs').write_bytes(b'x')
        self.update(success=False)
        self.assertEqual(self.calls, [])

    def test_mount_and_size_checks_preserved(self):
        (self.root / 'proc/mounts').write_text('mtd:rofs /ro squashfs ro 0 0\n')
        self.assertIn('is mounted', self.update(success=False))
        self.assertEqual(self.calls, [])
        (self.root / 'proc/mounts').write_text('')
        (self.pending / 'image-kernel').write_bytes(b'x' * 196609)
        self.assertIn('too big', self.update(success=False))
        self.assertEqual(self.calls, [])

    def test_read_only_flags_preserved(self):
        for flag in ('--no-flash', '--ignore-mount'):
            self.assertNotIn('EPYCD8_UPDATE', self.update(flag))
            self.assertEqual(self.calls, [])
            self.assertEqual(len(list(self.pending.iterdir())), 4)

    def test_legacy_reset_still_processes_empty_rwfs(self):
        (self.pending / 'image-rwfs').rename(self.pending.parent / 'image-rwfs')
        shutil.rmtree(self.pending)
        self.assertIn('Skipping empty update of rwfs.', self.update())
        self.assertEqual(self.calls, [])
        self.assertFalse((self.pending.parent / 'image-rwfs').exists())


class HardwareUpdateTests(UpdateTests):
    hardware = True

    def action(self, *args, success=True, internal=False, inject=''):
        # Keep all helper paths under this test's temporary directory.
        source = re.sub(r'/(dev|sys|tmp|run)/', r'./\1/', ACTIONS.read_text())
        source = source.replace('export PATH=/usr/sbin:/usr/bin:/sbin:/bin',
                                'id() { echo 0; }\n' + inject)
        if re.search(r'(?<!\.)/(dev|sys|tmp|run)/', source):
            raise RuntimeError('Unsafe path in action fixture')
        name = '/usr/libexec/epycd8-stage' if internal else '/usr/bin/epycd8-update'
        result = subprocess.run(
            ['bash', '--posix', '-c', source, name, *args], cwd=self.root,
            env={'PATH': os.environ['PATH']}, text=True, stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT, timeout=10)
        self.assertEqual(result.returncode == 0, success, result.stdout)
        return result.stdout

    def prepare(self):
        self.upload = self.root / 'tmp/images/abcdf123'
        self.upload.parent.mkdir(parents=True)
        self.pending.rename(self.upload)

    def publish(self, **kwargs):
        self.action('publish', '1.6.4', 'abcdf123', internal=True, **kwargs)

    def test_publish_and_cancel_are_serialized(self):
        self.prepare()
        self.action('publish', '1.6.4', 'abcdf123', success=False)
        self.publish()
        self.assertEqual(self.lock.read_text(), '1\n')
        self.assertTrue(self.pending.is_dir())
        self.publish(success=False)
        self.action('approve-uboot', '1.6.4', self.digest, success=False)
        with (self.pending.parent / '.epycd8.lock').open('w') as current:
            fcntl.flock(current, fcntl.LOCK_EX)
            self.action('cancel', success=False)
            self.assertTrue(self.pending.is_dir())
            self.assertEqual(self.lock.read_text(), '1\n')
        self.action('cancel')
        self.assertFalse(self.pending.exists())
        self.assertEqual(self.lock.read_text(), '0\n')

    def test_changed_boot_requires_matching_one_time_approval(self):
        self.prepare()
        self.devices['u-boot'].write_bytes(b'changed')
        self.publish(success=False)
        self.assertFalse(self.pending.exists())
        self.action('approve-uboot', '1.6.5', self.digest)
        self.publish(success=False)
        self.action('approve-uboot', '1.6.4', '0' * 64)
        self.publish(success=False)
        self.action('approve-uboot', '1.6.4', self.digest)
        self.publish()
        self.assertFalse(self.approval.exists())
        self.action('cancel')
        self.publish(success=False)
        self.action('approve-uboot', '1.6.4', self.digest)
        self.publish()
        self.update()
        self.assertEqual(self.calls, ['image-u-boot'])

    def test_approval_input_validation(self):
        self.prepare()
        for version in ('1', '01.2.3', '1.6.2', '1.6.3', '1.6.4.0', '1.6.4\n',
                        '1.6.4294967296', '-1.6.4', '1..7', 'x.z.y'):
            self.action('approve-uboot', version, self.digest, success=False)
        for digest in ('', self.digest.upper(), 'a' * 65, 'b' * 63, 'z' * 64):
            self.action('approve-uboot', '1.6.4', digest, success=False)
        self.action('approve-uboot', '1.6.4', self.digest, 'extra', success=False)
        self.assertFalse(self.approval.exists())
        self.action('approve-uboot', '1.10.0', self.digest)
        self.action('cancel')
        self.assertFalse(self.approval.exists())
        self.release.write_text('VERSION_ID=1.6.3\nVERSION_ID=1.6.3\n')
        self.action('approve-uboot', '1.6.4', self.digest, success=False)

    def test_no_publish_if_not_off_or_pending(self):
        self.prepare()
        for state in ('1\n', '0\n1\n', '00\n', '', '0', '0\n\n', None):
            if state is None:
                self.power.unlink()
            else:
                self.power.write_text(state)
            self.publish(success=False)
            self.action('approve-uboot', '1.6.4', self.digest, success=False)
            self.assertFalse(self.pending.exists())
            self.assertFalse(self.approval.exists())
            self.assertEqual(self.lock.read_text(), '0\n')

    def test_power_rechecked_after_copy_and_on_shutdown(self):
        self.prepare()
        self.publish(success=False, inject='cp() { command cp "$@"; echo 1 > "$panel/power_good"; }')
        self.assertFalse(self.pending.exists())
        self.assertFalse((self.pending.parent / '.staging').exists())
        self.power.write_text('0\n')
        self.publish()
        self.devices['kernel'].write_bytes(b'!' * 65536)
        for state in ('1\n', '0\n1\n', '00\n', '', '0', '0\n\n', None):
            if state is None:
                self.power.unlink()
            else:
                self.power.write_text(state)
            self.assertIn('host not off', self.update(success=False))
            self.assertEqual(self.calls, [])
            self.assertTrue((self.pending / 'image-kernel').exists())

    def test_failed_rename_unlocks_and_leaves_no_pending(self):
        self.prepare()
        self.publish(success=False, inject='mv() { return 1; }')
        self.assertFalse(self.pending.exists())
        self.assertFalse((self.pending.parent / '.staging').exists())
        self.assertEqual(self.lock.read_text(), '0\n')
        self.lock.unlink()
        self.publish(success=False)
        self.assertFalse(self.pending.exists())
        self.assertFalse(self.lock.exists())

    def test_shutdown_requires_permission_before_any_erase(self):
        self.devices['kernel'].write_bytes(b'!' * 65536)
        self.devices['u-boot'].write_bytes(b'!' * 5)
        for approval in (None, '', f'1.6.5 {self.digest}\n', '1.6.4 ' + '0' * 64 + '\n'):
            if approval is not None:
                (self.pending / 'release').write_text('1.6.4\n')
                (self.pending / 'approved-uboot').write_text(approval)
            self.assertIn('invalid U-Boot approval', self.update(success=False))
            self.assertEqual(self.calls, [])
        self.authorize()
        (self.pending / 'image-u-boot').write_bytes(b'newer')
        self.assertIn('invalid U-Boot approval', self.update(success=False))
        self.assertEqual(self.calls, [])

    def test_shutdown_interlock_and_rwfs(self):
        self.devices['kernel'].write_bytes(b'!' * 65536)
        self.lock.unlink()
        self.assertIn('host not off', self.update(success=False))
        self.assertEqual(self.calls, [])
        self.lock.touch()
        # The stub would fail if an rwfs save/restore mount were attempted.
        self.update('--save-files', '--restore-files')
        self.assertEqual(self.calls, ['image-kernel'])
        self.assertEqual(self.lock.read_text(), '1\n')

    def test_each_new_erase_requires_fresh_host_off(self):
        self.devices['kernel'].write_bytes(b'!' * 65536)
        self.devices['rofs'].write_bytes(b'!' * 65537)
        # Simulate a physical button start after the kernel write.
        output = self.update(success=False, inject='''
            file_flashcp() {
                echo image-kernel >> calls
                cp "$2" "$3"
                echo 1 > ./sys/bus/platform/devices/epycd8-panel/power_good
            }
        ''')
        self.assertIn('host not off', output)
        self.assertEqual(self.calls, ['image-kernel'])
        self.assertEqual(self.devices['rofs'].read_bytes(), b'!' * 65537)

    def test_no_legacy_raw_firmware_path(self):
        for part in ('u-boot', 'kernel', 'rofs', 'rwfs'):
            dest = self.pending.parent / f'image-{part}'
            if self.pending.exists():
                shutil.rmtree(self.pending)
            dest.write_bytes(b'unapproved')
            self.assertIn('refusing unstaged firmware', self.update(success=False))
            self.assertEqual(self.calls, [])
            dest.unlink()


if __name__ == '__main__':
    unittest.main()
