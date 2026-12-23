# EPYCD8 cooling

The [fan mapping and duty policy](../configuration/README.md#fan-control)
come from the four header responses on Jeeves with AMI installed. None
of these tests measures actual fan rotation, polarity or airflow under
OpenBMC. The board lab is for QEMU only. The hardware profile adds the
supervisor below and still needs physical validation.

## Startup and handoff

The board profile applies the [early U-Boot hook](../../recipes-bsp/u-boot/u-boot-aspeed-sdk/0006-EPYCD8-start-fans.patch)
before relocation and autoboot. Low-level ASPEED assembly, including
DRAM setup, runs first. A failure in that earlier code can prevent all
software cooling requests.

The hook follows the pinned Linux AST2500 drivers.

- `drivers/clk/aspeed/clk-aspeed.c` assigns PWM reset to SCU04 bit 9.
  Clear that bit without asserting a new reset.
- `drivers/pinctrl/aspeed/pinctrl-aspeed-g5.c` selects PWM0–3 on N0–3
  with SCU88 bits 0–3. Leave the pads alone if SCU90 bit 5 or SCU94
  bits 0–1 indicate conflicting functions. Never take a disconnected
  pad into PWM mode in U-Boot unless the controller reads back correctly.
- `drivers/hwmon/aspeed-pwm-tacho.c` uses the reference clock, type M
  period 0x5f and divider 5. At full duty the rise and fall fields
  both contain zero and the outputs and clock must be enabled. Program
  the duty fields before enabling the pads. Preserve tach selections,
  the clock's type N settings and the PWM4–7 control registers. The
  reference clock and type M divider are common to multiple outputs.
- U-Boot reports the observed settings once the serial console is ready.
  A failed readback still allows Linux to probe the controller.

## Runtime recovery

The [board kernel patch](../../recipes-kernel/linux/linux-aspeed/0008-Guard-EPYCD8-cooling.patch)
checks the control, type M clock and PWM0–3 duty registers every second.
The Linux PWM sysfs files contain cached requests and cannot detect a
controller losing state. A mismatch causes an immediate full-duty request
and readback. The board lab backs off to a 30-second retry on failure.
The hardware profile keeps checking once per second, logs state changes
and checks that the controller is out of reset, N0–3 are routed
to PWM, and no higher-priority pin functions conflict. The guard reports
routing faults without changing the pin mux or asserting reset. It refuses
lower duty from sysfs or thermal control. It requests full speed again
on driver removal or a late probe failure and leaves PWM out of reset.
Fan control remains fixed at full duty while physical measurements are
outstanding.

The existing systemd hardware watchdog uses WDT1 in SoC reset mode with
a 120-second runtime timeout. A live systemd can keep feeding it even
when a cooling service hangs. The independent kernel worker can still
run in that case. Neither can guarantee a safe temperature during a
kernel lockup, broken fan, power loss or reset. The generic watchdog
pretimeout governor is unavailable in this build. The runtime watchdog
continues to operate. The update path manages its own watchdog deadlines.

## Hardware supervisor

With `EPYCD8_HARDWARE = "1"`, [epycd8-thermal](epycd8-thermal/epycd8-thermal.c)
checks the panel driver's debounced power-good signal before and after
each sample. It compares the panel's power generation counter
(`power_epoch`) at both ends too. Each AB1 edge, remote pulse or update
lock change invalidates outstanding samples. It reads [live PWM register status](../../recipes-kernel/linux/linux-aspeed/0010-EPYCD8-cooling-health.patch)
from `epycd8_pwm_ok`, independent of the fan controller and D-Bus sensor
cache. A value of 1 confirms full-duty settings, the relevant pin routing
registers and reset state. Actual wiring, electrical polarity and airflow
still need measurement.

Two consecutive clean samples from the same power state and generation
allow the worker to renew the panel driver's four-second permission.
A standby grant can only start the host. A running grant can only begin
a cycle. The panel consumes permission before driving a line, so restarting
after a cycle requires two new standby samples. A rejected request never
queues a delayed pulse. The update lock also blocks grants and remote
starts while flash activation is pending.

The worker sleeps one second between samples. An unsafe sample revokes
permission immediately when the panel is reachable. If the worker hangs,
permission expires and systemd's eight-second watchdog restarts it. The
check leaves physical buttons and remote shutdown available.

* With host power off, only stable power state and full-duty register
  status are required. Fan headers and CPU telemetry may be unpowered.
  A successful standby check cannot predict whether a fan will spin.
* While powered, the worker also requires the four primary tachometers
  at or above 100 RPM and valid `EPYCD8_CPU` TSI readings below 95 °C
  from I²C bus 1, address `0x2d`, `temp23_input`. It allows 15 seconds
  for spin-up before raising missing sensor or low RPM alarms. It withholds
  permission during that interval if feedback is incomplete. No secondary
  tach or simulated temperature substitutes for a missing reading.
* The independent shutdown policy uses the factory CPU warning of 95 °C
  as a trial threshold. Five consecutive valid samples at or above it,
  even during spin-up, cause a final power-good check and **one graceful
  host shutdown request**. Samples taking over two seconds or separated
  by more than three seconds break the sequence. Missing sensors, stalled
  fans and failed PWM checks alone never trigger shutdown. Full duty
  remains requested. A graceful operation depends on the host OS and
  power service and can fail or be ignored. There is no forced power cut.

## Overtemperature lockout

The worker creates and synchronizes `/var/lib/obmc/epycd8-thermal/hot`
and its directory before the two-second D-Bus call. The stock static
update whitelist includes `/var/lib/obmc`. A normal BMC reboot, worker
restart or firmware update therefore retains the trip if the writable
flash is intact. A factory reset, raw flash overwrite or failed storage
can lose the record. If the worker cannot persist the claim, it raises
a critical alarm and withholds the automatic shutdown request to avoid
repeated pulses.

The worker requires two fresh, consecutive host-off samples to confirm
shutdown. Failed requests and unconfirmed shutdown after 45 seconds
raise a critical journal and console alarm and set
`/run/epycd8-thermal/failed`. This diagnostic is volatile. On restart
a retained trip starts a new 45-second observation period, without
sending another request. Once off is confirmed, a fresh host-on reading
alarms immediately. A missed sample or a generation change during staging
allows five seconds from the last confirmed pair for two more off readings.
The trip stays latched throughout. The operator must check the host immediately
if shutdown is unconfirmed. The trip continues to block remote starts
and cycles even if temperatures subsequently fall.

Read `Oem.EPYCD8.ThermalTrip` and `Oem.EPYCD8.ShutdownUnconfirmed` on
the [Redfish Manager](../interfaces/README.md). Investigate a reported
trip even if the latter flag is false. It can still be awaiting confirmation.

After inspecting and fixing the cooling fault, make sure the host is
off. An administrator can POST `{"Confirm":true}` to the manager's
`#EPYCD8.AcknowledgeThermalTrip` action. An authorized BMC console
can perform the same check with

```sh
systemctl start epycd8-acknowledge.service
```

The static [acknowledgement unit](epycd8-thermal/epycd8-acknowledge.service)
runs `epycd8-thermal --acknowledge`. It requires an existing regular trip
file and two fresh, stable host-off samples with healthy PWM and pin
readback, followed by another power check. The unit restarts the worker
only on success. The worker must then take two new healthy samples before
a new remote start can succeed. Acknowledging never requests power on.
A failed acknowledgement needs investigation. Do not delete the files
by hand. Physical buttons can still start the host while a trip is active.

On the BMC, inspect the current status and journal with

```sh
systemctl status epycd8-thermal.service
journalctl -u epycd8-thermal.service
```

The serial console also shows `EPYCD8_THERMAL` transitions. A negative
value means unknown. The `missing_tach` and `stalled` masks have bits
0–3 for the CPU, rear 1, rear 2 and front 1 candidates respectively.
The `faults` mask combines the following values.

| Bit value | Condition |
| --- | --- |
| 0x01 | Unknown or changing host power |
| 0x02 | PWM duty, pin routing or reset status missing or failed |
| 0x04 | Invalid or missing CPU temperature |
| 0x08 | Missing primary tach |
| 0x10 | Primary tach below 100 RPM |
| 0x20 | CPU at or above 95 °C |
| 0x40 | Shutdown latch set |
| 0x80 | Sensor read exceeded two seconds |
| 0x100 | Panel rejected or could not receive the permission update |
| 0x200 | Failed shutdown request, trip storage error or unconfirmed shutdown |

QEMU lacks the PWM model. The hardware image should report `pwm=0`,
`ready=0` and at least fault `0x02` in that VM. A value of `pwm=-1`
indicates a missing or unreadable interface and requires investigation.

## Verification

From the layer directory run

```sh
python3 -B recipes-kernel/linux/tests/test_cooling.py
python3 -B recipes-phosphor/fans/tests/test_thermal.py
python3 -B tools/test_coolingcheck.py
python3 -B tools/test_cooling_watchdog.py
```

The first test compiles both production code paths in a host register
model and injects failed writes, read errors, mux conflicts and drift.
The thermal test needs a C compiler and libsystemd development files.
It exercises the supervisor against temporary sensor files and a mock
bus, including interrupted hot readings, power changes, failed requests,
unconfirmed shutdown, persistent lockout and explicit acknowledgement.
The last test runs a separate AST2500 VM with no firmware image, a
single looping ARM instruction, a half-second watchdog and no heartbeat.
It requires a watchdog event followed by a guest reset. The full board
test separately checks the actual boot diagnostics, pin selection and
120-second watchdog registers in the running VM. QEMU has no AST2500
PWM model here, so the expected readback diagnostic is required.

Before any hardware trial, prove independent cooling through reset and
startup. Measure duty, rotation, host temperatures and watchdog effects
on a recoverable bench system. Verify that BMC resets leave the host
and its cooling in safe states.
