# ASRock Rack EPYCD8-2T OpenBMC bring-up

**QEMU only. Do not flash this image or submit it to a vendor updater.**
This experimental machine models an AST2500 with 256 MiB of RAM and
32 MiB of SPI NOR. It uses the OpenBMC ASPEED bootloader and kernel.
The EVB bootloader, memory initialization and peripheral routing have
not been validated on an EPYCD8-2T. No ASRock firmware file is required.

## Build and test

Use a Linux build host with the [OpenBMC prerequisites](../../README.md).
Start in a fresh checkout at the repository root, in Bash.

```sh
layer="$PWD/meta-asrock/meta-epycd8-2t"
. setup epycd8-2t
bitbake obmc-phosphor-image
deploy="$PWD/tmp/deploy/images/epycd8-2t"
python3 -B "$layer/tools/sizecheck.py" "$deploy"
python3 -B "$layer/tools/bootcheck.py" "$deploy"
```

The boot check needs `qemu-system-arm` with the `ast2500-evb` machine
and its TMP105 model. The test harness was developed with QEMU 11.1.2.
It checks the component images and package manifest, starts from an
isolated copy of `image-bmc` with no network backend and captures UART5.
The check requires three successful FIT hash checks in U-Boot and a
complete temperature cycle through both Linux hwmon and OpenBMC D-Bus.
QEMU sets the sensor to 31, 42, 20, 0, −5, 65 and finally 31 °C. The
test waits for both interfaces to agree before each change. It rejects
reported systemd startup and dependency failures during the test.

To test persistence across two simulated power cuts, run

```sh
python3 -B "$layer/tools/bootcheck.py" --power-cycle "$deploy"
```

This runs the full sequence on three separate QEMU boots using one
temporary writable copy. Each boot must report the same machine ID and
a new boot ID in systemd's serial login metadata. The test checks that
the guest has written to the 4 MiB overlay and that every byte outside
it still matches the original image after each boot. It deletes the
copy on exit and never opens the deployed image for writing. These
simulated restarts do not exercise the motherboard's host power lines.

Run the following checks without a completed image. The sensor test uses
Bash, curl, tar, sha256sum and a C++23 compiler. It fetches four source
archives pinned by revision and checksum. The Python tests include a
paused QEMU instance with an empty virtual flash.

```sh
python3 -B "$layer/tools/sizecheck.py" --layout
python3 -B -m unittest discover -s "$layer/tools" -v
bash "$layer/recipes-phosphor/configuration/tests/verify.sh"
```

To check a compiled device tree separately, run
`bash "$layer/recipes-kernel/linux/check-dtb.sh" "$dtb" "$kernel_config"`
with `fdtget` installed. The kernel configuration argument is optional.

## What is enabled

- The only active sensor is QEMU's TMP105 at I²C bus 7, address `0x4d`.
  The Linux LM75A driver, Entity Manager and dbus-sensors use one static
  fixture. This temperature has no physical board counterpart.
- The image requests phosphor-pid-control, x86-power-control, obmc-ikvm
  and bmcweb with KVM to measure their space requirements. The image
  masks their services and the bmcweb socket after package installation.
  Fan outputs, power and reset control, remote KVM and Redfish are inactive.
- The device tree leaves the host flash, network interfaces, GPIO, PWM,
  video capture and USB gadget paths disabled. This profile omits the
  web dashboard, virtual media and external IPMI. It produces a static
  flash image without a firmware-update archive.

## Flash limits

The [static image class](../../meta-phosphor/classes/image_types_phosphor.bbclass)
and the board device tree must agree on every boundary.

| Region | Offset in KiB | Capacity in KiB |
| --- | ---: | ---: |
| U-Boot | 0 | 384 |
| Erased environment | 384 | 128 |
| Kernel FIT with device tree and initramfs | 512 | 4,352 |
| XZ-compressed SquashFS | 4,864 | 23,808 |
| JFFS2 overlay | 28,672 | 4,096 |

The final image is padded to 33,554,432 bytes. Check the size of every
component and its position in the assembled image. A layout report alone
cannot prove that the system fits. The size and boot checks do not
authenticate firmware or establish hardware compatibility.

## Before any hardware trial

Establish independent recovery and a verified backup of the board's own
flash, including per-board identity and network data. Confirm the NOR part,
straps, DRAM setup, I²C buses, fan tachometer and PWM mapping, fail-safe
cooling, host power signals and polarities, Ethernet routing, VGA capture
and USB HID wiring. A hardware profile will need its own configuration
and validation. Removing the service masks alone is unsafe.
