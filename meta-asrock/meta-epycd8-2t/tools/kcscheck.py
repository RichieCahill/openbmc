"""Send only Get Device ID to OpenBMC through private AST2500 KCS3 emulation."""

import time

import bootcheck
import pincheck


LPC = '/machine/soc/lpc'
IDLE, READ, WRITE, ERROR = 0, 0x40, 0x80, 0xc0
STATE, COMMAND, IBF, OBF = 0xc0, 8, 2, 1
WRITE_START, WRITE_END, READ_BYTE = 0x61, 0x62, 0x68
APP, GET_DEVICE_ID = 0x18, 0x01


def _get(stream, register):
    value = bootcheck.qmp(stream, 'qom-get', path=LPC, property=register)
    if type(value) is not int or not 0 <= value <= 255:
        raise RuntimeError(f'Invalid KCS3 {register} byte')
    return value


def _ready(stream):
    # Check Linux actually enabled KCS3 at 0xca2. QOM bypasses port decode.
    # The BMC input-buffer IRQ becomes enabled when the bridge opens KCS3.
    deadline = time.monotonic() + 45
    while True:
        if (pincheck.read32(stream, 0x1e789000) & 0x80 and
                pincheck.read32(stream, 0x1e789010) & 4 and
                pincheck.read32(stream, 0x1e789008) & 8):
            break
        if time.monotonic() >= deadline:
            raise TimeoutError('KCS3 channel or BMC input IRQ not enabled')
        time.sleep(0.1)
    if (pincheck.read32(stream, 0x1e789014) != 0x0c or
            pincheck.read32(stream, 0x1e789018) != 0xa2):
        raise RuntimeError('KCS3 did not select host base 0xca2')


def _exchange(stream, kcs, state, command, value):
    status = _get(stream, 'str3')
    if status & (STATE | IBF | OBF) != state:
        raise RuntimeError(f'KCS3 not ready for input, status {status:#04x}')
    # QEMU 11.1.2 hw/misc/aspeed_lpc.c ignores qom-set on str3. Only
    # simulate the host command/data port selection via the qtest socket.
    # Preserve the guest's state, attention and buffer flags. The guest
    # alone produces OBF, acknowledgements and the IPMI response.
    select = (status & ~COMMAND) | (COMMAND if command else 0)
    if select != status:
        kcs.write(f'writel 0x1e789044 {select:#x}\n'.encode())
        if kcs.readline() != b'OK\n' or _get(stream, 'str3') != select:
            raise RuntimeError('KCS3 command/data selection failed')
    bootcheck.qmp(stream, 'qom-set', path=LPC, property='idr3', value=value)
    deadline = time.monotonic() + 30
    while True:
        status = _get(stream, 'str3')
        if status & STATE == ERROR:
            raise RuntimeError('KCS3 guest entered the error state')
        if status & (IBF | OBF) == OBF:
            return status & STATE, _get(stream, 'odr3')
        if time.monotonic() >= deadline:
            raise TimeoutError(f'No KCS3 reply, status {status:#04x}')
        time.sleep(0.005)


def verify(stream, kcs):
    """Use only the VM's anonymous QMP and qtest socket pairs. No host devices."""
    _ready(stream)
    for state, command, value in [(IDLE, True, WRITE_START), (WRITE, False, APP),
                                  (WRITE, True, WRITE_END)]:
        if _exchange(stream, kcs, state, command, value) != (WRITE, 0):
            raise RuntimeError('Unexpected KCS3 write acknowledgement')
    state, byte = _exchange(stream, kcs, WRITE, False, GET_DEVICE_ID)
    reply = bytearray()
    while state == READ:
        if len(reply) >= 18:
            raise RuntimeError('Oversized KCS3 Get Device ID response')
        reply.append(byte)
        state, byte = _exchange(stream, kcs, READ, False, READ_BYTE)
    if state != IDLE or byte or _get(stream, 'str3') & (STATE | IBF | OBF):
        raise RuntimeError('KCS3 did not finish with an idle acknowledgement')
    if len(reply) < 3 or reply[:2] != bytes([APP | 4, GET_DEVICE_ID]):
        raise RuntimeError('Unexpected KCS3 response header')
    if reply[2]:
        raise RuntimeError(f'KCS3 Get Device ID completion code {reply[2]:#04x}')
    # This provider returns all 15 data bytes including the four auxiliary
    # revision bytes. IPMI version 2.0 is encoded as 0x02.
    if len(reply) != 18 or reply[7] != 2:
        raise RuntimeError('Invalid KCS3 Get Device ID payload or IPMI version')
    return {'channel': 'KCS3', 'configured_io_base': '0xca2', 'command': 'Get Device ID',
            'completion_code': reply[2], 'ipmi_version': '2.0', 'device_id': reply[3],
            'bmc_available': not bool(reply[5] & 0x80), 'idle_after_reply': True,
            'transport': 'QEMU LPC register model', 'physical_host_interface_tested': False}
