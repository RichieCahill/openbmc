#!/usr/bin/env python3
"""Test hardware update guards using only disposable AST2500 guests."""
from argparse import ArgumentParser
from contextlib import ExitStack
from hashlib import sha256
import io
import json
from pathlib import Path
import socket
import tarfile
import tempfile
from unittest.mock import patch

import boardcheck
import boardprovision
import bootcheck
import panelcheck
import redfishcheck as rf
import sizecheck
import updatecheck

CASES = ('running', 'late-start', 'cancel', 'boot-blocked', 'boot-approved', 'trip', 'actions')
ACTIONS = ('AcknowledgeThermalTrip', 'ApproveBootloader', 'CancelUpdate')


def require(condition, summary):
    if not condition:
        raise RuntimeError(summary)


def status(client, pending, trip):
    manager = client.get(rf.MANAGER)
    info = manager['Oem']['EPYCD8']
    require(info.get('ThermalTrip') is trip and info.get('UpdatePending') is pending
            and info.get('ShutdownUnconfirmed') is False, f'Unexpected safety state {info}')
    for name in ACTIONS:
        action = 'EPYCD8.' + name
        require(manager['Actions']['Oem']['#' + action]['target'] ==
                rf.MANAGER + '/Actions/Oem/' + action, 'Missing maintenance action ' + action)


def action(client, name, body, expected, auth=True):
    code, _ = client.request(rf.MANAGER + '/Actions/Oem/EPYCD8.' + name,
                             json.dumps(body).encode(), auth=auth)
    require(code == expected, f'{name} returned HTTP {code}, expected {expected}')


def check_first_boot(initial, running):
    # The factory-empty environment is initialized on first boot. Verify all
    # three immutable regions, including padding, before testing any upload.
    parts = sizecheck.layout()['partitions']
    env = parts['u-boot-env']['offset_bytes']
    kernel = parts['kernel']['offset_bytes']
    rwfs = parts['rwfs']['offset_bytes']
    require(len(initial) == len(running) == sizecheck.layout()['flash_bytes'] and
            initial[:env] == running[:env] and initial[kernel:rwfs] == running[kernel:rwfs],
            'First boot modified firmware')
    return initial[env:kernel] != running[env:kernel]


def customize(work, case, source, key, original):
    # Add an existing trip only to this disposable overlay. Keep the offline
    # provisioner and the signed files free of test state and test hooks.
    install = boardprovision.install_fallback

    def install_trip(cow):
        state = cow.parent / 'var/lib/obmc/epycd8-thermal'
        state.mkdir(parents=True, mode=0o700)
        (state / 'hot').touch(mode=0o600)
        return install(cow)

    with patch.object(boardprovision, 'install_fallback', install_trip if case == 'trip' else install):
        password, mac = boardcheck.prepare(source, key, work, original, True)
    raw = (work / 'flash').read_bytes()
    rf.compare_partitions(raw, original)
    if case in ('boot-blocked', 'boot-approved'):
        # A cosmetic difference in a help string represents an older installed
        # loader. Never change, sign or export any update payload in this test.
        text = b'print command description/usage'
        end = sizecheck.layout()['partitions']['u-boot']['capacity_bytes']
        require(raw[:end].count(text) == 1, 'Expected one U-Boot help string')
        offset = raw.index(text)
        with (work / 'flash').open('r+b') as stream:
            stream.seek(offset)
            stream.write(b'P')
    return password, mac, (work / 'flash').read_bytes()


