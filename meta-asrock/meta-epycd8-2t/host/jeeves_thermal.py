# SPDX-License-Identifier: MIT
"""Independent EPYCD8 host monitor. The default operation is read-only."""

import argparse
import os
from pathlib import Path
import re
import socket
import subprocess
import sys
import time

DMI = Path("/sys/class/dmi/id")
CPU = Path("/proc/cpuinfo")
PCI = Path("/sys/bus/pci")
DEVICES = ("0000:00:18.3", "0000:00:19.3", "0000:00:1a.3", "0000:00:1b.3")
HOT = 95000  # Trial policy in millidegrees, not a processor rating.
SYSTEMCTL = "/run/current-system/sw/bin/systemctl"


def identify():
    if (socket.gethostname().split(".")[0] != "jeeves"
            or (DMI / "board_vendor").read_text().strip() != "ASRockRack"
            or (DMI / "board_name").read_text().strip() != "EPYCD8"):
        raise ValueError("Expected Jeeves and ASRockRack EPYCD8")
    models = {line.split(":", 1)[1].strip() for line in CPU.read_text().splitlines()
              if line.startswith("model name") and ":" in line}
    if models != {"AMD EPYC 7551 32-Core Processor"}:
        raise ValueError("Expected AMD EPYC 7551")


def read_tctl(address):
    """Follow a known PCI function, even if Linux renumbers hwmon directories."""
    device = PCI / "devices" / address
    try:
        hwmon, = (device / "hwmon").glob("hwmon[0-9]*")
        if (not (device / "driver").samefile(PCI / "drivers/k10temp")
                or not (hwmon / "device").samefile(device)
                or (hwmon / "name").read_bytes() != b"k10temp\n"
                or (hwmon / "temp1_label").read_bytes() != b"Tctl\n"):
            return None
        raw = (hwmon / "temp1_input").read_bytes()
        if re.fullmatch(rb"[0-9]{1,6}\n", raw):
            value = int(raw)
            if 0 < value <= 127875 and value % 125 == 0:
                return value
    except (OSError, ValueError):
        pass
    return None


def now():
    return time.clock_gettime(time.CLOCK_BOOTTIME)


def sample():
    start = now()
    values = [read_tctl(address) for address in DEVICES]
    end = now()
    if end - start > 2:
        values = [None] * len(DEVICES)
    return end, values


def summary(values):
    return " ".join(f"{address}={value / 1000:g}C" if value else f"{address}=FAULT"
                    for address, value in zip(DEVICES, values))


def notify(message):
    address = os.environ["NOTIFY_SOCKET"]
    if address.startswith("@"):
        address = "\0" + address[1:]
    with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as sock:
        sock.sendto(message.encode(), address)


def poweroff():
    # Ask the host OS directly, without operating the physical power button.
    try:
        subprocess.run([SYSTEMCTL, "--no-ask-password", "--no-block", "poweroff"],
                       check=True, timeout=4, stdin=subprocess.DEVNULL)
    except (OSError, subprocess.SubprocessError) as error:
        print(f"<2>Graceful shutdown request failed: {error}", flush=True)
        return False
    return True


def guard():
    if os.geteuid() or not os.getenv("NOTIFY_SOCKET") or not os.getenv("WATCHDOG_USEC"):
        raise ValueError("Use the supervised Jeeves systemd service")
    previous = 0
    consecutive = 0
    last_state = None
    retry = 0
    while True:
        end, values = sample()
        if end - previous > 3:
            consecutive = 0
        previous = end
        faults = [addr for addr, value in zip(DEVICES, values) if value is None]
        hottest = max((value for value in values if value is not None), default=0)
        consecutive = consecutive + 1 if hottest >= HOT else 0
        state = (faults, bool(consecutive))
        if state != last_state:
            print(("<2>" if faults or consecutive else "<6>") + "Tctl " + summary(values))
            last_state = state
        if consecutive >= 5 and end >= retry:
            print("<2>Sustained high Tctl, requesting graceful shutdown. " + summary(values))
            # Never force power off. If still running and hot, retry at a bounded rate.
            retry = end + (60 if poweroff() else 15)
        notify("READY=1\nWATCHDOG=1\nSTATUS=Tctl " + summary(values))
        time.sleep(1)


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--check", action="store_true", help="Check all inputs once (default)")
    mode.add_argument("--guard", action="store_true", help="Supervised service with shutdown enabled")
    args = parser.parse_args()
    try:
        identify()
        if args.guard:
            guard()
        _, values = sample()
        print("Jeeves k10temp Tctl (read-only)", summary(values))
        return int(any(value is None or value >= HOT for value in values))
    except (OSError, ValueError) as error:
        print(f"Jeeves thermal monitor failed: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
