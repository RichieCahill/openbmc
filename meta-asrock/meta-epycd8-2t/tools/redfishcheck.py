#!/usr/bin/env python3
"""Exercise HTTPS management and a signed upgrade on a disposable AST2500 VM."""
import argparse
import base64
from contextlib import ExitStack
import hashlib
import http.client
import io
import json
from pathlib import Path
import re
import secrets
import shlex
import socket
import ssl
import subprocess
import tarfile
import tempfile
import time

import boardcheck
import boardprovision
import bootcheck
import ethernet
import ethernet_static
import fullcheck
import labidentity
import panelcheck
import sizecheck
import updatecheck


HOST = '127.0.0.1'
MANAGER = '/redfish/v1/Managers/bmc'
UPDATE = '/redfish/v1/UpdateService'
TAR = 'obmc-phosphor-image-epycd8-2t.static.mtd.tar'


def provision(deploy, work, password, eeprom=None, static_ip=False):
    """Keep credentials out of the read-only image, command line and log."""
    report = bootcheck.check_deploy(deploy)
    if report['partitions']['rwfs']['size_bytes']:
        raise ValueError('Expected a blank writable partition')
    cow = work / 'root/cow/etc'
    https = cow / 'ssl/certs/https'
    https.mkdir(parents=True)
    # Host umask may be 077. Non-root daemons must still traverse /etc.
    for directory in (work / 'root', work / 'root/cow', cow, cow / 'ssl', https.parent, https):
        directory.chmod(0o755)
    password_hash = subprocess.check_output(
        ['openssl', 'passwd', '-6', '-stdin'], input=password.encode() + b'\n').strip()
    shadow = subprocess.check_output(
        ['unsquashfs', '-cat', deploy / 'image-rofs', 'etc/shadow'])
    locked = set()
    lines = []
    for entry in shadow.splitlines():
        fields = entry.split(b':')
        if fields[0] in (b'root', b'labadmin'):
            if not fields[1].startswith((b'!', b'*')):
                raise ValueError('Unexpected unlocked account in image')
            locked.add(fields[0])
            if fields[0] == b'labadmin':
                fields[1:3] = [password_hash, b'19400']
        lines.append(b':'.join(fields))
    if locked != {b'root', b'labadmin'}:
        raise ValueError('Expected a network lab image with locked accounts')
    (cow / 'shadow').write_bytes(b'\n'.join(lines) + b'\n')
    (cow / 'shadow').chmod(0o600)
    mac = ethernet.provision(work, cow, eeprom)
    if static_ip:
        ethernet_static.configure(cow)
    cert = work / 'cert.pem'
    server = https / 'server.pem'
    subprocess.run(['openssl', 'req', '-x509', '-newkey', 'ec',
                    '-pkeyopt', 'ec_paramgen_curve:prime256v1', '-nodes',
                    '-days', '2', '-subj', '/CN=localhost',
                    '-addext', f'subjectAltName=IP:{HOST}', '-keyout', server,
                    '-out', cert], check=True, stderr=subprocess.PIPE)
    with server.open('ab') as stream:
        stream.write(cert.read_bytes())
    server.chmod(0o600)
    # NOR needs in-band cleanmarkers for JFFS2 summary scans on remount.
    subprocess.run(['mkfs.jffs2', '-r', 'root', '-o', 'overlay', '-l', '-e', '0x10000',
                    '-s', '0x1000', '-f', '-U'], check=True, cwd=work)
    overlay = (work / 'overlay').read_bytes()
    rwfs = sizecheck.layout()['partitions']['rwfs']
    if len(overlay) > rwfs['capacity_bytes']:
        raise ValueError('Provisioning overlay exceeds rwfs')
    raw = (deploy / 'image-bmc').read_bytes()
    if hashlib.sha256(raw).hexdigest() != report['image']['sha256']:
        raise ValueError('Image changed after verification')
    (work / 'flash').write_bytes(raw)
    with (work / 'flash').open('r+b') as flash:
        flash.seek(rwfs['offset_bytes'])
        flash.write(overlay)
    return mac


