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
    struct decision d = evaluate(p, read_sensors(), clock_ms, clock_ms + 50);
    assert(lease(d.ready));
    assert(number(AT_FDCWD, PANEL "cooling_ready", 1) == d.ready);
    update_latch(d);
    return d;
}

static void check_standby(void)
{
    struct policy p = {.power = -1};
    put(PANEL "power_good", "0\n");
    assert(!lease(true));
    put(PANEL "cooling_ready", "0\n");
    put(FAN "name", "aspeed_pwm_tacho\n");
    put(FAN "pwm1", "255\n");
    put(FAN "epycd8_pwm_ok", "0\n");
    assert(poll_once(&p).alarms == no_pwm); // QEMU or failed live readback.
    put(FAN "epycd8_pwm_ok", "1\n");
    assert(!poll_once(&p).ready);
    assert(poll_once(&p).ready); // Off, fan and CPU rails may be unpowered.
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
    update_latch(d); // A competing attempt cannot duplicate a pulse.
    p = (struct policy){.power = -1, .latched = !access(TRIP, F_OK)};
    for (int i = 0; i < 8; ++i)
        assert(!poll_once(&p).trip && calls == 1);
    put(PANEL "power_good", "0\n");
    assert(poll_once(&p).alarms == tripped && !poll_once(&p).ready);
    put(PANEL "power_good", "1\n");
    put(TEMP "temp23_input", "85000\n");
    for (int i = 0; i < 10; ++i)
        assert(poll_once(&p).alarms == tripped);
    put(TEMP "temp23_input", "84875\n");
    for (int i = 0; i < 9; ++i)
        assert(poll_once(&p).alarms == tripped);
    put(FAN "epycd8_pwm_ok", "0\n");
    assert(poll_once(&p).alarms == (tripped | no_pwm));
    put(FAN "epycd8_pwm_ok", "1\n");
    for (int i = 0; i < 9; ++i)
        assert(poll_once(&p).alarms == tripped);
    assert(poll_once(&p).clear && access(TRIP, F_OK) && errno == ENOENT);
    assert(poll_once(&p).ready);
    put(PANEL "power_good", "0\n"); // State changed just before dispatch.
    update_latch(d);
    assert(calls == 1 && !unlink(TRIP));
    put(PANEL "power_good", "1\n");
    result = -ETIMEDOUT;
    update_latch(d);
    update_latch(d);
    assert(calls == 2 && !access(TRIP, F_OK));
}

int main(void)
{
    check_standby();
    check_feedback();
    check_shutdown();
    return 0;
}
