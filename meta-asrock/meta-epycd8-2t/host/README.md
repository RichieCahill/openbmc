# Independent host thermal monitor for Jeeves

This runs under **Linux on Jeeves**, separately from OpenBMC. Flashing a
BMC image cannot install or start it. It requires no IPMI, network,
BMC sensor or fan-control service. It cannot protect a machine that has
yet to boot Linux, has hung, or cannot complete an orderly shutdown.
Maintain independent airflow through BMC resets and updates.

## Check without changing power or starting a service

From the layer directory on Jeeves, build an immutable Nix package and
read the four CPU temperatures without root access.

```sh
nix-build host -o jeeves-thermal
./jeeves-thermal/bin/check-jeeves-thermal
```

The direct equivalent is `python3 -I -B host/jeeves_thermal.py --check`.
The diagnostic exits unsuccessfully for an unexpected host, a missing
or invalid reading or a current high temperature. It cannot shut down
the host. Investigate any `FAULT` before relying on the monitor.

## Start a supervised trial

**Starting the service authorizes a graceful host shutdown if the CPU
stays hot.** From an authorized root shell, run the following launcher
after checking that the package and its resolved store path are trusted.

```sh
./jeeves-thermal/bin/start-jeeves-thermal
```

The launcher repeats the read-only check and starts a transient systemd
service only if it passes. Keep the Nix output link until the trial ends.
The service survives logout and BMC restarts. It ends when the host
reboots or an administrator runs `systemctl stop jeeves-thermal.service`.
Inspect readings and alarms with either command.

```sh
systemctl status jeeves-thermal.service
journalctl -u jeeves-thermal.service
```

## Enable at host boot

For permanent operation, copy this directory into the NixOS configuration
tree as `host`, import the module and apply the configuration using the
host's normal NixOS deployment process. Stop a transient trial before
switching to the persistent unit as both use the same service name.

```nix
{
  imports = [ ./host/module.nix ];
  services.jeeves-thermal.enable = true;
}
```

The module loads `k10temp` and continually retries sensor discovery, even
if some inputs are unavailable at boot. Both units use the same service
policy and a ten-second systemd watchdog to restart a stalled process.

## Shutdown policy

The monitor checks the hostname, ASRockRack EPYCD8 DMI identity and
AMD EPYC 7551 CPU model. It follows the four PCI functions seen on
Jeeves, `0000:00:18.3` through `0000:00:1b.3`, verifies the bound Linux
`k10temp` driver and reads only `temp1_input` labelled `Tctl`. Changing
`hwmon` numbers and additional CCD channels do not alter the selection.

Each second the service checks the highest valid reading. Five consecutive
samples at or above **95 °C** request a graceful systemd poweroff.
This is the same trial threshold used by the [BMC supervisor](../recipes-phosphor/fans/README.md#hardware-supervisor).
It is a policy choice. No per-channel critical limit was exposed on Jeeves,
and the two measurement paths may disagree.

All four readings are required for a healthy status. Invalid inputs raise
a journal alarm. A missing input cannot by itself trigger a shutdown or
mask a hot reading from another verified input. A read taking over two
seconds, a gap over three seconds, or a sample without a valid high
reading breaks the sequence. If the host stays hot, the service retries
after 60 seconds for an accepted request or 15 seconds for a failed one.
It never forces a power cut or a reboot.

Run the offline tests with `python3 -B -m unittest discover -s host -v`.
They use temporary sensor files and mock all shutdown requests.