def start(work, port, qmp_fd=None, ipmi_port=None, kcs_fd=None):
    forwards = f'hostfwd=tcp:{HOST}:{port}-:443'
    restriction = 'on'
    if ipmi_port is not None:
        boardcheck.require_loopback()
        restriction = 'off'
        forwards += f',hostfwd=udp:{HOST}:{ipmi_port}-:623'
    monitor = [] if qmp_fd is None else [
        '-S', '-chardev', f'socket,id=panel,fd={qmp_fd}',
        '-mon', 'chardev=panel,mode=control']
    if kcs_fd is not None:
        monitor.extend(['-chardev', f'socket,id=kcs,fd={kcs_fd}',
                        '-qtest', 'chardev:kcs', '-qtest-log', '/dev/null'])
    return subprocess.Popen([
        'qemu-system-arm', '-M', 'ast2500-evb,fmc-model=mx25l25635e',
        '-m', '256M', '-accel', 'tcg', '-display', 'none', '-no-user-config',
        '-monitor', 'none', '-serial', 'file:serial.log',
        *monitor, *ethernet.qemu_args(work),
        '-nic', f'user,restrict={restriction},ipv6=off,{forwards}',
        '-drive', 'file=flash,format=raw,if=mtd'], cwd=work,
        pass_fds=tuple(fd for fd in (qmp_fd, kcs_fd) if fd is not None))


class Client:
    """Only connect to our VM. Never follow redirects or use a proxy."""

    def __init__(self, work, port, password, username='labadmin'):
        self.username = username
        self.port = port
        self.context = ssl.create_default_context(cafile=str(work / 'cert.pem'))
        self.auth = 'Basic ' + base64.b64encode(f'{username}:{password}'.encode()).decode()

    def request(self, path, body=None, content_type='application/json', auth=True):
        headers = {'Accept': 'application/json'}
        if auth:
            headers['Authorization'] = self.auth
        if body is not None:
            headers['Content-Type'] = content_type
        conn = http.client.HTTPSConnection(HOST, self.port, context=self.context,
                                           timeout=180 if body else 12)
        try:
            conn.request('POST' if body is not None else 'GET', path, body, headers)
            response = conn.getresponse()
            data = response.read()
            return response.status, json.loads(data) if data else {}
        finally:
            conn.close()

    def get(self, path):
        status, data = self.request(path)
        if status != 200:
            raise RuntimeError(f'GET {path} returned HTTP {status}')
        return data

    def upload(self, service, archive):
        path = service['MultipartHttpPushUri']
        if path != UPDATE + '/update-multipart':
            raise ValueError('Unexpected Redfish upload path')
        boundary = secrets.token_hex(20)
        params = {'Targets': [MANAGER], '@Redfish.OperationApplyTime': 'OnReset'}
        body = (f'--{boundary}\r\nContent-Disposition: form-data; name="UpdateParameters"\r\n'
                f'Content-Type: application/json\r\n\r\n{json.dumps(params)}\r\n'
                f'--{boundary}\r\nContent-Disposition: form-data; name="UpdateFile"; '
                f'filename="{TAR}"\r\nContent-Type: application/octet-stream\r\n\r\n').encode()
        body += archive + f'\r\n--{boundary}--\r\n'.encode()
        if len(body) > min(service['MaxImageSizeBytes'], updatecheck.MAX_BYTES):
            raise ValueError('Multipart body exceeds the transfer limit')
        return self.request(path, body, f'multipart/form-data; boundary={boundary}')


