# EPYCD8-2T sensor and cooling checks

`EPYCD8_FULL = "1"` selects the full Entity Manager board record. The
panel lab uses that same record. With `EPYCD8_BOARD = "1"`, the
[board generator](entity-manager/board_sensors.py) modifies only the
temperature monitor and ADC entries at build time. Lab profiles keep the simulated
TMP105 for emulator checks. It never controls cooling. The hardware
profile drops both the device-tree node and the Entity Manager entry,
and rejects unexpected bus 7 clients in the generated record.

## Fan control

The factory BMC reported four running fans. Each responded to a separate
maximum-speed request from the owner. Only the request for REAR_FAN1 was
repeated. These are candidate mappings for the ASPEED controller.

| Factory label | Primary tach | Secondary tach | PWM | Linux PWM file |
| --- | ---: | ---: | ---: | --- |
| CPU1_FAN1 | 0 | 8 | 0 | `pwm1` |
| REAR_FAN1 | 1 | 9 | 1 | `pwm2` |
| REAR_FAN2 | 2 | 10 | 2 | `pwm3` |
| FRNT_FAN1 | 3 | 11 | 3 | `pwm4` |

The fan controller requests 100% duty for the four outputs. All four
primary tachs have a low-speed alarm below 100 RPM. The secondary tachs
had no factory readings and supply no control feedback. Only the primary
tachs appear in the fan controller's input list. Do not introduce a
speed curve until physical measurements confirm each channel, its duty
polarity, the temperature sources and adequate cooling under load.

The ASPEED driver requests 255 at probe. The board's dbus-sensors patch
requests full duty if the initial PWM read fails or returns zero.
The controller's output limits and failure duty are all 100%. Its
`offline-failsafe` option also requests this duty on orderly teardown.
None of these paths establishes cooling before probe, during a BMC reset,
on a stalled processor or after loss of communication with the fan driver.

## Full and panel sensor candidates

The NCT6779D on bus 1 at `0x2d` uses the kernel's read-only I²C driver.
The factory reads motherboard temperature from bank 4 register `0x94`
(AUXTIN2) and CPU temperature from bank 4 register `0x09` (TSI0).
Check `temp5_label` and `temp13_label` for `AUXTIN2` and `TSI0_TEMP`
and compare their readings to independent measurements. The pinned
driver places the six fixed inputs first, fills the remaining slots up
to twelve with monitored and alternate sources, then appends TSI inputs.
The device tree keeps TSI0 discoverable even when the CPU is off. A
reading of zero during host power-off cannot establish CPU temperature.

The hwmon backend walks consecutive `Name`, `Name1` … `Name12` keys.
Its `Labels` list restricts creation to the four selected sources. The
SYSTIN and AUXTIN0 inputs retain chip labels because the factory card
sensor depends on a source selector and the remote TR1 probe reported no
reading. See the board profile below for the DIMM route evidence.

The ten ADC values represent voltages at the BMC pins. Linux numbers
the selected channels consecutively as `in1_input` through `in10_input`.
The dbus-sensors index starts at zero. The names follow the physical
channel order 0–5 then 11–14. These two profiles keep the raw pin
voltages for comparison with the board conversion.

## Board profile

### Supply voltages

The 02.20.00 plain AMI and X550 profiles agree on all ten channels,
divider ratios and limits. Jeeves's 44 full sensor labels and 62-record
total match the plain AMI table. The board generator translates these
entries into the same consecutive dbus-sensors indices used in the full
lab. It rejects missing or reordered ADC inputs.

