# EPYCD8 board lab cooling

Run this profile in QEMU only. The [fan mapping and duty policy](../configuration/README.md#fan-control)
come from the four header responses on Jeeves with AMI installed. None
of these tests measures actual fan rotation, polarity or airflow under
OpenBMC.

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
and readback. Persistent failure prints one warning and backs off to one
attempt per 30 seconds until the registers recover. The guard refuses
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

## Verification

From the layer directory run

```sh
python3 -B recipes-kernel/linux/tests/test_cooling.py
python3 -B tools/test_coolingcheck.py
python3 -B tools/test_cooling_watchdog.py
```

The first test compiles both production code paths in a host register
model and injects failed writes, read errors, mux conflicts and drift.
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
