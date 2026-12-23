"""Test the panel-only x86-power-control adapter using temporary files."""
import json
import os
from pathlib import Path
import shlex
import subprocess
import tempfile
import unittest


FILES = Path(__file__).resolve().parents[1] / 'x86-power-control'


class PanelTests(unittest.TestCase):
    def test_panel_configuration(self):
        config = json.loads((FILES / 'power-config-panel.json').read_text())
        self.assertEqual(config['gpio_configs'], [])
        # The kernel can still be holding the button for up to 10 seconds
        # after an early change in the power-good signal.
        self.assertGreaterEqual(config['timing_configs']['PowerCycleMs'], 11000)

    def test_commands_and_feedback(self):
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            # The production build has fixed paths and no runtime overrides.
            source = (FILES / 'epycd8-panel.hpp').read_text()
            prefix = '/sys/bus/platform/devices/epycd8-panel/'
            self.assertEqual(source.count(prefix), 2)
            source = source.replace(prefix, './')
            self.assertNotIn('/sys/', source)
            (work / 'epycd8-panel.hpp').write_text(source)
            subprocess.run([*shlex.split(os.getenv('CXX', 'c++')), '-std=c++20',
                            '-Wall', '-Wextra', '-Werror', '-I.', '-o', 'panel',
                            str(Path(__file__).resolve().with_name('panel.cpp'))],
                           cwd=work, check=True)
            subprocess.run(['./panel'], cwd=work, check=True, timeout=5)


if __name__ == '__main__':
    unittest.main()
