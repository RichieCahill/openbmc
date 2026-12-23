# EPYCD8 LANplus login limit

With `EPYCD8_HARDWARE = "1"`, five failed or abandoned login challenges
for the same IPMI user ID in a rolling 300 seconds pause new LANplus
logins for that ID for 60 seconds. Retries during the pause do not extend
it. Existing sessions continue to work. A successful login clears previous
failures for that ID. The pause also clears them when it expires.

The pinned network daemon reads the PAM lock state through User Manager.
LANplus verifies a challenge response without submitting a password to
PAM, so this additional limit uses its own counters. It leaves the PAM
checks in place. Limits are local to the single LAN daemon, use a
monotonic clock and reset if the daemon or BMC restarts.

Each issued RAKP2 challenge uses one of five slots until the session
authenticates, fails, starts over or expires. A client can abandon a
challenge before RAKP3. Such a timeout counts as a failure, as does
replacing an outstanding challenge. Packet loss or another client using
the same account can therefore cause a temporary pause. Keep management
traffic on a restricted network. This policy does not limit all UDP
traffic or prevent repeated temporary lockouts.

Run the host tests here with Python 3 and a C++23 compiler.

```sh
python3 -B -m unittest discover -s tests -v
```

The tests use synthetic timestamps and all 256 possible ID byte values.
They cover overlapping sessions, duplicate cleanup, success, isolation
between accounts and the exact pause and rolling window boundaries.

## Sensor queries immediately after boot

Both the board lab and hardware build refresh the IPMI sensor tree on
the first repository count. A separate per-provider cache supplies the
record details. The [cold cache fix](phosphor-ipmi-host/0002-Fill-empty-sensor-cache-on-first-lookup.patch)
loads an unseen provider immediately, even during the first minute of
uptime. Without it, the count can be correct while reading each record
fails. The normal 10-second reading and 60-second SDR refresh intervals
remain in effect for populated caches.

The host test exercises the cache condition at boot and at both expiry
boundaries. The VM requests an SDR count and then the full listing over
LANplus on each boot. It checks all sensor names and rejects a simulated
TMP105 in hardware firmware. IPMI does not need to show a valid reading
for an absent device.
