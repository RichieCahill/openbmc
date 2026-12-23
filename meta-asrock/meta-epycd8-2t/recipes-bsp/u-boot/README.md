# EPYCD8 board lab boot memory

**QEMU only.** The board profile uses the ASPEED 2019.04 SDK build
target with a [board-specific patch](u-boot-aspeed-sdk/0003-Align-EPYCD8-DDR4-and-ECC.patch).
The existing network and panel profiles keep their earlier DRAM behavior.
The ordinary Linux memory node describes physical capacity. U-Boot fixes
up the kernel's copy with the available size before handing over control.

## What came from the factory image

Offsets refer to the extracted 32 MiB EPYCD8 02.20.00 update, SHA-256
`37f3764a2a3e73d2892ed3f066ad3bbbb68acbf763aa9eb8909b017952cb896e`.
No vendor binary is needed for builds or tests.

- The four 17-word timing tables occupy `[0x360, 0x470)`. The DDR4 path
  at `0x1224` selects the final table at `0x42c`, including the `0x101`
  value for MCR30. The SDK evaluation board selects a Hynix-specific
  `0x501` setting and slower memory clock under the DDR4 strap.
- The M-PLL sequence at `0x940–0x96c` selects `0x93002400` or
  `0x930023e0` using the clock strap. The board build uses these existing
  SDK paths and retains training and capacity detection. The compiled
  [bootloader check](../../tools/bootmemory.py) compares the timing tables
  and the early initialization region `[0x474, 0xf44)` against their
  factory digests. The latter ends before the first table-relative address
  calculation. A change to the SDK's assembly requires a fresh comparison.
- The factory sequence at `0x1f68–0x1fe0` sets MCR04 bits 7 and 11, writes
  `0x0d200000` to MCR54, requests a scrub with MCR70 `0x221`, clears error
  status and selects automatic scrubbing with `0x400`. The vendor kernel
  command line limits usable memory to 210 MiB.

The board profile uses a single 256 MiB memory node in U-Boot. A capacity
mismatch stops startup. The ECC sequence runs on the SRAM stack before
relocation, after the early fan request. Register readback failures, a
failed scrub or a timeout stop the handoff. The five-second timeout depends
on the bootloader timer and does not cover the earlier assembly training.

## RAM budget

The SDK counts MCR54 as an inclusive upper MiB index. A 210 MiB index
therefore covers 211 MiB. Linux receives at most the factory's 210 MiB.
The available ECC range is also bounded by the detected memory minus the
VGA aperture, allowing one ECC byte per eight data bytes. Linux's reusable
40 MiB video buffer comes out of its own budget.

| VGA reservation | MCR54 | ECC range | Linux receives |
| --- | --- | --- | --- |
| 8 or 16 MiB | `0x0d200000` | 211 MiB | 210 MiB |
| 32 MiB | `0x0c600000` | 199 MiB | 199 MiB |
| 64 MiB | `0x0a900000` | 170 MiB | 170 MiB |

QEMU's AST2500 memory controller fixes the VGA reservation at 64 MiB and
reports successful ECC tests. The board harness checks the U-Boot report,
Linux's 174080 KiB total, ramdisk and device tree placement, and assignment
of the 40 MiB pool to the video driver. It rejects overlapping ranges.
The monitor independently checks the memory controller lock, ECC enable,
protected range, scrub completion and automatic scrubbing.
Run these additional checks from the layer directory with a host C compiler.

```sh
python3 -B recipes-bsp/u-boot/tests/test_dram.py
python3 -B tools/test_bootmemory.py
```

The host test injects a wrong capacity, invalid VGA sizes, controller
write failures, scrub failure and a timeout into the patched C routine.
The emulator cannot verify physical memory timing or ECC correction. A
bench trial still needs a verified recovery path and independent cooling.
Check actual straps, installed DRAM, cold and warm boots, sustained memory
load, ECC error reporting and video capture before using this on hardware.
