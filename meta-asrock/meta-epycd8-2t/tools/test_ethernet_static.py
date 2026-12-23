"""Verify isolation, networkd matching and Redfish static IPv4 evidence."""
import configparser
from pathlib import Path
import stat
import tempfile
import unittest

import ethernet_static as static


class StaticEthernetTests(unittest.TestCase):
    def test_guest_only_network_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            cow = Path(tmp) / 'root/cow/etc'
            network = cow / 'systemd/network'
            network.mkdir(parents=True)
            network.chmod(0o700)
            network.parent.chmod(0o700)
            link = network / '10-epycd8-lab.link'
            link.write_text('existing MAC rule')
            static.configure(cow)
            self.assertEqual(link.read_text(), 'existing MAC rule')
            for directory in (network.parent, network):
                self.assertEqual(stat.S_IMODE(directory.stat().st_mode), 0o755)
            path = network / '00-bmc-eth0.network'
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o644)
            config = configparser.ConfigParser()
            config.read_string(path.read_text())
            self.assertEqual(dict(config['Match']), {'name': 'eth0'})
            self.assertEqual(config['Network']['Address'], '10.0.2.15/24')
            self.assertFalse(config['Network'].getboolean('DHCP'))
            self.assertNotIn('Gateway', config['Network'])
            self.assertNotIn('DNS', config['Network'])
            path.write_text('previous configuration')
            with self.assertRaises(FileExistsError):
                static.configure(cow)
            self.assertEqual(path.read_text(), 'previous configuration')

    def test_require_static_assignment(self):
        entry = {'AddressOrigin': 'Static', 'Address': '10.0.2.15', 'SubnetMask': '255.255.255.0'}
        fields = {'LinkStatus': 'LinkUp', 'DHCPv4': {'DHCPEnabled': False}, 'IPv4Addresses': [entry]}
        static.check(fields)
        for bad in ({'LinkStatus': 'NoLink'}, {'DHCPv4': {'DHCPEnabled': True}}, {'DHCPv4': {}},
                    {'DHCPv4': None}, {'IPv4Addresses': []}, {'IPv4Addresses': {}},
                    {'IPv4Addresses': [entry, dict(entry, AddressOrigin='DHCP')]},
                    {'IPv4Addresses': [dict(entry, AddressOrigin='DHCP')]},
                    {'IPv4Addresses': [dict(entry, Address='10.0.2.16')]},
                    {'IPv4Addresses': [dict(entry, SubnetMask='255.0.0.0')]}):
            with self.subTest(bad=bad), self.assertRaises(RuntimeError):
                static.check({**fields, **bad})


if __name__ == '__main__':
    unittest.main()
