# EPYCD8 hardware power controls

These safeguards apply when `EPYCD8_HARDWARE = "1"`. The [panel
lab](../../README.md#panel-lab) retains its original controller and emulated
inputs.

The [hardware driver](../../recipes-kernel/linux/linux-aspeed/0009-Guard-EPYCD8-panel-transitions.patch)
requires three equal AB1 power-good readings spaced 10–12 ms apart. A
status read can take up to five samples to settle. A command fails on any
change or read error during its initial three samples. The driver checks AB1
again after disconnecting the button and before driving the output.

The [thermal supervisor](../fans/README.md#hardware-supervisor) writes
a single-use permission to the panel's write-only `cooling_ready` attribute
after two clean samples. Each grant expires after four seconds. A standby
grant can start the host, including automatic AC power restoration. Only
a running grant can begin a cycle. It requires healthy tachometers and a
valid CPU temperature. If cooling is unavailable before a cycle, the running
host stays on. If it is unavailable at restart, the host stays off.

The driver counts both edges of AB1 in `power_epoch`. Each grant includes
the sampled epoch and state. A change, remote pulse, update lock operation,
malformed grant or explicit revocation invalidates earlier permission.
The driver rechecks the state and epoch before asserting the output.
This also covers a physical start just after a standby sample. If AB1
interrupt registration fails, the panel driver cannot bind. No command is
queued for later. Check the fault and issue a new request once resolved.

The [updater](../flash/README.md) acquires `update_lock` only when power
is stably off and the panel is idle. It blocks new grants, starts and
cycles while an update is pending. The shutdown updater rechecks the
panel before every changed partition. Graceful shutdown, forced shutdown
and reset remain available subject to the usual power, routing and button
checks. Physical buttons bypass these software interlocks.

At startup, already routed buttons stay connected. After a remote pulse,
the driver releases the output before checking the physical button. It
waits for three consecutive released readings before reconnecting that
pair. A held or unreadable input leaves the pair disconnected. The driver
rechecks it after 100 ms, without repeating the pulse. The kernel logs
`EPYCD8_PANEL waiting for released buttons` and then `EPYCD8_PANEL ready`
on recovery. A routing or release fault blocks further remote pulses.

A press while disconnected may
be missed, and a persistent input fault can keep that pair disconnected.
Software checks cannot rule out a button changing after the last sample,
a BMC hang during a pulse, or an electrical fault. Verify pass-through,
levels and timing on recoverable hardware before relying on them.

Run the following host tests from this directory with Python 3, GNU patch
and native C and C++20 compilers. They use temporary files and simulated
GPIO and register accesses.

```sh
python3 -B tests/test_panel.py
python3 -B ../../recipes-kernel/linux/tests/test_handoff.py
```
