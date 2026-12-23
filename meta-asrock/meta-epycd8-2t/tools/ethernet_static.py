"""Optional guest-only static IPv4 for the isolated QEMU user network."""
from pathlib import Path


# QEMU's default hostfwd destination. It is never an address on the host.
ADDRESS = '10.0.2.15'
NETWORK = f"""[Match]
Name=eth0

[Network]
DHCP=no
Address={ADDRESS}/24
LinkLocalAddressing=ipv6
IPv6AcceptRA=no
"""


def configure(cow: Path):
    """Seed only the new VM's private /etc overlay, preserving the MAC rule."""
    network = cow / 'systemd/network'
    network.mkdir(parents=True, exist_ok=True)
    network.parent.chmod(0o755)
    network.chmod(0o755)
    config = network / '00-bmc-eth0.network'
    with config.open('x', encoding='ascii') as stream:
        stream.write(NETWORK)
    config.chmod(0o644)


def check(nic: dict):
    """Require a live static path even if DHCP would assign the same IP."""
    if nic.get('LinkStatus') != 'LinkUp':
        raise RuntimeError('Missing static management Ethernet link')
    dhcp = nic.get('DHCPv4')
    if not isinstance(dhcp, dict) or dhcp.get('DHCPEnabled') is not False:
        raise RuntimeError('Expected DHCPv4 disabled in the static VM')
    addresses = nic.get('IPv4Addresses')
    if not isinstance(addresses, list) or len(addresses) != 1 or not isinstance(addresses[0], dict):
        raise RuntimeError('Expected one static management IPv4 address')
    entry = addresses[0]
    if (entry.get('AddressOrigin') != 'Static' or entry.get('Address') != ADDRESS
            or entry.get('SubnetMask') != '255.255.255.0'):
        raise RuntimeError('Unexpected static management IPv4 configuration')
