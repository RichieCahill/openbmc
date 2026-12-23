"""Authenticated IPMI, private credentials and boot checks for the board VM."""
from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import select
import socket
import string
import subprocess
import threading
import time

import boardprovision
import bootmemory
import coolingcheck
import ethernet
import fullcheck
import kcscheck
import labidentity
import sizecheck


ACCOUNT = 'boardipmi'
ACCOUNTS = '/redfish/v1/AccountService/Accounts'


def isolate():
    """Put the disposable VM and both clients on a loopback-only network."""
    # libslirp's restricted mode discards UDP replies even for a hostfwd.
    # A new network namespace lets LANplus work without giving the guest
    # access to the host's other services or to any external networks.
    uid, gid = os.getuid(), os.getgid()
    if not hasattr(os, 'unshare'):
        raise RuntimeError('Board lab needs Linux and Python 3.12 or newer')
    os.unshare(os.CLONE_NEWUSER | os.CLONE_NEWNET)
    Path('/proc/self/setgroups').write_text('deny')
    Path('/proc/self/uid_map').write_text(f'0 {uid} 1\n')
    Path('/proc/self/gid_map').write_text(f'0 {gid} 1\n')
    subprocess.run(['ip', 'link', 'set', 'lo', 'up'], check=True)
    require_loopback()


def require_loopback():
    if [name for _, name in socket.if_nameindex()] != ['lo']:
        raise RuntimeError('Board lab requires a private loopback-only network')


def browser_listener():
    """Bind only the optional HTTPS listener before entering the namespace."""
    listener = socket.socket()
    listener.bind(('127.0.0.1', 0))
    return listener


def _relay(browser, port):
    # TLS terminates only in the guest. Do not parse requests or credentials.
    with browser:
        try:
            with socket.create_connection(('127.0.0.1', port), timeout=30) as vm:
                while True:
                    ready, _, _ = select.select([browser, vm], [], [], 60)
                    if not ready:
                        return
                    for source in ready:
                        data = source.recv(65536)
                        if not data:
                            return
                        (vm if source is browser else browser).sendall(data)
        except OSError:
            return


@contextmanager
def forward_browser(listener, port):
    """Only --serve forwards the checked VM's HTTPS port to host loopback."""
    require_loopback()
    listener.listen()
    listener.settimeout(0.25)
    stop = threading.Event()

    def accept():
        while not stop.is_set():
            try:
                browser, _ = listener.accept()
            except TimeoutError:
                continue
            threading.Thread(target=_relay, args=(browser, port), daemon=True).start()

    worker = threading.Thread(target=accept, daemon=True)
    worker.start()
    try:
        yield listener.getsockname()[1]
    finally:
        stop.set()
        worker.join()


def prepare(archive, key, work, expected, hardware=False, eeprom='valid'):
    """Boot an exact copy of the offline-provisioned image. No test-only edits."""
    directory = work / 'private'
    if hardware:
        result = boardprovision.create(archive, key, directory, hardware=True)
    else:
        result = boardprovision.create(archive, key, directory)
    if result['source_sha256'] != hashlib.sha256(expected).hexdigest():
        raise ValueError('Unexpected board image source')
    source = directory / (boardprovision.HARDWARE_IMAGE if hardware else boardprovision.IMAGE)
    if hashlib.sha256(source.read_bytes()).hexdigest() != result['sha256']:
        raise ValueError('Provisioned image changed before test')
    password = labidentity.load(directory / boardprovision.LOGIN, result['sha256'])
    source.rename(work / 'flash')
    (directory / boardprovision.CERT).rename(work / 'cert.pem')
    # The EEPROM is independent of the per-image fallback in the real overlay.
    mac = ethernet.provision(work, None, eeprom)
    return password, mac if eeprom == 'valid' else result['fallback_mac']


def ipmi_password():
    # IPMI 2.0 permits 20 octets. Keep this distinct from the HTTPS admin.
    classes = (string.ascii_uppercase, string.ascii_lowercase, string.digits, '_-!%+')
    alphabet = ''.join(classes)
    while True:
        password = ''.join(secrets.choice(alphabet) for _ in range(20))
        if all(set(password) & set(group) for group in classes):
            return password


def create_account(client, password):
    """Let the normal User Manager and PAM hooks enroll an IPMI-only operator."""
    data = {'UserName': ACCOUNT, 'Password': password, 'RoleId': 'Operator',
            'Enabled': True, 'AccountTypes': ['IPMI']}
    status, _ = client.request(ACCOUNTS, json.dumps(data).encode())
    if status != 201:
        raise RuntimeError(f'IPMI account creation returned HTTP {status}')


