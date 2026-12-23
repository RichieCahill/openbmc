# EPYCD8 hardware update policy

The hardware image accepts a signed split archive for the same machine,
BMC purpose and hardware profile. Give this profile its own signing key.
Use a unique, increasing release number in each hardware build.

```bitbake
EPYCD8_HARDWARE = "1"
VERSION_ID:pn-os-release = "1.6.2"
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

This protects updates through the running OpenBMC updater. It has no
hardware monotonic counter or protection against an external writer, a
compromised signer or a privileged process replacing the updater. It
does not add automatic rollback or a second flash bank.

## Tests

Run the host checks from this directory with Python 3 and a C++23
compiler. Set `CXX` if the compiler is outside the default search path.

```sh
python3 -B -m unittest discover -s tests -v
```

Use two independently built, same-key hardware releases in disposable
VMs for the integration test. Exercise Redfish multipart update with
`OnReset`. Check that 1.6.2 to 1.6.3 succeeds and reports the new
version after a BMC restart. Submit an intact signed 1.6.2 archive to
1.6.3, then test an intact same-version archive in a fresh VM. Require
failed activation and a task exception for each. Restart, confirm the
original version, compare all bytes outside the writable partition and
check that no flash operation ran. Test a damaged signature separately
so failure of the signature check cannot stand in for downgrade rejection.