| ADC | Rail | ScaleFactor (pin / rail) | Lower and upper critical (V) |
| --- | --- | --- | --- |
| 0 | 3VSB | 1150 / 2890 | 3.06–3.74 |
| 1 | 5VSB | 1100 / 4100 | 4.50–5.49 |
| 2 | VCPU | 3000 / 4000 | 0.55–1.35 |
| 3 | VSOC | 3000 / 4000 | 0.63–1.21 |
| 4 | VCCM_ABCD | 1 | 1.08–1.32 |
| 5 | VCCM_EFGH | 1 | 1.08–1.32 |
| 11 | BAT | 100000 / 300000 | 2.70–3.40 |
| 12 | 3V | 1150 / 2890 | 3.06–3.74 |
| 13 | 5V | 100000 / 300000 | 4.50–5.49 |
| 14 | 12V | 10000 / 120000 | 10.8–13.2 |

Each factory reader calculates the pin voltage from `(raw + 1) × 1.8 / 1024`,
divides by the pin-to-rail ratio, then truncates to the SDR count size.
OpenBMC uses the kernel's compensated millivolts and divides by 1000 and
the same ratio. The vendor's one-count offset and IPMI truncation are
specific to its conversion path. Do not apply them again to Linux hwmon.
The factory voltage threshold mask is `0x36`. Only the two critical
thresholds are mapped. Nonrecoverable thresholds never trigger an
automatic shutdown here. Only the standby rails and battery are polled
with the host off. Compare these readings with independent instruments
before using them for hardware protection.

### Board and processor temperatures

The [board kernel patch](../../recipes-kernel/linux/linux-aspeed/0007-EPYCD8-board-sensors.patch)
adds four read-only inputs to the I²C NCT6779D driver only when the
`asrock,epycd8-temperatures` property is present. It uses the existing
bank selector and register lock. No chip settings change. The board
record accepts only the four matching labels. The consecutive placeholder
names skip the generic chip inputs, which can occupy temp1 through temp20.

| hwmon | Name | Bank / register | Factory warning |
| --- | --- | --- | --- |
| temp21 | Card_Side_Temp | 0 / 0x27 | 65 °C |
| temp22 | MB_Temp | 4 / 0x94 | 50 °C |
| temp23 | CPU_Temp | 4 / 0x09 | 95 °C |
| temp24 | NCT6779_AUXTIN0 | 4 / 0x92 | None enabled |

The card-side callback reads the selected register directly. Its sensor
source can change with the host's configuration. Check that reading across
a cold boot. The CPU path retains TSI fractions and rejects a zero or
invalid sample. Jeeves reported no TR1 reading, so the fourth channel
retains its diagnostic name and no threshold. These sensor thresholds raise
alerts. In the hardware profile the
[thermal supervisor](../fans/README.md) also uses the CPU warning to request
a graceful shutdown after five consecutive hot samples. Keep independent
cooling until these measurements are validated.

### DIMM temperature routing

Both factory sensor libraries use PCA9545 helpers on bus 7. The parent
at `0x71` selects channel 3 (mask `0x08`) around each transaction. The
child at `0x70` selects channel 0 for A–D or channel 1 for E–H. The
groups reuse addresses `0x18`, `0x1a`, `0x1c`, `0x1e` and register `0x05`
in order. Each factory callback disconnects the child and the parent.
The offline test below verifies the sequence. The lab and hardware builds leave
both switches unbound. Confirm bus ownership, the fitted parts and safe coordination
with the host before allowing any switch writes.

## Host checks

Run `bash tests/verify.sh` in this directory. This checks all four
records with the pinned schema, runs the probe lexer for the two base
profiles, validates sensor and output pairings and rejects deliberately
unsafe policy edits. It also compiles the new temperature readers against
synthetic I/O and checks read errors, invalid values and TSI fractions.

An optional test compares both factory profiles with the generated record.
Use a private extracted 02.20.00 filesystem and Python with Unicorn 2.
No firmware is needed by the build or the standard tests.

```sh
python3 -B tests/check_factory_sensors.py /path/to/extracted/root
```

The test verifies the two library hashes and two SDR hashes before loading
any ARM code. It replays only the reader routines with synthetic inputs and
intercepts I²C calls in memory. It checks 20,480 ADC conversions and the
temperature routes in both profiles. These tests perform no hardware I/O
and cannot establish live calibration or fan rotation.
