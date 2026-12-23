"""Exercise the same release rules used by BitBake and the BMC updater."""
import os
from pathlib import Path
import shlex
import subprocess
import tempfile
import textwrap
import unittest


HERE = Path(__file__).resolve().parent
FLASH = HERE.parent
VALID = ('0.0.0', '1.6.0', '1.6.1', '1.10.11', '4294967295.4294967295.4294967295')
INVALID = ('', '0', '.2.3', '1..3', '1.2', '1.2.', '1.2.3.', '1.2.3.4',
           '01.2.3', '1.02.3', '1.2.03', '1.2.00', '1.+2.3', '-1.2.3',
           '1.2.3-rc1', '1.2.3+build', 'v1.2.3', '"1.2.3"', '1.2.3 ',
           ' 1.2.3', '1.2.3\r', '1.2.3\x00', '١.2.3', '1.2.3e0',
           '4294967296.0.0', '0.4294967296.0', '0.0.4294967296', '9' * 100 + '.0.0')


class ReleaseTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(tmp.cleanup)
        root = Path(tmp.name)
        cls.running = root / 'os-release'
        cls.manifest = root / 'MANIFEST'
        cls.binary = root / 'release'
        subprocess.run([*shlex.split(os.environ.get('CXX', 'c++')), '-std=c++23',
                        '-Wall', '-Wextra', '-Werror', '-pedantic',
                        '-I', FLASH / 'phosphor-software-manager', HERE / 'release.cpp',
                        '-o', cls.binary], check=True)

    def setUp(self):
        self.running.write_text('ID=openbmc-phosphor\nVERSION_ID=1.6.0\n')
        self.manifest.write_text('version=1.6.1\nBuildId=20261223\n')

    def check(self, expected, requested='1.6.1'):
        subprocess.run([self.binary, self.running, self.manifest, requested,
                        'yes' if expected else 'no'], check=True)

    def test_numeric_order(self):
        for current, target in (('0.0.0', '0.0.1'), ('1.6.0', '1.6.1'),
                                ('1.6.9', '1.6.10'), ('1.9.99', '1.10.0'),
                                ('2.99.99', '10.0.0'), ('4294967294.0.0', VALID[-1])):
            with self.subTest(current=current, target=target):
                self.running.write_text('VERSION_ID=' + current)
                self.manifest.write_text('version=' + target)
                self.check(True, target)
                self.running.write_text('VERSION_ID=' + target)
                self.check(False, target)
                self.manifest.write_text('version=' + current)
                self.check(False, current)

    def test_untrusted_request_must_match_manifest(self):
        self.check(True)
        self.check(False, '1.6.2')
        self.check(False, '01.6.1')

    def test_bad_release_on_either_side(self):
        for bad in INVALID:
            with self.subTest(bad=bad):
                self.running.write_text('VERSION_ID=0.0.0\n')
                self.manifest.write_text('version=' + bad + '\n')
                self.check(False, bad if '\x00' not in bad else '1.2.3')
                self.running.write_text('VERSION_ID=' + bad + '\n')
                self.manifest.write_text('version=' + VALID[-1] + '\n')
                self.check(False, VALID[-1])

    def test_missing_duplicate_or_unreadable(self):
        for path, line in ((self.manifest, 'version=1.6.1\n'),
                           (self.running, 'VERSION_ID=1.6.0\n')):
            with self.subTest(path=path):
                for text in ('', 'other=' + line, line * 2, line + line.split('=')[0] + '=\n'):
                    path.write_text(text)
                    self.check(False)
                path.unlink()
                self.check(False)
                path.mkdir()
                self.check(False)
                path.rmdir()
                path.write_text(line)
                self.check(True)

    def test_build_gate_matches_runtime_and_leaves_labs_alone(self):
        # Run the actual BitBake Python prefunction with stand-in d and bb.
        recipe = (FLASH / 'os-release.bbappend').read_text()
        task = textwrap.dedent(recipe.split('() {\n', 1)[1].split('\n}', 1)[0])
        action = compile(task, str(FLASH / 'os-release.bbappend'), 'exec')

        class Build:
            def getVar(self, name):
                return {'VERSION_ID': self.version, 'EPYCD8_HARDWARE': self.hardware}[name]

            def fatal(self, message):
                raise ValueError(message)

        build = Build()
        env = {'bb': build, 'd': build}
        build.hardware = '1'
        for build.version in VALID:
            exec(action, env)
        for build.version in (*INVALID, None):
            with self.subTest(version=build.version), self.assertRaises(ValueError):
                exec(action, env)
        build.hardware = '0'
        build.version = '1.5.3-board4'
        exec(action, env)


if __name__ == '__main__':
    unittest.main()
