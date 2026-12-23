// SPDX-License-Identifier: GPL-2.0-only
// Exercise the production command handler including asynchronous release.
// This model has no GPIO, register, clock or device access.
#include <assert.h>
#include <errno.h>
#include <stdbool.h>
#include <stddef.h>
#include <stdio.h>
#include <string.h>
#include <sys/types.h>

#define BIT(n) (1u << (n))
#define GENMASK(h, l) ((BIT((h) + 1) - 1) & ~(BIT(l) - 1))
#define HZ 100UL
#define GPIO_LINE_DIRECTION_IN 1
#define GPIO_LINE_DIRECTION_OUT 0
#define guard(type) (void)
#define mutex_lock(lock) ((void)0)
#define mutex_unlock(lock) ((void)0)
#define time_before(a, b) ((long)((a) - (b)) < 0)
#define min_t(type, a, b) ((a) < (b) ? (a) : (b))
#define to_delayed_work(w) (w)
#define container_of(ptr, type, member) ((type *)((char *)(ptr) - offsetof(type, member)))
#define dev_get_drvdata(d) ((d)->p)
#define platform_get_drvdata(d) ((d)->p)
static bool sysfs_streq(const char *a, const char *b)
{
    size_t len = strlen(b);
    return !strncmp(a, b, len) && (!a[len] || !strcmp(a + len, "\n"));
}
#define sysfs_emit sprintf
#define pr_err(...) ((void)0)
#define DEVICE_ATTR_RO(name) struct device_attribute dev_attr_##name
#define DEVICE_ATTR_WO(name) struct device_attribute dev_attr_##name
#define ATTRIBUTE_GROUPS(name) void *name##_groups __attribute__((unused)) = name##_attrs

struct regmap { unsigned int val[0x94]; };
struct gpio_desc { int input, value; };
struct gpio_descs { struct gpio_desc *desc[4]; };
struct mutex {};
struct work_struct {};
struct delayed_work { struct work_struct w; };
struct device { struct panel *p; };
struct platform_device { struct panel *p; };
struct attribute {};
struct device_attribute { struct attribute attr; };

static unsigned long jiffies, delay;
static void *system_highpri_wq;
static bool fail_schedule, busy_after_disconnect, fail_high, fail_input, fail_route;
static unsigned int writes;
static struct gpio_desc lines[5];
static int gpiod_get_direction(struct gpio_desc *d) { return d->input; }
static int sample_line, samples[8], sample_count;
static int gpiod_get_value(struct gpio_desc *d)
{
    if (sample_count && d == &lines[sample_line])
        return samples[--sample_count];
    return d->value;
}
static int gpiod_direction_output_raw(struct gpio_desc *d, int v)
{
    assert(d == &lines[1] || d == &lines[3]);
    assert(!v && d->input);
    d->input = 0;
    writes++;
    return 0;
}
static int gpiod_set_raw_value(struct gpio_desc *d, int v)
{
    assert(!d->input);
    if (v && fail_high)
        return -EIO;
    d->value = v;
    return 0;
}
static int gpiod_direction_input(struct gpio_desc *d)
{
    assert(fail_high || d->value == 1);
    if (fail_input)
        return -EIO;
    d->input = 1;
    return 0;
}
static int regmap_read(struct regmap *r, int a, unsigned int *v)
{
    *v = r->val[a];
    return 0;
}
static int regmap_clear_bits(struct regmap *r, int a, unsigned int mask)
{
    r->val[a] &= ~mask;
    if (busy_after_disconnect)
        lines[0].value = 1;
    return 0;
}
static int regmap_write(struct regmap *r, int a, unsigned int mask)
{
    assert(a == 0x7c && mask == BIT(21));
    r->val[0x70] &= ~mask;
    return 0;
}
static int regmap_set_bits(struct regmap *r, int a, unsigned int mask)
{
    if (a == 0x8c && fail_route)
        return -EIO;
    r->val[a] |= mask;
    return 0;
}
static bool queue_delayed_work(void *q, struct delayed_work *w, unsigned long ticks)
{
    assert(!delay);
    if (fail_schedule)
        return false;
    delay = ticks;
    return true;
}
static void cancel_delayed_work_sync(struct delayed_work *w) { delay = 0; }

