"""A disposable AST2500 VM with no deployment image and no watchdog heartbeats."""

import json
from pathlib import Path
import shutil
import socket
import struct
import subprocess
import tempfile
import unittest

import bootcheck
import pincheck


@unittest.skipUnless(shutil.which('qemu-system-arm'), 'requires qemu-system-arm with AST2500')
class WatchdogExpiryTest(unittest.TestCase):
    def test_unfed_bmc_watchdog_resets_vm(self):
        # The firmware test verifies the live WDT1 mode and 120 s timeout.
        # This independent model test uses the same mode with a 0.5 s timer.
        # A single ARM branch to self models a CPU with no heartbeat.
        with tempfile.TemporaryDirectory(prefix='epycd8-watchdog-') as directory:
            work = Path(directory)
            (work / 'loop').write_bytes(struct.pack('<I', 0xeafffffe))
            ctl, monitor = socket.socketpair()
            test, port = socket.socketpair()
            with ctl, monitor, test, port, subprocess.Popen([
                    'qemu-system-arm', '-M', 'ast2500-evb,fmc-model=mx25l25635e',
                    '-m', '256M', '-accel', 'tcg', '-S', '-display', 'none', '-no-user-config',
                    '-serial', 'none', '-nic', 'none', '-watchdog-action', 'reset',
                    '-chardev', f'socket,id=ctl,fd={monitor.fileno()}', '-mon', 'chardev=ctl,mode=control',
                    '-chardev', f'socket,id=test,fd={port.fileno()}', '-qtest', 'chardev:test',
                    '-qtest-log', '/dev/null',
                    '-device', 'loader,file=loop,addr=0x80000000,cpu-num=0,force-raw=on'],
                    cwd=work, pass_fds=(monitor.fileno(), port.fileno()), stdin=subprocess.DEVNULL) as vm:
                monitor.close()
                port.close()
                try:
                    ctl.settimeout(10)
                    test.settimeout(5)
                    with ctl.makefile('rwb', buffering=0) as stream, test.makefile('rwb', buffering=0) as io:
                        self.assertIn('QMP', json.loads(stream.readline()))
                        bootcheck.qmp(stream, 'qmp_capabilities')
                        # WDT1 control off, reload ticks, restart key, SoC-only reset and enable.
                        for offset, value in [(12, 0), (4, 500_000), (8, 0x4755), (12, 0x13)]:
                            io.write(f'writel {0x1e785000 + offset:#x} {value:#x}\n'.encode())
                            self.assertEqual(io.readline(), b'OK\n')
                        self.assertEqual(pincheck.read32(stream, 0x1e78500c), 0x13)
                        self.assertEqual(pincheck.read32(stream, 0x1e785004), 500_000)
                        bootcheck.qmp(stream, 'cont')
                        event = json.loads(stream.readline())
                        self.assertEqual(event['event'], 'WATCHDOG')
                        self.assertEqual(event['data']['action'], 'reset')
                        event = json.loads(stream.readline())
                        self.assertEqual(event['event'], 'RESET')
                        self.assertTrue(event['data']['guest'])
                finally:
                    vm.terminate()
                    try:
                        vm.wait(timeout=5)
                    except subprocess.TimeoutExpired:
                        vm.kill()
                        vm.wait()


if __name__ == '__main__':
    unittest.main()
