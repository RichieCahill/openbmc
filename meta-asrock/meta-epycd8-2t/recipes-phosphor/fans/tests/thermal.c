// SPDX-License-Identifier: MIT
#define _GNU_SOURCE
#include <assert.h>
#include <errno.h>
#include <string.h>
#include <systemd/sd-bus.h>

static int calls, result;
static char fake_bus;

static int open_bus(sd_bus **bus)
{
    *bus = (sd_bus *)&fake_bus;
    return 0;
}

static int timeout(sd_bus *bus, uint64_t usec)
{
    assert(bus == (sd_bus *)&fake_bus && usec == 2000000);
    return 0;
}

static int request(sd_bus *bus, const char *destination, const char *path,
                   const char *interface, const char *property, sd_bus_error *err,
                   const char *type, const char *value)
{
    assert(bus == (sd_bus *)&fake_bus && !err);
    assert(!strcmp(destination, "xyz.openbmc_project.State.Host0"));
    assert(!strcmp(path, "/xyz/openbmc_project/state/host0"));
    assert(!strcmp(interface, "xyz.openbmc_project.State.Host"));
    assert(!strcmp(property, "RequestedHostTransition") && !strcmp(type, "s"));
    assert(!strcmp(value, "xyz.openbmc_project.State.Host.Transition.Off"));
    ++calls;
    return result;
}

#define sd_bus_open_system open_bus
#define sd_bus_set_method_call_timeout timeout
#define sd_bus_set_property request
#define sd_bus_unref(bus) ((void)(bus))
#define main supervisor_main
#include "subject.c"
#undef main

#define FAN "./sys/class/hwmon/hwmon6/"
#define TEMP "./sys/bus/i2c/devices/1-002d/hwmon/hwmon4/"
#define OTHER "./sys/class/hwmon/hwmon2/epycd8_pwm_ok"

static void put(const char *path, const char *value)
{
    assert(path[0] == '.');
    FILE *f = fopen(path, "w");
    assert(f && fputs(value, f) >= 0 && !fclose(f));
}

static uint64_t clock_ms;
static struct decision poll_once(struct policy *p)
{
    clock_ms += 1000;
    struct sample s = read_sensors();
    struct decision d = evaluate(p, s, clock_ms, clock_ms + 50);
    put(PANEL "cooling_ready", ""); // Reset the fake sysfs transaction.
    assert(lease(d.ready, s));
    char buf[32], expected[32] = "0";
    if (d.ready)
        snprintf(expected, sizeof(expected), "%s %u", s.power ? "running" : "standby",
                 (unsigned)s.epoch);
    assert(read_line(AT_FDCWD, PANEL "cooling_ready", buf, sizeof(buf)));
    assert(!strcmp(buf, expected));
    update_latch(p, &d, s, clock_ms + 50);
    return d;
}

static void check_standby(void)
{
    struct policy p = {.power = -1};
    put(PANEL "power_good", "0\n");
    put(PANEL "power_epoch", "0\n");
    assert(!lease(true, read_sensors()));
    put(PANEL "cooling_ready", "0\n");
    put(FAN "name", "aspeed_pwm_tacho\n");
    put(FAN "pwm1", "255\n");
    put(FAN "epycd8_pwm_ok", "0\n");
    assert(poll_once(&p).alarms == no_pwm); // QEMU or failed live readback.
    put(FAN "epycd8_pwm_ok", "1\n");
    assert(!poll_once(&p).ready);
    assert(poll_once(&p).ready); // Off, fan and CPU rails may be unpowered.
    put(PANEL "power_epoch", "4294967295\n");
    assert(!poll_once(&p).ready && poll_once(&p).ready);
    put(PANEL "power_epoch", "4294967296\n");
    assert(poll_once(&p).alarms == no_power_state);
    put(PANEL "power_epoch", "225\n");
    assert(!poll_once(&p).ready && poll_once(&p).ready);
    put(OTHER, "1\n");
    assert(poll_once(&p).alarms == no_pwm);
    assert(!unlink(OTHER));
    put(FAN "name", "impostor\n");
    assert(poll_once(&p).alarms == no_pwm);
    put(FAN "name", "aspeed_pwm_tacho\n");
    put(PANEL "power_good", "2\n");
    assert(poll_once(&p).alarms == no_power_state);
    assert(!unlink(PANEL "power_good"));
    assert(poll_once(&p).alarms == no_power_state);
    put(PANEL "power_good", "1\n");
    assert(calls == 0);
}

