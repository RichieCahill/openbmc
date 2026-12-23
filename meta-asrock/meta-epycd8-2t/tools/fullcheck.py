"""Full-profile checks against the private AST2500 VM started by redfishcheck."""
import base64
import gzip
import hashlib
import http.client
from http.cookies import SimpleCookie
import json
import re
import secrets
import subprocess
import time

import fullpower
import panelcheck


SENSORS = '/redfish/v1/Chassis/EPYCD8_2T_QEMU/Sensors'
FANS = ('CPU1_FAN1', 'REAR_FAN1', 'REAR_FAN2', 'FRNT_FAN1')
SESSION = '/redfish/v1/SessionService/Sessions'
KVM = '/kvm/0'
WS_GUID = '258EAFA5-E914-47DA-95CA-C5AB0DC85B11'


def check_units(rofs, board=False, hardware=False):
    """A package can be installed with a systemd mask or no enable link."""
    listing = subprocess.check_output(['unsquashfs', '-ll', rofs], text=True)
    links = {}
    for line in listing.splitlines():
        if 'squashfs-root/' in line and ' -> ' in line:
            path, target = line.split('squashfs-root/', 1)[1].split(' -> ', 1)
            links[path] = target
    power = 'xyz.openbmc_project.Chassis.Control.Power@0.service'
    required = ('phosphor-pid-control.service', 'obmc-ikvm.service', power,
                'bmcweb.service', 'bmcweb.socket', 'xyz.openbmc_project.adcsensor.service',
                'xyz.openbmc_project.hwmontempsensor.service', 'xyz.openbmc_project.fansensor.service')
    if board:
        if any(line.endswith(('squashfs-root/etc/ipmi_pass', 'squashfs-root/etc/key_file'))
               for line in listing.splitlines()):
            raise ValueError('Unexpected shared IPMI credentials in board image')
        required += ('phosphor-ipmi-host.service', 'phosphor-ipmi-kcs@ipmi-kcs3.service',
                     'phosphor-ipmi-net@eth0.service', 'phosphor-ipmi-net@eth0.socket')
    if hardware:
        required += ('epycd8-thermal.service',)
        if 'epycd8-lab' in listing:
            raise ValueError('Unexpected lab service in hardware profile')

        def read(path):
            return subprocess.check_output(['unsquashfs', '-cat', rofs, path], text=True)

        policy = read('etc/security/faillock.conf')
        if {line.replace(' ', '') for line in policy.splitlines() if line and not line.startswith('#')} != {
                'deny=5', 'fail_interval=300', 'unlock_time=60'}:
            raise ValueError('Missing hardware login policy')
        config = json.loads(read('usr/share/entity-manager/configurations/epycd8-2t-board.json'))
        if config['Name'] != 'EPYCD8_2T' or any(e.get('Bus') == 7 or e.get('Type') == 'LM75A'
                                                for e in config['Exposes']):
            raise ValueError('Unexpected hardware inventory or simulated sensor')
    for unit in required:
        template = re.sub(r'@[^.]+\.', '@.', unit)
        if any(links.get(f'{base}/systemd/system/{name}') == '/dev/null'
               for name in (unit, template) for base in ('etc', 'usr/lib')):
            raise ValueError(f'Masked full lab unit: {unit}')
        if not any(path.endswith('.wants/' + unit) and target.endswith('/' + template)
                   for path, target in links.items()):
            raise ValueError(f'Missing full lab enable link: {unit}')


def _https(client):
    return http.client.HTTPSConnection('127.0.0.1', client.port, context=client.context, timeout=20)


def _asset(client, path):
    connection = _https(client)
    try:
        connection.request('GET', path, headers={'Accept': '*/*', 'Accept-Encoding': 'gzip'})
        response = connection.getresponse()
        data = response.read()
        if response.status != 200 or not data:
            raise RuntimeError(f'Missing dashboard asset {path} (HTTP {response.status})')
        if response.getheader('Content-Encoding') == 'gzip':
            return gzip.decompress(data)
        return data
    finally:
        connection.close()


def _login(client, password, username='labadmin'):
    connection = _https(client)
    try:
        connection.request('POST', SESSION, json.dumps({'UserName': username, 'Password': password}),
                           {'Content-Type': 'application/json', 'X-Requested-With': 'XMLHttpRequest'})
        response = connection.getresponse()
        response.read()
        cookies = SimpleCookie()
        for name, value in response.getheaders():
            if name.lower() == 'set-cookie':
                cookies.load(value)
        location = response.getheader('Location', '')
        if (response.status != 201 or not re.fullmatch(SESSION + '/[a-zA-Z0-9_-]+', location)
                or not all(key in cookies and cookies[key].value and cookies[key]['secure']
                           for key in ('XSRF-TOKEN', 'BMCWEB-SESSION'))
                or not cookies['BMCWEB-SESSION']['httponly']):
            raise RuntimeError(f'Dashboard session creation failed (HTTP {response.status})')
        return location, cookies['BMCWEB-SESSION'].value, cookies['XSRF-TOKEN'].value
    finally:
        connection.close()


