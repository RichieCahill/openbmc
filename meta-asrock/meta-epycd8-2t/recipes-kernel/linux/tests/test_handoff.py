"""Compile the kernel command and cleanup paths against fault-injecting I/O."""
import os
from pathlib import Path
import shlex
import subprocess
import tempfile
import unittest


HERE = Path(__file__).resolve().parent
PATCH = HERE.parent / 'linux-aspeed/0005-EPYCD8-front-panel-handoff.patch'


class HandoffTest(unittest.TestCase):
    def test_driver(self):
        source = PATCH.read_text().split('+++ b/drivers/gpio/gpio-epycd8-panel.c\n', 1)[1]
        source = ''.join(line[1:] for line in source.splitlines(True) if line.startswith('+'))
        core = source[source.index('#define STRAP'):source.index('static int panel_probe')]
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            (work / 'driver.inc').write_text(core)
            subprocess.run([*shlex.split(os.environ.get('CC', 'cc')), '-std=gnu11',
                            '-Wall', '-Werror', '-Wno-unused-function', '-I.', HERE / 'handoff.c',
                            '-o', 'handoff'], cwd=work, check=True)
            subprocess.run(['./handoff'], cwd=work, check=True, timeout=5)


if __name__ == '__main__':
    unittest.main()