static void check_feedback(void)
{
    struct policy p = {.power = -1};
    for (int i = 0; i < 15; ++i) {
        struct decision d = poll_once(&p);
        assert(!d.ready && !d.alarms);
    }
    assert(poll_once(&p).alarms == (no_tach | no_temp));
    put(FAN "fan1_input", "1300\n");
    put(FAN "fan2_input", "2100\n");
    put(FAN "fan3_input", "1400\n");
    put(FAN "fan4_input", "1500\n");
    put(TEMP "temp23_label", "EPYCD8_CPU\n");
    put(TEMP "temp23_input", "50125\n");
    assert(!poll_once(&p).ready && poll_once(&p).ready);
    put(FAN "fan4_input", "99\n");
    assert(read_sensors().slow == 8);
    assert(poll_once(&p).alarms == stalled);
    put(FAN "fan1_input", "0\n");
    put(FAN "fan9_input", "1300\n");
    assert(read_sensors().slow == 9);
    assert(!unlink(FAN "fan2_input"));
    assert(read_sensors().missing == 2);
    for (int i = 0; i < 20; ++i)
        assert(poll_once(&p).alarms == (stalled | no_tach));
    put(FAN "fan1_input", "1300\n");
    put(FAN "fan2_input", "2100\n");
    put(FAN "fan4_input", "100\n");
    put(TEMP "temp23_label", "EPYCD8_MB\n");
    assert(poll_once(&p).alarms == no_temp);
    put(TEMP "temp23_label", "EPYCD8_CPU\n");
    const char *bad[] = {"", "95000", "+95000\n", "95000 \n", "-1\n", "0\n",
                         "95001\n", "128000\n", "9999999999999999999999\n"};
    for (unsigned i = 0; i < sizeof(bad) / sizeof(*bad); ++i) {
        put(TEMP "temp23_input", bad[i]);
        assert(poll_once(&p).alarms == no_temp);
    }
    put(TEMP "temp23_input", "94875\n");
    assert(!poll_once(&p).ready && poll_once(&p).ready);
    assert(calls == 0);
}

