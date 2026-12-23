# EPYCD8 hardware update policy

The hardware image accepts a signed split archive for the same machine,
BMC purpose and hardware profile. Give this profile its own signing key.
Use a unique, increasing release number in each hardware build.

```bitbake
EPYCD8_HARDWARE = "1"
VERSION_ID:pn-os-release = "1.6.4"
```

The [build check](os-release.bbappend) requires three decimal components
from 0 to 4294967295, without signs, leading zeros or suffixes. Yocto
writes the unquoted value to `usr/lib/os-release`. Its manifest generator
uses the same value for `version`. Keep a signed release and its version
paired. Never relabel older contents with a newer version.

The [hardware activation patch](phosphor-software-manager/0004-Require-newer-EPYCD8-hardware-releases.patch)
calls the [release check](phosphor-software-manager/epycd8-release.hpp)
after signature and profile verification, before any staging. The static
initramfs mounts the running SquashFS under `/run/initramfs/ro` and keeps
it there when switching roots. The updater reads `usr/lib/os-release` from
that mount to avoid relying on the writable overlay. Each file must have
a single well-formed version. The requested version must agree with the
authenticated manifest. The target must compare strictly greater as a
numeric triplet. Missing, unreadable, duplicate, malformed, overflowing,
equal or older releases fail activation. The QEMU profiles retain their
existing version rules.

## Host power and bootloader protection

Use a maintenance window with stable AC power. Shut down the host, keep
the BMC on standby power and leave the physical power button alone.
A BMC running 1.6.4 checks the debounced host power signal before
staging and again after copying all four signed files. A kernel interlock
rejects a busy panel or unknown power state and blocks remote starts and
cycles from publication until cancellation or BMC restart. The physical
buttons still work. The [shutdown updater](../initrdscripts/obmc-phosphor-initfs/0002-Interlock-EPYCD8-hardware-flash.patch)
rechecks the interlock before each changed partition. A late failure
can leave the previous version installed even after Redfish reported
successful staging. Confirm the running version after reboot.

Ordinary updates skip the bootloader when the payload matches the start
of the installed U-Boot partition. They leave the entire writable
partition untouched, including the thermal trip latch. A bootloader
change requires separate approval **before upload**. Approval never
waives signature, machine, profile, release or host power checks.

1. Verify the release offline using an independently trusted public key.
   Check the expected release and review the bootloader change. Use the
   verified `uboot_sha256` value for the exact signed `image-u-boot` bytes.

   ```sh
   python3 ../../tools/updatecheck.py --profile hardware "$archive" "$public_key"
   ```

2. With Redfish `ConfigureManager` privileges, use the manager's
   `Actions.Oem` targets over verified HTTPS. POST to
   `#EPYCD8.ApproveBootloader` with `Version` set to the target release
   and `SHA256` set to the 64-character payload digest. Keep the archive
   and digest together. The SHA-256 of the entire archive is a different
   value. A successful request returns HTTP 204.
3. Upload the original signed split archive using Redfish UpdateService.
   With `OnReset`, check `Oem.EPYCD8.UpdatePending` and restart the BMC
   when ready. The [publisher](phosphor-software-manager/epycd8-update)
   consumes approval when staging. The shutdown updater recomputes
   the digest and checks the matching approval before the first erase.
4. To withdraw an unused approval or pending update **before restarting
   the BMC**, POST `{"Confirm":true}` to `#EPYCD8.CancelUpdate`. Check
   that `UpdatePending` is false. Cancellation atomically withdraws the
   pending directory before unlocking the panel. It can also clear a
   lock left by an interrupted publisher. Retry an HTTP 409 conflict
   only after the current operation has finished and the cause is clear.
   Once flashing starts, do not interrupt power.

The approval and pending set live in RAM and expire on BMC restart.
An administrator with a local BMC root shell can use the equivalent
`epycd8-update approve-uboot VERSION SHA256` and `epycd8-update cancel`.
No root shell is needed for the Redfish procedure.

These protections apply to an **already running** guarded updater.
They cannot protect the initial installation or an update from an older
version without these controls. This is a single-bank design. Power loss,
a physical power-on during programming or an error after the first erase
can still leave a partial update. There is no automatic rollback or
protection against an external writer, a compromised signer or a
privileged process replacing the updater.

## Tests

Run the host checks from this directory with Python 3 and a C++23
compiler. Set `CXX` if the compiler is outside the default search path.

```sh
python3 -B -m unittest discover -s tests -v
python3 -B -m unittest discover -s ../initrdscripts/tests -v
```

Use two independently built, same-key hardware releases in disposable
VMs. Start from a release containing both new interlocks. Exercise
Redfish multipart update with `OnReset`. An increasing release with the
same bootloader should stage and boot with the host off. Check that
cancellation removes the pending set and releases the panel. Test
host-on rejection at activation, then independently change host power
after staging and check for a refusal at shutdown. Test a changed
bootloader with missing, wrong and correct approvals.

Submit intact signed downgrade and same-version archives in fresh VMs.
Require failed activation and a task exception for each. Restart,
confirm the original version, compare all bytes outside the writable
partition and check that no flash operation ran. Test a damaged signature
separately so a signature failure cannot stand in for downgrade rejection.
