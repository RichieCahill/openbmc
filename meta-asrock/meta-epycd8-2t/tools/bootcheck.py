#!/usr/bin/env python3
"""Cold-boot a checked OpenBMC deploy directory in an isolated AST2500 VM."""
import argparse
import hashlib
import json
from pathlib import Path
import re
import socket
import subprocess
import tempfile
import time

import sizecheck


PACKAGES = {'epycd8-lab', 'entity-manager', 'dbus-sensors', 'phosphor-pid-control',
            'x86-power-control', 'bmcweb', 'obmc-ikvm'}
FAILURES = (b'Kernel panic', b'Bad Data CRC', b'Bad FIT', b'Verification failed')


def check_deploy(deploy):
    paths = {key: deploy / ('image-' + key) for key in sizecheck.COMPONENTS}
    image = (deploy / 'image-bmc').resolve()
    report = sizecheck.verify(paths, image)
    if not report['image_verified']:
        raise ValueError('; '.join(report['errors']))
    # The unversioned symlinks can point at different builds during deploy.
    # Require the exact manifest beside the checked, timestamped static image.
    manifest = (deploy / 'obmc-phosphor-image-epycd8-2t.manifest').resolve()
    if manifest.with_suffix('.static.mtd') != image:
        raise ValueError('The package manifest and image are from different builds')
    installed = {line.split()[0] for line in manifest.read_text().splitlines() if line.strip()}
    if PACKAGES - installed:
        raise ValueError('Missing packages: ' + ', '.join(sorted(PACKAGES - installed)))
    report['checked_packages'] = sorted(PACKAGES)
    return report


def qmp(stream, name, **arguments):
    stream.write(json.dumps({'execute': name, 'arguments': arguments}).encode() + b'\n')
    while True:
        message = json.loads(stream.readline())
        if 'event' not in message:
            if 'error' in message:
                raise RuntimeError(message['error'])
            return message['return']


def wait_reading(serial, degrees, timeout):
    # A temporary mismatch is expected while dbus-sensors polls the device.
    # Require both values in one line, including a complete D-Bus number.
    marker = re.compile(rb'EPYCD8_TEMP ' + str(degrees * 1000).encode() +
                        rb' d ' + str(degrees).encode() + rb'(?:\.0+)?\r?\n')
    data = bytearray()
    deadline = time.monotonic() + timeout
    while not marker.search(data):
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError(f'No matching OpenBMC sensor reading at {degrees} C')
        serial.settimeout(remaining)
        chunk = serial.recv(32768)
        if not chunk:
            raise EOFError('Guest console closed')
        data.extend(chunk)
        if len(data) > 4 * 1024 * 1024 or any(x in data for x in FAILURES):
            raise RuntimeError('Unexpected serial output')
    return bytes(data)


def exercise(control, serial):
    control.settimeout(10)
    with control.makefile('rwb', buffering=0) as stream:
        version = json.loads(stream.readline())['QMP']['version']['qemu']
        qmp(stream, 'qmp_capabilities')
        base = '/machine/unattached'
        device, = [item for item in qmp(stream, 'qom-list', path=base)
                   if item['type'] == 'child<tmp105>']
        sensor = dict(path=base + '/' + device['name'], property='temperature')
        for degrees in (31, 42):
            qmp(stream, 'qom-set', **sensor, value=degrees * 1000)
            if qmp(stream, 'qom-get', **sensor) != degrees * 1000:
                raise RuntimeError('Virtual sensor injection failed')
            if degrees == 31:
                qmp(stream, 'cont')
                boot = wait_reading(serial, degrees, 240)
                if not all(marker in boot for marker in (b'U-Boot 2019.04', b'FIT Image at 20080000',
                                                        b'Linux version', b'EPYCD8_OPENBMC_LAB')):
                    raise RuntimeError('Missing OpenBMC boot milestones')
            else:
                wait_reading(serial, degrees, 25)
    return {'qemu': version, 'hwmon_and_dbus_celsius': [31, 42]}


def boot(raw):
    with tempfile.TemporaryDirectory(prefix='epycd8-') as tmp:
        work = Path(tmp)
        (work / 'flash').write_bytes(raw)
        ctl, ctl_guest = socket.socketpair()
        console, console_guest = socket.socketpair()
        with ctl, ctl_guest, console, console_guest:
            args = ['qemu-system-arm', '-M', 'ast2500-evb,fmc-model=mx25l25635e',
                    '-m', '256M', '-accel', 'tcg', '-S', '-display', 'none',
                    '-nic', 'none', '-no-reboot', '-no-user-config', '-monitor', 'none',
                    '-chardev', f'socket,id=ctl,fd={ctl_guest.fileno()}',
                    '-mon', 'chardev=ctl,mode=control',
                    '-chardev', f'socket,id=uart,fd={console_guest.fileno()},logfile=serial.log',
                    '-serial', 'chardev:uart',
                    '-drive', 'file=flash,format=raw,if=mtd,snapshot=on']
            with subprocess.Popen(args, cwd=work, stdin=subprocess.DEVNULL,
                                  pass_fds=(ctl_guest.fileno(), console_guest.fileno())) as proc:
                ctl_guest.close()
                console_guest.close()
                try:
                    return exercise(ctl, console)
                except Exception:
                    log = work / 'serial.log'
                    if log.exists():
                        import sys
                        print(log.read_bytes()[-2400:].decode(errors='replace'), file=sys.stderr)
                    raise
                finally:
                    proc.terminate()
                    try:
                        proc.wait(timeout=4)
                    except subprocess.TimeoutExpired:
                        proc.kill()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('deploy', type=Path)
    deploy = parser.parse_args().deploy
    report = check_deploy(deploy)
    raw = (deploy / 'image-bmc').read_bytes()
    if hashlib.sha256(raw).hexdigest() != report['image']['sha256']:
        raise ValueError('Image changed after verification')
    report['boot'] = boot(raw)
    report['result'] = 'OpenBMC QEMU temperature check passed'
    report['physical_hardware_tested'] = False
    print(json.dumps(report, indent=2))


if __name__ == '__main__':
    main()