#ifdef HARDWARE
#define NSEC_PER_SEC 1000000000ULL
#define msecs_to_jiffies(ms) ((ms) * HZ / 1000)
#define pr_warn(...) ((void)0)
#define pr_info(...) ((void)0)
typedef unsigned long long u64;
typedef unsigned int atomic_t;
#define atomic_inc(ptr) ((void)++*(ptr))
#define atomic_read(ptr) (*(ptr))
typedef int irqreturn_t;
#define IRQ_HANDLED 1
static u64 boottime;
static struct regmap scu;
struct pinctrl {};
struct pinctrl_state {};
static int pinctrl_select_state(struct pinctrl *pins, struct pinctrl_state *state)
{
    return regmap_set_bits(&scu, 0x8c, BIT(8) | BIT(9));
}
static u64 ktime_get_boottime_ns(void) { return boottime; }
static void usleep_range(int low, int high)
{
    assert(low >= 10000 && high >= low);
    boottime += low * 1000;
}
#endif

#include "driver.inc"

static struct regmap scu;
static struct gpio_descs pins = {{lines, lines + 1, lines + 2, lines + 3}};
static struct panel p;
static struct device dev = {&p};

static void init(bool bank)
{
    p = (struct panel){.scu = &scu, .lines = &pins, .good = lines + 4, .bank = bank};
    scu.val[STRAP] = bank ? GPID : 0;
    scu.val[ROUTE] = PAIRS | OTHER_PAIRS | BIT(19);
    scu.val[SD_SELECT] = 0;
    for (int i = 0; i < 5; i++)
        lines[i] = (struct gpio_desc){1, 0};
    fail_schedule = busy_after_disconnect = fail_high = fail_input = fail_route = false;
    writes = delay = jiffies = sample_count = 0;
#ifdef HARDWARE
    boottime = 0;
#endif
}
static int request(const char *cmd) { return command_store(&dev, NULL, cmd, strlen(cmd)); }
static void tick(void)
{
    assert(delay);
#ifdef HARDWARE
    boottime += delay * NSEC_PER_SEC / HZ;
#endif
    jiffies += delay;
    delay = 0;
    release_work(&p.release.w);
}
static void idle(void)
{
    assert(!p.fault && !p.output && !inputs(&p) && !delay);
    assert(scu.val[ROUTE] == (PAIRS | OTHER_PAIRS | BIT(19)));
    assert(scu.val[STRAP] == (p.bank ? GPID : 0));
}
#ifdef HARDWARE
static void scripted(int index, const int *values, int count)
{
    assert(count <= 8);
    sample_count = count;
    sample_line = index;
    for (int i = 0; i < count; ++i)
        samples[count - i - 1] = values[i];
}
#define sequence(n, ...) scripted(n, (const int[]){__VA_ARGS__}, \
                                   sizeof((int[]){__VA_ARGS__}) / sizeof(int))

static void ready(void)
{
    char value[32];
    int len = snprintf(value, sizeof(value), "%s %u",
                       lines[4].value ? "running" : "standby", p.epoch);
    assert(cooling_ready_store(&dev, NULL, value, len) == len);
}

static void check_permissions(void)
{
    char result[16];
    // Physical start just after a standby grant, even before the interrupt.
    for (int soft = 0; soft < 2; ++soft) {
        init(false);
        ready();
        lines[4].value = 1;
        boottime += NSEC_PER_SEC / 4;
        assert(request(soft ? "soft-cycle" : "cycle") == -EAGAIN && !writes);
        assert(cooling_ready_store(&dev, NULL, "standby 0", 9) == -EAGAIN);
        ready();
        lines[4].value = 0;
        assert(request("on") == -EAGAIN && !writes);
    }

    // Both power-good edges can arrive during one supervisor sample.
    init(false);
    ready();
    assert(power_edge(0, &p) == IRQ_HANDLED && power_edge(0, &p) == IRQ_HANDLED);
    assert(power_epoch_show(&dev, NULL, result) == 2 && !strcmp(result, "2\n"));
    assert(request("on") == -EAGAIN && !writes);
    assert(cooling_ready_store(&dev, NULL, "standby 0", 9) < 0);
    ready();
    assert(cooling_ready_store(&dev, NULL, "1", 1) == -EINVAL);
    assert(request("on") == -EAGAIN && !writes);
    ready();
    assert(request("on") == 2);
    assert(cooling_ready_store(&dev, NULL, "standby 3", 9) == -EBUSY);
    tick();
    // The command itself consumed readiness although power never changed.
    assert(request("on") == -EAGAIN && writes == 1);
    assert(cooling_ready_store(&dev, NULL, "standby 2", 9) < 0);
    lines[4].value = 1;
    ready();
    assert(request("soft-cycle") == 10);
    tick();
    assert(request("cycle") == -EAGAIN && writes == 2);
    assert(request("soft-off") == 8);
    tick();
}