def wait_boot(vm, work, client, version, reboot=False, hardware=False, *,
              expect_blocked_flash=False):
    deadline = time.monotonic() + 360
    console = work / 'serial.log'
    while time.monotonic() < deadline:
        if vm.poll() is not None:
            raise RuntimeError('QEMU exited before Redfish was ready')
        log = console.read_bytes() if console.exists() else b''
        if expect_blocked_flash:
            if (not hardware or not reboot or log.count(b'Flash update failed') != 1 or
                    log.count(b'EPYCD8_UPDATE host not off or panel busy') != 1):
                raise RuntimeError('Missing expected shutdown interlock rejection')
        elif b'Flash update failed' in log:
            raise RuntimeError('Guest reported Flash update failed')
        for failure in (*bootcheck.FAILURES, b'kernel BUG'):
            if failure in log:
                raise RuntimeError(f'Guest reported {failure.decode()}')
        if hardware:
            current = log.rsplit(b'U-Boot 20', 1)[-1]
            ready = (log.count(b'U-Boot 20') >= (2 if reboot else 1) and
                     b'EPYCD8_THERMAL supervising' in current and panelcheck.PANEL in current)
        else:
            ready = log.count(b'EPYCD8_OPENBMC_LAB') >= (2 if reboot else 1)
        if ready:
            try:
                status, manager = client.request(MANAGER)
            except ssl.SSLCertVerificationError:
                raise
            except (OSError, http.client.HTTPException):
                status = 0
            if status in (401, 403):
                raise RuntimeError('Redfish rejected the provisioned administrator')
            if status == 200 and manager.get('FirmwareVersion'):
                if manager['FirmwareVersion'] != version:
                    raise RuntimeError(f'Unexpected running version {manager["FirmwareVersion"]}')
                return log
        time.sleep(2)
    raise TimeoutError(f'No authenticated Redfish response from {version}')


def inspect_manager(client, version, mac, static_ip=False):
    if client.request(UPDATE, auth=False)[0] != 401:
        raise RuntimeError('Expected HTTP 401 for an anonymous management request')
    nic = client.get(MANAGER + '/EthernetInterfaces/eth0')
    if nic.get('MACAddress', '').lower() != mac:
        raise RuntimeError('Unexpected management MAC address')
    if static_ip:
        ethernet_static.check(nic)
    elif nic.get('LinkStatus') != 'LinkUp' or not any(
            addr.get('AddressOrigin') == 'DHCP' and addr.get('Address')
            for addr in nic['IPv4Addresses']):
        raise RuntimeError('Missing Ethernet link or DHCP lease')
    service = client.get(UPDATE)
    if service.get('ServiceEnabled') is not True:
        raise RuntimeError('Update service disabled')
    inventory = client.get(service['FirmwareInventory']['@odata.id'])
    for member in inventory['Members']:
        entry = client.get(member['@odata.id'])
        if entry.get('Version') == version and entry.get('Updateable') is True:
            return service
    raise RuntimeError('Running firmware missing from updateable inventory')


def check_task(client, response, reject):
    status, task = response
    if status != 202 or not task.get('@odata.id', '').startswith('/redfish/v1/TaskService/Tasks/'):
        raise RuntimeError(f'Expected an asynchronous task, received HTTP {status}')
    path = task['@odata.id']
    deadline = time.monotonic() + 180
    while time.monotonic() < deadline:
        # A busy emulated CPU may be checking the upload. Retry only the
        # read of this exact task, never an upload or a reset.
        try:
            task = client.get(path)
        except TimeoutError:
            time.sleep(2)
            continue
        state = task['TaskState']
        if state not in ('New', 'Pending', 'Running', 'Starting'):
            if reject and state == 'Exception' and any(
                    m['MessageId'].endswith('.TaskAborted') for m in task.get('Messages', [])):
                return
            if not reject and state == 'Completed' and task.get('TaskStatus') == 'OK':
                return
            raise RuntimeError(f'Unexpected update outcome {state} ({task.get("TaskStatus")})')
        time.sleep(2)
    raise TimeoutError('Firmware task did not finish')


def read_bundle(path, key, profile):
    report = updatecheck.check(path, key, profile)
    raw = path.read_bytes()
    if hashlib.sha256(raw).hexdigest() != report['sha256']:
        raise ValueError('Update changed after verification')
    return report['version'], raw


