"""Exercise the EPYCD8 front-panel driver in redfishcheck's private AST2500 VM.

Only QEMU supplies the two button inputs and the host power-good signal.
All requests go through the lab's loopback HTTPS client. Sample the guest's
registers independently of both the HTTP response and its power-state report.
"""
from concurrent.futures import ThreadPoolExecutor
import json
import re
import time

import bootcheck
import fullpower
import pincheck


GPIO = '/machine/soc/gpio'
PANEL = b'EPYCD8_PANEL ready'
ACTIONS = (('On', 'On'), ('ForceRestart', 'On'), ('GracefulShutdown', 'Off'),
           ('On', 'On'), ('ForceOff', 'On'), ('ForceOff', 'Off'))


def _inject(stream, name, high):
    bootcheck.qmp(stream, 'qom-set', path=GPIO, property=name, value=high)
    if bootcheck.qmp(stream, 'qom-get', path=GPIO, property=name) is not high:
        raise RuntimeError(f'Could not set QEMU input {name}')


def inputs(stream):
    """Seed released buttons and an unpowered host before starting the VM."""
    _inject(stream, 'gpioD0', True)
    _inject(stream, 'gpioD2', True)
    _inject(stream, 'gpioAB1', False)


def reseed(vm, work, stream):
    """QEMU drops external levels on reset. Reapply them before Linux probes."""
    deadline = time.monotonic() + 360
    while time.monotonic() < deadline:
        log = fullpower._serial(work / 'serial.log')
        if vm.poll() is not None:
            raise RuntimeError('QEMU stopped before panel restart')
        if log.count(b'U-Boot 20') == 2:
            if b'Starting kernel' in log.rsplit(b'U-Boot 20', 1)[-1]:
                raise RuntimeError('Missed U-Boot window for panel inputs')
            inputs(stream)
            return
        time.sleep(0.1)
    raise RuntimeError('No second boot for panel inputs')


def _snapshot(stream, held=False):
    sample = pincheck.sample(stream)
    if sample['sd2_selected'] or sample['bank_d_passthrough']:
        raise RuntimeError(f'Unexpected front-panel mux: {sample}')
    if pincheck.read32(stream, 0x1e7801e4) & ((1 << 25) | (1 << 27)):
        raise RuntimeError('Power-good AB1 or the unverified AB3 line was driven')
    levels = (pincheck.read32(stream, 0x1e780000) >> 24) & 15
    if levels & 5 != (4 if held else 5):
        raise RuntimeError('Unexpected QEMU button input level')
    return sample['pair_select_d0_d2'], sample['gpio_d0_d3_outputs'], levels


def _idle(stream, held=False):
    pairs, outputs, _ = _snapshot(stream, held)
    if pairs != 3 or outputs:
        raise RuntimeError(f'Expected pass-through and released outputs, got {pairs=}, {outputs=}')


def _wait_state(client, expected, initial=False):
    deadline = time.monotonic() + 45
    while True:
        state = client.get(fullpower.SYSTEM).get('PowerState')
        if state == expected:
            return state
        if (initial and state is not None) or time.monotonic() >= deadline:
            raise RuntimeError(f'Expected host {expected}, got {state}')
        time.sleep(0.5)


def _accepted(request, action):
    status, reply = request.result()
    if status not in (200, 202, 204) or 'error' in reply:
        raise RuntimeError(f'Panel {action} rejected by Redfish (HTTP {status})')