static int update_lock(const char *value)
{
    return update_lock_store(&dev, NULL, value, strlen(value));
}

static void check_update_lock(void)
{
    init(false);
    ready();
    assert(update_lock("1\n") == 2 && p.updating);
    assert(update_lock("1") == 1);
    assert(update_lock("bad") == -EINVAL && p.updating);
    assert(update_lock_store(&dev, NULL, "0\0x", 3) == -EINVAL && p.updating);
    assert(cooling_ready_store(&dev, NULL, "standby 2", 9) == -EBUSY);
    assert(request("on") == -EAGAIN && !writes);
    lines[4].value = 1;
    assert(update_lock("1") == -EAGAIN && p.updating);
    assert(request("cycle") == -EAGAIN && request("soft-cycle") == -EAGAIN);
    assert(!writes && request("soft-off") == 8);
    lines[4].value = 0;
    assert(update_lock("1") == -EBUSY && p.updating);
    tick();
    assert(update_lock("0") == 1 && !p.updating);
    assert(request("on") == -EAGAIN && writes == 1);
    sequence(4, 0, 1);
    assert(update_lock("1") == -EAGAIN && !p.updating);
    lines[4].value = -EIO;
    assert(update_lock("1") == -EAGAIN && !p.updating);
    lines[4].value = 0;
    lines[0].value = 1;
    assert(update_lock("1") == -EBUSY && !p.updating);
    lines[0].value = 0;
    p.fault = true;
    assert(update_lock("1") == -EBUSY && !p.updating);
    p.fault = false;
    ready();
    assert(request("on") == 2);
    assert(update_lock("1") == -EBUSY && !p.updating);
    tick();
    idle();
}

static void hardware_checks(void)
{
    char result[4];
    // Changes must settle before status publication. Any instability
    // before actuation, even after a valid lease, rejects the command.
    init(false);
    sequence(4, 0, 1, 0, 1, 0);
    assert(power_good_show(&dev, NULL, result) == -EAGAIN);
    sequence(4, 1, -EIO);
    assert(power_good_show(&dev, NULL, result) == -EIO);
    sequence(4, 0, 1, 1, 1);
    assert(power_good_show(&dev, NULL, result) == 2 && !strcmp(result, "1\n"));
    ready();
    sequence(4, 0, 1);
    assert(request("on") == -EAGAIN && !writes);
    sequence(4, 0, 0, 0, 1);
    assert(request("on") == -EAGAIN && !writes);
    idle();
    lines[4].value = 1;
    sequence(4, 1, 0);
    assert(request("force-off") == -EAGAIN && !writes);
    sequence(4, 1, 1, -EIO);
    assert(request("reset") == -EAGAIN && !writes);
    idle();

    // No grant by default. Empty, bad, expired and revoked leases all fail.
    init(false);
    assert(request("on") == -EAGAIN);
    ready();
    assert(cooling_ready_store(&dev, NULL, "1\0x", 3) == -EINVAL);
    assert(request("on") == -EAGAIN);
    ready();
    assert(cooling_ready_store(&dev, NULL, "0", 1) == 1);
    assert(request("on") == -EAGAIN);
    ready();
    boottime += 4 * NSEC_PER_SEC - 1;
    assert(request("on") == -EAGAIN); // expired during AB1 sampling
    boottime += (1ULL << 32) * NSEC_PER_SEC / HZ;
    assert(request("on") == -EAGAIN);
    lines[4].value = 1;
    assert(request("cycle") == -EAGAIN);
    assert(request("soft-cycle") == -EAGAIN && !writes);
    assert(request("soft-off") == 8);
    tick();
    assert(request("force-off") == 9);
    sequence(4, 1, 0);
    tick();
    idle();
    ready();
    assert(request("cycle") == 5 && delay == 6 * HZ);
    lines[4].value = 0;
    tick();
    idle();
    assert(request("on") == -EAGAIN); // cycle does not promise a restart
    ready();
    assert(request("on") == 2);
    tick();
    lines[4].value = 1;
    assert(request("soft-cycle") == -EAGAIN);
    ready();
    assert(request("soft-cycle") == 10 && delay == HZ);
    tick();
    idle();

    for (int bank = 0; bank <= 1; bank++) {
        for (int button = 0; button <= 1; button++) {
            // A held button or I/O error during a remote pulse must leave
            // the line in input mode, never extend or replay a pulse.
            init(bank);
            lines[4].value = 1;
            assert(request(button ? "reset" : "force-off") > 0);
            lines[2 * button].value = 1;
            if (!button)
                lines[4].value = 0;
            tick();
            assert(p.waiting && !inputs(&p));
            assert(!check_mux(&p, BIT(8 + button)) && delay == HZ / 10);
            assert(request("reset") == -EBUSY);
            lines[2 * button].value = -EIO;
            tick();
            assert(p.waiting && !inputs(&p) && writes == 1);
            sequence(2 * button, 0, 0, 1);
            tick();
            assert(p.waiting && !inputs(&p) && writes == 1);
            lines[2 * button].value = 0;
            tick();
            idle();
            assert(!p.waiting && writes == 1);

            init(bank);
            lines[4].value = 1;
            assert(request(button ? "reset" : "force-off") > 0);
            lines[2 * button].value = 1;
            struct platform_device pd = {&p};
            panel_stop(&pd);
            assert(!inputs(&p) && !delay && !check_mux(&p, BIT(8 + button)));
            assert(cooling_ready_store(&dev, NULL, "1", 1) == -EIO);
        }
    }
    // Leave already connected buttons alone. Retry only newly connected
    // buttons and require three clean samples before taking the route.
    for (int button = 0; button <= 1; button++) {
        init(false);
        p.starting = true;
        scu.val[ROUTE] &= ~BIT(8 + button);
        lines[2 * button].value = 1;
        lines[2 * !button].value = 1;
        connect_buttons(&p);
        assert(p.waiting && p.starting && !check_mux(&p, BIT(8 + button)));
        lines[2 * button].value = 0;
        tick();
        assert(!p.starting && !p.waiting && !writes);
        idle();
    }
}
#endif