def expected_actions(raw, archive):
    parts = sizecheck.layout()['partitions']
    actions = {}
    with tarfile.open(fileobj=io.BytesIO(archive), mode='r:') as tar:
        for part in ('u-boot', 'kernel', 'rofs'):
            offset = parts[part]['offset_bytes']
            expected = tar.extractfile('image-' + part).read()
            match = raw[offset:offset + len(expected)] == expected
            actions[part] = 'unchanged' if match else 'programmed'
    return actions


def compare_partitions(raw, archive):
    for part, action in expected_actions(raw, archive).items():
        if action != 'unchanged':
            raise ValueError(f'{part} differs from the signed update')


def check_actions(log, actions):
    found = re.findall(rb'EPYCD8_UPDATE (unchanged|programmed) ([\w-]+)', log)
    if sorted(found) != sorted((v.encode(), k.encode()) for k, v in actions.items()):
        raise RuntimeError('Shutdown partition actions do not match the signed payloads')


def exercise(client, work, vm, version, service, target, reject, profile_test, mac,
             eeprom=None, static_ip=False, panel_stream=None, hardware=False):
    new_version, archive = target
    before = (work / 'flash').read_bytes()
    rollback = hardware and updatecheck.release(new_version) <= updatecheck.release(version)
    rejecting = reject or profile_test or rollback
    if new_version == version and not hardware:
        raise ValueError('Choose a distinct target firmware version')
    if reject:
        with tarfile.open(fileobj=io.BytesIO(archive), mode='r:') as tar:
            offset = tar.getmember('image-rofs.sig').offset_data
        damaged = bytearray(archive)
        damaged[offset] ^= 1
        archive = bytes(damaged)
    check_task(client, client.upload(service, archive), rejecting)
    status, _ = client.request(MANAGER + '/Actions/Manager.Reset',
                               b'{"ResetType":"GracefulRestart"}')
    if status not in (200, 202, 204):
        raise RuntimeError(f'BMC restart returned HTTP {status}')
    expected = version if rejecting else new_version
    if panel_stream is not None:
        panelcheck.reseed(vm, work, panel_stream)
    log = wait_boot(vm, work, client, expected, reboot=True, hardware=hardware)
    ethernet.verify(log, eeprom, mac)
    inspect_manager(client, expected, mac, static_ip)
    after = (work / 'flash').read_bytes()
    if rejecting:
        if any(marker in log for marker in (b'Pinging watchdog with args', b'Flash update completed.',
                                            b'EPYCD8_UPDATE')):
            raise RuntimeError('Update attempted after rejection')
        end = sizecheck.layout()['partitions']['rwfs']['offset_bytes']
        if before[:end] != after[:end]:
            raise RuntimeError('Flash outside rwfs changed after rejection')
        reason = ('invalid signature' if reject else 'wrong profile' if profile_test else
                  'same release' if new_version == version else 'downgrade')
        return {'after_reboot': expected, 'unchanged_outside_rwfs': True,
                'update': reason + ' rejected'}
    if b'Flash update completed.' not in log:
        raise RuntimeError('Missing shutdown flash confirmation')
    actions = expected_actions(before, archive)
    check_actions(log, actions)
    compare_partitions(after, archive)
    return {'after_reboot': expected, 'partitions': actions, 'update': 'signed update applied'}


def serve(work, port, password, full=False, username='labadmin'):
    # The temporary directory is owner-only. Never print a reusable credential.
    config = work / 'curl.conf'
    config.write_text(f'user = "{username}:{password}"\n')
    config.chmod(0o600)
    if full:
        print(f'Open https://{HOST}:{port}/ and sign in as {username}.')
        print(f'The temporary password is in {config} and the certificate is {work / "cert.pem"}.')
        fingerprint = hashlib.sha256(ssl.PEM_cert_to_DER_cert((work / 'cert.pem').read_text())).hexdigest()
        print(f'VM certificate SHA-256 {fingerprint}')
    print('Temporary VM ready. Try this in another terminal, then press Ctrl-C here to stop.')
    print(shlex.join(['curl', '--noproxy', '*', '--cacert', str(work / 'cert.pem'),
                      '--config', str(config), f'https://{HOST}:{port}{MANAGER}']), flush=True)


