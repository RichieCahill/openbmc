// SPDX-License-Identifier: MIT
// EPYCD8 hardware trial. No test paths, alternate sensors or duty overrides.
#define _GNU_SOURCE
#include <errno.h>
#include <fcntl.h>
#include <glob.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <systemd/sd-bus.h>
#include <systemd/sd-daemon.h>
#include <time.h>
#include <unistd.h>

#define PANEL "/sys/bus/platform/devices/epycd8-panel/"
#define TACH "/sys/class/hwmon/hwmon*/epycd8_pwm_ok"
#define CPU "/sys/bus/i2c/devices/1-002d/hwmon/hwmon*/temp23_label"
#define TRIP "/run/epycd8-thermal/hot"
#define HOST "xyz.openbmc_project.State.Host"
#define HOT_MC 95000
#define REARM_MC 85000
#define SPINUP_MS 15000
#define MAX_SAMPLE_MS 2000

struct sample {
    int power, pwm, cpu;
    unsigned missing, slow; // Bit i corresponds to primary tach i.
};

struct policy {
    int power;
    uint64_t since, previous;
    unsigned hot, cool, clean;
    bool latched;
};

enum fault {
    no_power_state = 1, no_pwm = 2, no_temp = 4, no_tach = 8, stalled = 16,
    overtemp = 32, tripped = 64, stale = 128, no_panel = 256,
};

struct decision {
    unsigned alarms;
    bool ready, trip, clear;
};

static uint64_t now_ms(void)
{
    struct timespec ts;
    if (clock_gettime(CLOCK_BOOTTIME, &ts))
        exit(EXIT_FAILURE); // Stop renewing the kernel lease.
    return (uint64_t)ts.tv_sec * 1000 + ts.tv_nsec / 1000000;
}

static bool read_line(int dir, const char *name, char *buf, size_t size)
{
    int fd = openat(dir, name, O_RDONLY | O_CLOEXEC | O_NOFOLLOW);
    if (fd < 0)
        return false;
    ssize_t n = read(fd, buf, size);
    if (close(fd) != 0 || n < 2 || (size_t)n == size || buf[n - 1] != '\n' ||
        memchr(buf, 0, n))
        return false;
    buf[n - 1] = 0;
    return true;
}

// Only the kernel's unsigned decimal hwmon and panel formats are accepted.
static int number(int dir, const char *name, int max)
{
    char buf[24];
    if (!read_line(dir, name, buf, sizeof(buf)) ||
        strspn(buf, "0123456789") != strlen(buf))
        return -1;
    errno = 0;
    long n = strtol(buf, NULL, 10);
    return errno || n < 0 || n > max ? -1 : (int)n;
}

static int hwmon(const char *pattern, const char *label, const char *expected)
{
    glob_t matches = {0};
    char buf[48];
    int dir = -1;
    if (!glob(pattern, GLOB_ERR, NULL, &matches) && matches.gl_pathc == 1) {
        *strrchr(matches.gl_pathv[0], '/') = 0;
        dir = open(matches.gl_pathv[0], O_DIRECTORY | O_RDONLY | O_CLOEXEC);
        if (dir >= 0 && (!read_line(dir, label, buf, sizeof(buf)) || strcmp(buf, expected))) {
            close(dir);
            dir = -1;
        }
    }
    globfree(&matches);
    return dir;
}

static int power_good(void)
{
    return number(AT_FDCWD, PANEL "power_good", 1);
}

static struct sample read_sensors(void)
{
    struct sample s = {.power = power_good(), .cpu = -1};
    const char *fans[] = {"fan1_input", "fan2_input", "fan3_input", "fan4_input"};
    int pwm = hwmon(TACH, "name", "aspeed_pwm_tacho");
    if (s.power == 1) {
        for (unsigned i = 0; i < 4; ++i) {
            int rpm = number(pwm, fans[i], 100000);
            if (rpm < 0)
                s.missing |= 1u << i;
            else if (rpm < 100)
                s.slow |= 1u << i;
        }
        int cpu = hwmon(CPU, "temp23_label", "EPYCD8_CPU");
        if (cpu >= 0) {
            int val = number(cpu, "temp23_input", 127875);
            if (val > 0 && val % 125 == 0)
                s.cpu = val;
            close(cpu);
        }
    }
    s.pwm = number(pwm, "epycd8_pwm_ok", 1);
    if (pwm >= 0)
        close(pwm);
    if (s.power != power_good())
        s.power = -1;
    return s;
}

static struct decision evaluate(struct policy *p, struct sample s, uint64_t start, uint64_t end)
{
    struct decision d = {0};
    bool expired = end - start > MAX_SAMPLE_MS;
    if (expired || p->power != s.power || end - p->previous > 3000) {
        p->hot = p->cool = p->clean = 0;
        if (p->power != s.power)
            p->since = end;
    }
    p->previous = end;
    p->power = s.power;
    if (expired)
        d.alarms |= stale;
    if (s.power < 0)
        d.alarms |= no_power_state;
    if (s.pwm != 1)
        d.alarms |= no_pwm;