int main(void)
{
#ifdef HARDWARE
    check_permissions();
    check_update_lock();
    hardware_checks();
#endif
    for (int button = 0; button <= 1; button++) {
        init(false);
        scu.val[ROUTE] &= ~PAIRS;
        assert(!can_route(&p));
        lines[2 * button].value = 1;
        assert(can_route(&p) == -EBUSY);
        lines[2 * button].value = -EIO;
        assert(can_route(&p) == -EBUSY);
        scu.val[ROUTE] |= BIT(8 + button);
        assert(!can_route(&p) && !writes);
    }
    for (int bank = 0; bank <= 1; bank++) {
        init(bank);
#ifdef HARDWARE
        ready();
#endif
        assert(request("reset") < 0 && request("bad") < 0);
        lines[2].value = 1;
        assert(request("on") < 0 && !writes);
        lines[2].value = 0;
        assert(request("on") == 2 && p.output == 1 && delay == HZ);
        assert(!check_mux(&p, BIT(8)) && request("on") < 0 && writes == 1);
        tick();
        idle();
        lines[4].value = 1;
        assert(request("reset") == 5 && p.output == 3 && !check_mux(&p, BIT(9)));
        struct platform_device pd = {&p};
        panel_stop(&pd);
        idle();
        assert(request("reset") == -EIO);
    }
    init(true);
    scu.val[ROUTE] &= ~BIT(10);
    assert(can_route(&p) == -EBUSY);
    assert(request("on") < 0 && !writes && scu.val[STRAP] == GPID);
    init(false);
    scu.val[SD_SELECT] = SD2;
    assert(request("on") < 0 && !writes);
    init(false);
    busy_after_disconnect = true;
#ifdef HARDWARE
    ready();
#endif
    assert(request("on") < 0 && !writes);
#ifdef HARDWARE
    assert(!inputs(&p) && p.waiting);
    lines[0].value = 0;
    tick();
#endif
    idle();
    init(false);
#ifdef HARDWARE
    ready();
#endif
    fail_schedule = true;
    assert(request("on") < 0);
    idle();
    for (int i = 0; i < 3; i++) {
        init(false);
#ifdef HARDWARE
        ready();
#endif
        assert(request("on") == 2);
        fail_high = i == 0;
        fail_input = i == 1;
        fail_route = i == 2;
        tick();
        assert(p.fault && request("on") == -EIO && writes == 1);
        assert(fail_input || lines[1].input);
#ifdef HARDWARE
        assert(fail_route || fail_input || (scu.val[ROUTE] & PAIRS) == PAIRS);
#else
        assert(fail_route || (scu.val[ROUTE] & PAIRS) == PAIRS);
#endif
    }
    for (int stop = 6; stop <= 10; stop++) {
        init(false);
        lines[4].value = 1;
        assert(request("force-off") == 9 && delay == 6 * HZ);
        while (delay) {
            if (stop < 10 && jiffies + delay == stop * HZ)
                lines[4].value = 0;
            tick();
            assert(jiffies <= stop * HZ);
        }
        assert(jiffies == stop * HZ);
        idle();
    }
}