def _pulse(stream, request, action, no_response=False):
    reset = action == 'ForceRestart'
    force = action == 'ForceOff'
    target = 8 if reset else 2  # D3 or D1 in the direction and value registers
    other = 1 if reset else 2   # keep the other pair routed throughout
    deadline = time.monotonic() + 30
    start = transition = None
    dropped_at = None
    while True:
        if request.done():
            _accepted(request, action)
        pairs, outputs, levels = _snapshot(stream)
        if no_response and not bootcheck.qmp(stream, 'qom-get', path=GPIO, property='gpioAB1'):
            raise RuntimeError('Unexpected loss of power-good during ForceOff timeout test')
        now = time.monotonic()
        if pairs not in (3, other) or outputs not in (0, target):
            raise RuntimeError(f'Wrong pair or output during {action}: {pairs=}, {outputs=}')
        if pairs == other and outputs == target and not levels & target:
            if start is None:
                start = now
                transition = None
                deadline = now + (11 if force else 2)
            elif transition is not None:
                raise RuntimeError(f'Interrupted pulse during {action}')
            if force and not no_response and dropped_at is None and now - start >= 6.1:
                # The host responds only after a sustained power-button hold.
                _inject(stream, 'gpioAB1', False)
                dropped_at = now
        elif pairs == 3 and not outputs and start is not None:
            duration = (transition or now) - start
            # Allow for guest scheduling and non-atomic sampling, but a
            # force-off that ignores AB1 until its 10 s timeout must fail.
            if no_response:
                valid = 9.5 <= duration <= 11
            elif force:
                valid = (dropped_at is not None and 6 <= duration <= 10.5
                         and now - dropped_at <= 2)
            else:
                valid = 0.75 <= duration <= 1.75
            if not valid:
                raise RuntimeError(f'Unexpected {action} pulse length {duration:.3f}s')
            if not levels & target:
                raise RuntimeError(f'{action} did not drive high before input release')
            if no_response:
                # x86-power-control reconciles a failed attempt after 12 s.
                # Keep monitoring the released pair through the next poll.
                while time.monotonic() < start + 12.5:
                    _idle(stream)
                    time.sleep(0.05)
            return round(duration, 3)
        elif pairs != 3 or outputs or start is not None:
            # QMP register reads can straddle the direction/mux handoff.
            transition = transition or now
            if now - transition > 0.25:
                raise RuntimeError(f'Incomplete {action} handoff, {pairs=}, {outputs=}, {levels=}')
        elif transition is not None:
            raise RuntimeError(f'{action} restored without an observed pulse')
        if now >= deadline:
            raise RuntimeError(f'Missing or stuck active-low {action} pulse')
        time.sleep(0.02)


def _post(pool, client, action):
    return pool.submit(client.request, fullpower.RESET, json.dumps({'ResetType': action}).encode())


def _blocked(pool, client, stream, held, action='On'):
    request = _post(pool, client, action)
    deadline = time.monotonic() + 30
    until = None
    while True:
        _idle(stream, held=held)
        if request.done():
            status, _ = request.result()
            if status != 409:
                raise RuntimeError(f'Expected a panel conflict, got HTTP {status}')
            until = until or time.monotonic() + 2
            if time.monotonic() >= until:
                return status
        elif time.monotonic() >= deadline:
            raise RuntimeError('Guarded power request timed out')
        time.sleep(0.02)


def _held_button(pool, client, stream):
    # Require an explicit conflict and independently check line ownership.
    _inject(stream, 'gpioD0', False)
    try:
        _idle(stream, held=True)
        status = _blocked(pool, client, stream, held=True)
    finally:
        _inject(stream, 'gpioD0', True)
    _wait_state(client, 'Off', initial=True)
    _idle(stream)
    return status


