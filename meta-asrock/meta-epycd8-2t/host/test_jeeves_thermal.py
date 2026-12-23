# SPDX-License-Identifier: MIT
"""Offline tests. No access to a running service manager or real sensors."""

from contextlib import ExitStack, redirect_stderr, redirect_stdout
from io import StringIO
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

import jeeves_thermal as thermal


class Monitor(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        root = Path(stack.enter_context(tempfile.TemporaryDirectory()))
        self.output = stack.enter_context(redirect_stdout(StringIO()))
        stack.enter_context(redirect_stderr(self.output))
        self.command = stack.enter_context(patch.object(thermal.subprocess, "run"))
        self.hostname = stack.enter_context(patch.object(thermal.socket, "gethostname",
                                                         return_value="jeeves"))
        for name in ("PCI", "DMI", "CPU"):
            stack.enter_context(patch.object(thermal, name, root / name))
        thermal.DMI.mkdir()
        (thermal.DMI / "board_vendor").write_text("ASRockRack\n")
        (thermal.DMI / "board_name").write_text("EPYCD8\n")
        thermal.CPU.write_text("model name\t: AMD EPYC 7551 32-Core Processor\n")
        driver = thermal.PCI / "drivers/k10temp"
        driver.mkdir(parents=True)
        self.hwmons = []
        for n, address in enumerate(thermal.DEVICES):
            device = thermal.PCI / "devices" / address
            hwmon = device / "hwmon" / f"hwmon{19 - n}"
            hwmon.mkdir(parents=True)
            (device / "driver").symlink_to(driver)
            (hwmon / "device").symlink_to(device)
            (hwmon / "name").write_text("k10temp\n")
            (hwmon / "temp1_label").write_text("Tctl\n")
            (hwmon / "temp1_input").write_text(f"{44000 + n * 125}\n")
            (hwmon / "temp3_input").write_text("100000\n")  # Tccd is ignored.
            self.hwmons.append(hwmon)

    def invoke(self, *args):
        with patch.object(thermal.sys, "argv", ["monitor", *args]):
            return thermal.main()

    def test_diagnostic_defaults_to_read_only(self):
        self.assertEqual(self.invoke(), 0)
        self.assertIn("0000:00:1b.3=44.375C", self.output.getvalue())
        sensor = self.hwmons[-1] / "temp1_input"
        sensor.write_text("95000\n")
        self.assertEqual(self.invoke("--check"), 1)
        sensor.unlink()
        self.assertEqual(self.invoke(), 1)
        self.command.assert_not_called()

    def test_host_mismatch(self):
        self.hostname.return_value = "another-host"
        self.assertEqual(self.invoke("--guard"), 1)
        self.hostname.return_value = "jeeves"
        (thermal.DMI / "board_name").write_text("EPYCD8-X\n")
        self.assertEqual(self.invoke(), 1)
        (thermal.DMI / "board_name").write_text("EPYCD8\n")
        thermal.CPU.write_text("model name : AMD EPYC 7551P 32-Core Processor\n")
        self.assertEqual(self.invoke(), 1)
        self.command.assert_not_called()

    def test_requires_supervision_and_root(self):
        with patch.dict(thermal.os.environ, {}, clear=True), patch.object(thermal.os, "geteuid", return_value=0):
            self.assertEqual(self.invoke("--guard"), 1)
        with patch.object(thermal.os, "geteuid", return_value=1000):
            self.assertEqual(self.invoke("--guard"), 1)
        self.command.assert_not_called()

    def test_malformed_temperature(self):
        for raw in (b"0\n", b"-1\n", b" 95000\n", b"95000", b"95001\n",
                    b"128000\n", b"95000\n93000\n", b"95000\0\n"):
            with self.subTest(raw=raw):
                (self.hwmons[0] / "temp1_input").write_bytes(raw)
                self.assertIsNone(thermal.read_tctl(thermal.DEVICES[0]))

    def test_source_substitution_and_ambiguity(self):
        (self.hwmons[0] / "temp1_label").write_text("Tdie\n")
        (self.hwmons[1] / "name").write_text("acpitz\n")
        (self.hwmons[2].parent / "hwmon50").mkdir()
        driver = self.hwmons[3].parent.parent / "driver"
        driver.unlink()
        driver.symlink_to(thermal.PCI / "drivers")
        self.assertEqual(thermal.sample()[1], [None] * 4)

    def test_late_read_invalidates_sample(self):
        with patch.object(thermal, "now", side_effect=[0.0, 2.01]):
            self.assertEqual(thermal.sample()[1], [None] * 4)

    def monitor(self, hottest, gap_at=None):
        samples = [(n + (4 if gap_at is not None and n >= gap_at else 0),
                    [44000, 42000, 43000, value]) for n, value in enumerate(hottest)]
        with (patch.object(thermal, "sample", side_effect=samples),
              patch.object(thermal, "notify") as notify,
              patch.object(thermal.time, "sleep"),
              patch.object(thermal.os, "geteuid", return_value=0),
              patch.dict(thermal.os.environ, {"NOTIFY_SOCKET": "/unused", "WATCHDOG_USEC": "10000000"}),
              self.assertRaises(StopIteration)):
            thermal.guard()
        self.assertEqual(notify.call_count, len(samples))
        self.assertIn("WATCHDOG=1", notify.call_args.args[0])

    def test_gap_or_interruption_breaks_hot_sequence(self):
        for value in (None, 94875):
            self.monitor([95000] * 4 + [value] + [96000] * 4)
        self.monitor([95000] * 8, gap_at=4)
        self.command.assert_not_called()

    def test_sustained_hottest_source_requests_graceful_shutdown_only(self):
        self.monitor([95000] * 5)
        self.command.assert_called_once_with(
            ["/run/current-system/sw/bin/systemctl", "--no-ask-password", "--no-block", "poweroff"],
            check=True, timeout=4, stdin=subprocess.DEVNULL)

    def test_missing_source_reports_fault_independently_of_valid_hot_readings(self):
        (self.hwmons[0] / "temp1_input").unlink()
        (self.hwmons[1] / "temp1_input").write_text("96000\n")
        with (patch.object(thermal, "notify"),
              patch.object(thermal.time, "sleep", side_effect=[None] * 4 + [StopIteration]),
              patch.object(thermal.os, "geteuid", return_value=0),
              patch.dict(thermal.os.environ, {"NOTIFY_SOCKET": "/unused", "WATCHDOG_USEC": "10000000"}),
              self.assertRaises(StopIteration)):
            thermal.guard()
        self.assertIn("FAULT", self.output.getvalue())
        self.command.assert_called_once()

    def test_requests_are_rate_limited_while_still_hot(self):
        self.monitor([96000] * 64)
        self.command.assert_called_once()
        self.command.reset_mock()
        self.command.side_effect = [subprocess.TimeoutExpired("systemctl", 4), None]
        self.monitor([96000] * 21)
        self.assertEqual(self.command.call_count, 2)
        self.assertIn("request failed", self.output.getvalue())


if __name__ == "__main__":
    unittest.main()
