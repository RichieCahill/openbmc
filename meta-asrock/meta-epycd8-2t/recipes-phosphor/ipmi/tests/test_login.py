"""Run the deployed LANplus policy with synthetic timestamps and no network."""
import os
from pathlib import Path
import shlex
import subprocess
import tempfile
import unittest


class LoginTests(unittest.TestCase):
    def test_limit(self):
        here = Path(__file__).resolve().parent
        with tempfile.TemporaryDirectory() as tmp:
            binary = Path(tmp) / 'login'
            subprocess.run([*shlex.split(os.environ.get('CXX', 'c++')), '-std=c++23',
                            '-Wall', '-Wextra', '-Werror', '-pedantic', '-UNDEBUG',
                            '-I', here.parent / 'phosphor-ipmi-net', here / 'login.cpp',
                            '-o', binary], check=True)
            subprocess.run([binary], check=True)
