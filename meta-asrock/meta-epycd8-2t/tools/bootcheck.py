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
FAILURES = (b'Kernel panic', b'Bad Data CRC', b'Bad FIT', b'Verification failed',
            b'Failed to start ', b'Dependency failed for ')
TEMPERATURES = (31, 42, 20, 0, -5, 65, 31)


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
        for step, degrees in enumerate(TEMPERATURES):
            qmp(stream, 'qom-set', **sensor, value=degrees * 1000)
            if qmp(stream, 'qom-get', **sensor) != degrees * 1000:
                raise RuntimeError('Virtual sensor injection failed')
            if step == 0:
                qmp(stream, 'cont')
                boot = wait_reading(serial, degrees, 240)
                if boot.count(b'Verifying Hash Integrity ... sha256+ OK') != 3:
                    raise RuntimeError('Expected verified kernel, ramdisk and device tree')
                if not all(marker in boot for marker in (b'U-Boot 2019.04', b'FIT Image at 20080000',
                                                        b'Linux version', b'EPYCD8_OPENBMC_LAB')):
                    raise RuntimeError('Missing OpenBMC boot milestones')
            else:
                wait_reading(serial, degrees, 25)
    return {'qemu': version, 'hwmon_and_dbus_celsius': list(TEMPERATURES)}


def _run_vm(work, *, persistent=False):
    drive = 'file=flash,format=raw,if=mtd'
    if not persistent:
        drive += ',snapshot=on'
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
                '-drive', drive]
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


def boot(raw):
    with tempfile.TemporaryDirectory(prefix='epycd8-') as tmp:
        work = Path(tmp)
        (work / 'flash').write_bytes(raw)
        return _run_vm(work)


def power_cycle(raw):
    """Restart QEMU twice with the same private flash, including the guest's writes."""
    start = sizecheck.layout()['partitions']['rwfs']['offset_bytes']
    results = []
    machine = None
    boot_ids = set()
    with tempfile.TemporaryDirectory(prefix='epycd8-cycle-') as tmp:
        work = Path(tmp)
        flash = work / 'flash'
        flash.write_bytes(raw)
        for _ in range(3):
            result = _run_vm(work, persistent=True)
            current = flash.read_bytes()
            if len(current) != len(raw) or current[:start] != raw[:start]:
                raise RuntimeError('Unexpected flash change outside rwfs')
            if current == raw:
                raise RuntimeError('Guest left no persistent data in rwfs')
            # The serial login prompt includes systemd machine and boot IDs.
            # Require a new boot of the same guest without storing the IDs.
            log = work / 'serial.log'
            ids = set(re.findall(rb';machineid=([0-9a-f]{32});bootid=([0-9a-f]{32});',
                                 log.read_bytes()))
            log.unlink()
            if len(ids) != 1:
                raise RuntimeError('Missing or inconsistent guest identity')
            guest, boot_id = ids.pop()
            if machine is not None and guest != machine:
                raise RuntimeError('Machine ID did not persist')
            if boot_id in boot_ids:
                raise RuntimeError('Repeated boot ID')
            machine = guest
            boot_ids.add(boot_id)
            result['rwfs_sha256'] = hashlib.sha256(current[start:]).hexdigest()
            results.append(result)
    return {'boots': results, 'machine_id_preserved': True, 'distinct_boot_ids': True,
            'only_rwfs_changed': True}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('deploy', type=Path)
    parser.add_argument('--power-cycle', action='store_true',
                        help='Test three boots with one disposable writable flash copy')
    args = parser.parse_args()
    deploy = args.deploy
    report = check_deploy(deploy)
    raw = (deploy / 'image-bmc').read_bytes()
    if hashlib.sha256(raw).hexdigest() != report['image']['sha256']:
        raise ValueError('Image changed after verification')
    if args.power_cycle:
        report['power_cycle'] = power_cycle(raw)
        report['result'] = 'OpenBMC QEMU power cycle and temperature checks passed'
    else:
        report['boot'] = boot(raw)
        report['result'] = 'OpenBMC QEMU temperature check passed'
    report['physical_hardware_tested'] = False
    print(json.dumps(report, indent=2))


if __name__ == '__main__':
    main()