def run(deploy, key, update=None, reject=False, interactive=False, full=False,
        profile_test=False, save_login=None, login=None, *, eeprom=None, static_ip=False,
        panel=False, board=False, hardware=False):
    if hardware:
        if login or save_login or static_ip or profile_test or interactive:
            raise ValueError('The hardware test uses a disposable VM with a fresh private identity')
        board, panel, eeprom = True, True, eeprom or 'valid'
    elif board:
        if login or save_login or static_ip or eeprom not in (None, 'valid'):
            raise ValueError('The board profile requires fresh provisioning and a valid EEPROM')
        panel, eeprom = True, 'valid'
    full = full or panel
    profile = 'board' if board else 'panel' if panel else ('full' if full else 'network')
    if hardware:
        profile = 'hardware'
    version, original = read_bundle(deploy / TAR, key, profile)
    other = 'network' if full else 'full'
    target = read_bundle(update, key, other if profile_test else profile) if update else None
    binding = hashlib.sha256(original).hexdigest()
    with tempfile.TemporaryDirectory(prefix='epycd8-redfish-') as folder, ExitStack() as stack:
        work = Path(folder)
        ipmi_port = None
        browser = None
        username = 'labadmin'
        if board:
            if interactive:
                browser = stack.enter_context(boardcheck.browser_listener())
            boardcheck.isolate()
            username = boardprovision.ADMIN
            password, mac = boardcheck.prepare(deploy / TAR, key, work, original, hardware, eeprom)
            ipmi_password = boardcheck.ipmi_password()
            with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as datagram:
                datagram.bind((HOST, 0))
                ipmi_port = datagram.getsockname()[1]
        else:
            password = labidentity.load(login, binding) if login else secrets.token_urlsafe(18)
            mac = provision(deploy, work, password, eeprom, static_ip)
        compare_partitions((work / 'flash').read_bytes(), original)
        if full:
            # Inspect the verified archives, even if deploy contains stale symlinks.
            bundles = [original]
            if target and not profile_test:
                bundles.append(target[1])
            for bundle in bundles:
                with tarfile.open(fileobj=io.BytesIO(bundle), mode='r:') as tar:
                    rofs = work / 'signed-rofs'
                    rofs.write_bytes(tar.extractfile('image-rofs').read())
                    fullcheck.check_units(rofs, board, hardware)
                    rofs.unlink()
        with socket.socket() as listener:
            listener.bind((HOST, 0))
            port = listener.getsockname()[1]
        client = Client(work, port, password, username)
        stream = kcs = kcs_port = None
        if board:
            host, kcs_port = socket.socketpair()
            stack.enter_context(host)
            stack.enter_context(kcs_port)
            host.settimeout(5)
            kcs = stack.enter_context(host.makefile('rwb', buffering=0))
        if panel:
            ctl, guest = socket.socketpair()
            stack.enter_context(ctl)
            ctl.settimeout(10)
            stream = stack.enter_context(ctl.makefile('rwb', buffering=0))
            with guest:
                vm = start(work, port, guest.fileno(), ipmi_port,
                           kcs_port.fileno() if board else None)
                if board:
                    kcs_port.close()
        else:
            vm = start(work, port)
        try:
            if panel:
                json.loads(stream.readline())['QMP']
                bootcheck.qmp(stream, 'qmp_capabilities')
                panelcheck.inputs(stream)
                bootcheck.qmp(stream, 'cont')
            log = wait_boot(vm, work, client, version, hardware=hardware)
            ethernet.verify(log, eeprom, mac)
            service = inspect_manager(client, version, mac, static_ip)
            result = {'initial_version': version, 'profile': profile, 'verified_https': True,
                      'restored_lab_login': bool(login),
                      'anonymous_status': 401, 'dhcp': not static_ip, 'physical_hardware_tested': False}
            if static_ip:
                result['static_ipv4'] = ethernet_static.ADDRESS
            if eeprom:
                result['ethernet'] = {'emulated_eeprom': eeprom, 'phy': 'RTL8211E',
                                      'mac_source': ('EEPROM' if eeprom == 'valid' else
                                                     'provisioned fallback' if hardware else 'lab overlay'),
                                      'phy_delays_preserved': True}
            if board:
                result['board'] = boardcheck.verify(client, work, stream, kcs, ipmi_port, ipmi_password, True, hardware)
            if full:
                result['full'] = fullcheck.verify(client, work, password, stream, board, hardware)
            if target:
                result.update(exercise(client, work, vm, version, service, target, reject,
                                       profile_test, mac, eeprom, static_ip, stream, hardware))
                result['management_mac_preserved'] = True
                if reject or profile_test:
                    compare_partitions((work / 'flash').read_bytes(), original)
                if board:
                    result['board_after_reboot'] = boardcheck.verify(
                        client, work, stream, kcs, ipmi_port, ipmi_password, False, hardware)
                if full:
                    result['full_after_reboot'] = fullcheck.verify(client, work, password, stream, board, hardware)
            if save_login:
                labidentity.save(save_login, password, binding)
                result['saved_lab_login'] = True
            if interactive:
                if browser:
                    port = stack.enter_context(boardcheck.forward_browser(browser, port))
                serve(work, port, password, full, username)
                try:
                    vm.wait()
                except KeyboardInterrupt:
                    pass
            return result
        finally:
            if vm.poll() is None:
                vm.terminate()
                try:
                    vm.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    vm.kill()
                    vm.wait()


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('deploy', type=Path, help='network-enabled source deployment directory')
    parser.add_argument('trusted_key', type=Path, help='independently obtained RSA public key')
    parser.add_argument('--update', type=Path, help='signed .static.mtd.tar for a different version')
    negative = parser.add_mutually_exclusive_group()
    negative.add_argument('--reject-test', action='store_true', help='damage a signature in the VM test')
    negative.add_argument('--profile-test', action='store_true',
                          help='expect the VM to reject a signed update for the opposite profile')
    identity = parser.add_mutually_exclusive_group()
    identity.add_argument('--save-login', type=Path, help='save VM password to a new owner-only file')
    identity.add_argument('--login', type=Path, help='restore a saved VM login for this signed base')
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument('--hardware', action='store_true',
                      help='boot hardware firmware in isolated QEMU and require the cooling interlock')
    mode.add_argument('--board', action='store_true',
                      help='test board provisioning, IPMI, ECC, watchdog, sensors and buttons')
    mode.add_argument('--panel', action='store_true',
                      help='test the separate AST2500 panel VM with QMP button and power-good inputs')
    mode.add_argument('--full', action='store_true',
                      help='check dashboard, KVM, sensors and simulated host power on the full VM')
    parser.add_argument('--serve', action='store_true', help='keep the loopback VM running until Ctrl-C')
    parser.add_argument('--eeprom', choices=ethernet.CASES, help='test the dedicated MAC and PHY at boot')
    parser.add_argument('--static-ip', action='store_true',
                        help='test the isolated guest at 10.0.2.15/24 without DHCPv4')
    args = parser.parse_args()
    if (args.reject_test or args.profile_test) and not args.update:
        parser.error('rejection tests require --update')
    print(json.dumps(run(args.deploy, args.trusted_key, args.update, args.reject_test,
                         args.serve, args.full, args.profile_test, args.save_login, args.login,
                         eeprom=args.eeprom, static_ip=args.static_ip, panel=args.panel, board=args.board,
                         hardware=args.hardware), indent=2))
