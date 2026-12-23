"""Exercise the patched shutdown updater against ordinary files, without root.

Run with python3 test_update.py on a host with bash, patch and GNU coreutils.
"""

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
    @classmethod
    def setUpClass(cls):
        with tempfile.TemporaryDirectory() as tmp:
            script = Path(tmp) / UPSTREAM.name
            shutil.copyfile(UPSTREAM, script)
            subprocess.run(['patch', '-s', '--batch', '-p1', '--fuzz=0', '-i', PATCH],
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


if __name__ == '__main__':
    unittest.main()
