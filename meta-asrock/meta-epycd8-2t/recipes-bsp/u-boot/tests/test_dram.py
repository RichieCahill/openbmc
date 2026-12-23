"""Compile the EPYCD8 pre-relocation code with a fault-injecting SDMC."""
import os
from pathlib import Path
import shlex
import subprocess
import tempfile
import unittest


HERE = Path(__file__).resolve().parent
PATCH = HERE.parent / 'u-boot-aspeed-sdk/0003-Align-EPYCD8-DDR4-and-ECC.patch'


class DramTests(unittest.TestCase):
    def test_scrub_and_sizing(self):
        diff = PATCH.read_text().split('+++ b/arch/arm/mach-aspeed/ast2500/board_common.c\n', 1)[1]
        after = ''.join(line[1:] for line in diff.splitlines(True) if line.startswith((' ', '+')))
        core = after[after.index('static int epycd8_ecc_range'):after.index('void board_add_ram_info')]
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            (work / 'dram.inc').write_text(core)
            subprocess.run([*shlex.split(os.environ.get('CC', 'cc')), '-std=gnu11',
                            '-Wall', '-Wextra', '-Werror', '-I.', HERE / 'dram.c',
                            '-o', 'dram'], cwd=work, check=True)
            subprocess.run(['./dram'], cwd=work, check=True, timeout=5)


if __name__ == '__main__':
    unittest.main()