static void check_shutdown(void)
{
    struct policy p = {.power = -1};
    put(TEMP "temp23_input", "95000\n");
    for (int i = 0; i < 4; ++i)
        assert(poll_once(&p).alarms == overtemp);
    struct decision d = evaluate(&p, read_sensors(), clock_ms, clock_ms + 2001);
    assert(d.alarms == stale && !d.ready && !d.trip);
    clock_ms += 2001;
    for (int i = 0; i < 4; ++i)
        assert(poll_once(&p).alarms == overtemp);
    clock_ms += 3001; // An observation gap interrupts the sequence.
    for (int i = 0; i < 4; ++i)
        assert(poll_once(&p).alarms == overtemp);
    put(TEMP "temp23_input", "0\n");
    assert(!poll_once(&p).trip);
    put(TEMP "temp23_input", "95125\n");
    for (int i = 0; i < 4; ++i)
        assert(poll_once(&p).alarms == overtemp);
    assert(calls == 0);
    d = poll_once(&p);
    assert(!d.ready && d.trip && d.alarms == (overtemp | tripped));
    assert(calls == 1 && !access(TRIP, F_OK));
    assert(!claim_trip()); // A second instance cannot claim the same trip.
    p = initial_policy(); // Worker or BMC restart, with empty runtime directory.
    assert(p.latched && !p.failed && !acknowledge());
    for (int i = 0; i < 8; ++i)
        assert(!poll_once(&p).trip && calls == 1);
    put(PANEL "power_good", "0\n");
    assert(poll_once(&p).alarms == tripped && !poll_once(&p).ready);
    assert(p.off == 2);
    for (int i = 0; i < 50; ++i)
        assert(poll_once(&p).alarms == tripped);
    assert(!exists(FAILED));
    put(PANEL "power_epoch", "226\n"); // Update lock invalidates the sample.
    assert(poll_once(&p).alarms == tripped && p.off == 1);
    assert(poll_once(&p).alarms == tripped && p.off == 2);
    put(PANEL "power_good", "?\n"); // No permanent alarm on one missed read.
    assert(poll_once(&p).alarms == (tripped | no_power_state));
    put(PANEL "power_good", "0\n");
    assert(poll_once(&p).alarms == tripped && poll_once(&p).alarms == tripped);
    assert(!exists(FAILED));
    put(PANEL "power_good", "1\n");
    put(TEMP "temp23_input", "50125\n");
    for (int i = 0; i < 10; ++i)
        assert(poll_once(&p).alarms == (tripped | shutdown_failed));
    assert(exists(TRIP) && exists(FAILED));
    assert(!acknowledge() && calls == 1);
    put(PANEL "power_good", "0\n");
    put(FAN "epycd8_pwm_ok", "0\n");
    assert(!acknowledge() && exists(TRIP));
    put(FAN "epycd8_pwm_ok", "1\n");
    assert(acknowledge() && !exists(TRIP) && !exists(FAILED));
    assert(!acknowledge());
    assert(!poll_once(&p).ready); // No implicit in-memory restart.
    p = initial_policy();
    assert(!p.latched && !poll_once(&p).ready && poll_once(&p).ready);

    // Host is still running 45 seconds after a previous trip. Raise
    // a critical alarm without replaying the original request.
    assert(claim_trip());
    put(PANEL "power_good", "1\n");
    p = initial_policy();
    for (int i = 0; i < 45; ++i)
        assert(poll_once(&p).alarms == tripped);
    assert(poll_once(&p).alarms == (tripped | shutdown_failed));
    assert(calls == 1 && exists(TRIP) && exists(FAILED));
    assert(!unlink(FAILED) && !unlink(TRIP));

    // Lost feedback cannot extend the recheck window indefinitely.
    assert(claim_trip());
    put(PANEL "power_good", "0\n");
    p = initial_policy();
    assert(poll_once(&p).alarms == tripped && poll_once(&p).alarms == tripped);
    put(PANEL "power_good", "?\n");
    for (int i = 0; i < 4; ++i)
        assert(poll_once(&p).alarms == (tripped | no_power_state));
    assert(poll_once(&p).alarms == (tripped | no_power_state | shutdown_failed));
    assert(calls == 1 && !unlink(FAILED) && !unlink(TRIP));
    put(PANEL "power_good", "1\n");

    // A changed power state at dispatch, a timeout and a competing
    // attempt all withhold permission without retrying a power pulse.
    struct sample s = read_sensors();
    p = (struct policy){.latched = true};
    put(PANEL "power_good", "0\n");
    update_latch(&p, &d, s, clock_ms);
    assert(calls == 1 && p.failed && !unlink(TRIP) && !unlink(FAILED));
    put(PANEL "power_good", "1\n");
    p = (struct policy){.latched = true};
    result = -ETIMEDOUT;
    update_latch(&p, &d, s, clock_ms);
    assert(calls == 2 && p.failed && exists(TRIP));
    assert(!unlink(FAILED));
    p = initial_policy();
    update_latch(&p, &d, s, clock_ms);
    assert(calls == 2 && p.failed && exists(TRIP) && exists(FAILED));
}

int main(void)
{
    check_standby();
    check_feedback();
    check_shutdown();
    return 0;
}
