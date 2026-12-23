"""Model the dedicated EPYCD8 Ethernet path in an isolated AST2500 VM."""
import re
import secrets


CASES = ('valid', 'absent', 'erased', 'zero', 'multicast')
EEPROM = 'bmc-eeprom'
SIZE = 0x4000


def provision(work, cow, case):
    """Never put real board identifiers in a fixture or the deploy directory."""
    if case is not None and case not in CASES:
        raise ValueError('Unknown EEPROM test case')
    address = b'\x02' + secrets.token_bytes(5)
    if case in ('valid', 'erased', 'zero', 'multicast'):
        data = bytearray(b'\xff' * SIZE)
        # Distinct valid decoys catch a mistaken offset or a shared-port MAC.
        data[:6] = b'\x06' + secrets.token_bytes(5)
        data[0x3f88:0x3f8e] = b'\x0a' + secrets.token_bytes(5)
        data[0x3f80:0x3f86] = {
            'valid': address, 'erased': b'\xff' * 6,
            'zero': bytes(6), 'multicast': b'\x03' + address[1:],
        }[case]
        with (work / EEPROM).open('xb') as stream:
            stream.write(data)

    mac = address.hex(':')
    if case != 'valid' and cow is not None:
        # No EEPROM or an invalid slot leaves U-Boot's random fallback.
        # Preserve the original lab's per-instance Linux address on reboot.
        network = cow / 'systemd/network'
        network.mkdir(parents=True, exist_ok=True)
        network.parent.chmod(0o755)
        network.chmod(0o755)
        link = network / '10-epycd8-lab.link'
        with link.open('x') as stream:
            stream.write(f'[Match]\nOriginalName=eth0\n\n[Link]\nMACAddress={mac}\n')
        link.chmod(0o644)
    return mac


def qemu_args(work):
    if not (work / EEPROM).is_file():
        return []
    # QEMU requires a writable backend even with writable=off. Restrict
    # writes in the model and put the disposable backing file in a snapshot.
    return ['-drive', f'file={EEPROM},format=raw,if=none,id=board,snapshot=on',
            '-device', 'at24c-eeprom,bus=aspeed.i2c.bus.7,address=0x51,'
                       f'rom-size={SIZE},address-size=2,writable=off,drive=board']


def verify(log, case, mac):
    """Require evidence on this boot, independent of the Redfish result."""
    if case is None:
        return
    boot = log.rsplit(b'U-Boot 20', 1)[-1]
    source = b'eeprom' if case == 'valid' else b'fallback'
    if re.findall(rb'EPYCD8_ETH0 (\w+)', boot) != [source]:
        raise RuntimeError('Unexpected U-Boot MAC source')
    if case == 'valid':
        if (b'ftgmac100 1e660000.ethernet: Read MAC address ' + mac.encode()
                + b' from chip') not in boot:
            raise RuntimeError('Dedicated MAC did not reach the Linux driver')
    elif b'ethernet@1e660000 (eth0) using random MAC address' not in boot:
        raise RuntimeError('Expected the U-Boot fallback for the dedicated MAC')
    if (b'RTL8211E Gigabit Ethernet 1e660000.ethernet' not in boot
            or b'EPYCD8: preserving RTL8211E strap delays' not in boot):
        raise RuntimeError('Missing dedicated RTL8211E PHY or timing policy')
