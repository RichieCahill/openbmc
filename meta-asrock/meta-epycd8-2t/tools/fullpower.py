"""Verify Redfish host power actions against the EPYCD8 QEMU gpio-sim bank."""
import http.client
import json
import re
import time

import bootcheck


SYSTEM = '/redfish/v1/Systems/system'
RESET = SYSTEM + '/Actions/ComputerSystem.Reset'
LAB = b'EPYCD8_OPENBMC_LAB'
READY = b'EPYCD8_SIM_HOST ready'
EVENT = re.compile(rb'EPYCD8_SIM_(POWER on|POWER off|RESET|POST_COMPLETE)\r*\n')
ACTIONS = (
    ('On', 'On', [b'POWER on', b'POST_COMPLETE']),
    ('ForceRestart', 'On', [b'RESET', b'POST_COMPLETE']),
    ('ForceOff', 'Off', [b'POWER off']),
)


def _serial(console):
    log = console.read_bytes()
    for fault in bootcheck.FAILURES:
        if fault in log:
            raise RuntimeError(f'Guest reported {fault.decode()}')
    return log


def _check_boot(log, prefix, action):
    new = log[len(prefix):]
    if not log.startswith(prefix) or READY in new or LAB in new or b'U-Boot 20' in new:
        raise RuntimeError(f'QEMU or simulated host restarted during {action}')


def _exercise(client, console):
    # redfishcheck.Client pins the VM certificate and connects to loopback.
    # Require both the lab and the gpio-sim fixture on this boot before any
    # requests. Their services can start in either order.
    deadline = time.monotonic() + 45
    while True:
        log = _serial(console)
        current = log.rsplit(b'U-Boot 20', 1)[-1]
        if re.search(LAB + rb'\r*\n', current) and re.search(READY + rb'\r*\n', current):
            break
        if time.monotonic() >= deadline:
            raise RuntimeError('Missing EPYCD8 QEMU lab or simulated host ready marker')
        time.sleep(1)

    # Bmcweb may answer before x86-power-control has acquired its bus name.
    baseline = log
    deadline = time.monotonic() + 45
    while True:
        initial = client.get(SYSTEM).get('PowerState')
        if initial == 'Off':
            break
        if initial is not None or time.monotonic() >= deadline:
            raise RuntimeError(f'Expected a newly booted simulated host in Off, got {initial}')
        time.sleep(1)
    states = [initial]
    for action, state, expected in ACTIONS:
        before = _serial(console)
        _check_boot(before, baseline, action)
        status, response = client.request(RESET, json.dumps({'ResetType': action}).encode())
        if status not in (200, 202, 204) or 'error' in response:
            raise RuntimeError(f'Simulated {action} rejected by Redfish (HTTP {status})')

        # A success response only confirms the request. Demand new, ordered
        # GPIO feedback and the corresponding host state. Reset normally
        # returns to On before a GET can observe any intermediate state.
        deadline = time.monotonic() + 60
        while True:
            observed = client.get(SYSTEM).get('PowerState')
            log = _serial(console)
            new = log[len(before):]
            _check_boot(log, before, action)
            events = EVENT.findall(new)
            if events != expected[:len(events)]:
                raise RuntimeError(f'Unexpected simulated events for {action}: {events}')
            if observed == state and events == expected:
                states.append(observed)
                break
            if time.monotonic() >= deadline:
                raise RuntimeError(f'No confirmation for {action}: state {observed}, events {events}')
            time.sleep(1)

    return {'backend': 'QEMU gpio-sim', 'actions': [item[0] for item in ACTIONS],
            'power_states': states, 'physical_hardware_tested': False}


def exercise_power(client, work):
    """Run only within redfishcheck's private VM and leave its simulated host off."""
    try:
        return _exercise(client, work / 'serial.log')
    except (OSError, ValueError, http.client.HTTPException) as exc:
        raise RuntimeError(f'Could not verify simulated host power: {exc}') from exc
