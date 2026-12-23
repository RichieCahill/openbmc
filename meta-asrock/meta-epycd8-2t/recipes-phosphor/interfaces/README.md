# EPYCD8 maintenance over Redfish

Use the private image's pinned TLS certificate and a Redfish administrator.
The `bmcadmin` account has no shell. Read the manager at
`/redfish/v1/Managers/bmc`. Only users with `ConfigureManager` can
invoke these hardware-profile actions. The actions neither grant shell
access nor enable a root login.

Read the following booleans in `Oem.EPYCD8`. Treat missing fields as unknown.

| Field | Meaning when true |
| --- | --- |
| `ThermalTrip` | The persistent overtemperature marker is present. Check cooling and host state immediately. |
| `ShutdownUnconfirmed` | The shutdown request failed or host-off could not be confirmed. This alarm is volatile. |
| `UpdatePending` | A complete update is staged for the next BMC restart. |

A false alarm flag cannot confirm cooling or a successful shutdown.
Compare host power with an independent observation. An unused U-Boot
approval alone does not set `UpdatePending`.

Find each exact `target` in `Actions.Oem`. POST JSON to that target on
the same verified manager. All actions require explicit input.

| Action | JSON body | Effect |
| --- | --- | --- |
| `#EPYCD8.AcknowledgeThermalTrip` | `{"Confirm":true}` | After inspecting and repairing cooling, clear an existing trip with the host off and the [standby checks](../fans/README.md#hardware-supervisor) passing. Restart the supervisor on success. |
| `#EPYCD8.ApproveBootloader` | `{"Version":"X.Y.Z","SHA256":"<64 lowercase hex characters>"}` | Permit one specific changed bootloader to be staged. Use the target version and `uboot_sha256` from [offline signature verification](../flash/README.md). |
| `#EPYCD8.CancelUpdate` | `{"Confirm":true}` | Withdraw the staged update and any unused approval before reboot. Release the panel lock. |

HTTP 204 confirms completion of that action. HTTP 409 means the helper
could not complete it. Inspect power, cooling and pending state before
retrying. An approval never programs flash by itself. Acknowledgement
never starts the host. Check the status after each change.

The [integration tests](../../tools/safetycheck.py) start private, disposable
QEMU guests. They exercise the access checks, power changes, cancellation,
and retention of a synthetic thermal trip. The two bootloader tests vary a
help string in the disposable guest's installed loader and submit the original
signed archive unchanged. The tests never open a physical flash device.
