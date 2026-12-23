#!/usr/bin/env python3
"""Check front-panel mux ownership at four points in a private QEMU boot."""
import argparse
import hashlib
import json
from pathlib import Path
import socket
import subprocess
import tempfile
import time

import bootcheck


def read32(stream, address):
    result = bootcheck.qmp(stream, 'human-monitor-command',
                           **{'command-line': f'xp /1wx {address:#x}'})
    label, value = result.strip().split(':')
    if int(label, 16) != address or not 0 <= int(value, 16) < 2**32:
        raise RuntimeError('Unexpected QEMU register read')
    return int(value, 16)


def sample(stream):
    # AST2500 SD2 has priority over GPID0 / GPID2 on GPIOs D0..D3.
    return {'sd2_selected': bool(read32(stream, 0x1e6e2090) & 2),
            'bank_d_passthrough': bool(read32(stream, 0x1e6e2070) & (1 << 21)),
            'pair_select_d0_d2': (read32(stream, 0x1e6e208c) >> 8) & 3,
            'gpio_d0_d3_outputs': (read32(stream, 0x1e780004) >> 24) & 15}


def check_sample(stage, current, reset):
    if current['sd2_selected'] or current['gpio_d0_d3_outputs']:
        raise RuntimeError(f'{stage}: SD2 or GPIO output claims front-panel pads')
    if current != reset:
        raise RuntimeError(f'{stage}: front-panel pass-through selection changed')


def inspect(vm, stream, console, held=None):
    json.loads(stream.readline())['QMP']
    bootcheck.qmp(stream, 'qmp_capabilities')
    reset = sample(stream)
    check_sample('reset', reset, reset)
    samples = {'reset': reset}
    final = ('openbmc', b'EPYCD8_OPENBMC_LAB')
    if held:
        if reset['bank_d_passthrough'] or reset['pair_select_d0_d2']:
            raise RuntimeError('Need disconnected pairs at reset to test the startup guard')
        for line in ('D0', 'D2'):
            bootcheck.qmp(stream, 'qom-set', path='/machine/soc/gpio',
                          property='gpio' + line, value=line != held)
        final = ('panel_refused', b'EPYCD8_PANEL unsafe initial route')
    bootcheck.qmp(stream, 'cont')
    for stage, marker in [('u_boot', b'Hit any key to stop autoboot'),
                          ('kernel_handoff', b'Starting kernel'),
                          final]:
        deadline = time.monotonic() + 180
        while True:
            log = console.read_bytes() if console.exists() else b''
            if vm.poll() is not None or any(f in log for f in bootcheck.FAILURES):
                raise RuntimeError(f'Guest failed during {stage}')
            if marker in log:
                break
            if time.monotonic() >= deadline:
                raise TimeoutError(f'No console milestone for {stage}')
            time.sleep(0.05)
        current = sample(stream)
        check_sample(stage, current, reset)
        if held:
            levels = (read32(stream, 0x1e780000) >> 24) & 5
            if levels != (4 if held == 'D0' else 1) or b'EPYCD8_PANEL ready' in log:
                raise RuntimeError(f'{stage}: expected a held {held} and no panel takeover')
        samples[stage] = current
    return samples


def run(deploy, held=None):
    report = bootcheck.check_deploy(deploy)
    raw = (deploy / 'image-bmc').read_bytes()
    digest = hashlib.sha256(raw).hexdigest()
    if digest != report['image']['sha256']:
        raise ValueError('Image changed after verification')
    with tempfile.TemporaryDirectory(prefix='epycd8-pins-') as tmp:
        work = Path(tmp)
        (work / 'flash').write_bytes(raw)
        ctl, guest = socket.socketpair()
        with ctl, guest, subprocess.Popen([
                'qemu-system-arm', '-M', 'ast2500-evb,fmc-model=mx25l25635e',
                '-m', '256M', '-accel', 'tcg', '-S', '-no-reboot', '-display', 'none',
                '-no-user-config', '-serial', 'file:serial.log', '-nic', 'none',
                '-chardev', f'socket,id=ctl,fd={guest.fileno()}', '-mon', 'chardev=ctl,mode=control',
                '-drive', 'file=flash,format=raw,if=mtd,snapshot=on'],
                cwd=work, pass_fds=(guest.fileno(),), stdin=subprocess.DEVNULL) as vm:
            guest.close()
            try:
                ctl.settimeout(10)
                with ctl.makefile('rwb', buffering=0) as stream:
                    samples = inspect(vm, stream, work / 'serial.log', held)
            finally:
                vm.terminate()
                try:
                    vm.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    vm.kill()
                    vm.wait()
    return {'image_sha256': digest, 'samples': samples, 'physical_buttons_tested': False,
            'held_at_reset': held,
            'scope': 'QEMU register snapshots only. No electrical pass-through test.'}


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('deploy', type=Path)
    parser.add_argument('--held', choices=['D0', 'D2'],
                        help='Require the panel lab to refuse a held input at boot')
    args = parser.parse_args()
    print(json.dumps(run(args.deploy, args.held), indent=2))