def _kvm(client, session, token):
    # Read only the initial RFB greeting. No keyboard or pointer data is sent.
    key = base64.b64encode(secrets.token_bytes(16)).decode()
    headers = {'Connection': 'Upgrade', 'Upgrade': 'websocket', 'Sec-WebSocket-Version': '13',
               'Sec-WebSocket-Key': key, 'Sec-WebSocket-Protocol': token,
               'Cookie': 'BMCWEB-SESSION=' + session}
    connection = _https(client)
    try:
        connection.request('GET', KVM, headers=headers)
        response = connection.getresponse()
        accept = base64.b64encode(hashlib.sha1((key + WS_GUID).encode()).digest()).decode()
        if (response.status != 101 or response.getheader('Sec-WebSocket-Accept') != accept
                or response.getheader('Sec-WebSocket-Protocol') != token
                or response.getheader('Upgrade', '').lower() != 'websocket'):
            raise RuntimeError(f'KVM WebSocket upgrade failed (HTTP {response.status})')
        # HTTPResponse has buffered the bytes following the switching response.
        # Do not read the TLS socket directly or those bytes could be lost.
        greeting = b''
        while len(greeting) < 12:
            header = response.fp.read(2)
            if len(header) != 2 or header[0] not in (0x82, 0x02, 0x80) or not 0 < header[1] <= 12:
                raise RuntimeError('KVM did not return an RFB greeting')
            part = response.fp.read(header[1])
            if len(part) != header[1]:
                raise RuntimeError('Short KVM WebSocket payload')
            greeting += part
        if not re.fullmatch(rb'RFB 003\.00[378]\n', greeting):
            raise RuntimeError('Unexpected KVM protocol greeting')
        return greeting.decode().strip()
    finally:
        connection.close()


def dashboard(client, password):
    page = _asset(client, '/')
    script = re.search(rb'src="(/js/[A-Za-z0-9._-]+\.js)"', page)
    if not script or b'id="app"' not in page or b'/kvm/0' not in _asset(client, script[1].decode()):
        raise RuntimeError('OpenBMC dashboard or KVM client missing')
    location, session, token = _login(client, password, client.username)
    try:
        return {'web_login': True, 'kvm_greeting': _kvm(client, session, token),
                'physical_video_and_hid_tested': False}
    finally:
        connection = _https(client)
        try:
            connection.request('DELETE', location, headers={'Cookie': 'BMCWEB-SESSION=' + session,
                                                            'X-XSRF-TOKEN': token})
            response = connection.getresponse()
            response.read()
            if response.status not in (200, 204):
                raise RuntimeError(f'Could not close dashboard session (HTTP {response.status})')
        finally:
            connection.close()


RAILS = ('3VSB', '5VSB', 'VCPU', 'VSOC', 'VCCM_ABCD', 'VCCM_EFGH', 'BAT', '3V', '5V', '12V')


def sensors(client, board=False, hardware=False):
    path = SENSORS.replace('_QEMU', '') if hardware else SENSORS
    expected = {'fantach_' + fan + suffix for fan in FANS for suffix in ('', '_2')}
    if board:
        expected |= {'voltage_' + name for name in RAILS}
    else:
        expected |= {'voltage_ADC%d_Input' % i for i in (*range(6), *range(11, 15))}
    pwms = [f'fanpwm_PWM{i}' for i in range(4)]
    expected.update(pwms)
    if not hardware:
        expected.add('temperature_QEMU_TMP105')
    deadline = time.monotonic() + 60
    while True:
        # Enumerating the entire collection can exceed a single HTTPS
        # timeout on an emulated ARM core. Retry just this read within
        # the original deadline, never a power or update operation.
        try:
            status, collection = client.request(path)
        except TimeoutError:
            if time.monotonic() >= deadline:
                raise
            time.sleep(2)
            continue
        names = {member['@odata.id'].split('/')[-1] for member in collection.get('Members', [])}
        if hardware and 'temperature_QEMU_TMP105' in names:
            raise RuntimeError('Unexpected simulated temperature on hardware')
        missing = expected - names
        if status == 200 and not missing:
            break
        if time.monotonic() >= deadline:
            raise RuntimeError(f'Incomplete sensor list (HTTP {status}): {sorted(missing)}')
        time.sleep(2)
    for name in pwms:
        entry = client.get(path + '/' + name)
        if entry.get('Reading') != 100 or entry.get('ReadingUnits') != '%':
            raise RuntimeError(f'Expected full duty request on {name}')
    if hardware:
        return {'pwm_requests_percent': [100] * 4, 'tach_objects': 8, 'adc_objects': 10,
                'emulated_sensor_present': False, 'physical_cooling_tested': False}
    temp = client.get(path + '/temperature_QEMU_TMP105')
    if temp.get('Reading') != 0 or temp.get('ReadingUnits') != 'Cel':
        raise RuntimeError('Expected the default QEMU TMP105 sample')
    return {'pwm_requests_percent': [100] * 4, 'tach_objects': 8, 'adc_objects': 10,
            'emulated_temperature_celsius': temp['Reading'], 'physical_cooling_tested': False}


def verify(client, work, password, panel_stream=None, board=False, hardware=False):
    if hardware:
        policy = client.get('/redfish/v1/AccountService')
        threshold = policy.get('AccountLockoutThreshold')
        duration = policy.get('AccountLockoutDuration')
        if (threshold, duration) != (5, 60):
            raise RuntimeError(f'Unexpected lockout policy: {threshold}, {duration}')
        return {'dashboard': dashboard(client, password), 'sensors': sensors(client, board, True),
                'lockout_threshold': threshold, 'lockout_seconds': duration,
                'host_power': panelcheck.interlock(client, work, panel_stream)}
    return {'dashboard': dashboard(client, password), 'sensors': sensors(client, board),
            'host_power': (fullpower.exercise_power(client, work) if panel_stream is None
                           else panelcheck.exercise(client, work, panel_stream))}