    bool spinning = s.power == 1 && end - p->since < SPINUP_MS;
    if (s.power == 1 && !spinning) {
        if (s.cpu < 0)
            d.alarms |= no_temp;
        if (s.missing)
            d.alarms |= no_tach;
        if (s.slow)
            d.alarms |= stalled;
    }
    // A hot, valid CPU is urgent even during spin-up. A fan failure, bad
    // sensor, missing PWM readback or a stale sample alone never pulses power.
    bool valid = !expired && s.power == 1 && s.cpu > 0;
    if (valid && s.cpu >= HOT_MC)
        d.alarms |= overtemp;
    p->hot = !p->latched && (d.alarms & overtemp) ? p->hot + 1 : 0;
    p->cool = p->latched && valid && s.cpu < REARM_MC && !s.missing && !s.slow &&
              s.pwm == 1 ? p->cool + 1 : 0;
    if (p->hot == 5) {
        p->latched = true;
        d.trip = true;
    } else if (p->cool == 10) {
        p->latched = false;
        d.clear = true;
    }
    if (p->latched)
        d.alarms |= tripped;
    // Host-off headers can be unpowered. Never grant a running/cycle
    // lease during spin-up with incomplete feedback.
    bool good = !d.alarms && (s.power == 0 || (valid && !s.slow && !s.missing));
    if (!good)
        p->clean = 0;
    else if (p->clean < 2)
        ++p->clean;
    d.ready = p->clean == 2;
    return d;
}

static bool lease(bool ready)
{
    int fd = open(PANEL "cooling_ready", O_WRONLY | O_CLOEXEC | O_NOFOLLOW);
    if (fd < 0)
        return false;
    ssize_t n = write(fd, ready ? "1\n" : "0\n", 2);
    return close(fd) == 0 && n == 2;
}

static void graceful_off(void)
{
    // The Host transition is graceful. The Chassis transition would cut power.
    sd_bus *bus = NULL;
    int rc = sd_bus_open_system(&bus);
    if (rc >= 0)
        rc = sd_bus_set_method_call_timeout(bus, 2000000);
    if (rc >= 0)
        rc = sd_bus_set_property(bus, HOST "0", "/xyz/openbmc_project/state/host0",
                                 HOST, "RequestedHostTransition", NULL, "s",
                                 HOST ".Transition.Off");
    sd_bus_unref(bus);
    fprintf(stderr, "<2>EPYCD8_THERMAL sustained CPU overtemperature, graceful Off %s\n",
            rc < 0 ? strerror(-rc) : "requested");
}

static void update_latch(struct decision d)
{
    if (d.clear && unlink(TRIP) && errno != ENOENT)
        fprintf(stderr, "<3>EPYCD8_THERMAL cannot clear trip latch\n");
    if (!d.trip)
        return;
    // Even a crash during the D-Bus call must not cause a second pulse.
    int fd = open(TRIP, O_CREAT | O_EXCL | O_CLOEXEC | O_WRONLY, 0600);
    if (fd < 0 || close(fd)) {
        fprintf(stderr, "<2>EPYCD8_THERMAL cannot claim trip, no automatic shutdown\n");
        return;
    }
    if (power_good() == 1)
        graceful_off();
    else
        fprintf(stderr, "<2>EPYCD8_THERMAL host power changed, no automatic shutdown\n");
}

int main(void)
{
    struct policy p = {.power = -1};
    p.latched = access(TRIP, F_OK) == 0 || errno != ENOENT;
    int last_power = -2, last_pwm = -2;
    unsigned last_alarms = 0, last_fans = 0;
    bool last_ready = false;
    fprintf(stderr, "EPYCD8_THERMAL supervising PWM0-3, primary tachs and CPU TSI\n");
    sd_notify(0, "READY=1");
    for (;;) {
        uint64_t start = now_ms();
        struct sample s = read_sensors();
        struct decision d = evaluate(&p, s, start, now_ms());
        if (!lease(d.ready)) {
            d.alarms |= no_panel;
            d.ready = false;
        }
        update_latch(d);
        unsigned fans = (d.alarms & (no_tach | stalled)) ? s.slow | (s.missing << 4) : 0;
        if (last_power != s.power || last_pwm != s.pwm || last_ready != d.ready ||
            last_alarms != d.alarms || last_fans != fans) {
            fprintf(stderr, "<%d>EPYCD8_THERMAL power=%d pwm=%d ready=%d cpu_mC=%d "
                    "missing_tach=%#x stalled=%#x faults=%#x\n",
                    d.alarms ? 3 : 6, s.power, s.pwm, d.ready, s.cpu, s.missing, s.slow, d.alarms);
            last_power = s.power;
            last_pwm = s.pwm;
            last_ready = d.ready;
            last_alarms = d.alarms;
            last_fans = fans;
        }
        sd_notifyf(0, "WATCHDOG=1\nSTATUS=power=%d pwm=%d ready=%d cpu_mC=%d faults=%#x",
                   s.power, s.pwm, d.ready, s.cpu, d.alarms);
        sleep(1);
    }
}
