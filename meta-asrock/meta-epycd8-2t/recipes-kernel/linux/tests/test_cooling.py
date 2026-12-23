"""Compile the board's U-Boot and Linux cooling paths against fault-injecting MMIO."""
import os
from pathlib import Path
import shlex
import subprocess
import tempfile
import unittest


HERE = Path(__file__).resolve().parent
UBOOT = HERE.parents[2] / 'recipes-bsp/u-boot/u-boot-aspeed-sdk/0006-EPYCD8-start-fans.patch'
KERNEL = HERE.parent / 'linux-aspeed/0008-Guard-EPYCD8-cooling.patch'

HEALTH = KERNEL.with_name('0010-EPYCD8-cooling-health.patch')


def additions(path):
    return ''.join(line[1:] for line in path.read_text().splitlines(True)
                   if line.startswith('+') and not line.startswith('+++'))


class CoolingTests(unittest.TestCase):
    def test_cooling_guard(self):
        self._check(False)

    def test_hardware_routing(self):
        self._check(True)

    def _check(self, hardware):
        boot, linux = additions(UBOOT), additions(KERNEL)
        self.assertIn('CONFIG_BOARD_EARLY_INIT_F=y', boot)
        self.assertIn('epycd8_disallowed(priv, index, fan_ctrl)', linux)
        self.assertIn('epycd8_disallowed(cdev->priv, cdev->pwm_port', linux)
        self.assertIn('disable_delayed_work_sync(&priv->guard_work)', linux)
        early = boot[boot.index('#define SCU_RESET1'):boot.index('if (epycd8_fans_ready() &&')]
        guard = linux[linux.index('#define EPYCD8_PWM_MASK'):linux.index('if (epycd8_disallowed(')]
        flags = []
        if hardware:
            # Reconstruct just the changed worker hunk from the board patches.
            # Include the actual sysfs handler, with its combined routing/duty check.
            health = additions(HEALTH)
            sample = health[health.index('static bool epycd8_routing_ok'):
                            health.index('static DEVICE_ATTR_RO')]
            changes = next(h for h in HEALTH.read_text().split('\n@@ -')
                           if '+\tbool routed =' in h).splitlines(True)[1:]
            old, new = (''.join(line[1:] for line in changes if line[0] != skip)
                        for skip in ('+', '-'))
            self.assertIn(old, guard)
            pos = guard.index('static bool epycd8_restore_fans')
            guard = guard[:pos] + sample + guard[pos:].replace(old, new)
            flags = ['-DHARDWARE', '-Wno-unused-parameter']
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            (work / 'early.inc').write_text(early)
            (work / 'guard.inc').write_text(guard)
            subprocess.run([*shlex.split(os.environ.get('CC', 'cc')), '-std=gnu11',
                            '-Wall', '-Wextra', *flags, '-Werror', '-I.', HERE / 'cooling.c',
                            '-o', 'cooling'], cwd=work, check=True)
            subprocess.run(['./cooling'], cwd=work, check=True, timeout=5)


if __name__ == '__main__':
    unittest.main()
