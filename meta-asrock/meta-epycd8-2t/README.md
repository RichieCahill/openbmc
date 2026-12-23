# ASRock Rack EPYCD8-2T OpenBMC bring-up

**Experimental. No production-ready image.** All lab builds are for QEMU
only. The separate [hardware profile](#experimental-hardware-profile)
has no confirmed physical boot. Never submit these images to a vendor updater.
This experimental machine models an AST2500 with 256 MiB of RAM and
32 MiB of SPI NOR. It uses the OpenBMC ASPEED bootloader and kernel.
The EVB bootloader, memory initialization and peripheral routing have
not been validated on an EPYCD8-2T. No ASRock firmware file is required.

Use the [board lab](#board-lab) for offline provisioning, KCS and LAN IPMI,
factory-derived memory settings, early fan requests and named sensors.
It includes the [panel lab](#panel-lab) and all [full lab](#full-lab)
features. Use the full lab by itself to exercise boot, Ethernet, browser and
Redfish login, cooling requests, temperature monitoring, host power,
KVM and signed BMC updates together. The original offline and
[network](#network-lab) builds remain available for regression tests.
The default build is offline.

## Experimental hardware profile

**No EPYCD8-2T hardware boot has been verified.** The hardware profile
replaces the factory flash layout, including both AMI configuration regions.
Keep it off a production board. It is a raw 32 MiB BMC image for controlled
bring-up, incompatible with AMI's web flasher and HPM.1. Read the
[hardware prerequisites](#before-any-hardware-trial) first.

This profile includes Ethernet, HTTPS login, Redfish, browser KVM, host and
LAN IPMI, full-duty fan control, onboard sensor support, panel control and
signed updates. The following protections apply together.

1. The hardware device tree, inventory and root filesystem omit the QEMU
   TMP105 at bus 7 address `0x4d` and its polling service. The chassis is
   `EPYCD8_2T`. Physical sensor routes remain candidates. The DIMM mux
   wiring and temperature readings are still unverified.
2. [Cooling readiness](recipes-phosphor/fans/README.md#hardware-supervisor)
   is single-use, expires after four seconds and becomes invalid when
   power changes. Starts require two good samples of PWM0–3 settings,
   reset state and pin routing while the host is off. Fan
   headers may be unpowered then. While running, primary tachs and CPU
   temperature must also be healthy. A cycle needs fresh checks for each phase.
   Physical buttons bypass this interlock. Controller settings cannot
   prove airflow.
3. The [panel driver](recipes-phosphor/chassis/README.md) checks power-good
   for stability and waits for a held button to be released before newly
   routing it. A rejected request is never queued for later.
4. The independent thermal service monitors the four primary tachs and
   CPU TSI. It flags missing or slow fans below 100 RPM after 15 seconds
   of spin-up. Five consecutive valid CPU readings at or above 95 °C
   trigger one graceful shutdown request. Missing readings alone do not
   shut down the host. The host OS can ignore the request. The kernel
   continues to request full duty. The trip remains on writable flash
   through reboot and normal updates until an operator inspects cooling
   and [acknowledges the trip](recipes-phosphor/interfaces/README.md).
   The [separate Linux watchdog](host/README.md) runs on the EPYC host
   and needs its own installation. Maintain independent cooling.
5. A valid dedicated MAC takes priority. If the environment and EEPROM
   cannot supply one, U-Boot signals Linux to select a locally administered
   address generated once per private image. The link file is retained by
   signed updates. Never clone a personalized image onto a second machine.
6. The [updater](recipes-phosphor/flash/README.md) checks the signature,
   `org.openbmc.EPYCD8.Hardware.Static32V1` and a strictly increasing
   numeric `X.Y.Z` release against the running read-only filesystem.
   The new updater requires a stable host-off signal before staging and
   again before each erase. A changed bootloader requires a separate
   administrator approval tied to its version and SHA-256. Direct writes
   bypass the updater. There is no second bank.
7. The web and Redfish administrator starts with an individual password.
   Five PAM failures within five minutes lock the account for 60 seconds.
   An independent [LANplus limit](recipes-phosphor/ipmi/README.md) counts
   failed or abandoned challenges per IPMI user on the same schedule.
   Lost packets can cause a temporary pause. Use a separate IPMI-only
   Operator and an isolated network. Login limits and full-duty requests
   cannot guarantee safety or availability.

### Build and check in a VM

Use a fresh build directory with the same dependencies as the
[board lab](#board-lab). The example creates a disposable key and two
versions of the current source to exercise the updater. Version 1.5.99 is
only a test fixture. Previously built 1.6.3 lacks the new interlocks.
For real releases, protect a dedicated hardware key offline and reuse it
for subsequent releases. Pin its public half independently. Never share
the hardware key with a lab profile.

```bash
layer="$PWD/meta-asrock/meta-epycd8-2t"
trial=$(mktemp -d "$HOME/epycd8-trial.XXXXXXXX")
openssl genpkey -algorithm RSA -pkeyopt rsa_keygen_bits:3072 -out "$trial/Hardware.priv"
chmod 600 "$trial/Hardware.priv"
key="$trial/Hardware.pem"
openssl pkey -in "$trial/Hardware.priv" -pubout -out "$key"
. setup epycd8-2t "$trial/build"
for version in 1.5.99 1.6.4; do
    cat >conf/hardware.conf <<CONFIG
EPYCD8_HARDWARE = "1"
SIGNING_KEY = "$trial/Hardware.priv"
VERSION_ID:pn-os-release = "$version"
CONFIG
    bitbake -R conf/hardware.conf obmc-phosphor-image || break
    cp -a tmp/deploy/images/epycd8-2t "$trial/$version"
done
first="$trial/1.5.99"
latest="$trial/1.6.4"
archive=obmc-phosphor-image-epycd8-2t.static.mtd.tar
python3 -B "$layer/tools/sizecheck.py" "$latest"
bash "$layer/recipes-kernel/linux/check-dtb.sh" --hardware "$latest/aspeed-bmc-asrock-epycd8-2t.dtb"
python3 -B "$layer/tools/updatecheck.py" "$latest/$archive" "$key" --profile hardware
check="$layer/tools/redfishcheck.py"
python3 -B "$check" "$latest" "$key" --hardware
python3 -B "$check" "$first" "$key" --hardware --eeprom absent --update "$latest/$archive"
python3 -B "$check" "$latest" "$key" --hardware --update "$first/$archive"
python3 -B "$check" "$first" "$key" --hardware --update "$latest/$archive" --reject-test
for test in running late-start cancel boot-blocked boot-approved trip actions; do
    python3 -B "$layer/tools/safetycheck.py" "$first/$archive" \
        "$latest/$archive" "$key" "$test" || break
done
```

The VM uses a private network namespace, generated credentials and
emulated buttons. QEMU lacks PWM readback. Expect HTTP 409 on a start
request and released outputs. The test then simulates an independent
physical start, waits for tach and temperature alarms, checks that a
power cycle is refused and observes a graceful shutdown pulse. An update
must boot, retain the login and address, and pass management checks again.
A downgrade or damaged signature must leave every byte outside rwfs
unchanged. A KVM handshake cannot verify physical video or keyboard input.

The generic build output has locked logins. To create one private trial
image, choose a certificate name matching the intended management DNS
record and use a new directory under an owner-only parent. Provisioning
does not configure DNS or reserve a DHCP address.

```bash
python3 -B "$layer/tools/boardprovision.py" "$latest/$archive" "$key" \
    "$trial/private" --hardware --hostname epycd8-2t
```

Protect `EPYCD8-2T-EXPERIMENTAL.mtd`, `admin.json` and the signing key.
Use `cert.pem` to verify HTTPS. Root stays locked. The personalized raw
image contains secrets. For subsequent in-system updates use a newer
signed `.static.mtd.tar` with the same hardware identity and signing key.
Keep the raw image out of the update API.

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
Bash, curl, tar, patch, sha256sum and a C++23 compiler. It fetches four source
archives pinned by revision and checksum. The Python tests include a
paused QEMU instance with an empty virtual flash.

```sh
python3 -B "$layer/tools/sizecheck.py" --layout
python3 -B -m unittest discover -s "$layer/tools" -v
python3 -B "$layer/recipes-phosphor/initrdscripts/tests/test_update.py" -v
bash "$layer/recipes-phosphor/configuration/tests/verify.sh"
```

To check a compiled device tree separately, run
`bash "$layer/recipes-kernel/linux/check-dtb.sh" "$dtb" "$kernel_config"`
with `fdtget` installed. The kernel configuration argument is optional.

## Full lab

Build a [pair of signed versions](#build-a-pair-of-signed-versions)
in a fresh directory using the instructions below. In the generated
configuration replace `EPYCD8_NETWORK = "1"` with `EPYCD8_FULL = "1"`.
This enables networking and selects the browser dashboard. The standard
webui-vue recipe needs network access to install npm dependencies.
Use a separate signing key for each profile. They share the same machine
identifier. The signed `CompatibleName` distinguishes the full lab
(`org.openbmc.EPYCD8.QEMU.Full.Static32V1`) from the limited network
lab (`org.openbmc.EPYCD8.QEMU.Network.Static32V1`). Each new updater
requires exactly one matching value. Older installations lack this check.
Rebuild both lab versions when migrating from untagged fixtures.

Use the same `first`, `key` and `update` paths as in
[the network test](#try-the-api-and-test-an-upgrade). Run the following
from the build shell after defining those variables.

```bash
bash "$layer/recipes-kernel/linux/check-dtb.sh" --full "$first/aspeed-bmc-asrock-epycd8-2t.dtb"
python3 -B "$layer/tools/updatecheck.py" "$update" "$key" --profile full
python3 -B "$layer/tools/bootcheck.py" --power-cycle "$first"
python3 -B "$layer/tools/pincheck.py" "$first"
python3 -B "$layer/tools/redfishcheck.py" "$first" "$key" --full --eeprom valid --update "$update"
python3 -B "$layer/tools/redfishcheck.py" "$first" "$key" --full --eeprom valid --static-ip --update "$update"
python3 -B "$layer/tools/redfishcheck.py" "$first" "$key" --full --update "$update" --reject-test
python3 -B "$layer/tools/redfishcheck.py" "$first" "$key" --full --serve
```

The last command prints a loopback HTTPS address, the certificate
fingerprint and the path to a private curl configuration. Use the
password after `labadmin:` inside the quoted string to log in as
`labadmin`. Verify the certificate fingerprint before entering it.
Ctrl-C ends the VM and removes its private working copy. A bare image
has no shared login. A physical installation needs separate provisioning.

To reuse a tested VM password, create a private directory outside the
checkout. The first command below that starts a VM writes the password
only after the checks pass. The second starts a fresh VM on the same
signed base and provisions the saved password.

```bash
private=$(mktemp -d "$HOME/epycd8-login.XXXXXXXX")
python3 -B "$layer/tools/redfishcheck.py" "$first" "$key" --full --save-login "$private/login.json"
python3 -B "$layer/tools/redfishcheck.py" "$first" "$key" --full --login "$private/login.json" --serve
```

The optional file contains a **plaintext lab password** and the SHA-256
digest of the signed base archive. The tool requires a 0700 directory and
a 0600 file owned by the caller, refuses links and never overwrites a file.
Keep it private. Every new VM has a fresh TLS certificate and a randomly
generated local unicast MAC address. A restart inside that VM must preserve
both. This procedure cannot restore a physical BMC account or its settings.

### Dedicated Ethernet

The [EPYCD8 family manual, p. 3](https://download.asrock.com/Manual/EPYCD8.pdf#page=9)
lists a dedicated RTL8211E on both EPYCD8 and EPYCD8-2T. The shared
LAN1 NC-SI path is separate. The lab binds only the dedicated path.
The factory firmware selects `eth1` for NC-SI and initializes the MACs
in controller order. Routing the first MAC at `0x1e660000` to the
dedicated port is a working assumption pending board measurements.

In the ASRock 02.20.00 image, U-Boot selects I²C bus 7 at file offset
`0x2699c`. The controller table at `0x26d38` and read at `0x3c20`
place six-byte addresses in two slots at slave `0x51`, with two-byte
offsets `0x3f80` and `0x3f88`. The lab bootloader honors an explicit
valid `ethaddr`, otherwise reads only the first slot. It never saves
the environment or writes the EEPROM. A missing or invalid address
leaves the standard random fallback available.

The Linux driver discovers the PHY across the integrated MDIO bus.
The ASPEED bootloader uses the same clock delay taps as the vendor
initialization. On this MAC only, the RTL8211E driver leaves the
PHY delay selection intact. This is a candidate timing configuration.
Only hardware tests at different link speeds can establish signal quality.

Use `--eeprom valid` to attach a synthetic 16 KiB EEPROM to the VM.
The test places unrelated addresses at zero and the second slot,
omits the Linux MAC override, then checks U-Boot, the kernel, Redfish
and the RTL8211E driver on every boot. For each of `absent`, `erased`,
`zero` and `multicast`, it requires the bootloader fallback and seeds
a private Linux MAC to keep the VM reachable. Omitting `--eeprom`
retains the original overlay-only harness for older lab builds.

```bash
for scenario in absent erased zero multicast; do
    python3 -B "$layer/tools/redfishcheck.py" "$first" "$key" --full --eeprom "$scenario" || break
done
```

DHCP is the default. With `--static-ip` the private guest uses
`10.0.2.15/24` on QEMU's isolated network. The harness requires
Redfish to report DHCPv4 off and a static address at the expected mask.
This is a separate test configuration. It makes no changes to the
workstation, a physical BMC or the distributed root filesystem.

### Front-panel pin ownership

Factory callbacks use D1 for the power request, D3 for reset and AB1 for
power-good. D0 and D2 appear to be the corresponding panel inputs. The
factory toggles pass-through and temporarily drives a request low before
releasing it. AB3 also occurs in an SMI path. Avoid treating it as a
dedicated power-off pin.

The EVB bootloader normally selects SD2 on these same D pads. The board
build omits that EVB slot assignment. `pincheck.py` samples the virtual
SCU and GPIO direction at reset, U-Boot, kernel handoff and OpenBMC.
It rejects SD2 selection, output ownership of D0–D3 and changes to the
pass-through bits. The EVB starts with pass-through clear. This check
cannot prove panel operation, exclude transients or validate output
polarity. The standard full lab retains its isolated gpio-sim feedback.
The [panel lab](#panel-lab) exercises the actual controller interfaces.

### What the full checks cover

- U-Boot verifies the FIT hashes. Linux boots from the 32 MiB flash.
  The Ethernet check requires a link, a DHCP lease or the selected static
  address, and authenticated HTTPS. The kernel config check requires the
  FTGMAC100 and Realtek PHY drivers. Real PHY routing and the installed
  board's EEPROM contents still need verification.
- The login test fetches the dashboard and its JavaScript bundle,
  creates a session, opens the KVM WebSocket, reads the VNC greeting
  and closes the session. Video capture and USB HID are configured.
  There is no host display or USB host in this test.
- The [sensor configuration](recipes-phosphor/configuration/README.md)
  maps four fans. Redfish must expose four 100% requests, eight tach
  entries, ten ADC inputs and the virtual TMP105. QEMU provides no fan
  rotation or NCT6779D. The CPU and board temperature inputs are
  candidates. The DIMM muxes still need identification. The temperature
  cycle exercises the TMP105 only.
- The host power test operates x86-power-control via Redfish. It waits
  for the simulated host to report ready and checks power-on, reset,
  POST and power-off with both serial feedback and Redfish state.
  The six `SIM_*` lines belong to Linux gpio-sim. They cannot switch
  a motherboard. Check the fixture separately with
  `python3 -B "$layer/recipes-phosphor/chassis/tests/test_feedback.py" -v`
  on a host with a C compiler and libsystemd development files.
- Before boot the harness checks the SquashFS for service enable links
  and rejects masks for fan control, power, KVM, the web service or
  sensor daemons. It checks the same links in a proposed full upgrade.
  The update tests repeat the runtime checks after reboot.
  SSH, remote IPMI, host KCS and a physical recovery procedure remain
  outside these tests. There is no automatic rollback.

## Board lab

**For QEMU only.** This profile can drive real pins and overwrites the
factory flash layout. Keep it off the motherboard. The harness only opens
loopback network ports and private emulator sockets.

Follow [the signed build procedure](#build-a-pair-of-signed-versions) in
a fresh directory with a separate key. Replace the network setting there
with these three lines. Keep the signing key and version settings.

```bitbake
EPYCD8_FULL = "1"
EPYCD8_PANEL = "1"
EPYCD8_BOARD = "1"
```

The signed compatibility name is `org.openbmc.EPYCD8.QEMU.Board.Static32V1`.
Keep the private signing key offline between builds. Updates require the
same signer and profile. Use the split tar for updates. The personalized
raw image contains private data and is never an update payload.

### Provision a private VM

The generic image ships with locked accounts. The offline tool verifies
the signed archive against an independent public key, requires an empty
writable partition and adds only a private JFFS2 overlay. It generates a
fresh password for `bmcadmin`, a self-signed TLS certificate and key,
and a per-instance seed for IPMI password storage. The image omits the
PAM sample credentials. Root remains locked. The administrator has web
and Redfish access. To enroll an IPMI user, create a separate Operator
with account type `IPMI` through Redfish after authenticating as the
administrator. Use a different password of at most 20 ASCII characters.

Use the same `first`, `key` and `update` paths as in
[the network test](#try-the-api-and-test-an-upgrade). The following optional
command keeps the result in a new directory under a private, user-owned
parent with mode 0700. The path must be free of symlinks.

```bash
private=$(mktemp -d "$HOME/epycd8-private.XXXXXXXX")
python3 -B "$layer/tools/boardprovision.py" \
    "$first/obmc-phosphor-image-epycd8-2t.static.mtd.tar" "$key" "$private/unit"
```

Keep `admin.json` (plaintext password and image digest) and `board-lab.mtd`
(32 MiB image containing the TLS private key) private. Pin `cert.pem` on
the client. The TLS subject defaults to 127.0.0.1. Use `--hostname` with
a DNS name or IP address when preparing another isolated VM.

### Exercise the combined image

Install the [full lab](#full-lab) tools, Python 3.12 or newer, iproute2
and ipmitool with LANplus cipher suite 17 support. Run as an ordinary
Linux user with unprivileged user and network namespaces available.
The harness uses the same provisioning code in a temporary directory
for each test and emulates a valid EEPROM on the dedicated port.

The VM and clients run in a fresh namespace with only the loopback
interface. This permits UDP replies on the forwarded IPMI port while
keeping the VM off external networks. Restricted libslirp 4.9.7 discards
these replies. If isolation fails, the harness stops before boot. To
keep a VM running for a browser session, use `--board --serve` in place
of the update options. Only that mode relays HTTPS to host loopback.

```bash
bash "$layer/recipes-kernel/linux/check-dtb.sh" --board "$first/aspeed-bmc-asrock-epycd8-2t.dtb"
python3 -B "$layer/tools/updatecheck.py" "$update" "$key" --profile board
python3 -B "$layer/tools/redfishcheck.py" "$first" "$key" --board --update "$update"
python3 -B "$layer/tools/redfishcheck.py" "$first" "$key" --board --update "$update" --reject-test
```

- The host test sends Get Device ID to the KCS3 bridge at the configured
  LPC base `0xca2`. QEMU needs help selecting command and data accesses.
  The guest produces the acknowledgements and IPMI reply. No physical
  host, x86 I/O cycles or IRQ routing are tested.
- The [network test](tools/boardcheck.py) uses authenticated HTTPS to
  provision a separate IPMI-only Operator through Redfish AccountService.
  It checks IPMI 2.0 Get Device ID, the initial sensor repository count
  and chassis power status over LANplus. The dynamic SDR provider loads
  the sensor list on the first request, including after a reboot. The
  test also reads the full sensor records and checks the virtual TMP105.
  The VM has 23 full sensors and two locator records. Its ADC values
  can trip the standby and battery thresholds. These are simulated
  voltages and must never be used to adjust the physical board limits.
  It keeps that password out of command arguments and logs. The test
  checks both accounts again after reboot without re-enrolling either.
- The [boot checks](recipes-bsp/u-boot/README.md) compare compiled code
  with factory data and verify the ECC range, Linux RAM and video
  reservation. QEMU skips real DRAM training.
- The [cooling checks](recipes-phosphor/fans/README.md) cover the early
  full-duty request, kernel register guard and SoC watchdog. QEMU lacks
  PWM readback. Independent cooling and physical tach checks remain essential.
- The [sensor mappings](recipes-phosphor/configuration/README.md) cover
  ten voltage rails and four read-only temperature inputs. DIMM switch
  routing is recorded for bench validation. The real shared bus stays
  untouched until ownership and safe arbitration are established.

The stock QEMU AST2500 ROM mirror can retain the original bootloader
after a warm restart. Cold-launch the updated flash in a new process
before claiming execution of a changed U-Boot. See
[the recovery requirements](#before-any-hardware-trial). There is no
automatic rollback or guarantee of physical board operation.

## Panel lab

**Run only in a disposable AST2500 VM.** This build can drive physical
pins if flashed. It uses a separate key and signed compatibility name
`org.openbmc.EPYCD8.QEMU.Panel.Static32V1`. Keep the full lab for
comparisons. Never install the panel image on a live board.

Follow [the signed build procedure](#build-a-pair-of-signed-versions)
in a separate directory with a fresh key. Replace the network setting
in that procedure with these two lines.

```bitbake
EPYCD8_FULL = "1"
EPYCD8_PANEL = "1"
```

With the same shell variables as the full lab, run

```bash
bash "$layer/recipes-kernel/linux/check-dtb.sh" --panel "$first/aspeed-bmc-asrock-epycd8-2t.dtb"
python3 -B "$layer/tools/pincheck.py" "$first" --held D0
python3 -B "$layer/tools/pincheck.py" "$first" --held D2
python3 -B "$layer/tools/updatecheck.py" "$update" "$key" --profile panel
python3 -B "$layer/tools/redfishcheck.py" "$first" "$key" --panel --eeprom valid --update "$update"
python3 -B "$layer/recipes-kernel/linux/tests/test_handoff.py"
python3 -B "$layer/recipes-phosphor/chassis/tests/test_panel.py"
```

The last two checks use a native C compiler and a C++20 compiler. They
exercise the driver with injected I/O failures and the power service
against private files. The VM test connects Redfish to x86-power-control
and the [kernel driver](recipes-kernel/linux/linux-aspeed/0005-EPYCD8-front-panel-handoff.patch).
It polls the emulated SCU and GPIO registers over a private QMP socket.
Only the VM harness supplies D0, D2 and AB1. The harness checks short
pulses, forced shutdown with and without host feedback, and HTTP 409
with no pulse while the power button is held. It never infers reset completion from
a pulse or fabricates POST feedback.

### Button routing and timing

The factory 02.20.00 power-on, soft-off and reset callbacks temporarily
disconnect one pass-through pair, drive low for one second, write high,
return to input and restore the route. The driver reserves D0–D3 and
selects GPID0 and GPID2 at probe. The GPIO ranges deliberately exclude
those four pads from automatic GPIO mux changes. The pinctrl state
owns them while the GPIO descriptors control direction and data.

At startup the driver checks each disconnected pair before connecting it.
A held or unreadable button blocks probe and leaves the routes alone.
The two `--held` boots check for this refusal and unchanged register
snapshots. Releasing the button alone does not retry probe. Remote power
requires a new probe or a BMC reboot with the buttons released.
An already connected button keeps its route, even when held at boot.

The driver preserves the initial bank-wide selection. If SCU70 bit 21
is set, it requires individual routing for the other pairs before
clearing that bit through SCU7C. With the bit clear, as on QEMU's EVB,
only the selected SCU8C bit changes. The driver leaves D4–D7, unrelated
pull-downs and AB3 alone. It does not copy the factory's bank-wide
startup configuration or its unverified SMI-related shutdown request.

| Request | Temporary output | Release policy |
| --- | --- | --- |
| Power on or graceful shutdown | D1 | One second |
| Reset | D3 | One second |
| Forced shutdown | D1 | Factory fallback only. Sample AB1 after six seconds, then every second through nine. Release by the ten-second timer even if AB1 stays high. |

The driver refuses overlapping requests, a held input, inconsistent
power-good or unexpected mux state. Kernel work releases the line
independently of the requesting process. A cleanup error blocks later
commands. This is a software timer. Kernel hangs, reset during a pulse
and electrical faults can defeat it. The service samples AB1 every
125 ms. An unresponsive host stays reported on. A power cycle waits
12 seconds after power loss before requesting a restart.

QEMU does not model the electrical path from the physical button to
the host. Check actual input levels, external pulls, contention, reset
behavior and pass-through before and during Linux startup on a
recoverable bench system. A button pressed during a remote pulse may
be missed while its route is disconnected.

## Offline profile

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

## Network lab

The opt-in build uses the AST2500 EVB's first Ethernet MAC and DHCP.
QEMU forwards a random port on `127.0.0.1` to guest TCP 443 and restricts
outbound traffic. The test has no remote host argument. It never connects
to a physical BMC or changes a host firewall. QEMU can warn that the second
MAC has no peer. It stays disabled in Linux.

Use Redfish for the BMC version, Ethernet status, virtual temperature,
firmware inventory and BMC updates. The browser dashboard, SSH, network
IPMI, remote KVM, physical sensors, PWM and host power/reset are unavailable.
The real board's management port, PHY, pin routing and MAC provisioning
still need independent verification.

### Build a pair of signed versions

Start at the checkout root in a fresh shell. Generate an RSA key once in
a private directory outside the checkout. Keep the private key out of
source control, downloads and deployed images. Future updates must use the
same key as the installed lab image. Keep its public half independently
of the firmware to be verified. Use an isolated lab key for this test.

```bash
layer="$PWD/meta-asrock/meta-epycd8-2t"
lab=$(mktemp -d "$HOME/epycd8-lab.XXXXXXXX")
openssl genpkey -algorithm RSA -pkeyopt rsa_keygen_bits:3072 -out "$lab/NetworkLab.priv"
chmod 600 "$lab/NetworkLab.priv"
openssl pkey -in "$lab/NetworkLab.priv" -pubout -out "$lab/NetworkLab.pem"
. setup epycd8-2t "$lab/build"
for version in 1.0.0-lab1 1.0.1-lab2; do
    cat >conf/network.conf <<EOF
EPYCD8_NETWORK = "1"
SIGNING_KEY = "$lab/NetworkLab.priv"
VERSION_ID:pn-os-release = "$version"
EOF
    bitbake -R conf/network.conf obmc-phosphor-image || break
    cp -a tmp/deploy/images/epycd8-2t "$lab/$version"
done
```

The updater requires the machine name `epycd8-2t`, BMC purpose and valid
signatures. The build rejects the published OpenBMC development key.
Use the signed split `.static.mtd.tar`. The 32 MiB raw flash exceeds the
30 MiB HTTP limit. ASRock ZIPs, motherboard BIOS updates, full-chip
images and replacements for the writable partition are unsupported.

### Try the API and test an upgrade

The host needs Python 3, OpenSSL, `unsquashfs`, `mkfs.jffs2` and
`qemu-system-arm` with user networking. Curl is useful for manual requests.

```bash
first="$lab/1.0.0-lab1"
key="$lab/NetworkLab.pem"
update="$lab/1.0.1-lab2/obmc-phosphor-image-epycd8-2t.static.mtd.tar"
bash "$layer/recipes-kernel/linux/check-dtb.sh" --network "$first/aspeed-bmc-asrock-epycd8-2t.dtb"
python3 -B "$layer/tools/updatecheck.py" "$update" "$key" --profile network
python3 -B "$layer/tools/redfishcheck.py" "$first" "$key" --update "$update"
python3 -B "$layer/tools/redfishcheck.py" "$first" "$key" --update "$update" --reject-test
python3 -B "$layer/tools/redfishcheck.py" "$first" "$key" --serve
```

Each run gets an independent temporary copy of the flash. Both root and
`labadmin` are locked in the distributed filesystem. The harness provisions
only `labadmin` in a private, root-owned JFFS2 overlay and generates a
per-VM TLS certificate. It keeps the NOR cleanmarkers needed for a clean
remount. The original deploy directory remains unchanged.

With `--serve`, run the printed curl command in another terminal. It uses
the verified certificate and an owner-only credential file. Change the
path in that command to explore the following resources.

- `/redfish/v1/Managers/bmc` reports the running firmware version.
- `/redfish/v1/Managers/bmc/EthernetInterfaces/eth0` reports link and address.
- `/redfish/v1/Chassis/EPYCD8_2T_QEMU/Sensors` lists the simulated sensor.
- `/redfish/v1/UpdateService` advertises the upload URI and firmware inventory.

Stop the VM with Ctrl-C. Its writable state and credentials are temporary
unless you explicitly saved a login.
Combine `--serve` with `--update` to inspect the upgraded VM.

### How installation works

1. The harness verifies the signed archive against the supplied public key,
   checks the partition limits, and confirms that anonymous access to
   UpdateService returns HTTP 401.
2. It sends a multipart HTTPS POST to the advertised `MultipartHttpPushUri`.
   The `UpdateFile` part contains the tar. The JSON `UpdateParameters` part
   targets `/redfish/v1/Managers/bmc` with `@Redfish.OperationApplyTime`
   set to `OnReset`.
3. HTTP 202 starts a task. Poll its `@odata.id` for `Completed` and `OK`.
   The updater verifies signatures and the profile before staging the
   complete set in RAM.
   A BMC `Manager.Reset` with `GracefulRestart` triggers the shutdown
   script to compare the three signed payloads to their flash ranges
   before the first erase. It skips equal payloads, writes and verifies
   only changes, and stops on a read or programming failure. The signed
   empty `image-rwfs` leaves the writable filesystem intact.
4. After reboot the test verifies the same certificate, MAC and login, DHCP,
   the new version in both Manager and firmware inventory, the shutdown
   confirmation, each expected write or skip and the signed partition
   bytes. The rejection test damages one signature in memory. For a
   separate compatibility test, `--profile-test` requires an archive
   carrying the opposite profile and a valid signature from the trusted
   lab key. Only use a disposable test fixture. Both tests require a
   failed task and verify the original version and all bytes outside
   the writable overlay after reboot.

This is single-bank flash. Staging a complete set protects against an
incomplete copy in RAM. A power cut during programming can still leave
the BMC unbootable. There is no automatic rollback or anti-downgrade
policy. These checks cover an already running OpenBMC installation.
They do not provide a migration path from the vendor firmware.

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

The 32 MiB OpenBMC layout overlaps both AMI configuration regions. A raw write
would destroy those copies. The signed update checks run only inside
OpenBMC and cannot protect against an external flash writer.

For an EPYCD8 running AMI 02.20.00, compare two independent full-chip
reads privately on the workstation. Keep the original untouched.

```bash
python3 -B "$layer/tools/backupcheck.py" "$first_read" "$second_read"
```

The checker reads regular files only. It requires distinct files with
identical 32 MiB contents, checks AMI headers and wrapped kernel and
root filesystem CRCs, and looks for JFFS2 node headers in both
configuration regions. It rejects the known vendor download and QEMU
layout. A match cannot prove independent reads, correct board identity,
complete configuration or a working restore. Store dumps offline and
privately. They may contain passwords, keys and network configuration.
Verify the programmer, voltage and a restore on a spare before any trial.

Establish independent recovery and a verified backup of the board's own
flash, including per-board identity and network data. Confirm the NOR part,
straps, DRAM setup, I²C buses, fan tachometer and PWM mapping, fail-safe
cooling, host power signals and polarities, Ethernet routing, VGA capture
and USB HID wiring. The hardware profile still needs physical validation.
Service availability in QEMU cannot establish electrical safety.