def exercise(client, work, vm, stream, version, mac, target, case, initial):
    newer, archive = target
    log = rf.wait_boot(vm, work, client, version, hardware=True)
    service = rf.inspect_manager(client, version, mac)
    panelcheck._wait_state(client, 'Off')
    panelcheck._idle(stream)
    trip = case == 'trip'
    status(client, False, trip)
    before = (work / 'flash').read_bytes()
    env_changed = check_first_boot(initial, before)
    with tarfile.open(fileobj=io.BytesIO(archive), mode='r:') as bundle:
        digest = sha256(bundle.extractfile('image-u-boot').read()).hexdigest()
    approval = {'Version': newer, 'SHA256': digest}
    confirm = {'Confirm': True}
    result = {'case': case, 'qemu_only': True, 'initial_version': version, 'target': newer,
              'first_boot_initialized_environment': env_changed}
    if case == 'actions':
        action(client, 'ApproveBootloader', approval, 401, False)
        other = boardcheck.ipmi_password()
        code, _ = client.request(boardcheck.ACCOUNTS, json.dumps({
            'UserName': 'safetyop', 'Password': other, 'RoleId': 'Operator',
            'Enabled': True, 'AccountTypes': ['Redfish', 'WebUI']}).encode())
        require(code == 201, f'Operator provisioning returned HTTP {code}')
        operator = rf.Client(work, client.port, other, 'safetyop')
        for name in ACTIONS:
            action(operator, name, approval if name == 'ApproveBootloader' else confirm, 403)
        action(client, 'ApproveBootloader', dict(approval, SHA256='bad'), 400)
        action(client, 'CancelUpdate', {'Confirm': False}, 400)
        action(client, 'ApproveBootloader', approval, 204)
        action(client, 'CancelUpdate', confirm, 204)
        action(client, 'AcknowledgeThermalTrip', confirm, 409)
        status(client, False, False)
        return dict(result, anonymous=401, operator=403, malformed=400, approve=204,
                    cancel=204, acknowledge_without_trip=409)

    def power_on():
        panelcheck._inject(stream, 'gpioAB1', True)
        panelcheck._wait_state(client, 'On')
        panelcheck._idle(stream)

    if case == 'running':
        power_on()
        action(client, 'ApproveBootloader', approval, 409)
    if case == 'boot-approved':
        action(client, 'ApproveBootloader', approval, 204)
    if trip:
        require(b'faults=0x42' in log and b'graceful Off' not in log, 'Trip was not honored')
    reject = case in ('running', 'boot-blocked')
    rf.check_task(client, client.upload(service, archive), reject)
    status(client, not reject, trip)
    if case == 'cancel':
        action(client, 'CancelUpdate', confirm, 204)
        status(client, False, False)
    if case == 'late-start':
        power_on()
    panelcheck._idle(stream)
    code, _ = client.request(rf.MANAGER + '/Actions/Manager.Reset',
                             b'{"ResetType":"GracefulRestart"}')
    require(code in (200, 202, 204), f'Manager reset failed with HTTP {code}')
    panelcheck.reseed(vm, work, stream)
    applied = case in ('boot-approved', 'trip')
    expected = newer if applied else version
    log = rf.wait_boot(vm, work, client, expected, reboot=True, hardware=True,
                       expect_blocked_flash=case == 'late-start')
    rf.inspect_manager(client, expected, mac)
    status(client, False, trip)
    after = (work / 'flash').read_bytes()
    if applied:
        require(b'Flash update completed.' in log, 'Missing flash completion')
        actions = rf.expected_actions(before, archive)
        require(actions['u-boot'] == ('programmed' if case == 'boot-approved' else 'unchanged'),
                'Unexpected bootloader test fixture')
        rf.check_actions(log, actions)
        rf.compare_partitions(after, archive)
        result['partitions'] = actions
        if trip:
            current = log.rsplit(b'U-Boot 20', 1)[-1]
            require(b'faults=0x42' in current and b'graceful Off' not in log,
                    'Lost or replayed thermal trip after update')
            result['trip_retained_without_repeated_shutdown'] = True
    else:
        end = sizecheck.layout()['partitions']['rwfs']['offset_bytes']
        require(before[:end] == after[:end], 'Flash changed outside rwfs')
        require(b'EPYCD8_UPDATE programmed' not in log and b'Flash update completed.' not in log,
                'Unexpected partition write')
        require((b'Pinging watchdog with args' in log) == (case == 'late-start'),
                'Unexpected shutdown update path')
        result['unchanged_outside_rwfs'] = True
    return dict(result, after_reboot=expected, activation_rejected=reject,
                flash_blocked_at_shutdown=case == 'late-start')


def run(source, target, key, case):
    version, original = rf.read_bundle(source, key, 'hardware')
    bundle = rf.read_bundle(target, key, 'hardware')
    require(case in CASES and updatecheck.release(version) < updatecheck.release(bundle[0]),
            'Use a recognized case and an increasing pair of hardware versions')
    boardcheck.isolate()
    with tempfile.TemporaryDirectory(prefix='epycd8-safety-') as temp, ExitStack() as stack:
        work = Path(temp)
        password, mac, initial = customize(work, case, source, key, original)
        with socket.socket() as listener:
            listener.bind((rf.HOST, 0))
            port = listener.getsockname()[1]
        client = rf.Client(work, port, password, boardprovision.ADMIN)
        control, guest = socket.socketpair()
        stack.enter_context(control)
        control.settimeout(15)
        stream = stack.enter_context(control.makefile('rwb', buffering=0))
        with guest:
            vm = rf.start(work, port, guest.fileno())
        try:
            json.loads(stream.readline())['QMP']
            bootcheck.qmp(stream, 'qmp_capabilities')
            panelcheck.inputs(stream)
            bootcheck.qmp(stream, 'cont')
            return exercise(client, work, vm, stream, version, mac, bundle, case, initial)
        finally:
            if vm.poll() is None:
                vm.terminate()
                vm.wait(timeout=15)


if __name__ == '__main__':
    parser = ArgumentParser(description=__doc__)
    parser.add_argument('source', type=Path)
    parser.add_argument('target', type=Path)
    parser.add_argument('key', type=Path)
    parser.add_argument('case', choices=CASES)
    args = parser.parse_args()
    print(json.dumps(run(args.source, args.target, args.key, args.case), indent=2))
