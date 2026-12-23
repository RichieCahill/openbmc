#!/usr/bin/env python3
"""Exercise the gpio-sim helper with ordinary files, no VM or GPIO access."""
import json
import os
from pathlib import Path
import select
import shlex
import subprocess
import tempfile
import unittest


FILES = Path(__file__).resolve().parents[1] / 'x86-power-control'


class FeedbackTests(unittest.TestCase):
    def test_lines(self):
        # check-dtb.sh --full checks these offsets on the compiled device tree.
        config = json.loads((FILES / 'power-config-host0.json').read_text())
        lines = [('PowerOk', 'SIM_PSU_GOOD'), ('PowerOut', 'SIM_POWER_OUT'),
                 ('ResetOut', 'SIM_RESET_OUT'), ('PostComplete', 'SIM_POST_COMPLETE'),
                 ('PowerButton', 'SIM_POWER_BUTTON'), ('ResetButton', 'SIM_RESET_BUTTON')]
        self.assertEqual(config['gpio_configs'], [
            {'Name': signal, 'Type': 'GPIO', 'LineName': name,
             'Polarity': 'ActiveLow' if signal.endswith('Button') else 'ActiveHigh'}
            for signal, name in lines])

    def test_feedback(self):
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            # Build with an isolated relative path. The deployed executable
            # has a fixed gpio-sim path and accepts no runtime overrides.
            source = (FILES / 'epycd8-qemu-host.c').read_text()
            source = source.replace('/sys/bus/platform/drivers/gpio-sim/gpio-sim/', './')
            self.assertNotIn('/sys/', source)
            (work / 'host.c').write_text(source)
            subprocess.run([*shlex.split(os.environ.get('CC', 'cc')), '-Wall', '-Wextra',
                            '-Werror', 'host.c', '-lsystemd', '-o', 'host'], cwd=work, check=True)
            chip = work / 'gpiochip7'
            lines = [chip / f'sim_gpio{i}' for i in range(6)]
            for line in lines:
                line.mkdir(parents=True)
                (line / 'value').write_text('0\n')
                (line / 'pull').touch()

            def drive(i, value):
                tmp = lines[i] / 'new'
                tmp.write_text(f'{value}\n')
                tmp.replace(lines[i] / 'value')

            def expect(event):
                self.assertTrue(select.select([proc.stdout], [], [], 5)[0], event)
                self.assertEqual(proc.stdout.readline(), f'EPYCD8_SIM_{event}\n'.encode())

            def check_pull(i, direction):
                # Regular files can retain trailing data after a shorter write.
                self.assertTrue((lines[i] / 'pull').read_text().startswith('pull-' + direction))

            env = os.environ.copy()
            env.pop('NOTIFY_SOCKET', None)
            with subprocess.Popen(['./host'], cwd=work, env=env, stdout=subprocess.PIPE,
                                  bufsize=0) as proc:
                try:
                    expect('HOST ready')
                    check_pull(4, 'up')
                    check_pull(5, 'up')
                    drive(1, 1)
                    expect('POWER on')
                    check_pull(0, 'up')
                    expect('POST_COMPLETE')
                    check_pull(3, 'up')
                    drive(1, 0)
                    drive(2, 1)
                    expect('RESET')
                    check_pull(3, 'down')
                    drive(2, 0)
                    expect('POST_COMPLETE')
                    check_pull(3, 'up')
                    drive(1, 1)
                    expect('POWER off')
                    check_pull(0, 'down')
                    check_pull(3, 'down')
                    self.assertFalse(select.select([proc.stdout], [], [], 1.2)[0])
                finally:
                    proc.terminate()

            (work / 'gpiochip8').mkdir()
            failed = subprocess.run(['./host'], cwd=work, env=env, capture_output=True, timeout=5)
            self.assertNotEqual(failed.returncode, 0)
            self.assertIn(b'single EPYCD8 gpio-sim bank', failed.stderr)


if __name__ == '__main__':
    unittest.main()
