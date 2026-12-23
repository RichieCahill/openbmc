"""Exercise the hardware supervisor off-target with private sysfs and bus fixtures."""

import os
from pathlib import Path
import shlex
import subprocess
import tempfile
import unittest


HERE = Path(__file__).resolve().parent
SOURCE = HERE.parent / "epycd8-thermal/epycd8-thermal.c"
KERNEL = HERE.parents[2] / "recipes-kernel/linux/linux-aspeed/0010-EPYCD8-cooling-health.patch"


class ThermalTests(unittest.TestCase):
    def test_hardware_supervisor(self):
        # Only the test translation unit uses relative fixtures. Production
        # deliberately has no alternate sysfs root, age or sensor overrides.
        source = SOURCE.read_text().replace('"/sys/', '"./sys/').replace('"/run/', '"./run/')
        self.assertNotIn('"/sys/', source)
        self.assertNotIn('"/run/', source)
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            for path in ("sys/bus/platform/devices/epycd8-panel",
                         "sys/bus/i2c/devices/1-002d/hwmon/hwmon4",
                         "sys/class/hwmon/hwmon2", "sys/class/hwmon/hwmon6",
                         "run/epycd8-thermal"):
                (work / path).mkdir(parents=True)
            (work / "subject.c").write_text(source)
            subprocess.run([*shlex.split(os.environ.get("CC", "cc")), "-std=gnu11",
                            "-Wall", "-Wextra", "-Werror", "-O2", "-I.", HERE / "thermal.c",
                            "-lsystemd", "-o", "thermal"], cwd=work, check=True)
            result = subprocess.run(["./thermal"], cwd=work, check=True, timeout=5,
                                    stderr=subprocess.PIPE, text=True)
            self.assertEqual(result.stderr.count("graceful Off requested"), 1)
            self.assertIn("cannot claim trip", result.stderr)
            self.assertIn("host power changed", result.stderr)
            self.assertEqual(result.stderr.count("graceful Off "), 2)

    def test_health_uses_live_registers(self):
        # test_cooling.py exercises epycd8_full_duty() against fake MMIO.
        # Check that this read-only attribute uses that same guard.
        patch = "".join(line[1:] for line in KERNEL.read_text().splitlines(True)
                        if line.startswith("+") and not line.startswith("+++"))
        self.assertIn('of_machine_is_compatible("asrock,epycd8-2t-bmc")', patch)
        self.assertIn("priv->guarded ? &epycd8_guard_group : NULL", patch)
        self.assertIn("DEVICE_ATTR_RO(epycd8_pwm_ok)", patch)
        self.assertIn("sysfs_emit(buf, \"%d\\n\", epycd8_full_duty(priv->regmap))", patch)


if __name__ == "__main__":
    unittest.main()