def command(port, password, *args):
    """No remote host parameter, password in argv, environment or on disk."""
    if type(port) is not int or not 1024 <= port <= 65535:
        raise ValueError('Expected a private high UDP port')
    read_fd, write_fd = os.pipe()
    try:
        with os.fdopen(write_fd, 'wb') as pipe:
            pipe.write(password.encode('ascii') + b'\n')
        call = ['ipmitool', '-I', 'lanplus', '-C', '17', '-L', 'OPERATOR',
                '-H', '127.0.0.1', '-p', str(port), '-U', ACCOUNT,
                '-f', f'/proc/self/fd/{read_fd}', '-N', '4', '-R', '2', *args]
        result = subprocess.run(call, pass_fds=(read_fd,), stdin=subprocess.DEVNULL,
                                capture_output=True, text=True, timeout=55)
    finally:
        os.close(read_fd)
    if result.returncode:
        raise RuntimeError(f'IPMI {" ".join(args)} failed (exit {result.returncode})')
    return result.stdout


def check_repository(port, password, hardware=False):
    # Get SDR Repository Info must be the first sensor request. Two locator
    # records exist even if the dynamic provider hasn't loaded any sensors.
    info = command(port, password, 'sdr', 'info')
    count = re.search(r'^Record Count\s*:\s*(\d+)\s*$', info, re.M)
    expected = {*fullcheck.RAILS, 'QEMU_TMP105', *(f'PWM{i}' for i in range(4))}
    if hardware:
        expected.remove('QEMU_TMP105')
    expected.update(fan + suffix for fan in fullcheck.FANS for suffix in ('', '_2'))
    if not count or int(count[1]) < len(expected) + 2:
        raise RuntimeError('IPMI did not enumerate sensors on the first SDR query')
    records = command(port, password, 'sdr', 'elist', 'full')
    names = {line.split('|', 1)[0].strip() for line in records.splitlines() if '|' in line}
    if not expected <= names:
        raise RuntimeError(f'Missing IPMI sensor names: {sorted(expected - names)}')
    if hardware:
        if 'QEMU_TMP105' in names:
            raise RuntimeError('Simulated TMP105 in hardware IPMI records')
        return int(count[1])
    if not re.search(r'^QEMU_TMP105\s*\|[^|]+\|\s*ok\s*\|[^|]+\|\s*0 degrees C\s*$', records, re.M):
        raise RuntimeError('No live IPMI reading from the virtual TMP105')
    return int(count[1])


def verify(client, work, stream, kcs, port, password, first, hardware=False):
    deadline = time.monotonic() + 45
    while not hardware and time.monotonic() < deadline:
        log = (work / 'serial.log').read_bytes()
        if b'EPYCD8_KCS3_READY' in log.rsplit(b'U-Boot 20', 1)[-1]:
            break
        time.sleep(1)
    log = (work / 'serial.log').read_bytes()
    memory = bootmemory.verify(log, hardware)
    memory.update(bootmemory.verify_controller(stream))
    memory.update(bootmemory.verify_uboot((work / 'flash').read_bytes()[
        :sizecheck.layout()['partitions']['u-boot']['capacity_bytes']]))
    cooling = coolingcheck.verify(work, stream)
    current = log.rsplit(b'U-Boot 20', 1)[-1]
    if (b'Initialised channel 3 at 0xca2' not in current or
            (not hardware and b'EPYCD8_KCS3_READY' not in current)):
        raise RuntimeError('No live host IPMI daemon and KCS3 bridge for this boot')
    transaction = kcscheck.verify(stream, kcs)
    if first:
        create_account(client, password)
    account = client.get(f'{ACCOUNTS}/{ACCOUNT}')
    if (account.get('AccountTypes') != ['IPMI'] or account.get('RoleId') != 'Operator'
            or account.get('Enabled') is not True):
        raise RuntimeError('Unexpected IPMI operator permissions')
    # The channel sync from User Manager is asynchronous. Do not loop on
    # password failures or send any power request from the IPMI test.
    if first:
        time.sleep(3)
    info = command(port, password, 'mc', 'info')
    if not re.search(r'^IPMI Version\s*:\s*2\.0\s*$', info, re.M):
        raise RuntimeError('Missing IPMI 2.0 Get Device ID response')
    count = check_repository(port, password, hardware)
    status = command(port, password, 'chassis', 'power', 'status')
    if status.strip() != 'Chassis Power is off':
        raise RuntimeError('IPMI power status differs from the emulated host')
    return {'memory': memory, 'cooling': cooling, 'kcs3_bridge_ready': True,
            'kcs_transaction': transaction, 'physical_kcs_tested': False, 'ipmi_transport': 'lanplus',
            'ipmi_cipher': 17, 'ipmi_role': 'Operator', 'ipmi_get_device_id': True,
            'ipmi_sdr_records': count, 'ipmi_power_state': 'Off',
            'ipmi_account_preserved': not first}