def interlock(client, work, stream):
    """QEMU has no PWM readback. A hardware-profile start must be refused."""
    current = (work / 'serial.log').read_bytes().rsplit(b'U-Boot 20', 1)[-1]
    if (b'EPYCD8_THERMAL power=0 pwm=0 ready=0 cpu_mC=-1 missing_tach=0 stalled=0 faults=0x2'
            not in current or b'EPYCD8_THERMAL power=0 pwm=0 ready=1' in current):
        raise RuntimeError('Missing healthy supervisor reporting unavailable QEMU PWM')
    _wait_state(client, 'Off', initial=True)
    _idle(stream)
    with ThreadPoolExecutor(max_workers=1) as pool:
        status = _blocked(pool, client, stream, held=False)
    _idle(stream)
    _wait_state(client, 'Off', initial=True)
    # Emulate an independent physical start without changing the BMC.
    # Once the spin-up grace period expires, missing sensors must inhibit
    # a cycle without taking down a running host. Check the signal pins
    # as well as the response and then exercise graceful shutdown.
    _inject(stream, 'gpioAB1', True)
    _wait_state(client, 'On')
    deadline = time.monotonic() + 45
    while True:
        _idle(stream)
        current = (work / 'serial.log').read_bytes().rsplit(b'U-Boot 20', 1)[-1]
        samples = re.findall(rb'EPYCD8_THERMAL power=1 pwm=0 ready=0 cpu_mC=-1 '
                             rb'missing_tach=(\w+) stalled=(\w+) faults=(\w+)', current)
        if samples:
            missing, stalled, alarms = (int(value, 0) for value in samples[-1])
            if missing | stalled == 15 and alarms == (6 | (8 if missing else 0) |
                                                       (16 if stalled else 0)):
                break
        if time.monotonic() >= deadline:
            raise RuntimeError('No supervisor report for missing tach and CPU feedback')
        time.sleep(0.1)
    if b'EPYCD8_THERMAL sustained CPU overtemperature' in current:
        raise RuntimeError('Spurious automatic shutdown on missing telemetry')
    with ThreadPoolExecutor(max_workers=1) as pool:
        cycle = _blocked(pool, client, stream, held=False, action='PowerCycle')
        _wait_state(client, 'On', initial=True)
        action = 'GracefulShutdown'
        request = _post(pool, client, action)
        duration = _pulse(stream, request, action)
        _inject(stream, 'gpioAB1', False)
        _accepted(request, action)
    _wait_state(client, 'Off')
    _idle(stream)
    return {'cooling_interlock_http': status, 'cycle_with_missing_feedback_http': cycle,
            'missing_sensor_shutdown': False, 'thermal_faults': hex(alarms),
            'graceful_shutdown_seconds': duration, 'host_state': 'Off', 'pass_through': True}


def exercise(client, work, stream):
    """Observe both handoffs and finish with the emulated host powered down."""
    console = work / 'serial.log'
    baseline = fullpower._serial(console)
    boot = baseline.rsplit(b'U-Boot 20', 1)[-1]
    if (b'U-Boot 20' not in baseline or not re.search(PANEL + rb'\r*\n', boot)
            or not re.search(fullpower.LAB + rb'\r*\n', boot)
            or fullpower.READY in boot):
        raise RuntimeError('Missing current EPYCD8 panel lab or unexpected gpio-sim host')
    _idle(stream)
    states = [_wait_state(client, 'Off', initial=True)]
    pulses = []
    # Keep the QMP stream on this thread. The HTTP call may block until
    # after the low pulse has ended, especially on a slow emulated CPU.
    with ThreadPoolExecutor(max_workers=1) as pool:
        for action, state in ACTIONS:
            fullpower._check_boot(fullpower._serial(console), baseline, action)
            _idle(stream)
            request = _post(pool, client, action)
            no_response = action == 'ForceOff' and state == 'On'
            duration = _pulse(stream, request, action, no_response)
            if action in ('On', 'GracefulShutdown'):
                _inject(stream, 'gpioAB1', state == 'On')
            _accepted(request, action)
            states.append(_wait_state(client, state))
            _idle(stream)
            pulses.append({'action': action, 'output': 'D3' if action == 'ForceRestart' else 'D1',
                           'observed_low_seconds': duration, 'host_unresponsive': no_response})
        held_status = _held_button(pool, client, stream)
    fullpower._check_boot(fullpower._serial(console), baseline, 'panel test')
    return {'backend': 'QEMU AST2500 panel', 'actions': [a for a, _ in ACTIONS],
            'power_states': states, 'pulses': pulses, 'pass_through_restored': True,
            'held_button_no_pulse': True, 'held_button_http_status': held_status,
            'power_good_source': 'QEMU gpioAB1', 'physical_hardware_tested': False}
