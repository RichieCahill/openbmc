# EPYCD8-2T sensor and cooling checks

`EPYCD8_FULL = "1"` selects the full Entity Manager board record. The
other profiles retain the single simulated TMP105. The full profile
keeps that fixture for the emulator test and never uses it to control
cooling.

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

## Physical sensor candidates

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
reading. The DIMM mux models and downstream routing still need checking.

The ten ADC values represent voltages at the BMC pins. Linux numbers
the selected channels consecutively as `in1_input` through `in10_input`.
The dbus-sensors index starts at zero. The names follow the physical
channel order 0–5 then 11–14. Establish divider ratios and calibration
before interpreting those values as supply voltages.

## Host checks

Run `bash tests/verify.sh` in this directory. This checks both records
with the pinned schema and probe lexer, validates sensor and output
pairings, applies the fallback patch to a private copy of the pinned
source, and rejects deliberately unsafe policy edits. These checks can
run without a board. They do not measure fan rotation or temperatures.
